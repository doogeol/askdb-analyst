"""askdb's own file browser and the rules for a picked or typed path (askdb/pick.py): a fake server file system
under tmp_path. Nothing opens a system dialog; there is none."""
import os
import threading
import unicodedata
from pathlib import Path

import pytest

from askdb import backends, osdep, pick

def test_there_is_no_system_dialog_left():
    for gone in ("Picker", "run", "chain", "build", "plan", "OSASCRIPT", "POWERSHELL_SCRIPT", "diagnosis", "options"):
        assert not hasattr(pick, gone), gone


def test_filters_become_extensions_and_bad_ones_are_refused():
    assert pick.extensions(None) == [] and pick.extensions([]) == []
    assert pick.extensions([{"name": "Outlook", "patterns": ["*.PST", "*.ost", "*.pst"]}]) == ["pst", "ost"]
    assert pick.extensions([{"name": "x", "patterns": ["*.pst"]}, {"name": "모두", "patterns": ["*"]}]) == []
    for bad in ("x", [{"name": "x", "patterns": ["*.ex e"]}], [{"name": "x", "patterns": []}], [5], [{"name": "x"}]):
        with pytest.raises(pick.PickError):
            pick.extensions(bad)


def codes(report, key="problems"):
    return [item["code"] for item in report[key]]


def test_check_path_basics(tmp_path):
    folder = tmp_path / "자료"
    folder.mkdir()
    (folder / "a.pst").write_bytes(b"x")
    found = pick.check_path(f'"{folder}/"', "folder")
    assert found["kind"] == "folder" and found["problems"] == [] and found["path"] == str(folder.resolve())
    assert found["display"] == osdep.display_path(folder.resolve())
    assert codes(pick.check_path(str(folder / "a.pst"), "folder")) == ["not_dir"]
    assert codes(pick.check_path(str(folder), "file")) == ["not_file"]
    assert pick.check_path(str(folder / "a.pst"), "file")["kind"] == "file"
    assert codes(pick.check_path(str(folder / "none"), "folder")) == ["missing_folder"]
    assert codes(pick.check_path(str(folder / "none.pst"), "file")) == ["missing_file"]
    assert codes(pick.check_path("relative/path")) == ["relative"]
    assert codes(pick.check_path("")) == ["relative"]
    assert codes(pick.check_path(str(folder) + "\n")) == ["relative"]
    with pytest.raises(pick.PickError):
        pick.check_path(str(folder), "dir")


@pytest.mark.skipif(os.name == "nt", reason="POSIX system folders")
def test_check_path_refuses_system_folders():
    assert "system" in codes(pick.check_path("/etc", "folder"))
    assert "system" in codes(pick.check_path(str(Path.home() / ".ssh"), "either")) or not (Path.home() / ".ssh").exists()


def test_check_path_refuses_askdb_own_folders(tmp_path, monkeypatch):
    install = tmp_path / "install"
    (install / "_internal").mkdir(parents=True)
    monkeypatch.setattr(osdep, "program_dir", lambda: install)
    assert "own" in codes(pick.check_path(str(install / "_internal"), "folder"))
    config = backends.settings_path().parent
    config.mkdir(parents=True, exist_ok=True)
    assert "own" in codes(pick.check_path(str(config), "folder"))


def test_check_path_source_rules(tmp_path):
    assert "root" in codes(pick.check_path(str(Path.home()), "folder", "source"))
    assert "root" in codes(pick.check_path(Path.home().anchor, "folder", "source"))


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX modes, not root")
def test_check_path_unreadable(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o000)
    try:
        found = pick.check_path(str(locked), "folder")
    finally:
        locked.chmod(0o700)
    assert codes(found) == ["unreadable"] and "권한" in found["problems"][0]["text"]


def test_check_path_windows_names_and_duplicates(tmp_path):
    folder = tmp_path / "CON"
    folder.mkdir()
    assert codes(pick.check_path(str(folder), "folder", names="windows"))[:1] == ["reserved"]
    if os.name != "nt":
        assert "reserved" not in codes(pick.check_path(str(folder), "folder"))  # macOS/Linux allow the name
    other = tmp_path / "자료"
    other.mkdir()
    nfd = unicodedata.normalize("NFD", str(other.resolve()))
    assert pick.check_path(str(other), "folder", project_sources=[nfd + "/"])["duplicate"] is True
    assert pick.check_path(str(other), "folder", project_sources=[str(folder)])["duplicate"] is False


def test_check_path_times_out(tmp_path, monkeypatch):
    monkeypatch.setattr(pick, "_survey", lambda *args: threading.Event().wait(5))
    assert codes(pick.check_path(str(tmp_path), "folder", timeout=0.05)) == ["timeout"]


# --- the page's browser ------------------------------------------------------------------------

def test_list_dir_folders_and_filtered_files(tmp_path):
    (tmp_path / "b폴더").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "$RECYCLE").mkdir()
    (tmp_path / "A.PST").write_bytes(b"1")
    (tmp_path / "note.txt").write_bytes(b"22")
    (tmp_path / ".x.pst").write_bytes(b"")
    found = pick.list_dir(str(tmp_path), True, [{"name": "Outlook", "patterns": ["*.pst"]}])
    assert found["dirs"] == [{"name": "b폴더", "enter": True}]
    assert found["files"] == [{"name": "A.PST", "size": 1}]
    assert found["path"] == str(tmp_path.resolve()) and found["parent"] == str(tmp_path.resolve().parent)
    assert [f["name"] for f in pick.list_dir(str(tmp_path), True)["files"]] == ["A.PST", "note.txt"]
    assert pick.list_dir(str(tmp_path))["files"] == []
    roots = pick.list_dir(None)
    assert roots["path"] is None and any(r["path"] == str(Path.home()) for r in roots["roots"])
    with pytest.raises(pick.PickError):
        pick.list_dir(str(tmp_path / "none"))


