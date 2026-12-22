"""Website sources against a loopback server. No test resolves a real name or leaves 127.0.0.1."""
import base64
import ctypes
import gzip
import os
import select as selecting
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import urllib.request
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from askdb import cli, osdep, sources, website, winproxy
from askdb.config import Project
from askdb.db import run_query
from askdb.model import sync
from test_web import client, post, wait_idle

ROOT = Path(__file__).parent.parent
SOURCE = ROOT / "askdb" / "website.py"


class Site:
    """Serves `pages`: path (with query) -> body, (status, headers, body) or a handler function."""

    def __init__(self, tls: ssl.SSLContext | None = None):
        self.pages, self.requests = {}, []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append(self.path)
                page = site.pages.get(self.path, (404, {}, b""))
                if callable(page):
                    page = page(self)
                    if page is None:
                        return
                if isinstance(page, (str, bytes)):
                    page = (200, {}, page)
                status, headers, body = page
                body = body.encode() if isinstance(body, str) else body
                headers = {"Content-Type": "text/html; charset=utf-8",
                           "Content-Length": str(len(body)), **headers}
                self.send_response(status)
                for key, value in headers.items():
                    if value is not None:
                        self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass  # the crawler stops reading early on purpose

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, address):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        if tls:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.scheme = "https" if tls else "http"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    def url(self, path="/", host="site.test"):
        return f"{self.scheme}://{host}:{self.port}{path}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def server():
    site = Site()
    yield site
    site.close()


@pytest.fixture
def seams(monkeypatch):
    """Fake DNS and address classes; `hosts` and `kinds` may be changed by a test."""
    state = type("Seams", (), {})()
    state.hosts = {h: ["127.0.0.1"] for h in ("site.test", "www.site.test", "evil.test")}
    state.kinds, state.asked = {"127.0.0.1": "public"}, []

    def lookup(host, port):
        state.asked.append((host, port))
        if host not in state.hosts:
            raise OSError("unknown test host")
        return state.hosts[host]

    monkeypatch.setattr(website, "lookup", lookup)
    monkeypatch.setattr(website, "classify", lambda ip: state.kinds.get(str(ip)))
    monkeypatch.setattr(website, "DELAY", 0)
    monkeypatch.setenv("NO_PROXY", "*")  # a proxy of the machine running the tests is not used
    monkeypatch.setenv("no_proxy", "*")
    return state


@pytest.fixture
def open_site(server, seams):
    server.kinds, server.hosts, server.asked = seams.kinds, seams.hosts, seams.asked
    return server


def page(body, title="t", head=""):
    return f"<html><head><title>{title}</title>{head}</head><body>{body}</body></html>"


def links(*paths):
    return page("".join(f'<a href="{p}">{p}</a> ' for p in paths), title=" ".join(paths)[:80])


def crawl(site, tmp_path, path="/", **source):
    """Crawl into tmp_path/cache; returns (skipped rows, stored pages by URL path)."""
    rows = []
    source = {"name": "s", "url": site.url(path), "network": "public", **source}
    target = tmp_path / "cache"
    website.crawl(source, target, report=lambda *row: rows.append(row))
    return rows, stored(target, site)


def stored(target, site):
    prefix = site.url("")
    return {row["url"].removeprefix(prefix): row for row in website._previous(target)}


def reasons(rows):
    return " | ".join(f"{path} {reason}" for path, reason in rows)


def project_with(tmp_path, *adds):
    project = Project(tmp_path / "project")
    project.init()
    for target, options in adds:
        sources.add(project, target, **options)
    return project


def select(project, sql):
    return run_query(project.warehouse, sql, max_rows=1000)["rows"]


# --- crawl and sync

def test_crawl_and_sync(open_site, tmp_path):
    open_site.pages = {
        "/docs/": page('<nav>메뉴글자 <a href="a">A</a></nav><h1>안내</h1><script>var hidden;'
                       '</script><a href="b">B</a> <a href="c">C</a><p>' + "사내 업무 안내 " * 30 + "</p>",
                       title="안내서"),
        "/docs/a": (200, {"Content-Type": "text/html; charset=euc-kr"},
                    page("<p>환불 규정은 7일입니다</p>").encode("cp949")),
        "/docs/b": (200, {"Content-Type": "text/html"},
                    page("<p>배송 안내</p>", head='<meta charset="ks_c_5601-1987">').encode("cp949")),
        "/docs/c": (200, {"Content-Type": "text/plain"}, "plain <b>text</b>"),
    }
    project = project_with(tmp_path, (open_site.url("/docs/"), {"name": "wk"}))
    entry = project.load()["sources"][0]
    assert entry["type"] == "site" and entry["network"] == "public" and entry["max_pages"] == 50
    events = []
    sync(project, progress=events.append)

    assert select(project, "SELECT path FROM docs.search('환불')")
    contents = "\n".join(r[0] for r in select(project, "SELECT content FROM docs.chunks"))
    assert "URL: " + open_site.url("/docs/a") in contents and "배송 안내" in contents
    assert "# 안내서" in contents and "plain <b>text</b>" in contents
    assert "hidden" not in contents and "메뉴글자" not in contents
    pages = select(project, "SELECT url, state FROM raw.wk__pages ORDER BY url")
    assert [p[0].removeprefix(open_site.url("")) for p in pages] == [
        "/docs/", "/docs/a", "/docs/b", "/docs/c"]
    assert {p[1] for p in pages} == {"fresh"}
    assert select(project, "SELECT count(*) FROM raw.wk__pages p JOIN docs.files f USING (path)"
                  )[0][0] == 4
    assert any("raw.<소스>__pages" in r[0] for r in
               select(project, "SELECT content FROM agents.root WHERE section='how_to'"))
    crawled = [e for e in events if e["stage"] == "crawl"]
    assert crawled[-1] == {"stage": "crawl", "source": "wk", "done": 4, "total": 50}
    stages = [e["stage"] for e in events]
    assert stages.index("pull") < stages.index("crawl") < stages.index("load")


