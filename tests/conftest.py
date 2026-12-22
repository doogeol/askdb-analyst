"""No test may reach a real AI CLI or the user's own settings."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from askdb import apps, backends, cli_claude, location, osdep
from askdb.webrender import installed as installed_browsers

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
        # macOS keeps the temporary folder in /private/var, which `location.check` calls a system folder.
        base, system = tmp_path_factory.getbasetemp().resolve(), osdep.system_roots_os
        patch.setattr(osdep, "system_roots_os",
                      lambda: [root for root in system() if not base.is_relative_to(root.resolve())])
        yield


@pytest.fixture
def inline(monkeypatch):
    """Office, PDF, Hancom and mail files are read in this process, where a test's patches apply."""
    from askdb import isolate

    monkeypatch.setattr(isolate, "ENABLED", False)


@pytest.fixture
def short():
    """A folder whose path leaves room for a socket's name (tmp_path does not), and one a child
    askdb may keep data in: the patch above does not reach a child, and macOS's usual temporary
    folder is a system folder to it."""
    folder = Path(tempfile.mkdtemp(dir=None if os.name == "nt" else "/tmp")).resolve()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def long_temp_paths_are_fine(monkeypatch):
    """On Windows the temporary folder is long enough to be warned about, which a test that is not
    about path length cannot accept on the person's behalf."""
    if os.name == "nt":
        monkeypatch.setattr(location, "LONG_FROM", 200)
        monkeypatch.setattr(location, "LONG_TO", 240)


@pytest.fixture(autouse=True)
def test_folders_are_on_a_fixed_disk(monkeypatch, tmp_path_factory):
    """The tests' own temporary folders count as a fixed disk, wherever TMPDIR is (an external SSD under
    /Volumes would otherwise be "removable" and every location test would need its warning accepted).
    Every other path keeps the real answer; tests of the warnings set `volume_kind` themselves."""
    base = tmp_path_factory.getbasetemp().resolve()
    real = osdep.volume_kind

    def kind(path):
        try:
            inside = Path(path).resolve().is_relative_to(base)
        except (OSError, RuntimeError, ValueError):
            inside = False
        return "fixed" if inside else real(path)
    monkeypatch.setattr(osdep, "volume_kind", kind)


@pytest.fixture(autouse=True)
def no_automatic_retries(monkeypatch):
    """A failing run fails at once in every test that is not about the automatic retry (askdb/retry.py, default 20
    with waits of 2 to 30 seconds); test_retry.py sets a count itself."""
    from askdb import retry

    monkeypatch.setattr(retry, "DEFAULT", 0)


