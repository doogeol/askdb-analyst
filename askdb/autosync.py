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
from functools import partial
from pathlib import Path

from . import backup, osdep, repo_watch, reports
from .ingest import redact

EVERY = {"off": None, "1h": dt.timedelta(hours=1), "6h": dt.timedelta(hours=6), "24h": dt.timedelta(days=1)}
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
    return {"version": 1, "every": "off", "at": None, "paused": False, "fails": 0, "yields": 0,
            "next": None, "history": []}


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
    good = (data["version"] == 1 and isinstance(every, str) and every in EVERY
            and (at is None or isinstance(at, str) and AT.fullmatch(at) is not None)
            and (every != "24h" or at is not None)
            and isinstance(data["paused"], bool)
            and all(type(data[key]) is int and data[key] >= 0 for key in ("fails", "yields"))
            and (data["next"] is None or _local_time(data["next"]))
            and isinstance(data["history"], list))
    if not good:
        return None
    data["history"] = [run for run in data["history"] if isinstance(run, dict)][-HISTORY:]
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


def next_run(every: str, at: str | None, moment: dt.datetime) -> str | None:
    """When a schedule next comes due: after the interval, or for 24h at the next HH:MM."""
    if every == "off":
        return None
    if every != "24h":
        return stamp(moment + EVERY[every])
    hour, minute = map(int, at.split(":"))
    found = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return stamp(found if found > moment else found + dt.timedelta(days=1))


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


def change(project, every: str, at: str | None, paused: bool) -> None:
    """Save what the person chose. ValueError names what is wrong."""
    if not (isinstance(every, str) and every in EVERY):
        raise ValueError("every: off, 1h, 6h, 24h 중 하나여야 합니다.")
    if at is not None and not (isinstance(at, str) and AT.fullmatch(at)):
        raise ValueError("at: HH:MM 형식의 시각이어야 합니다.")
    if every == "24h" and at is None:
        raise ValueError("매일 동기화할 시각을 고르세요.")
    at = at if every == "24h" else None
    data, damaged = read(project)
    if damaged:  # kept beside the new one, never silently lost
        with contextlib.suppress(FileNotFoundError):
            osdep.replace(file_of(project), file_of(project).with_name("autosync.json.bad"))
    moved = (every, at) != (data["every"], data["at"])
    resumed = data["paused"] and not paused
    if moved or resumed:
        data["yields"] = 0
    if not paused:
        data["fails"] = 0
    if moved or resumed or data["next"] is None:
        data["next"] = next_run(every, at, now())
    data.update(every=every, at=at, paused=paused)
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
    data["next"] = next_run(data["every"], data["at"], moment)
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
        data["next"] = next_run(data["every"], data["at"], moment)
        write(project, data)
    if dt.datetime.fromisoformat(data["next"]) > moment or not _quiet(hub):
        return None
    if hub.eval.get("running") or hub.wiki.get("running") or time.monotonic() < hub.auto.get("hold", 0):
        return None
    return data["next"] if project.load()["sources"] else None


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
