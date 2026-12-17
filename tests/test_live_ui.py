"""Settings of the live web lookup (design-live-web §3, §10): the per-source switch, consent, the check button."""
import sys
import types

import pytest

from askdb import sources, web, website
from askdb.config import Project
from test_web import client, post
from test_website import open_site, seams, server  # noqa: F401  (fixtures)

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


# --- 검색 주소, the budgets, 검색 시험 and the ceiling (design-live-web §14) ------------------------------

def test_search_address_and_budgets(app):
    got = patch(app, "cafe", {"search": "https://example.co.kr/cafeteria/find?q={q}", "live_pages": 60, "live_seconds": 300})
    assert got.status_code == 200
    saved = entry(app)
    assert saved["search"] == "https://example.co.kr/cafeteria/find?q={q}" and saved["live_pages"] == 60
    assert "live" not in saved  # options alone do not turn reading on
    for bad in ({"search": "https://evil.example/find?q={q}"}, {"search": "https://example.co.kr/other?q={q}"},
                {"search": "https://example.co.kr/cafeteria/find"}, {"live_pages": 101}, {"live_seconds": 5},
                {"live_mb": "10"}, {"live_requests": True}):
        assert patch(app, "cafe", bad).status_code == 400, bad
    assert patch(app, "docs", {"search": "x{q}"}).status_code == 400  # not a website
    assert patch(app, "cafe", {"search": None, "live_pages": None}).status_code == 200
    assert "search" not in entry(app) and "live_pages" not in entry(app) and entry(app)["live_seconds"] == 300


def test_search_check(app, open_site):
    open_site.pages = {"/docs/": "<p>start</p>",
                       "/docs/find?q=%EB%A9%94%EB%89%B4": '<a href="/docs/a">오늘 메뉴</a><a href="javascript:x()">x</a>'}
    config = app.project.load()
    config["sources"].append({"name": "site", "type": "site", "url": open_site.url("/docs/"), "dir": "s1",
                              "network": "private", "max_pages": 5})
    app.project.save(config)
    path = f"{BASE}/sources/site/search-check"
    got = post(app, path, {"search": open_site.url("/docs/find?q={q}"), "query": "메뉴"})
    assert got.status_code == 200, got.text
    assert got.json() == {"ok": True, "url": open_site.url("/docs/find?q=%EB%A9%94%EB%89%B4"), "query": "메뉴", "count": 1,
                          "results": [{"url": open_site.url("/docs/a"), "text": "오늘 메뉴"}]}
    assert "search" not in entry(app, "site")  # a test saves nothing
    assert post(app, path, {"search": open_site.url("/docs/find?q={q}"), "query": "메뉴"}).status_code == 429


def test_search_check_refuses_odd_words_and_addresses(app, open_site):
    config = app.project.load()
    config["sources"].append({"name": "site", "type": "site", "url": open_site.url("/docs/"), "dir": "s1", "network": "private"})
    app.project.save(config)
    path = f"{BASE}/sources/site/search-check"
    assert post(app, path, {"search": "https://evil.example/?q={q}", "query": "메뉴"}).status_code == 400
    got = post(app, path, {"search": open_site.url("/docs/find?q={q}"), "query": "deadbeefcafebabe1234"}).json()
    assert got["ok"] is False and "검색하지 않았습니다" in got["reason"] and open_site.requests == []


def test_the_ceiling_in_settings(app):
    shown = app.get("/api/settings/live").json()
    assert shown["ceiling"] == {"pages": None, "requests": None, "seconds": None, "mb": 100}  # 0.8.10: 제한 없음
    assert shown["defaults"] == {"pages": None, "requests": None, "seconds": None, "mb": 20}
    put = app.request("PUT", "/api/settings/live", json={"ceiling": {"pages": 30, "seconds": 200}},
                      headers={"Origin": "http://127.0.0.1:8765"})
    assert put.status_code == 200 and put.json()["ceiling"] == {"pages": 30, "requests": None, "seconds": 200, "mb": 100}
    bad = app.request("PUT", "/api/settings/live", json={"ceiling": {"pages": 0}}, headers={"Origin": "http://127.0.0.1:8765"})
    assert bad.status_code == 400
    from askdb import live

    assert live.ceiling()["pages"] == 30 and live.budget_of({"live_pages": 80}, live.ceiling())["pages"] == 30


def test_settings_say_whether_js_pages_can_be_read(app, monkeypatch):
    from askdb import webrender

    monkeypatch.setattr(webrender, "find", lambda fresh=False: None)
    render = app.get("/api/settings/live").json()["render"]
    assert render["available"] is False and render["page_seconds"] == 40
    assert "이 PC에서 Edge나 Chrome을 찾지 못해 자바스크립트로 그려진 페이지는 읽을 수 없습니다" in render["message"]
    monkeypatch.setattr(webrender, "find", lambda fresh=False: webrender.Browser("C:/x/msedge.exe", "Microsoft Edge", "140.0"))
    render = app.get("/api/settings/live").json()["render"]
    assert render["available"] is True and render["browser"].startswith("Microsoft Edge") and render["message"] is None
    text = (web.STATIC / "livesettings.js").read_text(encoding="utf-8")
    assert "자바스크립트로 그려진 페이지" in text and "live-render" in text
    assert "자바스크립트로 그려진 페이지: 브라우저로 열어 읽음" in (web.STATIC / "basis.js").read_text(encoding="utf-8")


def test_static_pieces_of_finding():
    text = {name: (web.STATIC / name).read_text(encoding="utf-8")
            for name in ("sources.js", "basis.js", "ask.js", "livesettings.js", "settings.js")}
    for needle in ("검색 주소", "{q}", "검색 시험", "/search-check", "live_pages", "120,000자"):
        assert needle in text["sources.js"], needle
    assert "사이트 검색" in text["basis.js"] and "찾는 페이지를 읽지 못했습니다" in text["basis.js"]
    assert "웹에서 찾는 중" in text["ask.js"] and "/api/settings/live" in text["livesettings.js"]
    assert "liveCard" in text["settings.js"]
    for body in text.values():
        assert "innerHTML" not in body
