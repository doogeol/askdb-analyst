"""The storage location: the saved setting, its resolution, the one gate `check`, the probe,
the markers and the instance lock (design §1)."""
import json
import os
import stat
import sys
import threading
import time
import unicodedata
from collections import namedtuple
from pathlib import Path

import pytest

from askdb import backends, location, osdep

Usage = namedtuple("Usage", "total used free")


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


def project(folder: Path, name: str = "alpha") -> None:
    (folder / name).mkdir(parents=True)
    (folder / name / "project.yaml").write_text("name: x\n", encoding="utf-8")


def codes(report: dict, key: str = "problems") -> list[str]:
    return [item["code"] for item in report[key]]


def save_raw(data) -> None:
    location.path().parent.mkdir(parents=True, exist_ok=True)
    location.path().write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def home_at(monkeypatch, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(folder))
    return folder


# --- resolution -------------------------------------------------------------------------------

def test_default_is_data_home_projects_when_frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(osdep, "data_home", lambda: tmp_path / "data")
    assert location.default_workspace(True) == (tmp_path / "data" / "projects").resolve()
    place = location.resolve(None, True)
    assert (place.path, place.origin, place.state) == ((tmp_path / "data" / "projects").resolve(), "default", "new")
    assert place.how == "기본 위치" and place.usable and not place.pinned and not place.path.exists()


def test_default_is_the_same_from_source_and_any_folder_or_program_folder(monkeypatch, tmp_path):
    """Since 0.8.5 the default does not follow the current folder, the program's folder or its version."""
    monkeypatch.setenv("ASKDB_HOME", str(tmp_path / "home-data"))
    seen = set()
    for where in ("a", "b/c"):
        (tmp_path / where).mkdir(parents=True)
        monkeypatch.chdir(tmp_path / where)
        for frozen in (False, True):
            for program in (tmp_path / "askdb-0.8.3" / "askdb", tmp_path / "askdb-0.8.4" / "askdb", None):
                monkeypatch.setattr(osdep, "program_dir", lambda program=program: program)
                seen.add(location.resolve(None, frozen).path)
    assert seen == {(tmp_path / "home-data" / "projects").resolve()}


def test_default_without_askdb_home_is_the_system_data_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_HOME")
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert location.default_workspace(False) == (tmp_path / "local" / "askdb" / "projects").resolve()
    monkeypatch.setenv("ASKDB_HOME", "relative/folder")  # not a whole path: ignored
    assert location.default_workspace(False) == (tmp_path / "local" / "askdb" / "projects").resolve()


def test_cli_argument_wins_over_env_saved_default(monkeypatch, tmp_path):
    location.update(workspace=str(tmp_path / "saved"))
    monkeypatch.setenv("ASKDB_DATA_DIR", str(tmp_path / "env"))
    place = location.resolve(Path("given"), False)
    assert (place.origin, place.path, place.pinned, place.how) == ("cli", (tmp_path / "given").resolve(), True, "명령줄에서 지정")
    assert place.state == "new"


def test_env_wins_over_saved(monkeypatch, tmp_path):
    location.update(workspace=str(tmp_path / "saved"))
    monkeypatch.setenv("ASKDB_DATA_DIR", str(tmp_path / "env"))
    place = location.resolve(None, False)
    assert (place.origin, place.path, place.pinned) == ("env", (tmp_path / "env").resolve(), True)
    assert place.state == "missing" and place.how == "환경 변수 ASKDB_DATA_DIR"


def test_saved_wins_over_default(tmp_path):
    (tmp_path / "saved").mkdir()
    location.update(workspace=str(tmp_path / "saved"))
    place = location.resolve(None, False)
    assert (place.origin, place.path, place.state, place.how) == ("saved", (tmp_path / "saved").resolve(), "ok", "설정에서 지정")
    assert not place.pinned


def test_blank_env_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("ASKDB_DATA_DIR", "   ")
    assert location.resolve(None, False).origin == "default"


# --- the file ---------------------------------------------------------------------------------

