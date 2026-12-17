"""How a signed request reaches another PC and how its answer is checked (design agent §6.4, §6.9, §6.10).

A `Transport` carries an `Envelope` and nothing else: signing and checking happen above it (`Client`), so a
later transport (the hub's mailbox) can carry envelopes it cannot forge. `DirectTls` is the only one in
Phase 2: a pinned TLS connection, tried at the host name first, then the addresses that worked before.
"""
from __future__ import annotations

import asyncio
import json
import socket
import time
from dataclasses import dataclass, field
from typing import Protocol

NAME, CONNECT, CERT, SIGNATURE, PERMISSION, CLOCK = "name", "connect", "cert", "signature", "permission", "clock"
STAGES = {NAME: "이름 찾기", CONNECT: "연결", CERT: "인증서", SIGNATURE: "서명", PERMISSION: "권한", CLOCK: "서명"}
TEXTS = {NAME: "주소를 찾을 수 없습니다.", CONNECT: "상대 PC에 연결할 수 없습니다. 상대 PC가 켜져 있고 공유가 켜져 있는지 확인하세요.",
         CERT: "상대 PC의 인증서가 바뀌었습니다.", SIGNATURE: "상대 PC의 답을 믿을 수 없습니다(서명이 맞지 않습니다).",
         PERMISSION: "상대 PC가 허락하지 않았습니다.",
         CLOCK: "두 PC의 시계가 5분 넘게 다릅니다. 날짜와 시간을 맞춰 주세요."}
ANSWER_MOST = 20_100_000  # bytes of one answer
ADDRESSES_KEPT = 8
CODES = {"unauthorized": PERMISSION, "revoked": PERMISSION, "not_found": PERMISSION, "clock": CLOCK}


class Failed(Exception):
    """A request that did not work: `stage` names where, `code` is the other PC's word when it answered."""

    def __init__(self, stage: str, code: str = "", text: str | None = None, data: dict | None = None):
        super().__init__(text or TEXTS[stage])
        self.stage, self.code, self.text = stage, code, text or TEXTS[stage]
        self.data = data or {}  # the verified answer of a refusal


@dataclass(frozen=True)
class Envelope:
    method: str
    path: str
    query: str = ""
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    status: int = 0
    via: str = ""  # the address that answered


@dataclass(frozen=True)
class Reason:
    ok: bool
    stage: str = CONNECT
    text: str = ""


class Transport(Protocol):
    async def send(self, peer: dict, envelope: Envelope) -> Envelope: ...

    async def reachable(self, peer: dict) -> Reason: ...


def attempts(peer: dict) -> list[str]:
    """Host name, then the last good address, then the others (§6.7)."""
    found = [peer.get("host") or "", *(peer.get("addresses") or [])]
    return list(dict.fromkeys(a for a in found if isinstance(a, str) and a))


def _worse(old: Failed | None, new: Failed) -> Failed:
    """Of several addresses: a certificate that differs matters most, then a refused connection, then a name."""
    rank = {CERT: 3, CONNECT: 2, NAME: 1}
    return new if old is None or rank.get(new.stage, 2) > rank.get(old.stage, 2) else old


class DirectTls:
    """A pinned TLS connection made in a worker thread."""

    def __init__(self, connect=None, most: int = ANSWER_MOST):
        self.connect = connect  # (host, port, pinned) -> an http.client connection; tests replace it
        self.most = most  # bytes of one answer

    def _open(self, host: str, port: int, pinned: str):
        from . import peer_tls

        made = (self.connect or peer_tls.PinnedConnection)(host, port, pinned)
        try:
            made.connect()
        except peer_tls.CertChanged:
            raise Failed(CERT) from None
        except socket.gaierror:
            raise Failed(NAME) from None
        except OSError:
            raise Failed(CONNECT) from None
        return made

    def _send(self, peer: dict, envelope: Envelope) -> Envelope:
        import http.client

        worst: Failed | None = None
        port, pinned = peer.get("port"), peer.get("cert_sha256") or ""
        for host in attempts(peer) if port else []:
            try:
                connection = self._open(host, port, pinned)
            except Failed as exc:
                worst = _worse(worst, exc)
                continue
            try:  # sent once: a request is not repeated at another address
                url = envelope.path + (f"?{envelope.query}" if envelope.query else "")
                connection.request(envelope.method, url, body=envelope.body or None, headers=dict(envelope.headers))
                reply = connection.getresponse()
                data = reply.read(self.most + 1)
                if len(data) > self.most or (reply.length or 0) > 0:
                    raise Failed(CONNECT, text="상대 PC의 답이 너무 크거나 끊겼습니다.")
                return Envelope(envelope.method, envelope.path, envelope.query, dict(reply.headers.items()), data,
                                reply.status, host)
            except (OSError, http.client.HTTPException):
                raise Failed(CONNECT) from None
            finally:
                connection.close()
        raise worst or Failed(NAME)

    async def send(self, peer: dict, envelope: Envelope) -> Envelope:
        return await asyncio.to_thread(self._send, peer, envelope)

    def _reach(self, peer: dict) -> Reason:
        worst: Failed | None = None
        port, pinned = peer.get("port"), peer.get("cert_sha256") or ""
        for host in attempts(peer) if port else []:
            try:
                self._open(host, port, pinned).close()
                return Reason(True, CONNECT, "")
            except Failed as exc:
                worst = _worse(worst, exc)
        worst = worst or Failed(NAME)
        return Reason(False, worst.stage, worst.text)

    async def reachable(self, peer: dict) -> Reason:
        return await asyncio.to_thread(self._reach, peer)


