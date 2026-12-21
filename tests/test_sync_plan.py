"""Automatic sync v2, the schedule itself (askdb/sync_plan.py): entries and their checks, what an older
file stands for, the mirror an older app reads, next times by calendar date, and merging."""
import datetime as dt

import pytest

from askdb import sync_plan as plan

ALL = list(plan.DAYS)


def at(clock="09:00", days=None, **extra):
    return {"kind": "at", "days": days or ALL, "at": clock, **extra}


def every(hours, window=None, **extra):
    return {"kind": "every", "hours": hours, "window": window, **extra}


def entry(raw):
    return plan.check_entry(raw)


def when(text):
    return dt.datetime.fromisoformat(text)


def nxt(raw, moment):
    return plan.next_of(entry(raw), when(moment)).isoformat(timespec="seconds")


# --- checks -----------------------------------------------------------------------------------------

def test_an_entry_is_checked_and_completed():
    found = entry(at("09:00", ["wed", "mon"]))
    assert found["days"] == ["mon", "wed"] and found["on"] is True and found["mode"] == "normal"
    assert found["scope"] == "all" and found["next"] is None and plan.ID.fullmatch(found["id"])
    kept = entry({**at(), "id": "e0123abcd", "scope": {"sources": ["a", "a", "b"]}, "mode": "full", "on": False})
    assert kept["id"] == "e0123abcd" and kept["scope"] == {"sources": ["a", "b"], "categories": []}
    assert kept["mode"] == "full" and kept["on"] is False
    assert entry({**every(3, {"from": "09:00", "to": "18:00"}), "scope": "changed"})["window"]["to"] == "18:00"
    assert entry({**at(), "unknown": 1}).keys() == set(plan.KEYS)


@pytest.mark.parametrize("raw", [
    "x", {}, {"kind": "daily"}, {**at(), "days": []}, at(days=["mon", "mon"]), at(days=["monday"]), at(days="mon"),
    at("9:00"), at("24:00"), at(None), every(0), every(169), every(2.5), every(True), every(None),
    every(3, {"from": "09:00", "to": "09:00"}), every(3, {"from": "9:00", "to": "10:00"}), every(3, "09-18"),
    {**at(), "scope": "some"}, {**at(), "scope": {}}, {**at(), "scope": {"sources": []}},
    {**at(), "scope": {"sources": [1]}}, {**at(), "scope": {"sources": ["a"], "other": 1}},
    {**at(), "scope": {"sources": [f"s{i}" for i in range(201)]}},
    {**at(), "scope": {"sources": [f"s{i}" for i in range(100)], "categories": [f"c{i}" for i in range(101)]}},
    {**at(), "mode": "fast"}, {**at(), "on": "yes"}, {**at(), "id": "x1"}, {**at(), "id": "E0123ABCD"},
    {**at(), "next": "2026-12-18T09:00:00+09:00"}, {**at(), "next": "soon"}])
def test_a_bad_entry_says_why_in_korean(raw):
    with pytest.raises(ValueError) as caught:
        entry(raw)
    assert caught.value.args[0] and any("가" <= ch <= "힣" for ch in caught.value.args[0])


def test_a_list_has_at_most_24_and_identical_entries_are_fine():
    same = at()
    found = plan.check_entries([same, same, {**same, "id": "e00000001"}, {**same, "id": "e00000001"}])
    assert len({e["id"] for e in found}) == 4  # a repeated id gets a new one
    assert plan.check_entries([same] * 24) and plan.check_entries([]) == []
    for bad in ([same] * 25, {"kind": "at"}, "x"):
        with pytest.raises(ValueError):
            plan.check_entries(bad)


# --- an older file ------------------------------------------------------------------------------------

def old(**keys):
    return {"every": "off", "at": None, "day": None, "hours": None, "window": None, "next": "2026-12-18T09:00:00", **keys}