def test_page_limit_is_breadth_first(open_site, tmp_path):
    open_site.pages = {"/": links("/p1", "/p2"), "/p1": links("/p3", "/p4"), "/p2": links("/p5")}
    open_site.pages.update({f"/p{i}": page(f"page {i}") for i in range(3, 10)})
    rows, pages = crawl(open_site, tmp_path, max_pages=3)
    assert list(pages) == ["/", "/p1", "/p2"]
    assert "페이지 한도(max_pages=3) 도달: 남은 링크 3개" in reasons(rows)

    open_site.requests.clear()
    rows, pages = crawl(open_site, tmp_path, max_pages=1)
    assert open_site.requests == ["/robots.txt", "/"] and list(pages) == ["/"] and not rows


def test_scope(open_site, tmp_path):
    open_site.pages = {
        "/docs/intro.html": page('<a href="more">m</a><a href="/">up</a><a href="/other">o</a>'
                                 '<a href="mailto:a@b.c">mail</a><a href="manual.pdf">pdf</a>'
                                 f'<a href="http://evil.test:{open_site.port}/docs/x">x</a>'
                                 '<iframe src="frame"></iframe>'),
        "/docs/more": page("more"), "/docs/frame": page("frame")}
    rows, pages = crawl(open_site, tmp_path, "/docs/intro.html")
    assert sorted(pages) == ["/docs/frame", "/docs/intro.html", "/docs/more"]
    assert sorted(open_site.requests) == ["/docs/frame", "/docs/intro.html", "/docs/more",
                                          "/robots.txt"]
    assert {host for host, _ in open_site.asked} == {"site.test"}
    assert "페이지가 아닌 파일 링크 1개 제외" in reasons(rows)


@pytest.mark.parametrize("start,inside,outside", [
    ("/docs", ["/docs", "/docs/a"], ["/docsx", "/"]),
    ("/docs/", ["/docs", "/docs/a"], ["/docsx"]),
    ("/docs/intro.html", ["/docs/a"], ["/docs2/a"]),
    ("/", ["/anything"], []),
])
def test_scope_rule(start, inside, outside):
    job = website._Crawl("http://h" + start, "public")
    assert all(job.in_scope("http://h" + p) for p in inside)
    assert not any(job.in_scope("http://h" + p) for p in outside)


# --- addresses

@pytest.mark.parametrize("ip,kind", [
    *[(ip, None) for ip in (
        "127.0.0.1", "::1", "::ffff:127.0.0.1", "::127.0.0.1", "0.0.0.0", "169.254.169.254",
        "fe80::1", "fe80::1%1", "224.0.0.1", "240.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1",
        "fd00:ec2::254", "fd00:ec2::254%1", "100.100.100.200")],
    *[(ip, "private") for ip in ("10.1.2.3", "172.16.0.1", "192.168.1.1", "100.64.0.1",
                                 "fd12::1", "198.18.0.1")],
    *[(ip, "public") for ip in ("8.8.8.8", "2606:4700::1111", "64:ff9b::808:808",
                                "::ffff:8.8.8.8")],
])
def test_classify(ip, kind):
    assert website.classify(ip) == kind


def test_add_refuses_loopback_and_metadata(server, tmp_path):
    project = project_with(tmp_path)
    targets = [f"http://{h}:{server.port}/" for h in ("127.0.0.1", "localhost", "[::1]",
                                                      "2130706433")]
    for target in [*targets, "http://169.254.169.254/"]:
        for verify in (False, True):
            with pytest.raises(SystemExit):
                sources.add(project, target, verify=verify)
    assert server.requests == [] and project.load()["sources"] == []
    entry = sources.add(project, "http://10.255.255.1/wiki/", verify=False)
    assert entry["network"] == "private" and entry["url"] == "http://10.255.255.1/wiki/"


