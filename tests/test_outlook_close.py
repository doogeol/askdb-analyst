"""PST close/reopen tests use only the fake clock, dummy files, a fake process and no Office."""
import datetime as dt
import json
from pathlib import Path

import pytest

from askdb import outlook_close as oc
from askdb import pst_open


class FakeOutlook:
    def __init__(self, exe):
        self.exe = exe
        self.pid = 101
        self.active = 444
        self.now = 0
        self.quit_ok = self.close_ok = True
        self.exit_at, self.release_at = 0, 0
        self.start_ok = True
        self.launched = False
        self.splash_until = 4
        self.window = "normal"
        self.on_desktop = 3000
        self.state = {"inspectors": 0, "outbox": 0}
        self.log = []
        self.sync_alive = False
        self.switch_allowed = True

    def outlook_pids(self):
        return [self.pid] if self.pid and self.alive(self.pid) else []

    def image_path(self, pid):
        return self.exe

    def registry_exe(self):
        return self.exe

    def command_line(self, pid):
        return [self.exe, "/safe", "/profile", "Test user", "/recycle", "/a", "secret"]

    def alive(self, pid):
        if pid == 101:
            return self.pid == 101 and (not self.launched or self.now < self.exit_at)
        return self.pid == 202 if pid == 202 else self.sync_alive

    def main_window(self, pid):
        return 102 if pid == 101 else 203 if self.now >= self.splash_until else 204

    def window_class(self, hwnd):
        return "MsoSplash" if hwnd == 204 else "rctrl_renwnd32"

    def window_state(self, hwnd):
        return self.window

    def window_pid(self, hwnd):
        return {102: 101, 203: 202, 204: 202}.get(hwnd, 701)

    def foreground(self):
        return self.active

    def set_foreground(self, hwnd):
        self.log.append(("focus", hwnd))
        return self.switch_allowed

    def show(self, hwnd, how):
        self.log.append(("show", hwnd, how))

    def idle_seconds(self):
        return self.on_desktop

    def com_state(self):
        return self.state

    def com_quit(self):
        self.log.append("quit")
        self.launched = self.quit_ok
        return self.quit_ok

    def post_close(self, hwnd):
        self.log.append(("post", hwnd))
        self.launched = self.close_ok
        return self.close_ok

    def can_open(self, path):
        return not self.alive(101) and self.now >= self.release_at

    def start(self, exe, args):
        self.log.append(("start", exe, args))
        if self.start_ok:
            self.active, self.pid = 203, 202
            return 202
        return None

    def sleep(self, seconds):
        self.now += seconds

    def monotonic(self):
        return self.now


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from askdb import backends
    monkeypatch.setattr(backends, "settings_path", lambda: tmp_path / "settings.json")
    exe = tmp_path / "OUTLOOK.EXE"
    exe.touch()
    win = FakeOutlook(str(exe))
    sources = []
    for i in range(3):
        file = tmp_path / f"fake{i}.pst"
        file.touch()
        sources.append({"type": "folder", "path": str(tmp_path), "name": f"mail{i}", "file": file.name,
                        "outlook_close": {"on": True, "consent_at": "2026-12-19T11:00:00", "always": True}})
    settings = {"allow": True, "idle_minutes": 10, "reopen": "minimized", "window": None}
    return win, sources, settings


def run(setup, mode="manual", **kw):
    win, sources, settings = setup
    return oc.run(win, sources, mode, settings, lambda e: win.log.append(e["name"]), **kw)


def test_all_three_read_in_one_close_and_restart_with_only_safe_args(setup):
    win, sources, settings = setup
    win.release_at = 1
    read = []
    outcome = run(setup, read=lambda source: read.append(source["name"]))
    assert read == ["mail0", "mail1", "mail2"]
    assert win.log.count("quit") == 1
    assert [v for v in win.log if v[0] == "start"] == [("start", win.exe, ["/profile", "Test user", "/recycle"])]
    assert ("show", 203, "minimized") in win.log and ("focus", 444) in win.log
    assert all(v[1] != 204 for v in win.log if v[0] == "show")
    assert outcome.reopened and "3개" in " ".join(outcome.notes)
    assert "메일: Outlook을 다시 여는 중" in win.log and not oc.marker().exists()


