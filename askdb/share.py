"""Links to shared notes, served by this PC (design wiki share §2).

A link is a snapshot: the bytes the preview showed, kept as `local/shares/<id>.html`, with a row in
`local/shares.json` holding the hash of its token and until when. The token itself is kept nowhere
on disk. A link answers only while the person has it running in this askdb run (`Sharing.armed`):
after a restart every link is stopped until 다시 켜기. Deleting the snapshot ends a link at once,
whatever the listener holds, so every way of revoking deletes the file first.

The switch, the address and the port are this PC's, in `share.json` beside `settings.json`.
The listener itself is `share_server` on its own socket; nothing here opens one until a link runs.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import ipaddress
import json
import os
import re
import secrets
import socket
import time
from pathlib import Path

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from . import backends, osdep, share_server, wiki, wiki_fs
from .config import Project
from .ingest import redact

PORT = 8780
CHOICES = {"1h": 3600, "1d": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
MAX_LINKS, MAX_BYTES = 20, 200_000_000  # of one project
MAX_LOG = 1_000_000
CONNECTIONS, HEADER_SECONDS, CONNECTION_SECONDS = 64, 10, 600
SWEEP_SECONDS = 30
SHARE_ID = re.compile(r"s[0-9a-f]{10}")
CHAT = "chat:"  # the `path` of a link to a conversation: "chat:<id>" (a note's is a wiki path)

TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
LOOPBACK = ipaddress.ip_network("127.0.0.0/8")

OFF_BY_ADMIN = "이 PC에서는 링크 공유가 꺼져 있습니다(관리자 설정)."
NOT_HERE = "링크 공유는 askdb를 웹 화면(askdb web)으로 연 PC에서만 됩니다. 데스크톱 앱과 원격 서버에서는 파일로 내보내세요."
IS_OFF = "링크 공유가 꺼져 있습니다. 설정 > 공유에서 켜세요."
NEEDS_CONSENT = "안내를 확인하고 동의해야 켤 수 있습니다."
NO_ADDRESS = "공유할 수 있는 주소가 없습니다. 사내 네트워크나 Tailscale에 연결한 뒤 다시 하세요."
BAD_ADDRESS = "이 주소로는 공유하지 않습니다. 사내(사설) 주소나 Tailscale 주소만 됩니다."
ADDRESS_GONE = "주소가 바뀌어 공유가 멈췄습니다."


class ShareError(wiki.WikiError):
    def __init__(self, text: str, status: int = 409, code: str = "share_refused"):
        super().__init__(text)
        self.status, self.code = status, code


# --- addresses ----------------------------------------------------------------------------------

def kind_of(address: str) -> str | None:
    """"tailscale" | "lan" | "loopback", or None for one that is never listened on."""
    try:
        found = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    if found in TAILSCALE:
        return "tailscale"
    if any(found in network for network in PRIVATE):
        return "lan"
    return "loopback" if found in LOOPBACK else None


def _source_toward(target: str) -> str | None:
    """The address this PC would send from. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((target, 9))
            return probe.getsockname()[0]
        except OSError:
            return None


