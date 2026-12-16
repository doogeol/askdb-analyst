"""Automatic sync (design v07 section 7): per-project settings in `local/autosync.json`, the pass
the server's scheduler makes over the workspace, and how a running automatic sync gives way.

Everything that reads or writes the settings file runs on the event loop without an await between
the read and the write, so the server cannot overwrite its own changes.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import re
import time
import traceback
import zlib
from functools import partial
from pathlib import Path

from . import backup, osdep, repo_watch, reports
from .ingest import redact

# Interval schedules count from the end of the last run; the others come due at a wall-clock time.
# "24h" is the old name of "daily at `at`" and stays so that settings written by 0.8 read unchanged.
INTERVALS = {"1h": 1, "2h": 2, "3h": 3, "4h": 4, "6h": 6, "8h": 8, "12h": 12}
FIXED = {"24h": dt.timedelta(days=1), "weekdays": dt.timedelta(days=1), "weekly": dt.timedelta(days=7)}
EVERY = {"off": None, **{key: dt.timedelta(hours=hours) for key, hours in INTERVALS.items()}, **FIXED, "custom": None}
EVERY_WORDS = "off, 1h, 2h, 3h, 4h, 6h, 8h, 12h, 24h, weekdays, weekly, custom"
MAX_HOURS = 168
JITTER = 15  # seconds at most, fixed per project: several projects due together do not start together
AT = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
HISTORY, PAUSE_AFTER, MAX_BYTES, MAX_REASON = 30, 3, 1_000_000, 500
ASK_QUIET = 300  # seconds without a question before an automatic sync may start
YIELD_RETRY = dt.timedelta(minutes=15)
WIKI_QUIET = 120  # seconds without a wiki page being written before an automatic sync may start
STOP_WAIT = 10  # seconds a question waits for the cancelled sync to end

YIELDED = "질문이 들어와 미뤘습니다."
REPLACED = "직접 동기화로 대체했습니다."
STOPPED = "중지했습니다."
OLD_COPY = "일부 자료는 갱신하지 못해 이전 사본을 썼습니다."


def now() -> dt.datetime:
    """Local time; the tests replace it."""
    return dt.datetime.now()


def stamp(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


# --- the settings file ----------------------------------------------------------------------------

def file_of(project) -> Path:
    return project.local / "autosync.json"


def default() -> dict:
    """Version 1 files lack `day`, `hours`, `window` and `catch_up`; they read as these values."""
    return {"version": 2, "every": "off", "at": None, "day": None, "hours": None, "window": None,
            "catch_up": True, "paused": False, "fails": 0, "yields": 0, "next": None, "history": []}


def _time(value) -> bool:
    return isinstance(value, str) and AT.fullmatch(value) is not None


def _window(value) -> bool:
    return value is None or (isinstance(value, dict) and set(value) == {"from", "to"}
                             and _time(value["from"]) and _time(value["to"]) and value["from"] != value["to"])


def _int(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _shape(every, at, day, hours) -> bool:
    """Whether what an `every` needs is there; surplus fields of an older or hand-written file are ignored."""
    return ((every not in FIXED or at is not None) and (every != "weekly" or day is not None)
            and (every != "custom" or hours is not None))


def _local_time(value) -> bool:
    try:
        return dt.datetime.fromisoformat(value).tzinfo is None
    except (TypeError, ValueError):
        return False


def _checked(data) -> dict | None:
    """The settings with absent keys filled in, or None when they cannot be trusted."""
    if not isinstance(data, dict):
        return None
    data = {**default(), **data}
    every, at = data["every"], data["at"]
    good = (data["version"] in (1, 2) and isinstance(every, str) and every in EVERY
            and (at is None or _time(at))
            and (data["day"] is None or _int(data["day"], 0, 6))
            and (data["hours"] is None or _int(data["hours"], 1, MAX_HOURS))
            and _window(data["window"]) and _shape(every, at, data["day"], data["hours"])
            and isinstance(data["catch_up"], bool)
            and isinstance(data["paused"], bool)
            and all(type(data[key]) is int and data[key] >= 0 for key in ("fails", "yields"))
            and (data["next"] is None or _local_time(data["next"]))
            and isinstance(data["history"], list))
    if not good:
        return None
    data["history"] = [run for run in data["history"] if isinstance(run, dict)][-HISTORY:]
    data["version"] = 2  # a version 1 file is a subset of this shape: nothing is lost on the next write
    return data


def read(project) -> tuple[dict, bool]:
    """(settings, damaged). A damaged file reads as the default, which never runs, and is left
    as it is until the person saves new settings."""
    try:
        with file_of(project).open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return default(), False
    except OSError:
        return default(), True
    try:
        found = _checked(json.loads(raw)) if len(raw) <= MAX_BYTES else None
    except (ValueError, RecursionError):
        found = None
    return (default(), True) if found is None else (found, False)


def write(project, data: dict) -> None:
    path = file_of(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    osdep.replace(temporary, path)


def _clock(at: str) -> tuple[int, int]:
    hour, minute = map(int, at.split(":"))
    return hour, minute


def inside(window: dict | None, moment: dt.datetime) -> bool:
    """Whether a moment is in the allowed hours; a window may pass midnight (22:00 to 06:00)."""
    if window is None:
        return True
    now_, start, end = moment.strftime("%H:%M"), window["from"], window["to"]
    return start <= now_ < end if start < end else now_ >= start or now_ < end


def opens(window: dict, moment: dt.datetime) -> dt.datetime:
    """The first moment at or after `moment` that is in the window."""
    if inside(window, moment):
        return moment
    hour, minute = _clock(window["from"])
    found = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return found if found > moment else found + dt.timedelta(days=1)


def gap(every: str, hours: int | None) -> dt.timedelta:
    """The time between two runs."""
    return dt.timedelta(hours=hours) if every == "custom" else EVERY[every]


def next_run(every: str, at: str | None, moment: dt.datetime, *, day: int | None = None,
             hours: int | None = None, window: dict | None = None) -> str | None:
    """When a schedule next comes due. Everything is wall-clock arithmetic on naive local times, so
    a change of summer time moves nothing: "09:00" stays 09:00 and "every 3 hours" is 3 hours of the
    clock on the wall. `day` counts from Monday = 0."""
    if every == "off":
        return None
    if every in FIXED:
        hour, minute = _clock(at)
        found = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if found <= moment:
            found += dt.timedelta(days=1)
        if every == "weekdays":
            while found.weekday() >= 5:
                found += dt.timedelta(days=1)
        elif every == "weekly":
            found += dt.timedelta(days=(day - found.weekday()) % 7)
        return stamp(found)
    found = moment + gap(every, hours)
    return stamp(found if window is None else opens(window, found))


def schedule_of(data: dict) -> dict:
    """The keyword arguments of `next_run` that a settings dict holds."""
    return {"day": data["day"], "hours": data["hours"], "window": data["window"]}


def _synced_since_yield(project, data: dict) -> bool:
    """Whether the warehouse was rebuilt after the last yielded run: that ends "yields in a row"."""
    ended = next((run.get("ended_at") for run in reversed(data["history"]) if run.get("result") == "yielded"), None)
    try:
        return project.warehouse.stat().st_mtime > dt.datetime.fromisoformat(ended).timestamp() + 1
    except (OSError, TypeError, ValueError):
        return False


def view(project) -> dict:
    data, damaged = read(project)
    if data["yields"] and _synced_since_yield(project, data):
        data["yields"] = 0
    return {**data, "damaged": damaged}


def summary(project) -> dict:
    """Keys added to the project's line in `/api/status` (`{"auto": {...}}`); cheap, no lock."""
    try:
        data, _ = read(project)
        return {"auto": {key: data[key] for key in ("every", "next", "paused", "fails")}}
    except Exception:  # the status of the whole workspace must not depend on one folder
        traceback.print_exc()
        return {}


