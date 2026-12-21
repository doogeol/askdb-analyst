"""The share modes (개인 IP, 테일스케일, 일반 오픈 공유), the access code of a link, the Host check of the
listener, a changed address, the self-check, links to dashboards and the desktop app's own server.
No test opens anything on this PC's network: the address a listener "holds" is recorded and a loopback socket
stands in for it (`recording`), Tailscale and the adapter table are made up."""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import control, lanaccess, netaddr, ports, reach, share, share_server, tailnet, web
from tests.test_share_link import (BOOKS, HERE, REL, client, free_port, make, path_of, project, raw,  # noqa: F401
                                   write, only_here)  # noqa: F401
from tests.test_wiki_assets import API, BASE, PORT, TOKEN  # noqa: F401

LAN, LAN2, TAIL = "192.168.0.23", "192.168.0.77", "100.101.12.7"
STATIC = Path(web.__file__).parent / "static"


def item(ip, group="personal", usable=True, recommended=False, adapter="Wi-Fi", gateway=True, up=True):
    return {"ip": ip, "kind": "lan", "group": group, "label": "시험", "usable": usable, "recommended": recommended,
            "adapter": adapter, "description": "", "gateway": gateway, "up": up, "warning": None, "dns_suffix": ""}


@pytest.fixture
def pc(monkeypatch):
    """This PC for a test: an adapter table that can change, every address 'present' while listed, and a recorder of
    what the listener was asked to hold (it really holds a loopback socket instead)."""
    state = {"table": [item(LAN, recommended=True)], "bound": [], "gone": set()}
    real = ports.bind

    def fake_bind(address, preferred, **options):
        state["bound"].append(address)
        return real(HERE, 0, **{k: v for k, v in options.items() if k == "reuse"})

    monkeypatch.setattr(ports, "bind", fake_bind)
    monkeypatch.setattr(share, "candidates", lambda fresh=False: state["table"])
    monkeypatch.setattr(share, "present", lambda address: address not in state["gone"])
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: state["table"])
    return state


def tailscale(monkeypatch, state="running", ip=TAIL, name="pc.tail1234.ts.net"):
    found = {"state": state, "ip": ip if state == "running" else None, "name": name if state == "running" else None,
             "tailnet": "owner@example.com", "message": "Tailscale이 꺼져 있습니다. 작업 표시줄(메뉴 막대)의 Tailscale에서 Connect를 누르세요."
             if state != "running" else "Tailscale이 연결되어 있습니다.", "next_step": "", "note": tailnet.NOTE, "who": tailnet.WHO}
    holder = {"now": found}
    monkeypatch.setattr(tailnet, "status", lambda fresh=False: holder["now"])
    return holder


def fetch(port, path, host=None, method="GET", headers=(), body=b""):
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host if host is not None else f'{HERE}:{port}'}", "Connection: close", *headers]
    if body:
        lines.append(f"Content-Length: {len(body)}")
    answer = raw(port, ("\r\n".join(lines) + "\r\n\r\n").encode() + body)
    head, _, rest = answer.partition(b"\r\n\r\n")
    top = head.decode("latin-1").split("\r\n")
    return int(top[0].split()[1]), {k.lower(): v for k, v in (line.split(": ", 1) for line in top[1:])}, rest


def enable(c, **body):
    reply = c.put("/api/share", json={"enabled": True, "consent": True, "port": free_port(), **body})
    assert reply.status_code == 200, reply.text
    return reply.json()


# --- which address each mode binds ---------------------------------------------------------------------------------

def test_personal_binds_the_chosen_address_and_the_link_says_it(project, pc):
    write(project, REL, "본문")
    with client(project) as c:
        enable(c, address=LAN)
        made, _ = make(c)
        assert made.status_code == 201 and pc["bound"] == [LAN], "never 0.0.0.0, never another address"
        port = c.app.state.sharing.listener.port
        assert made.json()["url"].startswith(f"http://{LAN}:{port}/s/")
        assert fetch(port, path_of(made.json()["url"]), host=f"{LAN}:{port}")[0] == 200
        assert fetch(port, path_of(made.json()["url"]))[0] == 421, "this PC's own 127.0.0.1 is not a name the link carries"


def test_tailscale_binds_only_the_tailscale_address_and_links_say_the_name_or_the_address(project, pc, monkeypatch):
    write(project, REL, "본문")
    tailscale(monkeypatch)
    with client(project) as c:
        state = enable(c, mode="tailscale")
        assert state["mode"] == "tailscale" and state["tailscale"]["ip"] == TAIL and state["address"] is None
        made, _ = make(c)
        assert made.status_code == 201 and pc["bound"] == [TAIL] and "0.0.0.0" not in pc["bound"]
        port = c.app.state.sharing.listener.port
        assert made.json()["url"].startswith(f"http://pc.tail1234.ts.net:{port}/s/")
        path = path_of(made.json()["url"])
        for host in (f"pc.tail1234.ts.net:{port}", f"{TAIL}:{port}", f"PC.Tail1234.TS.net:{port}"):
            assert fetch(port, path, host=host)[0] == 200, host
        assert fetch(port, path, host=f"{LAN}:{port}")[0] == 421, "the LAN address is not served in this mode"
        c.put("/api/share", json={"tailscale_host": "ip"})
        row = c.get(BOOKS).json()["links"][0]
        assert row["url"].startswith(f"http://{TAIL}:{port}/s/")
        assert c.put("/api/share", json={"tailscale_host": "dns"}).status_code == 400
        assert "열 수 있는 사람" in c.get("/api/share").json()["tailscale_who"]


def test_tailscale_that_is_not_running_binds_nothing_and_says_what_to_do(project, pc, monkeypatch):
    write(project, REL, "본문")
    tailscale(monkeypatch, "stopped")
    with client(project) as c:
        enable(c, mode="tailscale")
        made, _ = make(c)
        assert made.status_code == 409 and made.json()["code"] == "tailscale"
        assert "Connect를 누르세요" in made.json()["error"]
        assert pc["bound"] == [] and share.rows(project) == [] and not c.app.state.sharing.listener.running


