"""When a scheduled job (예약 작업) is due (design-agent §4.2), in the grammar of the automatic sync.

`autosync` has the pure parts (`next_run`, `inside`, `gap`) and the rules of the shape; this module adds
what a job needs around them: the check of a `when`, the next time of a job, what to do with a time that
passed while askdb was off, and the one line the list shows. Times are naive local times, like autosync's.
"""
from __future__ import annotations

import datetime as dt

from . import autosync

KEYS = ("every", "at", "day", "hours", "window", "catch_up")
DAYS = "월화수목금토일"
CATCH_UP_AFTER = dt.timedelta(minutes=2)  # the first catch-up after start
CATCH_UP_APART = dt.timedelta(seconds=15)  # and the next one of another job
NEVER = "직접 실행만"


def now() -> dt.datetime:
    """Local time; the tests replace it."""
    return dt.datetime.now()


def stamp(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


def parse(text) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is None else moment.astimezone().replace(tzinfo=None)


def aware(text) -> str | None:
    """A stored time with its offset, as the screen is given times."""
    moment = parse(text)
    return None if moment is None else moment.astimezone().isoformat(timespec="seconds")


def check(value) -> dict:
    """The `when` of a job, complete and normalised as `autosync.change` would save it; ValueError in Korean."""
    if not isinstance(value, dict) or set(value) - set(KEYS):
        raise ValueError("when: 언제 실행할지 형식이 잘못되었습니다.")
    every, at, day = value.get("every", "off"), value.get("at"), value.get("day")
    hours, window, catch_up = value.get("hours"), value.get("window"), value.get("catch_up", True)
    if not (isinstance(every, str) and every in autosync.EVERY):
        raise ValueError(f"when.every: {autosync.EVERY_WORDS} 중 하나여야 합니다.")
    if at is not None and not autosync._time(at):
        raise ValueError("when.at: HH:MM 형식의 시각이어야 합니다.")
    if every in autosync.FIXED and at is None:
        raise ValueError("실행할 시각을 고르세요.")
    if day is not None and not autosync._int(day, 0, 6):
        raise ValueError("when.day: 0(월요일)부터 6(일요일) 사이의 정수여야 합니다.")
    if every == "weekly" and day is None:
        raise ValueError("실행할 요일을 고르세요.")
    if hours is not None and not autosync._int(hours, 1, autosync.MAX_HOURS):
        raise ValueError(f"when.hours: 1부터 {autosync.MAX_HOURS} 사이의 정수여야 합니다.")
    if every == "custom" and hours is None:
        raise ValueError(f"몇 시간마다 실행할지 1부터 {autosync.MAX_HOURS} 사이의 수로 입력하세요.")
    if not autosync._window(window):
        raise ValueError("when.window: 시작과 끝이 서로 다른 HH:MM 시각 두 개여야 합니다.")
    if not isinstance(catch_up, bool):
        raise ValueError("when.catch_up: true 또는 false 여야 합니다.")
    interval = every in autosync.INTERVALS or every == "custom"
    return {"every": every, "at": at if every in autosync.FIXED else None, "day": day if every == "weekly" else None,
            "hours": hours if every == "custom" else None, "window": window if interval else None, "catch_up": catch_up}


def next_due(when: dict, moment: dt.datetime) -> dt.datetime | None:
    found = autosync.next_run(when["every"], when["at"], moment, day=when["day"], hours=when["hours"],
                              window=when["window"])
    return None if found is None else dt.datetime.fromisoformat(found)


def overdue_long(when: dict, due: dt.datetime, moment: dt.datetime) -> bool:
    """Allow normal polling jitter (30 seconds) but notice a same-day sleep across a fixed slot."""
    return when["every"] != "off" and moment - due > dt.timedelta(seconds=90)


def at_start(when: dict, due: dt.datetime | None, started: dt.datetime, number: int,
             *, interrupted: bool = False) -> tuple[dt.datetime | None, bool]:
    """What the next time of a job becomes when the program starts: (next_due, catching up).
    `number`: how many catch-ups come before this one (they are spaced apart)."""
    if due is None or when["every"] == "off" or due >= started:
        return due, False
    # A launch during the normal polling tolerance is still on time.
    if not interrupted and not overdue_long(when, due, started):
        return due, False
    if not interrupted and not when["catch_up"]:
        return next_due(when, started), False
    moment = started + CATCH_UP_AFTER + CATCH_UP_APART * number
    return autosync.opens(when["window"], moment) if when["window"] else moment, True


def decide(when: dict, due: dt.datetime | None, moment: dt.datetime, catching: bool) -> tuple[str, dt.datetime | None]:
    """("run" | "wait", next_due) for one pass of the clock over a job that is on and not paused."""
    if when["every"] == "off":
        return "wait", None
    if due is None:
        return "wait", next_due(when, moment)
    if due > moment:
        return "wait", due
    if not catching and not when["catch_up"] and overdue_long(when, due, moment):
        return "wait", next_due(when, moment)  # let go: the next slot is the next run
    if not autosync.inside(when["window"], moment):
        return "wait", autosync.opens(when["window"], moment)
    return "run", due


def words(when: dict) -> str:
    """"매일 07:00", "3시간마다 · 09:00–18:00", "직접 실행만": what the schedule is (as the sync screen says it)."""
    every, at = when["every"], when["at"] or ""
    if every == "off":
        return NEVER
    base = (f"{when['hours']}시간마다" if every == "custom" else f"매주 {DAYS[when['day']]}요일 {at}" if every == "weekly"
            else f"평일 매일 {at}" if every == "weekdays" else f"매일 {at}" if every == "24h"
            else f"{autosync.INTERVALS[every]}시간마다")
    window = when["window"]
    return base.strip() + (f" · {window['from']}–{window['to']}" if window else "")


def day_time(moment: dt.datetime, today: dt.datetime, ahead: bool) -> str:
    days = (moment.date() - today.date()).days
    clock = moment.strftime("%H:%M")
    if days == 0:
        return clock
    if ahead and days == 1:
        return f"내일 {clock}"
    return f"{moment.strftime('%m-%d')} {clock}"


def line(when: dict, last: dt.datetime | None, word: str, due: dt.datetime | None, moment: dt.datetime,
         note: str = "") -> str:
    """"매일 07:00 · 마지막 07:02 성공 · 다음 내일 07:00". `note` replaces the next time ("꺼짐", "멈춰 있습니다")."""
    parts = [words(when)]
    if last is not None:
        parts.append(f"마지막 {day_time(last, moment, False)} {word}".rstrip())
    if note:
        parts.append(note)
    elif due is not None:
        parts.append(f"다음 {day_time(due, moment, True)}" if due > moment else "곧 시작")
    return " · ".join(parts)