def test_location_file_is_0600_in_0700_folder():
    location.update(workspace=None)
    assert location.path().is_file() and location.path().parent == backends.settings_path().parent
    if osdep.has_modes():
        assert stat.S_IMODE(location.path().stat().st_mode) == 0o600
        assert stat.S_IMODE(location.path().parent.stat().st_mode) == 0o700
    assert not list(location.path().parent.glob("*.tmp"))


def test_damaged_location_file_means_default_and_is_left_alone(tmp_path):
    save_raw("{not json")
    before = location.path().read_bytes()
    data, error = location.read()
    assert data == location.defaults() and error.startswith("저장 위치 설정 파일을 읽을 수 없어 기본 위치를 씁니다: ")
    project(tmp_path / "projects")
    place = location.resolve(None, False)
    assert (place.origin, place.state) == ("default", "ok")  # the default holds projects: it is used
    (tmp_path / "projects" / "alpha" / "project.yaml").unlink()
    place = location.resolve(None, False)  # nothing there: do not start quietly empty
    assert place.state == "unusable" and place.detail["problem"] == error
    assert location.path().read_bytes() == before
    save_raw({"workspace": 5, "recent": "x", "backup": {"keep": 99}})
    data, error = location.read()
    assert data["workspace"] is None and data["recent"] == [] and data["backup"]["keep"] == 5 and error


def test_unknown_keys_survive_a_rewrite():
    save_raw({"version": 1, "workspace": None, "future": {"a": [1, 2]}})
    location.update(set_at="2026-01-01T00:00:00")
    written = json.loads(location.path().read_text(encoding="utf-8"))
    assert written["future"] == {"a": [1, 2]} and written["set_at"] == "2026-01-01T00:00:00"
    location.remember(Path("/x"), "a" * 32)
    assert json.loads(location.path().read_text(encoding="utf-8"))["future"] == {"a": [1, 2]}


def test_relative_saved_path_is_unusable():
    save_raw({"workspace": "projects/mine"})
    place = location.resolve(None, False)
    assert (place.origin, place.state) == ("saved", "unusable")
    assert place.detail["problem"] == "전체 경로를 입력하세요. 예: D:\\askdb-data"


def test_saved_path_failing_rules_is_unusable(tmp_path):
    for bad, code in ((Path(tmp_path.anchor), "root"), (backends.settings_path().parent, "own")):
        save_raw({"workspace": str(bad)})
        place = location.resolve(None, False)
        assert (place.state, place.detail["code"]) == ("unusable", code), bad
    os.environ["ASKDB_DATA_DIR"] = str(backends.settings_path().parent / "inner")
    try:
        assert location.resolve(None, False).state == "unusable"
    finally:
        del os.environ["ASKDB_DATA_DIR"]


def test_saving_settings_json_does_not_touch_location():
    location.update(workspace=None, recent=["/a"])
    before = location.path().read_bytes()
    backends.update_settings({"cite": False})
    assert backends.settings_path().is_file() and location.path().read_bytes() == before
    location.update(set_at="2026-01-01T00:00:00")
    assert backends.load_settings()[0]["cite"] is False


def test_recent_keeps_five_newest_without_duplicates(tmp_path):
    folders = []
    for number in range(7):
        folder = tmp_path / f"w{number}"
        folder.mkdir()
        folders.append(str(folder))
        location.remember(folder, f"{number:032x}")
    location.remember(Path(folders[4]), "4".zfill(32))  # again: moves to the front, no second entry
    data = location.read()[0]
    assert data["recent"] == [folders[4], folders[6], folders[5], folders[3], folders[2]]
    assert data["workspace"] == folders[4] and data["workspace_id"] == "4".zfill(32) and data["set_at"]
    location.use_default(Path(folders[4]))
    data = location.read()[0]
    assert data["workspace"] is None and data["recent"][0] == folders[4] and len(data["recent"]) == 5
    assert location.recent_existing() == data["recent"]
    (tmp_path / "w6").rmdir()
    assert folders[6] not in location.recent_existing()


# --- check ------------------------------------------------------------------------------------

