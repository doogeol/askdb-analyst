"""Sorting conversations in bulk: move, order, pin, delete and restore, and the proposal of folders."""
import json
from itertools import count

import pytest

from askdb import backends, chats
from askdb.chats import ChatError, ChatStore

from test_chats import entry, project, refused, store  # noqa: F401
from test_wiki import CHOICE, READY, client, post, project as wiki_project  # noqa: F401
from test_wiki_ai import Model


@pytest.fixture(autouse=True)
def ticking_clock(monkeypatch):
    ticks = count()
    monkeypatch.setattr(chats, "_now", lambda: f"2026-12-11T10:00:{next(ticks) / 1000:06.3f}")


def make(store, n=4, parent=None):
    return [store.create("chat", parent)["id"] for _ in range(n)]


def parents(store):
    return {node["id"]: node["parent"] for node in store.tree()[1]}


def test_bulk_moves_all_or_nothing_and_leaves_a_folders_contents_with_it(store):
    a, b, c, d = make(store)
    f = store.create("folder", None)["id"]
    g = store.create("folder", f)["id"]
    store.bulk([a, b, g], parent=f)  # g is already there: nothing to do for it
    assert parents(store)[a] == parents(store)[b] == f
    before = store.rev
    refused(404, "not_found", store.bulk, [c, "c0000000000"], parent=f)
    refused(404, "not_found", store.bulk, [c], parent="f0000000000")
    assert store.rev == before and parents(store)[c] is None
    store.bulk([f, a], parent=None)  # a rides along with f: only f is moved
    assert parents(store)[f] is None and parents(store)[a] == f
    rev = store.rev
    assert store.bulk([c], parent=None) and store.rev == rev  # nothing changed: no new revision


def test_bulk_refuses_cycles_and_depth_and_too_many(store):
    top = store.create("folder", None)["id"]
    chain = [top]
    for _ in range(chats.MAX_DEPTH - 1):
        chain.append(store.create("folder", chain[-1])["id"])
    other = store.create("folder", None)["id"]
    refused(409, "cycle", store.bulk, [top], parent=chain[-1])
    refused(409, "cycle", store.bulk, [other, top], parent=other)
    refused(409, "too_deep", store.bulk, [other], parent=chain[-1])
    assert parents(store)[other] is None
    with pytest.raises(ChatError) as many:
        store.bulk([f"c{i:010x}" for i in range(chats.MAX_BULK + 1)], parent=None)
    assert many.value.status == 400


def test_bulk_orders_siblings_by_hand_and_a_missing_anchor_is_a_conflict(store):
    a, b, c, d = make(store)
    store.bulk([d], before=a)
    store.bulk([c], before=None)
    ranks = {n["id"]: n["rank"] for n in store.tree()[1]}
    assert sorted(ranks, key=ranks.get) == [b, d, a, c]  # newest first by default: d, c, b, a
    store.bulk([c], before=b)
    ranks = {n["id"]: n["rank"] for n in store.tree()[1]}
    assert sorted(ranks, key=ranks.get) == [c, b, d, a]
    store.bulk([a], before=None, order=[a, b, c, d])  # the order the person saw
    ranks = {n["id"]: n["rank"] for n in store.tree()[1]}
    assert sorted(ranks, key=ranks.get) == [b, c, d, a]
    refused(400, "bad_request", store.bulk, [a], before=None, order="abc")
    f = store.create("folder", None)["id"]
    inner = make(store, 1, f)[0]
    refused(409, "stale", store.bulk, [a], before=inner)  # not a sibling
    refused(409, "stale", store.bulk, [a], before=a)
    refused(409, "stale", store.bulk, [a], before="c0000000000")
    refused(400, "bad_request", store.bulk, [a, inner], before=None)  # not in one folder


