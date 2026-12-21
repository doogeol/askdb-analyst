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
import hashlib
import json
import math
import os
import re
import secrets
import socket
import time
from pathlib import Path

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from . import backends, netaddr, osdep, ports, share_server, tailnet, wiki, wiki_fs
from . import statlog
from .config import Project
from .ingest import redact

PORT = ports.SHARE  # a wish: a busy one is passed over (`Listener.start`)
CHOICES = {"1h": 3600, "8h": 8 * 3600, "1d": 86400, "3d": 3 * 86400, "7d": 7 * 86400, "30d": 30 * 86400}
DEFAULT_EXPIRY = "7d"
OPEN_EXPIRY = "1d"  # the default end of a new link in 일반 오픈 공유
SHOWN_EXPIRIES = ("1h", "1d", "7d")  # what the screens list besides 직접 정함 and 끄기 전까지 (8h, 3d, 30d stay valid for old rows)
MODES = ("personal", "tailscale", "open")
SAVED = ("enabled", "address", "port", "allowed", "host", "default_expiry", "allow_unlimited", "mode", "tailscale_host",
         "stop_on_sleep", "address_auto")
MAX_SECONDS, MIN_SECONDS = 365 * 86400, 60  # a chosen date: at most a year ahead, at least a minute
FOREVER = 4102444800.0  # 2100-01-01: the stored `expires` of a link without an end (its row says `unlimited`)
EXPIRED_KEEP = 7 * 86400  # an ended link stays in the list this long, then its row goes
CLOCK_BACK = 300  # seconds the PC clock may be found behind what was seen before it is not believed
MAX_LINKS, MAX_BYTES = 20, 1_000_000_000  # of one project (a note may be up to 100 MB: wiki_limits)
MAX_LOG = 1_000_000
CONNECTIONS, HEADER_SECONDS, CONNECTION_SECONDS = 64, 10, 600
SWEEP_SECONDS = 30
SHARE_ID = re.compile(r"s[0-9a-f]{10}")
CHAT = "chat:"  # the `path` of a link to a conversation: "chat:<id>" (a note's is a wiki path)
DASH = "dash:"  # ... to a dashboard: "dash:<id>"
SNAPSHOTS = (CHAT, DASH)  # paths that are no wiki page

TAILSCALE, PRIVATE, LOOPBACK = netaddr.TAILSCALE, netaddr.PRIVATE, netaddr.LOOPBACK

OFF_BY_ADMIN = "이 PC에서는 링크 공유가 꺼져 있습니다(관리자 설정)."
OPEN_WARNING = "이 링크를 아는 누구나 볼 수 있습니다 · 암호화되지 않은 HTTP"
OPEN_CONFIRM = "일반 오픈 공유는 켤 때마다 확인이 필요합니다. 설정 › 접속 및 공유에서 확인한 뒤 다시 하세요."
SLEPT = "PC가 잠자기에서 깨어나 공유를 멈췄습니다. 필요하면 다시 켜세요."
NO_TOKEN = "링크의 열쇠는 저장하지 않아서 이 링크는 새로 만들어야 합니다(다시 만들기)."
BAD_CODE = "접근 코드는 4~64자로 적어 주세요."
BAD_OPEN_CODE = "일반 오픈 공유의 접근 코드는 8~64자로 적어 주세요. 누구나 추측해 볼 수 있는 주소이기 때문입니다."
NOT_HERE = "서버(원격) 연결에서는 링크 공유를 쓰지 않습니다. 이 PC에서 직접 연 askdb(웹 화면·데스크톱 앱)에서만 됩니다. 서버에서는 파일로 내보내세요."
IS_OFF = "링크 공유가 꺼져 있습니다. 설정 > 접속 및 공유에서 켜세요."
NEEDS_CONSENT = "안내를 확인하고 동의해야 켤 수 있습니다."
NO_ADDRESS = "공유할 수 있는 주소가 없습니다. 사내 네트워크나 Tailscale에 연결한 뒤 다시 하세요."
BAD_ADDRESS = "이 주소로는 공유하지 않습니다. 사내(사설) 주소나 Tailscale 주소만 됩니다."
ADDRESS_GONE = "주소가 바뀌어 공유가 멈췄습니다."


