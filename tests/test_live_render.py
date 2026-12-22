"""Live reading of JavaScript-drawn pages (live.py + webrender.py together).

The site is a local test server serving pages whose HTML has no text (an app root and a script). Most tests use
a fake renderer, so they run everywhere; one test draws the page with the Edge/Chrome found on this PC and is
skipped cleanly without one. Nothing resolves a real name or leaves 127.0.0.1.
"""
import json

import pytest

from askdb import backends, live, webrender, website
from askdb.config import Project
from test_website import open_site, page, seams, server  # noqa: F401  (fixtures)

AGREED = "2026-12-16T10:00:00"
BODY = "사내 규정 본문입니다. 출장비는 하루 12만 원까지 정산한다. " * 20
SHELL = page('<div id="root"></div><script src="/app.js"></script>', title="앱")
NEXT = page('<div id="__next"></div><script id="__NEXT_DATA__" type="application/json">{"props":{}}</script>'
            '<noscript>You need to enable JavaScript to run this app.</noscript>', title="넥스트")
APP = """setTimeout(async () => {
  const data = await (await fetch('/api/data')).json();
  document.getElementById('root').innerHTML = '<h1>' + data.title + '</h1><p>' + data.body + '</p>'
    + '<a href="/docs/two">둘째</a>';
}, 200);"""


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(website, "TIMEOUT", 2)
    monkeypatch.setattr(live, "REQUEST_TIME", 2)


def register(root, site, render=True, path="/docs/", **options):
    project = Project(root)
    project.init()
    entry = {"name": "앱", "type": "site", "url": site.url(path), "dir": "app", "network": "private",
             "max_pages": 30, "live": True, "live_agreed": AGREED, **options}
    if render:
        entry["render"] = {"mode": "auto", "hosts": [], "wait": 2000, "agreed": AGREED}
    project.save({"sources": [entry]})
    return project


class FakeRenderer:
    """Stands in for webrender.render: records the calls and returns a drawn DOM."""

    def __init__(self, html=None, requests=3):
        self.calls, self.html, self.requests = [], html, requests

    def __call__(self, url, network, hosts=(), wait_ms=0, *, fragment="", browser=None, progress=None, seconds=None):
        self.calls.append({"url": url, "network": network, "seconds": seconds})
        html = self.html or page(f'<div id="root"><h1>그려진 규정</h1><p>{BODY}</p><a href="/docs/two">둘째</a></div>'
                                 '<script src="/app.js"></script>', title="그려진 규정")
        return webrender.Rendered(html, url, "Fake Edge 140", requests=self.requests)


@pytest.fixture
def fake(monkeypatch):
    renderer = FakeRenderer()
    monkeypatch.setattr(webrender, "render", renderer)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: webrender.Browser("/x/msedge.exe", "Microsoft Edge"))
    return renderer


@pytest.fixture
def spa(open_site):
    open_site.pages = {"/robots.txt": "User-agent: *\nDisallow: /docs/private/\n", "/docs/": SHELL,
                       "/docs/two": page("<p>" + "둘째 쪽 본문. " * 40 + "</p>", title="둘째"),
                       "/docs/next": NEXT, "/docs/private/x": SHELL,
                       "/app.js": (200, {"Content-Type": "text/javascript"}, APP),
                       "/api/data": (200, {"Content-Type": "application/json"},
                                     json.dumps({"title": "그려진 규정", "body": BODY}))}
    return open_site


# --- detection --------------------------------------------------------------------------------

@pytest.mark.parametrize("html, drawn", [
    (SHELL, True), (NEXT, True),
    (page('<div id="app"></div>'), True),  # a mount point without a script tag
    (page("<noscript>이 사이트는 자바스크립트를 켜야 합니다</noscript><div></div>"), True),
    (page("<p>" + "본문 " * 400 + "</p>" + '<div id="root"></div><script></script>'), False),  # server-drawn app
    (page("<p>짧은 정적 페이지</p>"), False),
])
def test_script_drawn_pages_are_detected(html, drawn):
    assert website.js_drawn(website.extract(html, "https://site.test/")) is drawn