def test_check_refuses_relative_path(tmp_path):
    for typed in ("projects", "./x", "", "   ", str(tmp_path / "a\0b"), "/" + "x" * 1001):
        assert codes(location.check(typed, "use", None)) == ["relative"], repr(typed)
    refused = location.check("relative", "use", None)
    assert refused["problems"][0]["text"] == "전체 경로를 입력하세요. 예: D:\\askdb-data"
    with pytest.raises(ValueError):
        location.check(str(tmp_path), "nonsense", None)


def test_check_refuses_drive_root_and_home(monkeypatch, tmp_path):
    assert "root" in codes(location.check(tmp_path.anchor, "use", None))
    home = home_at(monkeypatch, tmp_path / "people" / "kim")
    assert "root" in codes(location.check(str(home), "use", None))
    assert "root" in codes(location.check(str(home.parent), "move", None))
    assert "root" not in codes(location.check(str(home / "askdb-data"), "use", None))
    assert "root" not in codes(location.check(tmp_path.anchor, "scan", None))  # reading a root is not a location


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder this account cannot look into")
def test_a_folder_beside_one_this_account_cannot_look_into(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    project(tmp_path, "shop")
    locked.chmod(0)
    try:
        assert location.projects(tmp_path) == ["shop"]
        assert "exists" in codes(location.check(str(tmp_path), "move", None))
        assert "no_parent" in codes(location.check(str(locked / "a" / "b"), "use", None))
    finally:
        locked.chmod(0o700)


def test_check_refuses_system_folders(monkeypatch, tmp_path):
    (tmp_path / "sys" / "inner").mkdir(parents=True)
    monkeypatch.setattr(osdep, "system_roots_os", lambda: [tmp_path / "sys"])
    for typed in (tmp_path / "sys", tmp_path / "sys" / "inner", tmp_path / "sys" / "new"):
        assert "system" in codes(location.check(str(typed), "use", None)), typed
    assert "system" in codes(location.check(str(tmp_path / "sys"), "scan", None))
    home = home_at(monkeypatch, tmp_path / "home")
    (home / ".ssh").mkdir()
    assert "system" in codes(location.check(str(home / ".ssh" / "keep"), "backup", None))
    assert "system" not in codes(location.check(str(tmp_path / "plain"), "use", None))
    if os.name != "nt":
        monkeypatch.undo()
        assert Path("/usr").resolve() in location.system_roots() and Path("/etc").resolve() in location.system_roots()


def test_check_refuses_config_folder_and_program_folder(monkeypatch, tmp_path):
    config = backends.settings_path().parent
    config.mkdir(parents=True)
    for typed in (config, config / "sub", config.parent):
        assert "own" in codes(location.check(str(typed), "use", None)), typed
    program = tmp_path / "app"
    program.mkdir()
    assert "own" not in codes(location.check(str(program / "data"), "use", None))
    monkeypatch.setattr(osdep, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(program / "askdb.exe"))
    assert "own" in codes(location.check(str(program / "data"), "use", None))
    assert "own" not in codes(location.check(str(tmp_path / "elsewhere"), "use", None))


def test_check_refuses_inside_a_project(tmp_path):
    project(tmp_path / "ws", "shop")
    (tmp_path / "ws" / "shop" / "sub").mkdir()
    for typed in (tmp_path / "ws" / "shop", tmp_path / "ws" / "shop" / "sub", tmp_path / "ws" / "shop" / "sub" / "new"):
        assert "in_project" in codes(location.check(str(typed), "use", None)), typed
    assert "in_project" not in codes(location.check(str(tmp_path / "ws"), "use", None))


def test_check_refuses_a_file(tmp_path):
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    report = location.check(str(tmp_path / "file.txt"), "use", None)
    assert codes(report) == ["not_dir"] and report["problems"][0]["text"] == "폴더가 아닙니다." and report["exists"]
    assert codes(location.check(str(tmp_path / "file.txt"), "scan", None)) == ["not_dir"]


def test_check_nonempty_foreign_folder_suggests_subfolder(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "report.txt").write_text("x", encoding="utf-8")
    report = location.check(str(tmp_path / "docs"), "use", None)
    assert report["kind"] == "other" and codes(report) == ["not_empty"]
    assert report["suggestion"] == str(tmp_path / "docs" / "askdb-data")
    assert report["problems"][0]["text"] == "비어 있지 않은 폴더입니다. 이 안에 askdb-data 폴더를 만들어 쓸까요?"
    (tmp_path / "docs" / "report.txt").unlink()
    (tmp_path / "docs" / ".DS_Store").write_text("x", encoding="utf-8")
    assert location.check(str(tmp_path / "docs"), "use", None)["kind"] == "empty"


def test_check_accepts_empty_and_missing_with_existing_parent(tmp_path):
    (tmp_path / "empty").mkdir()
    report = location.check(str(tmp_path / "empty"), "use", None)
    assert report["problems"] == [] and report["kind"] == "empty" and report["exists"]
    assert report["probe"]["no_write"] is None and report["free"] and report["need"] == 500 * 1024 * 1024
    report = location.check(str(tmp_path / "later"), "use", None)
    assert report["problems"] == [] and report["kind"] == "missing" and not report["exists"]
    report = location.check(str(tmp_path / "nowhere" / "deep"), "use", None)
    assert codes(report) == ["no_parent"] and report["problems"][0]["text"] == f"상위 폴더가 없습니다: {tmp_path / 'nowhere'}"
    assert codes(location.check(str(tmp_path / "later"), "scan", None)) == ["missing"]
    assert codes(location.check(str(tmp_path / "later"), "backup", None)) == []


def test_check_creates_nothing_without_create(tmp_path):
    before = sorted(os.listdir(tmp_path))
    report = location.check(str(tmp_path / "later"), "use", None)
    assert sorted(os.listdir(tmp_path)) == before and report["probe"] is None
    report = location.check(str(tmp_path / "later"), "use", None, create=True)
    assert report["problems"] == [] and report["exists"] and report["kind"] == "empty"
    assert (tmp_path / "later").is_dir() and os.listdir(tmp_path / "later") == []
    if osdep.has_modes():
        assert stat.S_IMODE((tmp_path / "later").stat().st_mode) == 0o700
    report = location.check(str(tmp_path / "x" / "y"), "use", None, create=True)  # only one level
    assert codes(report) == ["no_parent"] and not (tmp_path / "x").exists()


def test_check_recognises_workspace_by_marker_and_by_projects(tmp_path):
    (tmp_path / "marked").mkdir()
    ident = location.write_marker(tmp_path / "marked")
    project(tmp_path / "plain")
    project(tmp_path / "plain", "베타")
    report = location.check(str(tmp_path / "marked"), "use", None)
    assert report["kind"] == "workspace" and report["problems"] == [] and ident
    report = location.check(str(tmp_path / "plain"), "use", None)
    assert report["kind"] == "workspace" and report["projects"] == ["alpha", "베타"]
    here = next(item for item in report["warnings"] if item["code"] == "workspace_here")
    assert here["text"] == "이 폴더의 askdb 데이터를 엽니다. 프로젝트 2개: alpha, 베타"
    assert codes(location.check(str(tmp_path / "plain"), "move", tmp_path / "other")) == ["exists"]


def test_check_refuses_tombstoned_and_incoming_folders(tmp_path):
    (tmp_path / "gone").mkdir()
    (tmp_path / "gone" / location.TOMBSTONE).write_text(json.dumps({"to": "/x", "move": "a"}), encoding="utf-8")
    (tmp_path / "half").mkdir()
    (tmp_path / "half" / location.INCOMING).write_text("{broken", encoding="utf-8")  # unreadable still counts
    for purpose in ("use", "move"):
        assert "moved" in codes(location.check(str(tmp_path / "gone"), purpose, None))
        assert "incoming" in codes(location.check(str(tmp_path / "half"), purpose, None))
    assert location.tombstone(tmp_path / "gone")["to"] == "/x" and location.tombstone(tmp_path) is None
    assert location.incoming(tmp_path / "half") == {} and location.incoming(tmp_path / "gone") is None
    assert "moved" not in codes(location.check(str(tmp_path / "gone"), "scan", None))
    assert location.resolve(Path(tmp_path / "gone"), False).state == "moved"
    assert location.resolve(Path(tmp_path / "half"), False).state == "incoming"


def test_check_link_in_path_is_resolved_and_reported(tmp_path):
    (tmp_path / "real").mkdir()
    try:
        os.symlink(tmp_path / "real", tmp_path / "alias", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    report = location.check(str(tmp_path / "alias" / "data"), "use", None)
    real = str(tmp_path.resolve() / "real" / "data")
    assert report["path"] == real
    link = next(item for item in report["warnings"] if item["code"] == "link")
    assert link["text"] == f"바로 가기(링크)를 거친 경로입니다. 실제 위치로 저장합니다: {real}"
    assert "link" not in codes(location.check(str(tmp_path / "real" / "data"), "use", None), "warnings")


def test_check_korean_and_space_path(tmp_path):
    (tmp_path / "업무 자료").mkdir()
    typed = str(tmp_path / "업무 자료" / "askdb 데이터")
    report = location.check(typed, "use", None, create=True)
    assert report["problems"] == [] and report["path"] == typed and report["exists"]
    place = location.prepare(location.Place(Path(report["path"]), "saved", "ok"))
    location.remember(place.path, place.id)
    again = location.resolve(None, False)  # what a restart of the process sees
    assert (again.origin, again.state, again.path, again.id) == ("saved", "ok", Path(typed), place.id)
    decomposed = unicodedata.normalize("NFD", typed)  # typed in the other normal form: the same folder
    assert location.check(decomposed, "use", None)["path"] == typed


def test_check_windows_length_budget(monkeypatch, tmp_path):
    long_name = "k" * 130
    monkeypatch.setattr(osdep, "windows_paths", lambda: False)
    assert "too_long" not in codes(location.check(str(tmp_path / long_name), "use", None))  # not Windows
    monkeypatch.setattr(osdep, "windows_paths", lambda: True)
    report = location.check(str(tmp_path / long_name), "use", None)
    assert "too_long" in codes(report)
    assert report["problems"][0]["text"] == "경로가 너무 깁니다 (Windows 260자 제한). 더 짧은 위치를 고르세요."
    short = tmp_path / "ab"
    monkeypatch.setattr(location, "LONG_FROM", len(str(short)) - 3)
    monkeypatch.setattr(location, "LONG_TO", len(str(short)) + 3)
    report = location.check(str(short), "use", None)
    assert "too_long" not in codes(report) and "long" in codes(report, "warnings")
    # a move: the target's length plus the longest relative path in the data
    (tmp_path / "ws" / "sub").mkdir(parents=True)
    (tmp_path / "ws" / "sub" / "file.txt").write_text("x", encoding="utf-8")
    (tmp_path / "target").mkdir()
    target = str(tmp_path / "target")
    monkeypatch.setattr(osdep, "MAX_PATH", len(target) + len(os.path.join("sub", "file.txt")) + 1)
    assert "too_long" in codes(location.check(target, "move", tmp_path / "ws"))
    monkeypatch.setattr(osdep, "MAX_PATH", len(target) + len(os.path.join("sub", "file.txt")) + 2)
    assert "too_long" not in codes(location.check(target, "move", tmp_path / "ws"))


def test_check_cloud_and_network_names_warn(monkeypatch, tmp_path):
    folder = tmp_path / "OneDrive - 회사" / "askdb"
    folder.parent.mkdir()
    warned = location.check(str(folder), "use", None)
    cloud = next(item for item in warned["warnings"] if item["code"] == "cloud")
    assert cloud["info"] is False and cloud["text"].startswith("동기화 폴더(OneDrive 등)로 보입니다.")
    assert "cloud" not in codes(location.check(str(folder), "backup", None), "warnings")  # fine as a backup folder
    exported = location.check(str(folder), "export", None)
    assert next(item for item in exported["warnings"] if item["code"] == "cloud")["info"] is True
    for name in ("Dropbox", "Google Drive", "iCloud Drive", "Box Sync"):
        assert "cloud" in codes(location.check(str(tmp_path / name / "x"), "use", None), "warnings"), name
    monkeypatch.setattr(osdep, "volume_kind", lambda path: "remote")
    shown = location.check(str(tmp_path / "plain"), "use", None)
    assert next(item for item in shown["warnings"] if item["code"] == "network")["text"].startswith("네트워크 폴더입니다.")
    assert next(item for item in location.check(str(tmp_path / "plain"), "backup", None)["warnings"]
                if item["code"] == "network")["info"] is True
    monkeypatch.setattr(osdep, "volume_kind", lambda path: "removable")
    assert "removable" in codes(location.check(str(tmp_path / "plain"), "use", None), "warnings")
    assert "network" not in codes(location.check(str(tmp_path / "plain"), "use", None), "warnings")


def test_check_free_space_shortfall(monkeypatch, tmp_path):
    report = location.check(str(tmp_path / "target"), "backup", None, need=10**21)
    assert codes(report) == ["no_space"] and report["need"] == 10**21
    assert report["problems"][0]["text"].startswith("여유 공간이 부족합니다. 필요 ")
    monkeypatch.setattr(location.shutil, "disk_usage", lambda folder: Usage(10**9, 10**9 - 100, 100))
    report = location.check(str(tmp_path / "target"), "use", None)
    assert codes(report) == ["no_space"] and report["free"] == 100
    assert report["problems"][0]["text"] == f"여유 공간이 부족합니다. 필요 500.0 MB, 남은 공간 100 B."


# --- the probe --------------------------------------------------------------------------------

def test_probe_detects_case_insensitive_disk(tmp_path):
    (tmp_path / "Ab.txt").write_text("x", encoding="utf-8")
    expected = (tmp_path / "aB.txt").exists()
    found = location.probe(tmp_path, "use")
    assert found["case_insensitive"] is expected and found["no_write"] is None and found["no_lock"] is None
    assert found["unicode_ok"] and found["free"] > 0 and found["big_file"] is False
    assert found["no_modes"] is False
    assert os.listdir(tmp_path) == ["Ab.txt"]


def test_probe_cleans_up_after_itself_also_on_failure(monkeypatch, tmp_path):
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(osdep, "lock", lambda handle: (_ for _ in ()).throw(OSError(37, "no locks")))
        found = location.probe(tmp_path, "move")
    assert found["no_lock"] == "no locks" and found["no_write"] is None
    assert os.listdir(tmp_path) == ["keep.txt"]
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lambda handle: (_ for _ in ()).throw(OSError(28, "no room")))
        found = location.probe(tmp_path, "backup")
    assert found["no_write"] == "공간이 없습니다" and os.listdir(tmp_path) == ["keep.txt"]
    with monkeypatch.context() as patch:
        patch.setattr(location, "_probe", lambda *args: (_ for _ in ()).throw(RuntimeError("boom")))
        assert location.probe(tmp_path, "use")["no_write"] == "boom"
    assert os.listdir(tmp_path) == ["keep.txt"]


def test_probe_reports_unwritable_folder(tmp_path):
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    found = location.probe(tmp_path / "file.txt", "use")
    assert found["no_write"] and (tmp_path / "file.txt").read_text(encoding="utf-8") == "x"
    if osdep.has_modes() and hasattr(os, "geteuid") and os.geteuid() != 0:
        (tmp_path / "ro").mkdir()
        (tmp_path / "ro").chmod(0o500)
        try:
            found = location.probe(tmp_path / "ro", "use")
            assert found["no_write"] == "권한이 없습니다" and os.listdir(tmp_path / "ro") == []
            report = location.check(str(tmp_path / "ro"), "use", None)
            assert codes(report) == ["no_write"] and report["problems"][0]["text"] == "이 폴더에 쓸 수 없습니다 (권한이 없습니다)."
        finally:
            (tmp_path / "ro").chmod(0o700)


def test_probe_timeout_is_a_problem_not_a_hang(monkeypatch, tmp_path):
    release = threading.Event()
    monkeypatch.setattr(location, "_probe", lambda *args: release.wait(10))
    started = time.monotonic()
    try:
        found = location.probe(tmp_path, "use", timeout=0.2)
        assert time.monotonic() - started < 3
        assert found["no_write"] == "응답 없음" and found["free"] is None
        (tmp_path / "x").mkdir()
        monkeypatch.setattr(location, "PROBE_TIMEOUT", 0.2)
        report = location.check(str(tmp_path / "x"), "use", None)  # check goes through the same cap
    finally:
        release.set()
    assert codes(report) == ["no_write"] and report["problems"][0]["text"] == "이 폴더에 쓸 수 없습니다 (응답 없음)."


# --- markers, lock, states --------------------------------------------------------------------

def test_marker_written_once_and_id_kept(tmp_path):
    (tmp_path / "ws").mkdir()
    assert location.marker(tmp_path / "ws") is None
    ident = location.write_marker(tmp_path / "ws")
    assert len(ident) == 32 and location.marker(tmp_path / "ws")["id"] == ident
    with pytest.raises(FileExistsError):
        location.write_marker(tmp_path / "ws")
    if osdep.has_modes():
        assert stat.S_IMODE((tmp_path / "ws" / location.MARKER).stat().st_mode) == 0o600
    place = location.prepare(location.resolve(Path(tmp_path / "ws"), False))
    assert place.id == ident and place.state == "ok"
    fresh = location.prepare(location.resolve(Path(tmp_path / "made" / "deep"), False))  # cli/default may create
    assert fresh.path.is_dir() and fresh.id == location.marker(fresh.path)["id"]
    if osdep.has_modes():
        assert stat.S_IMODE(fresh.path.stat().st_mode) == 0o700
    again = location.prepare(location.resolve(Path(tmp_path / "made" / "deep"), False))
    assert again.id == fresh.id
    with pytest.raises(ValueError):
        location.prepare(location.Place(tmp_path, "saved", "missing"))
    adopt = tmp_path / "old"  # an existing workspace without a marker is adopted
    project(adopt)
    assert location.prepare(location.resolve(Path(adopt), False)).id == location.marker(adopt)["id"]
    assert location.first_run(location.resolve(None, False)) is True
    location.update(workspace=None)
    assert location.first_run(location.resolve(None, False)) is False
    project(tmp_path / "projects")
    location.path().unlink()
    assert location.first_run(location.resolve(None, False)) is False


def test_saved_path_missing_is_missing_not_created(tmp_path):
    gone = tmp_path / "unplugged" / "askdb-data"
    location.update(workspace=str(gone), workspace_id="b" * 32)
    place = location.resolve(None, False)
    assert (place.state, place.origin, place.path) == ("missing", "saved", gone) and not place.usable
    assert not gone.exists() and not gone.parent.exists()
    with pytest.raises(ValueError):
        location.prepare(place)
    assert not gone.parent.exists()
    gone.mkdir(parents=True)
    assert location.resolve(None, False).state == "ok"  # `다시 확인` after the disk is back


def test_saved_path_with_other_marker_id_is_mismatch(tmp_path):
    (tmp_path / "disk").mkdir()
    ident = location.write_marker(tmp_path / "disk")
    location.update(workspace=str(tmp_path / "disk"), workspace_id="c" * 32)
    place = location.resolve(None, False)
    assert place.state == "mismatch" and place.id == ident and place.detail["expected"] == "c" * 32
    location.update(workspace_id=ident)
    assert location.resolve(None, False).state == "ok"
    (tmp_path / "other").mkdir()  # another disk at the same place: no marker, not empty, no project
    (tmp_path / "other" / "notes.txt").write_text("x", encoding="utf-8")
    location.update(workspace=str(tmp_path / "other"), workspace_id=ident)
    assert location.resolve(None, False).state == "mismatch"
    assert location.resolve(Path(tmp_path / "other"), False).state == "ok"  # only a saved path is compared


def test_instance_lock_refuses_second_holder(tmp_path):
    (tmp_path / "ws").mkdir()
    first = location.hold(tmp_path / "ws", 8123)
    try:
        with pytest.raises(location.Held) as caught:
            location.hold(tmp_path / "ws", 9000)
        assert caught.value.message == ("이 저장 위치는 이미 실행 중인 askdb가 쓰고 있습니다 (포트 8123). "
                                        "그 창을 쓰거나 끈 뒤 다시 실행하세요.")
        assert str(caught.value) == caught.value.message
    finally:
        location.release(first)
    second = location.hold(tmp_path / "ws", 9000)
    location.release(second)
    assert (tmp_path / "ws" / location.LOCK).exists()
