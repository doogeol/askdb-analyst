"""Starting at sign-in, a PC without WebView2, and the packaged desktop app (design §8, §10).
Sign-in entries only ever go to a temporary folder or a fake Run key (see conftest)."""
import ast
import json
import plistlib
import sys
from pathlib import Path

import pytest

from askdb import __version__, deskconf, desktop_app, osdep, shell
from test_desktop_shell import Layer, Local, Server, until

ROOT = Path(__file__).resolve().parent.parent
PROGRAM = "/Applications/askdb.app/Contents/MacOS/askdb-app"


@pytest.fixture(autouse=True)
def fresh():
    Local.fail, Local.made, Local.working = None, [], []
    Server.fail, Server.made = [], []


def test_nothing_in_askdb_loads_a_launch_agent_or_a_login_item():
    """The file or the registry value alone takes effect at the next sign-in."""
    for path in (ROOT / "askdb").rglob("*.py"):
        words = [node.value for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                 if isinstance(node, ast.Constant) and isinstance(node.value, str) and " " not in node.value]
        for banned in ("launchctl", "osascript", "SMAppService", "/usr/bin/osascript", "/bin/launchctl"):
            assert banned not in words, path.name


def test_the_launch_agent_is_one_file_written_and_removed(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    folder = osdep.launch_agents_folder()
    assert osdep.login_start_stored() is None
    osdep.set_login_start(True, PROGRAM)
    [path] = folder.iterdir()
    assert path.name == "com.askdb.app.plist"
    assert plistlib.loads(path.read_bytes()) == {"Label": "com.askdb.app", "RunAtLoad": True,
                                                 "ProgramArguments": [PROGRAM, "--login"]}
    assert osdep.login_start_stored() == PROGRAM
    osdep.set_login_start(False, PROGRAM)
    assert list(folder.iterdir()) == [] and osdep.login_start_stored() is None


def test_the_run_key_holds_one_quoted_value(monkeypatch, no_sign_in_entry):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    program = r"C:\Program Files\askdb\askdb-app.exe"
    osdep.set_login_start(True, program)
    assert no_sign_in_entry == {"askdb": f'"{program}" --login'} and osdep.login_start_stored() == program
    osdep.set_login_start(False, program)
    assert no_sign_in_entry == {}


def launcher(tmp_path, scenario):
    layer = Layer(then=lambda layer: scenario(layer, app))
    app = shell.Shell(layer, Local, tmp_path, ssh=Server)
    app.run()
    return app


def test_the_option_is_off_and_only_the_installed_app_can_turn_it_on(tmp_path, monkeypatch):
    def scenario(layer, app):
        settings = layer.windows[0].say("state")["settings"]
        assert settings["login_start"] is False and settings["login_available"] is False
        assert layer.windows[0].say("settings", {"login_start": True})["settings"]["login_start"] is False
    launcher(tmp_path, scenario)
    assert not osdep.launch_agents_folder().exists()


def test_turning_it_on_and_off_and_following_an_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(osdep, "login_start_possible", lambda: True)
    monkeypatch.setattr(sys, "executable", PROGRAM)

    def on(layer, app):
        assert layer.windows[0].say("settings", {"login_start": True})["settings"]["login_start"] is True
    launcher(tmp_path, on)
    assert osdep.login_start_stored() == PROGRAM
    monkeypatch.setattr(sys, "executable", "/elsewhere/askdb-app")
    launcher(tmp_path, lambda *a: None)
    assert osdep.login_start_stored() == "/elsewhere/askdb-app"

    def off(layer, app):
        layer.windows[0].say("settings", {"login_start": False})
    launcher(tmp_path, off)
    assert osdep.login_start_stored() is None and not deskconf.Config(tmp_path).login_start


def test_without_webview2_the_browser_shows_the_same_askdb(tmp_path, monkeypatch):
    monkeypatch.setattr(osdep, "browser_can_stand_in", lambda: True)
    boxes, answers, opened = [], [False, True, False], []
    monkeypatch.setattr(osdep, "ask_box", lambda text, title="askdb", question=True:
                        boxes.append((text, question)) or (answers.pop(0) if answers else False))
    layer = Layer(ok=False)
    shell.Shell(layer, Local, tmp_path, open_ui=lambda url, window: opened.append((url, window))).run()
    assert layer.windows == [] and len(opened) == 2 and opened[0] == (f"{Local.base}/?ticket=t", "app")
    assert "런타임이 필요합니다" in boxes[0][0] and boxes[0][1] is False and boxes[1] == (shell.AGAIN, True)
    assert Local.made[0].closed == 1
    after = deskconf.Instance(tmp_path)
    assert after.acquire(lambda what: None)  # the lock is given back
    after.release()


@pytest.mark.parametrize("webview", [True, False])
@pytest.mark.parametrize("previous", [None, "0.8.14.5"])
def test_upgrade_never_reopens_an_older_window(tmp_path, monkeypatch, webview, previous):
    shown = []
    first = deskconf.Instance(tmp_path)
    assert first.acquire(shown.append)
    monkeypatch.setattr(osdep, "browser_can_stand_in", lambda: True)
    app = shell.Shell(Layer(ok=webview), Local, tmp_path)
    try:
        # Versions through 0.8.14.6 wrote only the port and nonce.
        note = {"port": first.listener.getsockname()[1], "nonce": first.nonce}
        if previous:
            note["version"] = previous
        first.handle.seek(1)
        first.handle.write(json.dumps(note).encode())
        first.handle.truncate()
        first.handle.flush()
        with pytest.raises(SystemExit) as stopped:
            app.run()
        assert __version__ in str(stopped.value) and "저장" in str(stopped.value)
        assert not shown and not Local.made
        assert not app.instance.acquire(shown.append)
    finally:
        first.release()
    # An old file left on disk without an owner must never block startup.
    assert app.instance.acquire(shown.append)
    app.instance.release()


def test_the_windowed_program_logs_to_a_file_and_boxes_a_failed_start(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path))
    boxes, started = [], []
    monkeypatch.setattr(osdep, "ask_box", lambda text, **given: boxes.append(text))
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    monkeypatch.setattr(shell, "main", lambda login=False: started.append(login) or print("here"))
    desktop_app.main([])
    desktop_app.main(["--login"])
    assert started == [False, True] and (tmp_path / "app.log").read_text(encoding="utf-8") == "here\n"

    def broken(login=False):
        raise RuntimeError("boom")
    monkeypatch.setattr(shell, "main", broken)
    with pytest.raises(SystemExit):
        desktop_app.main([])
    assert "app.log" in boxes[-1] and "boom" in (tmp_path / "app.log").read_text(encoding="utf-8")


def test_the_windowed_program_is_known_by_its_name(monkeypatch):
    monkeypatch.setattr(osdep, "frozen", lambda: True)
    for program, app in (("/opt/askdb/askdb-app", True), ("/opt/askdb/askdb", False)):
        monkeypatch.setattr(sys, "executable", program)
        assert osdep.is_app_executable() is app


def test_the_build_has_the_app_on_windows_and_macos():
    spec = (ROOT / "exe" / "askdb.spec").read_text(encoding="utf-8")
    assert 'name="askdb-app", console=False' in spec and "askdb-app.manifest" in spec and '"shim.js"' in spec
    assert "PerMonitorV2" in (ROOT / "exe" / "askdb-app.manifest").read_text(encoding="utf-8")
    assert "pywebview>=6.2,<7" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version=VERSION' in spec and '"pyproject.toml"' in spec
    for icon, signature in (("askdb.icns", b"icns"), ("askdb.ico", b"\x00\x00\x01\x00")):
        assert icon in spec and (ROOT / "exe" / icon).read_bytes().startswith(signature)