class ShareError(wiki.WikiError):
    def __init__(self, text: str, status: int = 409, code: str = "share_refused"):
        super().__init__(text)
        self.status, self.code = status, code


# --- addresses ----------------------------------------------------------------------------------

kind_of = netaddr.kind_of


def candidates(fresh: bool = False) -> list[dict]:
    """This PC's addresses, each judged (see `netaddr.classify`): personal, VPN, Tailscale, virtual."""
    return netaddr.candidates(fresh)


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
    out = {"enabled": False, "address": None, "port": PORT, "allowed": True, "host": None,
           "default_expiry": DEFAULT_EXPIRY, "allow_unlimited": False, "mode": "personal", "tailscale_host": "name",
           "stop_on_sleep": True, "address_auto": False}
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
        with contextlib.suppress(netaddr.BadHost):
            if data.get("host"):
                out["host"] = netaddr.clean_host(data["host"])
        if data.get("default_expiry") in (*CHOICES, "unlimited"):
            out["default_expiry"] = data["default_expiry"]
        out["allow_unlimited"] = data.get("allow_unlimited") is True
        if out["default_expiry"] == "unlimited" and not out["allow_unlimited"]:
            out["default_expiry"] = DEFAULT_EXPIRY
        if valid_port(data.get("port")):
            out["port"] = data["port"]
        out["allowed"] = data.get("allowed", True) is True
        if data.get("mode") in MODES:
            out["mode"] = data["mode"]
        if data.get("tailscale_host") in ("name", "ip"):
            out["tailscale_host"] = data["tailscale_host"]
        out["stop_on_sleep"] = data.get("stop_on_sleep") is not False
        out["address_auto"] = data.get("address_auto") is True
    return out


def new_link_expiry(conf: dict) -> str:
    """The end a new link is offered: 1 day in 일반 오픈 공유 (anyone with the link), else the person's default."""
    return OPEN_EXPIRY if conf["mode"] == "open" else conf["default_expiry"]


def update(**changes) -> dict:
    """Change some settings and keep the rest."""
    conf = {**settings(), **changes}
    save_settings({key: conf[key] for key in SAVED})
    return conf


def display_host(conf: dict | None = None) -> str | None:
    """The host written into links: the one the person typed, else the address the listener has."""
    conf = conf or settings()
    return conf["host"] or conf["address"]


def valid_port(value) -> bool:
    return type(value) is int and 1024 <= value <= 65535


def save_settings(data: dict) -> None:
    path = settings_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    wiki_fs.write_private(path, json.dumps(data, ensure_ascii=False, indent=2))


# --- time -----------------------------------------------------------------------------------------

CLOCK_UNSURE = ("이 PC의 시계가 이전에 확인한 시각보다 늦어졌습니다. 시계를 되돌려 기한이 지난 링크를 다시 여는 것을 막기 위해 "
                "모든 링크를 닫았습니다. 시계가 맞다면 설정 > 접속 및 공유에서 '시계 확인'을 누르세요.")
CLOCK_PATH_NAME = "share-clock.json"


