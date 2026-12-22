"""AI jobs in the background (askdb/aijobs.py) and organising that never gets in the way of the person.

- 'AI에게 시키기' of the wiki and of the dashboards, and 'AI로 정리하기', run as jobs: several at once, the same page twice
  refused, stop per job, results kept until reviewed.
- An organising run works on a snapshot: what the person makes, changes, opens or chooses after it is never moved, and
  no folder holding it is renamed, moved, merged or removed; each operation takes the person's lock on its own.
"""
import asyncio
import dataclasses
import threading
import time

import pytest

from askdb import aijobs, autoorg, backends, web, wiki, wiki_fs
from askdb.autoorg import Plan, Store, View, apply, observe, plan
from askdb.autoorg_adapters import WikiAdapter
from test_autoorg import T0, MemoryAdapter, mark_ai
from test_wiki import API, CHOICE, READY, client, post, project, until  # noqa: F401
from test_wiki_ai import Model, held_text, note, requests

AI = API + "/ai"
JOBS = "/api/projects/shop/ai/jobs"
DASH = "/api/projects/shop/dash"
ORIGIN = {"Origin": "http://127.0.0.1:8765"}


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *args: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    yield fake
    fake.hold = False


def jobs(c):
    return c.get(JOBS).json()["jobs"]


def done_all(c):
    return until(lambda: (found := jobs(c)) and not any(j["running"] for j in found) and found)


# --- several jobs at once ------------------------------------------------------------------------------------

def test_several_wiki_jobs_run_at_once_and_one_page_is_asked_once(project, model):
    rel, other = note(project), note(project, title="다른 메모")
    wiki.write_index(project)
    edit = requests(project, rel)[0]
    model.hold = True
    with client(project.root.parent) as c:
        ids = [post(c, AI, body).json()["id"] for body in (
            {"mode": "new", "ask": "환불 문서", "evidence": False},
            {"mode": "new", "ask": "배송 문서", "evidence": False},
            edit, requests(project, other)[0])]
        assert len(set(ids)) == 4
        until(lambda: len(model.calls) == 4)   # all four run together, in the server's queue of model runs
        assert sum(j["running"] for j in jobs(c)) == 4
        again = post(c, AI, edit)   # the same page twice: refused, with a clear message, while the others run
        assert again.status_code == 409 and again.json()["code"] == "busy" and "다른 문서나 새 노트는" in again.json()["error"]
        stopped = post(c, f"{JOBS}/{ids[1]}/cancel")   # stop one job: the others go on
        assert stopped.json() == {"cancelled": True}
        model.hold = False
        found = {j["id"]: j for j in done_all(c)}
        assert found[ids[1]]["code"] == "stopped" and all(found[i]["result"] for i in (ids[0], ids[2], ids[3]))
        assert all(found[i]["running"] is False for i in ids)
        waiting = post(c, AI, edit)   # a proposal nobody reviewed is not dropped by asking again
        assert waiting.status_code == 409 and waiting.json()["code"] == "waiting"
        # a finished job is forgotten by its own id; the others stay
        assert post(c, f"{JOBS}/{ids[0]}/cancel").json() == {"cancelled": False}
        assert ids[0] not in {j["id"] for j in jobs(c)} and ids[0] in c.get(JOBS).json()["gone"]
        hub = c.app.state.hubs["shop"]
        assert hub.busy is None and not hub.edit.locked()   # nothing of the person's is held by a job


def test_a_job_does_not_block_editing_another_note_or_making_one(project, model):
    rel, other = note(project), note(project, title="다른 메모")
    wiki.write_index(project)
    model.hold = True
    with client(project.root.parent) as c:
        assert post(c, AI, requests(project, rel)[0]).status_code == 202
        until(lambda: model.calls)
        sha = c.get(f"{API}/pages/{other}").json()["sha"]
        saved = post(c, f"{API}/pages/{other}", {"action": "save", "sha": sha, "text": "# 다른 메모\n\n고친 글\n"})
        assert saved.status_code == 200, saved.text
        made = post(c, API + "/tree/note", {"folder": "", "title": "새로 만든 노트"})
        assert made.status_code in (200, 201), made.text
        assert any(j["running"] for j in jobs(c))
        model.hold = False
        assert done_all(c)[0]["result"]