# --- the smart tools fall back to the browser ---------------------------------------------------

def test_read_web_draws_a_js_only_page_and_says_so(spa, fake, tmp_path):
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    got = r.read(spa.url("/docs/"), query="출장비")
    assert "출장비는 하루 12만 원" in got["text"] and got["rendered"] is True
    assert got["read_by"] == webrender.DRAWN == "자바스크립트로 그려진 페이지: 브라우저로 열어 읽음"
    assert spa.url("/docs/two") in got["links"]
    assert len(fake.calls) == 1 and fake.calls[0]["seconds"] <= r.seconds
    site = r.sites["앱"]
    assert site.requests == 1 + 1 + 1 + (3 - 1)  # robots, the HTML, the drawing, the page's other requests
    events = r.take_events()
    page_events = [e for e in events if e.get("kind") == "page" and e["state"] == "ok"]
    assert page_events and page_events[-1]["rendered"] is True
    lines = backends.web_lines(events)
    assert any(line.get("rendered") for line in lines)
    assert backends.web_summary(events)["rendered"] == 1


def test_a_page_with_text_is_never_drawn(spa, fake, tmp_path):
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    got = r.read(spa.url("/docs/"), query="출장비")  # drawn, offers /docs/two
    fake.calls.clear()
    got = r.read(spa.url("/docs/two"))
    assert fake.calls == [] and "rendered" not in got


def test_next_shell_with_noscript_is_drawn(spa, fake, tmp_path):
    r = live.Reader(register(tmp_path / "p", spa, path="/docs/next"), ["앱"])
    assert r.read(spa.url("/docs/next"))["rendered"] is True


def test_without_consent_the_page_is_refused_with_what_to_do(spa, fake, tmp_path):
    r = live.Reader(register(tmp_path / "p", spa, render=False), ["앱"])
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/"))
    assert website.JS_ONLY in caught.value.reason and "Edge/Chrome" in caught.value.reason
    assert fake.calls == []


def test_without_a_browser_the_korean_message_is_given(spa, fake, tmp_path, monkeypatch):
    monkeypatch.setattr(webrender, "find", lambda fresh=False: None)
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/"))
    assert "이 PC에서 Edge나 Chrome을 찾지 못해 자바스크립트로 그려진 페이지는 읽을 수 없습니다" in caught.value.reason
    assert fake.calls == []


def test_robots_still_decides_before_drawing(spa, fake, tmp_path):
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    r._offer([spa.url("/docs/private/x")])
    with pytest.raises(live.Refused):
        r.read(spa.url("/docs/private/x"))
    assert fake.calls == [] and "/docs/private/x" not in spa.requests


def test_the_drawing_shares_the_request_budget(spa, fake, tmp_path):
    fake.requests = 50
    r = live.Reader(register(tmp_path / "p", spa, live_requests=5), ["앱"])
    r.read(spa.url("/docs/"))  # robots + HTML + drawing, then the page's own 49 requests are counted
    assert r.sites["앱"].requests >= 5
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/two"))
    assert "요청 수(5)" in caught.value.reason


def test_no_drawing_when_the_question_time_is_used_up(spa, fake, tmp_path, monkeypatch):
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    clock = [1000.0]
    monkeypatch.setattr(live.time, "monotonic", lambda: clock[0])
    r.seconds = 60  # a time budget the source set (none by default since 0.8.10)
    r.started = clock[0] - r.seconds + 1  # one second left
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/"))
    assert "시간" in caught.value.reason and fake.calls == []


def test_read_many_marks_the_drawn_page(spa, fake, tmp_path):
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    r._offer([spa.url("/docs/two")])
    got = r.read_many([spa.url("/docs/"), spa.url("/docs/two")], query="출장비")
    states = {p["url"]: p for p in got["pages"]}
    assert states[spa.url("/docs/")]["rendered"] is True and "rendered" not in states[spa.url("/docs/two")]
    assert webrender.DRAWN in got["text"] and len(fake.calls) == 1