def test_bulk_pins_conversations_only(store):
    a, b = make(store, 2)
    f = store.create("folder", None)["id"]
    store.bulk([a, b, f], pinned=True)
    pinned = {n["id"]: n.get("pinned") for n in store.tree()[1]}
    assert pinned[a] and pinned[b] and pinned[f] is None
    refused(400, "bad_request", store.bulk, [f], pinned=True)
    refused(400, "bad_request", store.bulk, [a], pinned="yes")
    store.bulk([a], pinned=False)
    assert not store.tree()[1][[n["id"] for n in store.tree()[1]].index(a)]["pinned"]


def test_bulk_delete_and_restore_bring_back_files_and_folders(project, store):
    f = store.create("folder", None)["id"]
    a, b = make(store, 2, f)
    store.append(a, entry("첫 질문"))
    c = make(store, 1)[0]
    removed = store.delete_many([f, a, c], set())
    assert sorted(removed) == sorted([f, a, b, c]) and store.tree()[1] == []
    assert not (project.chats / f"{a}.jsonl").exists()
    refused(404, "not_found", store.restore, ["c0000000000"])
    back = store.restore([f, a, b])
    assert sorted(back) == sorted([f, a, b])
    assert parents(store)[a] == f and len(store.entries(a)) == 1
    refused(404, "not_found", store.restore, [a])  # the line is gone from the listing
    store.restore([c])
    assert c in parents(store)
    # A folder that is gone: the conversation comes back at the root.
    d = make(store, 1, f)[0]
    store.delete_many([d], set())
    store.delete_many([f], set())
    assert store.restore([d]) == [d] and parents(store)[d] is None
    # a chat that answers cannot be deleted, and nothing moves
    e = make(store, 1)[0]
    refused(409, "busy", store.delete_many, [e, d], {e})
    assert e in parents(store) and d in parents(store)


def test_organize_applies_a_plan_once_or_not_at_all(store):
    a, b, c = make(store, 3)
    f = store.create("folder", None)["id"]
    before = store.rev
    refused(409, "stale", store.organize, [{"name": "새", "existing": None, "chats": [a, "c0000000000"]}])
    refused(409, "stale", store.organize, [{"name": "새", "existing": None, "chats": [a]},
                                            {"name": "또", "existing": None, "chats": [a]}])
    refused(409, "stale", store.organize, [{"name": "x", "existing": "f0000000000", "chats": [a]}])
    refused(409, "stale", store.organize, [{"name": "x", "existing": None, "chats": [f]}])  # a folder is no chat
    assert store.rev == before and all(p is None for p in parents(store).values())
    done = store.organize([{"name": "매출", "existing": None, "chats": [a, b]}, {"name": "?", "existing": f, "chats": [c]}])
    assert len(done["created"]) == 1 and done["moved"] == {a: None, b: None, c: None}
    now = parents(store)
    assert now[a] == now[b] == done["created"][0] and now[c] == f
    refused(400, "bad_request", store.organize, [])


def test_the_digest_holds_titles_and_first_questions_only(store):
    a = make(store, 1)[0]
    store.append(a, entry("매출이 얼마야?", "비밀 답변 123"))
    [one] = store.digest()
    assert set(one) == {"id", "title", "parent", "first"} and one["first"] == "매출이 얼마야?"
    for i in range(chats.MAX_BULK + 5):
        store.create("chat", None)
    assert len(store.digest()) == chats.MAX_BULK


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *args: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    return fake


CHATS = "/api/projects/shop/chats"


