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
    pic, raw = screenshot()
    saved = planner.change(p, {**NOTE, "memo": marker, "attachments": [TABLE, pic]})
    ident = saved["attachments"][1]["id"]
    plan = planner.change(p, {**DATA, "title": marker})
    archive = backup.create(p, "manual")
    with zipfile.ZipFile(archive) as content:
        assert marker.encode() in content.read("shop/local/calendar.json")
    backup.restore(tmp_path, archive.name, "restored")
    restored = Project(tmp_path / "restored")
    assert planner.notes(restored)["entries"] == [saved]
    assert planner.image(restored, ident) == (raw, "image/png")
    assert plan in planner.read(restored, "2028-02-01", "2028-02-29")["entries"]
    with zipfile.ZipFile(backup.create(p, "export", True)) as bundle:
        assert not any(marker.encode() in bundle.read(name) for name in bundle.namelist())
        assert not any("calendar-images/" in name for name in bundle.namelist())
    assert marker not in str(chat_share.build(p, cid))


def test_first_calendar_when_a_missing_file_looks_like_a_link(project, monkeypatch):
    from askdb import osdep

    original = osdep.is_link
    monkeypatch.setattr(osdep, "is_link", lambda p: not os.path.lexists(p) or original(p))
    assert planner.notes(project) == {"entries": []}
    saved = planner.change(project, DATA)
    assert saved in planner.read(project, DATA["start"], DATA["end"])["entries"]


NOTE = {**DATA, "kind": "sticky", "color": "sky", "pinned": False}
TABLE = {"type": "table", "rows": [["월", "실적"], [" 1월 ", "001"], ["빈 칸", ""], ["수식", "=1+2"]]}


def screenshot(kind="png", large=False):
    import base64
    import io

    from PIL import Image
    image = Image.frombytes("RGB", (200, 200), os.urandom(120000)) if large else Image.new("RGB", (12, 9), "red")
    out = io.BytesIO()
    image.save(out, kind)
    raw = out.getvalue()
    return {"type": "image", "name": "캡처." + kind, "data": "data:image/" + kind + ";base64," +
            base64.b64encode(raw).decode()}, raw


@pytest.mark.parametrize("kind", ["png", "jpeg", "webp"])
def test_sticky_attachments_roundtrip_and_remove(project, kind):
    pic, raw = screenshot(kind, large=True)
    with client(project.root.parent) as c:
        reply = post(c, API, {**NOTE, "attachments": [pic, TABLE]})
        assert reply.status_code == 200, reply.text
        saved = reply.json()
        image, table = saved["attachments"]
        assert table == TABLE and image["name"] == pic["name"] and image["type"] == "image"
        assert "data" not in image and pic["data"] not in (project.local / "calendar.json").read_text("utf8")
        url = API + "/images/" + image["id"]
        got = c.get(url)
        assert got.content == raw and got.headers["content-type"] == "image/" + kind
        assert "no-store" in got.headers["cache-control"] and got.headers["x-content-type-options"] == "nosniff"
        assert c.get(API + "?view=stickies").json()["entries"] == [saved]
        assert c.get(API + SPAN).json()["entries"] == [saved]
        pinned = post(c, API, {**saved, "pinned": True}).json()
        del pinned["attachments"]  # a client that only knows about dates
        dated = post(c, API, {**pinned, "start": "2028-02-04"}).json()
        assert dated["attachments"] == saved["attachments"]
        assert post(c, API, {**saved, "attachments": []}).status_code == 409
        assert post(c, API, {**NOTE, "attachments": [image]}).status_code == 400  # no arbitrary reference
        second = post(c, API, {**NOTE, "attachments": [pic]}).json()
        assert post(c, API, {**dated, "attachments": []}).status_code == 200
        assert c.get(url).content == raw  # the second sticky still keeps the same screenshot
        assert post(c, API, {"id": second["id"], "rev": second["rev"], "delete": True}).status_code == 200
        assert c.get(url).status_code == 404
        assert not list((project.local / "calendar-images").iterdir())