@pytest.mark.parametrize("problem", ["off", "consent", "missing_at", "inspectors", "outbox", "unknown", "idle",
                                     "window", "registry", "none", "ost", "live", "denied", "auto_prompt"])
def test_no_close_when_not_safe(setup, problem):
    win, sources, settings = setup
    sources[:] = sources[:1]
    source = sources[0]
    if problem == "off":
        settings["allow"] = False
    if problem == "consent":
        source["outlook_close"]["on"] = False
    if problem == "missing_at":
        del source["outlook_close"]["consent_at"]
    if problem in ("inspectors", "outbox"):
        win.state[problem] = 1
    if problem == "unknown":
        win.state = None
    if problem == "idle":
        win.on_desktop = 599
    if problem == "window":
        settings["window"] = {"from": "22:00", "to": "05:00"}
    if problem == "registry":
        win.registry_exe = lambda: None
    if problem == "none":
        win.pid = None
    if problem == "ost":
        source["file"] = "live.ost"
    if problem == "live":
        source["type"] = "outlook-live"
    if problem == "auto_prompt":
        source["outlook_close"]["always"] = False
    if problem == "denied":
        def denied(path):
            raise pst_open.Denied("denied")
        win.can_open = denied
    run(setup, "auto", now=dt.datetime(2026, 12, 19, 12))
    assert "quit" not in win.log and not oc.marker().exists()


def test_timeout_reopens_only_if_exit_was_late(setup):
    win, _, _ = setup
    win.exit_at = 85
    outcome = run(setup)
    assert not outcome.reopened and json.loads(oc.marker().read_text(encoding="utf-8"))["state"] == "asked"
    assert "닫히지 않아" in " ".join(outcome.notes)
    win.now = 90
    oc.finish(win)
    assert win.pid == 202 and not oc.marker().exists()


@pytest.mark.parametrize("state, option, expected", [("normal", "previous", "normal"),
    ("maximized", "previous", "minimized_max"), ("hidden", "tray", "minimized"), ("normal", "tray", "minimized")])
def test_safe_window_and_non_com_quit(setup, state, option, expected):
    win, _, settings = setup
    win.window, settings["reopen"] = state, option
    win.active, win.quit_ok = 102, False
    run(setup)
    assert ("post", 102) in win.log and ("show", 203, expected) in win.log
    assert not any(call[0] == "focus" for call in win.log)


def test_read_failure_still_reopens(setup):
    win, _, _ = setup
    def fail(source):
        raise RuntimeError("read failure")
    with pytest.raises(RuntimeError, match="read failure"):
        run(setup, read=fail)
    assert win.pid == 202


def test_restart_failure_recorded_once_or_missing_window_reported(setup):
    win, _, _ = setup
    win.start_ok = False
    assert "직접 열어" in " ".join(run(setup).notes)
    oc.recover(win)
    assert len([v for v in win.log if v[0] == "start"]) == 1
    win.pid, win.launched, win.start_ok, win.splash_until = 101, False, True, 1000
    assert "창을 확인하지" in " ".join(run(setup).notes)


def test_crash_marker_safe_and_single_use(setup):
    win, _, _ = setup
    win.exit_at = 85
    run(setup)
    win.now = 90
    win.sync_alive = True
    oc.recover(win)
    assert not win.outlook_pids()
    win.sync_alive = False
    oc.recover(win)
    oc.recover(win)
    assert len([v for v in win.log if v[0] == "start"]) == 1
    assert not oc.marker().exists()


