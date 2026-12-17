"""The `/p1/` listener (design agent §6.1, §6.4, §6.5): its own socket, TLS, and nothing of the app.

This module imports the standard library, `starlette` and `peer_wire` only (a test reads the list): whoever
reaches this port can reach only the object given to `make_app` (a `PeerPort`). Every request is checked
here (size, rate, signature), every answer is signed, and every refusal is one of a few plain words.
"""
import asyncio
import datetime as dt
import json
import time
from collections import deque
from dataclasses import dataclass

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response
from starlette.routing import Route

from . import peer_wire

PER_PEER, AT_ONCE, DAY_BYTES, WINDOW = 120, 3, 500_000_000, 60.0
PRE_ADDRESS, PRE_ALL, CLIENTS = 10, 30, 2000
READ_SECONDS = 30.0
CHUNK = 64 * 1024
ITEM_MOST = 20_000_000
NOTE_BODY = 4_300_000  # a proposal or a level-4 write: 2 MB of text as JSON, with room for the rest
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
STATUS = {"unauthorized": 401, "clock": 401, "revoked": 403, "not_found": 404, "rate": 429, "busy": 429,
          "too_large": 413, "bad_request": 400, "internal": 500, "changed": 409, "full": 409,
          "front_matter": 400, "secrets": 400}
PRE = ("hello", "pair", "pair_state")  # served before the caller is paired