@pytest.fixture(autouse=True)
def isolated_ai(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "cfg"))
    # The default place of the projects is `<ASKDB_HOME>/projects`: the test's own folder, never the account's.
    monkeypatch.setenv("ASKDB_HOME", str(tmp_path))
    for name in ("ASKDB_BACKEND", "ASKDB_OPENCODE_BIN", "ASKDB_CLI_TIMEOUT", "OPENCODE_CONFIG",
                 "FAKE_MODE", "FAKE_LOG", "FAKE_CATALOG", "FAKE_GRAND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(backends, "which", lambda name: None)
    for adapter in apps.ADAPTERS.values():  # the real programs of this machine are never found
        monkeypatch.setenv(backends.variable_of(adapter), str(tmp_path / "no-such-app"))
        while name := apps.injected(adapter):  # this test run may itself have been started by one of them
            monkeypatch.delenv(name)
    for name in ("ASKDB_EXTERNAL_APPS", "SSH_CONNECTION", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(apps, "_server", False)
    # 의미 검색: no test loads a model this machine may have in models/; test_vectors.py asks for "fake".
    monkeypatch.setenv("ASKDB_EMBED_MODEL", "off")
    backends.forget()


@pytest.fixture(autouse=True)
def drafts_as_before(monkeypatch):
    """설정 › 위키 › 바로 확정 is on by default (wiki_confirm). The tests written before it check the draft flow,
    which is still the setting's off side; tests/test_wiki_confirm.py turns it on (and checks the default)."""
    from askdb import wiki_confirm
    monkeypatch.setattr(wiki_confirm, "auto_on", lambda: False)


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

    def grandchildren(self):
        """Pids of the `sleep` processes that `serve` and `run` started (FAKE_GRAND)."""
        return [c["grand"] for c in self.calls() if "grand" in c]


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


def vanished(pid: int, seconds: float = 6.0) -> bool:
    """POSIX: the process is gone, or a zombie that nobody has collected yet (`ps` says `Z`)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, encoding="utf-8").stdout.strip()
        if not state or state.startswith("Z"):
            return True
        time.sleep(0.1)
    return False


class Streams:
    """A scripted `client.beta.messages`: askdb streams every request and takes the final message, which
    is what `create` of the subclass (or the function given) answers."""

    def __init__(self, create=None):
        if create is not None:
            self.create = create

    def stream(self, **kwargs):
        owner = self

        class Stream:
            async def __aenter__(self):
                self.reply = await owner.create(**kwargs)
                return self

            async def __aexit__(self, *_):
                return False

            async def get_final_message(self):
                return self.reply

        return Stream()


@pytest.fixture(autouse=True)
def no_dialogs(monkeypatch):
    """No test may open a message box: on Windows it waits for a click that nobody can give. A test
    that expects one replaces `ask_box` itself."""
    asked = []

    def refuse(text, *args, **kwargs):
        asked.append(text)
        raise AssertionError(f"a message box would have opened: {text}")
    monkeypatch.setattr(osdep, "ask_box", refuse)
    yield
    assert not asked, f"a message box would have opened: {asked[0]}"


@pytest.fixture(autouse=True)
def no_sign_in_entry(tmp_path, monkeypatch):
    """No test may make this machine start anything at sign-in: both ways there are replaced."""
    stored = {}

    def run_key(action, value=None):
        if action == "get":
            return stored.get("askdb")
        if action == "set":
            stored["askdb"] = value
        else:
            stored.pop("askdb", None)
    monkeypatch.setattr(osdep, "run_key", run_key)
    monkeypatch.setattr(osdep, "launch_agents_folder", lambda: tmp_path / "LaunchAgents")
    return stored


_DRIVE: dict[str, str | None] = {}  # reason or None, once per executable


def _drive_problem(browser) -> str | None:
    """Why the Edge/Chrome/Chromium of this machine cannot draw a page (None: it can). One render of a tiny
    page from a loopback server per binary; the browser found may be one a runner has but cannot start
    (a Linux runner's Edge without a usable sandbox)."""
    if browser.path in _DRIVE:
        return _DRIVE[browser.path]
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from askdb import webrender, website

    body = b"<html><body><div id='a'></div><script>document.getElementById('a').textContent = 'drawn';</script></body></html>"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    problem = None
    try:
        with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory() as folder:
            patch.setattr(website, "lookup", lambda host, port: ["127.0.0.1"])
            patch.setattr(website, "classify", lambda ip: "private")
            patch.setattr(tempfile, "tempdir", folder)
            patch.setattr(webrender, "_SWEPT", [True])
            patch.setattr(webrender, "_RECENT", {})
            patch.setattr(webrender, "_GOOD", {})
            patch.setenv("NO_PROXY", "*")
            patch.setenv("no_proxy", "*")
            try:
                # An automatic fallback would validate a different browser than the test will launch.
                drawn = webrender.render(f"http://probe.test:{server.server_address[1]}/", "private",
                                         wait_ms=500, browser=browser)
                if "drawn" not in drawn.html:
                    problem = "그린 페이지에 스크립트의 글이 없음"
            except webrender.RenderError as exc:
                problem = str(exc)
            finally:
                # The profile must be closed before TemporaryDirectory removes it on Windows.
                webrender.close_idle()
    finally:
        server.shutdown()
        server.server_close()
    _DRIVE[browser.path] = problem
    return problem


@pytest.fixture
def drivable_browser(monkeypatch):
    """For a test that runs the real browser of this machine: skipped (with the reason) when there is
    none, or when the one there cannot be driven."""
    from askdb import webrender

    browser = webrender.find()
    if browser is None:
        pytest.skip("Edge·Chrome·Chromium 이 없는 PC")
    problem = _drive_problem(browser)
    if problem and sys.platform == "linux" and not os.environ.get(webrender.ENV, "").strip():
        for other in installed_browsers():  # some tests replace the diagnosis inventory
            if other.path != browser.path and not _drive_problem(other):
                # Keep both cached and fresh lookups on this binary for this test only.
                monkeypatch.setattr(webrender, "_FOUND", [other])
                monkeypatch.setenv(webrender.ENV, other.path)
                return other
    if problem:
        pytest.skip(f"{browser.label} 을 이 PC에서 제어할 수 없음: {problem}")
    return browser


@pytest.fixture(autouse=True)
def fake_github_over_http(monkeypatch):
    """The tests' fake GitHub is plain http on 127.0.0.1; the app itself never connects so (gh_http.ALLOW_HTTP_LOOPBACK)."""
    from askdb import gh_http
    monkeypatch.setattr(gh_http, "ALLOW_HTTP_LOOPBACK", True, raising=False)