def candidates() -> list[dict]:
    """What may be chosen, Tailscale first. Public addresses are listed as not usable."""
    found = [_source_toward("100.100.100.100"), _source_toward("192.0.2.1")]
    with contextlib.suppress(OSError, UnicodeError):
        found += [item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    out = []
    for address in dict.fromkeys(a for a in found if a):
        parsed, kind = ipaddress.IPv4Address(address), kind_of(address)
        if parsed.is_loopback or parsed.is_link_local or parsed.is_unspecified or kind == "loopback":
            continue
        label = {"tailscale": "Tailscale (암호화됨)", "lan": "사내·같은 네트워크"}.get(kind, "공인 주소로는 공유하지 않습니다")
        out.append({"ip": address, "kind": kind or "public", "label": label, "usable": kind is not None})
    return sorted(out, key=lambda item: ("tailscale", "lan", "public").index(item["kind"]))


def present(address: str) -> bool:
    """Whether the address is still one of this PC's."""
    with socket.socket(socket.AF_INET) as probe:
        try:
            probe.bind((address, 0))
            return True
        except OSError:
            return False


# --- this PC's settings --------------------------------------------------------------------------

def settings_path() -> Path:
    return backends.settings_path().with_name("share.json")


def settings() -> dict:
    """A damaged or missing file means off; only `allowed: false` (an administrator's) forbids."""
    out = {"enabled": False, "address": None, "port": PORT, "allowed": True}
    try:
        data = json.loads(backends.read_text(settings_path()))
    except FileNotFoundError:
        return out
    except (OSError, ValueError, RecursionError):
        return out
    if isinstance(data, dict):
        out["enabled"] = data.get("enabled") is True
        if isinstance(data.get("address"), str) and kind_of(data["address"]):
            out["address"] = data["address"]
        if valid_port(data.get("port")):
            out["port"] = data["port"]
        out["allowed"] = data.get("allowed", True) is True
    return out


def valid_port(value) -> bool:
    return type(value) is int and 1024 <= value <= 65535


def save_settings(data: dict) -> None:
    path = settings_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    wiki_fs.write_private(path, json.dumps(data, ensure_ascii=False, indent=2))


# --- the book of one project ----------------------------------------------------------------------

def book_path(project: Project) -> Path:
    return project.local / "shares.json"


def snapshot_path(project: Project, sid: str) -> Path:
    return project.local / "shares" / f"{sid}.html"


def _row(item) -> bool:
    return (isinstance(item, dict) and isinstance(item.get("id"), str) and SHARE_ID.fullmatch(item["id"]) is not None
            and all(isinstance(item.get(key), str) for key in ("path", "title", "token_sha", "source_sha", "file_sha"))
            and all(type(item.get(key)) in (int, float) for key in ("created", "expires", "bytes", "opens")))


def _read(project: Project) -> list[dict] | None:
    """The rows; None when there is a book that cannot be read (then nothing is removed on its word)."""
    try:
        data = json.loads(book_path(project).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError):
        return None
    items = data.get("items") if isinstance(data, dict) else None
    return [item for item in items if _row(item)] if isinstance(items, list) else None


def rows(project: Project) -> list[dict]:
    return _read(project) or []


def _save(project: Project, items: list[dict]) -> None:
    wiki_fs.write_private(book_path(project), json.dumps({"version": 1, "items": items}, ensure_ascii=False))


def _drop(project: Project, sid: str) -> None:
    """The file first: from that moment the link opens nothing."""
    snapshot_path(project, sid).unlink(missing_ok=True)


def _put_snapshot(project: Project, sid: str, data: bytes) -> None:
    path = snapshot_path(project, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{secrets.token_hex(8)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                               0o600), "wb") as handle:
            handle.write(data)
        osdep.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _room(items: list[dict], size: int) -> None:
    if sum(item["bytes"] for item in items) + size > MAX_BYTES:
        raise ShareError("공유본이 200 MB를 넘습니다. 쓰지 않는 링크를 끄고 다시 하세요.", 413, "too_large")


def _find(items: list[dict], sid: str) -> dict:
    found = next((item for item in items if item["id"] == sid), None)
    if found is None:
        raise ShareError("없는 링크입니다. 이미 꺼졌거나 기간이 끝났습니다.", 404, "not_found")
    return found


def create(project: Project, rel: str, data: bytes, source_sha: str, expires: str,
           title: str | None = None) -> tuple[str, str]:
    """(id, token). `data` is a build of the page `rel` (or, with `title`, of the conversation `rel`);
    the link does not run until armed."""
    if expires not in CHOICES:
        raise ShareError("기간은 1시간, 1일, 7일, 30일 중 하나입니다.", 400, "bad_request")
    with wiki.lock(project):
        _sweep(project)
        items = _read(project)
        if items is None:
            raise ShareError("공유 목록(local/shares.json)을 읽을 수 없어 링크를 만들지 않았습니다.")
        if len(items) >= MAX_LINKS:
            raise ShareError(f"한 프로젝트에 살아 있는 링크는 {MAX_LINKS}개까지입니다. 쓰지 않는 링크를 끄세요.")
        _room(items, len(data))
        if rel.startswith(CHAT):
            path, name = rel, redact(title or "대화")[0]
        else:
            page = wiki.find(project, rel)
            path, name = page.rel, redact(page.title)[0]
        sid, token, now = "s" + secrets.token_hex(5), secrets.token_urlsafe(32), time.time()
        _put_snapshot(project, sid, data)
        _save(project, items + [{
            "id": sid, "path": path, "title": name, "token_sha": share_server.token_sha(token),
            "created": now, "expires": now + CHOICES[expires], "source_sha": source_sha,
            "file_sha": wiki.sha(data), "bytes": len(data), "opens": 0, "last_open": None}])
    return sid, token


def refresh(project: Project, sid: str, rel: str, data: bytes, source_sha: str) -> None:
    """A new snapshot under the same link and time."""
    with wiki.lock(project):
        _sweep(project)
        items = rows(project)
        item = _find(items, sid)
        if item["path"] != rel:
            raise ShareError("다른 노트의 미리보기입니다. 공유 창을 다시 여세요.")
        _room([other for other in items if other is not item], len(data))
        _put_snapshot(project, sid, data)
        item.update(source_sha=source_sha, file_sha=wiki.sha(data), bytes=len(data))
        _save(project, items)


def rotate(project: Project, sid: str) -> str:
    """A new token; the old link opens nothing from the next request on."""
    with wiki.lock(project):
        _sweep(project)
        items = rows(project)
        item, token = _find(items, sid), secrets.token_urlsafe(32)
        item["token_sha"] = share_server.token_sha(token)
        _save(project, items)
    return token


def revoke(project: Project, sid: str) -> None:
    with wiki.lock(project):
        items = rows(project)
        _find(items, sid)
        _drop(project, sid)
        _save(project, [item for item in items if item["id"] != sid])


def follow(project: Project, mapped) -> None:
    """A rename or move takes the link along; a note that went to the trash loses its links."""
    if not book_path(project).exists():
        return
    with wiki.lock(project):
        items = _read(project)
        if items is None:  # unreadable: which note each snapshot is of is unknown, so all end
            for path in (project.local / "shares").glob("*.html"):
                path.unlink(missing_ok=True)
            return
        kept = []
        for item in items:
            target = item["path"] if item["path"].startswith(CHAT) else mapped(item["path"])  # a chat is no note
            if target is None:
                _drop(project, item["id"])
            else:
                kept.append({**item, "path": target})
        if kept != items:
            _save(project, kept)


def drop_chats(project: Project, ids) -> int:
    """A deleted conversation loses its links; their snapshots are removed first. How many ended."""
    gone = {CHAT + cid for cid in ids}
    if not gone or not book_path(project).exists():
        return 0
    with wiki.lock(project):
        items = _read(project)
        if items is None:
            return 0
        for item in items:
            if item["path"] in gone:
                _drop(project, item["id"])
        kept = [item for item in items if item["path"] not in gone]
        if kept != items:
            _save(project, kept)
        return len(items) - len(kept)


def forget_picture(project: Project, data: bytes) -> None:
    """A picture erased for good (`wiki_assets.reap`) ends every link whose snapshot embeds it: a
    snapshot is a copy, and the person asked for the picture to be gone."""
    shares = project.local / "shares"
    if not data or not shares.is_dir():
        return
    wanted = base64.b64encode(data)
    with wiki.lock(project):
        for path in shares.glob("*.html"):
            try:
                held = wanted in path.read_bytes()
            except OSError:
                held = True  # unreadable: it may hold the picture
            if held:
                path.unlink(missing_ok=True)
        _sweep(project)


def _sweep(project: Project) -> None:
    """Remove the links whose time is over, rows without a file and files without a row."""
    items = _read(project)
    if items is None:
        return
    now, kept = time.time(), []
    for item in items:
        if item["expires"] > now and snapshot_path(project, item["id"]).is_file():
            kept.append(item)
        else:
            _drop(project, item["id"])
    if kept != items:
        _save(project, kept)
    known = {item["id"] for item in kept}
    with contextlib.suppress(OSError):
        for path in (project.local / "shares").iterdir():
            if path.stem not in known:
                path.unlink(missing_ok=True)


def sweep(project: Project) -> None:
    if book_path(project).exists():
        with wiki.lock(project):
            _sweep(project)


# --- the log --------------------------------------------------------------------------------------

def log_path() -> Path:
    return backends.settings_path().with_name("share-log.jsonl")


def log(event: dict) -> None:
    """One line per answer: time, link id, client address, status, bytes. 1 MB, then one older file."""
    path = log_path()
    line = json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), **event}) + "\n"
    with contextlib.suppress(OSError):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size + len(line) > MAX_LOG:
            osdep.replace(path, path.with_name(path.name + ".1"))
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a",
                       encoding="utf-8", newline="\n") as file:
            file.write(line)