class Limiter:
    """Times of the last minute per key and over all; at most `CLIENTS` keys remembered."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.addresses: dict = {}
        self.all: deque = deque()
        self.peers: dict = {}
        self.open: dict = {}
        self.day = None
        self.sent: dict = {}

    @staticmethod
    def _trim(times: deque, since: float) -> deque:
        while times and times[0] <= since:
            times.popleft()
        return times

    def _take(self, book: dict, key, most: int) -> bool:
        now = self.clock()
        if key not in book and len(book) >= CLIENTS:
            for old in [k for k, v in book.items() if not self._trim(v, now - WINDOW)]:
                del book[old]
            if len(book) >= CLIENTS:
                return False
        mine = self._trim(book.setdefault(key, deque()), now - WINDOW)
        if len(mine) >= most:
            return False
        mine.append(now)
        return True

    def before_pairing(self, address: str) -> bool:
        if len(self._trim(self.all, self.clock() - WINDOW)) >= PRE_ALL:
            return False
        if not self._take(self.addresses, address, PRE_ADDRESS):
            return False
        self.all.append(self.clock())
        return True

    def paired(self, peer: str) -> bool:
        today = dt.date.today()
        if today != self.day:
            self.day, self.sent = today, {}
        return self.sent.get(peer, 0) < DAY_BYTES and self._take(self.peers, peer, PER_PEER)

    def enter(self, peer: str) -> bool:
        if self.open.get(peer, 0) >= AT_ONCE:
            return False
        self.open[peer] = self.open.get(peer, 0) + 1
        return True

    def leave(self, peer: str) -> None:
        self.open[peer] = max(0, self.open.get(peer, 0) - 1)

    def count(self, peer: str, size: int) -> None:
        self.sent[peer] = self.sent.get(peer, 0) + size


@dataclass
class Me:
    """What the listener knows of this PC: its certificate hash, its signing key, its current addresses
    (`() -> str` for `X-Peer-Addresses`) and, on 0.0.0.0, which local addresses may be answered on."""
    cert: str
    key: object
    addresses: object = lambda: ""
    allowed: object = None  # None: any; else a set of local IPs a request may arrive on


class _Answer(Response):
    """A signed answer sent in 64 KiB pieces; a slow reader is given up after `READ_SECONDS` a piece."""

    def __init__(self, body: bytes, status: int, headers: dict, done=None):
        super().__init__(status_code=status, headers={**headers, "content-length": str(len(body)),
                                                        "cache-control": "no-store"})
        self.data, self.done = body, done

    async def __call__(self, scope, receive, send):
        try:
            await asyncio.wait_for(send({"type": "http.response.start", "status": self.status_code,
                                         "headers": self.raw_headers}), READ_SECONDS)
            for at in range(0, len(self.data) or 1, CHUNK):
                await asyncio.wait_for(send({"type": "http.response.body", "body": self.data[at:at + CHUNK],
                                             "more_body": at + CHUNK < len(self.data)}), READ_SECONDS)
        finally:
            if self.done:
                self.done()


def _route(method: str, path: str):
    """(name, params) of the rows of §6.5, or None."""
    if not path.startswith(peer_wire.PREFIX + "/"):
        return None
    parts = path[len(peer_wire.PREFIX) + 1:].split("/")
    share = lambda s: len(s) == 11 and s[0] == "h" and set(s[1:]) <= peer_wire.HEX64  # noqa: E731
    item = lambda s: len(s) == 17 and s[0] == "i" and set(s[1:]) <= peer_wire.HEX64  # noqa: E731
    pid = lambda s: len(s) == 13 and s[0] == "p" and set(s[1:]) <= peer_wire.HEX64  # noqa: E731
    match (method, parts):
        case ("GET", ["hello"]):
            return "hello", ()
        case ("POST", ["pair"]):
            return "pair", ()
        case ("GET", ["pair", invite]) if len(invite) == 16 and set(invite) <= peer_wire.HEX64:
            return "pair_state", (invite,)
        case ("GET", ["shares"]):
            return "shares", ()
        case ("GET", ["shares", sid, "manifest"]) if share(sid):
            return "manifest", (sid,)
        case ("GET", ["shares", sid, "items", iid]) if share(sid) and item(iid):
            return "item", (sid, iid)
        case ("PUT", ["shares", sid, "items", iid]) if share(sid) and item(iid):
            return "put_item", (sid, iid)
        case ("POST", ["shares", sid, "proposals"]) if share(sid):
            return "proposal", (sid,)
        case ("GET", ["proposals", number]) if pid(number):
            return "proposal_state", (number,)
        case ("POST", ["addresses"]):
            return "addresses_changed", ()
        case ("POST", ["bye"]):
            return "bye", ()
    return None


async def _body(request: Request, most: int) -> bytes:
    length = request.headers.get("content-length", "")
    if length and (not length.isdigit() or int(length) > most):
        raise peer_wire.Refused("too_large")

    async def read() -> bytes:
        found = bytearray()
        async for piece in request.stream():
            found += piece
            if len(found) > most:
                raise peer_wire.Refused("too_large")
        return bytes(found)

    try:
        return await asyncio.wait_for(read(), READ_SECONDS)
    except (asyncio.TimeoutError, ClientDisconnect):
        raise peer_wire.Refused("bad_request") from None


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise peer_wire.Refused("bad_request")
    return data


def make_app(port, me: Me, nonces: peer_wire.NonceBook | None = None, limits: Limiter | None = None,
             wall=time.time) -> Starlette:
    nonces = nonces or peer_wire.NonceBook()
    limits = limits or Limiter()

    async def serve(request: Request):
        method, path = request.method, request.scope["path"]
        address = request.client.host if request.client else ""
        given = peer_wire.header(request.headers, "X-Peer-Id")
        caller = given if peer_wire.is_id(given) else ""
        nonce = peer_wire.header(request.headers, "X-Peer-Nonce")
        nonce = nonce if len(nonce) == 32 and set(nonce) <= peer_wire.HEX64 else ""
        held = None  # the peer whose concurrent place is taken

        def answer(status: int, body: bytes, kind: str = "application/json", extra: dict | None = None,
                   done=None) -> Response:
            addresses = me.addresses()
            headers = {"content-type": kind, **(extra or {}),
                       **peer_wire.sign_answer(me.key, status, nonce, body, addresses, me.cert, wall())}
            return _Answer(body, status, headers, done)

        def reply(data: dict, status: int = 200, done=None) -> Response:
            return answer(status, json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"), done=done)

        try:
            server = request.scope.get("server")
            if me.allowed is not None and (not server or server[0].split("%")[0] not in me.allowed):
                raise peer_wire.Refused("not_found")
            route = _route(method, path)
            query = request.scope.get("query_string", b"").decode("latin-1")
            signed = (method, path, query)
            if route is None or route[0] in PRE:
                if not limits.before_pairing(address):
                    raise peer_wire.Refused("rate")
                if route is None:
                    raise peer_wire.Refused("not_found")
                name, params = route
                body = await _body(request, peer_wire.PAIR_MOST)
                if name == "pair_state":
                    key = await run_in_threadpool(port.pair_key, params[0], caller)
                    if key is None:
                        raise peer_wire.Refused("unauthorized")
                    peer_wire.check_request(key, caller, request.headers, *signed, body, me.cert, nonces, wall())
                    return reply(await run_in_threadpool(port.pair_state, params[0], caller))
                if name == "pair":
                    return reply(await run_in_threadpool(port.pair, _json(body), address))
                return reply(await run_in_threadpool(port.hello, request.query_params.get("invite", "")))
            name, params = route
            key = await run_in_threadpool(port.peer_key, caller) if caller else None
            try:
                most = NOTE_BODY if name in ("proposal", "put_item") else peer_wire.JSON_MOST
                body = await _body(request, most if key else peer_wire.PAIR_MOST)
                if key is None:
                    raise peer_wire.Refused("unauthorized")
                peer_wire.check_request(key, caller, request.headers, *signed, body, me.cert, nonces, wall())
            except peer_wire.Refused:
                if not limits.before_pairing(address):  # guessing costs the same as pairing
                    raise peer_wire.Refused("rate") from None
                raise
            if not limits.paired(caller) or not limits.enter(caller):
                raise peer_wire.Refused("rate")
            held = caller
            await run_in_threadpool(port.touch, caller)

            def done(who=caller):
                limits.leave(who)

            if name == "item":
                have = request.headers.get("if-none-match", "").strip('"')
                data, kind, sha = await run_in_threadpool(port.item, caller, *params, have)
                if data is None:
                    result = answer(304, b"", kind, {"x-peer-sha": sha}, done)
                else:
                    if len(data) > ITEM_MOST:
                        raise peer_wire.Refused("too_large")
                    limits.count(caller, len(data))
                    result = answer(200, data, kind, {"x-peer-sha": sha}, done)
                held = None
                return result
            if name == "shares":
                data = await run_in_threadpool(port.shares, caller)
            elif name == "manifest":
                data = await run_in_threadpool(port.manifest, caller, params[0],
                                               request.query_params.get("after", ""))
            elif name in ("addresses_changed", "bye"):
                data = await run_in_threadpool(getattr(port, name), caller, _json(body))
            elif name == "proposal_state":
                data = await run_in_threadpool(port.proposal_state, caller, *params)
            else:  # proposal, put_item
                data = await run_in_threadpool(getattr(port, name), caller, *params, _json(body))
            result = reply(data, done=done)
            limits.count(caller, len(result.data))
            held = None
            return result
        except peer_wire.Refused as exc:
            code = exc.code if exc.code in STATUS else "internal"
            await run_in_threadpool(port.refused, code, caller, address)
            return reply({"code": code, **exc.extra}, exc.status or STATUS[code])
        except Exception:  # nothing of an inner error leaves this PC
            import traceback

            traceback.print_exc()
            return reply({"code": "internal"}, 500)
        finally:
            if held:
                limits.leave(held)

    return Starlette(routes=[Route("/{path:path}", serve, methods=METHODS), Route("/", serve, methods=METHODS)])