def jitter(project) -> dt.timedelta:
    """A few seconds, the same every time for one project."""
    return dt.timedelta(seconds=zlib.crc32(str(project.root).encode("utf-8")) % (JITTER + 1))


KEEP = object()


def change(project, every: str, at: str | None, paused: bool, *, day=KEEP, hours=KEEP, window=KEEP, catch_up=KEEP) -> None:
    """Save what the person chose; a field that is not given keeps its saved value (older callers
    send none). ValueError names what is wrong."""
    if not (isinstance(every, str) and every in EVERY):
        raise ValueError(f"every: {EVERY_WORDS} 중 하나여야 합니다.")
    if at is not None and not _time(at):
        raise ValueError("at: HH:MM 형식의 시각이어야 합니다.")
    if every in FIXED and at is None:
        raise ValueError("동기화할 시각을 고르세요.")
    data, damaged = read(project)
    day = data["day"] if day is KEEP else day
    hours = data["hours"] if hours is KEEP else hours
    window = data["window"] if window is KEEP else window
    catch_up = data["catch_up"] if catch_up is KEEP else catch_up
    if day is not None and not _int(day, 0, 6):
        raise ValueError("day: 0(월요일)부터 6(일요일) 사이의 정수여야 합니다.")
    if every == "weekly" and day is None:
        raise ValueError("동기화할 요일을 고르세요.")
    if hours is not None and not _int(hours, 1, MAX_HOURS):
        raise ValueError(f"hours: 1부터 {MAX_HOURS} 사이의 정수여야 합니다.")
    if every == "custom" and hours is None:
        raise ValueError(f"몇 시간마다 동기화할지 1부터 {MAX_HOURS} 사이의 수로 입력하세요.")
    if not _window(window):
        raise ValueError("window: 시작과 끝이 서로 다른 HH:MM 시각 두 개여야 합니다.")
    if not isinstance(catch_up, bool):
        raise ValueError("catch_up: true 또는 false 여야 합니다.")
    interval = every in INTERVALS or every == "custom"
    at = at if every in FIXED else None
    day = day if every == "weekly" else None
    hours = hours if every == "custom" else None
    window = window if interval else None
    if damaged:  # kept beside the new one, never silently lost
        with contextlib.suppress(FileNotFoundError):
            osdep.replace(file_of(project), file_of(project).with_name("autosync.json.bad"))
    moved = (every, at, day, hours, window) != tuple(data[key] for key in ("every", "at", "day", "hours", "window"))
    resumed = data["paused"] and not paused
    if moved or resumed:
        data["yields"] = 0
    if not paused:
        data["fails"] = 0
    if moved or resumed or data["next"] is None:
        data["next"] = next_run(every, at, now(), day=day, hours=hours, window=window)
    data.update(every=every, at=at, day=day, hours=hours, window=window, catch_up=catch_up, paused=paused)
    write(project, data)


