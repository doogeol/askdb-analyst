"""The project bundle (design §7.1, §7.2, §3.3, T10): what an export holds and leaves out, where it goes,
that it carries no key, and that it imports as a new project. Every folder is under tmp_path; the config
folder (`tmp_path/cfg`) is the fixture's."""
import json
import os
import re
import shutil
import threading
import zipfile
from pathlib import Path

import pytest

from askdb import __version__, backends, backup, cli, move, osdep, sources, vault
from askdb.config import Project
from test_backup import filled, join_threads, settle, tree
from test_web import client, post

# The two allow-lists of the reader on the base branch (ui-v09, askdb 0.7), copied: a bundle must pass them.
OLD_TOP_FILES = ("project.yaml", "categories.yml", "evals.yml", ".gitignore")
OLD_TOP_DIRS = ("semantic", "chats", "uploads", "wiki", "local")
OLD_REPORTS = "artifacts"


def workspace(tmp_path, name="ws") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    return folder


def project_with_everything(ws, name="shop") -> Project:
    """`filled` (everything a backup holds and leaves out) plus what only a bundle decides about."""
    p = filled(ws, name)
    for rel, data in {"local/version.json": json.dumps({"askdb": __version__, "format": 7}), "local/backup.json": '{"every": "daily"}',
                      "local/runs/eval-1.json": "{}", "chats/trash/c9.jsonl": "{}", "chats/trash/index.jsonl": "{}",
                      "categories.yml": "tree: []\n"}.items():
        path = p.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
    return p


def names_of(path: Path) -> list[str]:
    """The members of a zip, without the manifest and the project folder in front."""
    with zipfile.ZipFile(path) as archive:
        return sorted(n.split("/", 1)[1] for n in archive.namelist() if n != backup.MANIFEST)


def manifest_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read(backup.MANIFEST))


def test_export_writes_kind_export_never_pruned(tmp_path):
    ws = workspace(tmp_path)
    p = project_with_everything(ws)
    made = [backup.create(p, "export") for _ in range(backup.KEEP["auto"] + 3)]  # more than any retention keeps
    assert len({path.name for path in made}) == len(made)  # a second within the second gets its own name
    for path in made:
        assert path.parent == ws / "_backups" and path.exists()
        assert backup.FILE_NAME.fullmatch(path.name) and path.name.endswith("-export.zip")
    first = manifest_of(made[0])
    assert first["kind"] == "export" and first["format"] == 1 and first["project"] == "shop"
    for _ in range(backup.KEEP["auto"] + 2):  # the others are pruned; an export is not
        backup.create(p, "auto")
    assert all(path.exists() for path in made)
    listed = [item for item in backup.list_backups(ws) if item["kind"] == "export"]
    assert sorted(item["file"] for item in listed) == sorted(path.name for path in made)
    backup.delete(ws, made[0].name)  # deletable like a manual one
    assert not made[0].exists()
    with pytest.raises(backup.BackupError):
        backup.delete(ws, next(i["file"] for i in backup.list_backups(ws) if i["kind"] == "auto"))


def shape(names: list[str]) -> list[str]:
    """`names` with the file of a conversation (its name is random) written `chats/<conversation>.jsonl`."""
    return sorted(re.sub(r"^chats/c[0-9a-f]+\.jsonl$", "chats/<conversation>.jsonl", name) for name in names)


# The whole content of a bundle of `project_with_everything`, by the option that brings it in.
FIXED = [".gitignore", "categories.yml", "evals.yml", "local/version.json", "project.yaml",
         "semantic/generated.yml", "semantic/overrides.yml"]  # always
WIKI = ["wiki/.gitignore", "wiki/page.md"]
CHATS = ["chats/.gitignore", "chats/<conversation>.jsonl", "chats/index.json"]  # not chats/trash/
UPLOADS = ["uploads/.gitignore", "uploads/docs/폴더/안내.md"]
REPORTS = ["artifacts/report.pptx"]
# What `project_with_everything` has and no bundle takes, whatever the options:
NEVER = ["local/autosync.json", "local/backup.json", "local/runs/eval-1.json", "chats/trash/c9.jsonl", "chats/trash/index.jsonl",
         "warehouse.duckdb", "repos/r/file", "sites/s/page", "notes.txt", "chats/half.tmp", "chats/.git/config",
         "uploads/.tmp/part", "chats/link", "semantic/folder_link"]


