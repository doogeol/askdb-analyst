"""Backup, restore and the version move (design v07 section 8)."""
import asyncio
import io
import json
import os
import shutil
import stat
import threading
import time
import zipfile
from types import SimpleNamespace as NS

import pytest

from askdb import __version__, backup, categories, chats, sources, uploads, web
from askdb.config import Project
from test_web import client, post

NAME = "shop-20260101-000000-manual.zip"


def filled(workspace, name="shop") -> Project:
    """A project with everything a backup holds and everything it leaves out."""
    p = Project(workspace / name)
    p.init()
    sources.add(p, "", "docs", kind="files")
    source = p.load()["sources"][0]
    text = "# 안내\n내용\n".encode()
    uploads.store(p, source, "폴더/안내.md", io.BytesIO(text), len(text))
    node, _ = categories.create(p, "영업", None)
    categories.assign(p, "docs", node["id"])
    store = chats.ChatStore(p)
    cid = store.create("chat", None)["id"]
    store.append(cid, {"id": "q1", "question": "매출은?", "at": "2026-01-01T00:00:00", "text": "100", "sql": []})
    for rel, data in {"semantic/generated.yml": "a: 1\n", "evals.yml": "cases: []\n", "local/autosync.json": "{}",
                      "wiki/.gitignore": "*\n", "wiki/page.md": "# 쪽\n", "artifacts/report.pptx": "deck",
                      "warehouse.duckdb": "db", "repos/r/file": "x", "sites/s/page": "x",
                      "chats/half.tmp": "x", "chats/.git/config": "x", "uploads/.tmp/part": "x",
                      "notes.txt": "mine"}.items():
        path = p.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
    if os.name != "nt":
        (p.root / "chats" / "link").symlink_to(p.root / "project.yaml")
        (p.root / "semantic" / "folder_link").symlink_to(p.root / "repos")
    return p


def tree(root) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file() and not path.is_symlink()}


def kept(files: dict, reports: bool = False) -> dict:
    """The part of a project's files that a backup holds."""
    gone = ("warehouse.duckdb", "repos/", "sites/", "notes.txt", "chats/half.tmp", "chats/.git/", "uploads/.tmp/")
    return {rel: data for rel, data in files.items()
            if not rel.startswith(gone) and (reports or not rel.startswith("artifacts/"))}


def join_threads() -> None:
    for thread in threading.enumerate():
        if thread.name == "askdb-backup":
            thread.join(30)


@pytest.mark.parametrize("reports", [False, True])
def test_round_trip_restores_byte_for_byte(tmp_path, reports):
    p = filled(tmp_path)
    before = tree(p.root)
    path = backup.create(p, "manual", reports)
    assert path.parent == tmp_path / "_backups" and backup.FILE_NAME.fullmatch(path.name)
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist()[0] == "askdb-backup.json"
        manifest = json.loads(archive.read("askdb-backup.json"))
        assert all(info.compress_type == zipfile.ZIP_DEFLATED for info in archive.infolist())
    assert manifest["format"] == 1 and manifest["project"] == "shop" and manifest["kind"] == "manual"
    assert manifest["askdb"] == __version__ and manifest["sources"] == [{"name": "docs", "type": "files"}]
    assert manifest["files"] == len(kept(before, reports))
    assert not list((tmp_path / "_backups").glob("*.tmp"))
    backup.restore(tmp_path, path.name, "복사본")
    assert tree(tmp_path / "복사본") == kept(before, reports)
    assert not (tmp_path / "복사본" / "chats" / "link").exists()
    assert not (tmp_path / "복사본" / "semantic" / "folder_link").exists()
    assert not list(tmp_path.glob(".restore-*"))
    assert tree(p.root) == before


# --- what restore refuses -----------------------------------------------------------------------

def craft(workspace, members, manifest=None, name=NAME, compression=zipfile.ZIP_DEFLATED):
    folder = workspace / "_backups"
    folder.mkdir(exist_ok=True)
    if manifest is None:
        manifest = {"format": 1, "project": "shop"}
    with zipfile.ZipFile(folder / name, "w", compression) as archive:
        if manifest is not False:
            archive.writestr("askdb-backup.json", manifest if isinstance(manifest, str) else json.dumps(manifest))
        for member, data in members:
            if isinstance(member, str) and "\\" in member:  # on Windows ZipInfo() would store it as "/"
                name_stored, member = member, zipfile.ZipInfo()
                member.filename, member.compress_type = name_stored, compression
            archive.writestr(member, data)
    return folder / name


def patch_central(path, member: str, offset: int, value: bytes) -> None:
    """Change one field of a member's central directory header."""
    data = bytearray(path.read_bytes())
    at = data.find(b"PK\x01\x02")
    while at >= 0:
        length = int.from_bytes(data[at + 28:at + 30], "little")
        if data[at + 46:at + 46 + length] == member.encode():
            data[at + offset:at + offset + len(value)] = value
            path.write_bytes(bytes(data))
            return
        at = data.find(b"PK\x01\x02", at + 4)
    raise AssertionError(member)


GOOD = [("shop/project.yaml", "sources: []\n")]


def refused(workspace, file=NAME, name="new"):
    before = sorted(os.listdir(workspace))
    with pytest.raises((backup.BackupError, zipfile.BadZipFile)) as caught:
        backup.restore(workspace, file, name)
    assert sorted(os.listdir(workspace)) == before  # nothing written, no `.restore-*` left
    return caught.value


