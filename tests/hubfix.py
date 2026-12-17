"""A hub member for tests: its own identity, the proof of a hub code, and signed requests."""
import json

from starlette.testclient import TestClient

from askdb import hub, hub_server, peer_box, peer_tls, peer_wire

SHARE = "h0123456789"


def make_hub(folder, clock=None, **settings):
    store = hub.Hub(folder, clock=clock) if clock else hub.Hub(folder)
    store.create()
    store.put_settings({"free_floor_mb": 0, **settings})
    return store


class Member:
    def __init__(self, name="PC"):
        self.name, self.identity = name, peer_tls.new_identity()
        self.id = self.identity["id"]

    def body(self, code, nonce=None, secret=None):
        """The `/h1/enrol` body for a hub code."""
        invite = peer_wire.decode_invite(code, peer_wire.HUB)
        self.cert = invite.cert
        self.public = peer_tls.public_key(self.identity)
        nonce = nonce or peer_wire.new_nonce()
        return invite, {"invite": invite.invite, "name": self.name, "public_key": peer_wire.b64(self.public),
                        "box_key": peer_wire.b64(peer_tls.box_public(self.identity)),
                        "cert_sha256": peer_tls.cert_sha256(self.identity), "nonce": nonce,
                        "keys_sig": peer_box.sign_keys(peer_tls.sign_key(self.identity),
                                                       peer_tls.box_public(self.identity),
                                                       peer_tls.cert_sha256(self.identity)),
                        "proof": "", "host": "pc", "ips": ["10.0.0.2"], "port": 8790}

    def proof(self, store, invite, body, secret=None):
        hub_identity = store.identity()
        text = peer_wire.transcript(invite.invite, body["nonce"], peer_tls.public_key(hub_identity), invite.cert,
                                    peer_tls.public_key(self.identity), body["cert_sha256"],
                                    peer_wire.unb64(body["box_key"], 32))
        body["proof"] = peer_wire.proof(secret or invite.secret, text)
        return body, peer_wire.confirm_digits(secret or invite.secret, text)

    def enrol(self, store, approve=True):
        record, code = store.create_invite(1, 8791, "", ["127.0.0.1"])
        invite, body = self.body(code)
        body, _ = self.proof(store, invite, body)
        store.enrol(body)
        if approve:
            store.act(self.id, "approve")
        return self


class Client:
    """Signed requests to a hub app through Starlette's test client; every answer's signature is checked."""

    def __init__(self, store, member=None, app=None, clock=None, limits=None):
        identity = store.identity()
        self.cert = peer_tls.cert_sha256(identity)
        self.public = peer_tls.public_key(identity)
        self.member = member
        if app is None:
            me = hub_server.Me(self.cert, peer_tls.sign_key(identity), self.public, lambda: "127.0.0.1")
            app = hub_server.make_app(store, me, limits=limits, wall=clock or __import__("time").time)
        self.app, self.clock = app, clock
        self.http = TestClient(app, base_url="http://hub")

    def as_(self, member):
        other = Client.__new__(Client)
        other.__dict__.update(self.__dict__, member=member)
        return other

    def call(self, method, path, body=None, raw=None, headers=None, check=True):
        query = ""
        if "?" in path:
            path, query = path.split("?", 1)
        content = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        sent = {}
        if self.member is not None:
            sent = peer_wire.sign_request(peer_tls.sign_key(self.member.identity), self.member.id, method, path,
                                          query, content, self.cert, self.clock() if self.clock else None)
        sent.setdefault("X-Peer-Nonce", peer_wire.new_nonce())
        sent.update(headers or {})
        answer = self.http.request(method, path + ("?" + query if query else ""), content=content, headers=sent)
        if check:
            peer_wire.check_answer(self.public, answer.headers, answer.status_code, sent["X-Peer-Nonce"],
                                   answer.content, self.cert, self.clock() if self.clock else None)
        return answer