def test_export_leaves_out_local_repos_sites_warehouse(tmp_path):
    ws = workspace(tmp_path)
    p = project_with_everything(ws)
    held = {rel for rel in tree(p.root)}
    assert set(NEVER) - {"chats/link", "semantic/folder_link"} <= held  # the project does have all of them
    names = names_of(backup.create(p, "export"))
    assert shape(names) == sorted(FIXED + WIKI + CHATS + UPLOADS)  # exactly this, member by member
    assert not set(NEVER) & set(names)
    assert shape(names_of(backup.create(p, "export", with_reports=True))) == sorted(FIXED + WIKI + CHATS + UPLOADS + REPORTS)
    # An ordinary backup is not changed by any of this: it keeps `local/` and the trash, and no reports.
    plain = names_of(backup.create(p, "manual"))
    assert {"local/autosync.json", "local/backup.json", "chats/trash/c9.jsonl"} <= set(plain) and not set(REPORTS) & set(plain)
    assert not {"warehouse.duckdb", "repos/r/file", "sites/s/page", "notes.txt"} & set(plain)


def test_export_options_drop_chats_uploads_wiki(tmp_path):
    ws = workspace(tmp_path)
    p = project_with_everything(ws)
    by_option = {"wiki": WIKI, "dashboards": [], "chats": CHATS, "uploads": UPLOADS, "styles": []}
    for on in ([], ["wiki"], ["chats"], ["uploads"], ["wiki", "chats"], ["chats", "uploads"], ["wiki", "chats", "uploads"]):
        path = backup.create(p, "export", options=set(on))
        assert shape(names_of(path)) == sorted(FIXED + [rel for option in on for rel in by_option[option]]), on
        left = manifest_of(path)["left_out"]
        assert left == ["local", "warehouse", "repos", "sites", *[o for o in by_option if o not in on], "artifacts",
                        *(["chats/trash"] if "chats" in on else [])], left
    assert manifest_of(backup.create(p, "export", with_reports=True))["left_out"] == ["local", "warehouse", "repos", "sites", "chats/trash"]
    with pytest.raises(ValueError):
        backup.create(p, "export", options={"local"})  # only the options named in EXPORT_OPTIONS exist


def secrets_found(needles: set[bytes], *roots: Path) -> list[str]:
    """Where any of `needles` is, in every byte under `roots`: each file as it is on disk (a zip as the
    compressed bytes, which also holds the member names) and, for a zip, each member decompressed.
    The names of files count too. The list is empty when nothing holds a needle."""
    found = []

    def look(where: str, data: bytes) -> None:
        if any(needle in data for needle in needles):
            found.append(where)

    for root in roots:
        for path in sorted(Path(root).rglob("*")):  # hidden files and temp files included
            look(f"name {path}", str(path).encode())
            if not path.is_file():
                continue
            look(str(path), path.read_bytes())
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as archive:
                    for info in archive.infolist():
                        look(f"{path}!{info.filename}", archive.read(info))
    return found