def test_a_dashboard_proposal_runs_in_the_background(tmp_path, monkeypatch):
    import duckdb

    from askdb import basis
    from askdb.config import Project
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    con = duckdb.connect(str(p.warehouse))
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('s', 4)) t(region, amount)")
    con.close()
    basis.mark_data_time(p)
    gate = threading.Event()

    async def complete(choice, prompt, root, max_tokens=4000, loose=False):
        while not gate.is_set():
            await asyncio.sleep(0.01)
        return ('{"title": "매출", "cards": [{"kind": "query", "title": "지역별", "view": "table", '
                '"sql": "SELECT region, sum(amount) AS total FROM sales GROUP BY 1"}]}')

    monkeypatch.setattr(backends, "complete", complete)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    with client(p.root.parent) as c:
        first = post(c, DASH + "/ai/jobs", {"ask": "지역별 매출", "folder": ""})
        second = post(c, DASH + "/ai/jobs", {"ask": "주간 주문", "folder": ""})
        assert first.status_code == 202 and second.status_code == 202
        # the person goes on: a dashboard is made while both proposals are being written
        made = post(c, DASH + "/new", {"title": "직접 만든 것", "folder": "", "template": "blank"})
        assert made.status_code == 201
        assert [j["running"] for j in jobs(c)] == [True, True]
        assert post(c, DASH + "/ai/jobs", {"ask": "", "folder": ""}).status_code == 400   # refused before it is a job
        gate.set()
        found = done_all(c)
        proposal = found[0]["result"]
        assert proposal["title"] == "매출" and not (p.root / "dashboards" / "매출.dash.json").exists()  # nothing made yet
        made = post(c, DASH + "/ai/create", {"proposal": proposal["proposal"], "keep": [0], "title": "매출"})
        assert made.status_code == 201, made.text


# --- 'AI로 정리하기' of the wiki: a job, then an apply that checks each note again ---------------------------------

def organize_reply(paths):
    import json
    return json.dumps({"folders": [{"name": "묶음", "pages": paths}]}, ensure_ascii=False)


def test_organising_is_a_job_and_its_apply_skips_what_changed_since(project, model):
    a, b, d = (note(project, title=t) for t in ("가", "나", "다"))
    wiki.write_index(project)
    model.reply = lambda prompt: organize_reply([a, b, d])
    model.hold = True
    with client(project.root.parent) as c:
        started = post(c, API + "/organize", {"background": True})
        assert started.status_code == 202
        twice = post(c, API + "/organize", {"background": True})
        assert twice.status_code == 409 and twice.json()["code"] == "busy"
        # meanwhile the person makes a note, edits one, and opens another in the editor
        fresh = post(c, API + "/tree/note", {"folder": "노트", "title": "정리 중에 만든 노트"}).json()["path"]
        sha = c.get(f"{API}/pages/{b}").json()["sha"]
        assert post(c, f"{API}/pages/{b}", {"action": "save", "sha": sha, "text": "# 나\n\n고침\n"}).status_code == 200
        c.post("/api/projects/shop/ai/holding", json={"window": "w1", "trees": {"wiki": {"items": [d]}}}, headers=ORIGIN)
        model.hold = False
        proposal = done_all(c)[0]["result"]
        listed = {i["id"] for g in proposal["folders"] for i in g["chats"]}
        assert fresh not in listed   # the snapshot: a note made after it is never in the proposal
        plan_ = [{"name": g["name"], "existing": g["existing"],
                  "chats": [{"id": i["id"], "sha": i["sha"], "first": i["first"]} for i in g["chats"]]}
                 for g in proposal["folders"]]
        done = post(c, API + "/organize/apply", {"folders": plan_}).json()
        assert [m["from"] for m in done["moved"]] == [a]
        why = {f["path"]: f["error"] for f in done["failed"]}
        assert "고쳐져" in why[b] and "열려 있는" in why[d]
        # nothing lost, nothing misplaced: the new note is where the person made it, with its text
        assert (project.wiki / fresh).is_file() and (project.wiki / b).is_file() and (project.wiki / d).is_file()
        assert (project.wiki / "묶음" / a.rsplit("/", 1)[1]).is_file()


