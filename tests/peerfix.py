"""Shared by the peer tests: a publisher (account folder + project) and a second PC that signs with peer_wire."""
import asyncio
import contextlib
import json
import os
import secrets
import time

from starlette.testclient import TestClient

from askdb import (peer, peer_join, peer_port, peer_server, peer_shares, peer_sync, peer_tls, peer_transport,
                   peer_wire, runq, share)
from askdb.config import Project

NOTE = """---
title: 모델 A
status: reviewed
updated: 2026-12-01
owner: 김담당
sources: [{source: manuals, path: a.txt, lines: 1-3, sha256: abc}]
---
# 모델 A

배터리는 3000mAh 입니다 [1].
접속 비밀번호는 password=hunter2secret 입니다.

![그림](../assets/PICTURE)
[다른 문서](다른문서.md) 와 [[없는 문서|라벨]]

## 근거
1. manuals/a.txt 1~3행: "배터리는 3000mAh"
"""
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
       b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def make_workspace(root) -> Project:
    """A project `shop` with a wiki folder `제품` holding one note with a picture."""
    home = root / "shop"
    (home / "wiki" / "제품").mkdir(parents=True)
    (home / "wiki" / "assets").mkdir()
    (home / "project.yaml").write_text("sources:\n- {name: manuals, type: folder, path: /nowhere}\n", encoding="utf-8")
    import hashlib

    name = hashlib.sha256(PNG).hexdigest()[:20] + ".png"
    (home / "wiki" / "assets" / name).write_bytes(PNG)
    (home / "wiki" / "제품" / "모델 A.md").write_text(NOTE.replace("PICTURE", name), encoding="utf-8")
    return Project(home)


def add_note(project, rel: str, text: str) -> None:
    file = project.wiki / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


class Clock:
    """A monotonic clock the test moves (for the rate limits)."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Publisher:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "account"))
        self.project = make_workspace(tmp_path / "ws")
        self.ident = peer.identity(create=True)
        self.clock = Clock()
        self.port = peer_port.PeerPort(lambda: [self.project], lambda: ("pc-a", ["10.0.0.9"], 8999), share.Clock())
        self.limits = peer_server.Limiter(self.clock)
        self.cert = peer_tls.cert_sha256(self.ident)
        me = peer_server.Me(self.cert, peer_tls.sign_key(self.ident), lambda: "pc-a,10.0.0.9")
        self.app = peer_server.make_app(self.port, me, limits=self.limits)
        self.http = TestClient(self.app, base_url="https://testserver")

    def make_share(self, items=(("wiki_folder", "제품"),), **more) -> dict:
        data = {"name": "제품 백과", "items": [{"kind": k, "ref": r} for k, r in items], "ai": "allow", **more}
        return peer_shares.create(self.project, data)

    def grant(self, other, made, level=2, expires=None):
        peer_shares.set_grant(self.project, other.id, made["id"], level, expires)

    def invite(self, hours=1, now=None):
        record, code = peer.create_invite(hours, 8999, "pc-a", ["10.0.0.9"], now)
        return record, code

    def approve(self, other) -> None:
        """Store the pending request of `other` as a paired PC (what 승인 does)."""
        record = next(r for r in peer.pending() if r["peer"] == other.id)
        peer.save_peer({"id": other.id, "name": record["name"], "public_key": record["public_key"],
                        "box_key": record["box_key"], "cert_sha256": record["cert_sha256"], "state": "active",
                        "addresses": [], "return": None})
        peer.decide(record["id"], "approved")


class Other:
    """The second PC: its identity, and signed requests to a publisher."""

    def __init__(self, publisher: Publisher):
        self.pub = publisher
        self.ident = peer_tls.new_identity()
        self.id = self.ident["id"]
        self.key = peer_tls.sign_key(self.ident)

    def request(self, method, path, body=None, sign=True, now=None, headers=None, query="", as_id=None, raw=None):
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        found = dict(headers or {})
        if sign:
            found.update(peer_wire.sign_request(self.key, as_id or self.id, method, path, query, data,
                                                self.pub.cert, now))
        url = path + (f"?{query}" if query else "")
        return self.pub.http.request(method, url, content=data or None, headers=found)

    def get(self, path, **more):
        return self.request("GET", path, **more)

    def verify(self, reply, request_nonce) -> str:
        """The answer is the publisher's to that request; returns its addresses."""
        return peer_wire.check_answer(peer_tls.public_key(self.pub.ident), dict(reply.headers), reply.status_code,
                                      request_nonce, reply.content, self.pub.cert)

    def pair_body(self, invite, name="옆자리 PC", proof=None) -> tuple[dict, str]:
        """(body, confirm digits) from an invite code the way the second PC would."""
        found = peer_wire.decode_invite(invite)
        hello = self.pub.http.get(f"/p1/hello?invite={found.invite}").json()
        # an invite that is no longer open names no key: the test then uses the one it knows, to see the refusal
        their_key = peer_wire.unb64(hello["public_key"], 32) if "public_key" in hello else peer_tls.public_key(self.pub.ident)
        assert peer_wire.peer_id(their_key) == hello.get("id", peer_wire.peer_id(their_key))
        nonce = secrets.token_hex(16)
        box = peer_tls.box_public(self.ident)
        text = peer_wire.transcript(found.invite, nonce, their_key, found.cert, peer_tls.public_key(self.ident),
                                    peer_tls.cert_sha256(self.ident), box)
        body = {"invite": found.invite, "name": name, "public_key": peer_wire.b64(peer_tls.public_key(self.ident)),
                "box_key": peer_wire.b64(box), "cert_sha256": peer_tls.cert_sha256(self.ident), "nonce": nonce,
                "proof": proof or peer_wire.proof(found.secret, text)}
        return body, peer_wire.confirm_digits(found.secret, text)

    def pair(self, invite, **more):
        body, digits = self.pair_body(invite, **more)
        return self.request("POST", "/p1/pair", body, sign=False, headers={"X-Peer-Nonce": body["nonce"]}), digits

    def joined(self) -> "Other":
        _, code = self.pub.invite()
        reply, _ = self.pair(code)
        assert reply.status_code == 200, reply.text
        self.pub.approve(self)
        return self