def test_open_mode_needs_the_confirmation_of_this_run_and_then_binds_every_adapter(project, pc):
    write(project, REL, "본문")
    pc["table"] = [item(LAN, recommended=True), item("172.17.0.1", "virtual", adapter="docker0", gateway=False)]
    with client(project) as c:
        enable(c, address=LAN)
        refused = c.put("/api/share", json={"mode": "open"})
        assert refused.status_code == 409 and refused.json()["code"] == "open_confirm"
        assert share.settings()["mode"] == "personal"
        assert c.post("/api/share/open-confirm", json={"consent": False}).status_code == 400
        assert not c.app.state.sharing.open_confirmed
        assert c.post("/api/share/open-confirm", json={"consent": True}).json()["open_confirmed"] is True
        on = c.put("/api/share", json={"mode": "open"}).json()
        assert on["mode"] == "open" and on["default_expiry"] == "1d", "a new link in open mode ends after a day"
        assert on["open_warning"] == "이 링크를 아는 누구나 볼 수 있습니다 · 암호화되지 않은 HTTP"
        made, _ = make(c, "1d")
        assert made.status_code == 201 and pc["bound"][-1] == "0.0.0.0"
        port = c.app.state.sharing.listener.port
        assert made.json()["url"].startswith(f"http://{LAN}:{port}/s/"), "the recommended address, not the first virtual one"
        path = path_of(made.json()["url"])
        assert fetch(port, path, host=f"{LAN}:{port}")[0] == 200 and fetch(port, path, host=f"172.17.0.1:{port}")[0] == 200
        assert fetch(port, path, host=f"evil.example:{port}")[0] == 421
        c.put("/api/share", json={"host": "share.example.org"})
        assert fetch(port, path, host=f"share.example.org:{port}")[0] == 200, "a name the person's network forwards"
        assert c.get("/api/share").json()["shown_host"] == "share.example.org"


def test_open_mode_asks_again_after_a_restart_and_is_never_armed_without_it(project, pc):
    write(project, REL, "본문")
    with client(project) as c:
        enable(c, address=LAN)
        c.post("/api/share/open-confirm", json={"consent": True})
        assert c.put("/api/share", json={"mode": "open"}).status_code == 200
    pc["bound"].clear()
    with client(project) as c:  # a new run: the setting is kept, the confirmation is not
        assert share.settings()["mode"] == "open" and c.get("/api/share").json()["open_confirmed"] is False
        made, _ = make(c)
        assert made.status_code == 409 and made.json()["code"] == "open_confirm"
        assert pc["bound"] == [] and share.rows(project) == []
        assert c.post(f"{BOOKS}/s0123456789/resume", json={}).status_code in (404, 409)
        assert c.post("/api/share/start", json={}).json()["code"] == "open_confirm"
        c.post("/api/share/open-confirm", json={"consent": True})
        assert make(c)[0].status_code == 201 and pc["bound"] == ["0.0.0.0"]
        c.put("/api/share", json={"mode": "personal", "address": LAN})
        assert c.get("/api/share").json()["open_confirmed"] is False, "leaving open mode takes the confirmation back"


def test_a_page_can_never_be_listened_for_on_every_adapter_outside_open_mode(project, pc):
    async def start():
        with pytest.raises(share.ShareError):
            await share.Listener(None).start("0.0.0.0", free_port())
    asyncio.run(start())
    assert share.kind_of("0.0.0.0") is None


def test_the_open_confirmation_is_for_this_pc_only():
    from askdb import web as webmod
    assert "/api/share/open-confirm" in webmod.FROM_HERE_ONLY


# --- links per mode: the host written in the address ----------------------------------------------------------------

def test_the_host_of_a_link_per_mode(pc, monkeypatch):
    sharing = share.Sharing(lambda: [])
    pc["table"] = [item(LAN, recommended=True)]
    conf = {**share.settings(), "address": LAN}
    assert sharing.host(conf) == LAN
    assert sharing.host({**conf, "host": "pc-name.company.local"}) == "pc-name.company.local"
    assert sharing.host({**conf, "host": "2001:db8::7"}) == "2001:db8::7" and netaddr.url_host("2001:db8::7") == "[2001:db8::7]"
    assert sharing.host({**conf, "mode": "open"}) == LAN
    assert sharing.host({**conf, "mode": "open", "host": "203.0.113.9"}) == "203.0.113.9"
    holder = tailscale(monkeypatch)
    assert sharing.host({**conf, "mode": "tailscale", "host": "ignored.example"}) == "pc.tail1234.ts.net"
    assert sharing.host({**conf, "mode": "tailscale", "tailscale_host": "ip"}) == TAIL
    holder["now"] = {**holder["now"], "name": None}
    assert sharing.host({**conf, "mode": "tailscale"}) == TAIL, "no name known: the address"
    tailscale(monkeypatch, "needs_login")
    assert sharing.host({**conf, "mode": "tailscale"}) is None


def test_an_ipv6_host_is_bracketed_in_the_link_and_in_the_allowed_hosts(pc):
    hosts = share.Sharing.hosts_for({**share.settings(), "host": "2001:db8::7"}, LAN, 8780)
    assert hosts == {f"{LAN}:8780", "[2001:db8::7]:8780"}


# --- the access code ------------------------------------------------------------------------------------------------

def serve(tmp_path, code=None, hosts=None, clock=lambda: 1000.0):
    page = tmp_path / "s.html"
    page.write_bytes("<h1>비밀 본문</h1>".encode())
    token = "A" * 43
    table = share_server.Table()
    table.set({share_server.token_sha(token): share_server.Entry("s1", str(page), 2000.0, None,
                                                                 share_server.make_code(code) if code else None)})
    table.set_hosts(hosts)
    return share_server.App(table, clock=clock), token, table


def drive(app, method="GET", path=None, headers=(), body=b"", client_ip="203.0.113.5", token="A" * 43, query=b""):
    path = path or f"/s/{token}"
    if method == "POST" and not any(k.lower() == "content-length" for k, _ in headers):
        headers = [*headers, ("content-length", str(len(body)))]
    scope = {"type": "http", "method": method, "raw_path": path.encode(), "path": path, "query_string": query,
             "headers": [(k.lower().encode(), v.encode("latin-1")) for k, v in headers], "client": (client_ip, 5555)}
    messages, sent = [{"type": "http.request", "body": body, "more_body": False}], []

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return (start["status"], {k.decode().lower(): v.decode("latin-1") for k, v in start["headers"]},
            b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))


FORM = ("content-type", "application/x-www-form-urlencoded")