def test_a_new_folder_whose_name_was_taken_meanwhile_is_not_made_twice(project, model):
    a = note(project, title="가")
    wiki.write_index(project)
    with client(project.root.parent) as c:
        sha = c.get(f"{API}/pages/{a}").json()["sha"]
        c.post(API + "/tree/folder", json={"parent": "", "name": "묶음"}, headers=ORIGIN)
        done = post(c, API + "/organize/apply", {"folders": [{"name": "묶음", "existing": None,
                                                               "chats": [{"id": a, "sha": sha, "first": ""}]}]}).json()
        assert done["created"] == [] and done["moved"] == [] and "생겨" in done["failed"][0]["error"]
        assert not (project.wiki / "묶음-2").exists() and (project.wiki / a).is_file()


# --- what the windows hold --------------------------------------------------------------------------------------

def test_held_items_expire_and_are_per_window(monkeypatch):
    hub = web.Hub()
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    hub.holding["a"] = {"at": 100.0, "trees": {"wiki": {"items": {"x.md"}, "folders": {"f"}}}}
    hub.holding["b"] = {"at": 90.0, "trees": {"wiki": {"items": {"y.md"}, "folders": set()}}}
    assert aijobs.held(hub, "wiki") == ({"x.md", "y.md"}, {"f"})
    now[0] = 136.0   # b reported 46 seconds ago: no longer held
    assert aijobs.held(hub, "wiki") == ({"x.md"}, {"f"})
    assert aijobs.held(hub, "chats") == (set(), set())


# --- the organising engine: a snapshot, the person's lock per operation ----------------------------------------

@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "ao")


def planned(a, store, ops):
    """A plan made now (its snapshot is the tree as it is), carrying `ops`."""
    result = plan(a, store, mode="auto", now=T0, structure=False)
    result.ops = []
    for op in ops:
        result.add(op)
    return result


def test_a_merge_leaves_a_folder_alone_when_the_person_made_something_in_it_meanwhile(store):
    a = MemoryAdapter()
    src, dst = a.add_folder("견적", fid="fs"), a.add_folder("견적서", fid="fd")
    mark_ai(store, "chats", src, dst)
    old = a.add_item("오래된 견적", src, iid="old")
    observe(a, store, T0)
    p = planned(a, store, [{"kind": "merge_folders", "source": src, "target": dst, "reason": "시험"}])
    new = a.add_item("방금 만든 대화", src, iid="new")   # the person, after the plan
    info = apply(a, store, p, now=T0)
    assert a.items[new].parent == src and a.items[old].parent == src and src in a.folders
    assert any("만들거나 고친" in s["why"] for s in info["skipped"])


def test_a_merge_goes_ahead_when_nothing_new_is_in_it(store):
    a = MemoryAdapter()
    src, dst = a.add_folder("견적", fid="fs"), a.add_folder("견적서", fid="fd")
    mark_ai(store, "chats", src, dst)
    old = a.add_item("오래된 견적", src, iid="old")
    observe(a, store, T0)
    p = planned(a, store, [{"kind": "merge_folders", "source": src, "target": dst, "reason": "시험"}])
    apply(a, store, p, now=T0)
    assert a.items[old].parent == dst and src not in a.folders


@pytest.mark.parametrize("kind", ["rename_folder", "move_folder"])
def test_a_folder_with_a_changed_item_is_not_renamed_or_moved(store, kind):
    a = MemoryAdapter()
    fid, other = a.add_folder("보고", fid="fa"), a.add_folder("다른", fid="fo")
    mark_ai(store, "chats", fid)
    item = a.add_item("주간 보고", fid, iid="it", updated="1")
    observe(a, store, T0)
    op = {"kind": kind, "folder": fid, "reason": "시험", **({"name": "보고서"} if kind == "rename_folder" else {"parent": other})}
    p = planned(a, store, [op])
    a.items[item] = dataclasses.replace(a.items[item], updated="2")   # the person edited it after the plan
    apply(a, store, p, now=T0)
    assert a.folders[fid].name == "보고" and a.folders[fid].parent is None


