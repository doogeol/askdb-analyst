"""설정 › 실시간 웹 › 브라우저: the start wait and browser choice (settings), the diagnosis routes, and the UI pieces.
webrender's own parts (start_seconds, installed, diagnose, last_check) are faked here: they have their own tests."""
import json

import pytest

from askdb import backends, web, webrender
from test_web import client, post

ORIGIN = {"Origin": "http://127.0.0.1:8765"}
RESULT = {"at": "2026-12-17T09:00:00", "ok": False, "browser": "Microsoft Edge 159.0",
          "steps": [{"key": "start", "title": "브라우저 시작", "ok": False, "detail": "시간 안에 열리지 않았습니다", "seconds": 30.0},
                    {"key": "page", "title": "쪽 읽기", "ok": None, "detail": "", "seconds": 0.0}],
          "advice": "대기 시간을 늘려 보세요.", "report": "askdb 브라우저 진단\n브라우저 시작: 실패",
          "alternatives": [{"choice": "chrome", "label": "Google Chrome 160", "ok": True}]}


class FakeBrowser:
    def __init__(self, choice, label):
        self.choice, self.label = choice, label


@pytest.fixture
def web_app(tmp_path, monkeypatch):
    stored = {"value": None}
    monkeypatch.setattr(webrender, "start_seconds", lambda: float(backends.load_settings()[0]["browser_start_seconds"] or 30), raising=False)
    monkeypatch.setattr(webrender, "START_DEFAULT", 30.0, raising=False)
    monkeypatch.setattr(webrender, "START_MIN", 5, raising=False)
    monkeypatch.setattr(webrender, "START_MAX", 120, raising=False)
    monkeypatch.setattr(webrender, "installed", lambda: [FakeBrowser("edge", "Microsoft Edge 159.0"),
                                                         FakeBrowser("chrome", "Google Chrome 160"),
                                                         FakeBrowser("", "Chromium 1")], raising=False)
    monkeypatch.setattr(webrender, "last_check", lambda: stored["value"], raising=False)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: None)

    class Busy(webrender.RenderError):
        pass

    monkeypatch.setattr(webrender, "Busy", Busy, raising=False)
    monkeypatch.setattr(webrender, "diagnose", lambda: stored.update(value=RESULT) or RESULT, raising=False)
    with client(tmp_path / "ws") as c:
        c.stored = stored
        yield c


def put(c, body):
    return c.request("PUT", "/api/settings/live", json=body, headers=ORIGIN)


# --- settings keys --------------------------------------------------------------------------------

def test_defaults_and_validation():
    assert backends.defaults()["browser_start_seconds"] is None and backends.defaults()["render_browser"] is None
    assert backends.check_browser_start(None) is None and backends.check_browser_start("") is None
    assert backends.check_browser_start(5) == 5 and backends.check_browser_start(120) == 120
    for bad in (4, 121, 30.0, "30", True, [], {}):
        with pytest.raises(ValueError, match="브라우저 시작 대기 시간은 5~120초이거나 기본값"):
            backends.check_browser_start(bad)
    assert backends.check_render_browser(None) is None and backends.check_render_browser("chrome") == "chrome"
    for bad in ("firefox", "Edge", 1, True):
        with pytest.raises(ValueError):
            backends.check_render_browser(bad)


def test_update_load_and_default_is_not_written():
    path = backends.settings_path()
    backends.update_settings({"browser_start_seconds": 45, "render_browser": "chrome"})
    settings = backends.load_settings()[0]
    assert settings["browser_start_seconds"] == 45 and settings["render_browser"] == "chrome"
    assert json.loads(path.read_text(encoding="utf-8"))["browser_start_seconds"] == 45
    backends.update_settings({"browser_start_seconds": 60})  # only the given key changes
    assert backends.load_settings()[0]["render_browser"] == "chrome"
    backends.update_settings({"browser_start_seconds": None, "render_browser": None})
    written = json.loads(path.read_text(encoding="utf-8"))
    assert "browser_start_seconds" not in written and "render_browser" not in written
    with pytest.raises(ValueError):
        backends.update_settings({"browser_start_seconds": 3})
    with pytest.raises(ValueError):
        backends.update_settings({"render_browser": "opera"})
    assert backends.load_settings()[0]["browser_start_seconds"] is None