def test_an_older_schedule_stands_for_one_virtual_entry():
    assert plan.entries_of(old()) == []
    window = {"from": "07:00", "to": "22:00"}
    cases = {
        ("1h", None, None, None): ("every", 1), ("12h", None, None, None): ("every", 12),
        ("custom", None, None, 30): ("every", 30)}
    for (name, at_, day, hours), (kind, count) in cases.items():
        [one] = plan.entries_of(old(every=name, at=at_, day=day, hours=hours, window=window))
        assert (one["kind"], one["hours"], one["window"], one["legacy"]) == (kind, count, window, True), name
        assert (one["scope"], one["mode"], one["next"], one["on"]) == ("all", "normal", "2026-12-18T09:00:00", True)
    [daily] = plan.entries_of(old(every="24h", at="09:00"))
    assert (daily["kind"], daily["days"], daily["at"]) == ("at", ALL, "09:00")
    [weekdays] = plan.entries_of(old(every="weekdays", at="08:30"))
    assert weekdays["days"] == ALL[:5] and weekdays["at"] == "08:30"
    [weekly] = plan.entries_of(old(every="weekly", at="08:30", day=2))
    assert weekly["days"] == ["wed"]
    for one in (daily, weekdays, weekly, plan.entries_of(old(every="2h"))[0]):
        assert plan.ID.fullmatch(one["id"])
    saved = [entry({**daily, "id": plan.LEGACY_ID})]  # what the person's save makes of it
    assert saved[0]["next"] == "2026-12-18T09:00:00" and "legacy" not in saved[0]


def test_the_entries_of_a_file_win_over_its_top_level_keys():
    own = [entry({**at(), "next": "2026-12-19T09:00:00"})]
    assert plan.entries_of({**old(every="1h"), "entries": own}) == own


# --- the mirror an older app reads ------------------------------------------------------------------

def mirrored(*raw):
    return plan.mirror([entry(r) for r in raw])


def test_the_mirror_is_what_an_older_app_can_run():
    off = {"every": "off", "at": None, "day": None, "hours": None, "window": None}
    assert mirrored() == off and mirrored({**at(), "on": False}) == off
    assert mirrored(at("09:00")) == {**off, "every": "24h", "at": "09:00"}
    assert mirrored(at("09:00", ALL[:5])) == {**off, "every": "weekdays", "at": "09:00"}
    assert mirrored(at("09:00", ["thu"])) == {**off, "every": "weekly", "at": "09:00", "day": 3}
    assert mirrored(at("09:00", ["sat", "sun"])) == {**off, "every": "weekly", "at": "09:00", "day": 5}
    assert mirrored(at("09:00", ["wed", "fri", "tue"])) == {**off, "every": "weekly", "at": "09:00", "day": 1}
    assert mirrored(at("09:00", ["mon", "tue", "wed", "thu"])) == {**off, "every": "weekly", "at": "09:00", "day": 0}
    window = {"from": "09:00", "to": "18:00"}
    for hours in (1, 2, 3, 4, 6, 8, 12):
        assert mirrored(every(hours, window)) == {**off, "every": f"{hours}h", "window": window}
    for hours in (5, 7, 24, 168):
        assert mirrored(every(hours)) == {**off, "every": "custom", "hours": hours}
    assert mirrored({**at("07:00"), "on": False}, every(3)) == {**off, "every": "3h"}  # the first one that is on
    assert mirrored(at("09:00"), every(3)) == {**off, "every": "24h", "at": "09:00"}


# --- next times -----------------------------------------------------------------------------------------

def test_a_time_comes_once_a_day_and_twice_when_two_entries_say_so():
    morning, evening = entry(at("09:00")), entry(at("21:00"))
    first = plan.next_of(morning, when("2026-12-17T08:00:00"))
    assert first == when("2026-12-17T09:00:00")
    assert plan.next_of(morning, first) == when("2026-12-18T09:00:00")  # after its own time: tomorrow
    assert plan.next_of(evening, when("2026-12-17T09:00:01")) == when("2026-12-17T21:00:00")
    assert plan.next_of(evening, when("2026-12-17T21:00:00")) == when("2026-12-18T21:00:00")


def test_midnight_and_the_last_minute_of_a_day():
    assert nxt(at("00:00"), "2026-12-17T23:59:59") == "2026-12-18T00:00:00"
    assert nxt(at("00:00"), "2026-12-18T00:00:00") == "2026-12-19T00:00:00"
    assert nxt(at("23:59"), "2026-12-17T23:58:00") == "2026-12-17T23:59:00"
    assert nxt(at("23:59"), "2026-12-17T23:59:00") == "2026-12-18T23:59:00"