def test_the_folder_a_new_note_is_being_made_in_is_never_renamed_merged_or_removed(store):
    a = MemoryAdapter()
    fid, dst = a.add_folder("메모", fid="fm"), a.add_folder("메모들", fid="fd")
    mark_ai(store, "chats", fid, dst)
    observe(a, store, T0)
    p = planned(a, store, [{"kind": "rename_folder", "folder": fid, "name": "메모장", "reason": "r"},
                           {"kind": "merge_folders", "source": fid, "target": dst, "reason": "r"},
                           {"kind": "delete_empty_folder", "folder": fid, "reason": "r"}])
    a.held_folders = frozenset({fid})   # the new-note dialog chose it
    info = apply(a, store, p, now=T0)
    assert fid in a.folders and a.folders[fid].name == "메모"
    assert sum("새 노트를 만드는 중" in s["why"] for s in info["skipped"]) == 3


def test_an_item_made_or_changed_after_the_plan_is_not_moved(store):
    a = MemoryAdapter()
    to = a.add_folder("매출", fid="fm")
    one = a.add_item("매출 보고", None, iid="one", updated="1")
    two = a.add_item("매출 정리", None, iid="two", updated="1")
    observe(a, store, T0)
    p = planned(a, store, [{"kind": "move", "item": i, "key": i, "title": i, "from": None, "to": to, "reason": "r",
                            "by": "rules"} for i in (one, two)])
    a.items[two] = dataclasses.replace(a.items[two], updated="2")
    info = apply(a, store, p, now=T0)
    assert a.items[one].parent == to and a.items[two].parent is None
    assert [s["why"] for s in info["skipped"]] == ["정리를 시작한 뒤에 고쳐짐"]


def test_a_new_item_made_in_a_folder_is_the_persons_choice(store):
    a = MemoryAdapter()
    mine = a.add_folder("계획", fid="fp")
    a.add_item("처음", None, iid="first")
    observe(a, store, T0)
    a.add_item("새 계획 메모", mine, iid="new")
    seen = observe(a, store, T0 + 1)
    state = store.state("chats")
    assert seen["new"] == ["new"] and "new" in state["user_placed"]
    assert autoorg.movable(a.list_items()[-1], state, View.read(a)) == "직접 옮긴 항목"


def test_each_operation_takes_the_persons_lock_on_its_own(store):
    a = MemoryAdapter()
    to = a.add_folder("매출", fid="fm")
    ids = [a.add_item(f"매출 {n}", None, iid=f"i{n}") for n in range(5)]
    observe(a, store, T0)
    p = planned(a, store, [{"kind": "move", "item": i, "key": i, "title": i, "from": None, "to": to, "reason": "r",
                            "by": "rules"} for i in ids])
    lock, entered, between = threading.Lock(), [], []

    class Gate:
        def __enter__(self):
            lock.acquire()
            entered.append(1)

        def __exit__(self, *exc):
            lock.release()

    def person():   # the person creates items while the batch runs: each lands between two operations
        for n in range(5):
            with lock:
                between.append(a.add_item(f"사람 {n}", to, iid=f"p{n}"))
            time.sleep(0.002)

    a.on = lambda op, args, phase: time.sleep(0.003)
    worker = threading.Thread(target=person)
    worker.start()
    apply(a, store, p, now=T0, gate=Gate)
    worker.join()
    assert len(entered) == 5   # one gate per operation, never the whole batch
    assert all(a.items[i].parent == to for i in ids) and all(a.items[i].parent == to for i in between)
    assert len(a.items) == 10   # nothing lost


def test_the_wiki_adapter_never_moves_an_open_note_and_follows_a_rename(project, store):
    a_rel = note(project, title="열린 노트")
    b_rel = note(project, title="닫힌 노트")
    wiki_fs.new_folder(project, None, "정리")
    held = {a_rel}
    adapter = WikiAdapter(project, lambda: (held, set()))
    items = {i.id: i for i in adapter.list_items()}
    assert items[a_rel].busy and not items[b_rel].busy
    observe(adapter, store, T0)
    p = planned(adapter, store, [{"kind": "move", "item": r, "key": items[r].key, "title": r, "from": items[r].parent,
                                  "to": "정리", "reason": "r", "by": "rules"} for r in (a_rel, b_rel)])
    # the person renames the other note after the plan: it is skipped, not forced, and nothing is lost
    renamed = wiki_fs.rename(project, b_rel, "page", "새 이름", None, True, False)["path"]
    info = apply(adapter, store, p, now=T0)
    assert (project.wiki / a_rel).is_file() and (project.wiki / renamed).is_file()
    assert not list((project.wiki / "정리").glob("*.md"))
    assert len(info["skipped"]) == 2