def record(project, result: str, reason: str, started_at: str, stats: dict | None = None) -> None:
    """One finished run into the history, with what follows from it for the schedule."""
    data, damaged = read(project)
    if damaged:
        return
    if _synced_since_yield(project, data):
        data["yields"] = 0
    moment = now()
    run = {"started_at": started_at, "ended_at": stamp(moment), "result": result, "reason": reason, "stats": stats}
    data["history"] = [*data["history"], run][-HISTORY:]
    data["next"] = next_run(data["every"], data["at"], moment, **schedule_of(data))
    if result == "ok":
        data["fails"] = data["yields"] = 0
    elif result == "failed":
        data["fails"] += 1
        data["paused"] = data["paused"] or data["fails"] >= PAUSE_AFTER
    elif result == "yielded":
        data["yields"] += 1
        if data["every"] != "off":
            data["next"] = stamp(moment + YIELD_RETRY)
    write(project, data)


# --- running --------------------------------------------------------------------------------------

def _remove_building(project) -> None:
    """A killed sync leaves its half-built database; removed under the sync lock, so that the one
    of a sync some other process is running is never touched."""
    with contextlib.suppress(OSError):  # BlockingIOError: someone else is syncing
        with open(project.root / "warehouse.duckdb.lock", "a+", newline="\n") as lock:
            osdep.lock(lock)
            try:
                for name in ("warehouse.duckdb.building", "warehouse.duckdb.building.wal"):
                    (project.root / name).unlink(missing_ok=True)
            finally:
                osdep.unlock(lock)


def _finished(project, hub, state: dict, task: asyncio.Task) -> None:
    """Done callback of an automatic sync: runs before anyone who awaited the task goes on."""
    if state.get("kind") == "publish":  # `repo_watch` has its own callback; nothing enters the history
        return
    try:
        if task.cancelled():  # at shutdown; it may never have reached its own clean-up
            state.update(running=False, cancelled=True)
        reason, stats = "", None
        if state["cancelled"]:
            _remove_building(project)
            why = state.get("stopped_by")
            result = "yielded" if why == "yielded" else "cancelled"
            reason = YIELDED if why == "yielded" else REPLACED if why == "replaced" else STOPPED
        elif state["error"]:
            result, reason = "failed", redact(str(state["error"]))[0][-MAX_REASON:]
        else:
            result, found = "ok", state["result"] or {}
            stats = {"tables": found.get("tables"), "documents": found.get("docs"), "skipped": found.get("skipped")}
            if any(kind.startswith("갱신 실패") for kind in found.get("skipped_by_reason") or {}):
                reason = OLD_COPY
        record(project, result, reason, state["started_at"], stats)
    except Exception:
        traceback.print_exc()
        hub.auto["hold"] = time.monotonic() + YIELD_RETRY.total_seconds()  # not again every minute