def test_sticky_attachments_limits_and_ownership(project, monkeypatch):
    pic, raw = screenshot()
    bogus = [{"type": "image", "data": "data:image/png;base64,AAAA"}, {**pic, "name": "../a.png"},
             {**pic, "id": "../x"}, {**pic, "data": pic["data"].replace("image/png", "image/jpeg")},
             {"type": "table", "rows": [[1]]}, {"type": "table", "rows": [["x"] * 31]},
             {"type": "table", "rows": [["x"]] * 201}, {"type": "table", "rows": [["x" * 2001]]},
             {"type": "table", "rows": [["x" * 2000]] * 51}, {"type": "html", "text": "x"}]
    with client(project.root.parent) as c:
        assert post(c, API, {**DATA, "attachments": [pic]}).status_code == 400
        for attachments in ([[pic, item] for item in bogus] + [[pic] * 7, "text", None]):
            assert post(c, API, {**NOTE, "attachments": attachments}).status_code == 400
        assert c.get(API + "/images/" + "0" * 64).status_code == 404
        assert c.get(API + "/images/calendar.json").status_code == 404
        assert not (project.local / "calendar.json").exists()
        assert not list((project.local / "calendar-images").glob("*"))
        monkeypatch.setattr(planner, "IMAGE_TOTAL", len(raw) * 2 - 1)
        assert post(c, API, {**NOTE, "attachments": [pic, pic]}).status_code in (400, 413)
        monkeypatch.setattr(planner, "IMAGE_BYTES", len(raw) - 1)
        assert post(c, API, {**NOTE, "attachments": [pic]}).status_code in (400, 413)


def test_sticky_images_rollback_and_links(project, monkeypatch, tmp_path):
    pic, raw = screenshot()
    original = statlog._private

    def failure(path, data):
        if path.name == "calendar.json":
            raise OSError("disk full")
        original(path, data)

    monkeypatch.setattr(statlog, "_private", failure)
    with pytest.raises(OSError):
        planner.change(project, {**NOTE, "attachments": [pic]})
    assert not list((project.local / "calendar-images").glob("*"))
    monkeypatch.setattr(statlog, "_private", original)
    saved = planner.change(project, {**NOTE, "attachments": [pic]})
    ident = saved["attachments"][0]["id"]
    file = project.local / "calendar-images" / ident
    outside = tmp_path / "external"
    outside.write_bytes(raw)
    file.unlink()
    try:
        file.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    with client(project.root.parent) as c:
        assert c.get(API + "/images/" + ident).status_code == 404
        assert post(c, API, {**NOTE, "attachments": [pic]}).status_code == 409
    assert outside.read_bytes() == raw


def test_sticky_images_require_local_authorized_project_and_read_current_references(project, monkeypatch):
    from askdb import web
    from test_wiki import PORT

    pic, raw = screenshot()
    saved = planner.change(project, {**NOTE, "attachments": [pic]})
    ident = saved["attachments"][0]["id"]
    url = API + "/images/" + ident
    with client(project.root.parent) as c:
        assert c.get(url).content == raw
        with monkeypatch.context() as m:  # an authenticated LAN request still must not read these files
            m.setattr(web.Guard, "from_elsewhere", lambda self, scope: False)
            m.setattr(web.lanaccess, "arrived_locally", lambda scope: False)
            assert c.get(url).status_code == 403
            assert post(c, API, {**NOTE, "attachments": [pic]}).status_code == 403
        other = Project(project.root.parent / "other")
        other.init()
        assert c.get(url.replace("/shop/", "/other/")).status_code == 404
        folder = project.local / "calendar-images"
        (folder / ident).write_bytes(b"not an image")
        assert c.get(url).status_code == 404
        (folder / ident).write_bytes(raw)
        planner.change(project, {**saved, "attachments": []})
        (folder / ident).write_bytes(raw)  # simulate a Windows file that could not be removed
        assert c.get(url).status_code == 404
        c.cookies.delete(f"askdb_{PORT}")
        assert c.get(url).status_code == 401


def test_sticky_images_do_not_reparse_all_tables_for_each_preview(project, monkeypatch):
    pics = [screenshot(kind)[0] for kind in ("png", "jpeg", "webp")]
    saved = planner.change(project, {**NOTE, "attachments": [*pics, TABLE]})
    checked = planner._checked
    seen = []

    def count(*args, **kwargs):
        seen.append(1)
        return checked(*args, **kwargs)

    monkeypatch.setattr(planner, "_checked", count)
    for part in saved["attachments"][:3]:
        planner.image(project, part["id"])
    assert len(seen) == 1
