"""The hub's `/h1/` listener (design agent §13.2): TLS, signed requests, signed answers, and no
management route.

This module imports the standard library, `starlette` and `peer_wire` only (a test reads the list): whoever
reaches this port reaches only the store object given to `make_app` (a `hub.Hub`). A store's refusal is an
exception with a `code`. Signing follows §6.4 with the hub's certificate hash, and `peer_wire`'s headers.

An upload is written to a temporary file while it arrives and its signature is checked over that file
(memory-mapped), so a large package never sits in memory.
"""
import asyncio
import contextlib
import json
import mmap
import os
import time
from collections import deque
from dataclasses import dataclass

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response
from starlette.routing import Route

from . import peer_wire

PREFIX = "/h1"
PRE_ADDRESS, PRE_ALL, CLIENTS = 10, 30, 2000
AT_ONCE, UPLOADS = 3, 4
WINDOW, READ_SECONDS, CHUNK = 60.0, 30.0, 64 * 1024
MB = 1024 * 1024
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
STATUS = {"unauthorized": 401, "clock": 401, "pending": 403, "blocked": 403, "closed": 403, "not_found": 404,
          "no_mailbox": 404, "conflict": 409, "too_large": 413, "quota": 413, "unknown_recipient": 400,
          "bad_request": 400, "rate": 429, "busy": 429, "full": 507, "internal": 500, "broken": 500}
MAIL = ("put_package", "packages", "package", "delete_packages", "put_box", "box", "delete_box")
ALWAYS = ("state",)  # what a pending or blocked member may still ask