class Clock:
    """The time links are judged by. Expiry is an absolute time (UTC seconds). The latest time seen is kept
    beside the settings; a PC clock found behind it by more than `CLOCK_BACK` seconds (checked against
    the steady clock too) is not believed: every link answers as ended until the person confirms."""

    def __init__(self, wall=time.time, steady=time.monotonic, active=lambda: True):
        self.wall, self.steady, self.active = wall, steady, active  # `active`: only then is the file written
        self.seen, self.seen_steady, self.written = self._load(), None, 0.0
        self.unsure = False

    @staticmethod
    def _path() -> Path:
        return backends.settings_path().with_name(CLOCK_PATH_NAME)

    def _load(self) -> float:
        try:
            value = json.loads(backends.read_text(self._path())).get("seen")
        except (OSError, ValueError, AttributeError, RecursionError):
            return 0.0
        return float(value) if type(value) in (int, float) else 0.0

    def check(self) -> bool:
        """Look at the clock once; True while it is believed."""
        wall, steady = self.wall(), self.steady()
        expected = self.seen + (steady - self.seen_steady if self.seen_steady is not None else 0.0)
        if wall < expected - CLOCK_BACK:
            self.unsure = True
        if not self.unsure:
            if wall > self.seen or self.seen_steady is None:
                self.seen, self.seen_steady = max(wall, self.seen), steady
            if wall - self.written > 30 and self.active():
                self.save(wall)
        return not self.unsure

    def now(self) -> float:
        """The time to judge by: infinite (everything over) while the clock is not believed."""
        return self.wall() if self.check() else float("inf")

    def save(self, at: float) -> None:
        self.written = at
        with contextlib.suppress(OSError):
            path = self._path()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            wiki_fs.write_private(path, json.dumps({"seen": self.seen}))

    def confirm(self) -> None:
        """The person says the clock is right now."""
        wall = self.wall()
        self.seen, self.seen_steady, self.unsure = wall, self.steady(), False
        self.save(wall)


def resolve_expiry(kind: str, now: float, at=None, allow_unlimited: bool = False) -> tuple[float, bool]:
    """(expires, unlimited) from a preset key, "custom" with an absolute time `at` (UTC seconds), or "unlimited".
    A clock that is not believed (`Clock.now()` is inf) makes no expiry: never a link without an end."""
    if type(now) not in (int, float) or not math.isfinite(now):
        raise ShareError(CLOCK_UNSURE, 409, "clock")
    if kind == "unlimited":
        if not allow_unlimited:
            raise ShareError("'끄기 전까지' 링크는 설정 > 접속 및 공유에서 '무기한 링크 허용'을 켠 뒤에만 만듭니다.", 400, "bad_request")
        return FOREVER, True
    if kind == "custom":
        if type(at) not in (int, float) or at != at or at in (float("inf"), float("-inf")):
            raise ShareError("기한 날짜와 시각을 확인하세요.", 400, "bad_request")
        if at < now + MIN_SECONDS:
            raise ShareError("기한은 지금보다 뒤여야 합니다.", 400, "bad_request")
        if at > now + MAX_SECONDS:
            raise ShareError("기한은 오늘부터 365일 안에서 정합니다.", 400, "bad_request")
        return float(at), False
    if kind not in CHOICES:
        raise ShareError("기한은 1시간, 1일, 7일, 직접 정한 날짜, 끄기 전까지 중 하나입니다.", 400, "bad_request")
    return now + CHOICES[kind], False


def live(item: dict, now: float) -> bool:
    return math.isfinite(item["expires"]) and item["expires"] > now  # a stored inf is never a live link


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
    if sum(item["bytes"] for item in items if item["expires"] > time.time()) + size > MAX_BYTES:
        raise ShareError("공유본이 200 MB를 넘습니다. 쓰지 않는 링크를 끄고 다시 하세요.", 413, "too_large")


def _find(items: list[dict], sid: str) -> dict:
    found = next((item for item in items if item["id"] == sid), None)
    if found is None:
        raise ShareError("없는 링크입니다. 이미 꺼졌거나 기간이 끝났습니다.", 404, "not_found")
    return found


def policy_of(policy) -> str | None:
    """The response policy a link's page asked for (`faithful.View.header_policy`, kept with the link so that
    the header says exactly what the page's own policies say), or None for the listener's fixed safe one.
    Only a policy of the expected words is kept; the listener checks it again before it sends it."""
    return policy if share_server.policy_ok(policy) else None


