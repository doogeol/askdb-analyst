"""Automatic sync, the schedule itself (design autosync v2, section 2 and 3): the entries of a project,
what each one checks, when it comes due next, and how entries due together become ONE run.

Pure: no file, no clock of its own (`moment` is always given), no event loop. `autosync` reads and
writes the file; `sync_queue` decides which runs start.

All times are naive local wall-clock times, as in `autosync`: a date is stepped by calendar date and
never by "+24 hours", so a change of summer time moves nothing.
"""
from __future__ import annotations

import datetime as dt
import re
import secrets
from dataclasses import dataclass

AT = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_WORDS = ("월", "화", "수", "목", "금", "토", "일")
WEEKDAYS = frozenset(DAYS[:5])
HOURS_ALIAS = (1, 2, 3, 4, 6, 8, 12)  # the `every` of an older app that names these ("3h")
MAX_HOURS, MAX_ENTRIES, MAX_SCOPE = 168, 24, 200
ID = re.compile(r"e[0-9a-f]{8}")
LEGACY_ID = "e00000000"  # the one virtual entry of a file written before entries existed
KEYS = ("id", "on", "kind", "days", "at", "hours", "window", "scope", "mode", "next")
MERGED = "예약 {n}건을 합쳐 실행"


def clock(at: str) -> tuple[int, int]:
    hour, minute = map(int, at.split(":"))
    return hour, minute


def time_ok(value) -> bool:
    return isinstance(value, str) and AT.fullmatch(value) is not None


def window_ok(value) -> bool:
    return value is None or (isinstance(value, dict) and set(value) == {"from", "to"}
                             and time_ok(value["from"]) and time_ok(value["to"]) and value["from"] != value["to"])


def local_time(value) -> bool:
    try:
        return dt.datetime.fromisoformat(value).tzinfo is None
    except (TypeError, ValueError):
        return False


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
    hour, minute = clock(window["from"])
    found = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return found if found > moment else found + dt.timedelta(days=1)


# --- entries --------------------------------------------------------------------------------------

def new_id() -> str:
    return "e" + secrets.token_hex(4)


