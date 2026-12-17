"""The listener for shared notes (design wiki share §2.2): one route, on its own socket.

This module imports the standard library only, and a test reads its import list to keep it so:
whoever reaches this port can reach nothing else of askdb. It knows token hashes, the file each
one opens and until when; `share.py` fills that table and takes the answers' notes for the log.

A file is read a piece at a time and closed after each piece, so that a revoke (which deletes the
file) also works while a download is running, on Windows too.
"""
import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass

PATH = re.compile(rb"/s/([A-Za-z0-9_-]{43})")
CHUNK = 64 * 1024
GONE = "링크가 없거나 기간이 끝났습니다.\n".encode("utf-8")
EXPIRED = "기한이 지난 링크입니다.\n".encode("utf-8")
BUSY = "요청이 너무 많습니다. 잠시 뒤 다시 여세요.\n".encode("utf-8")
NO_METHOD = "열기만 할 수 있습니다.\n".encode("utf-8")
WRONG_HOST = "이 주소로는 열 수 없습니다.\n".encode("utf-8")
BAD_FORM = "보낸 내용을 읽을 수 없습니다.\n".encode("utf-8")
CODE_MIN, CODE_MAX, FORM_MAX = 4, 64, 512  # an access code's length; bytes of the posted form
OPEN_CODE_MIN = 8  # on 일반 오픈 공유 anyone on the internet may guess: a longer code
LINK_MISSES = 30  # wrong codes for one link (of any address) after which its form stays shut until the next run

# The page of a link with an access code: no style, no script; the one thing it can do is post the form to itself.
# `sandbox allow-forms` (no scripts, no origin) and `form-action 'self'` keep it that way.
FORM_POLICY = (b"default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; sandbox allow-forms")
FORM_HEAD = ('<!doctype html><html lang="ko"><head><meta charset="utf-8">'
             '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
             '<title>접근 코드</title></head><body><h1>이 링크에는 접근 코드가 필요합니다</h1>')
FORM_BODY = ('<form method="post" autocomplete="off"><p><label>접근 코드 <input type="password" name="code" '
             f'maxlength="{CODE_MAX}" autocomplete="off" required></label></p>'  # no autofocus: a sandboxed page without scripts may not take focus
             '<p><button type="submit">열기</button></p></form></body></html>')
FORM = (FORM_HEAD + FORM_BODY).encode("utf-8")
FORM_WRONG = (FORM_HEAD + '<p role="alert">코드가 맞지 않습니다</p>' + FORM_BODY).encode("utf-8")
COOKIE = "sc"

PER_CLIENT, PER_ALL, WINDOW = 60, 600, 60.0  # answers a minute
MISSES, MISS_WINDOW, BLOCK = 20, 600.0, 600.0
CLIENTS = 2000  # addresses remembered at once

SAFE = [
    (b"content-security-policy", b"default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; "
                                 b"form-action 'none'; frame-ancestors 'none'; sandbox"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store"),
    (b"x-robots-tag", b"noindex, nofollow"),
    (b"cross-origin-resource-policy", b"same-origin"),
]


# A page that runs web apps (a shared conversation, design: the faithful share) brings its own policy:
# the policies of its <meta> tags plus no framing and a sandbox, as one header. It is sent only when it is
# made of these words: every fetch, frame, worker, form target, plugin and base is 'none', scripts only
# by nonce, hash, inline or eval (never an address), and the sandbox never gives the page an origin.
DIRECTIVES = frozenset({"default-src", "script-src", "style-src", "img-src", "font-src", "media-src", "connect-src",
                        "form-action", "frame-src", "child-src", "worker-src", "manifest-src", "object-src",
                        "base-uri", "frame-ancestors", "sandbox"})
SHUT = frozenset({"default-src", "connect-src", "form-action", "frame-src", "child-src", "worker-src",
                  "manifest-src", "object-src", "base-uri", "frame-ancestors"})
SOURCE = re.compile(r"'none'|'unsafe-inline'|'unsafe-eval'|'unsafe-hashes'|'nonce-[A-Za-z0-9_-]{16,64}'"
                    r"|'sha256-[A-Za-z0-9+/]{43}='|data:|blob:")
SANDBOX = frozenset({"allow-scripts", "allow-forms"})
POLICY_CHARS = re.compile(r"[A-Za-z0-9 ;,:'+/=_-]{1,20000}")


def policy_ok(text) -> bool:
    """`text` is a page policy this listener may send instead of its own (see above)."""
    if not isinstance(text, str) or not POLICY_CHARS.fullmatch(text):
        return False
    parts = text.split(", ")
    if len(parts) > 4:
        return False
    for part in parts:
        seen: dict[str, list[str]] = {}
        for directive in part.split("; "):
            name, _, rest = directive.partition(" ")
            values = rest.split(" ") if rest else []
            if name not in DIRECTIVES or name in seen or "" in values:
                return False
            seen[name] = values
            if name == "sandbox":
                ok = set(values) <= SANDBOX
            elif name in SHUT:
                ok = values == ["'none'"]
            else:
                ok = bool(values) and all(SOURCE.fullmatch(value) for value in values)
            if not ok:
                return False
        if not {"default-src", "frame-ancestors", "sandbox", "script-src"} <= set(seen):
            return False
    return True


def headers_of(policy) -> list:
    """The answer headers of a page: the safe ones, with the page's own policy when it is one of the expected words."""
    if not policy_ok(policy):
        return SAFE
    return [(b"content-security-policy", policy.encode("ascii")), *SAFE[1:]]


def token_sha(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "replace")).hexdigest()