class Limiter:
    """Requests of the last minute per caller; at most `CLIENTS` callers remembered."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.books: dict = {}
        self.all: deque = deque()
        self.open: dict = {}

    def _trim(self, times: deque) -> deque:
        while times and times[0] <= self.clock() - WINDOW:
            times.popleft()
        return times

    def take(self, key, most: int) -> bool:
        if key not in self.books and len(self.books) >= CLIENTS:
            for old in [k for k, v in self.books.items() if not self._trim(v)]:
                del self.books[old]
            if len(self.books) >= CLIENTS:
                return False
        mine = self._trim(self.books.setdefault(key, deque()))
        if len(mine) >= most:
            return False
        mine.append(self.clock())
        return True

    def before_member(self, address: str) -> bool:
        if len(self._trim(self.all)) >= PRE_ALL or not self.take("a:" + address, PRE_ADDRESS):
            return False
        self.all.append(self.clock())
        return True

    def enter(self, key: str, most: int = AT_ONCE) -> bool:
        if self.open.get(key, 0) >= most:
            return False
        self.open[key] = self.open.get(key, 0) + 1
        return True

    def leave(self, key: str) -> None:
        self.open[key] = max(0, self.open.get(key, 0) - 1)


@dataclass
class Me:
    """What the listener knows of this hub: certificate hash, signing key, public key, current addresses
    (`() -> str`) and, on 0.0.0.0, which local addresses may be answered on."""
    cert: str
    key: object
    public: bytes
    addresses: object = lambda: ""
    allowed: object = None


class _Answer(Response):
    """A signed answer sent in 64 KiB pieces; a slow reader is given up after `READ_SECONDS` a piece."""

    def __init__(self, body, status: int, headers: dict, done=()):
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
            for done in self.done:
                done()


def _route(method: str, path: str):
    """(name, params) of the rows of §13.2, or None."""
    if not path.startswith(PREFIX + "/"):
        return None
    parts = path[len(PREFIX) + 1:].split("/")
    share = lambda s: len(s) == 11 and s[0] == "h" and set(s[1:]) <= peer_wire.HEX64  # noqa: E731
    number = lambda s: s.isascii() and s.isdigit() and 0 < len(s) <= 16 and int(s) > 0  # noqa: E731
    match (method, parts):
        case ("GET", ["hello"]):
            return "hello", ()
        case ("POST", ["enrol"]):
            return "enrol", ()
        case ("GET", ["me"]):
            return "state", ()
        case ("PUT", ["me"]):
            return "update", ()
        case ("GET", ["members"]):
            return "members", ()
        case ("PUT", ["packages", sid, seq]) if share(sid) and number(seq):
            return "put_package", (sid, int(seq))
        case ("GET", ["packages"]):
            return "packages", ()
        case ("GET", ["packages", sid, seq]) if share(sid) and number(seq):
            return "package", (sid, int(seq))
        case ("DELETE", ["packages", sid]) if share(sid):
            return "delete_packages", (sid, None)
        case ("DELETE", ["packages", sid, seq]) if share(sid) and number(seq):
            return "delete_packages", (sid, int(seq))
        case ("POST", ["box", who]) if peer_wire.is_id(who):
            return "put_box", (who,)
        case ("GET", ["box"]):
            return "box", ()
        case ("DELETE", ["box", item]) if number(item):
            return "delete_box", (int(item),)
        case ("POST", ["leave"]):
            return "leave", ()
    return None


def _length(request: Request, most: int) -> int:
    length = request.headers.get("content-length", "")
    if length and (not length.isdigit() or int(length) > most):
        raise peer_wire.Refused("too_large")
    return int(length or 0)


async def _pieces(request: Request, most: int):
    """The body as it comes; too big, silent or cut is refused."""
    stream, total = request.stream().__aiter__(), 0
    while True:
        try:
            piece = await asyncio.wait_for(stream.__anext__(), READ_SECONDS)
        except StopAsyncIteration:
            return
        except (asyncio.TimeoutError, ClientDisconnect):
            raise peer_wire.Refused("bad_request") from None
        total += len(piece)
        if total > most:
            raise peer_wire.Refused("too_large")
        yield piece


async def _body(request: Request, most: int) -> bytes:
    _length(request, most)
    return b"".join([piece async for piece in _pieces(request, most)])


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise peer_wire.Refused("bad_request")
    return data


def _number(text: str) -> int:
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 16 else 0


def make_app(store, me: Me, nonces: peer_wire.NonceBook | None = None, limits: Limiter | None = None,
             wall=time.time) -> Starlette:
    nonces = nonces or peer_wire.NonceBook()
    limits = limits or Limiter()

    async def upload(request, caller, member, signed, params, settings):
        """A package body onto the disk, then the signature over it, then the store."""
        most = settings["package_mb"] * MB
        size = _length(request, most)
        store.check_room(size)
        early = peer_wire.header(request.headers, "X-Peer-Time")  # refuse what cannot pass before reading it
        if not early.isdigit() or abs(wall() - int(early)) > peer_wire.SKEW:
            raise peer_wire.Refused("clock")
        if not limits.enter("uploads", UPLOADS):
            raise peer_wire.Refused("busy")
        handle, temp = -1, None
        try:
            handle, temp = store.temp_file()
            total = 0
            with os.fdopen(handle, "wb") as out:
                handle = -1
                async for piece in _pieces(request, most):
                    total += len(piece)
                    await run_in_threadpool(out.write, piece)
            if not total:
                raise peer_wire.Refused("bad_request")

            def check() -> str:
                with open(temp, "rb") as back, mmap.mmap(back.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    peer_wire.check_request(member["public_key"], caller, request.headers, *signed, data,
                                            me.cert, nonces, wall())
                    return peer_wire.body_sha(data)

            sha = await run_in_threadpool(check)
            query = request.query_params
            return await run_in_threadpool(store.put_package, caller, params[0], params[1], query.get("full") == "1",
                                           [x for x in query.get("to", "").split(",") if x], temp, sha, total)
        finally:
            limits.leave("uploads")
            if handle >= 0:
                os.close(handle)
            if temp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(temp)

    async def act(request, name, params, caller, member, body, settings):
        """The routes of a signed, admitted member; returns plain data."""
        query = request.query_params
        if name == "state":
            return {"id": caller, "name": member["name"], "state": member["state"],
                    "features": features(settings)}
        if name == "update":
            await run_in_threadpool(store.update_member, caller, _json(body))
        elif name == "members":
            only = query.get("id", "")
            if only and not peer_wire.is_id(only):
                raise peer_wire.Refused("bad_request")
            return {"members": await run_in_threadpool(store.directory, caller, only)}
        elif name == "packages":
            return await run_in_threadpool(store.list_packages, caller, _number(query.get("after", "0")))
        elif name == "delete_packages":
            return {"removed": await run_in_threadpool(store.delete_packages, caller, *params)}
        elif name == "put_box":
            return await run_in_threadpool(store.put_box, caller, params[0], body)
        elif name == "box":
            return await run_in_threadpool(store.list_box, caller, _number(query.get("after", "0")))
        elif name == "delete_box":
            await run_in_threadpool(store.delete_box, caller, params[0])
        elif name == "leave":
            await run_in_threadpool(store.leave, caller)
        return {"ok": True}

    def features(settings: dict) -> list:
        return ["directory"] + (["mailbox"] if settings["mailbox"] else [])

    async def serve(request: Request):
        method, path = request.method, request.scope["path"]
        address = request.client.host if request.client else ""
        given = peer_wire.header(request.headers, "X-Peer-Id")
        caller = given if peer_wire.is_id(given) else ""
        nonce = peer_wire.header(request.headers, "X-Peer-Nonce")
        nonce = nonce if len(nonce) == 32 and set(nonce) <= peer_wire.HEX64 else ""
        done = []  # places taken, given back when the answer has gone

        def answer(status: int, body, kind: str = "application/json") -> Response:
            addresses = me.addresses()
            headers = {"content-type": kind,
                       **peer_wire.sign_answer(me.key, status, nonce, body, addresses, me.cert, wall())}
            response, done[:] = _Answer(body, status, headers, tuple(done)), []
            return response

        def reply(data: dict, status: int = 200) -> Response:
            return answer(status, json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"))

        def guessing(code: str):
            """A request that did not prove who it is costs as much as an unknown one."""
            if not limits.before_member(address):
                return peer_wire.Refused("rate")
            return peer_wire.Refused(code)

        try:
            server = request.scope.get("server")
            if me.allowed is not None and (not server or server[0].split("%")[0] not in me.allowed):
                raise peer_wire.Refused("not_found")
            route = _route(method, path)
            query = request.scope.get("query_string", b"").decode("latin-1")
            signed = (method, path, query)
            if route is None:
                raise guessing("not_found")
            name, params = route
            settings = await run_in_threadpool(store.settings)
            if name in ("hello", "enrol"):
                if not limits.before_member(address):
                    raise peer_wire.Refused("rate")
                body = await _body(request, peer_wire.PAIR_MOST)
                if name == "enrol":
                    result = await run_in_threadpool(store.enrol, _json(body))
                    return reply({**result, "id": peer_wire.peer_id(me.public), "cert_sha256": me.cert,
                                  "public_key": peer_wire.b64(me.public)})
                out = {"proto": [peer_wire.PROTO], "features": features(settings)}
                invite = request.query_params.get("invite", "")
                if invite and await run_in_threadpool(store.invite_open, invite):
                    out.update(id=peer_wire.peer_id(me.public), public_key=peer_wire.b64(me.public))
                return reply(out)

            member = await run_in_threadpool(store.member, caller) if caller else None
            if member is None:
                raise guessing("unauthorized")
            try:
                if name == "put_package" and member["state"] == "active" and settings["mailbox"]:
                    if not limits.take("m:" + caller, settings["per_minute"]) or not limits.enter(caller):
                        raise peer_wire.Refused("rate")
                    done.append(lambda: limits.leave(caller))
                    result = await upload(request, caller, member, signed, params, settings)
                    await run_in_threadpool(store.touch, caller)
                    return reply(result)
                most = settings["box_kb"] * 1024 if name == "put_box" else peer_wire.JSON_MOST
                body = await _body(request, most)
                peer_wire.check_request(member["public_key"], caller, request.headers, *signed, body, me.cert,
                                        nonces, wall())
            except peer_wire.Refused as exc:
                if exc.code in ("unauthorized", "clock"):
                    raise guessing(exc.code) from None
                raise
            if member["state"] != "active" and name not in ALWAYS:
                raise peer_wire.Refused(member["state"])
            if name in MAIL and not settings["mailbox"]:
                raise peer_wire.Refused("no_mailbox")
            if not limits.take("m:" + caller, settings["per_minute"]) or not limits.enter(caller):
                raise peer_wire.Refused("rate")
            done.append(lambda: limits.leave(caller))
            await run_in_threadpool(store.touch, caller)
            if name == "package":
                sender = request.query_params.get("from", caller)
                if not peer_wire.is_id(sender):
                    raise peer_wire.Refused("bad_request")
                found = await run_in_threadpool(store.open_package, caller, sender, *params)
                handle = open(found, "rb")
                try:
                    data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
                except (OSError, ValueError):
                    handle.close()
                    raise
                done.append(data.close)
                done.append(handle.close)
                return await run_in_threadpool(answer, 200, data, "application/octet-stream")
            return reply(await act(request, name, params, caller, member, body, settings))
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code not in STATUS:  # nothing of an inner error leaves this PC
                import traceback

                traceback.print_exc()
                code = "internal"
            elif code != "rate":
                await run_in_threadpool(store.log, caller, "refused", 0, code)
            return reply({"code": code}, STATUS[code])
        finally:
            for release in done:
                release()

    return Starlette(routes=[Route("/{path:path}", serve, methods=METHODS), Route("/", serve, methods=METHODS)])
