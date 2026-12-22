"""Windows Chromium takes *handles*, not POSIX fd numbers, for its private DevTools pipes."""
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from askdb import osdep, webrender


@pytest.mark.parametrize("fail", ["pipe", "inherit", "launch", None])
def test_live_check_windows_pipe_inherits_only_the_two_browser_ends(tmp_path, monkeypatch, fail):
    """Use real pipes on every OS. Simulate the Windows launch and check each partial setup is unwound."""
    profile = tmp_path / "임시 폴더"
    profile.mkdir()
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(webrender, "_new_profile", lambda root: profile)
    monkeypatch.setattr(webrender, "_job_object", lambda proc: None)
    monkeypatch.setattr(webrender, "pipe_shell", lambda: pytest.fail("Windows must not run sh"))
    monkeypatch.setattr(subprocess, "STARTUPINFO", SimpleNamespace, raising=False)
    monkeypatch.setattr(osdep, "handle_of_fd", lambda fd: fd + 1000)
    original = os.pipe
    opened, inherited = [], []

    def pipe():
        if fail == "pipe" and opened:
            raise OSError("second pipe")
        ends = original()
        opened.extend(ends)
        return ends

    def inherit(handle, enable):
        assert enable
        if fail == "inherit" and inherited:
            raise OSError("second handle")
        inherited.append(handle)

    def launch(args, **kwargs):
        assert args[0] == "msedge.exe" and "--headless=new" in args
        assert f"--user-data-dir={profile}" in args
        assert "--remote-debugging-pipe" in args and not any("debugging-port" in a for a in args)
        assert inherited == [opened[0] + 1000, opened[3] + 1000]
        assert f"--remote-debugging-io-pipes={inherited[0]},{inherited[1]}" in args
        assert kwargs["startupinfo"].lpAttributeList == {"handle_list": inherited}
        assert kwargs["close_fds"] and kwargs["creationflags"] & 0x08000000
        assert "pass_fds" not in kwargs and not kwargs.get("shell")
        if fail == "launch":
            raise PermissionError("blocked")
        return SimpleNamespace(pid=1, stdout=None, poll=lambda: 0, kill=lambda: None, wait=lambda t: 0)

    monkeypatch.setattr(os, "pipe", pipe)
    monkeypatch.setattr(os, "set_handle_inheritable", inherit, raising=False)
    monkeypatch.setattr(subprocess, "Popen", launch)
    browser = webrender.Browser("msedge.exe", "Microsoft Edge", "159.0")
    if fail:
        with pytest.raises(webrender.RenderError):
            webrender.Run(browser, ["--headless=new"], "pipe")
    else:
        run = webrender.Run(browser, ["--headless=new"], "pipe")
        try:
            assert run.ours == (opened[1], opened[2])
            for fd in (opened[0], opened[3]):
                with pytest.raises(OSError):
                    os.fstat(fd)
        finally:
            run.close()
            run.close()
    assert opened and not profile.exists()
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_live_check_windows_cleanup_hides_the_console(monkeypatch):
    calls = []
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(kw))
    osdep.kill_tree(42, True)
    assert calls[0]["creationflags"] & 0x08000000


def test_live_check_real_edge_pipe_reads_local_script(request):
    """On Windows exercise the installed Edge directly, without the port or a browser fallback."""
    if osdep.WINDOWS:
        browser = next((b for b in webrender.installed() if b.choice == "edge"), None)
        if browser is None and not os.environ.get("GITHUB_ACTIONS"):
            pytest.skip("Microsoft Edge is not installed")
        assert browser is not None
        if webrender._restricted(webrender.policies(browser)):
            pytest.skip("managed browser")
    else:
        browser = request.getfixturevalue("drivable_browser")
    server = webrender._check_server()
    try:
        port = server.server_port
        name = webrender.CHECK_HOST
        plan = webrender.Plan(("http", name, port), rules=[f"MAP {name}:{port} 127.0.0.1:{port}", "MAP * ~NOTFOUND"])
        attempt, run, channel, session = webrender._try(
            browser, plan, "pipe", "base", time.monotonic() + 40, 30, webrender._CheckSession)
        assert run is not None, f"{browser.label} · {attempt.reason()}"
        try:
            assert isinstance(channel, webrender.PipeChannel) and isinstance(session, webrender._CheckSession)
            assert "--headless=new" in run.proc.args and "--remote-debugging-pipe" in run.proc.args
            assert not any("debugging-port" in arg for arg in run.proc.args)
            if osdep.WINDOWS:
                assert any(arg.startswith("--remote-debugging-io-pipes=") for arg in run.proc.args)
            ok, detail, _ = webrender._page(channel, plan, f"http://{name}:{port}/", webrender.CHECK_TEXT)
            assert ok, detail
            assert not (run.profile / "DevToolsActivePort").exists()
        finally:
            webrender._close(run, channel)
        assert run.proc.poll() is not None and not run.profile.exists()
        assert not channel.reader.is_alive()
    finally:
        server.shutdown()
        server.server_close()