def test_moved_workspace_backup_and_bundle_hold_no_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    key = "sk-askdb-Zk3/Yw+9Qe0~~~?>?>Lm5=Plain-key"  # / + ? > = ~ make every encoded form differ from the others
    vault.put("direct", "bearer", "https://ai.example.test", key)
    settings = backends.settings_path()
    settings.write_text(json.dumps({"backend": "direct", "direct": {"base_url": "https://ai.example.test"}}), encoding="utf-8")
    config = settings.parent
    needles = {form.encode() for form in {key, *vault.forms(key)}}
    assert len(needles) == 6  # plain, url-encoded, base64 (padded or not, standard or url-safe alphabet)
    # The search itself works: it finds the key in the one file that must hold it.
    assert secrets_found(needles, config) == [str(vault.path())]
    # ... and inside a zip, where the key is compressed away from the zip's own bytes, and under a changed form.
    planted = workspace(tmp_path, "planted")
    with zipfile.ZipFile(planted / "x-20260101-000000-manual.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("x/chats/c1.jsonl", ("pad " * 500 + key + " pad" * 500).encode())
        archive.writestr("x/notes.txt", sorted(vault.forms(key), key=len)[-1].encode())
    assert [w.rsplit("!", 1)[1] for w in secrets_found(needles, planted)] == ["x/chats/c1.jsonl", "x/notes.txt"]
    shutil.rmtree(planted)

    ws = workspace(tmp_path)
    shop, cafe = project_with_everything(ws, "shop"), project_with_everything(ws, "cafe")
    for p in (shop, cafe):  # the key is what a person might paste into a chat or a note: not in the project files
        assert (p.root / "chats").is_dir() and (p.root / "uploads").is_dir()
    backups = [backup.create(shop, "manual"), backup.create(cafe, "auto")]
    out = workspace(tmp_path, "usb")
    bundles = [backup.create(shop, "export", target=out), backup.create(cafe, "export", with_reports=True, target=out)]
    state = move.new_state()
    target = tmp_path / "moved"
    move.run(ws, target, False, state, threading.Event())
    assert state["phase"] == "done", state["error"]
    assert (target / "shop" / "project.yaml").is_file() and (target / "cafe" / "chats").is_dir()

    # The moved workspace (with its own `_backups/`), the old one it was copied from, the bundle folder:
    # every file's bytes and every zip member decompressed. Neither the key nor one of its forms is in any.
    assert (target / "_backups" / backups[0].name).is_file() and all(b.is_file() for b in bundles)
    assert secrets_found(needles, target, ws, out) == []
    assert secrets_found(needles, config) != []  # still only the config folder


def test_export_manifest_records_folder_sources_and_os(tmp_path):
    ws = workspace(tmp_path)
    data = tmp_path / "data" / "sales"
    data.mkdir(parents=True)
    p = project_with_everything(ws)
    sources.add(p, str(data), "sales")
    config = p.load()
    config["sources"].append({"name": "repo", "type": "github", "url": "https://github.com/a/b", "dir": "b"})
    p.save(config)
    made = manifest_of(backup.create(p, "export"))
    assert made["sources"] == [{"name": "docs", "type": "files"},
                               {"name": "sales", "type": "folder", "path": str(data.resolve())},
                               {"name": "repo", "type": "github"}]  # a path only for a folder
    assert made["os"] == osdep.family() and made["os"] in ("windows", "macos", "linux")
    assert made["left_out"][:4] == ["local", "warehouse", "repos", "sites"] and made["files"] == len(names_of(
        backup.create(p, "export")))
    assert backup.folder_sources(made) == 1
    plain = manifest_of(backup.create(p, "manual"))
    assert "os" not in plain and "left_out" not in plain
    assert plain["sources"][1] == {"name": "sales", "type": "folder"}  # the ordinary backup stays as it was


def test_export_to_other_folder_via_place(tmp_path):
    ws, out = workspace(tmp_path), tmp_path / "usb" / "2026"  # one level of it is missing
    (tmp_path / "usb").mkdir()
    project_with_everything(ws)
    with client(ws) as c:
        join_threads()
        c.get("/api/projects/shop")
        join_threads()
        for bad in ("relative", str(ws), str(ws / "shop"), str(tmp_path / "a" / "b" / "c")):
            reply = post(c, "/api/backups/target", {"folder": bad})
            assert (reply.status_code, reply.json()["code"]) == (400, "problems"), bad
        assert post(c, "/api/backups/target", {"folder": ""}).status_code == 400
        assert not (tmp_path / "a").exists()
        found = post(c, "/api/backups/target", {"folder": str(out)})
        assert found.status_code == 200, found.text
        place = found.json()["place"]
        assert found.json()["folder"] == str(out.resolve()) and not out.exists()  # nothing is made by the check
        for forged in (str(out), "0" * 16, 5, ["a"]):
            reply = post(c, "/api/projects/shop/export", {"place": forged})
            assert (reply.status_code, reply.json()["code"]) == (404, "no_place"), forged
        for bad in ({"with": {"local": True}}, {"with": {"chats": "no"}}, {"with": []}):
            assert post(c, "/api/projects/shop/export", bad).status_code == 400, bad
        reply = post(c, "/api/projects/shop/export", {"place": place, "with": {"chats": False, "reports": True}})
        assert reply.status_code == 202, reply.text
        done = settle(c, "/api/projects/shop/backup")
        assert done["error"] is None and done["kind"] == "export"
        result = done["export"]
        assert result["folder"] == str(out.resolve()) and result["file"] == done["file"]
        assert result["bytes"] == (out / result["file"]).stat().st_size and out.is_dir()  # its one missing level was made
        names = names_of(out / result["file"])
        assert "artifacts/report.pptx" in names and not any(n.startswith("chats/") for n in names)
        assert not (ws / "_backups" / result["file"]).exists()
        # Without a place the bundle goes where backups go; the state tells which folder.
        assert post(c, "/api/projects/shop/export", {}).status_code == 202
        there = settle(c, "/api/projects/shop/backup")["export"]
        assert there["folder"] == str(ws / "_backups") and any(n.startswith("chats/") for n in names_of(ws / "_backups" / there["file"]))
        # A folder that became unusable after the check is refused at the start of the write, and nothing is made.
        (out / "gone").mkdir()
        gone = post(c, "/api/backups/target", {"folder": str(out / "gone")}).json()["place"]
        (out / "gone").rmdir()
        out.chmod(0o500) if os.name != "nt" else None
        try:
            assert post(c, "/api/projects/shop/export", {"place": gone}).status_code == 202
            failed = settle(c, "/api/projects/shop/backup")
        finally:
            out.chmod(0o700) if os.name != "nt" else None
        if os.name != "nt":
            assert failed["error"] and failed["export"] is None and not (out / "gone").exists()
        assert post(c, "/api/projects/shop/export", {}).status_code == 202
        settle(c, "/api/projects/shop/backup")
        hub = c.app.state.hubs["shop"]
        hub.sync["running"] = True
        assert post(c, "/api/projects/shop/export", {}).json()["code"] == "sync"
        hub.sync["running"] = False
        hub.backup["running"] = True
        assert post(c, "/api/projects/shop/export", {}).json()["code"] == "busy"
        hub.backup["running"] = False


def old_reader_accepts(path: Path) -> list[str]:
    """The checks of `_checked` as they are on the base branch, with its two tuples: the names a 0.7 askdb
    would restore from `path`; raises AssertionError at the first thing it would refuse."""
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("askdb-backup.json"))
        assert type(manifest.get("format")) is int and manifest["format"] == 1
        project = manifest["project"]
        accepted = []
        for info in archive.infolist():
            if info.orig_filename == "askdb-backup.json":
                continue
            parts = info.orig_filename.split("/")
            assert not any(map(backup._bad, parts)) and len(parts) >= 2 and parts[0] == project, info.orig_filename
            rel = parts[1:]
            assert (rel[0] in OLD_TOP_FILES if len(rel) == 1 else rel[0] in (*OLD_TOP_DIRS, OLD_REPORTS)), info.orig_filename
            accepted.append(info.orig_filename)
        assert any(name == f"{project}/project.yaml" for name in accepted)
    return accepted


