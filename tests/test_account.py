"""The account folder (one fixed place for every preference), ui.json, the offer to copy what an earlier
askdb left elsewhere, and the settings backup (askdb/account.py, legacy.py, prefsbackup.py, web_account.py)."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import account, backends, backup, legacy, location, osdep, prefsbackup, vault, web
from askdb.config import Project

CANARY = "sk-canary-Zq81-never-in-any-archive-7731"
PORT, TOKEN = 8765, "test-token"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


def tree(folder: Path) -> dict:
    """Every file under `folder` with its bytes' digest and mtime: what "untouched" means."""
    out = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(folder))] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    return out


def make_project(folder: Path, name: str, text: str = "name: x\n") -> Path:
    (folder / name / "chats").mkdir(parents=True, exist_ok=True)
    (folder / name / "project.yaml").write_text(text, encoding="utf-8")
    (folder / name / "chats" / "c1.json").write_text("{}", encoding="utf-8")
    return folder / name


@contextlib.contextmanager
def serving(place, port=PORT):
    app = web.create_app(place, port, TOKEN)
    base = f"http://127.0.0.1:{port}"
    with TestClient(app, base_url=base, follow_redirects=False) as c:
        c.cookies.set(f"askdb_{port}", TOKEN)
        c.headers.update({"Origin": base})
        yield c


def default_place():
    return location.prepare(location.resolve(None, False))


# --- one fixed account folder ---------------------------------------------------------------------

def test_account_folder_does_not_follow_the_current_or_program_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_CONFIG_DIR")
    monkeypatch.setattr(osdep, "config_home", lambda: tmp_path / "appdata" / "askdb")
    seen = set()
    for where in ("x", "y/z"):
        (tmp_path / where).mkdir(parents=True)
        monkeypatch.chdir(tmp_path / where)
        for program in (tmp_path / "askdb-0.8.3" / "askdb", None):
            monkeypatch.setattr(osdep, "program_dir", lambda program=program: program)
            seen.add((account.folder(), backends.settings_path(), vault.path(), location.path()))
    assert seen == {(tmp_path / "appdata" / "askdb", tmp_path / "appdata" / "askdb" / "settings.json",
                     tmp_path / "appdata" / "askdb" / "vault.json", tmp_path / "appdata" / "askdb" / "location.json")}
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "chosen"))  # the override still wins
    assert account.folder() == tmp_path / "chosen" and account.origin() == "env"


def test_config_home_per_system(monkeypatch, tmp_path):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roam"))
    assert osdep.config_home() == tmp_path / "roam" / "askdb" and osdep.legacy_config_homes() == []
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setattr(osdep, "macos", lambda: False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert osdep.config_home() == tmp_path / "xdg" / "askdb"
    assert osdep.legacy_config_homes() == [Path.home() / ".config" / "askdb"]
    monkeypatch.setattr(osdep, "macos", lambda: True)  # macOS keeps the folder every release used
    assert osdep.config_home() == Path.home() / ".config" / "askdb"


def test_unwritable_account_folder_is_a_loud_error_never_a_temp_folder(monkeypatch, tmp_path):
    blocker = tmp_path / "file-not-folder"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(blocker / "askdb"))
    assert account.probe() is not None
    with pytest.raises(account.AccountError) as caught:
        account.ensure_writable()
    assert "ASKDB_CONFIG_DIR" in str(caught.value) and "임시 폴더로 대신 쓰지 않습니다" in str(caught.value)
    with pytest.raises(account.AccountError):
        account.save_ui({"askdb.theme": "dark"})
    report = account.report(None)
    assert report["writable"] is False and report["write_error"]


def test_report_names_every_file_and_reads_no_value(tmp_path):
    vault.put("direct", "bearer", "https://h.example", CANARY)
    found = account.report(tmp_path / "projects")
    names = {item["name"] for item in found["files"] + found["logs"]}
    assert {"settings.json", "vault.json", "location.json", "ui.json", "share.json", "app.log"} <= names
    assert found["writable"] is True and CANARY not in json.dumps(found)
    assert any(line.startswith("설정 폴더: ") for line in account.startup_lines(tmp_path))
    assert CANARY not in "\n".join(account.startup_lines(tmp_path))


# --- ui.json ----------------------------------------------------------------------------------------