def test_a_crafted_good_backup_restores(tmp_path):
    craft(tmp_path, [*GOOD, ("shop/chats/index.json", "{}")])
    backup.restore(tmp_path, NAME, "new")
    assert sorted(tree(tmp_path / "new")) == ["chats/index.json", "project.yaml"]


@pytest.mark.parametrize("member", [
    "shop/chats/../../evil", "shop/../evil", "../evil", "/etc/evil", "/shop/chats/x", "C:/evil", "shop/chats/C:x",
    "shop/chats/a\\b", "shop/chats//x", "shop/chats/./x", "shop/chats/x/", "shop/chats/CON", "shop/uploads/nul.txt",
    "shop/chats/dot.", "shop/chats/a<b", "shop/chats/.git/config", "shop/uploads/.tmp/x",  # path rules
    "shop/repos/r", "shop/sites/s", "shop/warehouse.duckdb", "shop/notes.txt", "shop/chats", "shop/project.yaml/x",
    "other/project.yaml", "project.yaml",  # outside the allowed top level
])
def test_restore_refuses_a_member(tmp_path, member):
    craft(tmp_path, [*GOOD, (member, "x")])
    refused(tmp_path)


def test_restore_refuses_a_link(tmp_path):
    info = zipfile.ZipInfo("shop/chats/link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    craft(tmp_path, [*GOOD, (info, "/etc/passwd")])
    assert "링크" in str(refused(tmp_path))


def test_restore_refuses_an_encrypted_member_and_other_compressions(tmp_path):
    path = craft(tmp_path, [*GOOD, ("shop/chats/x", "x")])
    patch_central(path, "shop/chats/x", 8, b"\x01\x00")
    assert "암호" in str(refused(tmp_path))
    craft(tmp_path, GOOD, compression=zipfile.ZIP_BZIP2)
    assert "압축" in str(refused(tmp_path))


def test_restore_refuses_a_member_longer_than_declared(tmp_path):
    path = craft(tmp_path, [*GOOD, ("shop/chats/x", "y" * 5000)])
    patch_central(path, "shop/chats/x", 24, (10).to_bytes(4, "little"))
    refused(tmp_path)


@pytest.mark.parametrize("manifest", [
    False, "not json", "[]", {"format": 2, "project": "shop"}, {"format": True, "project": "shop"},
    {"project": "shop"}, {"format": 1, "project": "../x"}, {"format": 1}, {"format": 1, "project": "else"}])
def test_restore_refuses_a_bad_manifest(tmp_path, manifest):
    craft(tmp_path, GOOD, manifest=manifest)
    refused(tmp_path)


def test_restore_refuses_what_is_no_project_or_no_zip(tmp_path):
    craft(tmp_path, [("shop/chats/x", "x")])
    assert "project.yaml" in str(refused(tmp_path))
    (tmp_path / "_backups" / NAME).write_bytes(b"not a zip")
    refused(tmp_path)


def test_restore_limits_members_and_disk(tmp_path, monkeypatch):
    craft(tmp_path, GOOD)
    monkeypatch.setattr(backup, "MAX_MEMBERS", 1)
    assert "항목" in str(refused(tmp_path))
    monkeypatch.undo()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: NS(free=backup.MIN_FREE + 5))
    assert "디스크" in str(refused(tmp_path))


def test_restore_makes_a_new_project_with_a_listed_file_only(tmp_path):
    craft(tmp_path, GOOD)
    (tmp_path / "taken").mkdir()  # even an empty folder is not replaced
    assert refused(tmp_path, name="taken").code == "exists"
    for name in ("..", "a/b", "con", "_backups", ".restore-x", "", "x" * 65):
        assert refused(tmp_path, name=name).code == "bad_name", name
    for file in ("../_backups/" + NAME, str(tmp_path / "_backups" / NAME), "other.zip"):
        assert refused(tmp_path, file=file).code == "not_found", file


# --- retention ----------------------------------------------------------------------------------

def test_retention_keeps_manual_and_the_newest_five_of_the_others(tmp_path):
    p = Project(tmp_path / "shop")
    p.init()
    other = Project(tmp_path / "shop-2")
    other.init()
    backup.create(other, "auto")
    made = {kind: [backup.create(p, kind).name for _ in range(7)] for kind in ("manual", "auto", "upgrade")}
    left = {item["file"] for item in backup.list_backups(tmp_path)}
    assert left >= set(made["manual"])
    for kind in ("auto", "upgrade"):
        assert [name in left for name in made[kind]] == [False] * 2 + [True] * 5, kind
    assert [item["kind"] for item in backup.list_backups(tmp_path) if item["project"] == "shop-2"] == ["auto"]
    with pytest.raises(backup.BackupError) as caught:
        backup.delete(tmp_path, made["auto"][-1])
    assert caught.value.code == "not_manual"
    backup.delete(tmp_path, made["manual"][0])
    assert not (tmp_path / "_backups" / made["manual"][0]).exists()