def test_a_link_with_a_code_shows_a_form_first_and_the_snapshot_only_after_the_right_code(tmp_path):
    app, token, _ = serve(tmp_path, "열쇠 1234")
    status, headers, body = drive(app)
    assert status == 200 and "비밀 본문".encode() not in body
    text = body.decode()
    assert "이 링크에는 접근 코드가 필요합니다" in text and 'type="password"' in text and 'name="code"' in text
    assert "<style" not in text and "<script" not in text and "style=" not in text
    assert headers["content-security-policy"] == ("default-src 'none'; form-action 'self'; frame-ancestors 'none'; "
                                                  "base-uri 'none'; sandbox allow-forms")
    assert drive(app, "HEAD")[0] == 200 and drive(app, "HEAD")[2] == b""
    wrong = drive(app, "POST", headers=[FORM], body=b"code=nope")
    assert wrong[0] == 403 and "코드가 맞지 않습니다" in wrong[2].decode() and "set-cookie" not in wrong[1]
    assert app.limiter.misses["203.0.113.5"], "a wrong code counts as a miss"
    right = drive(app, "POST", headers=[FORM], body="code=%EC%97%B4%EC%87%A0+1234".encode())
    assert right[0] == 303 and right[1]["location"] == f"/s/{token}"
    cookie = right[1]["set-cookie"]
    assert cookie.startswith("sc=") and "HttpOnly" in cookie and f"Path=/s/{token}" in cookie and "SameSite" in cookie
    value = cookie.split(";")[0]
    opened = drive(app, headers=[("cookie", value)])
    assert opened[0] == 200 and "비밀 본문".encode() in opened[2]
    assert drive(app, headers=[("cookie", "sc=" + "0" * 64)])[0] == 200 and "비밀 본문".encode() not in drive(app, headers=[("cookie", "sc=" + "0" * 64)])[2]


def test_the_cookie_of_one_link_or_one_run_opens_nothing_else(tmp_path):
    app, token, table = serve(tmp_path, "코드 4321")
    cookie = drive(app, "POST", headers=[FORM], body="code=%EC%BD%94%EB%93%9C+4321".encode())[1]["set-cookie"].split(";")[0]
    other = "B" * 43
    table.set({**table._entries, share_server.token_sha(other): share_server.Entry("s2", str(tmp_path / "s.html"), 2000.0, None,
                                                                                 share_server.make_code("코드 4321"))})
    assert "비밀 본문".encode() not in drive(app, path=f"/s/{other}", headers=[("cookie", cookie)])[2], "same code, other link"
    assert "비밀 본문".encode() in drive(app, headers=[("cookie", cookie)])[2]
    again, _, _ = serve(tmp_path, "코드 4321")  # a new run signs its own cookies: the old ones are void
    assert "비밀 본문".encode() not in drive(again, headers=[("cookie", cookie)])[2]
    table.set({share_server.token_sha(token): share_server.Entry("s1", str(tmp_path / "s.html"), 2000.0, None,
                                                                 share_server.make_code("코드 4321"))})
    assert "비밀 본문".encode() not in drive(app, headers=[("cookie", cookie)])[2], "a new code (a new hash) voids the cookie"


def test_a_post_is_only_for_a_link_with_a_code_and_only_a_small_form(tmp_path):
    plain, token, _ = serve(tmp_path)
    assert drive(plain, "POST", headers=[FORM], body=b"code=1234")[0] == 405
    app, token, _ = serve(tmp_path, "abcd")
    assert drive(app, "POST", headers=[FORM], body=b"code=" + b"a" * 600)[0] == 400
    assert drive(app, "POST", headers=[("content-type", "application/json")], body=b'{"code":"abcd"}')[0] == 400
    assert drive(app, "POST", headers=[FORM, ("transfer-encoding", "chunked")], body=b"code=abcd")[0] == 400
    assert drive(app, "POST", headers=[FORM], body=b"")[0] == 400 or drive(app, "POST", headers=[FORM], body=b"")[0] == 403
    assert drive(app, "POST", headers=[FORM], body=b"code=abcd", query=b"x=1")[0] == 405, "a query makes it no link"
    assert drive(app, "POST", headers=[FORM], body=b"code=a")[0] == 403, "too short is simply wrong"


def test_guessing_a_code_is_blocked_after_twenty_wrong_ones(tmp_path):
    app, token, _ = serve(tmp_path, "정답 5678")
    codes = [drive(app, "POST", headers=[FORM], body=f"code=guess{n}".encode(), client_ip="198.51.100.9")[0] for n in range(share_server.MISSES + 2)]
    assert codes[:share_server.MISSES] == [403] * share_server.MISSES and codes[-1] == 429
    right = drive(app, "POST", headers=[FORM], body="code=%EC%A0%95%EB%8B%B5+5678".encode(), client_ip="198.51.100.9")
    assert right[0] == 429, "the right code from a blocked address waits too"
    assert drive(app, "POST", headers=[FORM], body="code=%EC%A0%95%EB%8B%B5+5678".encode(), client_ip="198.51.100.10")[0] == 303


def test_a_code_is_kept_as_a_salted_hash_and_checked_the_same_every_time():
    salt, digest = share_server.make_code("나의 코드")
    assert share_server.check_code((salt, digest), "나의 코드") and not share_server.check_code((salt, digest), "나의 코드 ")
    assert share_server.make_code("나의 코드") != (salt, digest), "a new salt each time"
    assert "나의" not in salt + digest and digest.split(":")[0] in ("scrypt", "pbkdf2")
    for bad in (None, 5, "abc", "x" * 65, ""):
        assert not share_server.check_code((salt, digest), bad)
    for broken in (None, ("zz", digest), (salt, "md5:00"), (salt,), ("", ""), 5):
        assert not share_server.check_code(broken, "나의 코드")
    assert not share_server.code_ok("abc") and share_server.code_ok("abcd") and not share_server.code_ok("a" * 65)


def test_a_link_made_with_a_code_keeps_no_trace_of_it_and_the_code_can_change(project, pc):
    write(project, REL, "본문 내용")
    with client(project) as c:
        enable(c, address=LAN)
        build = c.post(API + "/share/build", json={"path": REL}).json()["build"]
        made = c.post(BOOKS, json={"build": build, "expires": "1d", "code": "문 열어줘 99"})
        assert made.status_code == 201
        assert c.post(BOOKS, json={"build": build, "expires": "1d", "code": "abc"}).status_code == 400
        assert c.post(BOOKS, json={"build": build, "expires": "1d", "code": 12345}).status_code == 400
        sid, path = made.json()["id"], path_of(made.json()["url"])
        port = c.app.state.sharing.listener.port
        host = f"{LAN}:{port}"
        book = share.book_path(project).read_text("utf-8")
        assert "문 열어줘" not in book and "code_hash" in book and "code_salt" in book
        assert "문 열어줘" not in share.log_path().read_text("utf-8") if share.log_path().exists() else True
        assert c.get(BOOKS).json()["links"][0]["coded"] is True
        status, _, body = fetch(port, path, host=host)
        assert status == 200 and "접근 코드가 필요합니다".encode() in body and "본문 내용".encode() not in body
        done = fetch(port, path, host=host, method="POST", headers=["Content-Type: application/x-www-form-urlencoded"],
                     body="code=%EB%AC%B8+%EC%97%B4%EC%96%B4%EC%A4%98+99".encode())
        assert done[0] == 303 and done[1]["location"] == path
        cookie = done[1]["set-cookie"].split(";")[0]
        status, _, body = fetch(port, path, host=host, headers=[f"Cookie: {cookie}"])
        assert status == 200 and "본문 내용".encode() in body
        # a new code voids the old cookie; no code makes the link plain
        assert c.put(f"{BOOKS}/{sid}/code", json={"code": "새 코드 1234"}).json() == {"coded": True}
        assert "본문 내용".encode() not in fetch(port, path, host=host, headers=[f"Cookie: {cookie}"])[2]
        assert c.put(f"{BOOKS}/{sid}/code", json={"code": "abc"}).status_code == 400
        assert c.put(f"{BOOKS}/{sid}/code", json={"code": None}).json() == {"coded": False}
        assert "본문 내용".encode() in fetch(port, path, host=host)[2]
        assert c.put(f"{BOOKS}/{sid}/code", json={"code": "다시 걸기 1"}).status_code == 200
        rotated = path_of(c.post(f"{BOOKS}/{sid}/rotate", json={}).json()["url"])
        assert "접근 코드가 필요합니다".encode() in fetch(port, rotated, host=host)[2], "a new key keeps the code"
        assert c.put(f"{BOOKS}/s0000000000/code", json={"code": "abcd"}).status_code == 404