class Router:
    """The transports of a peer, in order: direct first, then `more(peer)`: the hubs of `peer.json`."""

    def __init__(self, transports: list | None = None):
        self.transports = transports or [DirectTls()]
        self.more = None  # (peer) -> [Transport]; web_peerhub sets it

    def of(self, peer: dict) -> list:
        return [*self.transports, *(self.more(peer) if self.more else [])]

    async def send(self, peer: dict, envelope: Envelope) -> Envelope:
        failed: Failed | None = None
        for transport in self.of(peer):
            if not getattr(transport, "carries", lambda e: True)(envelope):
                continue  # a mailbox takes only what may wait in a box
            try:
                return await transport.send(peer, envelope)
            except Failed as exc:
                failed = _worse(failed, exc)
        raise failed or Failed(CONNECT)

    async def reachable(self, peer: dict) -> Reason:
        found = Reason(False, CONNECT, TEXTS[CONNECT])
        for transport in self.of(peer):
            found = await transport.reachable(peer)
            if found.ok:
                break
        return found


@dataclass(frozen=True)
class Answer:
    """A checked answer of the other PC."""
    status: int
    body: bytes
    headers: dict
    via: str
    host: str
    ips: list

    def json(self) -> dict:
        try:
            data = json.loads(self.body or b"{}")
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise Failed(SIGNATURE, text="상대 PC의 답을 읽을 수 없습니다.")
        return data

    def header(self, name: str) -> str:
        from . import peer_wire

        return peer_wire.header(self.headers, name)


def learned(peer: dict, answer: Answer) -> dict:
    """The new host and address list after a verified answer (the address that worked first)."""
    ips = [answer.via, *answer.ips, *(peer.get("addresses") or [])]
    host = answer.host or peer.get("host") or ""
    return {"host": host, "addresses": list(dict.fromkeys(a for a in ips if a and a != host))[:ADDRESSES_KEPT]}


class Client:
    """Signs every request and checks every answer (bound to the request's nonce and the pinned certificate);
    an unsigned or wrongly signed answer is an error, never data."""

    def __init__(self, router: Router | None = None, identity=None, now=time.time):
        self.router, self._identity, self.now = router or Router(), identity, now

    def identity(self) -> dict:
        from . import peer

        return self._identity() if self._identity else peer.identity(create=True)

    async def call(self, record: dict, method: str, path: str, query: str = "", body: dict | None = None,
                   headers: dict | None = None, sign: bool = True, key: bytes | None = None) -> Answer:
        """`record`: a peer (`cert_sha256`, `host`, `addresses`, `port`, `public_key`). `key`: the publisher's
        public key when the record has none yet. Raises `Failed`; answers other than 200/304 are `Failed`
        with the other PC's code."""
        from . import peer_tls, peer_wire

        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
        sent = dict(headers or {})
        if data:
            sent["Content-Type"] = "application/json"
        cert = record.get("cert_sha256") or ""
        if sign:
            mine = self.identity()
            sent.update(peer_wire.sign_request(peer_tls.sign_key(mine), mine["id"], method, path, query, data, cert,
                                               self.now()))
        else:
            sent.setdefault("X-Peer-Nonce", peer_wire.new_nonce())
        reply = await self.router.send(record, Envelope(method, path, query, sent, data))
        try:
            public = key or peer_wire.unb64(record["public_key"], 32)
        except (KeyError, ValueError, TypeError):
            raise Failed(SIGNATURE) from None
        try:
            addresses = peer_wire.check_answer(public, reply.headers, reply.status, sent["X-Peer-Nonce"],
                                               reply.body, cert, self.now())
        except peer_wire.Refused as exc:  # no `code`: that word is only what a verified answer says
            raise Failed(CLOCK, "clock") if exc.code == "clock" else Failed(SIGNATURE) from None
        host, ips = peer_wire.unpack_addresses(addresses)
        answer = Answer(reply.status, reply.body, reply.headers, reply.via, host, ips)
        if reply.status not in (200, 304):
            raise self.refusal(answer)
        return answer

    @classmethod
    def refusal(cls, answer: Answer) -> Failed:
        """The verified answer of a refusal as the failure its caller sees."""
        data = answer.json()
        code = str(data.get("code") or "")[:40]
        return Failed(CODES.get(code, CONNECT), code, cls._word(code), data)

    @staticmethod
    def _word(code: str) -> str:
        return {"revoked": "공유가 끝났습니다.", "rate": "상대 PC가 잠시 요청을 제한합니다.",
                "busy": "상대 PC에 승인을 기다리는 요청이 가득합니다.", "unauthorized": "상대 PC가 이 PC를 모릅니다.",
                "not_found": "상대 PC에 없습니다.", "clock": TEXTS[CLOCK]}.get(code, TEXTS[CONNECT])