@pytest.mark.parametrize("moment, expected", [
    ("2026-01-31T10:00:00", "2026-02-01T09:00:00"), ("2026-02-28T10:00:00", "2026-03-01T09:00:00"),
    ("2028-02-28T10:00:00", "2028-02-29T09:00:00"), ("2028-02-29T10:00:00", "2028-03-01T09:00:00"),
    ("2026-04-30T10:00:00", "2026-05-01T09:00:00"), ("2026-12-31T10:00:00", "2027-01-01T09:00:00"),
    ("2026-12-31T23:59:59", "2027-01-01T09:00:00")])
def test_month_ends_leap_day_and_the_new_year(moment, expected):
    assert nxt(at("09:00"), moment) == expected


def test_a_day_that_does_not_exist_is_never_a_target():
    assert nxt(at("09:00", ["mon"]), "2028-02-28T10:00:00") == "2028-03-06T09:00:00"  # Monday 02-28 passed
    assert nxt(at("09:00", ["tue"]), "2028-02-28T10:00:00") == "2028-02-29T09:00:00"


def test_weekday_sets_over_a_week():
    mwf = at("09:00", ["mon", "wed", "fri"])
    seen, moment = [], when("2026-12-14T00:00:00")  # a Monday
    for _ in range(6):
        moment = plan.next_of(entry(mwf), moment)
        seen.append(moment.strftime("%a %m-%d"))
    assert seen == ["Mon 12-14", "Wed 12-16", "Fri 12-18", "Mon 12-21", "Wed 12-23", "Fri 12-25"]
    assert nxt(at("09:00", ["sun"]), "2026-12-13T09:00:00") == "2026-12-20T09:00:00"  # a week to the same day
    assert nxt(at("09:00", ["sat", "sun"]), "2026-12-11T12:00:00") == "2026-12-12T09:00:00"


def test_an_interval_counts_from_the_moment_and_waits_for_its_window():
    assert nxt(every(3), "2026-12-17T10:15:30") == "2026-12-17T13:15:30"
    day = {"from": "09:00", "to": "18:00"}
    assert nxt(every(3, day), "2026-12-17T16:00:00") == "2026-12-18T09:00:00"
    night = {"from": "22:00", "to": "06:00"}  # over midnight
    assert nxt(every(1, night), "2026-12-17T23:00:00") == "2026-12-18T00:00:00"
    assert nxt(every(2, night), "2026-12-17T01:00:00") == "2026-12-17T03:00:00"
    assert nxt(every(1, night), "2026-12-17T10:00:00") == "2026-12-17T22:00:00"


def test_a_clock_that_jumps_moves_nothing():
    # Wall-clock times only: 02:30 is 02:30 whichever way the clock was set that night.
    skipped = entry(at("02:30"))
    assert plan.next_of(skipped, when("2026-03-29T01:59:00")) == when("2026-03-29T02:30:00")
    assert plan.next_of(skipped, when("2026-03-29T03:10:00")) == when("2026-03-30T02:30:00")  # forward: it is past
    # backwards: the hour repeats, and 02:30 is still ahead of 02:10 only once because `next` is a date
    due = plan.next_of(skipped, when("2026-10-25T01:00:00"))
    assert due == when("2026-10-25T02:30:00")
    assert plan.next_of(skipped, due) == when("2026-10-26T02:30:00")
    assert plan.next_of(entry(every(6)), when("2026-03-28T23:00:00")) == when("2026-03-29T05:00:00")


# --- merging -----------------------------------------------------------------------------------------------

def due_entry(text, **raw):
    return entry({**at(), **raw, "next": text})


def settings_of(*entries):
    return {"entries": list(entries)}