def _quiet(hub) -> bool:
    """Whether a project is left alone: nothing running or being changed, no recent question."""
    return (hub.busy is None and not hub.edit.locked() and not hub.backup.get("running")
            and time.monotonic() - hub.last_ask >= ASK_QUIET
            and time.monotonic() - getattr(hub, "wiki_saved", float("-inf")) >= WIKI_QUIET)


def _start(ctx, project, hub) -> None:
    hub.sync = state = ctx.new_sync_state(running=True, auto=True, started_at=stamp(now()))
    hub.sync_task = asyncio.create_task(ctx.run_sync(project, hub, True))
    hub.sync_task.add_done_callback(partial(_finished, project, hub, state))


def _due(project, hub, moment: dt.datetime) -> str | None:
    """The scheduled time of a project that should start now, else None."""
    data, damaged = read(project)
    if damaged or data["every"] == "off" or data["paused"]:
        return None
    if data["next"] is None:  # written by hand without one
        data["next"] = next_run(data["every"], data["at"], moment, **schedule_of(data))
        write(project, data)
    due = dt.datetime.fromisoformat(data["next"])
    if due + jitter(project) > moment or not _quiet(hub):
        return None
    if hub.eval.get("running") or hub.wiki.get("running") or time.monotonic() < hub.auto.get("hold", 0):
        return None
    if not project.load()["sources"]:
        return None
    if moment - due > gap(data["every"], data["hours"]) and not data["catch_up"]:
        # The PC was off for longer than a whole period: this run is let go, the next one is the next.
        data["next"] = next_run(data["every"], data["at"], moment, **schedule_of(data))
        write(project, data)
        return None
    if not inside(data["window"], moment):  # overdue, but outside the allowed hours: when they open
        data["next"] = stamp(opens(data["window"], moment))
        write(project, data)
        return None
    return data["next"]


async def tick(ctx) -> None:
    """One pass of the scheduler over the workspace."""
    found = []
    for name in ctx.project_names():
        try:
            _, project, hub = ctx.open_named(name)
            found.append((project, hub))
            if _quiet(hub):
                await backup.auto_pass(ctx, project, hub)
        except (Exception, SystemExit):  # one broken project must not stop the others
            traceback.print_exc()
    try:  # polls and publishes of repository analytics; a broken one never stops this pass
        await repo_watch.tick(ctx, found)
    except (Exception, SystemExit):
        traceback.print_exc()
    if catch_up := getattr(ctx, "catch_up_wiki", None):  # pages edited by hand: indexed, only those
        for project, hub in found:
            if hub.busy is None and not hub.edit.locked() and not hub.backup.get("running"):
                await catch_up(project, hub)
    if read := getattr(ctx, "read_pictures", None):   # pictures that were there before: one batch
        for project, hub in found:
            if _quiet(hub):
                read(project, hub, 1)
    try:  # scheduled reports: each runs as a task of its own
        reports.tick(ctx, found)
    except (Exception, SystemExit):
        traceback.print_exc()
    # No await from here to the task: what is checked still holds when the sync starts.
    if any(hub.sync.get("auto") and hub.sync["running"] for hub in ctx.hubs.values()):
        return
    moment, due = now(), []
    for project, hub in found:
        try:
            when = _due(project, hub, moment)
        except (Exception, SystemExit):
            traceback.print_exc()
            continue
        if when is not None:
            due.append((when, len(due), project, hub))
    if due:
        _, _, project, hub = min(due)  # the one waiting longest; the others at a later pass
        _start(ctx, project, hub)


# --- giving way -----------------------------------------------------------------------------------

async def _stop(hub, why: str) -> None:
    """Cancel a running automatic sync the way the stop button does, and wait for it to end."""
    state, task = hub.sync, hub.sync_task
    if not (state.get("auto") and state["running"]):
        return
    # With its result in hand the sync is done and only has to exit.
    if state["result"] is None and not state["cancelled"]:
        state.update(cancelled=True, stopped_by=why)
        if hub.proc is not None:  # otherwise `run_sync` sees the flag when it has one
            await osdep.terminate(hub.proc)
    if task is not None:
        await asyncio.wait([task], timeout=STOP_WAIT)


async def yield_to_person(hub) -> None:
    """Called when a question arrives, before its checks."""
    await _stop(hub, "yielded")


async def make_way(hub) -> None:
    """Called when a person starts a sync by hand, before its checks: ends an automatic one."""
    await _stop(hub, "replaced")