def create(project: Project, rel: str, data: bytes, source_sha: str, expires: str,
           title: str | None = None, host: str | None = None, at=None, allow_unlimited: bool = False,
           now: float | None = None, policy: str | None = None, code: str | None = None) -> tuple[str, str]:
    """(id, token). `data` is a build of the page `rel` (or, with `title`, of the conversation or dashboard
    `rel`); the link does not run until armed. `host` is what its address will say; `expires` a preset,
    "custom" (with `at`) or "unlimited". `policy`: the build's own response policy (`policy_of`).
    `code`: an access code (4-64 characters), of which only a salted hash is kept."""
    now = time.time() if now is None else now
    end, unlimited = resolve_expiry(expires, now, at, allow_unlimited)
    if code is not None and not share_server.code_ok(code, settings()["mode"] == "open"):
        raise ShareError(BAD_OPEN_CODE if settings()["mode"] == "open" else BAD_CODE, 400, "bad_request")
    salt, digest = share_server.make_code(code) if code is not None else (None, None)
    with wiki.lock(project):
        _sweep(project, now)
        items = _read(project)
        if items is None:
            raise ShareError("공유 목록(local/shares.json)을 읽을 수 없어 링크를 만들지 않았습니다.")
        if sum(1 for item in items if live(item, now)) >= MAX_LINKS:
            raise ShareError(f"한 프로젝트에 살아 있는 링크는 {MAX_LINKS}개까지입니다. 쓰지 않는 링크를 끄세요.")
        _room(items, len(data))
        if rel.startswith(SNAPSHOTS):
            path, name = rel, redact(title or ("대시보드" if rel.startswith(DASH) else "대화"))[0]
        else:
            page = wiki.find(project, rel)
            path, name = page.rel, redact(page.title)[0]
        sid, token = "s" + secrets.token_hex(5), secrets.token_urlsafe(32)
        _put_snapshot(project, sid, data)
        _save(project, items + [{
            "id": sid, "path": path, "title": name, "token_sha": share_server.token_sha(token),
            "created": now, "expires": end, "unlimited": unlimited, "host": host, "source_sha": source_sha,
            "file_sha": wiki.sha(data), "bytes": len(data), "opens": 0, "last_open": None,
            "policy": policy_of(policy), **({"code_salt": salt, "code_hash": digest} if salt else {})}])
    return sid, token


def refresh(project: Project, sid: str, rel: str, data: bytes, source_sha: str, policy: str | None = None) -> None:
    """A new snapshot under the same link and time."""
    with wiki.lock(project):
        _sweep(project)
        items = rows(project)
        item = _find(items, sid)
        if not live(item, time.time()):
            raise ShareError("기한이 지난 링크입니다. '다시 열기'로 새 기한을 정하세요.", 409, "expired")
        if item["path"] != rel:
            raise ShareError("다른 노트의 미리보기입니다. 공유 창을 다시 여세요.")
        _room([other for other in items if other is not item], len(data))
        _put_snapshot(project, sid, data)
        item.update(source_sha=source_sha, file_sha=wiki.sha(data), bytes=len(data), policy=policy_of(policy))
        _save(project, items)


def rotate(project: Project, sid: str, host: str | None = None) -> str:
    """A new token (and the host the address now says); the old link opens nothing from the next request on."""
    with wiki.lock(project):
        _sweep(project)
        items = rows(project)
        item, token = _find(items, sid), secrets.token_urlsafe(32)
        if not live(item, time.time()):
            raise ShareError("기한이 지난 링크입니다. '다시 열기'로 새 기한을 정하세요.", 409, "expired")
        item["token_sha"] = share_server.token_sha(token)
        if host:
            item["host"] = host
        _save(project, items)
    return token


def set_host(project: Project, sid: str, host: str) -> None:
    """The host the link's address now says (its token stays: the old address' people use the new one)."""
    with wiki.lock(project):
        items = rows(project)
        _find(items, sid)["host"] = host
        _save(project, items)


def set_code(project: Project, sid: str, code: str | None) -> None:
    """A new access code for a link, or none (`code` None). The code is never kept, only its salted hash."""
    if code is not None and not share_server.code_ok(code, settings()["mode"] == "open"):
        raise ShareError(BAD_OPEN_CODE if settings()["mode"] == "open" else BAD_CODE, 400, "bad_request")
    salt, digest = share_server.make_code(code) if code is not None else (None, None)
    with wiki.lock(project):
        _sweep(project)
        items = rows(project)
        item = _find(items, sid)
        if not live(item, time.time()):
            raise ShareError("기한이 지난 링크입니다. '다시 열기'로 새 기한을 정하세요.", 409, "expired")
        item.pop("code_salt", None)
        item.pop("code_hash", None)
        if salt:
            item.update(code_salt=salt, code_hash=digest)
        _save(project, items)