# --- the listener reads and nothing else --------------------------------------------------------------------------

PATHS = ["/", "/static/app.js", "/api/status", "/api/projects/x/chats", "/api/share", "/s", "/s/", "/s/short", "/s/" + "A" * 42,
         "/s/" + "A" * 44, "/s/" + "A" * 43 + "/x", "/s/" + "A" * 43 + "/", "/s/%41" + "A" * 42, "//s/" + "A" * 43,
         "/s/" + "A" * 43 + "%2f..", "/../etc/passwd", "/remote", "/_askdb/hello"]


def test_every_method_and_path_the_listener_does_not_serve_is_refused(tmp_path):
    app, token, _ = serve(tmp_path)
    coded, ctoken, _ = serve(tmp_path, "abcd")
    ok = {("GET", f"/s/{token}"), ("HEAD", f"/s/{token}")}
    serial = iter(range(10 ** 6))
    for method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT", "PROPFIND"):
        for path in [*PATHS, f"/s/{token}"]:
            for target in (app, coded):
                wanted = (method, path) in ok and target is app
                status, headers, body = drive(target, method, path, client_ip=f"10.9.{(n := next(serial)) // 250}.{n % 250}",
                                              headers=[FORM] if method == "POST" else [])
                if wanted:
                    assert status == 200 and ("비밀 본문".encode() in body or method == "HEAD"), (method, path)
                else:
                    assert status in (400, 403, 404, 405, 410, 200) and "비밀 본문".encode() not in body, (method, path, status)
                    if status == 200:  # the only 200 besides the snapshot: the code form of a coded link
                        assert target is coded and path == f"/s/{ctoken}" and (b'type="password"' in body or method == "HEAD")
                    if method not in ("GET", "HEAD"):
                        assert status in (400, 405, 403, 404), (method, path, status)
        assert drive(app, method, f"/s/{token}", query=b"a=1", client_ip="10.8.8.8")[2] != "비밀 본문".encode()


def test_a_websocket_is_closed_at_once():
    async def run():
        sent = []

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)
        await share_server.App(share_server.Table())({"type": "websocket", "headers": []}, receive, send)
        return sent
    assert asyncio.run(run()) == [{"type": "websocket.close"}]


# --- the Host header -------------------------------------------------------------------------------------------------

def test_a_request_must_name_a_host_the_listener_was_given(tmp_path):
    hosts = {f"{LAN}:8780", "pc-name.company.local:8780", "[2001:db8::5]:8780"}
    app, token, table = serve(tmp_path, hosts=hosts)
    good = [f"{LAN}:8780", "pc-name.company.local:8780", "PC-NAME.Company.LOCAL:8780", "[2001:db8::5]:8780", "[2001:DB8::5]:8780"]
    for host in good:
        assert drive(app, headers=[("host", host)], client_ip="10.1.1.1")[0] == 200, host
    for index, host in enumerate(["evil.example:8780", "127.0.0.1.nip.io:8780", "attacker.com", f"{LAN}:8781", f"{LAN}",
                                  "[::1]:8780", "[fe80::1%25eth0]:8780", "[fe80::1%eth0]:8780", "127.0.0.1:8780", "localhost:8780",
                                  f"{LAN}:8780@evil.example", f"evil.example:8780, {LAN}:8780", "", " "]):
        got = drive(app, headers=[("host", host)], client_ip=f"10.2.2.{index}")
        assert got[0] == 421 and "이 주소로는 열 수 없습니다" in got[2].decode() and "비밀 본문".encode() not in got[2], host
        assert app.limiter.misses[f"10.2.2.{index}"], "counted as a miss"
    assert drive(app, headers=[], client_ip="10.3.3.3")[0] == 421, "no Host at all"
    assert drive(app, "POST", headers=[("host", "evil.example:8780")], client_ip="10.3.3.4")[0] == 421
    for _ in range(share_server.MISSES):
        drive(app, headers=[("host", "evil.example:8780")], client_ip="10.4.4.4")
    assert drive(app, headers=[("host", f"{LAN}:8780")], client_ip="10.4.4.4")[0] == 429, "rebinding probes are blocked like other misses"


def test_a_table_that_was_never_given_hosts_checks_none_and_an_empty_one_lets_none_in(tmp_path):
    app, token, table = serve(tmp_path)
    assert table.hosts is None and drive(app, headers=[("host", "anything")])[0] == 200 and drive(app)[0] == 200
    table.set_hosts(())
    assert drive(app, headers=[("host", "anything")])[0] == 421
    table.set_hosts(None)
    assert drive(app)[0] == 200


# --- an address that changes -----------------------------------------------------------------------------------------

def test_an_address_the_person_never_chose_is_followed_and_the_old_link_goes_on_working(project, pc):
    write(project, REL, "본문")
    with client(project) as c:
        state = enable(c)
        assert state["address"] == LAN and state["address_auto"] is True
        made, _ = make(c)
        sharing = c.app.state.sharing
        first, old = sharing.listener.port, made.json()["url"]
        assert old.startswith(f"http://{LAN}:{first}/s/") and share.settings()["address_auto"]
        version = c.get("/api/share").json()["addr_version"]
        pc["table"] = [item(LAN2, recommended=True)]  # the PC moved to another network
        pc["gone"].add(LAN)
        c.portal.call(sharing.tick)
        assert pc["bound"] == [LAN, LAN2] and share.settings()["address"] == LAN2 and sharing.problem is None
        port = sharing.listener.port
        assert fetch(port, path_of(old), host=f"{LAN2}:{port}")[0] == 200, "same key, new address"
        assert fetch(port, path_of(old), host=f"{LAN}:{port}")[0] == 421
        assert c.get("/api/share").json()["addr_version"] != version
        row = c.get(BOOKS).json()["links"][0]
        assert row["host_changed"] is True and row["host"] == LAN
        again = c.post(f"{BOOKS}/{made.json()['id']}/readdress", json={})
        assert again.status_code == 200 and again.json()["url"] == f"http://{LAN2}:{port}/s/{old.rsplit('/', 1)[1]}"
        assert c.get(BOOKS).json()["links"][0]["host_changed"] is False and c.get(BOOKS).json()["links"][0]["host"] == LAN2


