"""Fixes from the 0.8.7 security review: what another PC may not do with this PC's files, mailbox and browser,
what a site search may carry, nested workers, a thumbnail's name, a left-over mail copy, waiting long questions."""
import asyncio
from types import SimpleNamespace as NS

import duckdb
import pytest
from starlette.testclient import TestClient

from askdb import live, live_find, mailbox, mcp_server, relpics, web, web_access, webrender
from askdb.config import Project
from test_live_find import big, register  # noqa: F401 (big is a fixture)
from test_website import open_site, page, seams, server  # noqa: F401  (fixtures `big` builds on)
from test_security_085 import LAN, PORT, TOKEN, enter, gate

LOCAL = f"http://127.0.0.1:{PORT}"


def test_another_pc_cannot_reach_this_pcs_files_mailbox_or_browser(tmp_path):
    def app():  # one for each client: an app's lifespan runs once
        return web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())

    with TestClient(app(), base_url=LOCAL) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        made = c.post("/api/projects", json={"name": "shop"}, headers={"Origin": LOCAL})
        assert made.status_code in (200, 201), made.text
    base = "/api/projects/shop/sources"
    render = {"mode": "auto", "agreed": True}
    refused = [
        ("post", base + "/outlook-live/folders", {"consent": True}),
        ("post", base + "/mail/outlook-live", {"months": 1}),
        ("post", base, {"type": "outlook-live", "consent": True}),
        ("post", base, {"type": "folder", "target": str(tmp_path)}),
        ("post", base, {"type": "folder", "target": str(tmp_path / "a.pst"), "mail_copy": True}),
        ("post", base, {"type": "site", "target": "https://h.example/", "live": True, "agreed": True}),
        ("post", base, {"type": "site", "target": "https://h.example/", "render": render}),
        ("post", base + "/mailbox-check", {"target": str(tmp_path / "a.pst")}),
        ("patch", base + "/s", {"live": True, "agreed": True}),
        ("patch", base + "/s", {"render": render}),
        ("put", base + "/s/mail-scope", {"mail_scope": {}}),
        ("put", base + "/paths", {"map": [{"name": "s", "path": str(tmp_path)}]}),
    ]
    with TestClient(app(), base_url=LAN) as c:
        enter(c)
        for method, path, body in refused:
            reply = getattr(c, method)(path, json=body, headers={"Origin": LAN})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (path, body, reply.text)
            assert reply.json()["error"] == web_access.FROM_HERE_ONLY, reply.text
        for body in ({"live": False}, {"render": None}):  # switching off stays open
            reply = c.patch(base + "/s", json=body, headers={"Origin": LAN})
            assert reply.json().get("code") != "from_here_only", reply.text
        reply = c.post(base, json={"type": "github", "target": "nonsense"}, headers={"Origin": LAN})
        assert reply.status_code == 400, "an address on the network may still be added from another PC"
    with TestClient(app(), base_url=LOCAL) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        for method, path, body in refused:
            reply = getattr(c, method)(path, json=body, headers={"Origin": LOCAL})
            assert reply.json().get("code") != "from_here_only", (path, reply.text)
            break  # this PC goes on to the route's own checks


def test_a_search_query_with_many_digits_in_pieces_is_not_sent():
    for query in ("900101-123 4567", "010.1234.5678", "주문 12 345 678 90"):
        with pytest.raises(ValueError, match="9자리"):
            live_find.search_query(query)
    assert live_find.search_query("STM32 F407 v12") == "STM32 F407 v12"


def test_a_search_for_the_values_of_the_questions_rows_is_not_sent(big, tmp_path):  # noqa: F811
    project = register(tmp_path / "p", big, search=big.url("/docs/search?q={q}"))
    project.warehouse.parent.mkdir(parents=True, exist_ok=True)
    project.warehouse.unlink(missing_ok=True)
    con = duckdb.connect(str(project.warehouse))
    con.execute("CREATE TABLE t AS SELECT '홍길동' AS who, '서초대로' AS street")
    con.close()
    server = mcp_server.build_server(project, live=["부품"])
    asyncio.run(server.call_tool("run_sql", {"sql": "SELECT * FROM t"}))
    before = list(big.site.requests)
    with pytest.raises(Exception, match="조회 결과에 있는 값"):
        asyncio.run(server.call_tool("site_search", {"query": "홍길동 서초대로 배송"}))
    assert big.site.requests == before
    asyncio.run(server.call_tool("site_search", {"query": "부품 교체 방법"}))
    assert len(big.site.requests) > len(before)


def test_the_data_map_and_prose_are_not_values():
    reader = live.Reader(NS(), [], sources=[])
    reader.note_rows("SELECT * FROM agents.root", [["설치 안내"]])
    reader.note_rows("SELECT text FROM docs.chunks", [["설치 안내 " * 30]])
    assert reader.values == set()


def test_nested_workers_are_attached_too():
    session, sent = object.__new__(webrender.Session), []
    session.target = "page"
    session.fire = lambda method, params=None, where=None: sent.append((method, where, params))
    session.on_Target_attachedToTarget({"sessionId": "w1", "targetInfo": {"type": "worker", "targetId": "a"}}, "s")
    names = [method for method, where, _ in sent if where == "w1"]
    assert "Fetch.enable" in names and names.index("Target.setAutoAttach") < names.index(
        "Runtime.runIfWaitingForDebugger")
    params = next(p for m, _, p in sent if m == "Target.setAutoAttach")
    assert params["waitForDebuggerOnStart"] is True


def test_a_thumbnail_name_that_is_not_a_hash_reads_nothing(tmp_path, monkeypatch):
    (tmp_path / "x.png").write_bytes(b"secret")
    store = NS(picture_folder=lambda cid, make=False: tmp_path / "a")
    monkeypatch.setattr(relpics, "catalog_thumb", lambda *a: None)
    sha = str(tmp_path / "x")
    assert relpics.thumb_bytes(None, store, "c", {"sha": sha, "thumb": sha + ".png"}) is None


def test_a_left_over_mail_copy_is_removed(tmp_path):
    project = Project(tmp_path / "p")
    left = project.root / mailbox.COPY_DIR / "abc.pst"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"mail")
    mailbox.clear_copies(project.root / "mailstore")
    assert not left.exists()


def test_the_characters_of_waiting_questions_are_counted_together():
    hubs = {"a": NS(asks={"c1": NS(question="q" * 10)}), "b": NS(asks={"c2": NS(question="q" * 5)})}
    assert web.held_question_chars(hubs) == 15
    assert web.MAX_HELD_QUESTION_CHARS == 20_000_000 and "기다리고" in web.QUESTIONS_WAITING