def test_site_search_results_drawn_by_script_are_read(spa, fake, tmp_path):
    spa.pages["/docs/search?q=%EC%B6%9C%EC%9E%A5"] = SHELL
    fake.html = page('<div id="root"><h1>검색 결과</h1><a href="/docs/two">출장 규정</a></div>', title="검색")
    r = live.Reader(register(tmp_path / "p", spa, search=spa.url("/docs/search?q={q}")), ["앱"])
    got = r.site_search("출장")
    assert got["results"] == [spa.url("/docs/two")]
    event = [e for e in r.take_events() if e.get("kind") == "search"][-1]
    assert event["rendered"] is True


def test_a_drawn_page_without_text_says_why(spa, fake, tmp_path):
    fake.html = SHELL
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/"))
    assert "브라우저로 열었지만 본문이 없습니다" in caught.value.reason


# --- the browser side: read only, Windows search order --------------------------------------------

class Channel:
    def __init__(self):
        self.sent = []

    def send(self, method, params=None, session=None):
        self.sent.append((method, params))
        return len(self.sent)


def test_the_browser_session_refuses_every_write(monkeypatch):
    monkeypatch.setattr(website, "addresses", lambda host, port, network, proxied=False: ["127.0.0.1"])
    monkeypatch.setattr(website, "proxy_for", lambda *a: None)
    plan = webrender.plan("https://github.com/x/y", "public", cdns=())
    session = webrender.Session(Channel(), plan, 0, "")
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        session.on_Fetch_requestPaused({"requestId": method, "request": {"url": "https://github.com/x/y", "method": method},
                                        "resourceType": "XHR"}, None)
    session.on_Fetch_requestPaused({"requestId": "g", "request": {"url": "https://github.com/x/y", "method": "GET"},
                                    "resourceType": "XHR"}, None)
    session.on_Fetch_requestPaused({"requestId": "o", "request": {"url": "http://10.0.0.1/", "method": "GET"},
                                    "resourceType": "XHR"}, None)
    answers = {params["requestId"]: method for method, params in session.ch.sent}
    assert all(answers[m] == "Fetch.failRequest" for m in ("POST", "PUT", "DELETE", "PATCH"))
    assert answers["g"] == "Fetch.continueRequest" and answers["o"] == "Fetch.failRequest"
    assert session.refused_writes == 4 and "10.0.0.1" in session.blocked


def test_the_dump_fallback_is_not_used_silently(monkeypatch):
    monkeypatch.setattr(webrender, "plan", lambda *a, **k: webrender.Plan(("http", "site.test", 80)))
    monkeypatch.setattr(webrender, "_cdp", lambda *a: (_ for _ in ()).throw(webrender._Fallback([], {})))
    monkeypatch.setattr(webrender, "_dump", lambda *a: pytest.fail("dump used"))
    monkeypatch.setattr(webrender, "_SWEPT", [True])
    monkeypatch.setattr(webrender, "_RECENT", {})
    monkeypatch.delenv("ASKDB_RENDER_TRANSPORT", raising=False)
    with pytest.raises(webrender.RenderError, match="화면 없이 열어 제어하지 못해"):
        webrender.render("http://site.test/", "private", browser=webrender.Browser("/x/chrome", "Chrome"))