def test_an_address_the_person_chose_stops_the_links_when_it_goes(project, pc):
    write(project, REL, "본문")
    with client(project) as c:
        enable(c, address=LAN)
        assert share.settings()["address_auto"] is False
        make(c)
        sharing = c.app.state.sharing
        pc["gone"].add(LAN)
        pc["table"] = [item(LAN2, recommended=True)]
        c.portal.call(sharing.tick)
        assert sharing.problem == share.ADDRESS_GONE and not sharing.listener.running and share.settings()["address"] == LAN


def test_a_new_tailscale_address_is_followed_and_a_stopped_tailscale_stops_the_links(project, pc, monkeypatch):
    write(project, REL, "본문")
    holder = tailscale(monkeypatch)
    with client(project) as c:
        enable(c, mode="tailscale")
        made, _ = make(c)
        sharing = c.app.state.sharing
        holder["now"] = {**holder["now"], "ip": "100.64.0.9"}
        c.portal.call(sharing.tick)
        assert pc["bound"] == [TAIL, "100.64.0.9"]
        port = sharing.listener.port
        assert fetch(port, path_of(made.json()["url"]), host=f"100.64.0.9:{port}")[0] == 200
        holder2 = tailscale(monkeypatch, "stopped")
        c.portal.call(sharing.tick)
        assert not sharing.listener.running and "Connect를 누르세요" in sharing.problem and holder2


def test_a_link_whose_key_this_run_does_not_know_cannot_be_readdressed(project, pc):
    write(project, REL, "본문")
    with client(project) as c:
        enable(c, address=LAN)
        made, _ = make(c)
        c.app.state.sharing.tokens.clear()
        again = c.post(f"{BOOKS}/{made.json()['id']}/readdress", json={})
        assert again.status_code == 409 and again.json()["code"] == "no_token"
        assert again.json()["error"] == "링크의 열쇠는 저장하지 않아서 이 링크는 새로 만들어야 합니다(다시 만들기)."


def test_the_pc_sleeping_stops_the_links_by_the_wall_clock(project, pc):
    write(project, REL, "본문")
    with client(project) as c:
        enable(c, address=LAN)
        make(c)
        sharing = c.app.state.sharing
        now = [time.time()]
        sharing.wall = lambda: now[0]
        c.portal.call(sharing.tick)
        now[0] += share.SWEEP_SECONDS + 5
        c.portal.call(sharing.tick)
        assert sharing.listener.running and sharing.problem is None, "an ordinary pace"
        now[0] += share.SWEEP_SECONDS * 2 + 61  # asyncio's timers stand still while the PC sleeps; the wall clock does not
        c.portal.call(sharing.tick)
        assert not sharing.listener.running and sharing.problem == "PC가 잠자기에서 깨어나 공유를 멈췄습니다. 필요하면 다시 켜세요."
        assert c.get("/api/share").json()["problem"] == sharing.problem
        assert c.post("/api/share/start", json={}).status_code == 200 and sharing.listener.running
        c.put("/api/share", json={"stop_on_sleep": False})
        assert c.get("/api/share").json()["stop_on_sleep"] is False
        c.portal.call(sharing.tick)
        now[0] += 10 * 3600
        c.portal.call(sharing.tick)
        assert sharing.listener.running, "the person turned the stop off"


def test_the_modes_and_options_are_saved_and_a_bad_one_is_refused(project, pc):
    with client(project) as c:
        assert c.get("/api/share").json()["mode"] == "personal"
        assert c.get("/api/share").json()["stop_on_sleep"] is True
        assert c.put("/api/share", json={"mode": "everywhere"}).status_code == 400
        assert c.put("/api/share", json={"stop_on_sleep": "yes"}).status_code == 400
        saved = json.loads(share.settings_path().read_text("utf-8")) if share.settings_path().exists() else {}
        assert saved.get("mode", "personal") == "personal"
        enable(c, address=LAN)
        data = json.loads(share.settings_path().read_text("utf-8"))
        assert {"mode", "tailscale_host", "stop_on_sleep", "address_auto"} <= set(data)


def test_old_expiry_keys_stay_valid_and_the_screens_offer_five_ends():
    for key in ("1h", "8h", "1d", "3d", "7d", "30d"):
        assert share.resolve_expiry(key, 1000.0)[0] == 1000.0 + share.CHOICES[key]
    assert share.resolve_expiry("unlimited", 1.0, None, True)[1] is True
    js = (STATIC / "wikishare.js").read_text("utf-8")
    assert '["1h", "1시간"], ["1d", "1일"], ["7d", "7일"]' in js and '"직접 정함"' in js and '"끄기 전까지"' in js


# --- the self-check ----------------------------------------------------------------------------------------------------

@pytest.fixture
def reached(monkeypatch):
    seen = {"connect": [], "get": []}

    def connect(host, port):
        seen["connect"].append((host, port))
        return ("10.0.0.5", None) if seen.get("fail") is None else (None, "연결되지 않았습니다.")

    monkeypatch.setattr(reach, "connect", connect)
    monkeypatch.setattr(reach, "get_root", lambda target, port, host: seen.get("answer", (404, "링크가 없거나 기간이 끝났습니다.".encode())))
    monkeypatch.setattr(reach, "platform", lambda: seen.get("system", "windows"))
    return seen