def test_moves_of_the_batch_itself_are_not_taken_for_the_persons_changes(project, store):
    """A move rewrites the links of the pages that point at it; that is the batch's own change, not an edit."""
    target = note(project, title="대상")
    pointer = note(project, body=f"# 가리킴\n\n[[대상]] 을 봅니다.\n", title="가리킴")
    wiki_fs.new_folder(project, None, "정리")
    adapter = WikiAdapter(project)
    items = {i.id: i for i in adapter.list_items()}
    observe(adapter, store, T0)
    p = planned(adapter, store, [{"kind": "move", "item": r, "key": items[r].key, "title": r, "from": items[r].parent,
                                  "to": "정리", "reason": "r", "by": "rules"} for r in (target, pointer)])
    info = apply(adapter, store, p, now=T0)
    assert info["moved"] == 2 and not info["skipped"], info["skipped"]
    assert held_text  # (imported for the wiki fixtures)


# --- a new note the model wrote is saved at once, and never lost ------------------------------------------------

NEW_REPLY = "제목: 환불 정리\n요약: 환불 규칙\n===\n환불 본문입니다."


def test_a_new_note_is_on_the_disk_when_the_job_ends_without_any_press(project, model):
    model.reply = NEW_REPLY
    with client(project.root.parent) as c:
        job = post(c, AI, {"mode": "new", "ask": "환불 문서", "evidence": False}).json()["id"]
        found = done_all(c)[0]
        saved = found["result"]["saved"]
        assert found["id"] == job and saved["title"] == "환불 정리"
        page = wiki.find(project, saved["path"])
        assert "환불 본문입니다." in page.raw.decode() and page.meta.get("ai_created") == job
        # the listing the sidebar reads has it at once, before any window applies anything
        assert saved["path"] in {p["path"] for p in c.get(API).json()["pages"]}
        # seeing it (open, or throw away the job) only forgets the job: the note stays
        assert post(c, f"{JOBS}/{job}/cancel").json() == {"cancelled": False}
        assert (project.wiki / saved["path"]).is_file() and not list(aijobs.journal_dir(project).glob("*.json"))


def test_two_jobs_with_the_same_title_both_keep_their_note(project, model):
    model.reply = NEW_REPLY
    model.hold = True
    with client(project.root.parent) as c:
        for _ in range(2):
            post(c, AI, {"mode": "new", "ask": "환불 문서", "evidence": False})
        until(lambda: len(model.calls) == 2)
        model.hold = False
        titles = sorted(j["result"]["saved"]["title"] for j in done_all(c))
        assert titles == ["환불 정리", "환불 정리 (2)"]
        assert all((project.wiki / j["result"]["saved"]["path"]).is_file() for j in jobs(c))


def test_a_note_whose_folder_went_meanwhile_is_saved_in_the_note_folder(project, model):
    model.reply = NEW_REPLY
    wiki_fs.new_folder(project, None, "사라질")
    model.hold = True
    with client(project.root.parent) as c:
        post(c, AI, {"mode": "new", "ask": "환불 문서", "evidence": False, "folder": "사라질"})
        until(lambda: model.calls)
        (project.wiki / "사라질").rmdir()
        model.hold = False
        saved = done_all(c)[0]["result"]["saved"]
        assert saved["path"].startswith(wiki_fs.DEFAULT_FOLDER + "/") and (project.wiki / saved["path"]).is_file()


def test_a_crash_between_the_journal_and_the_page_loses_nothing(project, model):
    """What a server killed after the model answered and before the page was written leaves: the journal record."""
    record = {"version": 1, "id": "0123456789abcdef", "title": "복구할 노트", "text": "살아남은 본문", "folder": "",
              "ask": "x", "summary": "", "at": "2026-12-17T00:00:00+00:00", "path": None}
    aijobs.journal_put(project, record)
    with client(project.root.parent) as c:   # the server starts again
        found = c.get(JOBS).json()["jobs"]
        assert len(found) == 1 and found[0]["result"]["recovered"] is True
        path = found[0]["result"]["saved"]["path"]
        assert "살아남은 본문" in (project.wiki / path).read_text(encoding="utf-8")
    with client(project.root.parent) as c:   # and again: the same note, not a second copy, until it is seen
        again = c.get(JOBS).json()["jobs"]
        assert [j["result"]["saved"]["path"] for j in again] == [path] and again[0]["result"]["recovered"] is False
        post(c, f"{JOBS}/{again[0]['id']}/cancel")
    with client(project.root.parent) as c:
        assert c.get(JOBS).json()["jobs"] == [] and (project.wiki / path).is_file()
    assert len([p for p in project.wiki.rglob("*.md") if "복구할" in p.name]) == 1