def test_windows_looks_for_edge_in_program_files_before_chrome(monkeypatch):
    monkeypatch.setattr(webrender.osdep, "WINDOWS", True)
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setattr(webrender.osdep, "registry_values",
                        lambda hive, key, name: [r"C:\Program Files\Google\Chrome\Application\chrome.exe"]
                        if "chrome.exe" in key else [], raising=False)
    monkeypatch.setattr(webrender.osdep, "which", lambda name: None)
    monkeypatch.setattr(webrender.os.path, "isabs", lambda p: p[1:3] == ":\\" or p.startswith("/"))
    found = webrender.candidates()
    first_chrome = next(i for i, p in enumerate(found) if p.endswith("chrome.exe"))
    edges = [i for i, p in enumerate(found) if p.endswith("msedge.exe")]
    assert edges and max(edges) < first_chrome
    assert found[0].replace("/", "\\").endswith(r"Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


def test_the_page_limit_is_forty_seconds():
    assert webrender.PAGE_TIME == 40.0


# --- a real browser, when this PC has one -------------------------------------------------------

@pytest.mark.usefixtures("drivable_browser")  # skipped without one, or with one this machine cannot drive
def test_a_real_browser_reads_the_js_only_page(spa, tmp_path, monkeypatch):
    monkeypatch.setattr(webrender, "_SWEPT", [True])
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    got = r.read(spa.url("/docs/"), query="출장비")
    assert got["rendered"] is True and "출장비는 하루 12만 원" in got["text"]
    assert "/api/data" in spa.requests  # the page's own request went through the browser


def test_a_failed_drawing_is_still_charged_and_capped_by_what_is_left(spa, tmp_path, monkeypatch):
    seen = []

    def failing(url, network, hosts=(), wait_ms=0, *, fragment="", browser=None, progress=None, seconds=None):
        meter = webrender.METER.get()
        seen.append(meter["requests"])
        meter["used"], meter["bytes"] = 7, 5000
        raise webrender.RenderError("시간 초과: 페이지의 스크립트가 제한 시간 안에 끝나지 않습니다")

    monkeypatch.setattr(webrender, "render", failing)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: webrender.Browser("/x/msedge.exe", "Microsoft Edge"))
    r = live.Reader(register(tmp_path / "p", spa, live_requests=12), ["앱"])
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/"))
    assert "시간 초과" in caught.value.reason
    assert seen == [12 - 3 + 1]  # robots, HTML and the drawing's slot used; the page itself is that slot
    site = r.sites["앱"]
    assert site.requests == 3 + 6 and site.bytes >= 5000


def test_the_session_stops_at_the_requests_left(monkeypatch):
    monkeypatch.setattr(website, "addresses", lambda host, port, network, proxied=False: ["127.0.0.1"])
    monkeypatch.setattr(website, "proxy_for", lambda *a: None)
    plan = webrender.plan("https://site.test/", "private", cdns=())
    meter = {"requests": 2, "used": 0, "bytes": 0}
    token = webrender.METER.set(meter)
    try:
        session = webrender.Session(Channel(), plan, 0, "")
    finally:
        webrender.METER.reset(token)
    for n in range(4):
        session.on_Fetch_requestPaused({"requestId": n, "request": {"url": f"https://site.test/{n}", "method": "GET"},
                                        "resourceType": "XHR"}, None)
    answers = [method for method, _ in session.ch.sent]
    assert answers == ["Fetch.continueRequest"] * 2 + ["Fetch.failRequest"] * 2 and meter["used"] == 4


def test_a_noindex_page_is_not_drawn(spa, fake, tmp_path):
    spa.pages["/docs/"] = page('<div id="root"></div><script src="/app.js"></script>', title="앱",
                               head='<meta name="robots" content="noindex">')
    r = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused) as caught:
        r.read(spa.url("/docs/"))
    assert "noindex" in caught.value.reason and fake.calls == []


def test_wildcard_hosts_are_not_used_for_a_public_source(monkeypatch):
    monkeypatch.setattr(website, "addresses", lambda host, port, network, proxied=False: ["93.184.216.34"])
    monkeypatch.setattr(website, "proxy_for", lambda *a: None)
    plan = webrender.plan("https://site.test/", "public", extra=["*.api.test"], cdns=())
    assert plan.wildcards == [] and not plan.permits("https://x.api.test/") and plan.notes
    plan = webrender.plan("https://site.test/", "private", extra=["*.api.test"], cdns=())
    assert plan.permits("https://x.api.test/")


def _retry_in_short_temp(tmp_path, monkeypatch, browser):
    """The first start times out. A Korean TEMP path triggers a clean profile retry."""
    import tempfile

    temp = tmp_path / "사용자 임시 폴더"
    temp.mkdir()
    (tmp_path / "ProgramData").mkdir()
    short = tmp_path / "ProgramData" / "askdb" / "tmp"
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(webrender, "_short_root", lambda: short)
    monkeypatch.setattr(webrender, "_SWEPT", [True])
    monkeypatch.setattr(webrender, "_kill_leftovers", lambda: 0)
    monkeypatch.setattr(webrender, "_GOOD", {})
    monkeypatch.setattr(webrender, "_RECENT", {})
    monkeypatch.setattr(webrender, "find", lambda fresh=False: browser)
    original = webrender._try
    variants = []

    def retry(browser, plan, transport, variant, *args):
        variants.append(variant)
        if variant == "base":
            return webrender.Attempt(variant, kind="timeout"), None, None, None
        return original(browser, plan, transport, variant, *args)

    monkeypatch.setattr(webrender, "_try", retry)
    return temp, short, variants