# --- the listener ---------------------------------------------------------------------------------

class _Protocol(H11Protocol):
    """A bound on open connections and on how long one may stay, so that a slow or silent caller
    cannot use up the files of the process the person's own askdb runs in."""

    def connection_made(self, transport):
        super().connection_made(transport)
        if len(self.connections) > CONNECTIONS:
            transport.abort()
            return
        self._limits = [self.loop.call_later(HEADER_SECONDS, self._silent, None),
                        self.loop.call_later(CONNECTION_SECONDS, transport.abort)]

    def _silent(self, answered):
        if self.cycle is answered:  # no whole request since the last answer (or since connecting)
            self.transport.abort()

    def on_response_complete(self):
        answered = self.cycle
        super().on_response_complete()
        if not self.transport.is_closing():  # a kept-alive connection gets the same time for its next request
            self._limits[0].cancel()
            self._limits[0] = self.loop.call_later(HEADER_SECONDS, self._silent, answered)

    def connection_lost(self, exc):
        for timer in getattr(self, "_limits", ()):
            timer.cancel()
        super().connection_lost(exc)


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):  # Ctrl+C belongs to the main server
        yield


class Listener:
    def __init__(self, app):
        self.app = app
        self.server = self.task = None
        self.address: str | None = None
        self.port: int | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, address: str, port: int) -> None:
        if kind_of(address) is None:  # never 0.0.0.0, never a public address
            raise ShareError(BAD_ADDRESS)
        sock = socket.socket(socket.AF_INET)
        try:
            osdep.claim_port(sock)
            if not osdep.WINDOWS:  # a link just closed must be able to open again on the same port
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((address, port))
            sock.listen(64)
        except OSError:
            sock.close()
            raise ShareError(f"{address} 의 {port}번 포트를 열 수 없습니다. 다른 프로그램이 쓰고 있거나 주소가 바뀌었습니다. "
                             "설정 > 공유에서 포트나 주소를 확인하세요.", code="port") from None
        config = uvicorn.Config(self.app, http=_Protocol, ws="none", lifespan="off", access_log=False,
                                log_config=None, server_header=False, date_header=True, proxy_headers=False,
                                limit_concurrency=32, timeout_keep_alive=5, timeout_graceful_shutdown=1,
                                h11_max_incomplete_event_size=8192)
        self.server, self.address, self.port = _Server(config), address, port
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        while not self.server.started and not self.task.done():
            await asyncio.sleep(0.01)
        if self.task.done():
            sock.close()
            self.task = None
            raise ShareError("공유 주소를 열지 못했습니다.", code="port")

    async def stop(self) -> None:
        server, task, self.server, self.task = self.server, self.task, None, None
        if task is None:
            return
        server.should_exit = True
        for connection in list(server.server_state.connections):
            connection.transport.abort()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)


