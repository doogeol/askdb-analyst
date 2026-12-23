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
import time
import traceback
import zlib
from functools import partial
from pathlib import Path

from . import backup, categories, keepsession_run, osdep, repo_watch, reports, sync_plan, sync_queue, worksync
from .ingest import redact

# Interval schedules count from the end of the last run; the others come due at a wall-clock time.
# "24h" is the old name of "daily at `at`" and stays so that settings written by 0.8 read unchanged.
INTERVALS = {"1h": 1, "2h": 2, "3h": 3, "4h": 4, "6h": 6, "8h": 8, "12h": 12}
FIXED = {"24h": dt.timedelta(days=1), "weekdays": dt.timedelta(days=1), "weekly": dt.timedelta(days=7)}
EVERY = {"off": None, **{key: dt.timedelta(hours=hours) for key, hours in INTERVALS.items()}, **FIXED, "custom": None}
EVERY_WORDS = "off, 1h, 2h, 3h, 4h, 6h, 8h, 12h, 24h, weekdays, weekly, custom"
MAX_HOURS = 168
MIRROR = ("every", "at", "day", "hours", "window")  # the top-level keys an older app reads
JITTER = 15  # seconds at most, fixed per project: several projects due together do not start together
AT = sync_plan.AT
HISTORY, PAUSE_AFTER, MAX_BYTES, MAX_REASON = 30, 3, 1_000_000, 500
ASK_QUIET = 300  # backups and picture indexing still need an idle project
YIELD_RETRY = dt.timedelta(minutes=15)
WIKI_QUIET = 120  # seconds without a wiki page being written before an automatic sync may start
STOP_WAIT = 10  # seconds to wait for a cancelled sync before an exclusive operation

YIELDED = "다른 작업을 먼저 처리하기 위해 자동 동기화를 미뤘습니다."
REPLACED = "직접 동기화로 대체했습니다."
STOPPED = "중지했습니다."
OLD_COPY = "일부 자료는 갱신하지 못해 이전 사본을 썼습니다."
GONE = "대상 자료가 없어 건너뜀"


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


_time, _window, _clock = sync_plan.time_ok, sync_plan.window_ok, sync_plan.clock
inside, opens = sync_plan.inside, sync_plan.opens  # sched_when uses these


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


def _entries_checked(raw) -> list[dict] | None:
    """The entries of a file as saved, or None when they cannot be trusted (each one carries its id)."""
    if not (isinstance(raw, list) and all(isinstance(item, dict) and "id" in item for item in raw)):
        return None
    try:
        found = sync_plan.check_entries(raw)
    except ValueError:
        return None
    return found if [item["id"] for item in found] == [item["id"] for item in raw] else None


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
    if "entries" in data:
        found = _entries_checked(data["entries"])
        if found is None:
            return None
        mirrored = sync_plan.mirror(found) == {key: data[key] for key in MIRROR}
        # An older app that saved its own schedule changed the top-level keys and not the entries:
        # then what it saved is the schedule, and the entries are one entry made from it again.
        data["entries"] = found
        if not mirrored:
            del data["entries"]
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


def view(project, ctx=None) -> dict:
    """The settings as the app shows them: the saved keys, `entries` (the virtual one of an older file
    flagged `"legacy": true`), the next five runs, and `waiting` (the queue's item for this project,
    from `ctx.autoq`, else None)."""
    data, damaged = read(project)
    if data["yields"] and _synced_since_yield(project, data):
        data["yields"] = 0
    entries = [dict(entry) for entry in sync_plan.entries_of(data)]
    upcoming = [] if damaged or data["paused"] else sync_plan.upcoming(data, now())
    queue = getattr(ctx, "autoq", None) or {}
    waiting = queue.get("waiting", {}).get(project.root.name)
    return {**data, "damaged": damaged, "entries": entries, "upcoming": upcoming,
            "waiting": dict(waiting) if waiting else None}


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
    if moved:  # the old body describes the whole schedule: the entries it replaces are not kept
        data.pop("entries", None)
    write(project, data)


def _earliest(entries: list[dict]) -> str | None:
    return min((entry["next"] for entry in entries if entry["on"] and entry["next"]), default=None)


