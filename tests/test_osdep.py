"""Platform differences. Windows is simulated by patching `osdep.WINDOWS`; nothing is started."""
import asyncio
import errno
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import ModuleType

import pytest

from askdb import backends, cli_opencode, osdep, web


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)


@pytest.fixture
def taskkill(monkeypatch):
    calls = []
    monkeypatch.setattr(osdep.subprocess, "run", lambda argv, **kwargs: calls.append((argv, kwargs)))
    return calls


def test_posix_children_get_their_own_group(monkeypatch, taskkill):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    sent = []
    monkeypatch.setattr(osdep.os, "killpg", lambda pid, number: sent.append((pid, number)), raising=False)
    assert osdep.group_options() == {"start_new_session": True}
    if os.name != "nt":
        osdep.kill_tree(7, True, force=False)
        osdep.kill_tree(7, False)  # grandchildren can outlive the parent
        assert sent == [(7, signal.SIGTERM), (7, signal.SIGKILL)]
    assert taskkill == []


def test_windows_children_are_killed_with_taskkill(windows, taskkill, monkeypatch):
    monkeypatch.delattr(osdep.os, "killpg", raising=False)  # it does not exist there
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    assert osdep.group_options() == {"creationflags": 0x200}
    osdep.kill_tree(7, False)
    assert taskkill == []  # a finished child's number may already belong to someone else
    osdep.kill_tree(7, True)
    [(argv, kwargs)] = taskkill
    assert argv[0].endswith("taskkill.exe") and argv[0].startswith("C:\\Windows")
    assert argv[1:] == ["/T", "/F", "/PID", "7"] and "shell" not in kwargs


def test_windows_terminate(windows, taskkill):
    class Proc:
        pid, returncode, killed = 7, None, False

        async def wait(self):
            self.returncode = 1

        def kill(self):
            self.killed = True

    proc = Proc()
    asyncio.run(osdep.terminate(proc))
    assert [argv[-1] for argv, _ in taskkill] == ["7"] and not proc.killed


def test_windows_finds_cmd_and_exe_only_in_absolute_path_folders(windows, monkeypatch, tmp_path):
    folder = tmp_path / "npm 폴더"
    folder.mkdir()
    for name in ("opencode", "opencode.cmd", "evil"):
        (folder / name).write_text("x", encoding="utf-8")
        os.chmod(folder / name, 0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([".", f'"{folder}"']))
    monkeypatch.chdir(folder)
    assert osdep.which("opencode") == str(folder / "opencode.cmd")  # not the extensionless sh script
    assert osdep.runnable(folder / "opencode.cmd") and not osdep.runnable(folder / "opencode")
    assert osdep.is_batch(folder / "OpenCode.CMD") and not osdep.is_batch(folder / "opencode.exe")
    monkeypatch.setenv("PATH", ".")
    assert osdep.which("opencode") is None  # the current folder is never searched
    (folder / "opencode.exe").write_text("x", encoding="utf-8")
    os.chmod(folder / "opencode.exe", 0o755)
    monkeypatch.setenv("PATH", str(folder))
    assert osdep.which("opencode") == str(folder / "opencode.exe")