def set_expiry(project: Project, sid: str, expires: str, now: float, at=None, delta=None,
               allow_unlimited: bool = False) -> float:
    """A later (or earlier) end for a live link; its address does not change. `delta` moves the end by
    that many seconds instead of naming it. Returns the new end."""
    with wiki.lock(project):
        _sweep(project, now)
        items = rows(project)
        item = _find(items, sid)
        if not live(item, now):
            raise ShareError("기한이 지난 링크입니다. '다시 열기'로 새 기한을 정하세요.", 409, "expired")
        if delta is not None:
            if type(delta) not in (int, float) or delta != delta or abs(delta) > MAX_SECONDS:
                raise ShareError("바꿀 기간을 확인하세요.", 400, "bad_request")
            base = now if item.get("unlimited") else item["expires"]
            end, unlimited = resolve_expiry("custom", now, min(base + delta, now + MAX_SECONDS), False)
        else:
            end, unlimited = resolve_expiry(expires, now, at, allow_unlimited)
        item.update(expires=end, unlimited=unlimited)
        _save(project, items)
    return end


def reopen(project: Project, sid: str, rel: str, data: bytes, source_sha: str, expires: str, now: float,
           at=None, allow_unlimited: bool = False, policy: str | None = None) -> None:
    """An ended link (still listed) opens again with a new end and a new snapshot; its address is the same."""
    end, unlimited = resolve_expiry(expires, now, at, allow_unlimited)
    with wiki.lock(project):
        _sweep(project, now)
        items = rows(project)
        item = _find(items, sid)
        if live(item, now):
            raise ShareError("이 링크는 아직 열려 있습니다.", 409, "share_refused")
        if item["path"] != rel:
            raise ShareError("다른 노트의 미리보기입니다. 공유 창을 다시 여세요.")
        if sum(1 for other in items if live(other, now)) >= MAX_LINKS:
            raise ShareError(f"한 프로젝트에 살아 있는 링크는 {MAX_LINKS}개까지입니다. 쓰지 않는 링크를 끄세요.")
        _room(items, len(data))
        _put_snapshot(project, sid, data)
        item.update(expires=end, unlimited=unlimited, source_sha=source_sha, file_sha=wiki.sha(data), bytes=len(data),
                    policy=policy_of(policy))
        _save(project, items)


def revoke(project: Project, sid: str) -> None:
    with wiki.lock(project):
        items = rows(project)
        item = _find(items, sid)
        _drop(project, sid)
        _save(project, [item for item in items if item["id"] != sid])
        statlog.activity(project, "share.off", item.get("path"))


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
            target = item["path"] if item["path"].startswith(SNAPSHOTS) else mapped(item["path"])  # a chat or dashboard is no note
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


def drop_dashboards(project: Project, alive) -> int:
    """Links to dashboards that are gone (deleted to the trash or erased) end; `alive`: the ids that remain.
    Their snapshots are removed first. How many ended."""
    if not book_path(project).exists():
        return 0
    with wiki.lock(project):
        items = _read(project)
        if items is None:
            return 0
        kept = []
        for item in items:
            if item["path"].startswith(DASH) and item["path"][len(DASH):] not in alive:
                _drop(project, item["id"])
            else:
                kept.append(item)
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


def _sweep(project: Project, now: float | None = None) -> None:
    """The links whose time is over lose their snapshot at once and stay listed (as ended) for a week;
    rows without a file and files without a row go."""
    items = _read(project)
    if items is None:
        return
    now = time.time() if now is None else now
    if now == float("inf"):  # a clock that is not believed ends nothing for good
        return
    kept = []
    for item in items:
        if live(item, now):
            if snapshot_path(project, item["id"]).is_file():
                kept.append(item)
            else:
                _drop(project, item["id"])
        else:
            _drop(project, item["id"])
            if now - item["expires"] <= EXPIRED_KEEP:
                kept.append({**item, "bytes": 0} if item["bytes"] else item)
    if kept != items:
        _save(project, kept)
    known = {item["id"] for item in kept if live(item, now)}
    with contextlib.suppress(OSError):
        for path in (project.local / "shares").iterdir():
            if path.stem not in known:
                path.unlink(missing_ok=True)


