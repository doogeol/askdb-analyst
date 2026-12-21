"""Automatic sync, admission (design autosync v2, section 3): which due runs start now.

`admit` is pure: it is given what is due and what is running, and says who starts and why the others
wait. `state(ctx)` is the in-memory queue (`ctx.autoq`) the scheduler keeps between passes; it is
rebuilt from the settings files after a restart, because a run that is due is simply due again.
"""
from __future__ import annotations

import asyncio
import threading
import zlib
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import backends

DEFAULT, MOST = 2, 4  # syncs of different projects at once
HOST_LIMIT = 2  # syncs at once that connect to one server (git or website), manual ones counted
STARVED = 3  # a run refused this many times goes first, and keeps its servers for itself

WHY_FULL = "다른 동기화가 끝나면 시작"
WHY_MEMORY = "메모리가 부족해 대기"
WHY_ASKED = "질문 직후라 대기"
WHY_BACKUP = "백업이 끝나면 시작"
WHY_BUSY = "다른 동기화 중"
WHY_OTHER = "다른 작업이 끝나면 시작"
WHY_HOST = "같은 서버({host})에 이미 2건이 동기화 중"

_wakers: list = []  # (loop, event) of every queue: a backup thread asks them to pass early
_lock = threading.Lock()


def cap() -> int:
    """The setting `autosync_concurrency` (1-4); anything else reads as the default."""
    try:
        value = backends.load_settings()[0].get("autosync_concurrency", DEFAULT)
    except Exception:  # a settings file that cannot be read never stops the scheduler
        return DEFAULT
    return value if type(value) is int and 1 <= value <= MOST else DEFAULT


def state(ctx) -> dict:
    """`ctx.autoq`: {"waiting": {project: {"due", "since", "skipped", "why", "note"}}, "wake": Event, "low": bool}."""
    queue = getattr(ctx, "autoq", None)
    if queue is None:
        queue = ctx.autoq = {"waiting": {}, "wake": asyncio.Event(), "low": False}
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            with _lock:
                _wakers[:] = [pair for pair in _wakers if not pair[0].is_closed()]
                _wakers.append((loop, queue["wake"]))
    return queue


def wake_all() -> None:
    """From any thread: every scheduler passes early (a backup ended, so a project is quiet again)."""
    with _lock:
        pairs = list(_wakers)
    for loop, event in pairs:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # that loop is closed
            pass


# --- servers ----------------------------------------------------------------------------------------

def host_of(url) -> str | None:
    """Lower-case host name of a git or website address (`https://h/x`, `ssh://git@h/x`, `git@h:x`)."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    try:
        if "://" in url:
            return (urlsplit(url).hostname or "").lower() or None
    except ValueError:
        return None
    head = url.split(":", 1)[0]
    if ":" in url and "@" in head and "/" not in head:
        return head.rsplit("@", 1)[1].lower() or None
    return None


def hosts_of(project, only) -> frozenset[str]:
    """Hosts the sources in scope connect to (`only`: their names; empty means every source)."""
    names = set(only or ())
    found = set()
    for source in project.load().get("sources") or []:
        if source.get("type") in ("github", "site") and (not names or source.get("name") in names):
            host = host_of(source.get("url"))
            if host:
                found.add(host)
    return frozenset(found)


def running_hosts(ctx) -> Counter:
    """Syncs that run now, by host: manual ones count as much as automatic ones."""
    used = Counter()
    for hub in ctx.hubs.values():
        if hub.sync.get("running"):
            used.update(hub.sync.get("hosts") or ())
    return used


def running_auto(ctx) -> int:
    """Automatic syncs that use a slot; a repository publish does not."""
    return sum(1 for hub in ctx.hubs.values()
               if hub.sync.get("auto") and hub.sync.get("running") and hub.sync.get("kind") != "publish")


# --- admission --------------------------------------------------------------------------------------

@dataclass
class Candidate:
    name: str
    scheduled_at: str  # iso, as `since`: strings of this form sort as times
    since: str
    skipped: int
    hosts: frozenset
    project: object = None
    payload: object = field(default=None, repr=False)

    @property
    def key(self) -> int:
        """The old jitter: only breaks a tie, the same every time for one project."""
        root = getattr(self.project, "root", self.name)
        return zlib.crc32(str(root).encode("utf-8"))


def order(candidates: list[Candidate]) -> list[Candidate]:
    """Starved first, then the oldest due, then the longest waiting, then a fixed hash, then the name."""
    return sorted(candidates, key=lambda c: (c.skipped < STARVED, c.scheduled_at, c.since, c.key, c.name))


def admit(candidates: list[Candidate], slots: int, used: Counter, running: int, low: bool):
    """(who starts, {name: (why, skipped)} of the others). `slots`: free places under the cap; `used`:
    syncs running per host; `running`: automatic syncs running; `low`: memory is short, which allows
    one sync at most, and none while another runs. Counts a refusal on a server in `skipped`."""
    room = min(slots, (0 if running else 1) if low else slots)
    used, reserved, started, waits = Counter(used), set(), [], {}
    for one in order(candidates):
        if len(started) >= room:
            waits[one.name] = (WHY_MEMORY if low else WHY_FULL, one.skipped)
            continue
        full = sorted(host for host in one.hosts if used[host] >= HOST_LIMIT)
        taken = sorted(one.hosts & reserved)
        if full or taken:
            starved = one.skipped >= STARVED
            one.skipped += 1
            if starved:
                reserved |= one.hosts
            waits[one.name] = (WHY_HOST.format(host=(full or taken)[0]), one.skipped)
            continue
        started.append(one)
        used.update(one.hosts)
    return started, waits


# --- what the app shows -------------------------------------------------------------------------------

def overview(ctx) -> dict:
    """The body of `GET /api/autosync`: the cap, what runs and waits, and every project's schedule."""
    from . import autosync

    queue = state(ctx)
    running, projects = [], []
    for name in ctx.project_names():
        try:
            _, project, hub = ctx.open_named(name)
            shown = autosync.view(project, ctx)
        except (Exception, SystemExit):  # one broken project must not hide the others
            continue
        sync = hub.sync
        if sync.get("auto") and sync.get("running") and sync.get("kind") != "publish":
            running.append({"project": name, "name": name, "started_at": sync.get("started_at"),
                            "scheduled_at": sync.get("scheduled_at"), "note": sync.get("note")})
        history = shown["history"]
        projects.append({"project": name, "name": name, "paused": shown["paused"], "entries": shown["entries"],
                         "upcoming": shown["upcoming"], "last": history[-1] if history else None})
    waiting = [{"project": name, "name": name, **{key: item.get(key) for key in ("due", "since", "skipped", "why")}}
               for name, item in sorted(queue["waiting"].items(), key=lambda pair: (pair[1]["due"], pair[0]))]
    return {"concurrency": cap(), "memory_low": bool(queue["low"]), "running": running, "waiting": waiting,
            "projects": projects}
