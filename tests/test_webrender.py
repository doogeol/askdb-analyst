"""Rendered mode (askdb/webrender.py): JavaScript-drawn pages read with the browser already on this PC.

The site is a loopback server reached as `site.test`, registered as internal (fake DNS and address
classes, as in test_website). The browser tests run with the Edge/Chrome/Chromium found here and are
skipped cleanly on a machine without one. No test resolves a real name or leaves 127.0.0.1.
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from askdb import sources, webrender, website
from askdb.config import Project
from test_web import client, post

# With a browser that this machine has but cannot drive (a Linux runner's Edge), skipped with the reason.
needs_browser = pytest.mark.usefixtures("drivable_browser")
LONG = "사내 문서 본문입니다. " * 30

SHELL = """<!doctype html><html><head><title>SPA</title></head>
<body><div id="app"></div><script src="/app.js"></script></body></html>"""
APP = """setTimeout(async () => {
  const data = await (await fetch('/api/data')).json();
  document.getElementById('app').innerHTML = '<h1>' + data.title + '</h1><p>' + data.body + '</p>'
    + '<a href="/docs/two">둘째</a> <a href="/outside/x">밖</a>';
}, 300);"""


class Server:
    """`pages`: path -> (content type, body) or a function of the handler."""

    def __init__(self, pages=None):
        self.pages, self.hits = dict(pages or {}), []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.hits.append(self.path)
                page = server.pages.get(self.path.split("?")[0])
                if callable(page):
                    page = page(self)
                ctype, body = page or ("text/html", "")
                status = 200 if page else 404
                body = body.encode() if isinstance(body, str) else body
                self.send_response(status)
                if ctype is not None:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        class Threaded(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, address):
                pass

        self.server = Threaded(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def url(self, path="/", host="site.test"):
        return f"http://{host}:{self.port}{path}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def spa_pages(extra=""):
    data = '{"title": "그려진 문서", "body": "%s"}' % LONG
    return {"/docs/": ("text/html; charset=utf-8", SHELL), "/docs/two": ("text/html; charset=utf-8", SHELL),
            "/app.js": ("text/javascript", APP + extra), "/api/data": ("application/json", data),
            "/robots.txt": ("text/plain", "User-agent: *\nDisallow: /secret/\n")}


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch):
    """A failed start is remembered for some minutes (webrender._RECENT) and the settings are read from a file:
    each test starts without either, with a plain start wait."""
    monkeypatch.setattr(webrender, "_RECENT", {})
    monkeypatch.setattr(webrender, "_GOOD", {})
    monkeypatch.setattr(webrender, "_settings", lambda: {})


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    """Profiles go to a folder of this test, so that their removal can be seen."""
    folder = tmp_path / "t"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    # A retry must not escape to the real Windows user's fallback profile directory.
    monkeypatch.setattr(webrender, "_short_root", lambda: None)
    monkeypatch.setattr(webrender, "_SWEPT", [True])
    monkeypatch.setattr(webrender, "IDLE", 0)  # no warm browser kept: these tests look for leftovers right after
    webrender.close_idle()
    return folder


@pytest.fixture
def net(monkeypatch, scratch):
    """Fake DNS: site.test and canary.test are 127.0.0.1, which counts as an intranet address."""
    state = type("Net", (), {})()
    state.kinds = {"127.0.0.1": "private"}
    hosts = {"site.test": ["127.0.0.1"], "canary.test": ["127.0.0.1"]}

    def lookup(host, port):
        if host not in hosts:
            raise OSError("unknown test host")
        return hosts[host]

    monkeypatch.setattr(website, "lookup", lookup)
    monkeypatch.setattr(website, "classify", lambda ip: state.kinds.get(str(ip)))
    monkeypatch.setattr(website, "DELAY", 0)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    return state


@pytest.fixture
def site(net):
    server = Server(spa_pages())
    yield server
    server.close()


@pytest.fixture
def canary():
    server = Server()
    server.pages = {}
    yield server
    server.close()


def consented(mode="auto", **more):
    return {"render": {"mode": mode, "hosts": [], "wait": 3000, "agreed": "2026-12-16T10:00:00", **more}}


def leftovers(folder: Path) -> list[str]:
    return [p.name for p in folder.glob(webrender.PREFIX + "*")]


def running(folder: Path) -> list[str]:
    if os.name == "nt":
        # Git's ps sees MSYS processes only. Include native browser children in the teardown check.
        script = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                  "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='msedge.exe' "
                  "or Name='chromium.exe'\" | ForEach-Object { $_.CommandLine }")
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, encoding="utf-8-sig", check=True, timeout=20).stdout
    else:
        out = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, encoding="utf-8",
                             check=True).stdout
    return [line for line in out.splitlines() if str(folder) in line and "--user-data-dir" in line]


# --- without a browser ------------------------------------------------------------------------

def test_settings_need_consent():
    assert webrender.settings({"render": {"mode": "auto"}}) is None  # hand-edited, no time of consent
    assert webrender.settings({"render": {"mode": "never", "agreed": "x"}}) is None
    assert webrender.settings({}) is None
    on = webrender.settings(consented("always"))
    assert on["mode"] == "always" and on["wait"] == 3000
    broken = webrender.settings({"render": {"mode": "auto", "agreed": "x", "wait": "soon"}})
    assert broken["wait"] == webrender.WAIT_DEFAULT  # malformed values fall back, consent stays


def test_check_hosts():
    assert webrender.check_hosts("API.example.com, *.cdn.example.com api.example.com") == \
        ["api.example.com", "*.cdn.example.com"]
    for bad in ("127.0.0.1", "localhost", "a.localhost", "http://x.com", "intranet", "10.0.0.1", "x_y.com"):
        with pytest.raises(ValueError):
            webrender.check_hosts([bad])
    with pytest.raises(ValueError):
        webrender.check_hosts([f"h{i}.example.com" for i in range(webrender.MAX_HOSTS + 1)])


def test_plan_pins_and_refuses(net, monkeypatch):
    found = webrender.plan("http://site.test:8080/docs/", "private", ["api.site.test", "*.cdn.test"], cdns=())
    assert found.rules[-1] == "MAP * ~NOTFOUND" and "MAP site.test:8080 127.0.0.1:8080" in found.rules
    assert found.rules[0] == "EXCLUDE *.cdn.test"
    assert "api.site.test" in " ".join(found.notes)  # does not resolve: not allowed
    assert found.permits("http://site.test:8080/api") and not found.permits("http://site.test:8081/")
    assert found.permits("https://x.cdn.test/a.js") and not found.permits("https://x.cdn.test:8443/a.js")
    assert not found.permits("file:///etc/passwd") and not found.permits("http://127.0.0.1:8080/")
    # A public source whose name points at this machine or the intranet is never drawn.
    with pytest.raises(webrender.RenderError, match="내부 주소"):
        webrender.plan("http://site.test:8080/", "public")
    net.kinds = {}
    with pytest.raises(webrender.RenderError, match="연결하지 않는 주소"):
        webrender.plan("http://site.test:8080/", "private")


def test_no_browser_says_what_to_do(monkeypatch, tmp_path):
    monkeypatch.setattr(webrender, "_FOUND", [])  # the browser found for the other tests comes back
    monkeypatch.setenv(webrender.ENV, str(tmp_path / "none.exe"))
    assert "찾지 못해" in webrender.describe() and webrender.ENV in webrender.describe()
    monkeypatch.setenv(webrender.ENV, "")
    monkeypatch.setattr(webrender, "candidates", lambda: [])
    assert webrender.find(fresh=True) is None
    assert webrender.describe() == webrender.NO_BROWSER
    assert "이 PC에서 Edge나 Chrome을 찾지 못해 자바스크립트로 그려진 페이지는 읽을 수 없습니다" in webrender.NO_BROWSER
    with pytest.raises(webrender.RenderError, match="Edge나 Chrome을 찾지 못해"):
        webrender.render("http://site.test/", "private")


@pytest.mark.parametrize("ending, drawn", [("</body></html>\n", True), ("<p>절반", False)])
def test_a_dumped_page_is_taken_when_the_browser_keeps_its_output_open(monkeypatch, ending, drawn):
    """CI on Windows: the DOM came but the pipe stayed open (helper processes) and the page timed out."""
    reader, writer = os.pipe()

    class Held:  # a browser that printed its DOM and then did not close its output
        def __init__(self, *args):
            os.write(writer, f"<html><body><p>그려진 문서</p>{ending}".encode())
            self.proc = type("P", (), {"stdout": os.fdopen(reader, "rb")})()

        def why(self):
            return ""

        def close(self):
            os.close(writer)
            self.proc.stdout.close()

    monkeypatch.setattr(webrender, "Run", Held)
    plan = webrender.Plan(("http", "site.test", 80))
    began = time.monotonic()
    call = lambda: webrender._dump(webrender.Browser("x", "edge"), plan, "http://site.test/", 1000,  # noqa: E731
                                   time.monotonic() + 5)
    if drawn:
        assert "그려진 문서" in call().html and time.monotonic() - began < 4
    else:
        with pytest.raises(webrender.RenderError, match="시간 초과"):
            call()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for the browser")
@pytest.mark.parametrize("transport", ["pipe", "port", "dump"])
def test_a_browser_that_cannot_start_says_why(net, scratch, monkeypatch, transport):
    fake = scratch.parent / "msedge"
    fake.write_text("#!/bin/sh\necho '[1:1:1216/101010.1:FATAL:zygote_host_impl_linux.cc(128)] No usable sandbox!' >&2\n"
                    "exit 7\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("ASKDB_RENDER_TRANSPORT", transport)
    browser = webrender.Browser(str(fake), "Microsoft Edge", "158.0.1")
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render("http://site.test:9/docs/", "private", browser=browser, seconds=5)
    said = str(caught.value)
    assert "종료 코드 7" in said and "No usable sandbox!" in said and "FATAL" not in said
    if transport != "dump":
        assert said.startswith("Microsoft Edge 158 브라우저를 화면 없이 열어 제어하지 못해")
    assert leftovers(scratch) == []


def test_crawl_without_consent_never_starts_a_browser(site, tmp_path, monkeypatch):
    monkeypatch.setattr(webrender, "render", lambda *a, **k: pytest.fail("browser started"))
    rows = []
    source = {"name": "s", "url": site.url("/docs/"), "network": "private", "max_pages": 3,
              "render": {"mode": "auto"}}  # no time of consent
    website.crawl(source, tmp_path / "cache", report=lambda *row: rows.append(row))
    assert any(website.JS_ONLY in reason and "켜면" in reason for _, reason in rows)
    with pytest.raises(website.JsOnly):
        website.check(site.url("/docs/"), "private")


def test_sweep_removes_orphans(scratch):
    dead = scratch / (webrender.PREFIX + "dead")
    dead.mkdir()
    (dead / "askdb-owner").write_text("999999 999998", "ascii")
    os.utime(dead, (1_600_000_000, 1_600_000_000))  # filesystem timestamps can lead time.time() on Windows
    mine = scratch / (webrender.PREFIX + "mine")
    mine.mkdir()
    (mine / "askdb-owner").write_text(f"{os.getppid()} 1", "ascii")  # its askdb still runs
    assert webrender.sweep(older=0) == 1
    assert leftovers(scratch) == [mine.name]


def test_fragment_and_settings_kept_by_add(site, tmp_path, monkeypatch):
    project = Project(tmp_path / "p")
    project.init()
    monkeypatch.setattr(website, "check", lambda url, network, source=None: url)
    entry = sources.add(project, site.url("/docs/#!/guide/intro"), render={"mode": "auto", "hosts": ["api.example.com"]})
    assert entry["url"] == site.url("/docs/") and entry["fragment"] == "#!/guide/intro"
    assert entry["render"]["hosts"] == ["api.example.com"] and entry["render"]["agreed"]
    assert webrender.fragment_of(entry) == "#!/guide/intro"
    assert webrender.fragment_of({"fragment": "#x onload"}) == ""
    with pytest.raises(SystemExit, match="없는 대상"):
        sources.set_render(project, "nope", None)
    off = sources.set_render(project, entry["name"], None)
    assert "render" not in off


# --- content types and addresses that are not .html -------------------------------------------

@pytest.mark.parametrize("ctype, body, kind", [
    (None, "<!doctype html><html><body>x</body></html>", "text/html"),
    ("application/octet-stream", "  <html><body>x</body></html>", "text/html"),
    ("text/plain", "﻿<!DOCTYPE html>\n<html>", "text/html"),
    ("text/plain", "plain <b>text</b>", "text/plain"),
    ("application/xml", '<?xml version="1.0"?>\n<html xmlns="http://www.w3.org/1999/xhtml"><body>', "text/html"),
    (None, "그냥 글입니다", ""),  # without a type only a body that starts like HTML is a page
    (None, b"\x89PNG\r\n\x1a\n\0\0\0", ""),
    ("application/pdf", "%PDF-1.7", "application/pdf"),
])
def test_sniff(ctype, body, kind):
    body = body.encode() if isinstance(body, str) else body
    if ctype == "application/pdf":
        assert ctype not in website.SNIFFED
        return
    assert website.sniff(ctype or "", body) == kind


def test_pages_without_html_suffix_or_type(net, tmp_path):
    def text(word):
        return (f"<html><head><title>{word}</title></head><body><p>{word} {LONG}</p><a href=\"view.do?id=1\">a</a> "
                '<a href="list.php">b</a> <a href="page.aspx">c</a> <a href="faq">d</a></body></html>')

    server = Server({"/board/list.jsp": (None, text("jsp")), "/board/view.do": ("application/octet-stream", text("do")),
                     "/board/list.php": ("text/plain; charset=utf-8", "<!doctype html>" + text("php")),
                     "/board/page.aspx": ("application/xhtml+xml", text("aspx")), "/board/faq": ("text/html", text("faq"))})
    try:
        assert website.check(server.url("/board/list.jsp"), "private") == server.url("/board/list.jsp")
        rows = []
        source = {"name": "b", "url": server.url("/board/list.jsp"), "network": "private", "max_pages": 10}
        website.crawl(source, tmp_path / "cache", report=lambda *row: rows.append(row))
        got = {row["url"].rsplit("/", 1)[1] for row in website._previous(tmp_path / "cache")}
        assert got == {"list.jsp", "view.do?id=1", "list.php", "page.aspx", "faq"}, rows
    finally:
        server.close()


# --- with the browser on this PC --------------------------------------------------------------

@needs_browser
def test_plain_refuses_rendered_reads(site, scratch):
    with pytest.raises(website.JsOnly):
        website.check(site.url("/docs/"), "private")
    final = website.check(site.url("/docs/"), "private", consented())
    assert final == site.url("/docs/")
    assert "/api/data" in site.hits
    assert leftovers(scratch) == [] and running(scratch) == []


@needs_browser
def test_crawl_renders_pages_and_keeps_robots_and_scope(site, scratch, tmp_path):
    rows, events = [], []
    site.pages["/docs/two"] = ("text/html", SHELL.replace("/app.js", "/app.js?2"))
    site.pages["/secret/x"] = ("text/html", SHELL)
    site.pages["/app.js"] = ("text/javascript", APP.replace("/outside/x", "/secret/x"))
    source = {"name": "s", "url": site.url("/docs/"), "network": "private", "max_pages": 5, **consented()}
    website.crawl(source, tmp_path / "cache", progress=events.append, report=lambda *row: rows.append(row))
    pages = website._previous(tmp_path / "cache")
    assert {row["url"] for row in pages} == {site.url("/docs/"), site.url("/docs/two")}
    body = (tmp_path / "cache" / pages[0]["path"]).read_text("utf-8")
    assert "그려진 문서" in body and "사내 문서 본문" in body
    assert "/secret/x" not in site.hits  # robots.txt still decides what is opened
    assert any("브라우저로 그려 읽은 페이지 2쪽" in reason for _, reason in rows)
    assert any(str(e.get("render", "")).startswith("렌더링 ") for e in events)
    assert leftovers(scratch) == []


@needs_browser
@pytest.mark.parametrize("transport", ["pipe", "port", "dump"])
def test_other_hosts_and_ports_are_not_reached(site, canary, scratch, monkeypatch, transport):
    if transport == "pipe" and sys.platform == "win32":
        pytest.skip("Windows uses the port")
    monkeypatch.setenv("ASKDB_RENDER_TRANSPORT", transport)
    port = canary.port
    probes = "".join(f"fetch('{u}').catch(() => 0);" for u in (
        f"http://127.0.0.1:{port}/ip", f"http://localhost:{port}/localhost", f"http://site.test:{port}/same-host",
        f"http://canary.test:{port}/name", f"http://[::1]:{port}/v6"))
    worker = f"try {{ new Worker(URL.createObjectURL(new Blob([\"fetch('http://127.0.0.1:{port}/worker')\"]))); }} catch (e) {{}}"
    socket_ = f"try {{ new WebSocket('ws://127.0.0.1:{port}/ws'); }} catch (e) {{}}"
    image = f"document.body.appendChild(Object.assign(document.createElement('img'), {{src: 'http://127.0.0.1:{port}/img'}}));"
    site.pages["/app.js"] = ("text/javascript", APP + probes + worker + socket_ + image)
    drawn = webrender.render(site.url("/docs/"), "private", wait_ms=3000)
    assert "그려진 문서" in drawn.html
    time.sleep(1.0)
    assert canary.hits == []
    if transport != "dump":
        assert {"127.0.0.1", "localhost", "canary.test"} <= set(drawn.blocked)
    assert leftovers(scratch) == [] and running(scratch) == []


@needs_browser
def test_timeout_kills_the_tree(site, scratch, monkeypatch):
    monkeypatch.setattr(webrender, "PAGE_TIME", 6.0)
    site.pages["/app.js"] = ("text/javascript", "setTimeout(() => { for (;;) {} }, 100);")
    started = []
    original = webrender.Run.__init__

    def remember(self, *args, **kwargs):
        original(self, *args, **kwargs)
        started.append(self.proc.pid)

    monkeypatch.setattr(webrender.Run, "__init__", remember)
    begun = time.monotonic()
    with pytest.raises(webrender.RenderError, match="시간 초과"):
        webrender.render(site.url("/docs/"), "private", wait_ms=20000)
    assert time.monotonic() - begun < 15
    assert started and leftovers(scratch) == [] and running(scratch) == []
    for pid in started:
        if sys.platform != "win32":
            with pytest.raises(ProcessLookupError):
                os.killpg(pid, 0)  # no process of the group is left


@needs_browser
@pytest.mark.parametrize("script, check", [
    # a DOM far larger than a page: cut to the cap, still in time
    ("const p = document.createElement('p'); p.textContent = 'x'.repeat(3000000); document.body.appendChild(p);"
     "document.body.appendChild(Object.assign(document.createElement('h1'), {textContent: '그려진 문서'}));", "cut"),
    ("for (let i = 0; i < 200; i++) { try { window.open('http://site.test/x' + i); } catch (e) {} }", "popups"),
    ("for (let i = 0; i < 500; i++) { alert('a' + i); confirm('b'); prompt('c'); }", "dialogs"),
    ("setTimeout(() => { location.href = 'file:///etc/passwd'; }, 400);", "file"),
    ("setTimeout(() => { location.href = 'chrome://settings'; }, 400);", "file"),
])
def test_hostile_pages_are_bounded(site, scratch, script, check):
    site.pages["/app.js"] = ("text/javascript", APP + script)
    begun = time.monotonic()
    try:
        drawn = webrender.render(site.url("/docs/"), "private", wait_ms=3000)
    except webrender.RenderError as exc:
        assert check == "file", exc
        drawn = None
    assert time.monotonic() - begun < webrender.PAGE_TIME + 5
    if drawn:
        assert len(drawn.html) <= webrender.MAX_HTML
        assert "root:" not in drawn.html and drawn.url.startswith("http://site.test")
        if check == "cut":
            assert drawn.cut
        else:
            assert "그려진 문서" in drawn.html
    assert leftovers(scratch) == [] and running(scratch) == []


@needs_browser
def test_navigation_away_is_refused(site, scratch, net):
    other = Server({"/": ("text/html", "<p>" + LONG + "</p>")})
    try:
        site.pages["/app.js"] = ("text/javascript", f"location.href = 'http://canary.test:{other.port}/';")
        source = {"name": "s", "url": site.url("/docs/"), "network": "private", **consented()}
        with pytest.raises(website.Failed):
            doc, drawn = webrender.draw(source, site.url("/docs/"), "private")
            assert "사내 문서" not in doc.text
            raise website.Failed("stayed")
        assert other.hits == []
    finally:
        other.close()


@needs_browser
def test_add_source_offers_and_uses_rendered_mode(site, tmp_path):
    base = "/api/projects/shop"
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
        url = site.url("/docs/")
        got = post(c, f"{base}/sources", {"type": "site", "target": url, "max_pages": 3})
        assert got.status_code == 400 and got.json()["code"] == "js_only"
        assert got.json()["browser"] and "임시" in got.json()["consent"]
        no = post(c, f"{base}/sources", {"type": "site", "target": url, "render": {"mode": "auto"}})
        assert no.status_code == 400 and no.json()["code"] == "agree"
        made = post(c, f"{base}/sources", {"type": "site", "target": url, "max_pages": 3,
                                           "render": {"mode": "auto", "agreed": True}})
        assert made.status_code == 201, made.json()
        name = made.json()["source"]["name"]
        assert made.json()["source"]["render"]["agreed"]
        changed = c.request("PATCH", f"{base}/sources/{name}", json={"render": {"mode": "always", "wait": 4000,
                            "hosts": ["api.example.com"], "agreed": True}}, headers={"Origin": "http://127.0.0.1:8765"})
        assert changed.status_code == 200 and changed.json()["source"]["render"]["mode"] == "always"
        status = c.get(f"{base}/sources/render-status").json()
        assert status["browser"] and status["missing"] is None
        off = c.request("PATCH", f"{base}/sources/{name}", json={"render": None}, headers={"Origin": "http://127.0.0.1:8765"})
        assert off.status_code == 200 and "render" not in off.json()["source"]


@needs_browser
def test_live_read_uses_the_hook(site, scratch, tmp_path):
    from askdb import live

    project = Project(tmp_path / "p")
    project.init()
    config = project.load()
    config["sources"].append({"name": "spa", "type": "site", "url": site.url("/docs/"), "dir": "spa_1",
                              "network": "private", "max_pages": 3, "live": True, "live_agreed": "2026-12-16",
                              **consented()})
    project.save(config)
    found = live.Reader(project, ["spa"]).read(site.url("/docs/"))
    assert "그려진 문서" in found["text"]
    config["sources"][-1].pop("render")
    project.save(config)
    with pytest.raises(live.Refused, match="JavaScript"):
        live.Reader(project, ["spa"]).read(site.url("/docs/"))


def test_the_pipe_is_set_up_by_a_shell_that_takes_two_digit_descriptors(monkeypatch):
    """dash (Debian's and Ubuntu's /bin/sh) refuses `3<&12`: bash is used wherever there is one."""
    seen = []
    monkeypatch.setattr(webrender.os.path, "isfile", lambda path: seen.append(path) or path == "/usr/bin/bash")
    assert webrender.pipe_shell() == "/usr/bin/bash" and seen[0] == "/bin/bash"
    monkeypatch.setattr(webrender.os.path, "isfile", lambda path: False)
    assert webrender.pipe_shell() == "/bin/sh"