def _int(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _names(value, label: str) -> list[str]:
    if value is None:
        return []
    if not (isinstance(value, list) and all(isinstance(item, str) and item and len(item) <= 200 for item in value)):
        raise ValueError(f"scope.{label}: 이름의 목록이어야 합니다.")
    return list(dict.fromkeys(value))


def check_scope(scope):
    """`"all"`, `"changed"`, or `{"sources": [...], "categories": [...]}` with at least one item."""
    if scope in ("all", "changed"):
        return scope
    if not (isinstance(scope, dict) and set(scope) <= {"sources", "categories"}):
        raise ValueError("scope: 전체, 바뀐 것만, 또는 고른 자료여야 합니다.")
    found = {"sources": _names(scope.get("sources"), "sources"), "categories": _names(scope.get("categories"), "categories")}
    count = len(found["sources"]) + len(found["categories"])
    if count == 0:
        raise ValueError("동기화할 자료를 하나 이상 고르세요.")
    if count > MAX_SCOPE:
        raise ValueError(f"고를 수 있는 자료는 {MAX_SCOPE}개까지입니다.")
    return found


def check_entry(raw) -> dict:
    """One entry in its saved shape; ValueError in Korean says what is wrong. A missing `id` is made."""
    if not isinstance(raw, dict):
        raise ValueError("예약은 항목이어야 합니다.")
    entry_id = raw.get("id") or new_id()
    if not (isinstance(entry_id, str) and ID.fullmatch(entry_id)):
        raise ValueError("id: 'e'와 영소문자·숫자 8자여야 합니다.")
    on = raw.get("on", True)
    if not isinstance(on, bool):
        raise ValueError("on: true 또는 false 여야 합니다.")
    kind = raw.get("kind")
    days = at = hours = window = None
    if kind == "at":
        days = raw.get("days")
        if not (isinstance(days, list) and days and len(set(days)) == len(days) and all(d in DAYS for d in days)):
            raise ValueError("요일을 하나 이상 고르세요. (mon, tue, wed, thu, fri, sat, sun)")
        days = [d for d in DAYS if d in days]
        at = raw.get("at")
        if not time_ok(at):
            raise ValueError("at: HH:MM 형식의 시각이어야 합니다.")
    elif kind == "every":
        hours = raw.get("hours")
        if not _int(hours, 1, MAX_HOURS):
            raise ValueError(f"몇 시간마다 동기화할지 1부터 {MAX_HOURS} 사이의 수로 입력하세요.")
        window = raw.get("window")
        if not window_ok(window):
            raise ValueError("window: 시작과 끝이 서로 다른 HH:MM 시각 두 개여야 합니다.")
    else:
        raise ValueError("kind: at(정해진 시각) 또는 every(시간 간격)여야 합니다.")
    mode = raw.get("mode", "normal")
    if mode not in ("normal", "full"):
        raise ValueError("mode: normal 또는 full 이어야 합니다.")
    nxt = raw.get("next")
    if nxt is not None and not local_time(nxt):
        raise ValueError("next: 시간대 없는 ISO 시각이어야 합니다.")
    return {"id": entry_id, "on": on, "kind": kind, "days": days, "at": at, "hours": hours, "window": window,
            "scope": check_scope(raw.get("scope", "all")), "mode": mode, "next": nxt}


def check_entries(raw) -> list[dict]:
    """A whole list: at most 24; identical entries are fine, a repeated `id` gets a new one."""
    if not isinstance(raw, list):
        raise ValueError("entries: 예약의 목록이어야 합니다.")
    if len(raw) > MAX_ENTRIES:
        raise ValueError(f"예약은 {MAX_ENTRIES}개까지 만들 수 있습니다.")
    found, seen = [], set()
    for item in raw:
        entry = check_entry(item)
        while entry["id"] in seen:
            entry["id"] = new_id()
        seen.add(entry["id"])
        found.append(entry)
    return found


def virtual(data: dict) -> list[dict]:
    """The one entry an older file stands for (no `entries` key): it is never written back by itself."""
    every = data.get("every", "off")
    if every == "off":
        return []
    base = {"id": LEGACY_ID, "on": True, "scope": "all", "mode": "normal", "next": data.get("next"), "legacy": True}
    if every in ("24h", "weekdays", "weekly"):
        days = (list(DAYS) if every == "24h" else list(DAYS[:5]) if every == "weekdays"
                else [DAYS[data["day"] if data.get("day") is not None else 0]])
        return [{**base, "kind": "at", "days": days, "at": data["at"], "hours": None, "window": None}]
    hours = data["hours"] if every == "custom" else int(every[:-1])
    return [{**base, "kind": "every", "days": None, "at": None, "hours": hours, "window": data.get("window")}]


def entries_of(data: dict) -> list[dict]:
    """The entries of a settings dict: its own, or the virtual one an older schedule stands for."""
    found = data.get("entries")
    return found if isinstance(found, list) else virtual(data)


def mirror(entries: list[dict]) -> dict:
    """The top-level keys an older app reads, from the first entry that is on: it runs a subset of
    the days at worst, never more than was asked."""
    first = next((entry for entry in entries if entry["on"]), None)
    off = {"every": "off", "at": None, "day": None, "hours": None, "window": None}
    if first is None:
        return off
    if first["kind"] == "at":
        days = set(first["days"])
        if len(days) == 7:
            return {**off, "every": "24h", "at": first["at"]}
        if days == WEEKDAYS:
            return {**off, "every": "weekdays", "at": first["at"]}
        return {**off, "every": "weekly", "at": first["at"], "day": min(DAYS.index(d) for d in days)}
    hours = first["hours"]
    if hours in HOURS_ALIAS:
        return {**off, "every": f"{hours}h", "window": first["window"]}
    return {**off, "every": "custom", "hours": hours, "window": first["window"]}


# --- when ---------------------------------------------------------------------------------------------

def next_of(entry: dict, moment: dt.datetime) -> dt.datetime:
    """When an entry next comes due after `moment`. `at`: the first date after `moment` whose weekday
    is wanted, at that clock time. `every`: `hours` later, moved to the time the window opens."""
    if entry["kind"] == "every":
        found = moment + dt.timedelta(hours=entry["hours"])
        return found if entry["window"] is None else opens(entry["window"], found)
    hour, minute = clock(entry["at"])
    today = moment.date()
    for step in range(8):
        day = today + dt.timedelta(days=step)
        if DAYS[day.weekday()] in entry["days"]:
            found = dt.datetime(day.year, day.month, day.day, hour, minute)
            if found > moment:
                return found
    raise ValueError("no day")  # unreachable: `days` is never empty


def gap_of(entry: dict, moment: dt.datetime) -> dt.timedelta:
    """The time from `moment` to the run after it: how late a run may be before `catch_up` off lets it go."""
    return next_of(entry, moment) - moment


@dataclass(frozen=True)
class Run:
    """Entries that came due together, as the one sync they become."""
    scheduled_at: dt.datetime
    ids: tuple
    scope: object  # "all", or {"sources": [...], "categories": [...], "changed": bool}
    mode: str
    note: str | None


def merged_scope(scopes: list):
    """`all` wins; otherwise the union of the sources and categories, and whether any entry said "changed"."""
    if any(scope == "all" for scope in scopes):
        return "all"
    sources, categories = set(), set()
    for scope in scopes:
        if isinstance(scope, dict):
            sources.update(scope["sources"])
            categories.update(scope["categories"])
    return {"sources": sorted(sources), "categories": sorted(categories), "changed": "changed" in scopes}


def merge(entries: list[dict]) -> Run:
    """ONE run for `entries` (not empty): the earliest `next`, the widest scope, `full` if any is full."""
    return Run(scheduled_at=min(dt.datetime.fromisoformat(entry["next"]) for entry in entries),
               ids=tuple(entry["id"] for entry in entries), scope=merged_scope([entry["scope"] for entry in entries]),
               mode="full" if any(entry["mode"] == "full" for entry in entries) else "normal",
               note=MERGED.format(n=len(entries)) if len(entries) > 1 else None)


def due(data: dict, moment: dt.datetime) -> Run | None:
    """The run that is due at `moment`, or None: every entry that is on and whose `next` has come."""
    hit = [entry for entry in entries_of(data)
           if entry["on"] and entry["next"] and dt.datetime.fromisoformat(entry["next"]) <= moment]
    return merge(hit) if hit else None


def upcoming(data: dict, moment: dt.datetime, count: int = 5) -> list[dict]:
    """The next `count` runs as `{"at", "entries", "merged"}`; entries due in one minute are one run."""
    pending = {}
    for entry in entries_of(data):
        if entry["on"]:
            pending[entry["id"]] = (entry, dt.datetime.fromisoformat(entry["next"]) if entry["next"] else next_of(entry, moment))
    found = []
    while pending and len(found) < count:
        first = min(when for _, when in pending.values())
        minute = first.replace(second=0, microsecond=0)
        group = [key for key, (_, when) in pending.items() if when.replace(second=0, microsecond=0) == minute]
        found.append({"at": first.isoformat(timespec="seconds"), "entries": group, "merged": len(group)})
        for key in group:
            entry, when = pending[key]
            pending[key] = (entry, next_of(entry, max(when, moment)))
    return found


def words(entries: list[dict]) -> str:
    """A short line for the 작업 panel: the first entry that is on, and how many more: `매일 09:00 외 2건`."""
    active = [entry for entry in entries if entry["on"]]
    if not active:
        return "꺼짐"
    first = active[0]
    if first["kind"] == "at":
        days = set(first["days"])
        if len(days) == 7:
            label = "매일"
        elif days == WEEKDAYS:
            label = "평일"
        elif days == {"sat", "sun"}:
            label = "주말"
        else:
            label = "·".join(DAY_WORDS[DAYS.index(d)] for d in DAYS if d in days)
            label += "요일" if len(days) == 1 else ""
        line = f"{label} {first['at']}"
    else:
        line = f"{first['hours']}시간마다"
        if first["window"]:
            line += f" ({first['window']['from']}~{first['window']['to']})"
    return line + (f" 외 {len(active) - 1}건" if len(active) > 1 else "")
