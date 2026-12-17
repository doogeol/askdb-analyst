"""The `/h1/` listener: who may ask what, signed both ways, and nothing else of the app."""
import ast
import asyncio
import http.client
import json
import sys
from pathlib import Path

import pytest

from askdb import hub, hub_listen, hub_server, peer_box, peer_tls, peer_wire
from hubfix import SHARE, Client, Member, make_hub


def test_imports_only_starlette_and_the_wire():
    tree = ast.parse(Path(hub_server.__file__).read_text("utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {"." + a.name for a in node.names} if node.level else {node.module.split(".")[0]}
    assert names - sys.stdlib_module_names == {"starlette", ".peer_wire"}


@pytest.fixture
def world(tmp_path):
    store = make_hub(tmp_path)
    a, b = Member("가").enrol(store), Member("나").enrol(store)
    client = Client(store)
    return store, client, client.as_(a), client.as_(b), a, b


def test_hello_shows_keys_only_to_an_open_invite(tmp_path):
    store = make_hub(tmp_path)
    client = Client(store)
    assert client.call("GET", "/h1/hello").json() == {"proto": [1], "features": ["directory", "mailbox"]}
    record, _ = store.create_invite(1, 8791, "", ["127.0.0.1"])
    found = client.call("GET", f"/h1/hello?invite={record['id']}").json()
    assert found["public_key"] == peer_wire.b64(client.public) and found["id"] == store.identity()["id"]
    assert "public_key" not in client.call("GET", "/h1/hello?invite=0000000000000000").json()


def test_enrol_waits_for_approval_and_a_pending_one_only_asks_its_state(tmp_path):
    store = make_hub(tmp_path)
    member = Member("새 PC")
    _, code = store.create_invite(1, 8791, "", ["127.0.0.1"])
    invite, body = member.body(code)
    body, digits = member.proof(store, invite, body)
    client = Client(store)
    found = client.call("POST", "/h1/enrol", body).json()
    assert found["state"] == "pending" and found["digits"] == digits and found["cert_sha256"] == invite.cert
    assert client.call("POST", "/h1/enrol", body).status_code == 401  # used
    me = client.as_(member)
    assert me.call("GET", "/h1/me").json()["state"] == "pending"
    for method, path in (("GET", "/h1/members"), ("POST", "/h1/leave"), ("PUT", "/h1/me"), ("GET", "/h1/box"),
                         ("GET", "/h1/packages"), ("PUT", f"/h1/packages/{SHARE}/1?to={member.id}")):
        reply = me.call(method, path, raw=b"x" if method == "PUT" else None)
        assert (reply.status_code, reply.json()) == (403, {"code": "pending"}), (method, path)
    store.act(member.id, "approve")
    assert me.call("GET", "/h1/me").json()["state"] == "active"
    store.act(member.id, "block")
    assert me.call("GET", "/h1/box").json() == {"code": "blocked"}
    store.act(member.id, "remove")
    assert me.call("GET", "/h1/me").status_code == 401


def test_signatures_replays_clock_and_strangers(world):
    store, client, a, b, ma, mb = world
    assert a.call("GET", "/h1/members").json()["members"][0]["id"] == mb.id
    stranger = client.as_(Member("x"))
    assert stranger.call("GET", "/h1/members").json() == {"code": "unauthorized"}
    assert client.call("GET", "/h1/members").status_code == 401
    other = client.as_(Member("y"))
    other.member.id = ma.id  # someone else's id, their own key
    assert other.call("GET", "/h1/members").status_code == 401
    headers = peer_wire.sign_request(peer_tls.sign_key(ma.identity), ma.id, "GET", "/h1/me", "", b"", client.cert)
    assert client.http.get("/h1/me", headers=headers).status_code == 200
    assert client.http.get("/h1/me", headers=headers).status_code == 401  # the same nonce again
    late = peer_wire.sign_request(peer_tls.sign_key(ma.identity), ma.id, "GET", "/h1/me", "", b"", client.cert,
                                  now=1000)
    assert client.http.get("/h1/me", headers=late).json() == {"code": "clock"}
    elsewhere = peer_wire.sign_request(peer_tls.sign_key(ma.identity), ma.id, "GET", "/h1/me", "", b"", "0" * 64)
    assert client.http.get("/h1/me", headers=elsewhere).status_code == 401  # bound to this certificate
    # an answer for another request is not accepted
    reply = a.call("GET", "/h1/me")
    with pytest.raises(peer_wire.Refused):
        peer_wire.check_answer(client.public, reply.headers, 200, peer_wire.new_nonce(), reply.content, client.cert)


def test_no_management_and_no_app_routes(world):
    _, client, a, _, _, _ = world
    for path in ("/api/hub", "/api/hub/mode", "/", "/h1/members/x/approve", "/p1/hello", "/h1/invites",
                 "/h1/backup", "/h1/log"):
        assert a.call("GET", path).status_code in (404, 429), path


def test_packages_travel_sealed(world):
    store, client, a, b, ma, mb = world
    data = peer_box.seal(b"note " * 1000, peer_tls.sign_key(ma.identity), f"{SHARE}/1", 1,
                         {mb.id: peer_tls.box_public(mb.identity)})
    sent = a.call("PUT", f"/h1/packages/{SHARE}/1?to={mb.id}&full=1", raw=data)
    assert sent.status_code == 200 and sent.json() == {"seq": 1, "bytes": len(data)}
    listed = b.call("GET", "/h1/packages?after=0").json()
    assert listed["packages"][0]["from"] == ma.id and listed["packages"][0]["full"]
    got = b.call("GET", f"/h1/packages/{SHARE}/1?from={ma.id}")
    assert got.status_code == 200 and got.content == data
    text, _ = peer_box.open_package(got.content, peer_tls.public_key(ma.identity), mb.id, peer_tls.box_key(mb.identity))
    assert text == b"note " * 1000
    assert list((store.folder / "blobs" / "tmp").iterdir()) == []
    assert b.call("DELETE", f"/h1/packages/{SHARE}").json() == {"removed": 0}  # not the sender
    assert a.call("DELETE", f"/h1/packages/{SHARE}/1").json() == {"removed": 1}
    assert b.call("GET", f"/h1/packages/{SHARE}/1?from={ma.id}").status_code == 404


def test_refused_uploads_leave_nothing(world):
    store, client, a, b, ma, mb = world
    url = f"/h1/packages/{SHARE}/1?to={mb.id}"
    store.put_settings({"package_mb": 1})
    assert a.call("PUT", url, raw=b"x" * (1024 * 1024 + 1)).json() == {"code": "too_large"}
    assert a.call("PUT", url, raw=b"").json() == {"code": "bad_request"}
    bad = peer_wire.sign_request(peer_tls.sign_key(ma.identity), ma.id, "PUT", f"/h1/packages/{SHARE}/1",
                                 f"to={mb.id}", b"other bytes", client.cert)
    assert client.http.put(url, content=b"real bytes", headers=bad).status_code == 401  # body does not match
    store.put_settings({"free_floor_mb": 10_000_000})
    assert a.call("PUT", url, raw=b"x").json() == {"code": "full"}
    assert list((store.folder / "blobs").rglob("*")) in ([], [store.folder / "blobs" / "tmp"])
    assert store.usage()["packages"] == 0


def test_a_cut_upload_leaves_nothing(world):
    store, client, a, b, ma, mb = world
    me_app = client.app
    headers = peer_wire.sign_request(peer_tls.sign_key(ma.identity), ma.id, "PUT", f"/h1/packages/{SHARE}/1",
                                     f"to={mb.id}", b"x" * 100, client.cert)

    async def cut():
        messages = [{"type": "http.request", "body": b"x" * 10, "more_body": True}, {"type": "http.disconnect"}]

        async def receive():
            return messages.pop(0)

        sent = []

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "PUT", "path": f"/h1/packages/{SHARE}/1", "raw_path": b"", "root_path": "",
                 "query_string": f"to={mb.id}".encode(), "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 2),
                 "headers": [(k.lower().encode(), v.encode()) for k, v in {**headers, "content-length": "100"}.items()],
                 "scheme": "https", "http_version": "1.1"}
        await me_app(scope, receive, send)
        return sent

    sent = asyncio.run(cut())
    assert sent[0]["status"] == 400 and not [p for p in (store.folder / "blobs").rglob("*") if p.is_file()]


def test_box_and_mailbox_off(world):
    store, client, a, b, ma, mb = world
    blob = peer_box.seal_envelope(b"proposal", peer_tls.sign_key(ma.identity), "w1", 1, mb.id,
                                  peer_tls.box_public(mb.identity))
    number = a.call("POST", f"/h1/box/{mb.id}", raw=blob).json()["id"]
    item = b.call("GET", "/h1/box?after=0").json()["items"][0]
    data = peer_wire.unb64(item["data"])
    assert peer_box.open_envelope(data, peer_tls.public_key(ma.identity), mb.id, peer_tls.box_key(mb.identity))[0] \
        == b"proposal"
    assert a.call("DELETE", f"/h1/box/{number}").status_code == 404
    assert b.call("DELETE", f"/h1/box/{number}").json() == {"ok": True}
    assert a.call("POST", f"/h1/box/{'0' * 16}", raw=blob).json() == {"code": "unknown_recipient"}
    store.put_settings({"mailbox": False, "directory": "closed"})
    assert a.call("POST", f"/h1/box/{mb.id}", raw=blob).json() == {"code": "no_mailbox"}
    assert a.call("GET", "/h1/packages").status_code == 404
    assert a.call("GET", "/h1/members").json() == {"code": "closed"}
    assert a.call("GET", f"/h1/members?id={mb.id}").json()["members"][0]["name"] == "나"
    assert client.call("GET", "/h1/hello").json()["features"] == ["directory"]
    assert a.call("PUT", "/h1/me", {"name": "새 이름", "host": "h", "ips": ["10.0.0.9"], "port": 1}).status_code == 200
    assert store.member(ma.id)["ips"] == ["10.0.0.9"] and store.member(ma.id)["name"] == "새 이름"
    assert a.call("POST", "/h1/leave").json() == {"ok": True} and store.member(ma.id) is None


def test_limits(tmp_path):
    store = make_hub(tmp_path, per_minute=3)
    a = Member("a").enrol(store)
    client = Client(store)
    me = client.as_(a)
    assert [me.call("GET", "/h1/me").status_code for _ in range(5)] == [200, 200, 200, 429, 429]
    statuses = [client.call("GET", "/h1/hello").status_code for _ in range(12)]
    assert statuses.count(200) == hub_server.PRE_ADDRESS and statuses[-1] == 429
    stranger = client.as_(Member("z"))
    assert stranger.call("GET", "/h1/me").status_code == 429  # guessing is counted with hello


def test_real_listener_over_tls_hello_and_enrol(tmp_path):
    store = make_hub(tmp_path)

    async def run():
        runner = hub_listen.Runner()
        await runner.start(store, "127.0.0.1")
        try:
            _, code = store.create_invite(1, runner.port, "", ["127.0.0.1"])
            member = Member("실물")
            invite, body = member.body(code)
            body, digits = member.proof(store, invite, body)

            def talk():
                connection = peer_tls.PinnedConnection("127.0.0.1", invite.port, invite.cert, 10)
                nonce = peer_wire.new_nonce()
                connection.request("GET", "/h1/hello?invite=" + invite.invite, headers={"X-Peer-Nonce": nonce})
                reply = connection.getresponse()
                hello = json.loads(reply.read())
                public = peer_wire.unb64(hello["public_key"], 32)
                connection.request("POST", "/h1/enrol", json.dumps(body), {"X-Peer-Nonce": body["nonce"]})
                reply = connection.getresponse()
                raw = reply.read()
                peer_wire.check_answer(public, dict(reply.getheaders()), reply.status, body["nonce"], raw, invite.cert)
                connection.close()
                return reply.status, json.loads(raw)

            status, found = await asyncio.to_thread(talk)
            assert status == 200 and found["digits"] == digits
            assert store.listening()["port"] == runner.port
            second = hub_listen.Runner()
            with pytest.raises(hub.HubError):  # one listener per folder
                await second.start(store, "127.0.0.1")
            port = runner.port
        finally:
            await runner.stop()
        assert store.listening() is None and not store.served()
        with pytest.raises(OSError):  # the hub being down is just an error to the caller
            await asyncio.to_thread(peer_tls.probe, "127.0.0.1", port, invite.cert, 2)

    asyncio.run(run())