def test_ui_prefs_survive_a_changed_port_and_upload_once():
    place = default_place()
    with serving(place, 8765) as c:
        assert c.get("/api/ui").json()["prefs"] is None
        mine = {"askdb.theme": "dark", "askdb.ui": {"density": "compact", "diffMode": "unified"}}
        reply = c.put("/api/ui", json={"prefs": mine, "first": True}).json()
        assert reply["prefs"] == mine
        other = c.put("/api/ui", json={"prefs": {"askdb.theme": "light"}, "first": True}).json()  # a second window
        assert other["kept"] is True and other["prefs"] == mine  # the first upload stays
    with serving(location.prepare(location.resolve(None, False)), 8770) as c:  # another port, another origin
        assert c.get("/api/ui").json()["prefs"] == mine
        assert c.put("/api/ui", json={"prefs": {"askdb.mode": "desktop"}}).json()["prefs"] == {"askdb.mode": "desktop"}
        assert c.put("/api/ui", json={"prefs": {"evil": 1}}).status_code == 400
        assert c.put("/api/ui", json={"prefs": {"askdb.theme": "pink"}}).status_code == 400
    data = json.loads(account.ui_path().read_text(encoding="utf-8"))
    assert data["prefs"] == {"askdb.mode": "desktop"}
    if osdep.has_modes():
        assert stat.S_IMODE(account.ui_path().stat().st_mode) == 0o600


def test_account_route_and_open_folder(monkeypatch):
    opened = []
    monkeypatch.setattr(osdep, "reveal", opened.append)
    with serving(default_place()) as c:
        found = c.get("/api/data/account").json()
        assert found["folder"] == str(account.folder()) and found["writable"] is True
        assert c.post("/api/data/account/open", json={"which": "workspace"}).status_code == 200
        assert c.post("/api/data/account/open", json={"which": "/etc"}).status_code == 400
    assert opened and Path(opened[0]).parent == location.resolve(None, False).path


# --- the earlier askdb's places -------------------------------------------------------------------

def versions(monkeypatch, tmp_path) -> tuple[Path, Path]:
    """The program unzipped as askdb-0.8.5-windows-x64/askdb, with 0.8.3's folder beside it."""
    apps = tmp_path / "Downloads"
    program = apps / "askdb-0.8.5-windows-x64" / "askdb"
    program.mkdir(parents=True)
    old = apps / "askdb-0.8.3-windows-x64" / "askdb" / "projects"
    make_project(old, "sales")
    make_project(old, "shared", "name: old\n")
    monkeypatch.setattr(osdep, "program_dir", lambda: program)
    return program, old


def test_sibling_version_folder_is_found_and_copied_without_touching_it(monkeypatch, tmp_path):
    _, old = versions(monkeypatch, tmp_path)
    place = default_place()
    make_project(place.path, "shared", "name: mine\n")  # both places hold data
    before = tree(old)
    found = legacy.scan(place.path)
    assert found["offer"] and [item["path"] for item in found["projects"]] == [str(old.resolve())]
    item = found["projects"][0]
    assert item["in_program"] and item["clashes"] == ["shared"] and item["modified"]
    assert found["here"]["workspace"]["count"] == 1 and found["here"]["workspace"]["modified"]
    result = legacy.import_projects(old, place.path)
    assert result["copied"] == ["sales"] and [s["name"] for s in result["skipped"]] == ["shared"]
    assert (place.path / "shared" / "project.yaml").read_text(encoding="utf-8") == "name: mine\n"  # never overwritten
    assert (place.path / "sales" / "chats" / "c1.json").is_file()
    assert tree(old) == before  # nothing moved, changed or deleted
    assert not list(place.path.glob(".askdb-import-*"))
    assert not legacy.scan(place.path)["offer"]  # nothing left to copy: not offered again


def test_cwd_projects_offered_when_default_is_elsewhere(monkeypatch, tmp_path):
    monkeypatch.setenv("ASKDB_HOME", str(tmp_path / "home"))
    make_project(tmp_path / "projects", "alpha")
    place = default_place()
    found = legacy.scan(place.path)
    assert [item["projects"] for item in found["projects"]] == [["alpha"]]
    assert not found["projects"][0]["in_program"]
    assert legacy.scan(place.path, pinned=True)["projects"] == []  # a place given on the command line: nothing offered
    legacy.dismiss(found["projects"][0]["path"])
    assert not legacy.scan(place.path)["offer"]  # 그대로 쓰기 is remembered


def test_a_held_old_place_is_refused(monkeypatch, tmp_path):
    _, old = versions(monkeypatch, tmp_path)
    place = default_place()
    handle = location.hold(old)
    try:
        with pytest.raises(legacy.LegacyError):
            legacy.import_projects(old, place.path)
    finally:
        location.release(handle)
    assert not (place.path / "sales").exists()