def test_the_self_check_says_what_it_proved_and_lists_what_may_still_block(project, pc, reached):
    write(project, REL, "본문")
    pc["table"] = [item(LAN, recommended=True), item("10.8.0.5", "vpn", adapter="Cisco AnyConnect", gateway=True)]
    with client(project) as c:
        enable(c, address=LAN)
        assert reach.NOT_RUNNING in c.post("/api/share/selftest", json={}).json()["blockers"]
        make(c)
        got = c.post("/api/share/selftest", json={}).json()
        assert got["ok"] is True
        assert "이 PC에서 연결된 것만 확인했습니다. 다른 PC에서 열리는지는 그 PC에서 직접 열어 봐야 압니다." in got["message"]
        port = c.app.state.sharing.listener.port
        assert reached["connect"][-1] == (LAN, port)
        text = "\n".join(got["blockers"])
        assert "New-NetFirewallRule" in text and f"-LocalPort {port}" in text and "방화벽 및 네트워크 보호" in text
        assert "VPN이 켜져 있으면 같은 사무실 네트워크에서도 막힐 수 있습니다" in text
        assert any(line.startswith("Windows 방화벽(확인 필요)") for line in got["blockers"])
        reached["answer"] = (200, b"hello")
        other = c.post("/api/share/selftest", json={}).json()
        assert other["ok"] is False and "링크 공유가 답한 것이 아닙니다" in other["message"]
        reached["answer"] = None  # taken but never answered (a firewall that holds the connection, as this Mac's did)
        silent = c.post("/api/share/selftest", json={}).json()
        assert silent["ok"] is False and "방화벽이 이 연결을 막고 있을 가능성이 큽니다" in silent["message"]
        reached["fail"] = True
        down = c.post("/api/share/selftest", json={}).json()
        assert down["ok"] is False and down["message"] == "연결되지 않았습니다." and down["blockers"]


def test_the_blockers_are_honest_about_what_is_known(pc):
    found = [item(LAN, recommended=True), item("172.17.0.1", "virtual", adapter="docker0", gateway=False),
             item("10.8.0.5", "vpn", adapter="AnyConnect", gateway=True)]
    mac = reach.blockers(bound="172.17.0.1", host="172.17.0.1", target="172.17.0.1", port=8780, found=found, system="macos")
    assert any("가상 어댑터(docker0)" in line for line in mac) and reach.VPN_ROUTE in mac
    assert reach.MAC_FIREWALL in mac and not any("New-NetFirewallRule" in line for line in mac)
    assert any("시스템 설정 › 네트워크 › 방화벽" in line for line in mac)
    stray = reach.blockers(bound=LAN, host="10.99.99.99", target="10.99.99.99", port=8780, found=found, system="other")
    assert any("어댑터 주소가 아닙니다" in line for line in stray) and reach.OTHER_FIREWALL in stray
    vpn = reach.blockers(bound="10.8.0.5", host="10.8.0.5", target="10.8.0.5", port=8780, found=found, system="windows")
    assert any("VPN 어댑터(AnyConnect)" in line for line in vpn)
    loop = reach.blockers(bound=None, host=None, target=None, port=8765, found=found, system="windows", loopback_only=True)
    assert loop[0].startswith("이 PC 안(127.0.0.1)에서만 열려 있습니다. '다른 PC에서 접속 허용'을 켜야 합니다")
    named = reach.blockers(bound=LAN, host="pc.company.local", target=LAN, port=8780, found=found, system="windows")
    assert not any("어댑터 주소가 아닙니다" in line for line in named), "a name that resolves to this PC's address"
    tail = reach.blockers(bound=TAIL, host=TAIL, target=TAIL, port=8780, found=[], system="windows",
                          tailscale={"state": "stopped", "message": "Tailscale이 꺼져 있습니다."})
    assert "Tailscale이 꺼져 있습니다." in tail


def test_the_access_self_check_with_the_switch_off_and_on(tmp_path, pc, reached, monkeypatch):
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        post = {"Origin": BASE}
        off = c.post("/api/access/selftest", json={}, headers=post).json()
        assert off["ok"] is False and "이 PC 안(127.0.0.1)에서만 열려 있습니다. '다른 PC에서 접속 허용'을 켜야 합니다" in "\n".join(off["blockers"])
        assert "New-NetFirewallRule" in "\n".join(off["blockers"])
    gate = lanaccess.Gate("k" * 32, {f"{LAN}:{PORT}"}, [f"http://{LAN}:{PORT}/"], LAN, PORT)
    monkeypatch.setattr(reach, "get_root", lambda target, port, host: (303, b""))
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        got = c.post("/api/access/selftest", json={}, headers={"Origin": BASE}).json()
        assert got["ok"] is True and reached["connect"][-1] == (LAN, PORT) and "다른 PC에서 열리는지는 그 PC에서 직접" in got["message"]
        assert got["blockers"] and "방화벽" in "\n".join(got["blockers"])
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate), base_url=f"http://{LAN}:{PORT}") as c:
        c.post("/remote/enter", json={"key": "k" * 32}, headers={"Origin": f"http://{LAN}:{PORT}"})
        assert c.post("/api/access/selftest", json={}, headers={"Origin": f"http://{LAN}:{PORT}"}).status_code == 403, "from this PC only"


def test_the_qr_route_makes_a_code_for_an_http_address_only(project):
    with client(project) as c:
        url = f"http://{LAN}:8780/s/" + "a" * 43
        got = c.post("/api/share/qr", json={"text": url}).json()
        assert got["size"] == len(got["rows"]) == 17 + 4 * ((got["size"] - 17) // 4) and set("".join(got["rows"])) == {"0", "1"}
        for bad in ("https://x.example/", "ftp://x", "javascript:alert(1)", "http://" + "a" * 300, "http://한글", "", "http://x\n"):
            assert c.post("/api/share/qr", json={"text": bad}).status_code == 400, bad
        assert c.post("/api/share/qr", json={}).status_code == 400


# --- the desktop app's own server (the gap) -------------------------------------------------------------------------------

def test_a_local_child_is_this_pcs_server_and_a_daemon_or_tunnel_is_not():
    assert control.local_child(None) and control.local_child(control.Control())
    assert not control.local_child(control.Control(remote="server")) and not control.local_child(control.Control(socket_path="/tmp/x.sock"))
    assert web.cookie_name(PORT, control.Control()) == f"askdb_{PORT}", "no unix socket: the cookie of askdb web"


def test_the_desktop_child_shares_like_askdb_web_and_the_daemon_still_does_not(project, pc):
    write(project, REL, "본문")
    app = web.create_app(project.root.parent, PORT, TOKEN, control.Control())
    assert app.state.sharing.refused is None
    with TestClient(app, base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        c.headers["Origin"] = BASE
        assert c.get("/api/share").json()["allowed"] is True and c.get("/api/access").json()["allowed"] is True
        enable(c, address=LAN)
        made, _ = make(c)
        assert made.status_code == 201 and pc["bound"] == [LAN] and made.json()["url"].startswith(f"http://{LAN}:")
    assert web.create_app(project.root.parent, PORT, TOKEN, control.Control(socket_path="/tmp/askdb-test.sock")).state.sharing.refused == share.NOT_HERE
    app = web.create_app(project.root.parent, PORT, TOKEN, control.Control(remote="server"))
    assert app.state.sharing.refused == share.NOT_HERE and "서버(원격)" in share.NOT_HERE
    with TestClient(app, base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        c.headers["Origin"] = BASE
        assert c.get("/api/share").json()["allowed"] is False and c.get("/api/access").json()["allowed"] is False
        assert c.put("/api/share", json={"enabled": True, "consent": True}).status_code == 403
        assert make(c)[0].status_code == 403


def test_the_desktop_child_opens_the_lan_socket_the_daemon_never_does(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: [item(HERE, recommended=True)])
    lanaccess.save({"enabled": True, "address": None})
    sock, gate = web.lan_socket(free_port(), control.Control())
    try:
        assert sock is not None and gate.on and gate.bound == HERE
    finally:
        sock.close()
    for refused in (control.Control(remote="server"), control.Control(socket_path="/tmp/x.sock")):
        sock, gate = web.lan_socket(free_port(), refused)
        assert sock is None and not gate.on
    sock, gate = web.lan_socket(free_port(), None)
    assert sock is not None
    sock.close()


def test_the_child_lets_the_real_host_in_with_the_key_and_the_restart_route_works(tmp_path):
    host = f"{LAN}:{PORT}"
    gate = lanaccess.Gate("k" * 32, {host}, [f"http://{host}/"], LAN, PORT)
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, control.Control(), lan=gate)
    with TestClient(app, base_url=f"http://{host}") as c:
        assert c.get("/api/status").status_code == 401, "another PC: no key, no entry"
        assert c.post("/remote/enter", json={"key": "k" * 32}, headers={"Origin": f"http://{host}"}).status_code == 200
        assert c.get("/api/status").status_code == 200
        for bad in ("evil.example", f"evil.example:{PORT}", f"{LAN}:{PORT + 1}", "127.0.0.1.nip.io:%d" % PORT):
            assert c.get("/api/status", headers={"Host": bad}).status_code == 400, bad
        assert c.post("/api/access/restart", json={}, headers={"Origin": f"http://{host}"}).status_code == 403, "only from this PC"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN, control.Control(), lan=gate), base_url=BASE) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        assert c.post("/api/access/restart", json={}, headers={"Origin": BASE}).json() == {"restart": True}


