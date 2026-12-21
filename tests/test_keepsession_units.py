"""대화 세션 유지, the units (docs/design-keep-session.md §4, §7, §9; §10 tests 7 and 9): who a call belongs to,
what a deletion takes with it, the settings routes, and that backups, exports and shares hold nothing of it.
The stand-in CLIs only; no model is asked."""
import asyncio
import json
import os
import uuid
import zipfile
from datetime import datetime, timedelta

import pytest

from askdb import (account, backends, backup, chat_share, chats, keepsession, keepsession_run, research, web,
                   wiki_ai, wiki_fs)
from askdb.config import Project
from test_apps import claude, shop  # noqa: F401  (fixtures)
from test_web import CHATS, POST, client, new_chat, new_project, post, question, synced, SHOP  # noqa: F401

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-ins are POSIX scripts")

MARK = "세션기록비밀표지"


@pytest.fixture(autouse=True)
def homes(tmp_path, monkeypatch):
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "FAKE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setattr(keepsession_run, "low_memory", lambda: False)
    keepsession_run._disabled.clear()
    yield
    keepsession_run.shutdown()


def plant(project, kind, unit_id, tmp_path, now=None):
    """A kept session with its transcript, as an answered turn leaves them."""
    ident = str(uuid.uuid4())
    transcript = tmp_path / "home" / "projects" / "x" / f"{ident}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(MARK, encoding="utf-8")
    unit = keepsession.Unit(str(project.root.resolve()), kind, unit_id)
    (keepsession.run_dir(project, unit.key) / "note.txt").write_text(MARK, encoding="utf-8")
    keepsession.record_turn(project, unit, cli="claude_code", session=ident, facts=keepsession.Facts(app=MARK),
                            files=[transcript], now=now)
    return unit, transcript


def entry(project, kind, unit_id):
    return keepsession.get(project, keepsession.unit_key(kind, unit_id))


# --- chats ------------------------------------------------------------------------------------------

def test_a_chat_keeps_one_session_and_deleting_it_drops_it(synced, claude, tmp_path):
    claude.ready()
    project = Project(synced.workspace / "shop")
    cid = new_chat(synced)
    question(synced, "금액은?", cid)
    second = question(synced, "다시?", cid)
    assert second["timing"]["session"]["state"] == "resume", second["timing"]
    kept = entry(project, "chat", cid)
    assert kept["turns"] == 2 and kept["files"] and all(os.path.isfile(f) for f in kept["files"])

    assert post(synced, f"{CHATS}/{cid}", method="DELETE").status_code == 200
    assert entry(project, "chat", cid) is None and not any(os.path.exists(f) for f in kept["files"])