def refused_lines() -> list[dict]:
    return [line for line in peer.audit_lines(most=1000) if line["action"] == "refused"]


# --- the second PC as a subscriber: its own account folder and project, a transport into the publisher -------

@contextlib.contextmanager
def account_at(folder):
    """The account folder the code under `with` reads and writes (two PCs in one process)."""
    before = os.environ.get("ASKDB_CONFIG_DIR")
    os.environ["ASKDB_CONFIG_DIR"] = str(folder)
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("ASKDB_CONFIG_DIR", None)
        else:
            os.environ["ASKDB_CONFIG_DIR"] = before


class LocalTransport:
    """Envelopes go to the publisher's `/p1/` app through TestClient. `fault` injects what goes wrong:
    "refuse", "timeout", "cut", "unsigned", "forged", "replay" (the previous answer again), "cert", and
    `answer(envelope) -> (status, body, headers) | None` replaces the publisher's answer."""

    def __init__(self, publisher):
        self.pub, self.fault, self.answer, self.log, self.last = publisher, None, None, [], None

    def paths(self, containing=""):
        return [e.path for e in self.log if containing in e.path]

    async def reachable(self, peer_record):
        if self.fault in ("refuse", "timeout"):
            return peer_transport.Reason(False, peer_transport.CONNECT, "off")
        if peer_record.get("cert_sha256") != self.pub.cert:
            return peer_transport.Reason(False, peer_transport.CERT, "changed")
        return peer_transport.Reason(True)

    async def send(self, peer_record, envelope):
        self.log.append(envelope)
        if self.fault in ("refuse", "timeout"):
            raise peer_transport.Failed(peer_transport.CONNECT)
        if self.fault == "cert" or peer_record.get("cert_sha256") != self.pub.cert:
            raise peer_transport.Failed(peer_transport.CERT)
        if self.fault == "replay" and self.last:
            return self.last
        made = self.answer and self.answer(envelope)
        if made:
            status, body, headers = made
        else:
            url = envelope.path + (f"?{envelope.query}" if envelope.query else "")
            with account_at(self.pub.account):
                reply = self.pub.http.request(envelope.method, url, content=envelope.body or None,
                                              headers=envelope.headers)
            status, body, headers = reply.status_code, reply.content, dict(reply.headers)
        if self.fault == "cut":
            body = body[:len(body) // 2]
        if self.fault == "unsigned":
            headers = {}
        if self.fault == "forged":
            headers = {**headers, "x-peer-sign": peer_wire.b64(secrets.token_bytes(64))}
        self.last = peer_transport.Envelope(envelope.method, envelope.path, envelope.query, headers, body, status,
                                            "10.0.0.9")
        return self.last

    def signed(self, envelope, data: bytes, status: int = 200, extra=None):
        """An answer of the publisher (signed by its key) with any body: a hostile publisher."""
        headers = peer_wire.sign_answer(peer_tls.sign_key(self.pub.ident), status,
                                        envelope.headers.get("X-Peer-Nonce", ""), data, "", self.pub.cert)
        return status, data, {**headers, **(extra or {})}


class Ctx:
    """What the sync engine needs of the server."""

    def __init__(self, workspace):
        self.workspace, self.maintenance = workspace, {}

    def project_names(self):
        return sorted(p.name for p in self.workspace.iterdir() if (p / "project.yaml").is_file())


def make_mine(root) -> Project:
    home = root / "mine"
    (home / "wiki").mkdir(parents=True)
    (home / "project.yaml").write_text("sources: []\n", encoding="utf-8")
    return Project(home)


class Two:
    """Publisher (account A) and subscriber (account B, project `mine`, a sync engine). The environment's
    account folder is the subscriber's; `theirs()` runs something as the publisher."""

    def __init__(self, tmp_path, monkeypatch):
        self.pub = Publisher(tmp_path / "a", monkeypatch)
        self.pub.account = str(tmp_path / "a" / "account")
        monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "b" / "account"))
        self.account = str(tmp_path / "b" / "account")
        self.project = make_mine(tmp_path / "b" / "ws")
        self.ident = peer.identity(create=True)
        self.line = LocalTransport(self.pub)
        self.client = peer_transport.Client(peer_transport.Router([self.line]))
        self.clock = time.time()
        self.engine = peer_sync.Engine(Ctx(tmp_path / "b" / "ws"), None, self.client, now=lambda: self.clock,
                                       rng=lambda: 0.5)
        self.engine.rate_wait = 0

    def theirs(self):
        return account_at(self.pub.account)

    async def join(self, level=2, share_=None, ai="allow"):
        """invite -> join -> 승인 on the publisher -> approved. Returns (join view, share)."""
        with self.theirs():
            made = share_ or self.pub.make_share(ai=ai)
            _, code = self.pub.invite()
        item = await peer_join.start(self.client, code, "옆자리 PC", None, self.clock)
        other = type("O", (), {"id": self.ident["id"]})
        with self.theirs():
            self.pub.approve(other)
            peer_shares.set_grant(self.pub.project, self.ident["id"], made["id"], level, None)
        found = await peer_join.check(self.client, peer_join.find(item["join"]), self.clock + 10)
        return peer_join.view(found), made

    async def settle(self):
        while self.engine.entries or self.engine.tasks:
            for task in [e.task for e in self.engine.entries.values()] + list(self.engine.tasks):
                await asyncio.wait([task])
            await asyncio.sleep(0)

    async def subscribe(self, level=2, **more):
        view, made = await self.join(level, **{k: more.pop(k) for k in ("ai", "share_") if k in more})
        sub = await self.engine.create("mine", self.project,
                                       {"join": view["join"], "share": made["id"], "when": {"every": "off"}, **more})
        await self.settle()
        return sub["id"], made

    async def pull(self, sid):
        self.engine.start("mine", self.project, sid)
        await self.settle()
        return self.sub(sid)

    def sub(self, sid):
        return peer_sync.peer_copy.get(self.project, sid)

    def grant(self, made, level, expires=None):
        with self.theirs():
            peer_shares.set_grant(self.pub.project, self.ident["id"], made["id"], level, expires)

    def files(self, sid):
        where = self.project.root / "subscribed" / sid
        return sorted(p.relative_to(where).as_posix() for p in where.rglob("*") if p.is_file())

    def note_text(self, sid):
        where = self.project.root / "subscribed" / sid / "wiki"
        return "".join(p.read_text(encoding="utf-8") for p in sorted(where.glob("*.md")))