def test_the_serve_loop_goes_round_again_for_a_child_that_is_not_stopping():
    text = Path(web.__file__).read_text("utf-8")
    assert "if not again or control is not None and control.stopping:" in text, "a restart is a new app on the same sockets"
    assert "extra, gate = lan_socket(port, control) if port else (None, lanaccess.Gate())" in text, "and the switch is read again"


# --- dashboards ---------------------------------------------------------------------------------------------------------

def dashboard(project, title="분기 보고"):
    from askdb import dash_fs
    made = dash_fs.create(project, "", title, "blank")
    done = dash_fs.patch(project, made["id"], made["sha"], [{"op": "text", "text": "## 요약\n\n매출이 늘었습니다."}])
    return made["id"], done["sha"]


def test_a_dashboard_is_shared_as_a_snapshot_link_and_ends_with_the_dashboard(project, pc):
    ident, sha = dashboard(project)
    dash = f"/api/projects/shop/dash/b/{ident}"
    with client(project) as c:
        enable(c, address=LAN)
        for apps in (True, False):
            built = c.post(f"{dash}/share/build", json={"apps": apps})
            assert built.status_code == 200, built.text
            assert share_server.policy_ok(built.json()["report"]["policy"]), "the page's own policy is one the listener may send"
        build = built.json()["build"]
        preview = c.get(f"{API}/share/builds/{build}")
        assert preview.status_code == 200 and "매출이 늘었습니다".encode() in preview.content
        made = c.post(BOOKS, json={"build": build, "expires": "1d"})
        assert made.status_code == 201, made.text
        port = c.app.state.sharing.listener.port
        path = path_of(made.json()["url"])
        status, headers, body = fetch(port, path, host=f"{LAN}:{port}")
        assert status == 200 and body == preview.content and "default-src 'none'" in headers["content-security-policy"]
        row = c.get(BOOKS).json()["links"][0]
        assert row["kind"] == "dashboard" and row["path"] == f"dash:{ident}" and row["title"] == "분기 보고"
        assert c.get(BOOKS, params={"path": f"dash:{ident}"}).json()["links"][0]["stale"] is False
        gone = c.post("/api/projects/shop/dash/delete", json={"type": "dashboard", "id": ident, "sha": sha})
        assert gone.status_code == 200, gone.text
        assert share.rows(project) == [] and not share.snapshot_path(project, row["id"]).exists()
        assert not c.app.state.sharing.listener.running, "the last link gone: nothing listens"
        assert c.post(f"{dash}/share/build", json={}).status_code == 404


def test_a_dashboard_link_follows_a_rename_and_a_move_by_its_id(project):
    ident, _ = dashboard(project)
    share.create(project, f"dash:{ident}", b"<p>x</p>", "s", "1d", "분기 보고")
    share.follow(project, lambda rel: None)  # every note deleted
    assert [row["path"] for row in share.rows(project)] == [f"dash:{ident}"]
    assert share.drop_dashboards(project, {ident}) == 0 and share.drop_dashboards(project, set()) == 1 and share.rows(project) == []


# --- adapter tables of the three systems --------------------------------------------------------------------------------------

