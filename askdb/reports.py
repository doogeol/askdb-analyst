"""예약 보고서 (design-ask-dashboard §B7): the dashboard's cards run again at a set time and written
as files. No AI is called: every number of a report is from its SQL, run at that time.

`boards/reports.json` holds what the person set up, `local/reports.json` when each is next due and
what was made, `artifacts/reports/<id>/<stamp>/` the files. Reports are made only while askdb runs:
of the times missed meanwhile, the latest one is made, once.

The files that keep state are read and written on the event loop with no await in between; only
`build` runs in a worker thread.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import secrets
import shutil
import traceback
from pathlib import Path

from . import statlog
from . import boardfiles, boards, chats, dashboard, osdep, projname
from .boards import BoardError
from .config import Project

FILE, VERSION = "reports.json", 1
MAX_REPORTS, HISTORY = 10, 30
LATE = dt.timedelta(minutes=5)
AT = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
REPORT_ID = re.compile(r"r[0-9a-f]{10}")
STAMP = re.compile(r"[0-9]{8}-[0-9]{6}(-[0-9]{1,3})?")
FORMATS = ("html", "xlsx", "pptx")
FILES = {f"report.{kind}": kind for kind in FORMATS}
PERIOD = {"daily": dt.timedelta(days=1), "weekly": dt.timedelta(days=7)}


def now() -> dt.datetime:
    """Local time; the tests replace it."""
    return dt.datetime.now()


def _iso(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


# --- the schedule -------------------------------------------------------------------------------

def next_due(item: dict, after: dt.datetime) -> dt.datetime:
    """The first scheduled time later than `after`."""
    hour, minute = map(int, item["at"].split(":"))
    found = after.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if item["every"] == "weekly":
        found += dt.timedelta(days=(item["weekday"] - found.weekday()) % 7)
    return found if found > after else found + PERIOD[item["every"]]


def last_due(item: dict, moment: dt.datetime) -> dt.datetime:
    """The latest scheduled time at or before `moment`."""
    return next_due(item, moment) - PERIOD[item["every"]]


# --- what was set up ----------------------------------------------------------------------------

def _good(item) -> bool:
    return (isinstance(item, dict) and isinstance(item.get("id"), str) and REPORT_ID.fullmatch(item["id"]) is not None
            and isinstance(item.get("title"), str) and item.get("every") in PERIOD
            and isinstance(item.get("at"), str) and AT.fullmatch(item["at"]) is not None
            and (item["every"] == "daily" or item.get("weekday") in range(7))
            and (item.get("cards") == "all" or isinstance(item.get("cards"), list))
            and isinstance(item.get("formats"), list) and all(f in FORMATS for f in item["formats"])
            and isinstance(item.get("paused"), bool))


def load(project: Project) -> list[dict]:
    try:
        data = json.loads((boards.folder(project) / FILE).read_text(encoding="utf-8"))
        items = data["items"]
        assert data["version"] == VERSION and isinstance(items, list) and all(map(_good, items))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RecursionError):
        raise BoardError("예약 보고서 파일(boards/reports.json)을 읽을 수 없습니다.", 409, "damaged") from None
    return items


def _store(project: Project, items: list[dict]) -> None:
    chats._write_json(boards.folder(project, make=True) / FILE, {"version": VERSION, "items": items})


def find(project: Project, rid: str) -> dict:
    item = next((i for i in load(project) if i["id"] == rid), None)
    if item is None:
        raise BoardError("보고서를 찾을 수 없습니다.", 404, "not_found")
    return item


def _cards(project: Project, ident) -> list[dict]:
    """The query cards a report runs: those of its dashboard, or of the old single board."""
    if isinstance(ident, str):
        from . import dash_fs  # it builds on this module's neighbours
        try:
            return dash_fs.cards_of(project, ident)
        except Exception:  # the dashboard is gone: nothing to run
            return []
    return dashboard.load_cards(project)


def _checked(project: Project, data: dict) -> dict:
    title = dashboard.title_of(data.get("title"))
    if not title:
        raise BoardError("보고서 이름을 적어 주세요.")
    every, at, weekday = data.get("every"), data.get("at"), data.get("weekday")
    if every not in ("daily", "weekly"):
        raise BoardError("주기는 매일 또는 매주입니다.")
    if not (isinstance(at, str) and AT.fullmatch(at)):
        raise BoardError("시각은 HH:MM 형식입니다.")
    if every == "weekly" and not (type(weekday) is int and 0 <= weekday <= 6):
        raise BoardError("요일을 고르세요.")
    cards = data.get("cards", "all")
    if cards != "all":
        held = {c["id"] for c in _cards(project, data.get("dashboard"))}
        if not (isinstance(cards, list) and cards and all(isinstance(c, str) and c in held for c in cards)):
            raise BoardError("보고서에 담을 카드를 하나 이상 고르세요.")
    formats = data.get("formats")
    if not (isinstance(formats, list) and formats and all(f in FORMATS for f in formats)):
        raise BoardError("형식을 하나 이상 고르세요.")
    paused = data.get("paused", False)
    if not isinstance(paused, bool):
        raise BoardError("일시 중지 값이 올바르지 않습니다.")
    made = {"title": title, "every": every, "weekday": weekday if every == "weekly" else None, "at": at,
            "cards": cards, "formats": [f for f in FORMATS if f in formats], "paused": paused}
    if data.get("dashboard") is not None:
        from . import dash_fs
        try:
            assert isinstance(data["dashboard"], str)
            dash_fs.find(project, data["dashboard"])
        except Exception:
            raise BoardError("대시보드를 고르세요.", 404, "not_found") from None
        made["dashboard"] = data["dashboard"]
    return made


def add(project: Project, data: dict) -> dict:
    items = load(project)
    if len(items) >= MAX_REPORTS:
        raise BoardError(f"예약 보고서는 {MAX_REPORTS}개까지입니다.", 409, "full")
    item = {"id": f"r{secrets.token_hex(5)}", **_checked(project, data)}
    _store(project, [*items, item])
    state = read_state(project)
    state[item["id"]] = {"next": _iso(next_due(item, now())), "unseen": 0, "history": []}
    write_state(project, state)
    return item


def change(project: Project, rid: str, data: dict) -> dict:
    items = load(project)
    old = find(project, rid)
    # A card picked earlier may have been removed since: the pick is checked only when it is changed.
    item = {"id": rid, **_checked(project, {**old, **data, "cards": data.get("cards", "all")})}
    if "cards" not in data:
        item["cards"] = old["cards"]
    _store(project, [item if i["id"] == rid else i for i in items])
    # A new time, or resumed: counted from now, so nothing of before is made up for.
    if any(item[k] != old[k] for k in ("every", "weekday", "at")) or old["paused"] and not item["paused"]:
        state = read_state(project)
        _state_of(state, item)["next"] = _iso(next_due(item, now()))
        write_state(project, state)
    return item


def remove(project: Project, rid: str) -> None:
    find(project, rid)
    _store(project, [i for i in load(project) if i["id"] != rid])
    state = read_state(project)
    state.pop(rid, None)
    write_state(project, state)
    shutil.rmtree(folder_of(project, rid), ignore_errors=True)


# --- what happened ------------------------------------------------------------------------------

def read_state(project: Project) -> dict:
    """{id: {next, unseen, history}}. What cannot be read counts as nothing yet."""
    try:
        data = json.loads((project.local / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def write_state(project: Project, state: dict) -> None:
    project.local.mkdir(parents=True, exist_ok=True)
    chats._write_json(project.local / FILE, state)


def _state_of(state: dict, item: dict) -> dict:
    found = state.setdefault(item["id"], {})
    if not isinstance(found.get("unseen"), int):
        found["unseen"] = 0
    if not isinstance(found.get("history"), list):
        found["history"] = []
    found["history"] = [run for run in found["history"] if isinstance(run, dict)]
    moment = now()
    try:
        held = dt.datetime.fromisoformat(found["next"])
        # A time with a zone cannot be compared; one more than a period ahead is of a clock that was
        # set wrong and put right since: kept, the report would not come until then.
        good = held.tzinfo is None and held - moment <= PERIOD[item["every"]]
    except (KeyError, TypeError, ValueError):
        good = False
    if not good:
        found["next"] = _iso(next_due(item, moment))
    return found


def show(project: Project) -> list[dict]:
    state = read_state(project)
    out = []
    for item in load(project):
        found = _state_of(state, item)
        out.append({**item, "next": None if item["paused"] else found["next"], "unseen": found["unseen"],
                    "history": [{**run, "report": item["id"]} for run in reversed(found["history"])]})
    return out


def seen(project: Project, rid: str) -> None:
    item = find(project, rid)
    state = read_state(project)
    if _state_of(state, item)["unseen"]:
        state[rid]["unseen"] = 0
        write_state(project, state)


def summary(project: Project) -> dict:
    """Keys added to the project's line in `/api/status`: how many reports were made and not looked
    at, and the latest of them (its title only: no number is in a notice)."""
    try:
        if not (boards.folder(project) / FILE).is_file():
            return {}
        state = read_state(project)
        unseen, latest = 0, None
        for item in load(project):
            found = _state_of(state, item)
            unseen += found["unseen"]
            if found["unseen"] and found["history"]:
                run = found["history"][-1]
                if latest is None or str(run.get("at")) > latest["at"]:
                    latest = {"id": f"{item['id']}/{run.get('stamp')}", "at": str(run.get("at")),
                              "title": item["title"], "result": run.get("result")}
        return {"reports": {"unseen": unseen, "last": latest}}
    except Exception:  # the status of the whole workspace must not depend on one folder
        traceback.print_exc()
        return {}


# --- making one ---------------------------------------------------------------------------------

def folder_of(project: Project, rid: str) -> Path:
    if not REPORT_ID.fullmatch(rid):
        raise BoardError("보고서를 찾을 수 없습니다.", 404, "not_found")
    return project.artifacts / "reports" / rid


def file_path(project: Project, rid: str, stamp: str, name: str) -> Path:
    """A file of a run that the history holds; nothing else is served."""
    item = find(project, rid)
    runs = _state_of(read_state(project), item)["history"]
    if (name in FILES and STAMP.fullmatch(stamp)
            and any(r.get("stamp") == stamp and name in (r.get("files") or []) for r in runs)):
        path = folder_of(project, rid) / stamp / name
        if path.is_file() and not path.is_symlink():
            return path
    raise BoardError("파일을 찾을 수 없습니다.", 404, "not_found")


def _write(path: Path, content: bytes) -> None:
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    osdep.make_private(handle)
    with os.fdopen(handle, "wb") as file:
        file.write(content)


def _new_folder(project: Project, rid: str, moment: dt.datetime) -> Path:
    base = folder_of(project, rid)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f"{moment:%Y%m%d-%H%M%S}"
    for number in range(1, 1000):
        path = base / (name if number == 1 else f"{name}-{number}")
        try:
            path.mkdir(mode=0o700)
            return path
        except FileExistsError:
            pass
    raise FileExistsError(name)


def build(project: Project, item: dict, due: dt.datetime | None) -> dict:
    """Run the cards and write the files; the run as the history keeps it. `due` is the scheduled
    time, None for "지금 만들기". Blocking."""
    moment = now()
    late = due is not None and moment - due > LATE
    run = {"stamp": f"{moment:%Y%m%d-%H%M%S}", "due": due and _iso(due), "at": _iso(moment), "late": late,
           "result": "failed", "reason": "", "synced_at": None, "files": []}
    path = None
    try:
        cards = _cards(project, item.get("dashboard"))
        if item["cards"] != "all":
            cards = [c for c in cards if c["id"] in item["cards"]]
        if not cards:
            run["reason"] = "보고서에 담을 카드가 없습니다."
            return run
        if not project.warehouse.is_file():
            run["reason"] = "웨어하우스가 없습니다. 자료를 동기화하세요."
            return run
        shown = boardfiles.computed(project, cards)
        failed = sum(card["state"] != "ok" for card in shown)
        if failed == len(shown):
            run["reason"] = "어느 카드도 계산하지 못했습니다."
            return run
        at = run["synced_at"] = boardfiles.data_time(shown)
        notes = []
        if late:
            notes.append(f"예정 {boardfiles.time_text(_iso(due))}, 실제 {boardfiles.time_text(_iso(moment))}")
        if at and moment - dt.datetime.fromisoformat(at) > PERIOD[item["every"]]:
            notes.append(f"자료가 {(moment - dt.datetime.fromisoformat(at)).days}일 전 것입니다")
        path = _new_folder(project, item["id"], moment)
        run["stamp"] = path.name
        for kind in item["formats"]:
            if kind == "html":
                content = boardfiles.to_html(shown, item["title"], notes).encode("utf-8", "replace")
            elif kind == "xlsx":
                content = boardfiles.to_xlsx(shown, item["title"], notes)
            else:
                content = boardfiles.to_pptx(shown, item["title"], projname.title_of(project.root), notes)
            _write(path / f"report.{kind}", content)
            run["files"].append(f"report.{kind}")
        run["result"] = "partial" if failed else "ok"
        run["reason"] = f"카드 {failed}개를 계산하지 못했습니다." if failed else ""
    except BoardError as exc:
        run["reason"] = exc.message
    except Exception as exc:  # the disk, a library: recorded, and the schedule goes on
        traceback.print_exc()
        run["reason"] = f"파일을 만들지 못했습니다 ({type(exc).__name__})."
        run["files"] = []
        if path is not None:
            shutil.rmtree(path, ignore_errors=True)
    return run


def record(project: Project, rid: str, run: dict) -> None:
    """One finished run into the history; a scheduled one is counted as not looked at."""
    item = next((i for i in load(project) if i["id"] == rid), None)
    if item is None:  # removed while it was made
        shutil.rmtree(folder_of(project, rid), ignore_errors=True)
        return
    state = read_state(project)
    found = _state_of(state, item)
    history = [*found["history"], run]
    for old in history[:-HISTORY]:
        if isinstance(old, dict) and STAMP.fullmatch(str(old.get("stamp"))) and old.get("files"):
            shutil.rmtree(folder_of(project, rid) / old["stamp"], ignore_errors=True)
    found["history"] = history[-HISTORY:]
    statlog.report(project, run)
    if run["due"]:
        found["unseen"] = min(found["unseen"] + 1, HISTORY)
        found["next"] = _iso(next_due(item, max(now(), dt.datetime.fromisoformat(run["due"]))))
    write_state(project, state)


def running(hub) -> set:
    """The reports of a project being made now."""
    if not hasattr(hub, "reporting"):
        hub.reporting, hub.report_tasks, hub.report_lock = set(), set(), asyncio.Lock()
    return hub.reporting


def blocked(hub) -> bool:
    """The warehouse is about to be replaced: a report waits."""
    return bool(hub.sync.get("running") or hub.backup.get("running"))


async def make(ctx, project: Project, hub, item: dict, due: dt.datetime | None) -> dict:
    """Make one report and record it. The caller has put its id into `running(hub)`."""
    try:
        async with hub.report_lock:  # one at a time for a project
            run = await ctx.blocking(build, project, item, due)
        record(project, item["id"], run)
        return run
    finally:
        hub.reporting.discard(item["id"])


def _done(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        traceback.print_exception(task.exception())


def tick(ctx, found: list) -> None:
    """Start what is due. Each report runs as its own task: the scheduler does not wait for it."""
    moment = now()
    for project, hub in found:
        try:
            if not (boards.folder(project) / FILE).is_file() or blocked(hub):
                continue
            state = read_state(project)
            for item in load(project):
                if item["paused"]:
                    continue
                held = (state.get(item["id"]) or {}).get("next")
                entry = _state_of(state, item)
                if entry["next"] != held:  # no state (a restored project) or a damaged one: from now on
                    write_state(project, state)
                if dt.datetime.fromisoformat(entry["next"]) > moment or item["id"] in running(hub):
                    continue
                # The next time is set before the report is made: if recording it fails, or the
                # task dies, the report is not made again at every tick.
                due = last_due(item, moment)
                entry["next"] = _iso(next_due(item, moment))
                write_state(project, state)
                hub.reporting.add(item["id"])
                task = asyncio.create_task(make(ctx, project, hub, item, due))
                hub.report_tasks.add(task)
                task.add_done_callback(hub.report_tasks.discard)
                task.add_done_callback(_done)
        except (Exception, SystemExit):  # one broken project must not stop the others
            traceback.print_exc()