def test_damaged_values_load_as_the_default():
    path = backends.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 2, "browser_start_seconds": 9999, "render_browser": "netscape"}), encoding="utf-8")
    settings, error = backends.load_settings()
    assert error is None and settings["browser_start_seconds"] is None and settings["render_browser"] is None


# --- HTTP ----------------------------------------------------------------------------------------

def test_get_shape(web_app):
    render = web_app.get("/api/settings/live").json()["render"]
    assert render["start_seconds"] == 30 and render["start_default"] == 30 and (render["start_min"], render["start_max"]) == (5, 120)
    assert render["start_set"] is None and render["choice"] is None and render["last_check"] is None
    assert render["installed"] == [{"choice": "edge", "label": "Microsoft Edge 159.0"}, {"choice": "chrome", "label": "Google Chrome 160"}]
    web_app.stored["value"] = RESULT
    assert web_app.get("/api/settings/live").json()["render"]["last_check"]["advice"] == RESULT["advice"]


def test_put_each_key(web_app):
    got = put(web_app, {"start_seconds": 50})
    assert got.status_code == 200 and got.json()["render"]["start_set"] == 50 and got.json()["render"]["start_seconds"] == 50
    got = put(web_app, {"browser": "chrome"})
    render = got.json()["render"]
    assert render["choice"] == "chrome" and render["start_set"] == 50  # the other key stays
    assert got.json()["ceiling"]["pages"] is None  # the unlimited default is retained
    got = put(web_app, {"ceiling": {"pages": 30}, "start_seconds": None, "browser": None})
    assert got.json()["ceiling"]["pages"] == 30 and got.json()["render"]["start_set"] is None and got.json()["render"]["choice"] is None


def test_put_errors(web_app):
    for body, word in (({"start_seconds": 4}, "5~120초"), ({"start_seconds": "x"}, "5~120초"), ({"browser": "firefox"}, "edge, chrome"),
                       ({"ceiling": {"pages": 0}}, "쪽수"), ({}, "바꿀 항목")):
        got = put(web_app, body)
        assert got.status_code == 400 and word in got.json()["error"], body
    assert web_app.get("/api/settings/live").json()["render"]["start_set"] is None


def test_post_runs_the_diagnosis_and_get_returns_the_last(web_app):
    path = "/api/settings/live/browser-check"
    assert web_app.get(path).json() == {"none": True}
    got = post(web_app, path)
    assert got.status_code == 200 and got.json() == RESULT
    assert web_app.get(path).json() == RESULT


def test_post_while_one_runs_is_409(web_app, monkeypatch):
    def busy():
        raise webrender.Busy("진단이 이미 실행 중입니다.")

    monkeypatch.setattr(webrender, "diagnose", busy, raising=False)
    got = post(web_app, "/api/settings/live/browser-check")
    assert got.status_code == 409 and "이미 실행 중" in got.json()["error"]


def test_the_diagnosis_is_for_this_pc_only():
    assert "/api/settings/live/browser-check" in web.FROM_HERE_ONLY


# --- the pieces of the page ------------------------------------------------------------------------

def test_static_pieces():
    live = (web.STATIC / "livesettings.js").read_text(encoding="utf-8")
    for needle in ("browser-check", "browser-check-copy", "브라우저 시작을 기다리는 시간(초)", "사용할 브라우저", "진단 중… 최대 2분",
                   "마지막 진단", "통과", "실패", "건너뜀", "start_seconds", "로 읽기"):
        assert needle in live, needle
    ui = (web.STATIC / "ui.js").read_text(encoding="utf-8")
    assert "설정 › 실시간 웹 › 브라우저 진단" in ui and "진단 실행" in ui
    assert "openBrowserCheck" in (web.STATIC / "settings.js").read_text(encoding="utf-8")
    for name in ("basis.js", "sources.js"):
        assert "withDiagnosis" in (web.STATIC / name).read_text(encoding="utf-8")
    for name in ("livesettings.js", "ui.js", "settings.js"):
        assert "innerHTML" not in (web.STATIC / name).read_text(encoding="utf-8")
