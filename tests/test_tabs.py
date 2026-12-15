"""Conversation tabs, server side (design §0 node keys, §1.2, §1.4)."""
from itertools import count

import pytest
from test_web import client, new_chat, post

from askdb import chats, web
from askdb.chats import ChatError, ChatStore
from askdb.config import Project

CHATS = "/api/projects/shop/chats"

# As 0.6 wrote it: no `seen`, `last` or `scope`.
OLD_CHAT = "c0123456789"
OLD_FOLDER = "f0123456789"
OLD_INDEX = (
    '{"version":1,"rev":7,"nodes":['
    '{"id":"f0123456789","type":"folder","title":"분기 보고","parent":null,'
    '"created_at":"2026-11-01T09:00:00.000","updated_at":"2026-11-01T09:00:00.000"},'
    '{"id":"c0123456789","type":"chat","title":"월별 매출","parent":"f0123456789",'
    '"created_at":"2026-11-01T09:00:00.000","updated_at":"2026-11-02T09:00:00.000",'
    '"pinned":false,"titled":true,"count":2}]}\n').encode("utf-8")


@pytest.fixture(autouse=True)
def ticking_clock(monkeypatch):
    ticks = count()
    monkeypatch.setattr(chats, "_now", lambda: f"2026-12-11T10:00:{next(ticks) / 1000:06.3f}")


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "p")
    p.init()
    return p


@pytest.fixture
def store(project):
    return ChatStore(project)


def entry(error=None):
    return {"id": "e1", "question": "질문", "at": "2026-12-11T10:00:00", "text": "답", "error": error}


def node_of(store, cid):
    return next(node for node in store.tree()[1] if node["id"] == cid)


def old_index(project):
    project.chats.mkdir(parents=True, exist_ok=True)
    index = project.chats / "index.json"
    index.write_bytes(OLD_INDEX)
    return index


def test_a_new_conversation_has_the_defaults(project, store):
    chat = store.create("chat", None)
    assert (chat["seen"], chat["last"], chat["scope"]) == (0, None, [])
    folder = store.create("folder", None)
    assert not {"seen", "last", "scope"} & set(folder)


def test_last_is_taken_from_the_entry(project, store):
    cid = store.create("chat", None)["id"]
    for error, last in ((None, "ok"), ("모델이 실패했습니다", "error"), (chats.STOPPED, "stopped"), (None, "ok")):
        assert store.append(cid, entry(error))["last"] == last
        assert node_of(ChatStore(project), cid)["last"] == last
    assert node_of(store, cid)["seen"] == 0  # nobody has looked yet
    assert chats.STOPPED == web.STOPPED


def test_mark_seen_clamps_never_lowers_and_bumps_rev(project, store):
    cid = store.create("chat", None)["id"]
    for _ in range(3):
        store.append(cid, entry())
    rev, before = store.tree()[0], node_of(store, cid)
    assert store.mark_seen(cid, 2)["seen"] == 2 and store.tree()[0] == rev + 1
    assert node_of(ChatStore(project), cid)["seen"] == 2
    for lower in (2, 1, 0, -5):
        assert store.mark_seen(cid, lower)["seen"] == 2
    assert store.tree()[0] == rev + 1  # nothing changed, nothing announced
    marked = store.mark_seen(cid, 99)
    assert marked["seen"] == 3 and store.tree()[0] == rev + 2
    assert marked["updated_at"] == before["updated_at"]  # looking does not move it up
    assert store.append(cid, entry())["seen"] == 3
    for bad in ("c0000000000", store.create("folder", None)["id"], None):
        with pytest.raises(ChatError) as caught:
            store.mark_seen(bad, 1)
        assert caught.value.status == 404