def test_the_routes_bulk_restore_and_the_proposal(wiki_project, model, monkeypatch):
    with client(wiki_project.root.parent) as c:
        ids = [post(c, CHATS, {"type": "chat", "parent": None}).json()["node"]["id"] for _ in range(3)]
        folder = post(c, CHATS, {"type": "folder", "parent": None}).json()["node"]["id"]
        moved = post(c, CHATS + "/bulk", {"ids": ids[:2], "parent": folder})
        assert moved.status_code == 200 and moved.json()["was"] == {ids[0]: None, ids[1]: None}
        assert post(c, CHATS + "/bulk", {"ids": ids}).status_code == 400
        assert post(c, CHATS + "/bulk", {"ids": [folder], "parent": folder}).json()["code"] == "cycle"
        assert post(c, CHATS + "/bulk", {"ids": ids, "pinned": True}).status_code == 200
        # a proposal reads titles and first questions only, and moves nothing
        model.reply = json.dumps({"folders": [
            {"name": "매출 분석", "existing": None, "chats": [ids[2], "c0000000000", ids[2]]},
            {"name": "x" * 90, "existing": None, "chats": [ids[0]]}, {"name": "", "existing": None, "chats": [ids[1]]}]})
        found = post(c, CHATS + "/organize")
        assert found.status_code == 200, found.text
        proposal = found.json()
        assert [g["name"] for g in proposal["folders"]] == ["매출 분석"] and proposal["dropped"] == 2
        assert proposal["folders"][0]["chats"][0]["id"] == ids[2]
        assert model.calls and "답" not in model.calls[0].prompt.split("[대화]")[1].split("위에서 정한")[0]
        assert c.get(CHATS).json()["nodes"][0] is not None
        applied = post(c, CHATS + "/organize/apply", {"folders": [
            {"name": "매출 분석", "existing": None, "chats": [ids[2]], "extra": 1}]})
        assert applied.status_code == 200 and ids[2] in applied.json()["moved"]
        model.reply = "그냥 말로 답했습니다"
        assert post(c, CHATS + "/organize").json()["code"] == "unreadable"
        monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, {"ready": False, "reason": "준비 안 됨"}))
        assert post(c, CHATS + "/organize").json()["code"] == "ai_not_ready"
        gone = post(c, CHATS + "/bulk-delete", {"ids": [ids[2]]}).json()
        assert gone["removed"] == [ids[2]] and gone["failed"] == []
        again = post(c, CHATS + "/bulk-delete", {"ids": ["c0000000000"]}).json()
        assert again["removed"] == [] and again["failed"][0]["code"] == "not_found"
        assert post(c, CHATS + "/restore", {"ids": gone["removed"]}).json()["restored"] == [ids[2]]
        assert post(c, CHATS + "/restore", {"ids": gone["removed"]}).json()["code"] == "not_found"  # no longer in the trash


def test_delete_each_reports_per_item_and_one_failing_never_stops_the_rest(store):
    f = store.create("folder", None)["id"]
    a, b = make(store, 2, f)
    c, d, e = make(store, 3)
    removed, failed = store.delete_each([f, a, c, "c0000000000", d, e], {d})
    assert sorted(removed) == sorted([f, a, b, c, e])  # a sits in the chosen folder: taken along, not twice
    assert [(x["id"], x["code"]) for x in failed] == [("c0000000000", "not_found"), (d, "busy")]
    assert failed[1]["error"] == "답변 중인 대화는 삭제할 수 없습니다." and list(parents(store)) == [d]
    # a folder that holds a busy chat fails only itself
    g = store.create("folder", None)["id"]
    h = make(store, 1, g)[0]
    removed, failed = store.delete_each([g, d], {h})
    assert removed == [d] and [(x["id"], x["code"]) for x in failed] == [(g, "busy")]
    assert g in parents(store) and h in parents(store)
    assert store.restore(sorted([f, a, b, c, e])) and set(parents(store)) >= {f, a, b, c, e}
    refused(400, "bad_request", store.delete_each, [], set())


def test_delete_each_takes_five_hundred_and_restore_takes_them_back(store):
    f = store.create("folder", None)["id"]
    inside = make(store, 30, f)
    ids = make(store, 469)
    removed, failed = store.delete_each([f, *inside, *ids], set())
    assert failed == [] and len(removed) == 500
    assert store.tree()[1] == []
    assert len(store.restore(removed)) == 500
    refused(400, "bad_request", store.delete_each, [f"c{i:010d}" for i in range(501)], set())
