"""A note as a link served by this PC (design wiki share §2, §4 A9-A18). The listener is the one door
this program opens to other machines, so what is tested is what it will not do. Every socket here is
on 127.0.0.1: the address chooser is replaced, and no test opens anything on this PC's network."""
from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import os
import socket
import sys
import time
from pathlib import Path

import pytest

from starlette.testclient import TestClient

from askdb import share, share_server, web, wiki
from tests.test_wiki_assets import API, BASE, PORT, TOKEN, project  # noqa: F401
from tests.test_wiki_share import write

HERE = "127.0.0.1"
REL = "노트/매출.md"
BOOKS = API + "/shares"


@contextlib.contextmanager
def client(project, signed_in=True):
    # The context-manager form keeps one event loop, so the listener lives between requests.
    with TestClient(web.create_app(project.root.parent, PORT, TOKEN), base_url=BASE) as c:
        if signed_in:
            c.cookies.set(f"askdb_{PORT}", TOKEN)
        c.headers["Origin"] = BASE
        yield c


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((HERE, 0))
        return sock.getsockname()[1]


@pytest.fixture(autouse=True)
def only_here(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("ASKDB_SHARE", raising=False)
    monkeypatch.setattr(share, "candidates",
                        lambda: [{"ip": HERE, "kind": "lan", "label": "시험", "usable": True}])


def switch_on(c, port=None):
    port = port or free_port()
    reply = c.put("/api/share", json={"enabled": True, "consent": True, "address": HERE, "port": port})
    assert reply.status_code == 200, reply.text
    return port


def make(c, expires="7d", path=REL):
    build = c.post(API + "/share/build", json={"path": path}).json()["build"]
    return c.post(BOOKS, json={"build": build, "expires": expires}), build


def drop(c, url):
    return c.request("DELETE", url, json={})  # as the screen sends it


def raw(port: int, request: bytes) -> bytes:
    with socket.create_connection((HERE, port), timeout=5) as sock:
        sock.sendall(request)
        out = b""
        while True:
            try:
                piece = sock.recv(65536)
            except ConnectionError:
                return out
            if not piece:
                return out
            out += piece


def get(port: int, path: str, method: str = "GET", extra: str = "") -> tuple[int, dict, bytes]:
    answer = raw(port, f"{method} {path} HTTP/1.1\r\nHost: {HERE}:{port}\r\nConnection: close\r\n{extra}\r\n".encode())
    head, _, body = answer.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = dict(line.lower().split(": ", 1) for line in lines[1:])
    headers.pop("date", None)
    return int(lines[0].split()[1]), headers, body


def path_of(url: str) -> str:
    return url[url.index("/s/"):]


def closed(port: int) -> bool:
    try:
        socket.create_connection((HERE, port), timeout=2).close()
    except OSError:
        return True
    return False


# --- the listener by itself ---------------------------------------------------------------------

def test_the_listener_imports_the_standard_library_only():
    tree = ast.parse(Path(share_server.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no import from askdb"
            names.add(node.module.split(".")[0])
    assert names <= sys.stdlib_module_names
    assert "importlib" not in names and "__import__" not in Path(share_server.__file__).read_text(encoding="utf-8")


def test_only_private_and_tailscale_addresses_are_ever_listened_on():
    assert share.kind_of("10.1.2.3") == share.kind_of("192.168.0.9") == share.kind_of("172.31.0.1") == "lan"
    assert share.kind_of("100.101.12.7") == "tailscale" and share.kind_of(HERE) == "loopback"
    for bad in ("0.0.0.0", "8.8.8.8", "1.1.1.1", "169.254.3.3", "172.32.0.1", "100.128.0.1", "224.0.0.1", "::1", "::",
                "localhost", "", "255.255.255.255"):
        assert share.kind_of(bad) is None, bad

    async def refused(address):
        with pytest.raises(share.ShareError):
            await share.Listener(None).start(address, free_port())

    for bad in ("0.0.0.0", "8.8.8.8", "::", ""):
        asyncio.run(refused(bad))


def test_the_limiter():
    now = [0.0]
    limit = share_server.Limiter(lambda: now[0])
    assert all(limit.allow("a") for _ in range(60)) and not limit.allow("a") and limit.allow("b")
    now[0] = 61
    assert limit.allow("a")
    for _ in range(20):
        limit.miss("c")
    assert not limit.allow("c") and limit.allow("d")
    now[0] = 61 + 601
    assert limit.allow("c")
    for n in range(600 - 1):
        limit.allow(f"x{n}")
    assert not limit.allow("y"), "600 a minute in all"


# --- a link, end to end -------------------------------------------------------------------------

def test_off_until_switched_on_with_consent(project):
    write(project, REL, "본문")
    with client(project) as c:
        state = c.get("/api/share").json()
        assert state["allowed"] and not state["enabled"] and not state["running"] and state["port"] == 8780
        reply, _ = make(c)
        assert reply.status_code == 409 and reply.json()["error"] == share.IS_OFF
        assert c.put("/api/share", json={"enabled": True}).json()["code"] == "consent"
        for bad in ({"port": 80}, {"port": "8780"}, {"address": "8.8.8.8"}, {"address": "0.0.0.0"}):
            assert c.put("/api/share", json={"enabled": True, "consent": True, **bad}).status_code in (400, 409), bad
        assert not c.get("/api/share").json()["enabled"]
        port = switch_on(c)
        assert not c.get("/api/share").json()["running"] and closed(port), "nothing listens without a link"
        assert share.book_path(project).exists() is False


def test_a_link_serves_the_previewed_bytes_and_nothing_else(project):
    write(project, REL, "본문 **굵게**")
    with client(project) as c:
        port = switch_on(c)
        build = c.post(API + "/share/build", json={"path": REL}).json()["build"]
        previewed = c.get(f"{API}/share/builds/{build}").content
        reply = c.post(BOOKS, json={"build": build, "expires": "7d"})
        assert reply.status_code == 201, reply.text
        url, sid = reply.json()["url"], reply.json()["id"]
        assert url.startswith(f"http://{HERE}:{port}/s/") and len(url.rsplit("/", 1)[1]) == 43
        path = path_of(url)
        assert c.app.state.sharing.listener.server.servers[0].sockets[0].getsockname() == (HERE, port)

        status, headers, body = get(port, path)
        assert status == 200 and body == previewed
        assert headers["content-type"] == "text/html; charset=utf-8"
        assert headers["cache-control"] == "no-store" and headers["referrer-policy"] == "no-referrer"
        assert headers["x-content-type-options"] == "nosniff" and "noindex" in headers["x-robots-tag"]
        assert headers["content-security-policy"].startswith("default-src 'none';")
        assert headers["content-security-policy"].endswith("frame-ancestors 'none'; sandbox")
        assert "set-cookie" not in headers and "access-control-allow-origin" not in headers
        assert "server" not in headers
        status, headers, body = get(port, path, "HEAD")
        assert status == 200 and body == b"" and int(headers["content-length"]) == len(previewed)

        # every way of missing reads the same
        missed = [get(port, p) for p in (path + "?a=1", path + "/", "/" + path, "/s/" + "A" * 43, path[:-1],
                                          path + "x", "/s/x/..", path.replace("/s/", "/s%2F"), f"http://h{path}", "/")]
        assert all(m == missed[0] for m in missed) and missed[0][0] == 404
        assert missed[0][2] == share_server.GONE
        for method in ("POST", "PUT", "DELETE", "OPTIONS", "PATCH"):
            assert get(port, path, method)[0] == 405

        # nothing of the main app answers here, its cookie or not
        cookie = f"Cookie: askdb_{PORT}={TOKEN}\r\n"
        for route in c.app.routes:
            asked = route.path.replace("{id}", "shop").replace("{sid}", sid)
            if asked.isascii() and "{" not in asked:
                c.app.state.sharing.listener.app.limiter.misses.clear()
                c.app.state.sharing.listener.app.limiter.clients.clear()
                assert get(port, asked, extra=cookie)[0] == 404, asked
        assert get(port, "/static/app.js", extra=cookie)[2] == share_server.GONE

        row = c.get(BOOKS, params={"path": REL}).json()["links"][0]
        assert row["running"] and row["url"] == url and row["opens"] == 1 and not row["stale"]
        assert 6 * 86400 < row["left"] <= 7 * 86400 and "token_sha" not in row

        token = path.rsplit("/", 1)[1]
        for file in (share.book_path(project), share.log_path(), share.settings_path()):
            assert token not in file.read_text(encoding="utf-8"), file
        assert token not in c.get("/api/status").text
        if os.name != "nt":
            assert share.book_path(project).stat().st_mode & 0o077 == 0
            assert share.snapshot_path(project, sid).stat().st_mode & 0o077 == 0
        logged = [json.loads(line) for line in share.log_path().read_text(encoding="utf-8").splitlines()]
        assert any(e.get("id") == sid and e["status"] == 200 and e["address"] == HERE for e in logged)
        assert any(e.get("miss") and e["status"] == 404 for e in logged)
        assert all(set(e) <= {"at", "id", "miss", "address", "status", "bytes"} for e in logged)


def test_snapshot_refresh_rotate_revoke(project):
    write(project, REL, "처음 글")
    with client(project) as c:
        port = switch_on(c)
        made, _ = make(c)
        sid, old = made.json()["id"], path_of(made.json()["url"])
        write(project, REL, "나중에 쓴 글")
        assert "처음 글".encode() in get(port, old)[2], "a snapshot, not the page"
        assert c.get(BOOKS, params={"path": REL}).json()["links"][0]["stale"]
        build = c.post(API + "/share/build", json={"path": REL}).json()["build"]
        assert c.post(f"{BOOKS}/{sid}/refresh", json={"build": build}).status_code == 200
        assert "나중에 쓴 글".encode() in get(port, old)[2]

        write(project, "노트/다른.md", "다른 노트", "---\ntitle: 다른\n---\n")
        other = c.post(API + "/share/build", json={"path": "노트/다른.md"}).json()["build"]
        assert c.post(f"{BOOKS}/{sid}/refresh", json={"build": other}).status_code == 409

        new = path_of(c.post(f"{BOOKS}/{sid}/rotate", json={}).json()["url"])
        assert new != old and get(port, old)[0] == 404 and get(port, new)[0] == 200

        assert drop(c, f"{BOOKS}/{sid}").status_code == 200
        assert not share.snapshot_path(project, sid).exists() and share.rows(project) == []
        assert closed(port), "the last link gone: nothing listens"
        assert drop(c, f"{BOOKS}/{sid}").status_code == 404
        assert drop(c, BOOKS + "/s..%2F..%2Fx").status_code == 404


def test_expiry(project, monkeypatch):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        made, _ = make(c, "1h")
        path, sid = path_of(made.json()["url"]), made.json()["id"]
        assert make(c, "never")[0].status_code == 400
        later = time.time() + 3601
        app = c.app.state.sharing.listener.app
        app.clock = lambda: later
        assert get(port, path)[0] == 410, "on every request, before any sweep"
        monkeypatch.setattr(share.time, "time", lambda: later)
        c.portal.call(c.app.state.sharing.tick)
        assert not share.snapshot_path(project, sid).exists() and closed(port)
        assert [row["id"] for row in share.rows(project)] == [sid], "listed as ended for a week"


def test_links_are_stopped_after_a_restart_until_turned_on_again(project):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        first, second = make(c)[0].json(), make(c)[0].json()
    assert closed(port), "the app ended: the listener with it"
    with client(project) as c:
        state = c.get("/api/share").json()
        assert state["enabled"] and not state["running"] and closed(port)
        assert [link["running"] for link in state["links"]] == [False, False]
        assert c.post(f"{BOOKS}/{first['id']}/resume", json={}).status_code == 200
        assert get(port, path_of(first["url"]))[0] == 200, "the link sent out still works"
        assert get(port, path_of(second["url"]))[0] == 404, "only the one that was turned on"
        rows = {r["id"]: r for r in c.get(BOOKS).json()["links"]}
        assert rows[first["id"]]["url"] is None, "the address is kept nowhere"
        assert c.post("/api/share/stop", json={}).status_code == 200 and closed(port)
        assert len(share.rows(project)) == 2, "stopping revokes nothing"
        assert c.post("/api/share/start", json={}).status_code == 200
        assert get(port, path_of(second["url"]))[0] == 200
        assert c.put("/api/share", json={"enabled": False}).status_code == 200
        assert closed(port) and c.post("/api/share/start", json={}).status_code == 409


def test_a_note_that_moves_keeps_its_link_and_one_in_the_trash_loses_it(project):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        made = make(c)[0].json()
        sha = wiki.sha(wiki.find(project, REL).raw)
        moved = c.post(API + "/tree/rename", json={"path": REL, "type": "page", "title": "새 이름", "sha": sha})
        assert moved.status_code == 200, moved.text
        new = moved.json()["path"]
        assert share.rows(project)[0]["path"] == new and get(port, path_of(made["url"]))[0] == 200
        sha = wiki.sha(wiki.find(project, new).raw)
        gone = c.post(API + "/tree/delete", json={"path": new, "type": "page", "sha": sha})
        assert gone.status_code == 200, gone.text
        assert get(port, path_of(made["url"]))[0] == 404
        assert share.rows(project) == [] and not share.snapshot_path(project, made["id"]).exists()


@pytest.mark.parametrize("forbid", ["environment", "file", "desktop"])
def test_an_administrator_and_the_desktop_app_forbid_it(project, monkeypatch, forbid):
    write(project, REL, "본문")
    control = None
    if forbid == "environment":
        monkeypatch.setenv("ASKDB_SHARE", "off")
    elif forbid == "file":
        share.save_settings({"enabled": True, "address": HERE, "port": free_port(), "allowed": False})
    with client(project) as c:
        if forbid == "desktop":  # the same refusal for the desktop app's child and the remote daemon
            c.app.state.sharing.refused = share.NOT_HERE
        state = c.get("/api/share").json()
        assert not state["allowed"] and not state["enabled"] and state["addresses"] == [] and state["why"]
        assert c.put("/api/share", json={"enabled": True, "consent": True}).status_code == 403
        assert make(c)[0].status_code == 403
        assert c.post("/api/share/start", json={}).status_code == 403
        assert not c.app.state.sharing.listener.running and share.rows(project) == []


def test_the_app_under_a_control_is_refused(project):
    from askdb import control
    app = web.create_app(project.root.parent, 8765, "t" * 43, control.Control(remote="server"))
    assert app.state.sharing.refused == share.NOT_HERE


def test_a_port_in_use_is_passed_over_and_the_link_says_the_real_one(project):
    write(project, REL, "본문")
    with socket.socket() as taken, client(project) as c:
        taken.bind((HERE, 0))
        taken.listen()
        port = switch_on(c, taken.getsockname()[1])
        made, _ = make(c)
        assert made.status_code == 201, made.text
        real = c.app.state.sharing.listener.port
        assert real != port and f":{real}/s/" in made.json()["url"]
        state = c.get("/api/share").json()
        assert state["port"] == port and state["listening_port"] == real
        assert taken.getsockname()[1] == port  # the other program keeps its port


def test_an_address_that_cannot_be_bound_is_said_and_leaves_no_link(project, monkeypatch):
    write(project, REL, "본문")
    with client(project) as c:
        switch_on(c)

        def gone(*args, **kwargs):
            raise OSError(49, "Can't assign requested address")
        monkeypatch.setattr(share.ports, "bind", gone)
        made, _ = make(c)
        assert made.status_code == 409 and "주소" in made.json()["error"]
        assert share.rows(project) == [] and list((project.local / "shares").iterdir()) == []


def test_an_address_that_left_stops_the_listener(project, monkeypatch):
    write(project, REL, "본문")
    with client(project) as c:
        port = switch_on(c)
        make(c)
        monkeypatch.setattr(share, "present", lambda address: False)
        c.portal.call(c.app.state.sharing.tick)
        assert closed(port) and c.get("/api/share").json()["problem"] == share.ADDRESS_GONE


def test_slow_and_large_requests(project, monkeypatch):
    write(project, REL, "본문")
    monkeypatch.setattr(share, "HEADER_SECONDS", 0.5)
    monkeypatch.setattr(share, "CONNECTIONS", 4)
    with client(project) as c:
        port = switch_on(c)
        path = path_of(make(c)[0].json()["url"])
        assert raw(port, f"GET {path} HTTP/1.1\r\nX: {'a' * 9000}".encode()).startswith(b"HTTP/1.1 400"), "headers without an end"
        started = time.monotonic()
        assert raw(port, b"GET /s/") == b"" and time.monotonic() - started < 4, "half a request is cut off"
        monkeypatch.setattr(share, "HEADER_SECONDS", 30)
        idle = [socket.create_connection((HERE, port)) for _ in range(4)]
        time.sleep(0.2)
        assert raw(port, f"GET {path} HTTP/1.1\r\nHost: {HERE}:{port}\r\n\r\n".encode()) == b"", "over the cap: closed"
        for sock in idle:
            sock.close()
        time.sleep(0.2)
        assert get(port, path)[0] == 200


def test_the_management_routes_are_guarded(project):
    write(project, REL, "본문")
    with client(project) as c:
        for method, route in (("PUT", "/api/share"), ("POST", "/api/share/start"), ("POST", BOOKS),
                              ("DELETE", BOOKS + "/s0123456789")):
            assert c.request(method, route, json={}, headers={"Origin": "http://evil.example"}).status_code == 403
    with client(project, signed_in=False) as c:
        assert c.get("/api/share").status_code == 401 and c.get(BOOKS).status_code == 401


def test_a_damaged_or_hostile_book(project):
    write(project, REL, "본문")
    with client(project) as c:
        switch_on(c)
        made = make(c)[0].json()
        book = share.book_path(project)
        kept = book.read_text(encoding="utf-8")
        book.write_text("{broken", encoding="utf-8")
        assert make(c)[0].status_code == 409
        share.sweep(project)
        assert share.snapshot_path(project, made["id"]).exists(), "nothing is removed on a broken book's word"
        data = json.loads(kept)
        data["items"][0]["id"] = "../../project"
        book.write_text(json.dumps(data), encoding="utf-8")
        assert share.rows(project) == []


def test_the_screens():
    static = Path(share.__file__).parent / "static"
    dialog = (static / "wikishare.js").read_text(encoding="utf-8")
    settings = (static / "sharesettings.js").read_text(encoding="utf-8")
    assert "링크로 공유" in dialog and "링크 만들기" in dialog and '["7d", "7일"]' in dialog
    assert "암호화되지 않습니다(HTTP)" in dialog and "이해했습니다, 켜기" in settings and "모두 멈추기" in settings


def test_a_picture_erased_for_good_ends_the_links_that_embed_it(project):
    from askdb import wiki_assets as assets
    from tests.test_wiki_assets import png
    old, new = assets.store(project, png(1, 1))["name"], assets.store(project, png(2, 2))["name"]
    other = "노트/다른.md"
    write(project, REL, f"![a](../assets/{old})")
    write(project, other, "그림 없는 노트")
    with client(project) as c:
        port = switch_on(c)
        held, plain = make(c)[0].json(), make(c, path=other)[0].json()
        assert get(port, path_of(held["url"]))[0] == 200
        assets.retire(project, old, new, REL)
        page = wiki.find(project, REL)
        wiki.save_page(project, REL, wiki.sha(page.raw), f"![a](../assets/{new})")
        assert assets.reap(project)["erased"] == [old]
        assert get(port, path_of(held["url"]))[0] == 404, "the snapshot still carried the erased picture"
        assert [item["id"] for item in share.rows(project)] == [plain["id"]]
        assert get(port, path_of(plain["url"]))[0] == 200


def test_a_kept_alive_connection_gets_no_more_time_than_a_new_one(project, monkeypatch):
    write(project, REL, "본문")
    monkeypatch.setattr(share, "HEADER_SECONDS", 0.5)
    with client(project) as c:
        port = switch_on(c)
        path = path_of(make(c)[0].json()["url"])
        with socket.create_connection((HERE, port), timeout=5) as sock:
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: {HERE}:{port}\r\n\r\n".encode())
            assert sock.recv(65536).startswith(b"HTTP/1.1 200")
            started = time.monotonic()
            with contextlib.suppress(OSError):
                for _ in range(20):  # a request a byte at a time, each inside the keep-alive time
                    sock.sendall(b"G")
                    time.sleep(0.2)
            assert time.monotonic() - started < 2, "a second request may not be dribbled for ever"