def test_a_saved_note_not_seen_yet_is_never_moved_by_organising(project, model):
    model.reply = NEW_REPLY
    with client(project.root.parent) as c:
        post(c, AI, {"mode": "new", "ask": "환불 문서", "evidence": False})
        saved = done_all(c)[0]["result"]["saved"]["path"]
        hub = c.app.state.hubs["shop"]
        adapter = WikiAdapter(project, lambda: aijobs.held(hub, "wiki"))
        assert {i.id: i for i in adapter.list_items()}[saved].busy


def test_a_dashboard_proposal_comes_back_after_a_restart(tmp_path, monkeypatch):
    from askdb import dash_ai
    from askdb.config import Project
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    dash_ai.store(p, "a" * 16, {"version": 1, "title": "매출", "cards": [{"index": 0, "kind": "text", "text": "메모"}],
                                "folder": "", "created": "2026-12-17T00:00:00", "ask": "매출 보기", "dropped": []})
    with client(p.root.parent) as c:
        found = c.get(JOBS).json()["jobs"]
        assert [(j["kind"], j["result"]["proposal"], j["ask"]) for j in found] == [("dash", "a" * 16, "매출 보기")]
        post(c, f"{JOBS}/{found[0]['id']}/cancel")
        assert not (dash_ai.folder(p) / f"{'a' * 16}.json").exists()


def test_restart_tracks_unseen_note_by_job_after_move_and_delete(project, model):
    model.reply = NEW_REPLY
    with client(project.root.parent) as c:
        job = post(c, AI, {"mode": "new", "ask": "환불 문서", "evidence": False}).json()["id"]
        original = done_all(c)[0]["result"]["saved"]["path"]
        folder = wiki_fs.new_folder(project, "", "분류")
        moved = post(c, API + "/tree/move-many", {"items": [{"path": original, "type": "page"}], "to": folder})
        path = moved.json()["moved"][0]["path"]
        assert jobs(c)[0]["result"]["saved"]["path"] == path
        assert wiki_fs.new_note(project, "", "환불 정리") == original
    with client(project.root.parent) as c:
        again = jobs(c)
        assert len(again) == 1 and again[0]["id"] == job and again[0]["result"]["saved"]["path"] == path
        assert not again[0]["result"]["recovered"]
    copy = wiki_fs.duplicate(project, path)
    assert "ai_created" not in wiki.find(project, copy).meta
    # A change outside the live API left the old journal behind.
    wiki_fs.delete(project, path, "page", wiki.sha(wiki.find(project, path).raw))
    with client(project.root.parent) as c:
        assert not jobs(c)
        assert {p.rel for p in wiki.pages(project) if p.kind == "note"} == {copy, original}


@pytest.mark.parametrize("sent", [False, True])
def test_restart_repairs_receipt_if_creation_won_the_race_with_a_crash(project, model, sent):
    job = "0123456789abcdef"
    meta = {"from_chat": "chat", "from_entry": "answer", "send_id": job} if sent else None
    aijobs.journal_put(project, {"id": job, "title": "작업 노트", "text": "본문", "path": None,
                                 "sent": {"meta": meta} if sent else None})
    path = wiki_fs.new_ai_page(project, "", "작업 노트", "본문", job, extra=meta)
    with client(project.root.parent) as c:
        assert jobs(c)[0]["result"]["saved"]["path"] == path
        assert aijobs.journal_all(project)[0]["path"] == path
    wiki_fs.delete(project, path, "page", wiki.sha(wiki.find(project, path).raw))
    with client(project.root.parent) as c:
        assert not jobs(c)
        assert not (project.wiki / path).is_file()
