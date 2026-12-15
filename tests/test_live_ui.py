"""Settings of the live web lookup (design-live-web §3, §10): the per-source switch, consent, the check button."""
import sys
import types

import pytest

from askdb import sources, web, website
from askdb.config import Project
from test_web import client, post

BASE = "/api/projects/shop"
SITE = {"name": "cafe", "type": "site", "url": "https://example.co.kr/cafeteria/", "dir": "cafe_1",
        "network": "public", "max_pages": 20}


@pytest.fixture
def app(tmp_path):
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
        project = Project(tmp_path / "ws" / "shop")
        folder = tmp_path / "docs"
        folder.mkdir()
        project.save({"sources": [dict(SITE), {"name": "docs", "type": "folder", "path": str(folder)},
                                  {"name": "code", "type": "site", "url": "https://github.com/a/b", "dir": "g"}]})
        c.project = project
        yield c


def entry(c, name="cafe"):
    return next(s for s in c.project.load()["sources"] if s["name"] == name)


def patch(c, name, data):
    return c.request("PATCH", f"{BASE}/sources/{name}", json=data, headers={"Origin": "http://127.0.0.1:8765"})


def test_turn_on_needs_agreement(app):
    for body in ({"live": True}, {"live": True, "agreed": False}):
        got = patch(app, "cafe", body)
        assert got.status_code == 400 and "동의" in got.json()["error"]
    assert "live" not in entry(app) and "live_agreed" not in entry(app)
    assert patch(app, "cafe", {"live": True, "agreed": "yes"}).status_code == 400  # not a boolean
    assert patch(app, "cafe", {"agreed": True}).status_code == 400  # live is required


def test_turn_on_and_off(app):
    got = patch(app, "cafe", {"live": True, "agreed": True})
    assert got.status_code == 200 and got.json()["source"]["live"] is True
    saved = entry(app)
    assert saved["live"] is True and saved["live_agreed"][:2] == "20" and "T" in saved["live_agreed"]
    first = saved["live_agreed"]
    assert patch(app, "cafe", {"live": True, "agreed": True}).status_code == 200
    assert entry(app)["live_agreed"] == first  # asking again keeps the time of the consent
    listed = {s["name"]: s for s in app.get(BASE).json()["sources"]}
    assert listed["cafe"]["live"] is True and listed["cafe"]["live_agreed"] == first
    assert patch(app, "cafe", {"live": False}).status_code == 200  # off needs no consent
    assert "live" not in entry(app) and "live_agreed" not in entry(app)
    assert entry(app)["max_pages"] == 20 and entry(app)["url"] == SITE["url"]


def test_only_a_website_may_be_live(app):
    for name in ("docs", "code"):  # a folder, and a code host
        got = patch(app, name, {"live": True, "agreed": True})
        assert got.status_code == 400 and "웹사이트" in got.json()["error"], name
        assert "live" not in entry(app, name)
    assert patch(app, "nope", {"live": False}).status_code == 404
    with pytest.raises(SystemExit):
        sources.add(app.project, "https://github.com/a/b", live=True, agreed=True, verify=False)


def test_hand_edited_live_without_consent_is_off(app):
    config = app.project.load()
    config["sources"][0]["live"] = True
    app.project.save(config)
    assert not sources.live_agreed(entry(app))
    assert app.post(f"{BASE}/sources/cafe/live-check", json={}, headers={"Origin": "http://127.0.0.1:8765"}).status_code == 409


def test_add_site_with_live(app, tmp_path, monkeypatch):
    monkeypatch.setattr(website, "probe", lambda host, port, scheme: "public")
    body = {"type": "site", "target": "https://example.co.kr/menu/", "verify": False, "name": "menu", "max_pages": 1}
    got = post(app, f"{BASE}/sources", {**body, "live": True})
    assert got.status_code == 400 and "동의" in got.json()["error"]
    got = post(app, f"{BASE}/sources", {**body, "live": True, "agreed": True})
    assert got.status_code == 201, got.text
    assert got.json()["source"]["live"] is True and got.json()["source"]["live_agreed"]
    folder = tmp_path / "x"
    folder.mkdir()
    got = post(app, f"{BASE}/sources", {"type": "folder", "target": str(folder), "live": True, "agreed": True})
    assert got.status_code == 400 and "웹사이트" in got.json()["error"]
    plain = post(app, f"{BASE}/sources", {**body, "name": "plain"})
    assert plain.status_code == 201 and "live" not in plain.json()["source"]


def fake_live(monkeypatch, outcome):
    module = types.ModuleType("askdb.live")

    class Refused(Exception):
        def __init__(self, reason, event=None):
            super().__init__(reason)
            self.reason, self.event = reason, event or {}

    class Reader:
        calls = []

        def __init__(self, project, names):
            Reader.calls.append(names)

        def read(self, url, start=0):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    module.Refused, module.Reader = Refused, Reader
    try:  # the real engine exists once piece A is merged: replace its parts, not the module
        from askdb import live as real
        monkeypatch.setattr(real, "Refused", Refused, raising=False)
        monkeypatch.setattr(real, "Reader", Reader, raising=False)
        return real
    except ImportError:
        monkeypatch.setitem(sys.modules, "askdb.live", module)
        return module


def test_live_check(app, monkeypatch):
    patch(app, "cafe", {"live": True, "agreed": True})
    module = fake_live(monkeypatch, {"title": "주간 식단", "total": 4812, "text": "SECRET BODY"})
    path = f"{BASE}/sources/cafe/live-check"
    got = post(app, path)
    assert got.status_code == 200 and got.json() == {"ok": True, "title": "주간 식단", "chars": 4812}
    assert "SECRET" not in got.text and module.Reader.calls == [["cafe"]]
    assert post(app, path).status_code == 429  # once in 60 seconds


def test_live_check_reason(app, monkeypatch):
    patch(app, "cafe", {"live": True, "agreed": True})
    module = fake_live(monkeypatch, None)
    monkeypatch.setattr(module.Reader, "read", lambda self, url, start=0: (_ for _ in ()).throw(
        module.Refused("사이트가 막았습니다 (HTTP 403)\n둘째 줄")))
    got = post(app, f"{BASE}/sources/cafe/live-check")
    assert got.json() == {"ok": False, "reason": "사이트가 막았습니다 (HTTP 403) 둘째 줄"}


def test_static_pieces():
    text = {name: (web.STATIC / name).read_text(encoding="utf-8")
            for name in ("sources.js", "basis.js", "ask.js", "sources.css")}
    sources_js = text["sources.js"]
    for needle in ("실시간으로 읽기", "위 내용을 확인했습니다", "지금 읽어 보기", "role", '"PATCH"', "/live-check",
                   "내부 사이트입니다", "읽은 내용은 저장하지 않습니다"):
        assert needle in sources_js, needle
    assert "switchControl" in sources_js and "agreed: true" in sources_js
    assert '"실시간"' in text["basis.js"] and "읽지 못함" in text["basis.js"] and "모아 둔 자료 기준" in text["basis.js"]
    assert "livePages" in text["ask.js"]
    for name, body in text.items():
        for banned in ("innerHTML", "Claude", "OpenAI", "Anthropic", "GPT", "Codex", "Gemini"):
            if name != "ask.js":
                assert banned not in body, (name, banned)
