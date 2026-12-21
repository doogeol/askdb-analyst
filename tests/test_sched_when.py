"""When a job is due, with made-up clocks (design-agent §4.2)."""
import datetime as dt

import pytest

from askdb import sched_when

T = dt.datetime(2026, 12, 16, 12, 0)  # a Wednesday
DAILY = sched_when.check({"every": "24h", "at": "07:00"})


def test_the_shape_is_normalised_like_autosync():
    assert sched_when.check({"every": "off"})["catch_up"] is True
    assert sched_when.check({"every": "3h", "at": "07:00", "day": 2})["at"] is None
    for bad in ({"every": "daily"}, {"every": "24h"}, {"every": "weekly", "at": "07:00"}, {"every": "custom"},
                {"every": "24h", "at": "7:00"}, {"every": "1h", "window": {"from": "09:00", "to": "09:00"}},
                {"every": "1h", "catch_up": 1}, {"every": "1h", "odd": 1}, "24h"):
        with pytest.raises(ValueError):
            sched_when.check(bad)


def test_missed_slots_run_once_after_start_and_spaced():
    due = T - dt.timedelta(days=4)
    first, late = sched_when.at_start(DAILY, due, T, 0)
    second, _ = sched_when.at_start(DAILY, due, T, 1)
    assert late and first == T + dt.timedelta(minutes=2) and second - first == dt.timedelta(seconds=15)
    skipped, late = sched_when.at_start({**DAILY, "catch_up": False}, due, T, 0)
    assert not late and skipped == dt.datetime(2026, 12, 17, 7, 0)
    ahead = T + dt.timedelta(hours=1)
    assert sched_when.at_start(DAILY, ahead, T, 0) == (ahead, False)


def test_decide():
    assert sched_when.decide(DAILY, None, T, False) == ("wait", dt.datetime(2026, 12, 17, 7, 0))
    assert sched_when.decide(DAILY, T + dt.timedelta(1), T, False)[0] == "wait"
    assert sched_when.decide(DAILY, T - dt.timedelta(minutes=1), T, False)[0] == "run"
    off = sched_when.check({"every": "off"})
    assert sched_when.decide(off, T - dt.timedelta(1), T, False) == ("wait", None)
    no_catch = {**DAILY, "catch_up": False}
    assert sched_when.decide(no_catch, T - dt.timedelta(days=3), T, False)[0] == "wait"
    window = sched_when.check({"every": "1h", "window": {"from": "14:00", "to": "18:00"}})
    assert sched_when.decide(window, T - dt.timedelta(minutes=5), T, False) == ("wait", T.replace(hour=14))


def test_the_line():
    last = T.replace(hour=7, minute=2)
    assert sched_when.line(DAILY, last, "성공", dt.datetime(2026, 12, 17, 7, 0), T) == (
        "매일 07:00 · 마지막 07:02 성공 · 다음 내일 07:00")
    weekly = sched_when.check({"every": "weekly", "at": "09:00", "day": 0})
    assert sched_when.line(weekly, None, "", dt.datetime(2026, 12, 21, 9, 0), T) == "매주 월요일 09:00 · 다음 12-21 09:00"
    assert sched_when.line(sched_when.check({"every": "off"}), None, "", None, T, "꺼짐") == "직접 실행만 · 꺼짐"
    assert sched_when.words(sched_when.check({"every": "custom", "hours": 5})) == "5시간마다"


def test_utc_boundary_and_short_sleep(monkeypatch):
    import time

    if not hasattr(time, "tzset"):
        pytest.skip("system does not support changing the local zone")
    try:
        with monkeypatch.context() as zone:
            zone.setenv("TZ", "Asia/Seoul")
            time.tzset()
            before = sched_when.parse("2026-12-16T14:59:59+00:00")
            after = sched_when.next_due(sched_when.check({"every": "24h", "at": "00:00"}), before)
            assert sched_when.aware(sched_when.stamp(after)) == "2026-12-17T00:00:00+09:00"
    finally:
        time.tzset()
    missed = T - dt.timedelta(minutes=15)
    assert sched_when.decide({**DAILY, "catch_up": False}, missed, T, False)[0] == "wait"
    assert sched_when.decide(DAILY, missed, T, False)[0] == "run"
    window = sched_when.check({"every": "1h", "window": {"from": "22:00", "to": "08:00"}})
    assert sched_when.at_start(window, missed, T, 0) == (T.replace(hour=22), True)