def change_entries(project, entries, paused, catch_up=KEEP) -> None:
    """Save the entries the person chose (`next` is ignored and computed; an entry whose schedule did
    not change keeps its `next`). The top-level keys are written as the mirror an older app reads.
    ValueError in Korean names what is wrong."""
    found = sync_plan.check_entries(entries)
    if not isinstance(paused, bool):
        raise ValueError("paused: true 또는 false 여야 합니다.")
    data, damaged = read(project)
    catch_up = data["catch_up"] if catch_up is KEEP or catch_up is None else catch_up
    if not isinstance(catch_up, bool):
        raise ValueError("catch_up: true 또는 false 여야 합니다.")
    before = {entry["id"]: entry for entry in sync_plan.entries_of(data)}
    moment, moved = now(), len(found) != len(before)
    schedule = ("on", "kind", "days", "at", "hours", "window")
    for entry in found:
        old = before.get(entry["id"])
        if old is not None and old["next"] and all(old[key] == entry[key] for key in schedule):
            entry["next"] = old["next"]
            continue
        moved = True
        entry["next"] = stamp(sync_plan.next_of(entry, moment)) if entry["on"] else None
    if damaged:  # kept beside the new one, never silently lost
        with contextlib.suppress(FileNotFoundError):
            osdep.replace(file_of(project), file_of(project).with_name("autosync.json.bad"))
    if moved or (data["paused"] and not paused):
        data["yields"] = 0
    if not paused:
        data["fails"] = 0
    data.update(sync_plan.mirror(found), entries=found, next=_earliest(found), catch_up=catch_up, paused=paused)
    write(project, data)


def _advance(data: dict, ids, moment: dt.datetime, yielded: bool) -> None:
    """After a run the entries it merged come due again: the next date after `moment`, or in a quarter
    of an hour when a question made the run give way."""
    for entry in data["entries"]:
        if entry["id"] in ids and entry["on"]:
            entry["next"] = stamp(moment + YIELD_RETRY if yielded else sync_plan.next_of(entry, moment))
    data["next"] = _earliest(data["entries"])


def record(project, result: str, reason: str, started_at: str, stats: dict | None = None, *,
           scheduled_at: str | None = None, entries=None, note: str | None = None) -> None:
    """One finished run into the history, with what follows from it for the schedule. `entries`: the
    ids of the entries the run merged (they get their next time); `scheduled_at`, `note`: see section 3."""
    data, damaged = read(project)
    if damaged:
        return
    if _synced_since_yield(project, data):
        data["yields"] = 0
    moment = now()
    run = {"started_at": started_at, "ended_at": stamp(moment), "result": result, "reason": reason, "stats": stats,
           **({"scheduled_at": scheduled_at} if scheduled_at else {}), **({"entries": list(entries)} if entries else {}),
           **({"note": note} if note else {})}
    data["history"] = [*data["history"], run][-HISTORY:]
    if isinstance(data.get("entries"), list):
        _advance(data, set(entries or ()), moment, result == "yielded")
    else:
        data["next"] = next_run(data["every"], data["at"], moment, **schedule_of(data))
        if result == "yielded" and data["every"] != "off":
            data["next"] = stamp(moment + YIELD_RETRY)
    if result == "ok":
        data["fails"] = data["yields"] = 0
    elif result == "failed":
        data["fails"] += 1
        data["paused"] = data["paused"] or data["fails"] >= PAUSE_AFTER
    elif result == "yielded":
        data["yields"] += 1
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


def _finished(project, hub, state: dict, task: asyncio.Task, wake: asyncio.Event | None = None) -> None:
    """Done callback of an automatic sync: runs before anyone who awaited the task goes on. A freed
    slot wakes the scheduler, so that what waits for it starts at once."""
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
        if notes := (state.get("result") or {}).get("outlook_notes"):
            reason = " · ".join(filter(None, (reason, *notes)))[:MAX_REASON]
        record(project, result, reason, state["started_at"], stats, scheduled_at=state.get("scheduled_at"),
               entries=state.get("entries"), note=state.get("note"))
    except Exception:
        traceback.print_exc()
        hub.auto["hold"] = time.monotonic() + YIELD_RETRY.total_seconds()  # not again every minute
    finally:
        if wake is not None:
            wake.set()


def _can_build(hub, project=None) -> bool:
    """The new warehouse is built separately. Only writers and unfinished changes hold it up."""
    if hub.sync.get("applying") or (project is not None and not worksync.idle_items(project)):
        return False
    return (not hub.sync["running"] and not hub.edit.locked() and not hub.backup.get("running")
            and time.monotonic() - getattr(hub, "wiki_saved", float("-inf")) >= WIKI_QUIET)