def test_entries_due_together_become_one_run():
    first = due_entry("2026-12-18T09:00:00", scope={"sources": ["a"], "categories": ["k1"]})
    second = due_entry("2026-12-18T09:00:00", scope={"sources": ["b", "a"]})
    third = due_entry("2026-12-18T09:00:00", scope="changed")
    later = due_entry("2026-12-18T09:00:01")
    run = plan.due(settings_of(first, second, later), when("2026-12-18T09:00:00"))
    assert run.ids == (first["id"], second["id"]) and run.scheduled_at == when("2026-12-18T09:00:00")
    assert run.scope == {"sources": ["a", "b"], "categories": ["k1"], "changed": False}
    assert (run.mode, run.note) == ("normal", "예약 2건을 합쳐 실행")
    assert plan.due(settings_of(first, third), when("2026-12-18T09:00:00")).scope == {
        "sources": ["a"], "categories": ["k1"], "changed": True}
    assert plan.due(settings_of(third), when("2026-12-18T09:00:00")).scope == {"sources": [], "categories": [], "changed": True}
    assert plan.due(settings_of(first, later), when("2026-12-18T09:00:00")).note is None  # one entry: no note


def test_all_wins_and_so_does_full_and_the_earliest_time_is_kept():
    a = due_entry("2026-12-18T09:00:00", scope={"sources": ["a"]}, mode="full")
    b = due_entry("2026-12-18T08:59:00", scope="all")
    run = plan.due(settings_of(a, b), when("2026-12-18T09:05:00"))
    assert (run.scope, run.mode, run.scheduled_at, run.note) == ("all", "full", when("2026-12-18T08:59:00"), "예약 2건을 합쳐 실행")


def test_nothing_is_due_for_entries_that_are_off_or_not_yet():
    off = {**due_entry("2026-12-18T09:00:00"), "on": False}
    none = due_entry("2026-12-18T09:00:00")
    none["next"] = None
    assert plan.due(settings_of(off, none, due_entry("2026-12-18T09:00:01")), when("2026-12-18T09:00:00")) is None
    assert plan.due(old(every="off"), when("2030-01-01T00:00:00")) is None
    legacy = plan.due(old(every="24h", at="09:00"), when("2026-12-18T09:00:30"))
    assert legacy.ids == (plan.LEGACY_ID,) and legacy.scope == "all"


def test_the_next_five_runs_merge_what_comes_in_one_minute():
    one = due_entry("2026-12-18T09:00:00")
    two = due_entry("2026-12-18T09:00:00", scope="changed")
    evening = due_entry("2026-12-18T21:00:00", at="21:00")
    found = plan.upcoming(settings_of(one, two, evening), when("2026-12-18T08:00:00"))
    assert [(item["at"], item["merged"]) for item in found] == [
        ("2026-12-18T09:00:00", 2), ("2026-12-18T21:00:00", 1), ("2026-12-19T09:00:00", 2),
        ("2026-12-19T21:00:00", 1), ("2026-12-20T09:00:00", 2)]
    assert found[0]["entries"] == [one["id"], two["id"]]
    assert plan.upcoming(settings_of({**one, "on": False}), when("2026-12-18T08:00:00")) == []
    assert len(plan.upcoming(settings_of(one), when("2026-12-18T08:00:00"), 2)) == 2
    assert plan.upcoming(old(every="weekly", at="09:00", day=4, next="2026-12-18T09:00:00"),
                         when("2026-12-18T08:00:00"), 2)[1]["at"] == "2026-12-25T09:00:00"


def test_words_for_the_work_panel():
    assert plan.words([]) == "꺼짐" and plan.words([{**entry(at()), "on": False}]) == "꺼짐"
    assert plan.words([entry(at("09:00"))]) == "매일 09:00"
    assert plan.words([entry(at("09:00")), entry(at("18:00")), entry(every(3))]) == "매일 09:00 외 2건"
    assert plan.words([entry(at("08:30", ALL[:5]))]) == "평일 08:30"
    assert plan.words([entry(at("08:30", ["sat", "sun"]))]) == "주말 08:30"
    assert plan.words([entry(at("08:30", ["mon", "wed", "fri"]))]) == "월·수·금 08:30"
    assert plan.words([entry(at("08:30", ["tue"]))]) == "화요일 08:30"
    assert plan.words([entry(every(3, {"from": "09:00", "to": "18:00"}))]) == "3시간마다 (09:00~18:00)"
    assert plan.words([{**entry(at("07:00")), "on": False}, entry(every(2))]) == "2시간마다"