def test_deleting_many_and_a_folder_drops_their_sessions(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    store = chats.ChatStore(project)
    folder = store.create("folder", None)["id"]
    inside, alone, other = (store.create("chat", parent)["id"] for parent in (folder, None, None))
    files = {cid: plant(project, "chat", cid, tmp_path)[1] for cid in (inside, alone, other)}
    store.delete_many([folder, alone], set())
    assert entry(project, "chat", inside) is None and entry(project, "chat", alone) is None
    assert not files[inside].exists() and not files[alone].exists()
    assert entry(project, "chat", other) and files[other].exists()


# --- wiki -------------------------------------------------------------------------------------------

def test_a_note_keeps_its_session_over_a_rename_and_loses_it_when_deleted(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    rel = wiki_fs.new_page(project, "", "매출", "본문")
    _, transcript = plant(project, "wiki", rel, tmp_path)
    moved = wiki_fs.rename(project, rel, "page", "매출액")
    moved = moved["path"] if isinstance(moved, dict) else moved
    assert moved != rel and entry(project, "wiki", rel) is None
    assert entry(project, "wiki", moved)["unit_id"] == moved and transcript.exists()
    wiki_fs.delete(project, moved, "page")
    assert entry(project, "wiki", moved) is None and not transcript.exists()


def test_a_new_note_is_kept_under_the_job_and_follows_the_note_the_moment_it_is_saved(synced, monkeypatch, tmp_path):
    project = Project(synced.workspace / "shop")
    seen, planted = [], {}

    async def propose(project, choice, given, on_stage=None, store=None, **more):
        unit = keepsession.current()
        seen.append(unit)
        if given["ask"] == "저장":  # a turn of the job's session, as an answered call leaves it
            planted["kept"] = plant(project, "wiki", unit.unit_id, tmp_path)[1]
            return {"mode": "new", "title": "새 글 " + unit.unit_id, "text": "본문", "summary": "요약"}
        planted["gone"] = plant(project, "wiki", unit.unit_id, tmp_path)[1]
        raise backends.BackendError("모델이 답하지 않았습니다.")

    monkeypatch.setattr(wiki_ai, "propose", propose)
    monkeypatch.setattr(backends, "status_of", lambda *a, **k: {"ready": True, "reason": None})
    ai = "/api/projects/shop/wiki/ai"

    def job(ask):
        assert post(synced, ai, {"mode": "new", "ask": ask, "evidence": False, "replace": True}).status_code == 202
        for _ in range(300):
            found = synced.get(ai).json()["jobs"][-1]
            if not found["running"]:
                return found
        raise AssertionError("still running")

    saved = job("저장")  # a new note is on the disk at once: its session goes on under the note's path
    assert (seen[-1].kind, seen[-1].unit_id) == ("wiki", saved["id"])
    rel = saved["result"]["saved"]["path"]
    assert entry(project, "wiki", saved["id"]) is None and entry(project, "wiki", rel) and planted["kept"].exists()

    failed = job("실패")  # nothing was saved: forgetting the job drops its session
    assert failed["error"] and entry(project, "wiki", failed["id"])
    assert post(synced, ai + "/cancel", {"id": failed["id"]}).status_code == 200
    assert entry(project, "wiki", failed["id"]) is None and not planted["gone"].exists()


# --- 깊이 조사 ---------------------------------------------------------------------------------------

def test_research_writing_calls_are_the_unit_and_sub_questions_are_not(shop, monkeypatch, tmp_path):
    seen = []

    async def complete(*args, **kwargs):
        seen.append(("write", keepsession.current()))
        return "글"

    async def answer(*args, **kwargs):
        seen.append(("sub", keepsession.current()))
        return None, "없음"

    monkeypatch.setattr(backends, "complete", complete)
    monkeypatch.setattr(web, "answer", answer)
    monkeypatch.setattr(research, "connection", lambda purpose: backends.Choice("claude_code", None, "saved"))

    class Store:
        id = "r1"

    engine = research.Engine.__new__(research.Engine)
    engine.project, engine.store, engine.models, engine.prompts = shop, Store(), research.MODELS, []
    engine.writing = None
    engine.language = research.document_language.Guard("질문", project=shop)
    engine.call = lambda: None
    engine.note_reply = lambda reply: None
    engine.meter, engine.text_times = research.perf.Meter(slots=1), []   # the speed branch's meter of a writing call

    async def both():
        await engine.text("research", "짧은 글")
        with keepsession.unit(shop, "research", "r1"):  # even inside one, a sub-question is not part of it
            await research.MODELS.run("research", project=shop, prompt="?", tools=True)

    asyncio.run(both())
    assert seen[0][0] == "write" and (seen[0][1].kind, seen[0][1].unit_id) == ("research", "r1")
    assert seen[1] == ("sub", None)


def test_deleting_a_research_drops_its_session(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    rid = research.new_store(project, None, "무엇?").id
    _, transcript = plant(project, "research", rid, tmp_path)
    research.delete(project, rid)
    assert entry(project, "research", rid) is None and not transcript.exists()


# --- the settings routes and the lifecycle ----------------------------------------------------------

def test_settings_routes(synced, tmp_path):
    project = Project(synced.workspace / "shop")
    url = "/api/settings/sessions"
    _, transcript = plant(project, "chat", "c1111111111", tmp_path)
    shown = synced.get(url).json()
    assert shown["count"] == 1 and shown["bytes"] > 0 and shown["setting"] == keepsession.DEFAULTS
    assert shown["pool"]["count"] == 0

    assert post(synced, url + "/stop").json()["count"] == 1
    with keepsession.hold(project, keepsession.unit_key("chat", "c1111111111")):  # a turn going on
        assert post(synced, url + "/clear").status_code == 409
        assert post(synced, "/api/settings", {"keep_session": {"on": False}}, "PUT").status_code == 409
    done = post(synced, url + "/clear").json()
    assert done["count"] == 0 and done["cleared"]["sessions"] == 1 and not transcript.exists()

    assert post(synced, "/api/settings", {"keep_session": {"servers": 3, "idle_min": 0}}, "PUT").status_code == 200
    assert synced.get(url).json()["setting"] == {**keepsession.DEFAULTS, "servers": 3, "idle_min": 0}
    assert post(synced, "/api/settings", {"keep_session": {"servers": 99}}, "PUT").status_code == 400
    _, transcript = plant(project, "chat", "c2222222222", tmp_path)
    assert post(synced, "/api/settings", {"keep_session": {"on": False}}, "PUT").status_code == 200
    assert not transcript.exists() and synced.get(url).json()["count"] == 0  # off also clears


def test_the_app_sweeps_at_start_and_closes_the_servers_at_the_end(tmp_path, monkeypatch):
    project = Project(tmp_path / "p")
    project.init()
    old = datetime.now() - timedelta(days=30)
    _, stale = plant(project, "chat", "c1111111111", tmp_path, now=old)
    _, fresh = plant(project, "chat", "c2222222222", tmp_path)
    closed = []
    monkeypatch.setattr(keepsession_run, "shutdown", lambda: closed.append(True))
    with client(tmp_path / "ws") as c:
        for _ in range(100):
            if not stale.exists():
                break
            c.get("/api/status")
    assert not stale.exists() and fresh.exists() and closed


# --- nothing of it travels ------------------------------------------------------------------------

def test_backup_export_and_share_hold_no_session(tmp_path):
    project = Project(tmp_path / "shop")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.append(cid, {"id": "e1", "question": "?", "text": "답", "at": "2026-01-01T00:00:00"})
    plant(project, "chat", cid, tmp_path)
    assert keepsession.area(project).is_relative_to(account.folder() / "sessions")
    assert not keepsession.area(project).is_relative_to(project.root)

    for made in (backup._members(project, True), backup._members(project, True, set(backup.EXPORT_OPTIONS))):
        assert made and not any("sessions" in name.split("/") for name, _, _ in made)
    for kind, options in (("manual", None), ("export", set(backup.EXPORT_OPTIONS))):
        path = backup.create(project, kind, True, options)
        path = path if not isinstance(path, dict) else path["path"]
        files = list(tmp_path.rglob("*.zip"))
        assert files
        for file in files:
            with zipfile.ZipFile(file) as archive:
                assert not any("sessions" in name.split("/") for name in archive.namelist())
                assert not any(MARK.encode() in archive.read(name) for name in archive.namelist())
    shared = chat_share.build(project, cid)
    assert MARK not in str(shared) and (not isinstance(shared, bytes) or MARK.encode() not in shared)
