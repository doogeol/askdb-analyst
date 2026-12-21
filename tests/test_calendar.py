"""Calendar edits are project-scoped. Activity comes from existing records, never invented file creation times."""
import datetime as dt
import os

import pytest

from askdb import chats, planner, statlog
from askdb.config import Project
from test_wiki import client, post, project  # noqa: F401

API = "/api/projects/shop/calendar"
SPAN = "?start=2028-02-01&end=2028-02-29"
DATA = {"title": "출시 준비", "kind": "project", "start": "2028-01-30", "end": "2028-03-03",
        "time": "09:30", "status": "active", "memo": "검증"}


def test_span_and_conflicts(project):
    with client(project.root.parent) as c:
        saved = post(c, API, DATA)
        assert saved.status_code == 200, saved.text
        item = saved.json()
        assert c.get(API + SPAN).json()["entries"] == [item]
        assert not c.get(API + "?start=2028-03-04&end=2028-03-20").json()["entries"]
        updated = post(c, API, {**item, "status": "done"}).json()
        assert updated["status"] == "done"
        assert post(c, API, item).status_code == 409
        assert post(c, API, {"delete": True, "id": item["id"], "rev": item["rev"]}).status_code == 409
        assert post(c, API, {"delete": True, "id": item["id"], "rev": updated["rev"]}).status_code == 200
        assert not c.get(API + SPAN).json()["entries"]
    if os.name != "nt":
        assert (project.local / "calendar.json").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("bad", [{"start": "2028-02-30"}, {"end": "2027-12-31"}, {"time": "25:60"},
                                  {"title": "   "}, {"kind": "wiki"}, {"id": "../"}, {"memo": []},
                                  {"status": "closed"}, {"end": None}, {"path": "/file"}])
def test_rejects_bad_edits(tmp_path, bad):
    p = Project(tmp_path / "p")
    p.init()
    with pytest.raises(ValueError):
        planner.change(p, {**DATA, **bad})
    assert not (p.local / "calendar.json").exists()


def test_history_preserves_chat_start_and_wiki_events(project):
    store = chats.ChatStore(project)
    chat = store.create("chat", None, "기획")
    (project.wiki / "노트").mkdir(parents=True, exist_ok=True)
    (project.wiki / "노트/기록.md").write_text("# 기록\n비공개 본문", encoding="utf8")
    statlog.emit(project, "wiki.new", name="노트/기록.md")
    statlog.emit(project, "wiki.save", name="노트/기록.md")
    today = dt.date.today().isoformat()
    rows = planner.read(project, today, today)["entries"]
    assert any(e.get("chat") == chat["id"] and e["time"] == chat["created_at"][11:16] for e in rows)
    assert {e["kind"] for e in rows if e.get("path") == "노트/기록.md"} >= {"created", "edited"}
    assert "비공개 본문" not in str(rows)
    statlog.configure(project, enabled=False, clear=True)
    assert any(e.get("chat") == chat["id"] for e in planner.read(project, today, today)["entries"])


def test_no_overwrite_of_damaged_calendar(project):
    project.local.mkdir(exist_ok=True)
    path = project.local / "calendar.json"
    path.write_text("bad", encoding="utf8")
    with pytest.raises(OSError):
        planner.change(project, DATA)
    assert path.read_text() == "bad"


def test_postit_and_calendar_share_one_record(project):
    with client(project.root.parent) as c:
        note = {**DATA, "kind": "sticky", "start": "", "end": "", "time": "", "color": "mint", "pinned": True}
        saved = post(c, API, note).json()
        assert c.get(API + "?view=stickies").json()["entries"] == [saved]
        assert not c.get(API + SPAN).json()["entries"]
        dated = post(c, API, {**saved, "start": "2028-02-29", "end": "2028-02-29"}).json()
        assert c.get(API + SPAN).json()["entries"] == [dated]
        assert c.get(API + "?view=stickies").json()["entries"] == [dated]
        assert post(c, API, {**dated, "color": "url(bad)"}).status_code == 400
        assert post(c, API, {**dated, "pinned": 1}).status_code == 400
        assert post(c, API, {**saved, "memo": "outdated"}).status_code == 409
        assert post(c, API, {"id": dated["id"], "rev": dated["rev"], "delete": True}).status_code == 200
        assert not c.get(API + "?view=stickies").json()["entries"]
        assert not c.get(API + SPAN).json()["entries"]


def test_private_calendar_roundtrip_only_in_backup(tmp_path):
    import zipfile
    from askdb import backup, chat_share

    p = Project(tmp_path / "shop")
    p.init()
    store = chats.ChatStore(p)
    cid = store.create("chat", None, "공개할 대화")["id"]
    store.append(cid, {"id": "e1", "question": "?", "text": "내용", "at": "2026-01-01T00:00:00"})
    marker = "calendar-private-text-457"
    saved = planner.change(p, {**DATA, "memo": marker, "kind": "sticky", "color": "rose", "pinned": False})
    plan = planner.change(p, {**DATA, "title": marker})
    archive = backup.create(p, "manual")
    with zipfile.ZipFile(archive) as content:
        assert marker.encode() in content.read("shop/local/calendar.json")
    backup.restore(tmp_path, archive.name, "restored")
    restored = Project(tmp_path / "restored")
    assert planner.notes(restored)["entries"] == [saved]
    assert plan in planner.read(restored, "2028-02-01", "2028-02-29")["entries"]
    with zipfile.ZipFile(backup.create(p, "export", True)) as bundle:
        assert not any(marker.encode() in bundle.read(name) for name in bundle.namelist())
    assert marker not in str(chat_share.build(p, cid))


def test_first_calendar_when_a_missing_file_looks_like_a_link(project, monkeypatch):
    from askdb import osdep

    original = osdep.is_link
    monkeypatch.setattr(osdep, "is_link", lambda p: not os.path.lexists(p) or original(p))
    assert planner.notes(project) == {"entries": []}
    saved = planner.change(project, DATA)
    assert saved in planner.read(project, DATA["start"], DATA["end"])["entries"]