def test_bundle_is_format_1_and_restores_with_the_old_rules(tmp_path):
    ws, other = workspace(tmp_path), workspace(tmp_path, "ws-old")
    p = project_with_everything(ws)
    with_reports = backup.create(p, "export", with_reports=True)
    bundle = backup.create(p, "export")
    assert manifest_of(bundle)["format"] == backup.FORMAT == 1
    for path in (bundle, with_reports):
        assert len(old_reader_accepts(path)) == len(names_of(path))  # every member passes the old allow-lists
    # Renamed to `-manual.zip`, as the README says, the old reader takes it; here with the current one,
    # which still has those rules, and which also reads the extra manifest keys the old one never looks at.
    (other / "_backups").mkdir()
    renamed = other / "_backups" / bundle.name.replace("-export.zip", "-manual.zip")
    renamed.write_bytes(bundle.read_bytes())
    assert backup.restore(other, renamed.name, "shop") == 0
    expected = {rel: data for rel, data in tree(p.root).items() if rel in names_of(bundle)}
    assert tree(other / "shop") == expected and set(expected) == set(names_of(bundle))
    assert backup.list_backups(other)[0]["kind"] == "manual"


def test_import_restores_as_new_project(tmp_path):
    ws, usb, ws_b = workspace(tmp_path), workspace(tmp_path, "usb"), workspace(tmp_path, "profile-b")
    p = project_with_everything(ws)
    (p.root / "wiki" / "terms").mkdir()
    (p.root / "wiki" / "terms" / "순매출.md").write_text("# 순매출\n", encoding="utf-8")
    zip_path = backup.create(p, "export", target=usb)
    sent = {rel: data for rel, data in tree(p.root).items() if rel in names_of(zip_path)}
    with client(ws_b) as c:  # another PC: another workspace, no project, the same program
        found = post(c, "/api/backups/scan", {"folder": str(usb)}).json()
        assert [item["kind"] for item in found["backups"]] == ["export"]
        assert post(c, "/api/backups/restore", {"file": zip_path.name, "name": "가져옴", "place": found["place"]}).status_code == 202
        assert settle(c, "/api/backups", "restore")["restore"]["error"] is None
        opened = c.get("/api/projects/가져옴").json()
        join_threads()
        assert opened["warehouse"]["exists"] is False  # it asks for a sync
        assert len(c.get("/api/projects/가져옴/chats").json()["nodes"]) == 1
        assert [f["path"] for f in c.get("/api/projects/가져옴/sources/docs/files").json()["files"]] == ["폴더/안내.md"]
    got = tree(ws_b / "가져옴")
    assert got == sent  # byte for byte what the export took, nothing added
    assert "wiki/terms/순매출.md" in got and "categories.yml" in got and "evals.yml" in got
    # No schedule, no history of this PC, no database; and the key never was in it.
    assert not [rel for rel in got if rel.startswith("local/") and rel != "local/version.json"]
    assert not any(rel.startswith(("warehouse", "repos/", "sites/", "artifacts/")) for rel in got)
    assert not (ws_b / "가져옴" / "local" / "autosync.json").exists() and (usb / zip_path.name).exists()


