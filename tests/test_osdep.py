"""Platform differences. Windows is simulated by patching `osdep.WINDOWS`; nothing is started."""
import asyncio
import os
import signal
import stat
import subprocess
from pathlib import Path

import pytest

from askdb import backends, cli_opencode, osdep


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


def test_the_prompt_is_an_argument_only_when_it_is_safe():
    assert cli_opencode.run_args(None, None) == ["run", "--format", "json"]
    assert cli_opencode.run_args("a/b", None) == ["run", "--format", "json", "--model", "a/b"]


def test_loopback_is_added_to_the_proxy_exceptions(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    out = osdep.bypass_proxy({"NO_PROXY": "a,b", "no_proxy": " b ,::1,", "X": "1"})
    assert out == {"X": "1", "NO_PROXY": "a,b,::1,127.0.0.1,localhost", "no_proxy": "a,b,::1,127.0.0.1,localhost"}
    monkeypatch.setattr(osdep, "WINDOWS", True)
    assert osdep.bypass_proxy({"no_proxy": "a"}) == {"NO_PROXY": "a,127.0.0.1,localhost,::1"}
