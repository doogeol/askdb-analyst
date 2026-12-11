"""No test may reach a real AI CLI or the user's own settings."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from askdb import backends, osdep

FAKE = Path(__file__).parent / "fakes" / "fake_opencode.py"


@pytest.fixture(scope="session", autouse=True)
def temporary_folders_may_be_sources(tmp_path_factory):
    """On Windows the temporary folder is under AppData, which may not become a source.
    Session-wide, because module fixtures add sources too."""
    with pytest.MonkeyPatch.context() as patch:
        if os.name == "nt":
            blocked, temp = osdep.blocked_roots, tmp_path_factory.getbasetemp().resolve()
            patch.setattr(osdep, "blocked_roots",
                          lambda: [root for root in blocked() if not temp.is_relative_to(root)])
        yield


@pytest.fixture(autouse=True)
def isolated_ai(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    for name in ("ASKDB_BACKEND", "ASKDB_OPENCODE_BIN", "ASKDB_CLI_TIMEOUT", "OPENCODE_CONFIG",
                 "FAKE_MODE", "FAKE_LOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(backends, "which", lambda name: None)
    backends.forget()


class FakeCli:
    """The fake `opencode` that ASKDB_OPENCODE_BIN points at."""

    def __init__(self, path, log, monkeypatch):
        self.path, self.log, self.monkeypatch = path, log, monkeypatch

    def mode(self, name):
        self.monkeypatch.setenv("FAKE_MODE", name)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def runs(self):
        return [c for c in self.calls() if c.get("argv", [""])[0] == "run" and "--help" not in c["argv"]]

    def pids(self):
        return next((c["pids"] for c in self.calls() if "pids" in c), None)


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    log = tmp_path / "fake.log"
    path = tmp_path / "bin 도구" / ("opencode.cmd" if os.name == "nt" else "opencode")  # space and Korean
    path.parent.mkdir()
    if os.name == "nt":
        path.write_text(f'@echo off\nchcp 65001 >nul\n"{sys.executable}" "{FAKE}" %*\n', encoding="utf-8")
    else:
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n', encoding="utf-8")
        os.chmod(path, 0o755)
    monkeypatch.setenv("ASKDB_OPENCODE_BIN", str(path))
    monkeypatch.setenv("FAKE_LOG", str(log))
    return FakeCli(path, log, monkeypatch)


def alive(pid: int) -> bool:
    if os.name == "nt":  # os.kill(pid, 0) would send a Ctrl+C there
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True)
        return str(pid).encode() in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def gone(pid: int) -> bool:
    for _ in range(50):
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False