def test_settings_location(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_CONFIG_DIR")
    monkeypatch.setattr(osdep, "WINDOWS", False)
    assert backends.settings_path() == Path.home() / ".config" / "askdb" / "settings.json"
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming 폴더"))
    assert backends.settings_path() == tmp_path / "Roaming 폴더" / "askdb" / "settings.json"
    monkeypatch.delenv("APPDATA")
    assert backends.settings_path() == Path.home() / "AppData" / "Roaming" / "askdb" / "settings.json"


def test_saving_on_windows_does_not_need_fchmod(windows, monkeypatch):
    monkeypatch.delattr(osdep.os, "fchmod", raising=False)
    backends.save_settings(backends.defaults())
    assert backends.load_settings() == (backends.defaults(), None)
    assert stat.S_ISREG(backends.settings_path().stat().st_mode)


def test_quoting_for_a_pasted_command(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    assert osdep.quote("C:\\py\\python.exe") == "C:\\py\\python.exe"
    assert osdep.quote("C:\\Program Files\\a&b") == '"C:\\Program Files\\a&b"'
    assert osdep.quote("D:\\자료\\프로젝트") == "D:\\자료\\프로젝트"
    monkeypatch.setattr(osdep, "WINDOWS", False)
    assert osdep.quote("/a b/c") == "'/a b/c'"


def test_redaction_hides_a_windows_home_however_it_is_written(windows, monkeypatch):
    monkeypatch.setattr(backends.Path, "home", lambda: "C:\\Users\\Kim")
    monkeypatch.setattr(backends.os.path, "realpath", lambda path: str(path))
    for text in ("C:\\Users\\Kim\\x.cmd", "c:\\users\\kim\\x.cmd", "C:/Users/Kim/x.cmd", "C:\\\\Users\\\\Kim\\\\x.cmd"):
        assert backends.redact(text).startswith("~") and "kim" not in backends.redact(text).lower(), text


def test_output_streams_are_utf8_on_windows(windows, monkeypatch):
    seen = []

    class Stream:
        def reconfigure(self, **kwargs):
            seen.append(kwargs)

    monkeypatch.setattr(osdep.sys, "stdout", Stream())
    monkeypatch.setattr(osdep.sys, "stderr", Stream())
    osdep.utf8_output()
    assert seen == [{"encoding": "utf-8", "errors": "replace"}] * 2
    seen.clear()
    monkeypatch.setattr(osdep, "WINDOWS", False)
    osdep.utf8_output()
    assert seen == [{"errors": "replace"}]  # the locale's encoding stays


def test_the_prompt_goes_on_stdin():
    assert cli_opencode.PROMPT_VIA == "stdin"
    assert cli_opencode.run_args(None, None, "u") == ["run", "--server", "u", "--format", "json"]


def test_loopback_is_added_to_the_proxy_exceptions(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    out = osdep.bypass_proxy({"NO_PROXY": "a,b", "no_proxy": " b ,::1,", "X": "1"})
    assert out == {"X": "1", "NO_PROXY": "a,b,::1,127.0.0.1,localhost", "no_proxy": "a,b,::1,127.0.0.1,localhost"}
    monkeypatch.setattr(osdep, "WINDOWS", True)
    assert osdep.bypass_proxy({"no_proxy": "a"}) == {"NO_PROXY": "a,127.0.0.1,localhost,::1"}


def test_a_second_handle_cannot_take_the_lock(tmp_path):
    with open(tmp_path / "lock", "a+") as first, open(tmp_path / "lock", "a+") as second:
        osdep.lock(first)
        with pytest.raises(BlockingIOError):
            osdep.lock(second)
        osdep.unlock(first)
        first.close()
        osdep.lock(second)
        osdep.unlock(second)


def test_the_windows_lock_uses_msvcrt(windows, monkeypatch, tmp_path):
    calls = []
    fake = ModuleType("msvcrt")
    fake.LK_NBLCK, fake.LK_UNLCK = 2, 0

    def locking(handle, mode, size):
        calls.append((mode, size))
        if mode == fake.LK_NBLCK and len(calls) > 1:
            raise OSError(errno.EACCES, "locked")

    fake.locking = locking
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    with open(tmp_path / "lock", "a+") as file:
        osdep.lock(file)
        with pytest.raises(BlockingIOError):
            osdep.lock(file)
        osdep.unlock(file)
    assert calls == [(2, 1), (2, 1), (0, 1)]


def locked(monkeypatch, times):
    """`os.replace` that finds the destination in use `times` times."""
    calls, real = [], os.replace

    def replace(src, dst):
        calls.append(1)
        if len(calls) <= times:
            raise PermissionError(errno.EACCES, "in use")
        real(src, dst)

    monkeypatch.setattr(osdep.os, "replace", replace)
    return calls


def test_replace_waits_on_windows(windows, monkeypatch, tmp_path):
    source, target = tmp_path / "new", tmp_path / "old"
    source.write_text("new", encoding="utf-8")
    calls = locked(monkeypatch, 2)
    osdep.replace(source, target)
    assert len(calls) == 3 and target.read_text(encoding="utf-8") == "new"
    locked(monkeypatch, 10**6)
    started = time.monotonic()
    with pytest.raises(PermissionError):
        osdep.replace(target, source, wait=0.3)
    assert 0.3 <= time.monotonic() - started < 2


def test_replace_does_not_retry_elsewhere(monkeypatch, tmp_path):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    calls = locked(monkeypatch, 10**6)
    with pytest.raises(PermissionError):
        osdep.replace(tmp_path / "a", tmp_path / "b")
    assert len(calls) == 1


def test_rmtree_removes_read_only_files_and_accepts_a_missing_path(tmp_path):
    folder = tmp_path / "clone" / "objects"
    folder.mkdir(parents=True)
    (folder / "pack").write_text("x", encoding="utf-8")
    os.chmod(folder / "pack", 0o444)
    osdep.rmtree(tmp_path / "clone")
    assert not (tmp_path / "clone").exists()
    osdep.rmtree(tmp_path / "clone")


def test_rmtree_clears_the_read_only_bit_and_retries(monkeypatch, tmp_path):
    """What Windows does with a read-only file, simulated."""
    folder = tmp_path / "clone"
    folder.mkdir()
    (folder / "pack").write_text("x", encoding="utf-8")
    os.chmod(folder / "pack", 0o444)
    real = os.unlink

    def unlink(path, *args, **kwargs):
        if not os.stat(path, dir_fd=kwargs.get("dir_fd")).st_mode & stat.S_IWUSR:
            raise PermissionError(errno.EACCES, "read-only")
        real(path, *args, **kwargs)

    monkeypatch.setattr(osdep.os, "unlink", unlink)
    monkeypatch.setattr(shutil, "_use_fd_safe_functions", False, raising=False)
    osdep.rmtree(folder)
    assert not folder.exists()


def test_rmtree_can_ignore_what_it_cannot_remove(monkeypatch, tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f").write_text("x", encoding="utf-8")

    def refuse(*args, **kwargs):
        raise PermissionError(errno.EACCES, "no")

    monkeypatch.setattr(osdep.os, "unlink", refuse)
    monkeypatch.setattr(shutil, "_use_fd_safe_functions", False, raising=False)
    with pytest.raises(OSError):
        osdep.rmtree(tmp_path / "d")
    osdep.rmtree(tmp_path / "d", ignore_errors=True)
    assert (tmp_path / "d" / "f").exists()


def test_windows_blocked_roots_include_the_system_folders(windows, monkeypatch, tmp_path):
    names = ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)")
    for name in names:
        (tmp_path / name).mkdir()
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv("APPDATA", str(tmp_path / "missing"))
    roots = osdep.blocked_roots()
    assert {(tmp_path / name).resolve() for name in names[1:]} <= set(roots)
    assert not any(r.name in ("missing", "Library", "etc") for r in roots)


def test_a_folder_with_no_inode_number_is_compared_by_name(monkeypatch, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    real = os.stat
    assert osdep.same(tmp_path / "a", tmp_path / "a" / "..") is False

    def stat_zero(path, *args, **kwargs):
        found = real(path, *args, **kwargs)
        return os.stat_result((found.st_mode, 0, 0, *found[3:10]))

    monkeypatch.setattr(osdep.os, "stat", stat_zero)
    assert not osdep.same(tmp_path / "a", tmp_path / "b") and osdep.same(tmp_path / "a", tmp_path / "b" / ".." / "a")


def test_sqlite_uri(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    tail = "?mode=ro&immutable=1"
    assert osdep.sqlite_uri(PureWindowsPath("C:\\자료\\a b.db")) == "file:///C:/%EC%9E%90%EB%A3%8C/a%20b.db" + tail
    assert osdep.sqlite_uri(PureWindowsPath("\\\\srv\\share\\x.db")) == "file:////srv/share/x.db" + tail
    monkeypatch.setattr(osdep, "WINDOWS", False)
    assert osdep.sqlite_uri(PurePosixPath("/a/b?#.db")) == "file:///a/b%3F%23.db" + tail


def test_the_port_cannot_be_taken_over_on_windows(windows, monkeypatch):
    options, real = [], socket.socket

    class Recording(real):
        def setsockopt(self, level, name, value):
            options.append((level, name, value))

    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", -5, raising=False)
    monkeypatch.setattr(web.socket, "socket", Recording)
    web.listen(0).close()
    assert options == [(socket.SOL_SOCKET, -5, 1)]


def test_a_long_path_is_explained_on_windows(windows):
    assert "긴 경로" in osdep.describe(FileNotFoundError(), Path("C:/" + "a/" * 140))
    assert osdep.describe(ValueError("x"), Path("C:/a")) == "읽다가 오류: ValueError: x"


def test_only_osdep_asks_what_the_system_is():
    root = Path(osdep.__file__).parent
    banned = re.compile(r"\bfcntl\b|\bmsvcrt\b|\bkillpg\b|\bSIGKILL\b|start_new_session|\bos\.name\b|sys\.platform")
    found = [(path.name, hit[0]) for path in root.glob("*.py") if path.name != "osdep.py"
             for hit in [banned.search(path.read_text(encoding="utf-8"))] if hit]
    assert found == []


def test_sqlite_rows_still_in_the_wal_are_read(tmp_path):
    import sqlite3

    path = tmp_path / "live.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=wal")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("CREATE TABLE t(x)")
    writer.execute("INSERT INTO t VALUES (1)")
    writer.commit()
    reader = sqlite3.connect(osdep.sqlite_uri(path), uri=True)
    try:
        assert reader.execute("SELECT x FROM t").fetchall() == [(1,)]
    finally:
        reader.close()
        writer.close()


def test_a_detached_program_gets_its_own_group(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    assert osdep.detached_options() == {"start_new_session": True}
    monkeypatch.setattr(osdep, "WINDOWS", True)
    assert osdep.detached_options() == {"creationflags": 0x208}  # detached, new process group


def installed(root: Path, *parts: str) -> str:
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    return str(path)


def test_the_app_browser_on_windows(windows, monkeypatch, tmp_path):
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path / name))
    assert osdep.app_browser() is None
    chrome = ("Google", "Chrome", "Application", "chrome.exe")
    edge = ("Microsoft", "Edge", "Application", "msedge.exe")
    user_chrome = installed(tmp_path / "LOCALAPPDATA", *chrome)
    assert osdep.app_browser() == user_chrome
    system_chrome = installed(tmp_path / "ProgramFiles", *chrome)
    assert osdep.app_browser() == system_chrome
    user_edge = installed(tmp_path / "LOCALAPPDATA", *edge)  # Edge anywhere comes before Chrome
    assert osdep.app_browser() == user_edge
    assert osdep.app_browser() != installed(tmp_path / "ProgramFiles(x86)", *edge) != user_edge
    assert "ProgramFiles(x86)" in osdep.app_browser()
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path / "LOCALAPPDATA")
    assert osdep.app_browser() is None  # never relative to the current folder


def test_the_app_browser_on_macos(monkeypatch, tmp_path):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setattr(osdep.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what `~` means on Windows
    present = set()
    slashed = lambda path: path and path.replace("\\", "/")  # this also runs on Windows
    monkeypatch.setattr(osdep.os.path, "isfile", lambda path: slashed(path) in present)
    assert osdep.app_browser() is None
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    edge = slashed(str(tmp_path / "Applications" / "Microsoft Edge.app" / "Contents" / "MacOS" / "Microsoft Edge"))
    present.add(chrome)
    assert slashed(osdep.app_browser()) == chrome
    present.add(edge)
    assert slashed(osdep.app_browser()) == edge


def test_the_app_browser_on_linux(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setattr(osdep.sys, "platform", "linux")
    found = {}
    monkeypatch.setattr(osdep, "which", found.get)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER"):
        monkeypatch.delenv(name, raising=False)
    found["chromium"] = "/usr/bin/chromium"
    assert osdep.app_browser() is None and not osdep.has_desktop()  # nowhere to show a window
    monkeypatch.setenv("BROWSER", "wslview")
    assert osdep.has_desktop() and osdep.app_browser() is None
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert osdep.app_browser() == "/usr/bin/chromium"
    for name in ("chromium-browser", "microsoft-edge-stable", "google-chrome-stable"):
        found.clear()
        found[name] = f"/usr/bin/{name}"
        assert osdep.app_browser() == f"/usr/bin/{name}"
    found.update({"microsoft-edge": "/e", "google-chrome": "/c"})
    assert osdep.app_browser() == "/e"
    found.clear()
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("BROWSER")
    monkeypatch.setenv("DISPLAY", ":0")
    assert osdep.app_browser() is None and osdep.has_desktop()


@pytest.mark.parametrize("windows_flag, platform", [(True, "win32"), (False, "darwin")])
def test_windows_and_macos_always_have_a_desktop(monkeypatch, windows_flag, platform):
    monkeypatch.setattr(osdep, "WINDOWS", windows_flag)
    monkeypatch.setattr(osdep.sys, "platform", platform)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER"):
        monkeypatch.delenv(name, raising=False)
    assert osdep.has_desktop()