def test_the_address_rule_cannot_be_switched_off(server, tmp_path):
    text = SOURCE.read_text(encoding="utf-8")
    for forbidden in ("environ", "getenv", "CERT_NONE", "check_hostname = False",
                      "_create_unverified_context"):
        assert forbidden not in text
    server.pages = {"/": page("secret intranet")}
    data = tmp_path / "data"
    data.mkdir()
    (data / "a.md").write_text("hello", encoding="utf-8")
    project = project_with(tmp_path, (str(data), {}))
    config = project.load()
    config["sources"].append({
        "name": "bad", "type": "site", "url": f"http://127.0.0.1:{server.port}/", "dir": "bad_1",
        "network": "private", "allow_private": True})
    project.save(config)
    # A separate, unpatched process, as the web GUI runs it.
    done = subprocess.run([sys.executable, "-m", "askdb", "sync", str(project.root)],
                          env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"},
                          capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    assert done.returncode == 0, done.stderr
    assert "소스 실패: bad" in [r[0] for r in select(
        project, "SELECT content FROM agents.root WHERE section='problem'")]
    assert server.requests == []


# --- origin lock and redirects

def test_redirects_never_leave_the_origin(open_site, tmp_path):
    away = {"/ip": "http://10.0.0.1/", "/host": f"http://evil.test:{open_site.port}/",
            "/port": "http://site.test:1/", "/login": "https://sso.test/?token=abc12345"}
    away.update({f"/chain{i}": f"/chain{i + 1}" for i in range(7)})
    open_site.pages = {path: (302, {"Location": to}, b"") for path, to in away.items()}
    open_site.pages["/"] = links("/ip", "/host", "/port", "/login", "/chain0")
    rows, pages = crawl(open_site, tmp_path)
    assert list(pages) == ["/"]
    assert {host for host, _ in open_site.asked} == {"site.test"}
    assert {port for _, port in open_site.asked} == {open_site.port}
    text = reasons(rows)
    assert text.count("범위 밖으로 이동") == 4 and "리디렉션이 5회를 넘습니다" in text
    assert "abc12345" not in text
    assert "/chain6" not in open_site.requests


def test_start_page_redirects(open_site, tmp_path):
    open_site.pages = {"/": (301, {"Location": f"http://www.site.test:{open_site.port}/"}, b""),
                       "/docs": (301, {"Location": "/docs/"}, b""),
                       "/docs/": links("/docs/a", "/b"), "/docs/a": page("a"), "/b": page("b")}
    with pytest.raises(RuntimeError, match=r"다른 주소로 이동합니다: http://www\.site\.test.*다시 추가"):
        website.check(open_site.url("/"), "public")
    with pytest.raises(RuntimeError, match="다른 주소로 이동합니다"):
        crawl(open_site, tmp_path)
    assert website.check(open_site.url("/docs"), "public") == open_site.url("/docs/")
    rows, pages = crawl(open_site, tmp_path, "/docs")
    assert sorted(pages) == ["/docs/", "/docs/a"]
    assert {host for host, _ in open_site.asked} == {"site.test"}


def test_https_is_never_downgraded(monkeypatch):
    seen = []

    def fetch(url, network, deadline):
        seen.append(url)
        headers = website.http.client.HTTPMessage()
        headers["Location"] = "http://h/"
        return website.Response(302, headers, "", b"")

    monkeypatch.setattr(website, "fetch", fetch)
    monkeypatch.setattr(website, "tls_context", lambda: None)
    monkeypatch.setattr(website, "DELAY", 0)
    with pytest.raises(RuntimeError, match="다른 주소로 이동합니다: http://h"):
        website.check("https://h/", "public")
    assert all(url.startswith("https://") for url in seen)


def test_address_class_change_and_mixed_answers(open_site, tmp_path):
    open_site.pages = {"/": links("/a"), "/a": page("a")}
    crawl(open_site, tmp_path)
    open_site.kinds["127.0.0.1"] = "private"
    open_site.requests.clear()
    with pytest.raises(RuntimeError, match="바뀌었습니다"):
        crawl(open_site, tmp_path)
    assert open_site.requests == []
    assert sorted(stored(tmp_path / "cache", open_site)) == ["/", "/a"]  # the copy is left alone
    rows, pages = crawl(open_site, tmp_path, network="private")
    assert not rows and sorted(pages) == ["/", "/a"]

    open_site.kinds["127.0.0.1"] = "public"
    open_site.hosts["site.test"] = ["127.0.0.1", "169.254.169.254"]
    open_site.requests.clear()
    with pytest.raises(RuntimeError, match="연결하지 않는 주소"):
        website.crawl({"name": "s", "url": open_site.url(), "network": "private"}, tmp_path / "new")
    assert open_site.requests == []


def test_address_refused_mid_crawl(open_site, tmp_path):
    def poisoned(handler):
        open_site.kinds["127.0.0.1"] = None
        return links("/a", "/b")

    open_site.pages = {"/": poisoned, "/a": page("a"), "/b": page("b")}
    rows, pages = crawl(open_site, tmp_path)
    assert list(pages) == ["/"] and open_site.requests == ["/robots.txt", "/"]
    assert reasons(rows).count("연결하지 않는 주소") == 2  # it stops at the first: a page and the summary


# --- limits and content

def test_hostile_responses_are_skipped(open_site, tmp_path, monkeypatch):
    monkeypatch.setattr(website, "TIMEOUT", 0.5)
    monkeypatch.setattr(website, "RESPONSE_TIME", 1.5)

    def raw(head, body=b"", wait=0.0, trickle=b""):
        def handler(request):
            try:
                request.wfile.write(head + body)
                request.wfile.flush()
                time.sleep(wait)
                for byte in trickle:
                    request.wfile.write(bytes([byte]))
                    request.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
            request.close_connection = True

        return handler

    ok = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
    open_site.pages = {
        "/": links("/big", "/bomb", "/lie", "/cut", "/stall", "/br", "/slow", "/ok"),
        "/big": (200, {"Content-Length": None}, b"a" * 3_000_000),
        "/bomb": (200, {"Content-Encoding": "gzip"}, gzip.compress(b"a" * 50_000_000)),
        "/lie": raw(ok + b"Content-Length: 99000000\r\n\r\n", b"a"),
        "/cut": raw(ok + b"Content-Length: 1000\r\n\r\n", b"short"),
        "/stall": raw(ok + b"Content-Length: 1000\r\n\r\n", b"a", wait=2),
        "/br": (200, {"Content-Encoding": "br"}, b"x"),
        "/slow": raw(b"HTTP/1.1 200 OK\r\n", trickle=b"X-Slow: " + b"a" * 60),
        "/ok": (200, {"Content-Encoding": "gzip"}, gzip.compress(page("fine").encode())),
    }
    started = time.perf_counter()
    rows, pages = crawl(open_site, tmp_path)
    assert time.perf_counter() - started < 10
    assert sorted(pages) == ["/", "/ok"]
    skipped = {path.removeprefix(open_site.url("")): reason for path, reason in rows}
    assert skipped["/big"] == skipped["/bomb"] == skipped["/lie"] == "크기 초과"
    assert "br" in skipped["/br"]
    for path in ("/cut", "/stall", "/slow"):
        assert path in skipped


def test_other_content_types_are_not_stored(open_site, tmp_path):
    open_site.pages = {"/": links("/pdf", "/img", "/none", "/long"),
                       "/pdf": (200, {"Content-Type": "application/pdf"}, b"%PDF"),
                       "/img": (200, {"Content-Type": "image/png"}, b"x"),
                       "/none": (200, {"Content-Type": None}, b"x"),
                       "/long": (200, {"Content-Type": "text/plain; charset=utf-8"}, "가" * 400_000)}
    rows, pages = crawl(open_site, tmp_path)
    assert sorted(pages) == ["/", "/long"]
    assert reasons(rows).count("지원하지 않는 형식") == 3 and "본문 잘림" in reasons(rows)
    assert (tmp_path / "cache" / pages["/long"]["path"]).stat().st_size <= website.MAX_STORED


@pytest.mark.parametrize("html", ["<!" * 500_000, "<?" * 500_000, "</" * 500_000,
                                  "<![" * 300_000, "<table><tr><td>" * 100_000,
                                  "<meta" + " " * 1_000_000, "\n " * 500_000],
                         ids=["bang", "pi", "end", "marked", "tables", "meta", "blank"])
def test_hostile_html_is_fast(html):
    started = time.perf_counter()
    website.extract(html, "http://h/")
    website._decode(html.encode(), None)
    assert time.perf_counter() - started < 5


def test_extract_keeps_trailing_text_and_structure():
    assert website.extract("<p>a</p>Q&A", "http://h/").text.endswith("Q&A")
    doc = website.extract(
        '<base href="/b/"><h2>Head</h2><ul><li>one</li></ul><table><tr><td><p>x</p></td>'
        '<td>y</td></tr></table><a href="p">p</a> <a rel="nofollow" href="no">n</a>', "http://h/a")
    assert doc.text == "## Head\n- one\nx | y\np n"
    assert doc.links == ["http://h/b/p"]


def test_javascript_only_page(open_site, tmp_path):
    open_site.pages = {"/": page('<script src="x.js"></script><a href="/a">a</a>'),
                       "/a": page("<p>real</p>")}
    with pytest.raises(RuntimeError, match="JavaScript"):
        website.check(open_site.url(), "public")
    rows, pages = crawl(open_site, tmp_path)
    assert list(pages) == ["/a"] and "JavaScript로 그리는 페이지" in reasons(rows)


def test_robots_and_meta_rules(open_site, tmp_path):
    open_site.pages = {
        "/": links("/private/x", "/hidden", "/nofollow"),
        "/private/x": page("no"),
        "/hidden": page('<a href="/from-hidden">h</a>',
                        head='<meta name="robots" content="noindex">'),
        "/from-hidden": page("reached"),
        "/nofollow": page('<a href="/never">n</a>', head='<meta name="ROBOTS" content="nofollow">'),
        "/never": page("never"),
        "/robots.txt": (200, {"Content-Type": "text/plain"}, "User-agent: *\nDisallow: /private/\n"),
    }
    rows, pages = crawl(open_site, tmp_path)
    assert sorted(pages) == ["/", "/from-hidden", "/nofollow"]
    assert "/private/x" not in open_site.requests and "/never" not in open_site.requests
    assert "noindex" in reasons(rows) and "robots.txt 에서 금지한 링크 1개" in reasons(rows)

    for status in (401, 403, 429, 500):
        open_site.pages["/robots.txt"] = (status, {}, b"")
        open_site.requests.clear()
        with pytest.raises(RuntimeError, match="robots.txt"):
            website.check(open_site.url(), "public")
        assert open_site.requests == ["/robots.txt"]
    open_site.pages["/robots.txt"] = (302, {"Location": "http://10.0.0.1/robots.txt"}, b"")
    assert website.check(open_site.url(), "public") == open_site.url()


def test_crawl_delay(monkeypatch):
    monkeypatch.setattr(website, "DELAY", 1.0)
    for line, delay in (("Crawl-delay: 2", 2), ("Crawl-delay: 600", 10), ("Crawl-delay: 0", 1),
                        ("Disallow:", 1)):
        robots = website.RobotFileParser()
        robots.parse(["User-agent: *", line])
        assert website._delay(robots) == delay


def test_traps(open_site, tmp_path):
    open_site.pages = {
        "/": links(*[f"/list?page={i}" for i in range(1, 101)], "/u?utm_source=1",
                   "/u?utm_source=2&sid=3", "/a/a/a/a", "/same1", "/same2")}
    open_site.pages.update({f"/list?page={i}": page(f"list {i}") for i in range(1, 101)})
    open_site.pages.update({"/u": page("u"), "/same1": page("twin"), "/same2": page("twin")})
    rows, pages = crawl(open_site, tmp_path, max_pages=100)
    assert sum(p.startswith("/list?") for p in open_site.requests) == 20
    assert open_site.requests.count("/u") == 1
    assert not any("/a/a" in p for p in open_site.requests)
    assert "/same2" not in pages and "내용이 같은 페이지 1개" in reasons(rows)


def test_request_and_failure_limits(open_site, tmp_path):
    open_site.pages = {"/": links(*[f"/e{i}" for i in range(20)])}
    open_site.pages.update({f"/e{i}": (503, {}, b"") for i in range(20)})
    rows, _ = crawl(open_site, tmp_path)
    assert len(open_site.requests) == 2 + website.MAX_FAILS and "수집 불완전" not in reasons(rows)
    assert "갱신 불완전" in reasons(rows)

    open_site.requests.clear()
    open_site.pages["/e0"] = (429, {}, b"")
    crawl(open_site, tmp_path)
    assert open_site.requests == ["/robots.txt", "/", "/e0"]

    open_site.requests.clear()
    open_site.pages.update({f"/e{i}": (404, {}, b"") for i in range(20)})
    rows, _ = crawl(open_site, tmp_path, max_pages=2)
    assert len(open_site.requests) == 1 + 2 * 2 + 5 and "요청 수 한도" in reasons(rows)


# --- secrets and file names

@pytest.mark.parametrize("url", [
    "https://u:p@h/", "https://h/?api_key=x", "https://h/?token=abc123", "https://h/?Signature=1",
    "https://h/?auth=1", "https://h/a b", "https://h\\@evil/", "ftp://h/", "http://",
    "http://h:99999/", "https://h/ghp_" + "a" * 36, "https://h/" + "a" * 600,
])
def test_normalize_refuses(url):
    with pytest.raises(ValueError):
        website.normalize(url)


def test_normalize():
    assert website.normalize("HTTP://Site.TEST:80/a/./b/../c;jsessionid=1?b=2&a=1&utm_x=3#top") == \
        "http://site.test/a/c?a=1&b=2"
    assert website.normalize("https://h:443") == "https://h/"
    assert website.normalize("https://h/docs/%2e%2E/문서") == "https://h/%EB%AC%B8%EC%84%9C"
    assert website.normalize("http://한글.test/").startswith("http://xn--")
    assert website.normalize("http://[FD12::1]:8080/") == "http://[fd12::1]:8080/"


def test_secrets_in_pages_and_names(open_site, tmp_path):
    open_site.pages = {
        "/": links("/secrets-guide", "/x?access_token=abcdef123456", "/blog/post"),
        "/secrets-guide": page("<p>password: hunter22</p><p>비밀값 안내 문서</p>"),
        "/blog/post": page("blog")}
    project = project_with(tmp_path, (open_site.url(), {"name": "w", "exclude": ["*.csv", "Blog/*"]}))
    sync(project)
    contents = "\n".join(r[0] for r in select(project, "SELECT content FROM docs.chunks"))
    assert "[REDACTED]" in contents and "hunter22" not in contents and "비밀값 안내" in contents
    assert select(project, "SELECT count(*) FROM raw.w__pages")[0][0] == 2
    assert not any("access_token" in p or "blog" in p for p in open_site.requests)


def test_file_names_are_safe_everywhere():
    namer = website.Namer()
    urls = ["http://h/Guide", "http://h/guide", "http://h/con", "http://h/AUX.t1", "http://h/nul",
            "http://h/..%2f..%2fetc", "http://h/a.", "http://h/", "http://h/index",
            "http://h/" + "%EA%B0%80" * 60 + "/" + "b" * 200, "http://h/x?q=1", "http://h/x?q=2"]
    names = [namer(u) for u in urls]
    assert len({n.casefold() for n in names}) == len(urls)
    for name in names:
        assert len(f"{name}.t5.csv") <= 100 and len(f"{name}.t5.csv".encode()) <= 255
        assert name[-1] not in ". " and name[0] != "." and not set(name) & set('/\\:*?"<>|')
        assert name.split(".")[0].upper() not in ("CON", "PRN", "AUX", "NUL", "COM1")


# --- storage and re-sync

def test_resync_keeps_what_cannot_be_reached(open_site, tmp_path):
    open_site.pages = {"/": links("/a", "/b", "/gone"), "/b": page("bee"), "/gone": page("gone"),
                       "/a": page("<p>ay</p><table><tr><th>k</th><th>v</th></tr>"
                                  "<tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table>")}
    _, first = crawl(open_site, tmp_path)
    open_site.pages["/a"] = (500, {}, b"")
    del open_site.pages["/gone"]
    rows, pages = crawl(open_site, tmp_path)
    assert {path: row["state"] for path, row in pages.items()} == {
        "/": "fresh", "/b": "fresh", "/a": "stale"}
    assert pages["/a"]["fetched_at"] == first["/a"]["fetched_at"]
    assert "갱신 불완전: 이전 사본 1쪽 유지" in reasons(rows)
    cache = tmp_path / "cache"
    assert "ay" in (cache / pages["/a"]["path"]).read_text(encoding="utf-8")
    assert (cache / pages["/a"]["path"].replace(".md", ".t1.csv")).is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cache"]

    open_site.pages["/a"] = page("again")
    _, pages = crawl(open_site, tmp_path)  # a complete crawl drops the page that is gone
    assert sorted(pages) == ["/", "/a", "/b"]
    assert {row["state"] for row in pages.values()} == {"fresh"}


def test_site_down(open_site, tmp_path):
    open_site.pages = {"/": page("<p>환불 정책</p>")}
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "a.md").write_text("local", encoding="utf-8")
    project = project_with(tmp_path, (str(folder), {}), (open_site.url(), {"name": "w"}))
    sync(project)
    open_site.requests.clear()
    sync(project, pull=False)
    assert open_site.requests == []

    open_site.pages = {"/robots.txt": (503, {}, b"")}
    stats = sync(project, strict=True)  # not a problem row
    assert stats["problems"] == []
    assert select(project, "SELECT path FROM docs.search('환불')")
    assert any("갱신 실패: 이전 사본 사용" in r[0]
               for r in select(project, "SELECT reason FROM agents.skipped"))

    saved = open_site.hosts.pop("site.test")  # offline or VPN down: the name does not resolve
    assert sync(project, strict=True)["problems"] == []
    assert select(project, "SELECT path FROM docs.search('환불')")
    open_site.hosts["site.test"] = saved

    shutil.rmtree(project.sites)
    stats = sync(project)
    assert "소스 실패: w" in stats["problems"]
    assert select(project, "SELECT count(*) FROM docs.files")[0][0] == 1