def sweep(project: Project, now: float | None = None) -> None:
    if book_path(project).exists():
        with wiki.lock(project):
            _sweep(project, now)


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
        self.port: int | None = None  # the port it holds, which may not be the one asked for
        self.wanted: int | None = None  # the port asked for

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, address: str, port: int, everywhere: bool = False) -> None:
        """`everywhere`: 0.0.0.0, only for 일반 오픈 공유 after the person confirmed it in this run (`Sharing.apply`)."""
        if kind_of(address) is None and not (everywhere and address == "0.0.0.0"):  # else never 0.0.0.0, never a public address
            raise ShareError(BAD_ADDRESS)
        try:  # a busy port is passed over: the next free one, else one the system picks (`ports.bind`)
            sock = ports.bind(address, port, reuse=True)  # reuse: a link just closed opens again on its port
        except OSError:
            raise ShareError(f"{address} 주소로 열 수 없습니다. 주소가 바뀌었을 수 있습니다. "
                             "설정 > 접속 및 공유에서 주소를 확인하세요.", code="port") from None
        config = uvicorn.Config(self.app, http=_Protocol, ws="none", lifespan="off", access_log=False,
                                log_config=None, server_header=False, date_header=True, proxy_headers=False,
                                limit_concurrency=32, timeout_keep_alive=5, timeout_graceful_shutdown=1,
                                h11_max_incomplete_event_size=8192)
        self.server, self.address, self.port, self.wanted = _Server(config), address, sock.getsockname()[1], port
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

    def __init__(self, projects, refused: str | None = None, wall=time.time):
        self.projects, self.refused = projects, refused
        self.wall, self.last_tick = wall, None  # the wall clock keeps going while the PC sleeps; the event loop's does not
        self.open_confirmed = False  # 일반 오픈 공유 was confirmed in THIS run (never kept: a restart asks again)
        self.armed: dict[str, Path] = {}  # link id -> its project's folder: this run only
        self.tokens: dict[str, str] = {}  # for showing a link again during this run
        self.opens: dict[str, list] = {}  # id -> [count, last], not yet written to the book
        self.table = share_server.Table()
        self.clock = Clock(active=lambda: bool(self.armed))
        self.listener = Listener(share_server.App(self.table, self._note, clock=self.clock.now))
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
        if not self.clock.check():
            raise ShareError(CLOCK_UNSURE, 409, "clock")
        if settings()["mode"] == "open" and not self.open_confirmed:
            raise ShareError(OPEN_CONFIRM, 409, "open_confirm")

    def confirm_open(self) -> None:
        """The person confirmed, in this run, that anyone who has a link and can reach this PC may open it."""
        self.open_confirmed = True

    def host(self, conf: dict | None = None) -> str | None:
        """What links say before the port. Personal: the typed host, else the address the listener holds.
        Tailscale: the MagicDNS name (or the Tailscale address, as chosen). Open: the typed host, else the
        recommended address of this PC."""
        conf = conf or settings()
        if conf["mode"] == "tailscale":
            return tailnet.host_of(tailnet.status(), conf["tailscale_host"])
        if conf["host"]:
            return conf["host"]
        if conf["mode"] == "open":
            return netaddr.default_address(candidates()) or conf["address"]
        return self.listener.address if self.listener.running else conf["address"]

    def addr_version(self) -> str:
        """A short word that changes when the address links say (host, port, mode) changes: a screen compares it."""
        conf = settings()
        text = f"{self.host(conf)}|{self.listener.port if self.listener.running else conf['port']}|{conf['mode']}"
        return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]

    def url(self, sid: str) -> str | None:
        token, host = self.tokens.get(sid), self.host()
        if token is None or host is None or not self.listener.running:
            return None
        return f"http://{netaddr.url_host(host)}:{self.listener.port}/s/{token}"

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

    def public(self, project: Project, item: dict, page_sha: str | None = None, now: float | None = None) -> dict:
        """A row as the screen gets it: no hash, no token except in the address made this run.
        `expired`: its time is over (listed for a week); `host_changed`: made with a host that links no
        longer carry, so those who got it cannot open it."""
        sid, now = item["id"], time.time() if now is None else now
        ended = not live(item, now)
        running = sid in self.armed and self.listener.running and not ended
        unlimited = bool(item.get("unlimited"))
        mine, made = self.host(), item.get("host")  # (settings are read once per row: cheap)
        return {"id": sid, "path": item["path"], "title": item["title"], "created": item["created"],
                "kind": "chat" if item["path"].startswith(CHAT) else "dashboard" if item["path"].startswith(DASH) else "note",
                "coded": bool(item.get("code_hash")),
                "expires": None if unlimited else item["expires"], "unlimited": unlimited, "expired": ended,
                "left": None if unlimited else max(0, int(item["expires"] - now)),
                "bytes": item["bytes"], "opens": item["opens"] + self.opens.get(sid, [0])[0],
                "running": running, "url": self.url(sid) if running else None,
                "host": made, "host_changed": bool(made and mine and made != mine and not ended),
                "stale": page_sha is not None and page_sha != item["source_sha"]}

    async def apply(self) -> None:
        """Make the table and the listener what the books, the switch and `armed` say."""
        async with self.lock:
            conf = settings()
            entries, ended = {}, set()
            if self.why_not() is None and conf["enabled"]:
                now = time.time()
                for root in set(self.armed.values()):
                    project = Project(root)
                    for item in rows(project):
                        path = snapshot_path(project, item["id"])
                        if item.get("unlimited") and not conf["allow_unlimited"]:
                            continue  # '무기한 링크 허용' was turned off: a link without an end does not open
                        if self.armed.get(item["id"]) == root and item["expires"] > now and path.is_file():
                            code = (item["code_salt"], item["code_hash"]) \
                                if isinstance(item.get("code_salt"), str) and isinstance(item.get("code_hash"), str) else None
                            entries[item["token_sha"]] = share_server.Entry(item["id"], str(path), item["expires"],
                                                                            policy_of(item.get("policy")), code)
                        elif item["expires"] <= now:
                            ended.add(item["token_sha"])  # asked for later, it is told that its time is over
            alive = {entry.id for entry in entries.values()}
            self.armed = {sid: root for sid, root in self.armed.items() if sid in alive}
            self.tokens = {sid: token for sid, token in self.tokens.items() if sid in alive}
            self.table.set(entries, ended)
            if not entries:
                await self.listener.stop()
                return
            mode, port = conf["mode"], conf["port"]
            try:
                if mode == "open" and not self.open_confirmed:
                    raise ShareError(OPEN_CONFIRM, 409, "open_confirm")
                address = self.choose_address(conf)
                everywhere = mode == "open"
                if self.listener.running and (self.listener.address, self.listener.wanted) == (address, port):
                    self.table.set_hosts(self.hosts_for(conf, address, self.listener.port))
                    return
                await self.listener.stop()
                self.table.set_hosts(())  # nothing is let in until the real port is known
                if address is None or not present(address):
                    raise ShareError(ADDRESS_GONE if address else NO_ADDRESS)
                await self.listener.start(address, port, everywhere)
            except ShareError as exc:
                self.problem = str(exc)
                self.halt()
                raise
            self.table.set_hosts(self.hosts_for(conf, address, self.listener.port))
            self.problem = None

    @staticmethod
    def hosts_for(conf: dict, address: str, port: int) -> set[str]:
        """The `host:port` forms a request may name in its Host header: what links say and what the listener
        holds, never anything else (a name of someone else's that points here is DNS rebinding)."""
        names = [] if address == "0.0.0.0" else [address]
        if address == "0.0.0.0":  # open: every address this PC has, since any of them may be reached
            names += [item["ip"] for item in candidates() if item.get("usable")]
        if conf["host"]:
            names.append(conf["host"])
        if conf["mode"] == "tailscale":
            found = tailnet.status()
            names += [found.get("ip"), found.get("name")]
        return {f"{netaddr.url_host(name)}:{port}".lower() for name in names if name}

    def choose_address(self, conf: dict) -> str | None:
        """The one address the listener holds: this PC's chosen one (personal; picked anew when the person never
        chose one and it is gone), the Tailscale address (tailscale: refused with the state's words while
        Tailscale is not running), or every adapter (open, already confirmed)."""
        mode = conf["mode"]
        if mode == "open":
            return "0.0.0.0"
        if mode == "tailscale":
            found = tailnet.status()
            if not tailnet.usable(found):
                raise ShareError(found["message"], 409, "tailscale")
            return found["ip"]
        address = self.bind_address(conf)
        if conf["address_auto"] and (address is None or not present(address)):
            fresh = netaddr.default_address(candidates(fresh=True))
            if fresh:
                update(address=fresh)
                return fresh
        return address

    @staticmethod
    def bind_address(conf: dict) -> str | None:
        """The one address of this PC the listener holds. The host written into links (`host`) may be
        a name or an address the network maps to this PC; it is never bound itself, except when it is
        one of this PC's own addresses. Never 0.0.0.0, never a public address."""
        host = conf["host"]
        if host and kind_of(host) in ("lan", "tailscale") and present(host):
            return host
        return conf["address"]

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
        self.open_confirmed = False  # the open mode is confirmed again the next time it is turned on
        self.halt()
        self.problem = None
        await self.apply()

    async def tick(self) -> None:
        """Expired links out, a changed address noticed, a sleep noticed."""
        self.flush()
        conf = settings()
        wall = self.wall()
        gap = wall - self.last_tick if self.last_tick is not None else 0.0
        self.last_tick = wall
        # asyncio's timers stand still while the PC sleeps, the wall clock does not: a tick that finds the clock far
        # ahead of its own pace woke from sleep (or the clock was set forward; either way the links stop).
        slept = gap > SWEEP_SECONDS * 2 + 60 and conf["stop_on_sleep"] and bool(self.armed)
        if slept:
            self.halt()
            self.problem = SLEPT
        if not self.clock.check():  # the server itself answers "ended" meanwhile; nothing is removed on a doubtful clock
            self.problem = CLOCK_UNSURE
            return
        if self.problem == CLOCK_UNSURE:
            self.problem = None
        for project in self.projects():
            with contextlib.suppress(OSError):
                await asyncio.to_thread(sweep, project)
        if self.listener.running and self.armed and conf["mode"] != "open":
            await self.follow_address(conf)
        with contextlib.suppress(ShareError):
            await self.apply()

    async def follow_address(self, conf: dict) -> None:
        """The address the listener holds left: when the person never chose one (personal) or Tailscale has a new
        one, the links go on there (same tokens: the table is by token); else they stop."""
        held = self.listener.address
        if conf["mode"] == "tailscale":
            found = await asyncio.to_thread(tailnet.status, True)
            if not tailnet.usable(found):
                self.problem = found["message"]
                self.halt()
            return  # a new address: `apply` restarts the listener on it
        if present(held):
            return
        fresh = netaddr.default_address(await asyncio.to_thread(candidates, True)) if conf["address_auto"] else None
        if fresh and fresh != held:
            update(address=fresh)
            return
        self.problem = ADDRESS_GONE
        self.halt()

    def readdress(self, project: Project, sid: str) -> str:
        """The link's row says the host links say now; the token stays, so the old link works at the new address."""
        if sid not in self.tokens:
            raise ShareError(NO_TOKEN, 409, "no_token")
        host = self.host()
        if not host or not self.listener.running:
            raise ShareError(NO_ADDRESS, 409, "share_refused")
        set_host(project, sid, host)
        return self.url(sid)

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