def test_old_settings_folder_is_copied_with_private_modes_and_never_over_newer(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_CONFIG_DIR")
    new, old = tmp_path / "newcfg", tmp_path / "oldcfg"
    monkeypatch.setattr(osdep, "config_home", lambda: new)
    monkeypatch.setattr(osdep, "legacy_config_homes", lambda: [old])
    old.mkdir()
    (old / "settings.json").write_text(json.dumps({"backend": "claude_api", "cite": False}), encoding="utf-8")
    (old / "vault.json").write_text(json.dumps({"version": 1, "items": {}}), encoding="utf-8")
    (old / "ui.json").write_text(json.dumps({"prefs": {"askdb.theme": "dark"}}), encoding="utf-8")
    found = legacy.scan(None)
    assert [item["path"] for item in found["settings"]] == [str(old)]
    (new).mkdir()
    (new / "ui.json").write_text(json.dumps({"prefs": {"askdb.theme": "light"}}), encoding="utf-8")
    os.utime(old / "ui.json", (1, 1))  # the old one is older
    before = tree(old)
    result = legacy.import_settings(old)
    assert sorted(result["copied"]) == ["settings.json", "vault.json"]
    assert json.loads((new / "ui.json").read_text(encoding="utf-8"))["prefs"]["askdb.theme"] == "light"
    replaced = legacy.import_settings(old, replace=True)
    assert "ui.json" not in replaced["copied"] and any(k["name"] == "ui.json" for k in replaced["kept"])
    if osdep.has_modes():
        for name in ("settings.json", "vault.json"):
            assert stat.S_IMODE((new / name).stat().st_mode) == 0o600
    assert tree(old) == before


def test_settings_replace_keeps_a_copy_of_what_it_replaces(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_CONFIG_DIR")
    new, old = tmp_path / "newcfg", tmp_path / "oldcfg"
    monkeypatch.setattr(osdep, "config_home", lambda: new)
    monkeypatch.setattr(osdep, "legacy_config_homes", lambda: [old])
    old.mkdir(), new.mkdir()
    (new / "settings.json").write_text('{"cite": true}', encoding="utf-8")
    os.utime(new / "settings.json", (1, 1))
    (old / "settings.json").write_text('{"cite": false}', encoding="utf-8")
    result = legacy.import_settings(old, replace=True)
    assert result["copied"] == ["settings.json"] and result["safety"]
    assert json.loads((Path(result["safety"]) / "settings.json").read_text(encoding="utf-8")) == {"cite": True}
    assert json.loads((new / "settings.json").read_text(encoding="utf-8")) == {"cite": False}


def test_no_settings_offer_when_the_folder_was_chosen(monkeypatch, tmp_path):
    monkeypatch.setattr(osdep, "legacy_config_homes", lambda: [tmp_path])
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    assert legacy.scan(None)["settings"] == []  # ASKDB_CONFIG_DIR is set by the tests


def test_legacy_routes(monkeypatch, tmp_path):
    _, old = versions(monkeypatch, tmp_path)
    with serving(default_place()) as c:
        found = c.get("/api/data/legacy").json()
        assert found["offer"]
        assert c.post("/api/data/legacy/import", json={"kind": "projects", "path": str(tmp_path)}).status_code == 404
        assert c.post("/api/data/legacy/import", json={"kind": "projects", "path": found["projects"][0]["path"]}).status_code == 200
        for _ in range(200):
            state = c.get("/api/data/legacy").json()["import"]
            if not state["running"]:
                break
        assert state["result"]["copied"] == ["sales", "shared"]
        assert c.get("/api/status").json()["projects"]  # the copies are projects of this place now


# --- the settings backup --------------------------------------------------------------------------

def configure(tmp_path: Path) -> Path:
    """Settings with consents, a program path that exists, a proxy; ui, share, wider use, location; a key."""
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    settings = backends.defaults()
    settings["backend"] = "claude_code" if "claude_code" in settings else settings["backend"]
    adapter = next(iter(backends.apps.ADAPTERS))
    settings[adapter].update(bin=str(program), consent={"backend": adapter, "login": "personal", "at": "2026-12-01T00:00:00",
                                                        "version": 1},
                             env={"names": ["HTTPS_PROXY"], "origins": ["user"], "at": "2026-12-01T00:00:00", "version": 1})
    settings["proxy"] = {"mode": "manual", "address": "proxy.example.com:8080", "no_proxy": ""}
    settings["proofs"] = [{"key": "k", "ok": True, "at": "2026-12-01T00:00:00", "failed": []}]
    settings["wiki"] = {"me": "홍길동"}
    backends.save_settings(settings)
    account.save_ui({"askdb.theme": "dark", "askdb.ui": {"density": "compact"}})
    account.write_private(account.folder() / "share.json", json.dumps({"enabled": True, "address": "10.0.0.5", "port": 8899}).encode())
    account.write_private(account.folder() / "app-wider.json", json.dumps(
        {adapter: {"features": {"evals": {"on": True, "at": "x", "version": 1}}, "caps": {"hour": 5, "day": 50}}}).encode())
    location.update(workspace=str(tmp_path / "ws"), backup={"folder": None, "keep": 7})
    vault.put("direct", "bearer", "https://h.example", CANARY)
    return program


def files_now() -> dict:
    return {name: json.loads((account.folder() / name).read_text(encoding="utf-8"))
            for name in prefsbackup.IN_ARCHIVE if (account.folder() / name).exists()}


def every_byte(path: Path) -> bytes:
    raw = path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        return raw + b"".join(archive.read(name) for name in archive.namelist())


def test_round_trip_on_the_same_pc_restores_identical_settings(tmp_path):
    configure(tmp_path)
    loaded, files = backends.load_settings()[0], files_now()
    made = prefsbackup.create(tmp_path / "out")
    assert CANARY.encode() not in every_byte(made)  # no key without the explicit encrypted option
    shutil.rmtree(account.folder())  # the account folder is gone
    assert prefsbackup.preview(made)["same_pc"] is True
    done = prefsbackup.restore(made, apply_location=True)
    assert backends.load_settings()[0] == loaded and files_now() == files
    assert not done["vault_restored"] and not vault.path().exists()  # documented: keys are not in it
    assert Path(done["safety"]).name.startswith("settings.before-restore-")
    if osdep.has_modes():
        assert stat.S_IMODE(made.stat().st_mode) == 0o600


def test_vault_only_encrypted_and_only_when_asked(tmp_path):
    configure(tmp_path)
    with pytest.raises(prefsbackup.ArchiveError):
        prefsbackup.create(tmp_path / "out", include_vault=True, passphrase="short")
    made = prefsbackup.create(tmp_path / "out", include_vault=True, passphrase="correct horse")
    assert CANARY.encode() not in every_byte(made)
    vault.drop("direct")
    with pytest.raises(prefsbackup.ArchiveError, match="암호가 맞지 않습니다"):
        prefsbackup.restore(made, passphrase="wrong passphrase")
    assert vault.describe("direct")["present"] is False  # nothing was applied
    prefsbackup.restore(made, passphrase="correct horse")
    assert vault.get("direct", "https://h.example") == CANARY
    shown = prefsbackup.preview(made)
    assert CANARY not in json.dumps(shown, ensure_ascii=False)


def test_restore_on_another_pc_clears_consents_and_asks_about_the_location(monkeypatch, tmp_path):
    program = configure(tmp_path)
    here = location.read()[0]["workspace"]
    made = prefsbackup.create(tmp_path / "out")
    location.update(workspace=str(tmp_path / "other-ws"))
    monkeypatch.setattr(prefsbackup, "machine", lambda: "another-pc")
    shown = prefsbackup.preview(made)
    assert not shown["same_pc"] and shown["cleared"] and shown["location"]["archive"] == here
    assert shown["location"]["applied"] is False
    prefsbackup.restore(made)
    settings = backends.load_settings()[0]
    adapter = next(iter(backends.apps.ADAPTERS))
    assert settings[adapter]["consent"] is None and settings[adapter]["env"] is None and settings["proofs"] == []
    assert settings[adapter]["bin"] == str(program)  # a program that is here stays
    assert settings["wiki"] == {"me": "홍길동"} and settings["proxy"]["address"] == "proxy.example.com:8080"
    wider = json.loads((account.folder() / "app-wider.json").read_text(encoding="utf-8"))[adapter]
    assert wider["features"] == {} and wider["caps"] == {"hour": 5, "day": 50}
    share = json.loads((account.folder() / "share.json").read_text(encoding="utf-8"))
    assert share["enabled"] is False and share["address"] is None
    assert location.read()[0]["workspace"] == str(tmp_path / "other-ws")  # not applied without asking


def test_restore_on_another_pc_clears_the_claude_api_consent_and_never_carries_lan_or_run_state(monkeypatch, tmp_path):
    """Several connections (settings v2): the Claude API send consent is this PC's, like the others. The
    다른 PC에서 열기 file (its access key) and the runtime folder are never in a settings backup."""
    configure(tmp_path)
    settings = backends.load_settings()[0]
    settings["claude_api"] = {**settings.get("claude_api", {}), "consent": {"at": "2026-12-01T00:00:00", "text": 1}}
    backends.save_settings(settings)
    assert backends.load_settings()[0]["claude_api"].get("consent")
    account.write_private(account.folder() / "lan.json", json.dumps({"enabled": True, "key": CANARY}).encode())
    (account.folder() / "run").mkdir(exist_ok=True)
    (account.folder() / "run" / "ports.json").write_text(json.dumps({"x": 8899}), encoding="utf-8")
    assert "lan.json" not in prefsbackup.IN_ARCHIVE and "run" not in prefsbackup.IN_ARCHIVE
    made = prefsbackup.create(tmp_path / "out")
    with zipfile.ZipFile(made) as archive:
        names = archive.namelist()
        assert not any(n.endswith("lan.json") or "/run/" in n or n.startswith("run/") for n in names)
        assert all(CANARY.encode() not in archive.read(n) for n in names)
    monkeypatch.setattr(prefsbackup, "machine", lambda: "another-pc")
    shown = prefsbackup.preview(made)
    assert "claude_api: Claude API 전송 동의" in shown["cleared"]
    prefsbackup.restore(made)
    assert not backends.load_settings()[0]["claude_api"].get("consent")


def test_a_missing_program_path_is_cleared_on_any_pc(tmp_path):
    program = configure(tmp_path)
    made = prefsbackup.create(tmp_path / "out")
    program.unlink()
    shown = prefsbackup.preview(made)
    assert shown["paths_cleared"] and shown["paths_cleared"][0]["path"] == str(program)
    prefsbackup.restore(made)
    adapter = next(iter(backends.apps.ADAPTERS))
    assert backends.load_settings()[0][adapter]["bin"] is None


def forged(tmp_path: Path, manifest_changes: dict | None = None, extra: dict | None = None, tamper: bool = False) -> Path:
    data, manifest = prefsbackup.build()
    manifest = {**manifest, **(manifest_changes or {})}
    out = tmp_path / "forged" / "askdb-settings-20261216-120000.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            body = source.read(name)
            if name == prefsbackup.MANIFEST:
                body = json.dumps(manifest).encode()
            elif tamper and name == "files/settings.json":
                body = body.replace(b"}", b', "cite": false}', 1)
            target.writestr(name, body)
        for name, body in (extra or {}).items():
            target.writestr(name, body)
    return out


@pytest.mark.parametrize("changes, extra, tamper, words", [
    ({"app_version": "99.0.0"}, None, False, "더 새 askdb"),
    ({"schema": 2}, None, False, "더 새 askdb"),
    ({"format": "something"}, None, False, "설정 백업이 아닙니다"),
    (None, {"files/../../evil.json": b"{}"}, False, "알 수 없는 항목"),
    (None, None, True, "깨졌습니다"),
])
def test_bad_archives_are_refused_and_change_nothing(tmp_path, changes, extra, tamper, words):
    configure(tmp_path)
    before = files_now()
    path = forged(tmp_path, changes, extra, tamper)
    with pytest.raises(prefsbackup.ArchiveError, match=words):
        prefsbackup.restore(path)
    assert files_now() == before
    assert not list(account.folder().glob("settings.before-restore-*"))


def test_a_project_backup_is_refused_as_a_settings_backup(tmp_path):
    bad = tmp_path / "x.zip"
    with zipfile.ZipFile(bad, "w") as out:
        out.writestr("askdb-backup.json", "{}")
    with pytest.raises(prefsbackup.ArchiveError, match="프로젝트 복원"):
        prefsbackup.read(bad)


def test_apply_is_atomic_when_a_write_fails(monkeypatch, tmp_path):
    configure(tmp_path)
    made = prefsbackup.create(tmp_path / "out")
    account.save_ui({"askdb.theme": "light"})
    backends.update_settings({"cite": False})
    before = files_now()
    real, calls = osdep.replace, []

    def flaky(src, dst, *args, **kwargs):
        calls.append(dst)
        if str(src).endswith(".restore-%d.tmp" % os.getpid()) and len([c for c in calls]) >= 2:
            raise OSError(28, "No space left on device")
        return real(src, dst, *args, **kwargs)
    monkeypatch.setattr(osdep, "replace", flaky)
    with pytest.raises(prefsbackup.ArchiveError, match="원래 설정 그대로입니다"):
        prefsbackup.restore(made, apply_location=True)
    monkeypatch.setattr(osdep, "replace", real)
    assert files_now() == before
    assert not list(account.folder().glob(".*.restore-*.tmp"))


def test_settings_backup_routes_never_carry_the_key(tmp_path):
    configure(tmp_path)
    with serving(location.prepare(location.Place(tmp_path / "ws", "saved", "new"))) as c:
        made = c.post("/api/settings-backups", json={}).json()
        assert made["file"].startswith("askdb-settings-") and CANARY not in json.dumps(made)
        listed = c.get("/api/settings-backups").json()
        assert [item["file"] for item in listed["archives"]] == [made["file"]]
        shown = c.post("/api/settings-backups/preview", json={"file": made["file"]})
        assert shown.status_code == 200 and CANARY not in shown.text
        assert c.post("/api/settings-backups/preview", json={"file": "../vault.json"}).status_code == 400
        done = c.post("/api/settings-backups/restore", json={"file": made["file"]})
        assert done.status_code == 200 and CANARY not in done.text
        archive = Path(made["folder"]) / made["file"]
        assert CANARY.encode() not in every_byte(archive)


def test_project_backup_with_settings_is_a_separate_file(tmp_path):
    configure(tmp_path)
    place = location.prepare(location.Place(tmp_path / "ws", "saved", "new"))
    Project(place.path / "alpha").init()
    with serving(place) as c:
        reply = c.post("/api/projects/alpha/backup", json={"with_settings": True})
        assert reply.status_code == 202 and reply.json()["settings_file"].startswith("askdb-settings-")
        for _ in range(200):
            if not c.get("/api/projects/alpha/backup").json()["running"]:
                break
    zips = sorted((place.path / "_backups").glob("alpha-*.zip"))
    assert zips
    with zipfile.ZipFile(zips[0]) as archive:
        assert not any("settings.json" in name or "vault" in name for name in archive.namelist())
        assert CANARY.encode() not in b"".join(archive.read(name) for name in archive.namelist())


def test_project_backup_restores_the_projects_own_settings(tmp_path):
    place = default_place()
    project = Project(place.path / "alpha")
    project.init()
    project.save({"sources": [], "name": "알파", "custom": {"keep": True}})
    (project.root / "categories.yml").write_text("a: b\n", encoding="utf-8")
    path = backup.create(project, "manual")
    backup.restore(place.path, Path(path).name if not isinstance(path, str) else Path(path).name, "alpha2")
    again = Project(place.path / "alpha2")
    assert again.load() == project.load()
    assert (again.root / "categories.yml").read_text(encoding="utf-8") == "a: b\n"


def test_cli_account_backup_and_restore(monkeypatch, tmp_path, capsys):
    from askdb import cli

    configure(tmp_path)
    loaded = backends.load_settings()[0]
    cli.main(["account", "backup", "--folder", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert CANARY not in out
    made = next((tmp_path / "out").glob("askdb-settings-*.zip"))
    backends.update_settings({"cite": False})
    cli.main(["account", "restore", str(made), "--yes", "--apply-location"])
    out = capsys.readouterr().out
    assert "복원했습니다" in out and CANARY not in out
    assert backends.load_settings()[0] == loaded


def test_static_ui_wires_the_account_pieces():
    read = {path.name: path.read_text(encoding="utf-8") for path in web.STATIC.glob("*.js")}
    app, page = read["app.js"], read["account.js"]
    assert "uiprefs.sync()" in app and "uiprefs.changed(allPrefs)" in app and "lookForLegacy()" in app
    assert "이전 위치에서 ${wordsOf(data)} 찾았습니다: " in page and "그대로 쓰기" in page and "가져오기…" in page
    assert "비밀 저장소 포함" in page and "settings.before-restore" in page and "설정 폴더 열기" in page
    settings = read["settings.js"]
    assert "설정 백업과 복원" in settings and "설정 포함" in settings and "settingsBackupCard(secs.prefs.card)" in settings
    assert "ui.json" in read["uiprefs.js"]
    for text in (page, read["uiprefs.js"]):
        assert "innerHTML" not in text and "insertAdjacentHTML" not in text