# --- what runs ------------------------------------------------------------------------------------

class Sharing:
    """The links running in this askdb, and the listener they need. One per app.

    `refused` is why this askdb may never share (the desktop app, the remote daemon), `projects()`
    the workspace's projects.
    """

    def __init__(self, projects, refused: str | None = None):
        self.projects, self.refused = projects, refused
        self.armed: dict[str, Path] = {}  # link id -> its project's folder: this run only
        self.tokens: dict[str, str] = {}  # for showing a link again during this run
        self.opens: dict[str, list] = {}  # id -> [count, last], not yet written to the book
        self.table = share_server.Table()
        self.listener = Listener(share_server.App(self.table, self._note))
        self.problem: str | None = None
        self.lock = asyncio.Lock()
        self.sweeper: asyncio.Task | None = None

    def why_not(self) -> str | None:
        """Why no link can run here, before the person's own switch."""
        if self.refused:
            return self.refused
        if os.environ.get("ASKDB_SHARE", "").strip().lower() in ("off", "0", "false", "no"):
            return OFF_BY_ADMIN
        return None if settings()["allowed"] else OFF_BY_ADMIN

    def check(self) -> None:
        if why := self.why_not():
            raise ShareError(why, 403, "forbidden")
        if not settings()["enabled"]:
            raise ShareError(IS_OFF)

    def url(self, sid: str) -> str | None:
        token = self.tokens.get(sid)
        if token is None or not self.listener.running:
            return None
        return f"http://{self.listener.address}:{self.listener.port}/s/{token}"

    def _note(self, event: dict) -> None:
        if event.get("status") == 200 and event.pop("method", "") == "GET":
            count = self.opens.setdefault(event["id"], [0, 0])
            count[0], count[1] = count[0] + 1, time.time()
        log(event)

    def flush(self) -> None:
        """The counts of openings, into the books."""
        opens, self.opens = self.opens, {}
        for root in {self.armed[sid] for sid in opens if sid in self.armed}:
            project = Project(root)
            with wiki.lock(project):
                items = rows(project)
                for item in items:
                    if item["id"] in opens:
                        item["opens"] += opens[item["id"]][0]
                        item["last_open"] = opens[item["id"]][1]
                with contextlib.suppress(OSError):
                    _save(project, items)

    def public(self, project: Project, item: dict, page_sha: str | None = None) -> dict:
        """A row as the screen gets it: no hash, no token except in the address made this run."""
        sid = item["id"]
        running = sid in self.armed and self.listener.running
        return {"id": sid, "path": item["path"], "title": item["title"], "created": item["created"],
                "kind": "chat" if item["path"].startswith(CHAT) else "note",
                "expires": item["expires"], "left": max(0, int(item["expires"] - time.time())),
                "bytes": item["bytes"], "opens": item["opens"] + self.opens.get(sid, [0])[0],
                "running": running, "url": self.url(sid) if running else None,
                "stale": page_sha is not None and page_sha != item["source_sha"]}

    async def apply(self) -> None:
        """Make the table and the listener what the books, the switch and `armed` say."""
        async with self.lock:
            conf = settings()
            entries = {}
            if self.why_not() is None and conf["enabled"]:
                now = time.time()
                for root in set(self.armed.values()):
                    project = Project(root)
                    for item in rows(project):
                        path = snapshot_path(project, item["id"])
                        if self.armed.get(item["id"]) == root and item["expires"] > now and path.is_file():
                            entries[item["token_sha"]] = share_server.Entry(item["id"], str(path), item["expires"])
            alive = {entry.id for entry in entries.values()}
            self.armed = {sid: root for sid, root in self.armed.items() if sid in alive}
            self.tokens = {sid: token for sid, token in self.tokens.items() if sid in alive}
            self.table.set(entries)
            if not entries:
                await self.listener.stop()
                return
            address, port = conf["address"], conf["port"]
            if self.listener.running and (self.listener.address, self.listener.port) == (address, port):
                return
            await self.listener.stop()
            try:
                if address is None or not present(address):
                    raise ShareError(ADDRESS_GONE if address else NO_ADDRESS)
                await self.listener.start(address, port)
            except ShareError as exc:
                self.problem = str(exc)
                self.halt()
                raise
            self.problem = None

    def halt(self) -> None:
        """Every link stopped (none revoked)."""
        self.flush()
        self.armed, self.tokens = {}, {}
        self.table.set({})

    async def run(self, project: Project, sid: str, token: str | None = None) -> None:
        """Arm one link. `apply` raises when it cannot be listened for."""
        self.check()
        self.armed[sid] = project.root
        if token:
            self.tokens[sid] = token
        await self.apply()

    async def resume_all(self) -> None:
        self.check()
        for project in self.projects():
            await asyncio.to_thread(sweep, project)
            self.armed.update({item["id"]: project.root for item in rows(project)})
        await self.apply()

    async def stop_all(self) -> None:
        self.halt()
        self.problem = None
        await self.apply()

    async def tick(self) -> None:
        """Expired links out, a changed address noticed."""
        self.flush()
        for project in self.projects():
            with contextlib.suppress(OSError):
                await asyncio.to_thread(sweep, project)
        if self.listener.running and not present(self.listener.address):
            self.problem = ADDRESS_GONE
            self.halt()
        with contextlib.suppress(ShareError):
            await self.apply()

    async def watch(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:  # one bad book must not end the watching
                print(f"공유 링크 점검 실패: {type(exc).__name__}", flush=True)
            await asyncio.sleep(SWEEP_SECONDS)

    def start_watching(self) -> None:
        self.sweeper = asyncio.create_task(self.watch())

    async def close(self) -> None:
        if self.sweeper is not None:
            self.sweeper.cancel()
        self.halt()
        async with self.lock:
            await self.listener.stop()