def test_picker_pages_and_searches_past_the_first_page(tmp_path, monkeypatch):
    monkeypatch.setattr(pick, "LIST_LIMIT", 2)
    for name in ("Alpha", "Beta", "Gamma", ".Hidden"):
        (tmp_path / name).mkdir()
    (tmp_path / "Important.pst").touch()
    first = pick.list_dir(str(tmp_path), True)
    assert first["total"] == 4 and first["next"] == 2
    assert [row["name"] for row in first["dirs"]] == ["Alpha", "Beta"]
    second = pick.list_dir(str(tmp_path), True, offset=first["next"])
    assert [row["name"] for row in second["dirs"]] == ["Gamma"]
    assert [row["name"] for row in second["files"]] == ["Important.pst"]
    assert second["next"] is None
    found = pick.list_dir(str(tmp_path), True, query="IMPOR")
    assert [row["name"] for row in found["files"]] == ["Important.pst"] and found["total"] == 1
    assert pick.list_dir(str(tmp_path), query="Hidden")["total"] == 0
    assert [row["name"] for row in pick.list_dir(str(tmp_path), query="Hidden", show_hidden=True)["dirs"]] == [".Hidden"]


def test_redirected_folders_and_unavailable_drives_are_shortcuts(tmp_path, monkeypatch):
    unavailable = str(tmp_path / "Offline")
    redirected = tmp_path / "Redirected Documents"
    monkeypatch.setattr(pick.osdep, "list_roots", lambda: [{"label": "Offline", "path": unavailable}])
    monkeypatch.setattr(pick.osdep, "known_folder", lambda ident:
                        redirected if ident == "FDD39AD0-238F-46AF-ADB4-6C85480369C7" else None)
    shortcuts = {row["path"]: row for row in pick.list_roots()}
    assert shortcuts[unavailable]["group"] == "drive"
    assert shortcuts[str(redirected)]["label"] == "문서"


def test_outlook_shortcut_only_lists_mail_files_in_the_default_directory(tmp_path, monkeypatch):
    cache = tmp_path / "AppData" / "Microsoft" / "Outlook"
    cache.mkdir(parents=True)
    (cache / "children").mkdir()
    (cache / "mail.ost").touch()
    (cache / "unrelated.txt").touch()
    monkeypatch.setattr(pick, "outlook_cache_dir", lambda: cache.resolve())
    monkeypatch.setattr(pick.osdep, "blocked_roots", lambda: [(tmp_path / "AppData").resolve()])
    filters = [{"name": "Outlook", "patterns": ["*.pst", "*.ost"]}]
    places = pick.list_dir(None, True, filters)["roots"]
    assert any(row["label"] == "Outlook 데이터" for row in places)
    found = pick.list_dir(str(cache), True, filters)
    assert found["dirs"] == [] and found["parent"] is None
    assert found["files"] == [{"name": "mail.ost", "size": 0}]
    with pytest.raises(pick.PickError):
        pick.list_dir(str(cache), True)
    with pytest.raises(pick.PickError):
        pick.list_dir(str(cache.parent), True, filters)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need rights on Windows")
def test_list_dir_lists_a_link_that_cannot_be_entered(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    (tmp_path / "f.pst").write_bytes(b"")
    (tmp_path / "flink.pst").symlink_to(tmp_path / "f.pst")
    found = pick.list_dir(str(tmp_path), True)
    assert {"name": "link", "enter": False} in found["dirs"]
    assert [f["name"] for f in found["files"]] == ["f.pst"]


def test_slow_directory_resumes_without_skipping_or_duplicating_rows(tmp_path, monkeypatch):
    import itertools
    from types import SimpleNamespace

    for n in range(17):
        (tmp_path / str(n)).mkdir()
    monkeypatch.setattr(pick, "LIST_LIMIT", 3)
    ticks = itertools.count()
    monkeypatch.setattr(pick, "time", SimpleNamespace(monotonic=lambda: next(ticks) * 0.6))
    page = pick.list_dir(str(tmp_path))
    assert page["truncated"]
    seen = [item["name"] for item in page["dirs"]]
    for _ in range(32):
        if page["next"] is None:
            break
        page = pick.list_dir(str(tmp_path), offset=page["next"], cursor=page["cursor"])
        seen.extend(item["name"] for item in page["dirs"])
    assert sorted(seen) == sorted(str(i) for i in range(17))
    assert page["total"] == 17 and page["next"] is None and not page["truncated"]


def test_slow_folder_validation_shares_the_list_request_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace
    for n in range(30):
        (tmp_path / str(n)).mkdir()
    check = pick.check_path
    clock = [0.0]

    def slow_check(*args, **kwargs):
        report = check(*args, **kwargs)
        clock[0] += 2.4
        return report

    def tick():
        clock[0] += 0.2
        return clock[0]

    monkeypatch.setattr(pick, "check_path", slow_check)
    monkeypatch.setattr(pick, "time", SimpleNamespace(monotonic=tick))
    page = pick.list_dir(str(tmp_path))
    assert 0 < len(page["dirs"]) < 30
    assert page["cursor"] and clock[0] < 5
