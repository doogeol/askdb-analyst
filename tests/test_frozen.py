"""The packaged (PyInstaller) executable, simulated by setting `sys.frozen`; nothing is built."""
import ast
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from askdb import backends, cli, cli_opencode, desktop, osdep, web
from askdb.config import Project

ROOT = Path(__file__).parent.parent


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "설치 폴더" / "askdb.exe"))
    return sys.executable


def test_askdb_is_started_again_through_the_interpreter():
    assert osdep.self_command() == [sys.executable, "-m", "askdb"]


def test_the_frozen_executable_is_started_directly(frozen, tmp_path):
    assert osdep.self_command() == [frozen]
    assert web.sync_command(tmp_path, pull=False) == [frozen, "sync", str(tmp_path), "--progress", "--no-pull",
                                                              "--swap-gate"]


def test_the_opencode_run_config_names_the_frozen_executable(frozen, tmp_path):
    run_dir = tmp_path / "run"
    (run_dir / "work").mkdir(parents=True)
    backends.write_layer(cli_opencode, run_dir, tmp_path / "p", [])
    config = json.loads((run_dir / "opencode.json").read_text(encoding="utf-8"))
    assert config["mcp"]["servers"]["askdb"]["command"] == [
        frozen, "mcp", str(tmp_path / "p"), "--trace", str(run_dir / "trace.jsonl"), "--live"]  # read_web: always offered


def test_the_copied_snippet_names_the_frozen_executable(frozen, tmp_path):
    from starlette.testclient import TestClient

    Project(tmp_path / "ws" / "p").init()
    app = web.create_app(tmp_path / "ws", 8765, "t")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.cookies.set("askdb_8765", "t")
        shown = client.get("/api/projects/p").json()
    root = str((tmp_path / "ws" / "p").resolve())
    assert shown["mcp"]["claude"] == f"claude mcp add askdb -- {osdep.quote(frozen)} mcp {osdep.quote(root)}"


def test_doctor_shows_the_frozen_command(frozen, fake_cli, capsys):
    with pytest.raises(SystemExit):
        cli.main(["doctor", "--no-model"])
    text = capsys.readouterr().out
    assert '"<askdb>"' in text and '"-m"' not in text


def test_only_osdep_names_the_interpreter():
    """Anything else would not work in the packaged executable."""
    found = [f"{path.name}:{node.lineno}" for path in (ROOT / "askdb").glob("*.py") if path.name != "osdep.py"
             for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
             if isinstance(node, ast.Attribute) and node.attr == "executable"
             and getattr(node.value, "id", "") == "sys"]
    assert found == []


def test_the_bundle_holds_every_data_folder():
    """askdb.spec lists the folders; a new one must be added there."""
    folders = {path.name for path in (ROOT / "askdb").iterdir() if path.is_dir() and path.name != "__pycache__"}
    assert folders == {"sql", "static", "data"}  # data: model_windows.json (0.9)
    spec = (ROOT / "exe" / "askdb.spec").read_text(encoding="utf-8")
    assert all(f'"{folder}"' in spec for folder in folders)


def test_the_users_projects_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("ASKDB_HOME")
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert osdep.data_home() == tmp_path / "askdb"
    monkeypatch.delenv("LOCALAPPDATA")
    assert osdep.data_home() == Path.home() / "AppData" / "Local" / "askdb"
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setattr(osdep, "macos", lambda: False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert osdep.data_home() == tmp_path / "askdb"


def test_children_do_not_get_the_bundled_libraries_on_linux(frozen, monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setenv("PYINSTALLER_RESET_ENVIRONMENT", "")
    for original in ("/opt/lib", None):
        monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
        if original:
            monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
        osdep.prepare_frozen()
        assert os.environ.get("LD_LIBRARY_PATH") == original and "LD_LIBRARY_PATH_ORIG" not in os.environ
    assert os.environ["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_children_do_not_get_the_bundled_dll_folder_on_windows(frozen, monkeypatch):
    import ctypes

    calls = []
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setenv("PYINSTALLER_RESET_ENVIRONMENT", "")
    monkeypatch.setattr(sys, "_MEIPASS", "bundle", raising=False)
    monkeypatch.setattr(os, "add_dll_directory", lambda folder: calls.append(("add", folder)), raising=False)
    kernel = SimpleNamespace(SetDllDirectoryW=lambda folder: calls.append(("set", folder)))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    osdep.prepare_frozen()
    assert calls == [("add", "bundle"), ("set", None)]


def test_nothing_is_changed_when_not_frozen(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/mine")
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)
    osdep.prepare_frozen()
    assert os.environ["LD_LIBRARY_PATH"] == "/mine" and "PYINSTALLER_RESET_ENVIRONMENT" not in os.environ


@pytest.fixture
def double_click(monkeypatch, tmp_path):
    """Run `desktop.main` with `serve` replaced; `entered` records waits for Enter."""
    monkeypatch.setattr(osdep, "data_home", lambda: tmp_path / "askdb")
    monkeypatch.setattr(osdep, "utf8_output", lambda: None)
    entered = []
    monkeypatch.setattr("builtins.input", lambda *a: entered.append(1) or "")

    def start(serve):
        monkeypatch.setattr(web, "serve", serve)
        desktop.main()

    start.entered = entered
    return start


def test_double_click_serves_the_users_projects_folder(double_click, tmp_path, capsys):
    served = []
    double_click(lambda workspace, window: served.append((workspace, window)))
    assert served == [(None, "app")]  # `serve` resolves the place itself (location.resolve)
    out = capsys.readouterr().out
    assert "Ctrl+C" in out and str(tmp_path / "askdb" / "projects") in out and "기본 위치" in out
    assert double_click.entered == []


@pytest.mark.parametrize("error, shown", [(SystemExit("포트가 모두 사용 중입니다."), "포트가 모두 사용 중입니다."),
                                          (OSError("disk"), "OSError: disk")])
def test_double_click_keeps_the_window_open_after_an_error(double_click, capsys, error, shown):
    def serve(workspace, window):
        raise error

    with pytest.raises(SystemExit) as caught:
        double_click(serve)
    captured = capsys.readouterr()
    assert caught.value.code == 1 and double_click.entered == [1]
    assert "시작하지 못했습니다" in captured.out and shown in captured.out + captured.err


def test_ctrl_c_ends_a_double_click_start_quietly(double_click):
    def serve(workspace, window):
        raise KeyboardInterrupt

    double_click(serve)
    assert double_click.entered == []


def test_the_build_makes_the_folder_python_pptx_reaches_its_templates_through():
    """A speaker note makes python-pptx open <pptx/oxml>/../templates/notesMaster.xml. In the built app pptx/oxml is a
    package inside the archive, not a folder, so the path fails (FileNotFoundError, HTTP 500 on deck.pptx in 0.8.10's
    first build) unless a data file puts the folder there."""
    import pptx.oxml

    source = Path(pptx.oxml.__file__).read_text(encoding="utf-8")
    assert '"..", "templates"' in source   # the way the library reads them; if it changes this test can go
    root = Path(__file__).resolve().parent.parent
    spec = (root / "exe" / "askdb.spec").read_text(encoding="utf-8")
    assert '(str(ROOT / "exe" / "pptx-oxml-folder.txt"), "pptx/oxml")' in spec
    assert (root / "exe" / "pptx-oxml-folder.txt").is_file()
    assert (Path(pptx.__file__).parent / "templates" / "notesMaster.xml").is_file()