def _quiet(hub, project=None) -> bool:
    """Backups and picture indexing retain the full quiet period, including for active answers."""
    return hub.busy is None and time.monotonic() - hub.last_ask >= ASK_QUIET and _can_build(hub, project)


def _why_waiting(hub, project=None) -> str | None:
    """Why a project with a due run cannot start now (shown in the queue), None when it can."""
    if hub.sync["running"]:
        return sync_queue.WHY_BUSY
    if hub.backup.get("running"):
        return sync_queue.WHY_BACKUP
    if (not _can_build(hub, project) or hub.eval.get("running")
            or time.monotonic() < hub.auto.get("hold", 0)):
        return sync_queue.WHY_OTHER
    return None


def _start(ctx, project, hub, run: sync_plan.Run, only=(), changed: bool = False, hosts=frozenset(),
           listed: bool = True) -> None:
    """Start the sync of a run. `only`: names of the sources to read afresh (none: all, or every
    source that changed when `changed`); `listed`: the file has entries whose ids the history keeps."""
    extra = {"full": True} if run.mode == "full" else {}
    if run.note:
        extra["note"] = run.note
    hub.sync = state = ctx.new_sync_state(
        running=True, auto=True, started_at=stamp(now()), scheduled_at=stamp(run.scheduled_at),
        entries=list(run.ids) if listed else [], only=list(only), changed=changed, hosts=sorted(hosts), **extra)
    hub.sync_task = asyncio.create_task(ctx.run_sync(project, hub, True))
    hub.sync_task.add_done_callback(partial(_finished, project, hub, state, wake=sync_queue.state(ctx)["wake"]))


def _skip(project, run: sync_plan.Run, moment: dt.datetime, listed: bool) -> None:
    """A run with nothing to read (its sources are gone): in the history, and the entries move on."""
    record(project, "cancelled", GONE, stamp(moment), None, scheduled_at=stamp(run.scheduled_at),
           entries=run.ids if listed else None, note=run.note)


def _resolve(project, run: sync_plan.Run) -> tuple[list[str], bool, bool]:
    """(source names, only the changed, nothing to read) of a run: categories become the names of the
    sources filed under them, below them included; names the project no longer has are dropped."""
    scope = run.scope
    if scope == "all":
        return [], False, False
    have = set(categories.names(project))
    names = {name for name in scope["sources"] if name in have}
    if scope["categories"]:
        try:
            names.update(categories.sources_in(project, scope["categories"]))
        except categories.CategoryError:
            pass
    return sorted(names), scope["changed"], not names and not scope["changed"]


def _due_entries(data: dict, moment: dt.datetime) -> list[dict]:
    return [entry for entry in sync_plan.entries_of(data)
            if entry["on"] and entry["next"] and dt.datetime.fromisoformat(entry["next"]) <= moment]


def _fill(project, data: dict) -> None:
    """A file written by hand without a `next`: worked out and saved."""
    moment = now()
    if isinstance(data.get("entries"), list):
        missing = [entry for entry in data["entries"] if entry["on"] and not entry["next"]]
        for entry in missing:
            entry["next"] = stamp(sync_plan.next_of(entry, moment))
        if missing:
            data["next"] = _earliest(data["entries"])
            write(project, data)
    elif data["every"] != "off" and data["next"] is None:
        data["next"] = next_run(data["every"], data["at"], moment, **schedule_of(data))
        write(project, data)


def _due(project) -> tuple[dict, sync_plan.Run] | None:
    """(settings, run) of a project that has something due now, else None; reads only, but for a
    `next` that is missing."""
    data, damaged = read(project)
    if damaged or data["paused"]:
        return None
    _fill(project, data)
    run = sync_plan.due(data, now())
    return (data, run) if run else None


def _release(project, data: dict, moment: dt.datetime) -> list[dict]:
    """The due entries that really start now. One that is overdue by more than a whole period with
    `catch_up` off is let go, one outside its window waits for it to open: both move to their next
    time. Written when something moved."""
    listed = isinstance(data.get("entries"), list)
    keep, moved = [], False

    def put(entry: dict, value: str) -> None:
        if listed:
            entry["next"] = value
        else:  # the one virtual entry stands for the top-level keys
            data["next"] = value

    for entry in _due_entries(data, moment):
        due = dt.datetime.fromisoformat(entry["next"])
        limit = sync_plan.gap_of(entry, due) if listed else gap(data["every"], data["hours"])
        if moment - due > limit and not data["catch_up"]:
            put(entry, stamp(sync_plan.next_of(entry, moment)))
            moved = True
        elif entry["window"] is not None and not inside(entry["window"], moment):
            put(entry, stamp(opens(entry["window"], moment)))
            moved = True
        else:
            keep.append(entry)
    if moved:
        if listed:
            data["next"] = _earliest(data["entries"])
        write(project, data)
    return keep


