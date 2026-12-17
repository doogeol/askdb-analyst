"""The /p1/ listener: pairing end to end, hostile peers, limits, the signed answers and real TLS."""
import ast
import asyncio
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from askdb import peer, peer_server, peer_tls, peer_wire, web_peer
from peerfix import Other, Publisher, add_note, refused_lines


@pytest.fixture
def pub(tmp_path, monkeypatch):
    return Publisher(tmp_path, monkeypatch)


def refusal(pub, reply, status, code):
    """The plain answer and, for it, an audit line."""
    assert (reply.status_code, reply.json()) == (status, {"code": code}), reply.text
    assert any(line["code"] == code for line in refused_lines())


def test_the_listener_imports_stdlib_starlette_and_the_wire_only():
    tree = ast.parse(Path(peer_server.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in sys.stdlib_module_names for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level:
            assert node.level == 1 and node.module is None and [a.name for a in node.names] == ["peer_wire"]
        elif isinstance(node, ast.ImportFrom):
            top = node.module.split(".")[0]
            assert top in sys.stdlib_module_names or top == "starlette", node.module
    assert "__import__" not in Path(peer_server.__file__).read_text(encoding="utf-8")


def test_pairing_end_to_end(pub):
    other = Other(pub)
    _, code = pub.invite()
    reply, digits = other.pair(code)
    assert reply.status_code == 200 and reply.json()["digits"] == digits and reply.json()["state"] == "waiting"
    assert reply.json()["id"] == pub.ident["id"] and reply.json()["addresses"] == ["pc-a", "10.0.0.9"]
    waiting = peer.pending()
    assert [(r["name"], r["digits"], r["peer"]) for r in waiting] == [("옆자리 PC", digits, other.id)]
    invite = peer_wire.decode_invite(code).invite
    path = f"/p1/pair/{invite}"
    assert other.get(path).json() == {"state": "waiting"}
    assert Other(pub).get(path).status_code == 401  # another key cannot poll it
    made = pub.make_share()
    pub.approve(other)
    pub.grant(other, made)
    found = other.get(path).json()
    assert found["state"] == "approved" and found["shares"][0]["id"] == made["id"]
    assert other.get("/p1/shares").json()["shares"][0]["name"] == "제품 백과"
    manifest = other.get(f"/p1/shares/{made['id']}/manifest").json()
    note = next(i for i in manifest["items"] if i["kind"] == "note")
    body = other.get(f"/p1/shares/{made['id']}/items/{note['id']}")
    assert body.status_code == 200 and "hunter2secret" not in body.text and body.headers["x-peer-sha"] == note["sha"]
    assert other.get(f"/p1/shares/{made['id']}/items/{note['id']}",
                     headers={"If-None-Match": note["sha"]}).status_code == 304


def test_every_answer_is_signed_and_bound_to_the_request(pub):
    other = Other(pub).joined()
    signed = peer_wire.sign_request(other.key, other.id, "GET", "/p1/shares", "", b"", pub.cert)
    reply = pub.http.get("/p1/shares", headers=signed)
    assert other.verify(reply, signed["X-Peer-Nonce"]) == "pc-a,10.0.0.9"
    with pytest.raises(peer_wire.Refused):
        other.verify(reply, "0" * 32)
    refused = pub.http.get("/p1/nothing", headers={"X-Peer-Nonce": "a" * 32})
    assert refused.status_code == 404 and other.verify(refused, "a" * 32)
    assert refused.headers["cache-control"] == "no-store"


def test_a_wrong_proof_five_times_ends_the_invite(pub):
    other = Other(pub)
    _, code = pub.invite()
    for _ in range(5):
        pub.clock.now += 70
        refusal(pub, other.pair(code, proof="0" * 64)[0], 401, "unauthorized")
    pub.clock.now += 70
    refusal(pub, other.pair(code)[0], 401, "unauthorized")
    assert peer.pending() == []


def test_an_expired_and_a_used_invite(pub):
    _, code = pub.invite(now=time.time() - 3601)
    refusal(pub, Other(pub).pair(code)[0], 401, "unauthorized")
    _, code = pub.invite()
    assert Other(pub).pair(code)[0].status_code == 200
    refusal(pub, Other(pub).pair(code)[0], 401, "unauthorized")


def test_hostile_requests_are_refused_alike_and_logged(pub):
    other = Other(pub).joined()
    made = pub.make_share()
    pub.grant(other, made, level=1)
    other_share = pub.make_share((("wiki_note", "제품/모델 A.md"),))
    base = f"/p1/shares/{made['id']}"
    item = other.get(base + "/manifest").json()["items"][0]["id"]
    for path in (f"/p1/shares/h{'0' * 10}/manifest", f"/p1/shares/{other_share['id']}/manifest",
                 f"{base}/items/i{'f' * 16}", f"{base}/items/..%2F..%2Fx", "/p1/shares/..%2F/manifest",
                 f"/p1/shares/{'a' * 5000}/manifest", "/p1/" + "x" * 2000, "/api/projects", "/p1/settings"):
        pub.clock.now += 70
        refusal(pub, other.get(path), 404, "not_found")
    # a level-1 key at the level-3 and level-4 doors
    pub.clock.now += 70
    refusal(pub, other.request("POST", base + "/proposals", {"text": "x"}), 404, "not_found")
    refusal(pub, other.request("PUT", f"{base}/items/{item}", {"text": "x"}), 404, "not_found")
    refusal(pub, other.request("GET", "/p1/proposals/p" + "0" * 12), 404, "not_found")
    assert (pub.project.wiki / "제품" / "모델 A.md").read_text(encoding="utf-8").startswith("---")


def test_huge_bodies_and_unsigned_requests(pub):
    other = Other(pub).joined()
    refusal(pub, other.request("POST", "/p1/bye", raw=b"x" * (peer_wire.JSON_MOST + 1)), 413, "too_large")
    refusal(pub, Other(pub).request("POST", "/p1/pair", raw=b"x" * 5000, sign=False), 413, "too_large")
    refusal(pub, Other(pub).request("POST", "/p1/bye", raw=b"x" * 5000), 413, "too_large")
    refusal(pub, other.get("/p1/shares", sign=False), 401, "unauthorized")
    refusal(pub, Other(pub).get("/p1/shares"), 401, "unauthorized")
    refusal(pub, other.request("POST", "/p1/bye", {}, headers={"X-Peer-Sign": "AAAA"}, sign=False), 401,
            "unauthorized")


def test_a_replayed_nonce_a_skewed_clock_and_a_changed_body(pub):
    other = Other(pub).joined()
    signed = peer_wire.sign_request(other.key, other.id, "GET", "/p1/shares", "", b"", pub.cert)
    assert pub.http.get("/p1/shares", headers=signed).status_code == 200
    refusal(pub, pub.http.get("/p1/shares", headers=signed), 401, "unauthorized")
    refusal(pub, other.get("/p1/shares", now=time.time() - 301), 401, "clock")
    elsewhere = peer_wire.sign_request(other.key, other.id, "GET", "/p1/shares", "", b"", "0" * 64)
    refusal(pub, pub.http.get("/p1/shares", headers=elsewhere), 401, "unauthorized")
    signed = peer_wire.sign_request(other.key, other.id, "POST", "/p1/bye", "", b"{}", pub.cert)
    refusal(pub, pub.http.post("/p1/bye", content=b'{"share":"x"}', headers=signed), 401, "unauthorized")


def test_a_revoked_or_expired_grant_and_a_removed_pc(pub):
    other = Other(pub).joined()
    made = pub.make_share()
    path = f"/p1/shares/{made['id']}/manifest"
    pub.grant(other, made)
    assert other.get(path).status_code == 200
    pub.grant(other, made, level=0)
    refusal(pub, other.get(path), 403, "revoked")
    pub.grant(other, made, expires=time.time() - 1)
    refusal(pub, other.get(path), 403, "revoked")
    pub.grant(other, made)
    peer.update_peer(other.id, state="removed")
    refusal(pub, other.get(path), 401, "unauthorized")


def test_limits_before_pairing_per_address_and_over_all(pub):
    for _ in range(10):
        assert pub.http.get("/p1/hello").status_code == 200
    refusal(pub, pub.http.get("/p1/hello"), 429, "rate")
    pub.clock.now += 61
    assert pub.http.get("/p1/hello").status_code == 200
    limiter = peer_server.Limiter(pub.clock)
    assert all(limiter.before_pairing(f"10.0.0.{n // 9}") for n in range(30))
    assert not limiter.before_pairing("10.9.9.9")
    for n in range(peer_server.CLIENTS):
        limiter.addresses.setdefault(f"a{n}", __import__("collections").deque([pub.clock.now]))
    assert not limiter._take(limiter.addresses, "new", 10)


def test_limits_per_paired_pc(pub):
    other = Other(pub).joined()
    pub.clock.now += 70
    for _ in range(120):
        assert other.get("/p1/shares").status_code == 200
    refusal(pub, other.get("/p1/shares"), 429, "rate")
    assert len([x for x in refused_lines() if x["code"] == "rate"]) == 1
    other.get("/p1/shares")
    assert len([x for x in refused_lines() if x["code"] == "rate"]) == 1  # a flood is one line
    pub.clock.now += 61
    assert all(pub.limits.enter(other.id) for _ in range(3))
    refusal(pub, other.get("/p1/shares"), 429, "rate")
    pub.limits.leave(other.id)
    assert other.get("/p1/shares").status_code == 200
    pub.limits.count(other.id, peer_server.DAY_BYTES)
    refusal(pub, other.get("/p1/shares"), 429, "rate")


def test_a_guess_with_a_stolen_id_costs_the_address_not_the_peer(pub):
    other = Other(pub).joined()
    stranger = Other(pub)
    pub.clock.now += 70
    for _ in range(10):
        assert stranger.get("/p1/shares", as_id=other.id).status_code == 401
    assert stranger.get("/p1/shares", as_id=other.id).status_code == 429
    assert other.get("/p1/shares").status_code == 200


def test_a_big_item_is_sent_in_pieces_and_the_place_is_given_back(pub):
    other = Other(pub).joined()
    add_note(pub.project, "큰/글.md", "# 큰\n" + "가나다라 " * 60_000 + "\n")
    made = pub.make_share((("wiki_folder", "큰"),))
    pub.grant(other, made)
    item = other.get(f"/p1/shares/{made['id']}/manifest").json()["items"][0]
    assert item["size"] > peer_server.CHUNK
    for _ in range(5):
        body = other.get(f"/p1/shares/{made['id']}/items/{item['id']}")
        assert body.status_code == 200 and len(body.content) == item["size"]
    assert pub.limits.open[other.id] == 0


def test_real_tls_on_loopback_pins_and_refuses_plain_http(pub):
    async def run():
        me = peer_server.Me(pub.cert, peer_tls.sign_key(pub.ident))
        listener = web_peer.Listener()
        context = peer_tls.server_context(*peer.cert_paths())
        await listener.start("127.0.0.1", 0, peer_server.make_app(pub.port, me),
                             context)
        try:
            def call():
                connection = peer_tls.PinnedConnection("127.0.0.1", listener.port, pub.cert)
                connection.request("GET", "/p1/hello")
                reply = connection.getresponse()
                status, body = reply.status, reply.read()
                connection.close()
                with pytest.raises(peer_tls.CertChanged):
                    peer_tls.probe("127.0.0.1", listener.port, "0" * 64)
                with pytest.raises(Exception):
                    urllib.request.urlopen(f"http://127.0.0.1:{listener.port}/p1/hello", timeout=3)
                return status, body

            status, body = await asyncio.to_thread(call)
            assert status == 200 and b'"proto"' in body
        finally:
            await listener.stop()
        assert not listener.running

    asyncio.run(run())


def test_hello_names_no_pc_unless_the_caller_holds_an_open_invite(pub):
    plain = pub.http.get("/p1/hello").json()
    assert set(plain) == {"proto", "features"}
    assert set(pub.http.get("/p1/hello?invite=" + "0" * 16).json()) == {"proto", "features"}