def test_import_reports_folder_sources_to_connect(tmp_path):
    ws, usb, ws_b = workspace(tmp_path), workspace(tmp_path, "usb"), workspace(tmp_path, "profile-b")
    data = tmp_path / "data"
    data.mkdir()
    p = project_with_everything(ws)
    for name in ("sales", "contracts"):
        (data / name).mkdir()
        sources.add(p, str(data / name), name)
    with_folders = backup.create(p, "export", target=usb)
    shutil.rmtree(data)  # the other PC has no such folders
    plain = Project(ws / "plain")
    plain.init()
    without = backup.create(plain, "export", target=usb)
    assert backup.restore(ws_b, with_folders.name, "a", usb) == 2 and backup.restore(ws_b, without.name, "b", usb) == 0
    with client(ws_b) as c:
        place = post(c, "/api/backups/scan", {"folder": str(usb)}).json()["place"]
        for file, name, count in ((with_folders.name, "n1", 2), (without.name, "n2", 0)):
            assert post(c, "/api/backups/restore", {"file": file, "name": name, "place": place}).status_code == 202
            state = settle(c, "/api/backups", "restore")["restore"]
            assert state["error"] is None and state["folder_sources"] == count, state
        shown = c.get("/api/projects/n1/sources/paths").json()["sources"]  # still the folders of the PC it came from
        assert [(row["name"], row["path"], row["exists"]) for row in shown] == [
            (name, str((data / name).resolve()), False) for name in ("sales", "contracts")]
        assert c.get("/api/backups").json()["restore"]["folder_sources"] == 0  # the last restore had none