def test_interrupted_swap_and_locked_folder(open_site, tmp_path, monkeypatch):
    open_site.pages = {"/": links("/a"), "/a": page("a")}
    crawl(open_site, tmp_path)
    cache = tmp_path / "cache"
    cache.rename(tmp_path / "cache.old")  # stopped between the two renames
    (tmp_path / "cache.new").mkdir()
    (tmp_path / "cache.new" / "junk.md").write_text("junk", encoding="utf-8")
    open_site.pages = {"/": page("only")}
    replace = website._replace

    def locked(source, target):  # Windows: the folder cannot be renamed while a file is open
        if source == cache:
            raise PermissionError
        replace(source, target)

    monkeypatch.setattr(website, "_replace", locked)
    _, pages = crawl(open_site, tmp_path)
    assert list(pages) == ["/"]
    assert sorted(p.name for p in cache.iterdir()) == ["index.md", "pages.csv"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cache"]


def test_empty_crawl_still_loads(open_site, tmp_path):
    open_site.pages = {"/": page("x", head='<meta name="robots" content="noindex">')}
    project = project_with(tmp_path, (open_site.url(), {"name": "w"}))
    sync(project)
    assert select(project, "SELECT count(*) FROM raw.w__pages")[0][0] == 0


def test_tables(open_site, tmp_path):
    def table(rows, head="<th>name</th><th>price</th>"):
        return f"<table><tr>{head}</tr>{rows}</table>"

    rows = "<tr><td>pen</td><td>100</td></tr><tr><td>ink, \"blue\"</td><td>250</td></tr>"
    inner = table("<tr><td>in</td></tr>", "<th>o</th>")
    open_site.pages = {
        "/": links("/prices", "/bad"),
        "/prices": page(table(rows)),
        "/bad": page(table(rows, "<td>a</td><td>b</td>")
                     + table('<tr><td colspan="2">wide</td></tr><tr><td>1</td><td>2</td></tr>')
                     + table(f"<tr><td>{inner}</td><td>2</td></tr><tr><td>3</td><td>4</td></tr>"))}
    project = project_with(tmp_path, (open_site.url(), {"name": "w"}))
    sync(project)
    names = [r[0] for r in select(project, "SELECT table_name FROM agents.tables")]
    assert sorted(names) == ["model.w__pages", "model.w__prices_t1"]
    assert select(project, "SELECT sum(price)::BIGINT, any_value(typeof(price)) "
                           "FROM model.w__prices_t1")[0] == [350, "BIGINT"]
    contents = "\n".join(r[0] for r in select(project, "SELECT content FROM docs.chunks"))
    assert "pen | 100" in contents and "wide" in contents


# --- add

def test_add(seams, tmp_path):
    seams.hosts["example.test"] = ["127.0.0.1"]
    project = project_with(tmp_path)
    assert sources.add(project, "https://github.com/owner/repo", verify=False)["type"] == "github"
    entry = sources.add(project, "https://Example.test/docs", verify=False)
    assert entry == {"name": "example_test", "type": "site", "url": "https://example.test/docs",
                     "dir": entry["dir"], "network": "public", "max_pages": 50}
    assert entry["dir"].startswith("example_test_") and len(entry["dir"]) == 13 + 8
    single = sources.add(project, "https://example.test/a", verify=False, max_pages=1,
                         exclude=["blog/*"])
    assert single["max_pages"] == 1 and single["exclude"] == ["blog/*"]
    assert single["name"] == "example_test_2" and single["dir"] != entry["dir"]
    for target, options in (("https://example.test/", {"include": ["a"]}),
                            ("https://example.test/", {"max_pages": 0}),
                            ("https://example.test/", {"max_pages": 501}),
                            ("https://example.test/", {"max_pages": True}),
                            ("https://u:p@example.test/", {}),
                            ("https://unknown.test/", {}),
                            (str(tmp_path), {"max_pages": 5}),
                            ("owner/repo", {"max_pages": 5})):
        with pytest.raises(SystemExit):
            sources.add(project, target, verify=False, **options)
    assert len(project.load()["sources"]) == 3
    assert "sites/" in (project.root / ".gitignore").read_text(encoding="utf-8")


# --- TLS

@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl is needed to make certificates")
def test_tls(seams, tmp_path, monkeypatch):
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=tmp_path, check=True, capture_output=True)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
            "-days", "2", "-subj", "/CN=askdb test CA",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "key.pem", "-out", "csr.pem",
            "-subj", "/CN=site.test")
    (tmp_path / "ext.cnf").write_text(
        "subjectAltName=DNS:site.test\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n"
        "authorityKeyIdentifier=keyid\n", encoding="utf-8")
    openssl("x509", "-req", "-in", "csr.pem", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-CAcreateserial", "-out", "cert.pem", "-days", "2", "-extfile", "ext.cnf")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    site = Site(tls=context)
    try:
        site.pages = {"/": page("secure page")}
        with pytest.raises(RuntimeError, match="인증서를 확인할 수 없습니다"):
            website.check(site.url(), "public")

        def trusting():
            client = ssl.create_default_context()
            client.load_verify_locations(tmp_path / "ca.pem")
            return client

        monkeypatch.setattr(website, "tls_context", trusting)
        _, pages = crawl(site, tmp_path)
        assert list(pages) == ["/"]
        with pytest.raises(RuntimeError, match="인증서를 확인할 수 없습니다"):
            website.check(site.url(host="evil.test"), "public")  # name mismatch
    finally:
        site.close()


def test_tls_context_always_verifies():
    context = website.tls_context()
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


# --- command line and web API

def test_cli_add(seams, tmp_path, capsys):
    seams.hosts["wiki.test"] = ["127.0.0.1"]
    seams.kinds["127.0.0.1"] = "private"
    project = project_with(tmp_path)
    cli.main(["add", str(project.root), "https://wiki.test/a", "--single", "--no-verify"])
    cli.main(["add", str(project.root), "https://wiki.test/b", "--max-pages", "7", "--no-verify"])
    assert capsys.readouterr().out.count("내부망 주소로 확인했습니다.") == 2
    assert [s["max_pages"] for s in project.load()["sources"]] == [1, 7]
    with pytest.raises(SystemExit) as refused:
        cli.main(["add", str(project.root), "https://wiki.test/", "--single", "--max-pages", "3"])
    assert refused.value.code == 2
    with pytest.raises(SystemExit, match="웹사이트에만"):
        cli.main(["add", str(project.root), str(tmp_path), "--single"])
    assert len(project.load()["sources"]) == 2


def test_add_through_the_api(seams, tmp_path):
    seams.hosts["example.test"] = ["127.0.0.1"]
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        url = "/api/projects/p/sources"
        added = post(c, url, {"type": "site", "target": " https://Example.test/docs ", "verify": False})
        assert added.status_code == 201, added.text
        entry = added.json()["source"]
        assert entry["url"] == "https://example.test/docs" and entry["network"] == "public"
        assert entry["max_pages"] == 50
        for bad in ({"max_pages": 0}, {"max_pages": 501}, {"max_pages": True}, {"max_pages": "5"},
                    {"include": ["a"]}, {"target": "https://u:p@example.test/"}, {"target": "not a url"},
                    {"target": "https://github.com/owner/repo"}):
            reply = post(c, url, {"type": "site", "target": "https://example.test/", "verify": False, **bad})
            assert reply.status_code == 400, (bad, reply.text)
        unknown = post(c, url, {"type": "ftp", "target": "x"})
        assert unknown.json()["error"] == "type 은 folder, github, site 중 하나입니다."
        assert len(c.get("/api/projects/p").json()["sources"]) == 1


def test_the_web_sync_cannot_be_pointed_at_this_machine(server, tmp_path):
    """The real address rule, in the sync subprocess, on an entry written by hand."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.md").write_text("a", encoding="utf-8")
    with client(tmp_path / "ws") as c:
        assert post(c, "/api/projects", {"name": "p"}).status_code == 201
        project = Project(tmp_path / "ws" / "p")
        project.save({"sources": [
            {"name": "docs", "type": "folder", "path": str(tmp_path / "data")},
            {"name": "w", "type": "site", "url": f"http://127.0.0.1:{server.port}/", "dir": "w_1",
             "network": "private"}]})
        assert post(c, "/api/projects/p/sync").status_code == 202
        found = wait_idle(c, "/api/projects/p")
        assert "일부 자료" in found["sync"]["error"], found["sync"]
        assert list(found["sync"]["source_errors"]) == ["w"]
        assert found["sync"]["result"]["failed_sources"] == ["w"]
        assert "소스 실패: w" in found["sync"]["result"]["problems"]
    assert server.requests == []


def test_a_host_that_turns_private_fails_the_source(open_site, tmp_path):
    open_site.pages = {"/": page("hello")}
    project = project_with(tmp_path, (open_site.url(), {"name": "w"}))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.md").write_text("a", encoding="utf-8")
    sources.add(project, str(tmp_path / "data"), "d")
    assert sync(project)["problems"] == []
    open_site.kinds["127.0.0.1"] = "private"
    assert "소스 실패: w" in sync(project)["problems"]


def test_only_the_root_robots_file_may_have_any_type(open_site, tmp_path):
    binary = (200, {"Content-Type": "application/octet-stream"}, b"x")
    open_site.pages = {"/": links("/a/robots.txt"), "/a/robots.txt": binary,
                       "/robots.txt": (200, {"Content-Type": "application/octet-stream"}, b"")}
    rows, pages = crawl(open_site, tmp_path)
    assert list(pages) == ["/"]
    response = website.fetch(open_site.url("/a/robots.txt"), "public", time.monotonic() + 5)
    assert response.body is None
    assert website.fetch(open_site.url("/robots.txt"), "public", time.monotonic() + 5).body == b""


@pytest.mark.parametrize("rules,path,allowed", [
    ("Disallow: /\nAllow: /latest/\n", "/latest/a.html", True),  # a documentation site: only the newest pages
    ("Disallow: /\nAllow: /latest/\n", "/3.1/a.html", False),
    ("Allow: /\nDisallow: /private/\n", "/private/a", False),
    ("Disallow: /a\nAllow: /a\n", "/a", True),
    ("Disallow:\n", "/a", True),
    ("Disallow: /*.pdf$\n", "/x/y.pdf", False),
    ("Disallow: /*.pdf$\n", "/x/y.pdf.html", True),
    ("Disallow: /a*b*c\n", "/a-b-c", False),
    ("Disallow: /%7Euser\n", "/~user/x", False),
])
def test_robots_takes_the_longest_rule(rules, path, allowed):
    robots = website.Robots()
    robots.parse(("User-agent: *\n" + rules).splitlines())
    assert robots.can_fetch("askdb", "https://example.test" + path) is allowed


def test_robots_a_group_for_askdb_replaces_the_general_one():
    robots = website.Robots()
    robots.parse("User-agent: *\nAllow: /\n\nUser-agent: askdb\nDisallow: /\n".splitlines())
    assert not robots.can_fetch("askdb", "https://example.test/a")


# --- proxy: a stand-in on 127.0.0.1; "site.test" does not resolve, as behind a company proxy


class StandInProxy:
    """CONNECT is tunnelled to `upstream` whatever name is asked; a plain GET is answered from `pages`."""

    def __init__(self):
        self.seen, self.pages, self.upstream, self.status = [], {}, None, 200
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def do_CONNECT(self):
                proxy.seen.append((f"CONNECT {self.path}", self.headers.get("Proxy-Authorization")))
                self.send_response(proxy.status)
                self.end_headers()
                if proxy.status != 200:
                    return
                with socket.create_connection(("127.0.0.1", proxy.upstream), 5) as far:
                    ends = {self.connection: far, far: self.connection}
                    while True:
                        for ready in selecting.select(list(ends), [], [], 5)[0] or [None]:
                            data = ready.recv(65536) if ready else b""
                            if not data:
                                return
                            ends[ready].sendall(data)

            def do_GET(self):
                proxy.seen.append((f"GET {self.path}", self.headers.get("Proxy-Authorization")))
                body = proxy.pages.get(self.path)
                self.send_response(proxy.status if proxy.status != 200 else 200 if body else 404)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body or "")))
                self.end_headers()
                self.wfile.write((body or "").encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()


@pytest.fixture
def proxy(monkeypatch, seams):
    stand_in = StandInProxy()
    seams.hosts.clear()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("http_proxy", "https_proxy"):
        monkeypatch.setenv(name, f"http://kim:s3cr%40t@127.0.0.1:{stand_in.port}")
    yield stand_in
    stand_in.server.shutdown()
    stand_in.server.server_close()


def test_proxy_http_uses_credentials_without_showing_them(proxy):
    proxy.pages["http://site.test/"] = "<p>hello</p>"
    assert website.probe("site.test", 80, "http") == "public"
    assert website.check("http://site.test/", "public") == "http://site.test/"
    token = "Basic " + base64.b64encode(b"kim:s3cr@t").decode()
    assert proxy.seen[-1] == ("GET http://site.test/", token)
    assert "s3cr" not in repr(website.proxy_for("http", "site.test", 80))
    for status, words in ((407, ("407", "NTLM")), (502, ("HTTP 502", "경유"))):
        proxy.status = status
        with pytest.raises(RuntimeError) as error:
            website.check("http://site.test/", "public")
        assert all(w in str(error.value) for w in (*words, f"127.0.0.1:{proxy.port}"))
        assert "s3cr" not in str(error.value) and "kim" not in str(error.value)


@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl 없음")
def test_proxy_connect_verifies_the_real_host(proxy, tmp_path, monkeypatch):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=site.test", "-addext", "subjectAltName=DNS:site.test",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    site = Site(tls)
    site.pages["/"] = "<p>hello</p>"
    proxy.upstream = site.port
    try:
        with pytest.raises(RuntimeError, match="인증서.*경유"):  # not trusted yet
            website.check("https://site.test/", "public")
        trusting = ssl.create_default_context(cafile=str(cert))
        monkeypatch.setattr(website, "tls_context", lambda: trusting)
        assert website.check("https://site.test/", "public") == "https://site.test/"
        assert proxy.seen[-1][0] == "CONNECT site.test:443" and proxy.seen[-1][1]
        with pytest.raises(RuntimeError, match="인증서"):
            website.check("https://evil.test/", "public")
        proxy.status = 403
        with pytest.raises(RuntimeError, match="프록시 127.*거부.*403"):
            website.check("https://site.test/", "public")
    finally:
        site.close()


def test_proxy_refused_connection_names_the_proxy(proxy, monkeypatch):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setenv("http_proxy", f"127.0.0.1:{port}")
    with pytest.raises(RuntimeError, match=f"프록시 127.0.0.1:{port} 에 연결하지 못했습니다"):
        website.check("http://site.test/", "public")


def test_proxy_is_not_used_for_internal_or_forbidden_targets(proxy, seams, monkeypatch):
    seams.hosts.update({"inner.test": ["10.0.0.1"], "10.0.0.1": ["10.0.0.1"],
                        "meta.test": ["169.254.169.254"]})
    seams.kinds["10.0.0.1"] = "private"
    for host in ("inner.test", "10.0.0.1", "meta.test"):
        with pytest.raises(RuntimeError):
            website.fetch(f"http://{host}/", "public", time.monotonic() + 5)
    with pytest.raises(RuntimeError):
        website.addresses("999.1", 80, "public", proxied=True)
    for host in ("localhost", "a.localhost", "127.0.0.1", "::1", "::ffff:127.0.0.1"):
        assert website.proxy_for("http", host, 80) is None
    monkeypatch.setattr(website.Pinned, "connect", lambda self: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):  # registered as internal: direct
        website.fetch("http://inner.test/", "private", time.monotonic() + 5)
    monkeypatch.setenv("NO_PROXY", "site.test")
    assert website.proxy_for("http", "site.test", 80) is None
    assert not proxy.seen


def test_proxy_typed_in_settings_keeps_the_password_in_the_vault(proxy, monkeypatch, tmp_path):
    from askdb import backends, netconf, vault, web_net

    for name in ("http_proxy", "https_proxy"):
        monkeypatch.delenv(name)
    address = f"127.0.0.1:{proxy.port}"
    form = {"mode": "manual", "address": address, "no_proxy": "", "user": "lee", "password": "pw-9z!Q"}
    web_net.save(form)
    kept = backends.settings_path().read_text(encoding="utf-8")
    assert address in kept and "pw-9z" not in kept and "lee" not in kept
    assert "pw-9z" not in repr(web_net.view()) and web_net.view()["secret"] == {"present": True}

    proxy.pages["http://site.test/"] = "<p>hello</p>"
    again = {"mode": "manual", "address": address, "url": "http://site.test/"}
    assert web_net.check(again) == {"ok": True, "message": f"프록시 {address} 를 거쳐 접속했습니다 (HTTP 200)."}
    assert proxy.seen[-1] == ("GET http://site.test/", "Basic " + base64.b64encode(b"lee:pw-9z!Q").decode())
    assert website.check("http://site.test/", "public") == "http://site.test/"  # what collecting uses

    proxy.status = 407
    answer = web_net.check(again)
    assert not answer["ok"] and "407" in answer["message"] and "pw-9z" not in answer["message"]

    assert website.proxy_for("http", "a.corp.local", 80).port == proxy.port
    web_net.save({"mode": "manual", "address": address, "no_proxy": "*.corp.local"})
    assert website.proxy_for("http", "a.corp.local", 80) is None
    web_net.save({"mode": "manual", "address": "other.test:3128"})  # the password was for the old address
    assert vault.describe(netconf.REF)["present"] is False
    web_net.save({"mode": "off"})
    assert website.proxy_for("http", "site.test", 80) is None
    for bad in ("u:pw@host:1", "host", "host:99999", "a b:1", "h:1\r\nX: y"):
        with pytest.raises(ValueError) as error:
            netconf.check_address(bad)
        assert "pw" not in str(error.value)


class FakeWinHttp:
    """What WinHTTP and GlobalFree do, on the ctypes structures the module passes."""

    def __init__(self, script="http://wpad.corp/proxy.pac", answer=None, fixed=None, detect=False):
        self.script, self.answer, self.fixed, self.detect = script, answer, fixed, detect
        self.buffers, self.freed, self.asked, self.closed = {}, [], [], 0

    def text(self, value):
        if value is None:
            return None
        buffer = ctypes.create_unicode_buffer(value)
        self.buffers[ctypes.addressof(buffer)] = buffer
        return ctypes.addressof(buffer)

    def WinHttpGetIEProxyConfigForCurrentUser(self, ref):
        ie = ref._obj
        ie.fAutoDetect, ie.lpszAutoConfigUrl, ie.lpszProxy = self.detect, self.text(self.script), self.text(self.fixed)
        return 1

    def WinHttpOpen(self, *args):
        return 7

    def WinHttpSetTimeouts(self, *args):
        return 1

    def WinHttpCloseHandle(self, handle):
        self.closed += 1

    def WinHttpGetProxyForUrl(self, session, url, options, info):
        self.asked.append((url, options._obj.dwFlags, options._obj.lpszAutoConfigUrl))
        if self.answer is None:
            return 0
        info._obj.dwAccessType = 3 if self.answer else 1
        info._obj.lpszProxy = self.text(self.answer or None)
        return 1

    def GlobalFree(self, pointer):
        self.freed.append(pointer)


@pytest.fixture
def windows(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})

    def use(**kwargs):
        fake = FakeWinHttp(**kwargs)
        monkeypatch.setattr(winproxy, "_load", lambda: (fake, fake))
        winproxy._kept.clear()
        return fake
    yield use
    winproxy._kept.clear()


def test_windows_proxy_script_is_asked_through_winhttp(windows):
    fake = windows(answer="http=a.corp:80;https=b.corp:8443")
    assert website.proxy_for("https", "site.test", 443).shown == "b.corp:8443"
    assert website.proxy_for("https", "site.test", 443).shown == "b.corp:8443"
    assert fake.asked == [("https://site.test:443/", winproxy.CONFIG_URL, fake.script)]  # kept for a while
    assert len(fake.freed) == 2 and fake.closed == 1  # the script's address and the proxy list
    assert website.proxy_for("http", "localhost", 80) is None and len(fake.asked) == 1

    windows(answer="", fixed="fixed.corp:80")  # the script says direct
    assert website.proxy_for("https", "site.test", 443) is None

    windows(answer=None)  # the script cannot be read
    assert website.proxy_for("https", "site.test", 443) is None
    assert winproxy.FAILED in website._no_proxy_hint("https", "site.test", 443)

    windows(script=None, detect=True, answer=None)  # 자동 검색 finds nothing: the usual hint only
    assert website._no_proxy_hint("https", "site.test", 443) == website.PROXY_HINT


def test_a_source_without_the_proxy_box_connects_directly(windows):
    windows(answer="a.corp:80")
    with website.direct_only(True):
        assert website.proxy_for("https", "site.test", 443) is None
    assert website.proxy_for("https", "site.test", 443).shown == "a.corp:80"


@pytest.mark.parametrize("password", ["12#abc", "12/abc", "12?abc", "p@12#abc"])
def test_a_badly_encoded_proxy_password_is_never_shown_as_a_host(monkeypatch, password):
    from askdb import web_net

    value = f"http://hong:{password}@proxy.example.com:8080"
    monkeypatch.setattr(web_net.urllib.request, "getproxies", lambda: {"http": value, "https": value})
    monkeypatch.setattr(website.winproxy, "lookup", lambda *a: (None, ""))
    monkeypatch.setattr(website.urllib.request, "proxy_bypass", lambda target: False)
    assert set(web_net.detected().values()) == {"읽을 수 없는 값"}
    token = website._PROXY.set({"mode": "auto", "address": "", "no_proxy": "", "userpass": None})
    try:
        with pytest.raises(website.ProxyError) as error:
            website.proxy_for("https", "site.example.com", 443)
    finally:
        website._PROXY.reset(token)
    assert "hong" not in str(error.value) and "abc" not in str(error.value)
