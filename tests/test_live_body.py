"""Live reads of short and late browser content, served entirely on loopback."""
import pytest

from askdb import live, webrender, website
from test_live_render import fake, register, spa  # noqa: F401
from test_website import open_site, page, seams, server  # noqa: F401


@pytest.mark.parametrize("body", [
    '<header>도서관</header><main>오늘은 오후 6시에 닫습니다.</main>',
    '<form><p>오늘은 오후 6시에 닫습니다.</p></form>',
    '<form>로그인<input type="password"></form><article>오늘은 오후 6시에 닫습니다.</article>',
])
def test_live_check_short_answer_is_content(spa, tmp_path, fake, body):
    fake.html = page(body + "<script></script>")
    reader = live.Reader(register(tmp_path / "p", spa), ["앱"])
    result = reader.read(spa.url("/docs/"))
    assert "오후 6시" in result["text"] and result["rendered"]


@pytest.mark.parametrize("body, hint", [
    ('<header>사내 공지</header><main>불러오는 중…</main>', "기다리는"),
    ('<h1>공지</h1><div id="app">Loading...</div>', "기다리는"),
    ('<main>잠시만 기다려주세요<span>...</span></main>', "기다리는"),
    ('<main>\u200b</main>', "기다리는"),
    ('<div id="root"></div>', "기다리는"),
    ('<iframe id="mainFrame" src="/docs/post"></iframe>', "본문이 있는 페이지"),
    ('<form>로그인<input type="password"><a href="/help">도움말</a></form>', "로그인"),
    ('<main>로그인이 필요합니다.</main>', "로그인"),
])
def test_live_check_shell_is_not_an_article(spa, tmp_path, fake, body, hint):
    fake.html = page(body + "<script></script>")
    reader = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused) as caught:
        reader.read(spa.url("/docs/"))
    assert hint in caught.value.reason
    assert ("로그인" in caught.value.reason) == (hint == "로그인")
    assert "/docs/post" not in spa.requests


def test_live_check_drawn_noindex_precedes_body_hints(spa, tmp_path, fake):
    fake.html = page('<form>로그인<input type="password"></form>', head='<meta name="robots" content="noindex">')
    reader = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused, match="noindex"):
        reader.read(spa.url("/docs/"))


def test_live_check_plain_frame_is_not_fetched(spa, tmp_path, fake):
    spa.pages["/docs/"] = page('<iframe id="mainFrame" src="/docs/post"></iframe>')
    reader = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused, match="본문이 있는 페이지"):
        reader.read(spa.url("/docs/"))
    assert "/docs/post" not in spa.requests and not fake.calls


def test_live_check_same_short_page_is_usable_for_registration_and_sync(spa, fake):
    fake.html = page('<main>5월 1일 휴무</main><script></script>')
    source = {"render": {"agreed": "2026-12-21", "mode": "auto"}}
    url = spa.url("/docs/")
    assert website.check(url, "private", source) == url
    doc, _ = webrender.draw(source, url, "private")
    assert doc.has_script and not website.js_drawn(doc)


def test_live_check_blocked_requests_do_not_imply_login(spa, tmp_path, fake, monkeypatch):
    def blocked(url, *args, **kwargs):
        return webrender.Rendered(page('<div id="root"></div><script></script>'), url, "Chrome",
                                  blocked=["third-party.example.test"])

    monkeypatch.setattr(webrender, "render", blocked)
    reader = live.Reader(register(tmp_path / "p", spa), ["앱"])
    with pytest.raises(live.Refused) as caught:
        reader.read(spa.url("/docs/"))
    assert "호스트" in caught.value.reason and "로그인" not in caught.value.reason
    assert "third-party.example.test" not in caught.value.reason


def test_live_check_fragment_applies_only_to_the_registered_start(spa, tmp_path, fake, monkeypatch):
    fragments = []

    def logged(*args, **kwargs):
        fragments.append(kwargs.get("fragment"))
        return fake(*args, **kwargs)

    monkeypatch.setattr(webrender, "render", logged)
    spa.pages["/docs/two"] = spa.pages["/docs/"]
    reader = live.Reader(register(tmp_path / "p", spa, fragment="#!/guide"), ["앱"])
    reader.read(spa.url("/docs/"))
    reader.read(spa.url("/docs/two"))
    assert fragments == ["#!/guide", ""]


@pytest.mark.parametrize("choice", ["edge", "chrome"] if webrender.osdep.WINDOWS else ["default"])
def test_live_check_real_browser_waits_for_a_delayed_short_article(spa, tmp_path, choice, monkeypatch, request):
    from test_web import client, post

    if choice == "default":
        request.getfixturevalue("drivable_browser")
    else:
        browser = next((b for b in webrender.installed() if b.choice == choice), None)
        if not browser or webrender._restricted(webrender.policies(browser)):
            pytest.skip(f"Needs an unmanaged {choice} installation")
        monkeypatch.setenv(webrender.ENV, browser.path)
        monkeypatch.setattr(webrender, "_FOUND", [])
        monkeypatch.setattr(webrender, "_RECENT", {})
        assert webrender.find().choice == choice

    spa.pages["/docs/"] = page("""<header>공공 도서관</header><main id="app">불러오는 중…</main>
    <script>
      if (location.hash === '#/hours') setTimeout(async () => {
        const reply = await fetch('/api/hours');
        document.getElementById('app').textContent = await reply.text();
      }, 1150);
    </script>""")
    spa.pages["/api/hours"] = (200, {"Content-Type": "text/plain; charset=utf-8"}, "토요일은 오후 3시까지 엽니다.")
    project = register(tmp_path / "ws" / "shop", spa, fragment="#/hours")
    with client(project.root.parent) as c:
        response = post(c, "/api/projects/shop/sources/앱/live-check")
    assert response.status_code == 200 and response.json()["ok"], response.text
    assert response.json()["chars"] == len("공공 도서관\n토요일은 오후 3시까지 엽니다.")
    assert spa.requests.count("/api/hours") == 1