# --- the access code of a link: only a salted hash is kept ----------------------------------------------

def _derive(code: str, salt: bytes, alg: str) -> bytes:
    data = code.encode("utf-8")
    if alg == "scrypt":
        return hashlib.scrypt(data, salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return hashlib.pbkdf2_hmac("sha256", data, salt, 200_000, 32)


def code_ok(code, open_mode: bool = False) -> bool:
    return isinstance(code, str) and (OPEN_CODE_MIN if open_mode else CODE_MIN) <= len(code) <= CODE_MAX


def make_code(code: str) -> tuple[str, str]:
    """(salt, hash) as the book keeps them: hex, the hash tagged with how it was made. The code is never kept."""
    alg = "scrypt" if hasattr(hashlib, "scrypt") else "pbkdf2"
    salt = secrets.token_bytes(16)
    return salt.hex(), f"{alg}:{_derive(code, salt, alg).hex()}"


def check_code(stored, given) -> bool:
    """Whether `given` is the code behind `stored` (salt, hash); the same time whatever is wrong with it."""
    try:
        salt, tagged = bytes.fromhex(stored[0]), stored[1]
        alg, _, digest = tagged.partition(":")
        if alg not in ("scrypt", "pbkdf2") or not code_ok(given):
            return False
        return hmac.compare_digest(_derive(given, salt, alg).hex(), digest)
    except (ValueError, TypeError, AttributeError, IndexError, OSError):
        return False


@dataclass(frozen=True)
class Entry:
    id: str
    path: str  # the snapshot; never anything a request named
    expires: float  # wall clock
    policy: str | None = None  # the page's own policy (`policy_ok`), else the safe one
    code: tuple[str, str] | None = None  # (salt, hash) of the access code, when the link has one


def host_key(host: str) -> str:
    """How a Host is written in `Table.hosts`: lower case, an IPv6 literal in brackets, with its port."""
    return host.strip().lower()


class Table:
    """token hash -> Entry. `hosts`: the `host:port` forms (lower case, IPv6 in brackets) a request may name
    in its Host header; None checks nothing (a table built by a test), an empty set refuses every request."""

    def __init__(self):
        self._entries: dict[str, Entry] = {}
        self._ended: frozenset = frozenset()  # hashes of links whose time is over (listed for a while)
        self.hosts: frozenset[str] | None = None

    def set_hosts(self, hosts) -> None:
        self.hosts = None if hosts is None else frozenset(host_key(host) for host in hosts)

    def set(self, entries: dict[str, Entry], ended=()) -> None:
        self._entries, self._ended = dict(entries), frozenset(ended)

    def over(self, token: str, now: float) -> bool:
        """The token is one whose time is over (by the list, or by `now`)."""
        sha = token_sha(token)
        entry = self._entries.get(sha)
        return sha in self._ended or (entry is not None and not now < entry.expires)

    def __len__(self) -> int:
        return len(self._entries)

    def find(self, token: str, now: float) -> Entry | None:
        entry = self._entries.get(token_sha(token))
        return entry if entry is not None and now < entry.expires else None


class Limiter:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.all: deque[float] = deque()
        self.clients: dict[str, deque[float]] = {}
        self.misses: dict[str, deque[float]] = {}
        self.blocked: dict[str, float] = {}

    @staticmethod
    def _trim(times: deque, since: float) -> deque:
        while times and times[0] <= since:
            times.popleft()
        return times

    def allow(self, client: str) -> bool:
        now = self.clock()
        if self.blocked.get(client, 0) > now:
            return False
        self.blocked.pop(client, None)
        if len(self.clients) >= CLIENTS and client not in self.clients:
            self.clients = {k: v for k, v in self.clients.items() if self._trim(v, now - WINDOW)}
            self.misses = {k: v for k, v in self.misses.items() if self._trim(v, now - MISS_WINDOW)}
            self.blocked = {k: v for k, v in self.blocked.items() if v > now}
            if len(self.clients) >= CLIENTS:
                return False
        mine = self._trim(self.clients.setdefault(client, deque()), now - WINDOW)
        if len(mine) >= PER_CLIENT or len(self._trim(self.all, now - WINDOW)) >= PER_ALL:
            return False
        mine.append(now)
        self.all.append(now)
        return True

    def miss(self, client: str) -> None:
        now = self.clock()
        times = self._trim(self.misses.setdefault(client, deque()), now - MISS_WINDOW)
        times.append(now)
        if len(times) >= MISSES:
            self.blocked[client] = now + BLOCK
            del self.misses[client]


def _stamp(found: os.stat_result) -> tuple:
    return found.st_ino, found.st_size, found.st_mtime_ns


def _piece(path: str, offset: int) -> tuple[bytes, tuple]:
    handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        stamp = _stamp(os.fstat(handle))
        os.lseek(handle, offset, os.SEEK_SET)
        return os.read(handle, CHUNK), stamp
    finally:
        os.close(handle)


class App:
    """`note(event)` gets id (or miss), address, status and bytes: never a path, a token or a header."""

    def __init__(self, table: Table, note=None, limiter: Limiter | None = None, clock=time.time):
        self.table, self.note, self.clock = table, note or (lambda event: None), clock
        self.limiter = limiter or Limiter()
        self.secret = secrets.token_bytes(32)  # signs the cookie of a link with a code: new with every run
        self.wrong: dict[str, int] = {}  # (link, its code) -> wrong codes so far, whatever the address: kept for the run
        self.guessing = asyncio.Semaphore(2)  # hashing a guess is slow on purpose: never more than two at once

    @staticmethod
    def _host(scope) -> str | None:
        for name, value in scope.get("headers") or ():
            if name == b"host":
                return value.decode("latin-1")
        return None

    def _cookie(self, token: str, entry: Entry) -> str:
        return hmac.new(self.secret, (token_sha(token) + entry.code[1]).encode("ascii", "replace"), "sha256").hexdigest()

    def _has_cookie(self, scope, token: str, entry: Entry) -> bool:
        want = self._cookie(token, entry)
        for name, value in scope.get("headers") or ():
            if name != b"cookie":
                continue
            for part in value.decode("latin-1").split(";"):
                key, _, given = part.strip().partition("=")
                if key == COOKIE and hmac.compare_digest(given.encode("latin-1", "replace"), want.encode()):
                    return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close"})
            return
        client = (scope.get("client") or ("?",))[0]
        method = scope["method"]
        if not self.limiter.allow(client):
            return await self._say(send, method, client, 429, BUSY, [(b"retry-after", b"600")])
        hosts = self.table.hosts  # DNS rebinding: a page of another name that points here must not read this
        if hosts is not None:
            host = self._host(scope)
            if host is None or host_key(host) not in hosts:
                self.limiter.miss(client)
                return await self._say(send, method, client, 421, WRONG_HOST)
        found = PATH.fullmatch(scope.get("raw_path") or b"")
        entry = None
        if found and not scope.get("query_string"):
            entry = self.table.find(found[1].decode("ascii"), self.clock())
        if method == "POST" and entry is not None and entry.code is not None:
            return await self._enter(scope, receive, send, client, found[1].decode("ascii"), entry)
        if method not in ("GET", "HEAD"):
            self.limiter.miss(client)
            return await self._say(send, method, client, 405, NO_METHOD, [(b"allow", b"GET, HEAD")])
        if entry is not None and entry.code is not None and not self._has_cookie(scope, found[1].decode("ascii"), entry):
            return await self._form(send, method, client, entry, 200, FORM)
        first = None
        if entry is not None:
            try:
                first = _piece(entry.path, 0)
            except OSError:  # revoked a moment ago
                entry = None
        if entry is None:
            if found and not scope.get("query_string") and self.table.over(found[1].decode("ascii"), self.clock()):
                return await self._say(send, method, client, 410, EXPIRED)  # a known link: not counted as a miss
            self.limiter.miss(client)
            return await self._say(send, method, client, 404, GONE)
        data, stamp = first
        size, sent = stamp[1], 0
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(size).encode()),
            *headers_of(entry.policy)]})
        try:
            while method == "GET" and data:
                sent += len(data)
                await send({"type": "http.response.body", "body": data, "more_body": sent < size})
                if sent >= size:
                    return
                if self.table.find(found[1].decode("ascii"), self.clock()) != entry:
                    return  # revoked, stopped or over: the answer stays short and the connection closes
                try:
                    data, now = _piece(entry.path, sent)
                except OSError:
                    return
                if now != stamp:
                    return
            if method == "HEAD" or size == 0:
                await send({"type": "http.response.body", "body": b""})
        finally:
            self.note({"id": entry.id, "address": client, "status": 200, "bytes": sent, "method": method})

    async def _form(self, send, method: str, client: str, entry: Entry, status: int, page: bytes, extra: list = []):
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(page)).encode()),
            (b"content-security-policy", FORM_POLICY), *extra, *SAFE[1:]]})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else page})
        self.note({"id": entry.id, "address": client, "status": status, "bytes": len(page), "form": True})

    async def _enter(self, scope, receive, send, client: str, token: str, entry: Entry):
        """The posted form of a link with a code: a right code sets the cookie and goes back to the same address."""
        kind = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"content-type"), "")
        length = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"content-length"), "")
        if kind.split(";")[0].strip().lower() != "application/x-www-form-urlencoded" or not length.isdigit() \
                or int(length) > FORM_MAX or any(k == b"transfer-encoding" for k, _ in scope["headers"]):
            self.limiter.miss(client)
            return await self._say(send, "POST", client, 400, BAD_FORM)
        body, more = b"", True
        while more and len(body) <= FORM_MAX:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
        if more or len(body) > FORM_MAX:
            self.limiter.miss(client)
            return await self._say(send, "POST", client, 400, BAD_FORM)
        try:
            given = urllib.parse.parse_qs(body.decode("utf-8"), strict_parsing=False, max_num_fields=4).get("code", [""])[0]
        except (UnicodeDecodeError, ValueError):
            given = ""
        lock = token_sha(token) + entry.code[1]  # a new code for the link is a new count
        if self.wrong.get(lock, 0) >= LINK_MISSES:
            self.limiter.miss(client)
            return await self._say(send, "POST", client, 429, BUSY, [(b"retry-after", b"600")])
        async with self.guessing:
            right = await asyncio.get_running_loop().run_in_executor(None, check_code, entry.code, given)
        if not right:
            self.wrong[lock] = self.wrong.get(lock, 0) + 1
            self.limiter.miss(client)
            return await self._form(send, "POST", client, entry, 403, FORM_WRONG)
        # Lax, not Strict: the form page is sandboxed (no origin), so its post is a cross-site navigation and a
        # Strict cookie would not come back with the redirect. The cookie opens one read-only snapshot only.
        cookie = f"{COOKIE}={self._cookie(token, entry)}; HttpOnly; SameSite=Lax; Path=/s/{token}".encode("ascii")
        await send({"type": "http.response.start", "status": 303, "headers": [
            (b"location", f"/s/{token}".encode("ascii")), (b"set-cookie", cookie), (b"content-length", b"0"), *SAFE]})
        await send({"type": "http.response.body", "body": b""})
        self.note({"id": entry.id, "address": client, "status": 303, "bytes": 0, "form": True})

    async def _say(self, send, method: str, client: str, status: int, words: bytes, extra: list = []):
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(words)).encode()),
            *extra, *SAFE]})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else words})
        self.note({"miss": True, "address": client, "status": status, "bytes": len(words)})