def test_registered_batch_needs_local_grant_and_reads_only_once(setup, tmp_path, monkeypatch):
    from askdb import ingest, mailbox
    from askdb.config import Project

    win, sources, settings = setup
    project = Project(tmp_path / "one")
    project.init()
    monkeypatch.setattr(oc.outlook_live, "on_windows", lambda: True)
    monkeypatch.setattr(oc, "WinLayer", lambda: win)
    monkeypatch.setattr(oc, "settings", lambda: settings)
    loader = ingest.Loader(None, tmp_path)
    loader.mailbox_dir = tmp_path
    loader.frozen.add("mail2")
    calls = []

    def sync(folder, name, rel, path, kinds, report, **kwargs):
        assert not win.outlook_pids() and path == tmp_path / rel
        calls.append((name, rel))
        return {"load": False, "notes": [], "summary": {"state": "unchanged"}, "token": "test"}

    monkeypatch.setattr(mailbox, "sync", sync)
    oc.batch(loader, project, sources, "manual")
    assert not calls and "quit" not in win.log
    for s in sources:
        assert oc.grant(project, s, True)
    assert not oc.approved(Project(tmp_path / "other"), sources, "manual")
    assert not oc.approved(project, [dict(s, path=str(project.root)) for s in sources], "manual")
    oc.batch(loader, project, sources, "auto")
    assert calls == [("mail0", "fake0.pst"), ("mail1", "fake1.pst")]
    assert len(loader.preread) == 2 and win.log.count("quit") == 1
    for name, rel in calls:
        loader.mailbox(name, tmp_path / rel, rel)
        assert loader.mailbox_tokens[name, rel] == "test"
    assert not loader.preread


def test_two_opt_ins_preview_and_revoke(setup, tmp_path, monkeypatch):
    from test_web import client, post
    from askdb.config import Project

    win, sources, settings = setup
    workspace = tmp_path / "work"
    project = Project(workspace / "shop")
    project.init()
    project.save({"sources": sources})
    config = "/api/outlook-close"
    base = "/api/projects/shop"
    preview = base + "/outlook-close"
    consent = base + "/sources/mail1/outlook-close"
    monkeypatch.setattr(oc.outlook_live, "on_windows", lambda: False)
    monkeypatch.setattr(oc, "WinLayer", lambda: win)
    with client(workspace) as c:
        assert not c.get(config).json()["settings"]["allow"]
        assert post(c, config, dict(settings, agree=True), "PUT").status_code == 400
        monkeypatch.setattr(oc.outlook_live, "on_windows", lambda: True)
        assert post(c, "/api/settings", {"outlook_close": settings}, "PUT").status_code == 400
        assert post(c, consent, {"on": True, "agree": True}).status_code == 409
        assert post(c, config, settings, "PUT").status_code == 400
        assert post(c, config, dict(settings, agree=True, idle_minutes=0), "PUT").status_code == 400
        assert post(c, config, dict(settings, agree=True), "PUT").status_code == 200
        assert post(c, consent, {"on": True}).status_code == 400
        assert not c.get(preview).json()["needed"]
        assert post(c, consent, {"on": True, "agree": True}).status_code == 200
        result = c.get(preview).json()
        assert result["needed"] == [{"source": "mail1", "file": "fake1.pst"}]
        assert not result["always"] and not result["blockers"]
        assert not c.get(preview + "?source=mail0").json()["needed"]
        win.state["inspectors"] = 2
        assert c.get(preview).json()["blockers"] == ["inspectors"]
        assert post(c, consent, {"on": False}).status_code == 200
        assert not c.get(preview).json()["needed"]
        assert not oc.approved(project, project.load()["sources"], "manual")
        assert not post(c, config, {"allow": False, "agree": False}, "PUT").json()["settings"]["allow"]
        assert "quit" not in win.log