def test_an_index_of_0_6_reads_with_defaults_and_is_not_rewritten(project):
    index = old_index(project)
    modified = index.stat().st_mtime_ns
    store = ChatStore(project)
    node = node_of(store, OLD_CHAT)
    assert (node["seen"], node["last"], node["scope"]) == (2, None, [])
    assert "seen" not in node_of(store, OLD_FOLDER)
    node["scope"].append("k00000000")  # a copy: the store is not touched through it
    assert node_of(store, OLD_CHAT)["scope"] == []
    store.entries(OLD_CHAT), store.search("매출"), store.export_markdown(OLD_CHAT)
    store.mark_seen(OLD_CHAT, 2)
    store.update(OLD_CHAT, scope=[])
    assert (index.read_bytes(), index.stat().st_mtime_ns) == (OLD_INDEX, modified)


def test_the_first_new_answer_of_an_old_conversation_is_unseen(project):
    old_index(project)
    node = ChatStore(project).append(OLD_CHAT, entry())
    assert (node["count"], node["seen"], node["last"]) == (3, 2, "ok")
    again = node_of(ChatStore(project), OLD_CHAT)
    assert (again["count"], again["seen"]) == (3, 2)


def test_scope(project, store):
    cid = store.create("chat", None)["id"]
    wanted = ["k0123abcd", "kffffffff"]
    before = node_of(store, cid)
    changed = store.update(cid, scope=wanted)
    assert changed["scope"] == wanted and changed["updated_at"] == before["updated_at"]
    rev = store.tree()[0]
    store.update(cid, scope=list(wanted))
    store.update(cid, title="이름")  # other changes keep it
    assert node_of(ChatStore(project), cid)["scope"] == wanted and store.tree()[0] == rev + 1
    most = [f"k{n:08x}" for n in range(chats.MAX_SCOPE - 1)] + ["s:영업 자료"]
    assert store.update(cid, scope=most)["scope"] == most
    for bad in (None, "k0123abcd", {}, [1], ["k0123abc"], ["k0123abcde"], ["K0123abcd"], ["c0123abcd"],
                ["k0123abcd\n"], ["s:"], ["s:a\n"], most + ["k0123abcd"]):
        with pytest.raises(ChatError) as caught:
            store.update(cid, scope=bad)
        assert caught.value.status == 400, bad
    assert node_of(store, cid)["scope"] == most
    assert store.update(cid, scope=[])["scope"] == []
    with pytest.raises(ChatError):
        store.update(store.create("folder", None)["id"], scope=[])


def test_the_seen_route(tmp_path):
    with client(tmp_path) as c:
        assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
        cid = new_chat(c, CHATS)
        store = c.app.state.hubs["shop"].store
        store.append(cid, entry())
        listed = c.get(CHATS).json()
        node = next(n for n in listed["nodes"] if n["id"] == cid)
        assert (node["count"], node["seen"], node["last"], node["scope"]) == (1, 0, "ok", [])

        reply = post(c, f"{CHATS}/{cid}/seen", {"count": 5})
        assert reply.status_code == 200, reply.text
        assert set(reply.json()) == {"node", "rev"}
        assert reply.json()["node"]["seen"] == 1 and reply.json()["rev"] == listed["rev"] + 1
        assert c.get(f"{CHATS}/{cid}").json()["node"]["seen"] == 1

        for bad in ({}, {"count": None}, {"count": "1"}, {"count": 1.0}, {"count": True}, {"count": -1}):
            refused = post(c, f"{CHATS}/{cid}/seen", bad)
            assert (refused.status_code, refused.json()["code"]) == (400, "bad_request"), bad
        other = c.get(f"{CHATS}/c0000000000").json()
        for wrong in ("c0000000000", "nope", "f0000000000"):
            refused = post(c, f"{CHATS}/{wrong}/seen", {"count": 1})
            assert (refused.status_code, refused.json()) == (404, other), wrong

        scoped = post(c, f"{CHATS}/{cid}", {"scope": ["k0123abcd"]}, method="PATCH")
        assert scoped.json()["node"]["scope"] == ["k0123abcd"]
        assert post(c, f"{CHATS}/{cid}", {"scope": ["x"]}, method="PATCH").status_code == 400