@pytest.mark.usefixtures("drivable_browser")
def test_live_check_retries_with_a_real_browser_when_short_folder_is_missing(spa, tmp_path, monkeypatch):
    from test_web import client, post

    project = register(tmp_path / "ws" / "shop", spa)
    webrender.close_idle()
    _, short, variants = _retry_in_short_temp(tmp_path, monkeypatch, webrender.find())
    assert not short.exists()
    try:
        with client(project.root.parent) as c:
            result = post(c, "/api/projects/shop/sources/앱/live-check")
        assert result.status_code == 200 and result.json()["ok"], result.text
        assert result.json()["chars"] > 0 and "/api/data" in spa.requests
        assert variants == ["base", "fresh"]
    finally:
        webrender.close_idle()
    assert short.is_dir() and not list(short.glob(webrender.PREFIX + "*"))


@pytest.mark.parametrize("failure", ["missing", "blocked", "unwritable"])
def test_live_check_handles_a_profile_directory_failure(spa, tmp_path, monkeypatch, failure):
    from test_web import client, post
    import tempfile

    project = register(tmp_path / "ws" / "shop", spa)
    browser = webrender.Browser(str(tmp_path / "missing.exe"), "Microsoft Edge")
    temp, short, variants = _retry_in_short_temp(tmp_path, monkeypatch, browser)
    monkeypatch.setattr(webrender, "policies", lambda browser: {})
    monkeypatch.setattr(webrender, "installed", lambda: [])
    monkeypatch.setattr(webrender, "_transport", lambda: "port")
    if failure == "blocked":
        short.parent.mkdir(parents=True)
        short.write_text("not a directory", encoding="utf-8")
    original = tempfile.mkdtemp
    profiles = []

    def observed(*args, **kwargs):
        if kwargs.get("prefix") == webrender.PREFIX:
            if failure == "unwritable":
                raise PermissionError(13, "access denied", str(temp))
            path = original(*args, **kwargs)
            profiles.append(path)
            return path
        return original(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkdtemp", observed)
    with client(project.root.parent) as c:
        result = post(c, "/api/projects/shop/sources/앱/live-check")
    assert result.status_code == 200 and not result.json()["ok"], result.text
    assert variants == ["base", "fresh"]
    reason = result.json()["reason"]
    assert str(tmp_path) not in reason and "내부 오류" not in reason
    if failure == "unwritable":
        assert "임시 폴더" in reason and "권한" in reason
    else:
        from pathlib import Path
        assert len(profiles) == 1 and not Path(profiles[0]).exists()
        assert Path(profiles[0]).parent == (short if failure == "missing" else temp)


def test_live_check_closes_stderr_before_cleaning_a_failed_start(tmp_path, monkeypatch):
    """Windows locks the browser's stderr file until the parent's handle has closed."""
    profile = tmp_path / "profile"
    profile.mkdir()
    stream, closed = [], []
    remove = webrender.osdep.rmtree

    def failed(args, **options):
        stream.append(options["stderr"])
        raise FileNotFoundError

    def observed(path, **options):
        closed.append(stream[0].closed)
        return remove(path, **options)

    monkeypatch.setattr(webrender, "_new_profile", lambda root: profile)
    monkeypatch.setattr(webrender.subprocess, "Popen", failed)
    monkeypatch.setattr(webrender.osdep, "rmtree", observed)
    with pytest.raises(webrender.RenderError):
        webrender.Run(webrender.Browser("missing.exe", "Microsoft Edge"), [], "port")
    assert closed == [True] and not profile.exists()