def test_sync_command_and_no_termination_of_reopened_process(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace
    from askdb import osdep, web

    for options in ({}, {"quick": True, "outlook_close": "manual"}, {"publish": True, "outlook_close": "auto"}):
        assert "--outlook-close" not in web.sync_command(tmp_path, True, **options)
    for mode in ("auto", "manual"):
        args = web.sync_command(tmp_path, True, outlook_close=mode)
        assert args[args.index("--outlook-close") + 1] == mode
    calls = []

    async def wait():
        calls.append("wait")

    proc = SimpleNamespace(protect_outlook=True, returncode=None, terminate=lambda: calls.append("sync"), wait=wait)
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(osdep, "kill_tree", lambda *args, **kwargs: pytest.fail("must not kill Outlook"))
    asyncio.run(osdep.terminate(proc))
    assert calls == ["sync", "wait"]


def test_windows_launch_flags_never_use_a_shell(monkeypatch, setup):
    import subprocess
    from types import SimpleNamespace

    win, _, _ = setup
    calls = []
    monkeypatch.setattr(subprocess, "STARTUPINFO", lambda: SimpleNamespace(dwFlags=0), raising=False)
    monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)

    def launch(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(pid=204)

    monkeypatch.setattr(subprocess, "Popen", launch)
    assert oc.WinLayer.start(None, win.exe, ["/profile", "Test user"]) == 204
    args, options = calls[0]
    assert args == [win.exe, "/profile", "Test user"] and options["shell"] is False
    assert options["startupinfo"].dwFlags == 1 and options["startupinfo"].wShowWindow == 7


@pytest.mark.parametrize("issue", ["stale", "mismatch", "tried", "corrupt", "running"])
def test_recovery_discards_unsafe_or_unneeded_markers(setup, issue):
    win, _, _ = setup
    win.exit_at = 90
    run(setup)
    record = json.loads(oc.marker().read_text(encoding="utf-8"))
    win.now = 91
    if issue == "stale":
        record["closed_at"] = (dt.datetime.now().astimezone() - dt.timedelta(days=2)).isoformat()
    if issue == "mismatch":
        record["exe"] = "NOT_OUTLOOK.EXE"
    if issue == "tried":
        record["restart_tried"] = True
    if issue == "running":
        win.now = 80
    oc.marker().write_text(json.dumps(record) if issue != "corrupt" else "{")
    assert not oc.recover(win).reopened
    assert not oc.marker().exists()


def test_finish_after_outlook_declines_and_auto_idle_recheck(setup):
    win, _, _ = setup
    win.exit_at = 85
    run(setup)
    assert not oc.finish(win).reopened and oc.marker().exists()
    assert not oc.recover(win).reopened and not oc.marker().exists()
    idle = iter([1200, 1])
    win.idle_seconds = lambda: next(idle)
    assert "사용 중" in " ".join(run(setup, "auto").notes)
    assert win.log.count("quit") == 1


def test_only_a_store_open_in_outlook_may_trigger_shutdown(setup):
    win, _, _ = setup
    win.state["stores"] = ["other.pst"]
    assert not run(setup).reopened and "quit" not in win.log


def test_no_unnecessary_exit_or_restart_and_focus_refusal(setup):
    win, _, _ = setup
    win.can_open = lambda path: True
    assert not run(setup).reopened and "quit" not in win.log
    del win.can_open
    win.switch_allowed = False
    assert run(setup).reopened and win.log.count(("focus", 444)) == 1


def test_release_deadline_never_leaves_outlook_closed(setup):
    win, _, _ = setup
    win.release_at = 30
    outcome = run(setup, read=lambda s: pytest.fail("file remained locked"))
    assert outcome.reopened and "잠금" in " ".join(outcome.notes)
    assert not oc.marker().exists()


def test_guard_refuses_mismatched_executable(setup):
    win, _, _ = setup
    win.image_path = lambda pid: str(Path(win.exe).with_name("unknown.exe"))
    outcome = run(setup)
    assert not outcome.reopened and "quit" not in win.log and "경로" in " ".join(outcome.notes)