def _pending(found: list) -> bool:
    """Whether any project has something due now (cheap: the files only)."""
    for project, _ in found:
        try:
            if _due(project):
                return True
        except (Exception, SystemExit):
            traceback.print_exc()
    return False


async def _admit(ctx, queue: dict, found: list) -> None:
    """Start the runs that are due and may start (design section 3). The checks and the tasks have no
    await between them, so what was checked still holds when a sync starts."""
    if not _pending(found):
        queue["waiting"].clear()
        return
    try:  # off the loop: it asks the system
        queue["low"] = bool(await asyncio.to_thread(keepsession_run.low_memory))
    except Exception:
        queue["low"] = False
    moment, candidates, waits, old = now(), [], {}, queue["waiting"]
    for project, hub in found:
        try:
            seen = _due(project)
            if seen is None:
                continue
            data, run = seen
            name = project.root.name
            sync, listed = hub.sync, isinstance(data.get("entries"), list)
            if (sync["running"] and sync.get("auto") and sync.get("kind") != "publish"
                    and (not listed or set(run.ids) <= set(sync.get("entries") or ()))):
                continue  # this run is the one that runs now: it is not waiting
            if why := _why_waiting(hub, project):
                waits[name] = (run, why, old.get(name))
                continue
            if not project.load()["sources"]:
                continue
            keep = _release(project, data, moment)
            if not keep:
                continue
            run = sync_plan.merge(keep)
            only, changed, empty = _resolve(project, run)
            if empty:
                _skip(project, run, moment, listed)
                continue
            before = old.get(name) or {}
            candidates.append(sync_queue.Candidate(
                name=name, scheduled_at=stamp(run.scheduled_at), since=before.get("since", stamp(moment)),
                skipped=before.get("skipped", 0), hosts=sync_queue.hosts_of(project, () if changed else only),
                project=project, payload=(hub, run, only, changed, listed)))
        except (Exception, SystemExit):
            traceback.print_exc()
    used, running = sync_queue.running_hosts(ctx), sync_queue.running_auto(ctx)
    started, refused = sync_queue.admit(candidates, sync_queue.cap() - running, used, running, queue["low"])
    for one in started:
        hub, run, only, changed, listed = one.payload
        _start(ctx, one.project, hub, run, only, changed, one.hosts, listed)
    waiting = {}
    for one in candidates:
        if one.name in refused:
            why, skipped = refused[one.name]
            run = one.payload[1]
            waiting[one.name] = {"due": one.scheduled_at, "since": one.since, "skipped": skipped, "why": why,
                                 "note": run.note}
    for name, (run, why, before) in waits.items():
        waiting[name] = {"due": stamp(run.scheduled_at), "since": (before or {}).get("since", stamp(moment)),
                         "skipped": (before or {}).get("skipped", 0), "why": why, "note": run.note}
    queue["waiting"] = waiting


async def tick(ctx) -> None:
    """One pass of the scheduler over the workspace. Reports and backups go first and are never held
    back by syncs; then the due syncs are admitted; then the rest."""
    queue, found = sync_queue.state(ctx), []
    for name in ctx.project_names():
        try:
            _, project, hub = ctx.open_named(name)
            found.append((project, hub))
        except (Exception, SystemExit):  # one broken project must not stop the others
            traceback.print_exc()
    try:  # scheduled reports: each runs as a task of its own
        reports.tick(ctx, found)
    except (Exception, SystemExit):
        traceback.print_exc()
    for project, hub in found:
        try:
            if _quiet(hub, project):
                await backup.auto_pass(ctx, project, hub)
        except (Exception, SystemExit):
            traceback.print_exc()
    try:
        await _admit(ctx, queue, found)
    except (Exception, SystemExit):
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
            if _quiet(hub, project):
                read(project, hub, 1)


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
    """Called when a manual operation needs exclusive access, never for a chat question."""
    await _stop(hub, "yielded")


async def make_way(hub) -> None:
    """Called when a person starts a sync by hand, before its checks: ends an automatic one."""
    await _stop(hub, "replaced")
