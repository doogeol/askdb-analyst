"""The desktop window on a real Mac. It opens windows for half a minute, so it runs only when asked:
ASKDB_GUI_TEST=1 python -m pytest tests/test_desktop_gui.py"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("ASKDB_GUI_TEST") != "1",
                                reason="opens real windows: set ASKDB_GUI_TEST=1 on a Mac")


def test_the_window_does_what_the_browser_does(tmp_path):
    for name in ("home", "cfg", "ws", "out"):
        (tmp_path / name).mkdir()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "CFFIXED_USER_HOME": str(tmp_path / "home"),
           "ASKDB_CONFIG_DIR": str(tmp_path / "cfg"), "ASKDB_DATA_DIR": str(tmp_path / "ws"), "PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, str(ROOT / "tests" / "desktop_gui_script.py"), str(tmp_path / "out")],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=240)
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert "error" not in seen, seen["error"]
    assert seen["page"]["url"].startswith("http://127.0.0.1:") and "ticket" not in seen["page"]["url"]
    assert (seen["page"]["width"], seen["page"]["height"]) == (1280, 860) and seen["page"]["select"] != "none"
    assert "무엇을 열까요?" in seen["launcher"] and "이 PC" in seen["launcher"]
    assert "서버 이름" in seen["refused"] and "analysis01.invalid" in seen["added"]
    assert seen["title"].endswith("이 PC")
    assert seen["popup"]["url"].endswith("#/shop/ask/new") and not seen["popup"]["ended"]  # the cookie is shared
    assert (seen["popup"]["width"], seen["popup"]["height"]) == (900, 700) and seen["broadcast"]
    assert seen["clean"] is False and seen["unsaved"] is True
    assert seen["close_refused"] == {"asked": ["저장하지 않은 내용이 있습니다. 닫을까요?"], "open": True}
    assert seen["closed_when_clean"] and seen["open_later"] == "?table" and seen["link"]
    assert seen["browsed"] == ["https://example.com/a"]
    assert seen["downloads"] == ["blob.csv", "fetched.css"] and "저장했습니다: fetched.css" in seen["toast"]
    assert "끊겼습니다" in seen["banner"] and "끊겼습니다" not in (seen["banner_gone"] or "")
    assert seen["server_note"] == "이 경로는 서버(analysis01)의 경로입니다."
    assert seen["zoom"] == [1.1, 1.0]
    assert (seen["geometry"]["width"], seen["geometry"]["height"]) == (1280, 860)
    keys = {(title, key) for title, key, action in seen["menu"] if action == "fire:"}
    assert {("새 창", "n"), ("창 닫기", "w"), ("새로 고침", "r"), ("인쇄", "p")} <= keys
    assert any(key == "q" and action == "fire:" for _, key, action in seen["menu"])
    assert seen["returned"]