def test_export_name_is_listed(tmp_path):
    ws = workspace(tmp_path)
    p = project_with_everything(ws)
    made = backup.create(p, "export")
    assert backup.FILE_NAME.fullmatch(made.name)[3] == "export" and made.name.startswith("shop-")
    with client(ws) as c:
        join_threads()
        listed = c.get("/api/backups").json()["backups"]
        item = next(i for i in listed if i["file"] == made.name)
        assert item["kind"] == "export" and item["project"] == "shop" and item["where"] == "folder"
        assert item["bytes"] == made.stat().st_size
        assert post(c, "/api/backups", {"file": made.name}, "DELETE").json() == {"deleted": made.name}
    assert not made.exists()


def test_cli_export_and_import(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)  # a relative folder of the command line is taken from here
    ws, out, ws_b = workspace(tmp_path), workspace(tmp_path, "usb"), tmp_path / "profile-b"
    p = project_with_everything(ws)
    data = tmp_path / "data"
    data.mkdir()
    sources.add(p, str(data), "sales")
    cli.main(["export", str(p.root), str(out)])
    shown = capsys.readouterr().out
    (made,) = [path for path in out.iterdir() if path.name.endswith("-export.zip")]
    assert "내보냈습니다" in shown and "API 키와 AI 연결 설정은 들어가지 않습니다." in shown
    assert any(n.startswith("chats/") for n in names_of(made))
    cli.main(["export", str(p.root), str(out), "--no-chats", "--no-uploads", "--no-wiki", "--reports"])
    capsys.readouterr()
    lean = max(out.iterdir(), key=lambda path: path.stat().st_mtime_ns if path != made else 0)
    names = names_of(lean)
    assert lean != made and "artifacts/report.pptx" in names
    assert not any(n.startswith(("chats/", "uploads/", "wiki/")) for n in names)
    for argv in (["export", str(p.root), str(ws / "inside")], ["export", str(tmp_path / "nothing"), str(out)]):
        with pytest.raises(SystemExit):
            cli.main(argv)
    assert not (ws / "inside").exists()
    capsys.readouterr()

    cli.main(["import", str(made), "--name", "neu", str(ws_b)])
    said = capsys.readouterr().out
    assert "가져왔습니다" in said and "폴더 자료 1개" in said
    assert (ws_b / "neu" / "project.yaml").is_file() and (ws_b / "neu" / "chats").is_dir()
    for argv in (["import", str(made), "--name", "neu", str(ws_b)],  # the name is taken
                 ["import", str(out / "other-20260101-000000-export.zip"), "--name", "x", str(ws_b)],  # not in the folder
                 ["import", str(made), "--name", "a/b", str(ws_b)]):
        with pytest.raises(SystemExit):
            cli.main(argv)
    assert [name for name in os.listdir(ws_b) if not name.startswith(".")] == ["neu"]  # the refused ones made nothing


@pytest.mark.parametrize("kind", ["manual", "auto", "upgrade", "export"])
def test_custom_writing_style_backup_and_export_choice(tmp_path, kind):
    from askdb import writing_styles as styles

    project = Project(tmp_path / "project")
    project.init()
    style = styles.save_template(project, {**styles.BUILTIN["technical"], "name": "회사 보고서",
                                           "sections": ["이번 주", "다음 주"]})
    styles.remember(project, "project", style["id"])
    (project.root / "styles" / "private.json").write_text("private")
    path = backup.create(project, kind)
    backup.restore(tmp_path, path.name, "copy")
    copy = Project(tmp_path / "copy")
    assert styles.catalog(copy)[style["id"]] == style
    assert not (copy.root / "styles" / "private.json").exists()
    if kind == "export":
        assert not (copy.local / "writing.json").exists()
        without = backup.create(project, "export", options=set(backup.EXPORT_OPTIONS) - {"styles"})
        assert not any(name.startswith("styles/") for name in names_of(without))
    else:
        assert styles.resolve(copy) == style