def test_a_failed_backup_leaves_no_file(tmp_path, monkeypatch):
    p = Project(tmp_path / "shop")
    p.init()

    def full(self, *args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(zipfile.ZipFile, "write", full)
    with pytest.raises(OSError):
        backup.create(p, "manual")
    assert os.listdir(tmp_path / "_backups") == []


# --- the version move ---------------------------------------------------------------------------

def record(p) -> dict:
    return json.loads((p.local / "version.json").read_text(encoding="utf-8"))


def upgrades(p) -> int:
    return sum(item["kind"] == "upgrade" for item in backup.list_backups(p.backups.parent))


def opened(p) -> dict:
    result = backup.on_open(p)
    join_threads()
    return result


def test_a_new_project_is_recorded_without_a_backup(tmp_path):
    p = Project(tmp_path / "shop")
    p.init()
    assert opened(p) == {}
    assert record(p) == {"askdb": __version__, "format": 7}
    assert (p.local / ".gitignore").read_text() == "*\n"
    assert not p.backups.exists()


def test_the_upgrade_backup_is_made_once_and_before_the_record(tmp_path, monkeypatch):
    p = filled(tmp_path)  # conversations, and no version.json: made by 0.6
    real, seen = backup.create, []

    def create(project, kind, *args):
        seen.append((kind, (p.local / "version.json").exists()))
        return real(project, kind, *args)

    monkeypatch.setattr(backup, "create", create)
    assert opened(p) == {} and opened(p) == {}
    assert seen == [("upgrade", False)] and upgrades(p) == 1
    assert record(p)["askdb"] == __version__
    monkeypatch.setattr(backup, "__version__", "9.9.9")
    opened(p)
    opened(p)
    assert upgrades(p) == 2 and record(p)["askdb"] == "9.9.9"


def test_a_failed_upgrade_backup_is_tried_again(tmp_path, monkeypatch):
    p = filled(tmp_path)

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr(backup, "create", fail)
    opened(p)
    assert not (p.local / "version.json").exists()
    monkeypatch.undo()
    opened(p)
    assert upgrades(p) == 1 and record(p)["askdb"] == __version__


def test_a_newer_format_raises_the_banner_and_stays_recorded(tmp_path):
    p = Project(tmp_path / "shop")
    p.init()
    p.local.mkdir()
    (p.local / "version.json").write_text('{"askdb": "1.2.0", "format": 8}', encoding="utf-8")
    flag = {"newer_format": {"folder": str(tmp_path / "_backups")}}
    assert opened(p) == flag
    assert upgrades(p) == 1 and record(p) == {"askdb": __version__, "format": 8}
    assert opened(p) == flag and upgrades(p) == 1


# --- automatic ----------------------------------------------------------------------------------

def test_auto_backup_is_due_by_its_setting(tmp_path):
    p = Project(tmp_path / "shop")
    p.init()
    assert backup.every(p) == "weekly" and backup.due(p)
    path = backup.create(p, "auto")
    assert not backup.due(p)
    two_days_ago = time.strftime(backup.STAMP, time.localtime(time.time() - 2 * 86400))
    path.rename(path.with_name(f"shop-{two_days_ago}-auto.zip"))
    assert not backup.due(p)
    backup.set_every(p, "daily")
    assert backup.due(p)
    backup.set_every(p, "off")
    assert not backup.due(p)
    (p.local / "backup.json").write_text("{broken", encoding="utf-8")
    assert backup.every(p) == "weekly"


def test_the_auto_pass_makes_one_when_due_and_not_during_a_sync(tmp_path, monkeypatch):
    p = Project(tmp_path / "shop")
    p.init()
    ctx, hub = NS(blocking=web.blocking), web.Hub()

    def run():
        asyncio.run(backup.auto_pass(ctx, p, hub))
        join_threads()
        return [item["kind"] for item in backup.list_backups(tmp_path)]

    hub.sync["running"] = True
    assert run() == []
    hub.sync["running"] = False
    assert run() == ["auto"] and run() == ["auto"]
    assert hub.backup["running"] is False and hub.backup["file"].endswith("-auto.zip")

    (tmp_path / "_backups" / hub.backup["file"]).unlink()
    monkeypatch.setattr(backup, "create", lambda *a: (_ for _ in ()).throw(OSError(28, "full")))
    assert run() == [] and "full" in hub.backup["error"]
    monkeypatch.undo()
    assert run() == []  # not again at once after a failure


# --- routes -------------------------------------------------------------------------------------

def settle(c, path, key=None):
    for _ in range(600):
        found = c.get(path).json()
        if not (found[key] if key else found)["running"]:
            return found
        time.sleep(0.01)
    raise AssertionError("still running")


def test_routes_back_up_and_restore_a_project_that_opens(tmp_path):
    filled(tmp_path)
    replies = []
    with client(tmp_path) as c:
        original = c.get("/api/projects/shop").json()
        join_threads()  # the upgrade backup of the first opening
        conversations = c.get("/api/projects/shop/chats").json()["nodes"]
        assert c.get("/api/projects/shop/backup").json() == {"running": False, "file": None, "error": None}
        assert post(c, "/api/projects/shop/backup", {"with_reports": "no"}).status_code == 400
        assert post(c, "/api/projects/shop/backup", {"with_reports": False}).status_code == 202
        done = settle(c, "/api/projects/shop/backup")
        assert done["error"] is None and done["file"].endswith("-manual.zip")

        listed = c.get("/api/backups")
        replies.append(listed)
        assert listed.json()["folder"] == str(tmp_path / "_backups")
        item = next(i for i in listed.json()["backups"] if i["file"] == done["file"])
        assert item["project"] == "shop" and item["kind"] == "manual" and item["askdb"] == __version__
        assert item["bytes"] == (tmp_path / "_backups" / done["file"]).stat().st_size

        reply = post(c, "/api/backups/restore", {"file": done["file"], "name": "되살림"})
        replies.append(reply)
        assert reply.status_code == 202, reply.text
        state = settle(c, "/api/backups", "restore")["restore"]
        assert state["error"] is None and state["name"] == "되살림"

        restored = c.get("/api/projects/되살림").json()
        join_threads()
        assert restored["warehouse"]["exists"] is False  # it asks for a sync
        assert restored["sources"] == original["sources"]  # category and bundle size included
        assert c.get("/api/projects/되살림/chats").json()["nodes"] == conversations
        cid = conversations[0]["id"]
        assert c.get(f"/api/projects/되살림/chats/{cid}").json()["entries"][0]["question"] == "매출은?"
        categories_of = [c.get(f"/api/projects/{n}/categories").json()["sources"] for n in ("shop", "되살림")]
        assert categories_of[0] == categories_of[1] != {}
        files = c.get("/api/projects/되살림/sources/docs/files").json()["files"]
        assert [f["path"] for f in files] == ["폴더/안내.md"]
        assert post(c, "/api/projects/되살림/sync", {"pull": False}).status_code == 202
        for _ in range(1200):
            found = c.get("/api/projects/되살림").json()
            if found["busy"] != "sync":
                break
            time.sleep(0.05)
        assert found["sync"]["error"] is None and found["warehouse"]["exists"]

        for path in ("/api/projects/shop/backup", "/api/projects/shop/backup/auto"):
            replies.append(c.get(path))
        replies.append(post(c, "/api/projects/shop/backup", {}))
        settle(c, "/api/projects/shop/backup")
        for reply in replies:  # no route returns the bytes of a backup
            assert reply.headers["content-type"] == "application/json" and b"PK\x03\x04" not in reply.content
        for path in (f"/_backups/{done['file']}", f"/static/../_backups/{done['file']}",
                     f"/api/backups/{done['file']}"):
            assert c.get(path).status_code == 404, path


def test_routes_refuse(tmp_path):
    p = Project(tmp_path / "shop")
    p.init()
    auto = backup.create(p, "auto").name
    manual = backup.create(p, "manual").name
    (tmp_path / "outside.zip").write_bytes((tmp_path / "_backups" / manual).read_bytes())
    with client(tmp_path) as c:
        for file in ("../outside.zip", str(tmp_path / "outside.zip"), "nothing.zip"):
            assert post(c, "/api/backups/restore", {"file": file, "name": "new"}).status_code == 404, file
            assert post(c, "/api/backups", {"file": file}, "DELETE").status_code == 404, file
        assert post(c, "/api/backups/restore", {"file": manual, "name": "shop"}).status_code == 409
        assert post(c, "/api/backups/restore", {"file": manual, "name": "a/b"}).status_code == 400  # spaces are allowed (test_project_names)
        assert post(c, "/api/backups", {"file": auto}, "DELETE").json()["code"] == "not_manual"
        assert (tmp_path / "_backups" / auto).exists()
        assert post(c, "/api/backups", {"file": manual}, "DELETE").json() == {"deleted": manual}
        assert not (tmp_path / "_backups" / manual).exists()
        assert post(c, "/api/projects/none/backup").status_code == 404

        assert c.get("/api/projects/shop/backup/auto").json() == {"every": "weekly"}
        assert post(c, "/api/projects/shop/backup/auto", {"every": "hourly"}, "PUT").status_code == 400
        assert post(c, "/api/projects/shop/backup/auto", {"every": "daily"}, "PUT").status_code == 200
        assert c.get("/api/projects/shop/backup/auto").json() == {"every": "daily"}

        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        assert post(c, "/api/projects/shop/backup").json()["code"] == "sync"
        hub.sync["running"] = False
        hub.backup["running"] = True
        assert post(c, "/api/projects/shop/backup").json()["code"] == "busy"
        hub.backup["running"] = False

        assert c.get("/api/backups", headers={"Cookie": "askdb_8765=wrong"}).status_code == 401
        assert c.post("/api/backups/restore", json={}).status_code == 403  # no Origin
        assert not (tmp_path / "new").exists()


def test_the_backup_folder_name_is_not_a_project_name(tmp_path):
    from test_web import client, post

    with client(tmp_path) as c:
        made = post(c, "/api/projects", {"name": "_Backups"})  # a display name: its folder is another one
        assert made.status_code == 201 and made.json() == {"id": "_Backups-2", "name": "_Backups"}
        assert not (tmp_path / "_backups").exists() and (tmp_path / "_Backups-2" / "project.yaml").is_file()


# --- the backup destination (design §6) ---------------------------------------------------------

import re  # noqa: E402
from pathlib import Path  # noqa: E402

from askdb import cli, location  # noqa: E402


def workspace_of(tmp_path) -> Path:
    """A workspace that does not hold the config folder (`tmp_path/cfg`) or the folders used as disks."""
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


def use(folder, keep=5) -> None:
    location.update(backup={"folder": None if folder is None else str(folder), "keep": keep})


def disk_of(tmp_path, name="disk") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    return folder


def shop(workspace) -> Project:
    p = Project(workspace / "shop")
    p.init()
    return p


def names(folder) -> list[str]:
    return sorted(os.listdir(folder)) if folder.is_dir() else []


def test_backups_go_to_configured_folder(tmp_path):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    use(disk)
    path = backup.create(p, "manual")
    assert path.parent == disk.resolve() and not (ws / "_backups").exists()
    listed = backup.list_backups(ws)
    assert [(item["file"], item["where"]) for item in listed] == [(path.name, "folder")]
    backup.restore(ws, path.name, "copy")  # found through the listing of the configured place
    assert (ws / "copy" / "project.yaml").is_file()
    assert names(disk) == [path.name]  # no temp file, nothing else


def test_default_folder_follows_workspace(tmp_path):
    first, second = workspace_of(tmp_path), tmp_path / "ws2"
    second.mkdir()
    for ws in (first, second):
        places = backup.place(ws)
        assert places.main == places.spool == ws / "_backups" and not places.custom
    p = shop(first)
    assert backup.create(p, "manual").parent == first / "_backups"
    use(first / "_backups")  # naming the default folder is the default
    assert not backup.place(first).custom


def test_backup_folder_inside_a_project_refused(tmp_path):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    inside = p.root / "semantic"
    inside.mkdir(exist_ok=True)
    report, saved = location.set_backup(str(inside), None, ws)
    assert saved is None and {item["code"] for item in report["problems"]} & {"in_project", "in_workspace"}
    report, saved = location.set_backup(str(ws), None, ws)  # the workspace itself
    assert saved is None and report["problems"]
    assert location.read()[0]["backup"]["folder"] is None
    with client(ws) as c:
        reply = post(c, "/api/data/backup", {"folder": str(inside), "keep": 5}, "PUT")
        assert reply.status_code == 400 and reply.json()["code"] == "problems"
        assert location.read()[0]["backup"]["folder"] is None
        assert post(c, "/api/data/backup", {"folder": str(disk), "keep": 5}, "PUT").status_code == 200


def test_keep_count_setting_prunes_auto_only(tmp_path):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    use(disk, keep=3)
    made = {kind: [backup.create(p, kind).name for _ in range(7)] for kind in ("manual", "auto", "upgrade")}
    left = set(names(disk))
    assert [name in left for name in made["auto"]] == [False] * 4 + [True] * 3  # the setting
    assert [name in left for name in made["upgrade"]] == [False] * 2 + [True] * 5  # stays 5
    assert set(made["manual"]) <= left  # stay until deleted


def test_keep_count_bounds(tmp_path):
    ws = workspace_of(tmp_path)
    for bad in (0, 31, -1, True, "5", 2.5):
        with pytest.raises(ValueError):
            location.set_backup(None, bad, ws)
    for good in (1, 30):
        assert location.set_backup(None, good, ws)[1]["keep"] == good
    with client(ws) as c:
        for bad in (0, 31, True, "5", 2.5):
            reply = post(c, "/api/data/backup", {"folder": None, "keep": bad}, "PUT")
            assert (reply.status_code, reply.json()["code"]) == (400, "bad_keep"), bad
        assert location.read()[0]["backup"]["keep"] == 30


def test_unavailable_folder_spools_locally(tmp_path):
    ws = workspace_of(tmp_path)
    p = shop(ws)
    use(tmp_path / "unplugged" / "disk")  # its parent is not there either
    hub = web.Hub()
    backup.begin(hub, p, "manual")
    join_threads()
    assert hub.backup["error"] is None and hub.backup["spooled"] is True
    assert names(ws / "_backups") == [hub.backup["file"]] and not (tmp_path / "unplugged").exists()
    assert [item["where"] for item in backup.list_backups(ws)] == ["local"]
    disk = disk_of(tmp_path, "disk2")  # plugged: the next one goes there
    use(disk)
    hub = web.Hub()
    backup.begin(hub, p, "manual")
    join_threads()
    assert hub.backup["spooled"] is False and len(names(disk)) == 1


def spool_two(tmp_path):
    ws = workspace_of(tmp_path)
    p = shop(ws)
    folder = tmp_path / "unplugged" / "disk"
    use(folder)
    made = [backup.create(p, "manual").name for _ in range(2)]
    return ws, p, folder, made


def test_spooled_backups_move_when_folder_returns(tmp_path):
    ws, p, folder, made = spool_two(tmp_path)
    ctx, hub = NS(blocking=web.blocking), web.Hub()
    asyncio.run(backup.auto_pass(ctx, p, hub))  # still unplugged: nothing moves, the local files stay
    join_threads()
    assert set(made) <= set(names(ws / "_backups")) and backup.CARRY["moved"] == 0
    folder.mkdir(parents=True)  # plugged back
    assert backup.spool_count(ws) >= 2
    hub = web.Hub()
    asyncio.run(backup.auto_pass(ctx, p, hub))
    join_threads()
    assert backup.CARRY["kept"] == [] and backup.CARRY["error"] is None and backup.CARRY["moved"] >= 2
    assert set(made) <= set(names(folder.resolve()))
    join_threads()
    assert backup.spool_count(ws) == 0 or {n for n in names(ws / "_backups")}.isdisjoint(made)
    assert not any(name.endswith(".tmp") for name in names(folder))


def test_spool_copy_verified_before_local_delete(tmp_path, monkeypatch):
    ws, p, folder, made = spool_two(tmp_path)
    folder.mkdir(parents=True)
    spool = ws / "_backups"
    real_copy = backup._copy

    def damaging(source, temp):  # the copy lands with other bytes than it read
        digest = real_copy(source, temp)
        with open(temp, "r+b") as handle:
            handle.write(b"XXXX")
        return digest

    with monkeypatch.context() as patch:
        patch.setattr(backup, "_copy", damaging)
        assert backup.start_carry(ws)
        join_threads()
    assert names(spool) == sorted(made) and backup.CARRY["error"] and backup.CARRY["moved"] == 0
    assert names(folder) == []  # not a half file, not a temp file

    seen = []
    real_unlink = Path.unlink

    def watching(self, *args, **kwargs):
        if self.parent == spool and self.name in made:  # at the moment the local file goes
            there = folder.resolve() / self.name
            seen.append(there.is_file() and there.read_bytes() == self.read_bytes())
        return real_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", watching)
        assert backup.start_carry(ws)
        join_threads()
    assert seen == [True, True] and names(spool) == [] and backup.CARRY["moved"] == 2


def test_spool_carry_keeps_a_local_file_when_the_name_is_taken_by_other_bytes(tmp_path):
    ws, p, folder, made = spool_two(tmp_path)
    folder.mkdir(parents=True)
    spool = ws / "_backups"
    (folder / made[0]).write_bytes(b"other")  # same name, other bytes
    (folder / made[1]).write_bytes((spool / made[1]).read_bytes())  # same name, same bytes
    assert backup.start_carry(ws)
    join_threads()
    assert backup.CARRY["kept"] == [made[0]] and backup.CARRY["moved"] == 1
    assert names(spool) == [made[0]] and (folder / made[0]).read_bytes() == b"other"
    assert not (spool / made[1]).exists()


def test_integrity_check_passes_and_catches_damage(tmp_path):
    ws = workspace_of(tmp_path)
    good = craft(ws, [*GOOD, ("shop/chats/x", "y" * 50)], compression=zipfile.ZIP_STORED)
    assert backup.inspect(good, ws)["ok"] is True
    good.write_bytes(good.read_bytes().replace(b"y" * 50, b"z" * 50))  # a member that no longer matches its checksum
    result = backup.inspect(good, ws)
    assert result["ok"] is False and result["error"]
    bad = ws / "_backups" / "shop-20260102-000000-manual.zip"
    bad.write_bytes(b"not a zip")
    assert backup.inspect(bad, ws)["ok"] is False
    with client(ws) as c:  # through the route: 202, the result in the listing
        assert post(c, "/api/backups/check", {"file": NAME}).status_code == 202
        for _ in range(600):
            found = {item["file"]: item for item in c.get("/api/backups").json()["backups"]}
            if found[NAME]["checked"]:
                break
            time.sleep(0.01)
        assert found[NAME]["checked"]["ok"] is False
        assert post(c, "/api/backups/check", {"file": "nothing.zip"}).status_code == 404


def test_backup_verified_after_write(tmp_path, monkeypatch):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    use(disk)
    path = backup.create(p, "manual")
    assert backup.verify(path) is None
    cut = tmp_path / "cut.zip"
    cut.write_bytes(path.read_bytes()[:-30])
    assert isinstance(backup.verify(cut), backup.BackupError)
    with monkeypatch.context() as patch:
        patch.setattr(zipfile.ZipFile, "testzip", lambda self: "askdb-backup.json")
        with pytest.raises(backup.BackupError) as caught:
            backup.create(p, "manual")
    assert str(caught.value) == "백업 파일을 확인하지 못해 지웠습니다. 다시 시도하세요."
    assert names(disk) == [path.name]  # nothing of the failed one is left
    hub = web.Hub()
    with monkeypatch.context() as patch:
        patch.setattr(backup, "verify", lambda path: backup.BackupError(backup.BROKEN))
        backup.begin(hub, p, "auto")
        join_threads()
    assert hub.backup["error"] == backup.BROKEN and names(disk) == [path.name]


def move_to(source, folder, name):
    folder.mkdir(exist_ok=True)
    (source / "_backups" / name).rename(folder / name)


def test_scan_lists_only_valid_backup_names(tmp_path, monkeypatch):
    ws, other = workspace_of(tmp_path), disk_of(tmp_path, "received")
    valid = ["shop-20260101-000000-manual.zip", "shop-20260102-000000-auto.zip", "shop-20260103-000000-export.zip"]
    for name in valid:
        craft(tmp_path, GOOD, name=name)
        move_to(tmp_path, other, name)
    for name in ("notes.zip", "shop-20260101-000000-other.zip", "shop-2026-manual.zip", "shop-20260101-000000-manual.txt"):
        (other / name).write_bytes(b"x")
    craft(tmp_path, GOOD, name="shop-20260104-000000-manual.zip")
    move_to(tmp_path, other / "sub", "shop-20260104-000000-manual.zip")  # not recursive
    if os.name != "nt":
        (other / "shop-20260105-000000-manual.zip").symlink_to(other / valid[0])
    with client(ws) as c:
        reply = post(c, "/api/backups/scan", {"folder": str(other)})
        assert reply.status_code == 200, reply.text
        assert sorted(item["file"] for item in reply.json()["backups"]) == sorted(valid)
        assert {item["where"] for item in reply.json()["backups"]} == {"folder"}
        monkeypatch.setattr(backup, "SCAN_MAX", 2)
        assert len(post(c, "/api/backups/scan", {"folder": str(other)}).json()["backups"]) == 2
        empty = disk_of(tmp_path, "empty")
        assert post(c, "/api/backups/scan", {"folder": str(empty)}).json()["backups"] == []
        for bad in ("relative/folder", str(tmp_path / "nothing"), str(other / valid[0]), ""):
            reply = post(c, "/api/backups/scan", {"folder": bad})
            assert reply.status_code == 400 and reply.json().get("report", {}).get("problems", True), bad


def test_scan_place_is_a_server_side_token(tmp_path):
    ws = workspace_of(tmp_path)
    folders = [disk_of(tmp_path, f"d{i}") for i in range(10)]
    craft(tmp_path, GOOD)
    move_to(tmp_path, folders[0], NAME)
    with client(ws) as c:
        first = post(c, "/api/backups/scan", {"folder": str(folders[0])}).json()
        assert re.fullmatch(r"[0-9a-f]{16}", first["place"]) and first["folder"] == str(folders[0].resolve())
        assert post(c, "/api/backups/scan", {"folder": str(folders[0])}).json()["place"] == first["place"]
        for forged in (str(folders[0]), "../" + first["place"], "0" * 16, 5, ["a"]):
            for method, path, body in (("POST", "/api/backups/restore", {"name": "new"}),
                                       ("POST", "/api/backups/check", {}), ("DELETE", "/api/backups", {})):
                reply = post(c, path, {"file": NAME, "place": forged, **body}, method)
                assert (reply.status_code, reply.json()["code"]) == (404, "no_place"), (forged, path)
        assert not (ws / "new").exists()
        for folder in folders[1:]:  # at most 8 are remembered: the first one is forgotten
            post(c, "/api/backups/scan", {"folder": str(folder)})
        reply = post(c, "/api/backups/restore", {"file": NAME, "name": "new", "place": first["place"]})
        assert (reply.status_code, reply.json()["code"]) == (404, "no_place")


def test_restore_from_scanned_place(tmp_path):
    ws, other = workspace_of(tmp_path), disk_of(tmp_path, "received")
    craft(tmp_path, [*GOOD, ("shop/chats/index.json", "{}")])
    move_to(tmp_path, other, NAME)
    with client(ws) as c:
        place = post(c, "/api/backups/scan", {"folder": str(other)}).json()["place"]
        assert post(c, "/api/backups/restore", {"file": NAME, "name": "new"}).status_code == 404  # not in the workspace
        reply = post(c, "/api/backups/restore", {"file": NAME, "name": "새것", "place": place})
        assert reply.status_code == 202, reply.text
        assert settle(c, "/api/backups", "restore")["restore"]["error"] is None
    assert sorted(tree(ws / "새것")) == ["chats/index.json", "project.yaml"] and (other / NAME).exists()


def test_restore_unknown_place_404(tmp_path):
    ws = workspace_of(tmp_path)
    name = backup.create(shop(ws), "manual").name
    with client(ws) as c:
        place = "0123456789abcdef"
        for method, path, body in (("POST", "/api/backups/restore", {"name": "x"}), ("POST", "/api/backups/check", {}),
                                   ("DELETE", "/api/backups", {})):
            reply = post(c, path, {"file": name, "place": place, **body}, method)
            assert (reply.status_code, reply.json()["code"]) == (404, "no_place"), path
        assert not (ws / "x").exists()
        assert post(c, "/api/backups/restore", {"file": name, "name": "x", "place": None}).status_code == 202
        settle(c, "/api/backups", "restore")


def test_listing_merges_folder_and_spool_with_where(tmp_path):
    ws, p, folder, made = spool_two(tmp_path)
    folder.mkdir(parents=True)
    kept = backup.create(p, "manual").name  # now in the folder
    (ws / "_backups" / kept).write_bytes((folder / kept).read_bytes())  # the same name in both places: listed once
    with client(ws) as c:
        listed = c.get("/api/backups").json()
        where = {item["file"]: item["where"] for item in listed["backups"]}
        assert where == {made[0]: "local", made[1]: "local", kept: "folder"}
        # Only the two made locally while the folder was away wait to be carried; a copy put there by hand does not.
        assert listed["folder"] == str(folder.resolve()) and listed["spool"] == {"folder": str(ws / "_backups"), "count": 2}
        assert all("checked" in item for item in listed["backups"])
        assert c.get("/api/data").json()["backup"]["spooled"] == 2
    use(None)
    assert {item["where"] for item in backup.list_backups(ws)} == {"folder"}


def test_delete_manual_in_configured_folder(tmp_path):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    use(disk)
    manual, auto = backup.create(p, "manual").name, backup.create(p, "auto").name
    with client(ws) as c:
        assert post(c, "/api/backups", {"file": auto}, "DELETE").json()["code"] == "not_manual"
        assert post(c, "/api/backups", {"file": manual}, "DELETE").json() == {"deleted": manual}
        assert post(c, "/api/backups", {"file": "../x.zip"}, "DELETE").status_code == 404
    assert names(disk) == [auto]


def test_due_and_prune_look_at_both_places(tmp_path):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    use(tmp_path / "unplugged" / "disk")
    local = backup.create(p, "auto").name  # local, while the disk is away
    assert not backup.due(p)  # a backup at every pass would be made otherwise
    use(disk, keep=2)
    assert not backup.due(p)  # the local one still counts, plugged or not
    made = [backup.create(p, "auto").name for _ in range(2)]
    left = [item["file"] for item in backup.list_backups(ws) if item["kind"] == "auto"]
    assert sorted(left) == sorted(made) and not (ws / "_backups" / local).exists()  # retention counted once, over both


def test_put_backup_settings_validates_and_saves(tmp_path):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    shop(ws)
    with client(ws) as c:
        shown = c.get("/api/data").json()["backup"]
        assert shown == {"folder": str(ws / "_backups"), "custom": False, "available": True, "free": shown["free"],
                         "keep": 5, "spooled": 0}
        reply = post(c, "/api/data/backup", {"folder": str(disk), "keep": 7}, "PUT")
        assert reply.status_code == 200 and reply.json()["folder"] == str(disk.resolve())
        assert reply.json()["custom"] is True and reply.json()["available"] is True and reply.json()["keep"] == 7
        assert location.read()[0]["backup"] == {"folder": str(disk.resolve()), "keep": 7}
        made = tmp_path / "new-level"  # one missing level is made
        assert post(c, "/api/data/backup", {"folder": str(made)}, "PUT").json()["folder"] == str(made.resolve())
        assert made.is_dir() and location.read()[0]["backup"]["keep"] == 7
        for bad in ("relative", str(tmp_path / "a" / "b" / "c"), str(ws), ""):
            reply = post(c, "/api/data/backup", {"folder": bad, "keep": 3}, "PUT")
            assert (reply.status_code, reply.json()["code"]) == (400, "problems"), bad
        assert post(c, "/api/data/backup", {"folder": 5}, "PUT").status_code == 400
        assert post(c, "/api/data/backup", {"folder": str(disk), "accept": "x"}, "PUT").status_code == 400
        assert location.read()[0]["backup"]["folder"] == str(made.resolve())
        back = post(c, "/api/data/backup", {"folder": None, "keep": 5}, "PUT").json()
        assert back["custom"] is False and back["folder"] == str(ws / "_backups")
    assert not (tmp_path / "a").exists()


def test_cli_sets_the_backup_folder(tmp_path, capsys):
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    cli.data_set(None, False, False, str(disk), False, 4)
    assert location.read()[0]["backup"] == {"folder": str(disk.resolve()), "keep": 4}
    cli.data_set(None, False, False, None, False, 9)  # the count alone
    assert location.read()[0]["backup"]["keep"] == 9 and location.read()[0]["backup"]["folder"]
    with pytest.raises(SystemExit):
        cli.data_set(str(ws), False, False, str(disk), False, None)
    with pytest.raises(SystemExit):
        cli.data_set(None, False, False, None, False, 99)
    cli.data_set(None, False, False, None, True, None)
    assert location.read()[0]["backup"]["folder"] is None
    assert "백업 폴더" in capsys.readouterr().out


def test_backups_already_local_are_not_carried_after_a_folder_change(tmp_path):
    """Design §6.1: changing the folder does not move the existing backups; only spooled ones travel."""
    ws, disk = workspace_of(tmp_path), disk_of(tmp_path)
    p = shop(ws)
    old = backup.create(p, "manual").name  # in `_backups/`, the default folder
    use(disk)
    assert backup.spool_count(ws) == 0
    backup._carry(ws)
    assert (ws / "_backups" / old).is_file() and not (disk / old).exists()


@pytest.mark.parametrize("kind", ["manual", "auto"])
@pytest.mark.parametrize("initial", [False, True])
@pytest.mark.parametrize("during_scan", [False, True])
def test_calendar_images_stay_with_their_revision_while_backup_writes(tmp_path, monkeypatch, kind, initial, during_scan):
    """A save after enumeration must never produce a valid zip containing dangling references."""
    import base64
    from PIL import Image
    from askdb import planner

    project = Project(tmp_path / "shop")
    project.init()

    def shot(color):
        data = io.BytesIO()
        Image.new("RGB", (9, 7), color).save(data, "PNG")
        return {"type": "image", "data": "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()}

    first = planner.change(project, {"kind": "sticky", "status": "todo", "title": "old", "start": "", "end": "",
                                     "color": "mint", "pinned": True, "attachments": [shot("red")] if initial else []})
    current = []
    write = zipfile.ZipFile.write

    def replace_picture():
        if not current:
            current.append(planner.change(project, {**first, "title": "new", "attachments": [shot("blue")]}))

    def during_write(archive, path, *args, **kwargs):
        replace_picture()
        return write(archive, path, *args, **kwargs)

    walk = os.walk

    def while_listing(*args, **kwargs):
        for here, dirs, files in walk(*args, **kwargs):
            if Path(here) == project.local:
                replace_picture()  # when the first picture is added, dirs is already missing its folder
            yield here, dirs, files

    if during_scan:
        monkeypatch.setattr(os, "walk", while_listing)
    else:
        monkeypatch.setattr(zipfile.ZipFile, "write", during_write)
    path = backup.create(project, kind)
    assert backup.verify(path) is None
    backup.restore(tmp_path, path.name, "copy")
    restored = Project(tmp_path / "copy")
    assert planner.notes(restored)["entries"] == [first]
    if initial:
        ident = first["attachments"][0]["id"]
        assert planner.image(restored, ident)[1] == "image/png"
        assert not (project.local / "calendar-images" / ident).exists()
    assert planner.notes(project)["entries"] == current
    assert planner.image(project, current[0]["attachments"][0]["id"])[1] == "image/png"
