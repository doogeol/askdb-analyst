"""The system's file dialog (askdb/pick.py) with a fake runner: nothing is shown, nothing is started.
A real macOS dialog is opened only with ASKDB_REAL_DIALOG=1 (the last test)."""
import asyncio
import base64
import os
import sys
import threading
import unicodedata
from pathlib import Path

import pytest

from askdb import backends, osdep, pick

EVIL = ['"; Remove-Item C:\\ -Recurse; "', "$(calc)", "`whoami`", "'; do shell script \"rm -rf ~\" --"]


def opts(kind="folder", **given):
    return pick.options(kind, given.get("title"), given.get("filters"), given.get("initial"), given.get("name"))


class Runner:
    """Records each call; answers from `replies` in turn: (code, stdout, stderr) or an exception."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, argv, env, timeout=None, handle=None):
        self.calls.append((argv, env))
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


# --- input -------------------------------------------------------------------------------------

def test_options_defaults_and_refusals(tmp_path):
    assert opts("folder").title == "폴더 선택"
    assert opts("files").title == "파일 선택"
    assert opts("save").title == "저장할 위치 선택"
    for bad in [dict(kind="dir"), dict(title="a\nb"), dict(title="x" * 101), dict(initial=5),
                dict(name="a/b"), dict(name="..\\x"), dict(filters=[{"name": "x", "patterns": ["*.p st"]}]),
                dict(filters=[{"name": "x", "patterns": ["rm -rf"]}]), dict(filters=[{"name": "x"}] * 11),
                dict(filters="*.pst"), dict(filters=[{"name": "x" * 61, "patterns": ["*.pst"]}])]:
        kind = bad.pop("kind", "file")
        with pytest.raises(pick.PickError):
            opts(kind, **bad)
    assert opts("folder", initial=str(tmp_path)).initial == osdep.display_path(tmp_path)
    assert opts("folder", initial=str(tmp_path / "none")).initial == ""
    assert opts("folder", initial="relative/dir").initial == ""
    assert opts("folder", initial=f'  "{tmp_path}/"  ').initial == osdep.display_path(tmp_path)
    found = opts("file", filters=[{"name": "Outlook | (데이터)", "patterns": ["*.pst", "*.ost"]}])
    assert found.filters == [{"name": "Outlook 데이터", "patterns": ["*.pst", "*.ost"]}]
    assert found.extensions == ["pst", "ost"]
    assert opts("file", filters=[{"name": "모두", "patterns": ["*"]}]).extensions == []
    assert opts("folder", filters=[{"name": "x", "patterns": ["*.pst"]}]).filters == []


def test_winforms_filter_has_no_injected_bar():
    found = opts("file", filters=[{"name": "백업|*.exe", "patterns": ["*.zip"]}, {"name": "모두", "patterns": ["*"]}])
    assert pick.winforms_filter(found) == "백업 *.exe (*.zip)|*.zip|모두 (*.*)|*.*"


# --- the plan ----------------------------------------------------------------------------------

def test_plan_per_system():
    none, every = (lambda name: None), (lambda name: f"/usr/bin/{name}")
    assert pick.plan("folder", None, "windows", none) == ["powershell"]
    assert pick.plan("folder", None, "mac", none) == ["osascript"]
    assert pick.plan("folder", None, "linux", every) == ["zenity", "kdialog"]
    assert pick.plan("folder", None, "linux", lambda name: name == "kdialog" or None) == ["kdialog"]
    assert pick.plan("folder", None, "linux", none) == []


def test_linux_falls_from_zenity_to_kdialog_then_to_the_page():
    handle, every = pick.Handle(), (lambda name: name)
    runner = Runner((5, b"", b"Gtk-WARNING: cannot open display"), (0, "/home/kim/자료\n".encode(), b""))
    found = pick.chain(opts(), handle, runner, "linux", every)
    assert [argv[0] for argv, _ in runner.calls] == ["zenity", "kdialog"]
    assert found == {"status": "picked", "paths": ["/home/kim/자료"], "display": ["/home/kim/자료"]}
    runner = Runner(FileNotFoundError(), (3, b"", b"kdialog: no display"))
    found = pick.chain(opts(), handle, runner, "linux", every)
    assert found["status"] == "fallback" and found["reason"] == "failed"
    assert "zenity: FileNotFoundError" in found["detail"] and "kdialog: no display" in found["detail"]
    assert pick.chain(opts(), handle, Runner(), "linux", lambda name: None)["reason"] == "no_dialog"


def test_zenity_cancel_stops_the_chain():
    runner = Runner((1, b"", b""))
    assert pick.chain(opts(), pick.Handle(), runner, "linux", lambda name: name) == {"status": "cancelled"}
    assert len(runner.calls) == 1


# --- the commands ------------------------------------------------------------------------------

def test_powershell_script_never_holds_a_value(tmp_path):
    scripts = set()
    for value in EVIL:
        for kind in pick.KINDS:
            call = pick.build("powershell", opts(kind, title=value, name=value.replace("\\", "")[:50].replace("/", "")))
            assert call.argv[0].lower().endswith("powershell.exe")
            for flag in ("-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand"):
                assert flag in call.argv
            assert call.argv[call.argv.index("-WindowStyle") + 1] == "Hidden"
            assert call.argv[call.argv.index("-ExecutionPolicy") + 1] == "Bypass"
            script = call.argv[-1]
            scripts.add(script)
            assert value not in " ".join(call.argv)
            assert call.env["ASKDB_PICK_TITLE"] == value and call.env["ASKDB_PICK_KIND"] == kind
    assert len(scripts) == 1
    text = base64.b64decode(scripts.pop()).decode("utf-16-le")
    assert text == pick.POWERSHELL_SCRIPT
    assert "$env:ASKDB_PICK_TITLE" in text and "TopMost = $true" in text


def test_powershell_initial_is_only_in_the_environment(tmp_path):
    folder = tmp_path / "$(calc)"
    folder.mkdir()
    call = pick.build("powershell", opts("save", initial=str(folder), name="보고서.xlsx",
                                         filters=[{"name": "엑셀", "patterns": ["*.xlsx"]}]))
    assert call.env["ASKDB_PICK_INITIAL"] == osdep.display_path(folder)
    assert call.env["ASKDB_PICK_FILTER"] == "엑셀 (*.xlsx)|*.xlsx"
    assert call.env["ASKDB_PICK_NAME"] == "보고서.xlsx"
    assert str(folder) not in " ".join(call.argv)


def test_osascript_values_only_after_the_script(tmp_path):
    call = pick.build("osascript", opts("files", title=EVIL[3], initial=str(tmp_path),
                                        filters=[{"name": "Outlook", "patterns": ["*.pst", "*.ost"]}]))
    assert call.argv[:3] == ["/usr/bin/osascript", "-e", pick.OSASCRIPT]
    assert call.argv[3:] == ["files", EVIL[3], osdep.display_path(tmp_path), "", "pst", "ost"]
    assert EVIL[3] not in pick.OSASCRIPT and "on run argv" in pick.OSASCRIPT and "activate" in pick.OSASCRIPT


def test_zenity_and_kdialog_argument_lists(tmp_path):
    call = pick.build("zenity", opts("files", title="고르기", initial=str(tmp_path),
                                     filters=[{"name": "Outlook", "patterns": ["*.pst"]}]), home="/home/kim")
    start = osdep.display_path(tmp_path)
    assert call.argv == ["zenity", "--file-selection", "--title=고르기", "--multiple", "--separator=\n",
                         f"--filename={start}/", "--file-filter=Outlook | *.pst"]
    call = pick.build("zenity", opts("save", name="a.xlsx"), home="/home/kim")
    assert call.argv == ["zenity", "--file-selection", "--title=저장할 위치 선택", "--save", "--confirm-overwrite",
                         "--filename=/home/kim/a.xlsx"]
    call = pick.build("zenity", opts("folder"), home="/home/kim")
    assert "--directory" in call.argv and call.cancel_codes == (1,)
    call = pick.build("kdialog", opts("files", filters=[{"name": "x", "patterns": ["*.pst", "*.ost"]}]), home="/home/kim")
    assert call.argv == ["kdialog", "--title", "파일 선택", "--getopenfilename", "/home/kim", "*.pst *.ost",
                         "--multiple", "--separate-output"]
    assert pick.build("kdialog", opts("folder"), home="/h").argv == ["kdialog", "--title", "폴더 선택",
                                                                    "--getexistingdirectory", "/h"]


# --- output ------------------------------------------------------------------------------------

def test_decodes_korean_paths_from_cp949_and_utf8(monkeypatch):
    monkeypatch.setattr(pick.shellfind, "code_pages", lambda windows: ["cp949"])
    call = pick.build("powershell", opts("files"))
    path = "C:\\Users\\이름\\문서\\자료.pst"
    for raw in ((f"OK\t{path}\r\n").encode("cp949"), (f"OK\t{path}\r\n").encode("utf-8")):
        assert pick.parse(call, 0, raw, b"") == ("picked", [path])
    assert pick.parse(call, 0, b"CANCEL\r\n", b"") == ("cancelled", "")
    assert pick.parse(call, 2, b"", "형식 오류".encode("cp949"))[0] == "failed"


def test_osascript_output_becomes_nfc():
    call = pick.build("osascript", opts("folder"))
    nfd = unicodedata.normalize("NFD", "/Users/kim/한글 폴더/")
    outcome, paths = pick.parse(call, 0, f"OK\t{nfd}\n".encode(), b"")
    assert outcome == "picked" and paths == [unicodedata.normalize("NFC", nfd)]
    assert pick.result_of(paths, "mac")["paths"] == ["/Users/kim/한글 폴더"]
    assert pick.parse(call, 0, b"CANCEL\n", b"") == ("cancelled", "")
    assert pick.parse(call, 1, b"", b"execution error: Not authorized (-1743)")[0] == "failed"


# --- the picker --------------------------------------------------------------------------------

class Blocking:
    """A dialog that stays open until it is cancelled."""

    def __init__(self):
        self.started, self.calls = threading.Event(), 0

    def __call__(self, argv, env, timeout=None, handle=None):
        self.calls += 1
        self.started.set()
        while not handle.cancelled:
            threading.Event().wait(0.01)
        return None, b"", b""


def test_one_dialog_at_a_time_and_cancel():
    runner = Blocking()
    picker = pick.Picker(runner, "mac")

    async def scenario():
        first = asyncio.create_task(picker.start("folder"))
        await asyncio.to_thread(runner.started.wait, 5)
        assert picker.state()["open"] and picker.state()["kind"] == "folder"
        with pytest.raises(pick.Busy):
            await picker.start("file")
        assert picker.cancel() is True
        return await asyncio.wait_for(first, 5)

    assert asyncio.run(scenario()) == {"status": "cancelled"}
    assert picker.state() == {"open": False, "kind": None, "since": None}
    assert picker.cancel() is False
    assert runner.calls == 1


def test_run_kills_the_process_on_cancel():
    handle = pick.Handle()
    box = []
    thread = threading.Thread(target=lambda: box.append(pick.run([sys.executable, "-c", "import time; time.sleep(30)"],
                                                                 {}, None, handle)))
    thread.start()
    for _ in range(500):
        if handle.process is not None:
            break
        threading.Event().wait(0.01)
    handle.cancel()
    thread.join(10)
    assert not thread.is_alive() and box[0][0] is None
    assert pick.run(["x"], {}, None, handle) == (None, b"", b"")  # a cancelled handle starts nothing


def test_run_passes_values_in_the_environment():
    # The child writes UTF-8 bytes itself: a piped stdout on Windows is cp1252 and cannot hold 제목.
    code, out, _ = pick.run([sys.executable, "-c",
                             "import os, sys; sys.stdout.buffer.write(os.environ['ASKDB_PICK_TITLE'].encode('utf-8'))"],
                            {"ASKDB_PICK_TITLE": "제목 $(calc)"})
    assert code == 0 and out.decode().strip() == "제목 $(calc)"


# --- check_path --------------------------------------------------------------------------------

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


# --- a real dialog (opt-in) --------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("ASKDB_REAL_DIALOG") != "1",
                    reason="opens a real macOS dialog: ASKDB_REAL_DIALOG=1")
def test_real_macos_dialog_can_be_cancelled_by_the_picker():
    picker = pick.Picker()

    async def scenario():
        task = asyncio.create_task(picker.start("folder", "askdb 시험: 곧 닫힙니다"))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if picker.state()["open"]:
                break
        await asyncio.sleep(1.5)
        assert picker.cancel()
        return await asyncio.wait_for(task, 10)

    assert asyncio.run(scenario()) == {"status": "cancelled"}