WINDOWS_JSON = json.dumps([
    {"name": "Wi-Fi", "desc": "Intel(R) Wi-Fi 6 AX201 160MHz", "up": True, "ips": ["192.168.0.23"], "gw": ["192.168.0.1"], "dns": "office.local"},
    {"name": "이더넷", "desc": "Realtek PCIe GbE Family Controller", "up": False, "ips": ["169.254.12.9"], "gw": [], "dns": ""},
    {"name": "vEthernet (WSL)", "desc": "Hyper-V Virtual Ethernet Adapter", "up": True, "ips": ["172.28.208.1"], "gw": [], "dns": ""},
    {"name": "Tailscale", "desc": "Tailscale Tunnel", "up": True, "ips": ["100.101.12.7"], "gw": [], "dns": ""},
    {"name": "Cisco AnyConnect", "desc": "Cisco AnyConnect Secure Mobility Client Virtual Miniport Adapter for Windows x64", "up": True,
     "ips": ["10.30.4.8"], "gw": [], "dns": "corp.example"},
])
MAC = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether aa:bb:cc:dd:ee:ff
\tinet 192.168.0.23 netmask 0xffffff00 broadcast 192.168.0.255
\tstatus: active
utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet 100.101.12.7 --> 100.101.12.7 netmask 0xffffffff
bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
\tstatus: active
awdl0: flags=8943<UP,BROADCAST,RUNNING,PROMISC,SIMPLEX,MULTICAST> mtu 1484
\tinet6 fe80::1c2:3ff:fe4:5678%awdl0 prefixlen 64 scopeid 0x10
\tstatus: active
"""
LINUX = ("1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n"
         "2: eth0    inet 192.168.1.5/24 brd 192.168.1.255 scope global dynamic eth0\\       valid_lft 85000sec\n"
         "3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\\       valid_lft forever\n"
         "4: br-1a2b3c4d5e6f    inet 172.18.0.1/16 brd 172.18.255.255 scope global br-1a2b3c4d5e6f\\       valid_lft forever\n"
         "5: wg0    inet 10.6.0.2/24 scope global wg0\\       valid_lft forever\n"
         "6: tailscale0    inet 100.88.1.2/32 scope global tailscale0\\       valid_lft forever\n"
         "7: eth1    inet 169.254.7.7/16 scope link eth1\\       valid_lft forever\n")


def groups(items):
    return {i["ip"]: (i["group"], i["usable"], i["recommended"]) for i in items}


def test_a_windows_laptop_with_wifi_wsl_tailscale_and_an_anyconnect_vpn():
    found = netaddr.classify(netaddr.parse_powershell(WINDOWS_JSON))
    assert groups(found) == {"192.168.0.23": ("personal", True, True), "169.254.12.9": ("linklocal", False, False),
                             "172.28.208.1": ("virtual", True, False), "100.101.12.7": ("tailscale", True, False),
                             "10.30.4.8": ("vpn", True, False)}
    assert netaddr.default_address(found) == "192.168.0.23"


def test_a_mac_with_en0_a_tailscale_utun_a_vm_bridge_and_awdl():
    found = netaddr.classify(netaddr.parse_ifconfig(MAC, "en0"))
    assert groups(found) == {"192.168.0.23": ("personal", True, True), "100.101.12.7": ("tailscale", True, False),
                             "192.168.64.1": ("virtual", True, False)}, "awdl0 has no IPv4 and lo0 is never offered"


def test_a_linux_pc_with_docker_a_bridge_wireguard_tailscale_and_a_link_local_address():
    found = netaddr.classify(netaddr.parse_ip_addr(LINUX, "eth0"))
    assert groups(found) == {"192.168.1.5": ("personal", True, True), "172.17.0.1": ("virtual", True, False),
                             "172.18.0.1": ("virtual", True, False), "10.6.0.2": ("vpn", True, False),
                             "100.88.1.2": ("tailscale", True, False), "169.254.7.7": ("linklocal", False, False)}


def test_with_two_ordinary_adapters_the_one_with_the_default_route_is_recommended():
    table = [{"ip": "192.168.1.5", "name": "이더넷", "up": True, "gateway": False},
             {"ip": "10.20.0.7", "name": "Wi-Fi", "up": True, "gateway": False, "route_default": True}]
    found = netaddr.classify(table)
    assert netaddr.default_address(found) == "10.20.0.7" and found[0]["ip"] == "10.20.0.7"


# --- the screens ------------------------------------------------------------------------------------------------------------

NEW = ("qrcode.js", "sharemode.js", "wikishare.js", "sharesettings.js", "accesssettings.js", "board.js")


def test_the_new_screens_use_no_markup_strings_no_inline_style_and_no_eval():
    for name in NEW:
        text = (STATIC / name).read_text("utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|\.cssText|setAttribute\(\"style\"|\.style\.|\.style\[|window\.open", text), name
        assert "회사" not in text, name
    qr_js = (STATIC / "qrcode.js").read_text("utf-8")
    assert "createElementNS" in qr_js and 'setAttribute("d"' in qr_js and 'role", "img"' in qr_js and "QR 코드: ${url}" in qr_js
    assert qr_js.count("createElementNS(SVG") == 2, "one <svg> and one <path>"


def test_the_screens_say_the_exact_words():
    text = {name: (STATIC / name).read_text("utf-8") for name in NEW + ("settings.js",)}
    every = "\n".join(text.values())
    for words in ("이 주소는 암호화되지 않은 HTTP입니다", "이 링크를 아는 누구나 볼 수 있습니다 · 암호화되지 않은 HTTP",
                  "PC가 잠자기에 들어가면 공유 중지", "개인 IP (기본)", "테일스케일 모드", "일반 오픈 공유",
                  "열 수 있는 사람: 내 tailnet(같은 Tailscale 네트워크)에 로그인된 기기",
                  "이 PC 안(127.0.0.1)에서만 열려 있습니다. '다른 PC에서 접속 허용'을 켜야 합니다",
                  "다른 PC에서 열리는지 확인", "새 주소 복사", "주소가 바뀌었습니다", "링크로 공유…", "접근 코드", "QR 코드: ${url}"):
        assert words in every, words
    assert '["share", "접속 및 공유"' in text["settings.js"]
    for name in ("wikishare.js", "sharesettings.js", "accesssettings.js", "sharemode.js"):
        assert "keepFresh" in text[name], name
    for event in ('"focus"', '"visibilitychange"', "60000"):
        assert event in text["sharemode.js"]
    assert "HTTP_NOTE" in text["sharemode.js"] and "HTTP_NOTE" in text["accesssettings.js"] or "암호화되지 않은 HTTP입니다" in text["accesssettings.js"]
    for name in ("sharesettings.js", "wikishare.js", "accesssettings.js"):
        assert "addressLine" in text[name] and "복사" in (text[name] + text["qrcode.js"]), name
    assert 'btn("QR"' in text["qrcode.js"] and "copyButton" in text["qrcode.js"]
    assert "openDashShare" in text["board.js"] and 'path: `dash:${id}`' in text["wikishare.js"]


def test_the_card_confirms_open_mode_while_sharing_is_off_and_then_turns_it_on(project, pc):
    """0.8.10 browser check: the card confirms, saves mode 'open' with sharing still off, then turns sharing on. The
    save while off dropped the confirmation (a security fix took it back on every 'off' save): open mode never came on."""
    write(project, REL, "본문")
    with client(project) as c:
        assert c.post("/api/share/open-confirm", json={"consent": True}).json()["open_confirmed"] is True
        c.put("/api/share", json={"mode": "open", "enabled": False})
        assert c.get("/api/share").json()["open_confirmed"] is True
        on = c.put("/api/share", json={"enabled": True, "consent": True, "mode": "open"})
        assert on.status_code == 200, on.text
        c.put("/api/share", json={"enabled": False})
        assert c.get("/api/share").json()["open_confirmed"] is False, "turning sharing off takes the confirmation back"


def test_link_dialog_knows_when_personal_address_disappears(project, pc):
    share.save_settings({"enabled": True, "address": LAN, "address_auto": False})
    with client(project) as c:
        assert c.get(BOOKS).json()["personal_ready"]
        pc["table"] = [item(LAN2)]
        assert c.get(BOOKS).json()["personal_ready"] is False
        assert not pc["bound"]
