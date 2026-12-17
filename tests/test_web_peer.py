"""The publisher's routes of 내 작업 공유 (docs/agent-contract.md, Phase 2)."""
import contextlib

import pytest
from starlette.testclient import TestClient

from askdb import lanaccess, netaddr, peer, peer_wire, ports, web
from peerfix import Other, make_workspace
from test_web import POST, PORT, TOKEN, post

SHARES = "/api/projects/shop/peer/shares"
LOOP = [{"ip": "127.0.0.1", "usable": True, "recommended": True, "label": "loop", "group": "lan"}]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: LOOP)
    make_workspace(tmp_path / "ws")
    return tmp_path / "ws"


@contextlib.contextmanager
def app(ws, lan=None):
    with TestClient(web.create_app(ws, PORT, TOKEN, lan=lan), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def on(c, **more):
    return post(c, "/api/peer", {"on": True, "consent": 1, **more}, "PUT")


def test_off_by_default_and_needs_the_consent(ws):
    with app(ws) as c:
        found = c.get("/api/peer").json()
        assert found["available"] and not found["listener"]["on"] and not found["listener"]["running"]
        assert found["consent"] == {"current": False, "version": 1, "text": peer.CONSENT_TEXT}
        assert found["listener"]["port"] == ports.PEER and "askdb" in found["listener"]["firewall"]
        assert found["me"]["id"] == "" and not peer.identity_path().exists()
        assert post(c, "/api/peer", {"on": True}, "PUT").json()["code"] == "consent"
        assert post(c, "/api/peer", {"consent": 0}, "PUT").json()["code"] == "consent"
        assert post(c, "/api/peer", {"port": 80}, "PUT").status_code == 400
        assert post(c, "/api/peer", {"address": "8.8.8.8"}, "PUT").status_code == 400
        assert post(c, "/api/peer/invites", {"hours": 1}).json()["code"] == "off"


def test_on_listens_invites_and_pairs_over_tls(ws):
    with app(ws) as c:
        found = on(c, name="내 책상").json()
        assert found["listener"]["running"] and found["me"]["name"] == "내 책상" and found["me"]["id"]
        port = found["listener"]["port"]
        made = post(c, "/api/peer/invites", {"hours": 24}).json()
        invite = peer_wire.decode_invite(made["code"])
        assert invite.port == port and invite.ips == ("127.0.0.1",)
        assert c.get("/api/peer").json()["invites"] == [{"id": made["id"], "expires": made["expires"], "used": False}]
        assert post(c, "/api/peer/address-code").json()["code"].startswith("PA1-")
        share = post(c, SHARES, {"name": "제품", "items": [{"kind": "wiki_folder", "ref": "제품"}], "ai": "deny"}).json()
        sid = share["share"]["id"]
        other = _pair(c, made["code"])
        state = c.get("/api/peer").json()
        assert state["attention"] == 1 and state["pending"][0]["digits"]
        assert c.get("/api/projects/shop/agent/attention").json()["items"][0]["kind"] == "pairing"
        rid = state["pending"][0]["id"]
        bad = post(c, f"/api/peer/pending/{rid}/approve", {"project": "shop", "grants": [{"share": sid, "level": 9}]})
        assert bad.status_code == 400 and peer.pending()
        done = post(c, f"/api/peer/pending/{rid}/approve",
                    {"project": "shop", "grants": [{"share": sid, "level": 2, "expires": None}]}).json()
        assert done["ok"] and done["peer"]["id"] == other.id and done["peer"]["state"] == "active"
        listing = c.get(SHARES).json()
        assert listing["grants"][0]["level"] == 2 and listing["grants"][0]["word"] == "구독"
        assert listing["peers"] == [{"id": other.id, "name": "옆자리 PC"}]
        assert [x["n"] for x in listing["levels"]] == [0, 1, 2, 3, 4] and listing["expiry"][-1]["id"] == "none"
        assert c.get(f"{SHARES}/{sid}/preview").json()["sample"]["title"] == "모델 A"
        assert post(c, f"/api/peer/peers/{other.id}", {"name": "김"}, "PATCH").json()["peer"]["name"] == "김"
        grant = post(c, "/api/projects/shop/peer/grants",
                     {"peer": other.id, "share": sid, "level": 1, "expires": "7d"}, "PUT").json()
        assert grant["grants"][0]["level"] == 1 and grant["grants"][0]["expires"]
        lines = c.get(f"/api/projects/shop/peer/audit?peer={other.id}").json()["lines"]
        assert {"pair.request", "pair.approve", "grant.set"} <= {x["action"] for x in lines}
        assert post(c, f"/api/peer/peers/{other.id}", method="DELETE").json() == {"ok": True}
        assert c.get("/api/peer").json()["peers"] == [] and c.get(SHARES).json()["grants"] == []
        assert post(c, f"{SHARES}/{sid}", {"name": "새"}, "PATCH").json()["share"]["name"] == "새"
        assert post(c, f"{SHARES}/{sid}", method="DELETE").json() == {"ok": True}
        assert post(c, "/api/peer", {"on": False}, "PUT").json()["listener"]["running"] is False


def test_refuse_and_delete_invite(ws):
    with app(ws) as c:
        on(c)
        made = post(c, "/api/peer/invites", {"hours": 1}).json()
        assert post(c, f"/api/peer/invites/{made['id']}", method="DELETE").json() == {"ok": True}
        assert post(c, f"/api/peer/invites/{made['id']}", method="DELETE").status_code == 404
        made = post(c, "/api/peer/invites", {"hours": 1}).json()
        _pair(c, made["code"])
        rid = c.get("/api/peer").json()["pending"][0]["id"]
        assert post(c, f"/api/peer/pending/{rid}/refuse").json() == {"ok": True}
        assert c.get("/api/peer").json()["pending"] == []
        assert post(c, f"/api/peer/pending/{rid}/refuse").status_code == 404


def _pair(c, code) -> Other:
    """A second PC pairs over real TLS with the running listener."""
    import json
    import secrets

    from askdb import peer_tls

    invite = peer_wire.decode_invite(code)
    ident = peer_tls.new_identity()
    connection = peer_tls.PinnedConnection("127.0.0.1", invite.port, invite.cert)

    def ask(method, path, body=None, headers=None):
        connection.request(method, path, body, headers or {})
        reply = connection.getresponse()
        return reply.status, json.loads(reply.read())

    _, hello = ask("GET", f"/p1/hello?invite={invite.invite}")
    theirs = peer_wire.unb64(hello["public_key"], 32)
    nonce = secrets.token_hex(16)
    box = peer_tls.box_public(ident)
    text = peer_wire.transcript(invite.invite, nonce, theirs, invite.cert, peer_tls.public_key(ident),
                                peer_tls.cert_sha256(ident), box)
    body = {"invite": invite.invite, "name": "옆자리 PC", "nonce": nonce, "proof": peer_wire.proof(invite.secret, text),
            "public_key": peer_wire.b64(peer_tls.public_key(ident)), "box_key": peer_wire.b64(box),
            "cert_sha256": peer_tls.cert_sha256(ident)}
    status, answer = ask("POST", "/p1/pair", json.dumps(body), {"X-Peer-Nonce": nonce})
    assert status == 200, answer
    assert answer["digits"] == peer_wire.confirm_digits(invite.secret, text)
    connection.close()
    found = type("Joined", (), {})()
    found.id = ident["id"]
    return found


def test_another_pc_gets_nothing_of_the_peer_side(ws):
    key = "k" * 24
    host = f"192.168.77.5:{PORT}"
    gate = lanaccess.Gate(key, {host}, [f"http://{host}/"], "192.168.77.5", PORT)
    application = web.create_app(ws, PORT, TOKEN, lan=gate)
    with TestClient(application, base_url=f"http://{host}") as far:
        far.cookies.set(f"askdb_{PORT}", gate.session)
        assert far.get("/api/status").status_code == 200
        for method, path in (("GET", "/api/peer"), ("PUT", "/api/peer"), ("GET", SHARES), ("POST", SHARES),
                             ("GET", "/api/projects/shop/peer/audit"), ("DELETE", "/api/peer/peers/abc"),
                             ("GET", "/api/peer/x/y"), ("PUT", "/api/sched/settings")):
            reply = far.request(method, path, json={}, headers={"Origin": f"http://{host}"})
            assert reply.status_code == 403 and reply.json()["code"] == "from_here_only", (method, path)
        assert far.get("/api/sched/settings").status_code == 200


def test_the_web_app_serves_no_peer_route_and_port_numbers_stay_in_ports(ws):
    application = web.create_app(ws, PORT, TOKEN)
    assert not [r.path for r in application.routes if getattr(r, "path", "").startswith("/p1")]
    with app(ws) as c:
        assert c.get("/p1/hello").status_code == 404
    assert POST


def test_without_cryptography_it_says_so_and_never_listens(ws, monkeypatch):
    monkeypatch.setattr(peer, "available", lambda: (False, peer.NO_CRYPTO))
    with app(ws) as c:
        found = c.get("/api/peer").json()
        assert found["available"] is False and "cryptography" in found["reason"]
        assert on(c).status_code == 403 and not c.app.state.ctx.peer.listener.running


def test_the_switch_that_was_left_on_starts_the_listener_again(ws):
    with app(ws) as c:
        on(c)
    with app(ws) as c:
        assert c.get("/api/peer").json()["listener"]["running"]
