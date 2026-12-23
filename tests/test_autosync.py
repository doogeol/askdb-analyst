"""Automatic sync (design 0.7 §7): when it runs, how it gives way, and what a failed source or a
cancelled run leaves behind. The clock is patched and the sync subprocess is mostly a stand-in."""
import asyncio
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from askdb import autosync, backup, model, osdep, sources, sync_queue, web, website
from askdb.config import Project
from askdb.db import run_query
from conftest import gone
from test_web import SHOP, ask, answered, client, copied, gate, new_chat, post, synced, until, wait_idle  # noqa: F401

API = "/api/projects/shop"
FAKE = """
import json, pathlib, sys, time
mode, root = sys.argv[1], pathlib.Path(sys.argv[2])
if mode == "sleep":
    (root / "warehouse.duckdb.building").write_bytes(b"half")
    time.sleep(60)
elif mode == "fail":
    sys.exit("원격에 연결할 수 없습니다")
else:
    stats = {"tables": 3, "docs": 2, "skipped": 1, "skipped_by_reason": {}}
    print(json.dumps({"stage": "done", "stats": stats}))
"""


class Clock:
    """Ahead of the real clock, so that a warehouse written during a test is never newer than a run."""

    def __init__(self):
        self.now = dt.datetime.now().replace(microsecond=0) + dt.timedelta(hours=1)

    def __call__(self):
        return self.now

    def pass_time(self, **amount):
        self.now += dt.timedelta(**amount)

    def after(self, **amount):
        return (self.now + dt.timedelta(**amount)).isoformat(timespec="seconds")


class Syncs:
    """Replaces the sync command: `mode` is what the next run does."""

    def __init__(self):
        self.mode, self.calls, self.kwargs = "ok", [], []

    def command(self, root, pull, auto=False, **kwargs):
        self.calls.append((root.name, pull, auto))
        self.kwargs.append(kwargs)
        return [sys.executable, "-c", FAKE, self.mode, str(root)]


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(autosync, "now", clock)
    return clock


@pytest.fixture
def syncs(monkeypatch):
    syncs = Syncs()
    monkeypatch.setattr(web, "sync_command", syncs.command)
    return syncs


@pytest.fixture
def backups(monkeypatch):
    seen = []

    async def auto_pass(ctx, project, hub):
        seen.append(project.root.name)

    monkeypatch.setattr(backup, "auto_pass", auto_pass)
    return seen


@pytest.fixture
def server(copied, backups, monkeypatch):  # noqa: F811
    """A running server whose scheduler passes only when the test calls `tick()`."""
    real, captured = autosync.tick, []

    async def capture(ctx):
        captured.append(ctx)

    monkeypatch.setattr(autosync, "tick", capture)
    monkeypatch.setattr(web, "AUTO_FIRST", 0)
    with client(copied) as c:
        until(lambda: captured, "the first pass")
        c.tick = lambda: c.portal.call(real, captured[0])
        c.workspace = copied
        yield c


def hub(c, name="shop"):
    assert c.get(f"/api/projects/{name}").status_code == 200
    return c.app.state.hubs[name]


def schedule(c, every="1h", at=None, paused=False, base=API):
    return post(c, f"{base}/autosync", {"every": every, "at": at, "paused": paused}, method="PUT")


def settings(c, base=API):
    reply = c.get(f"{base}/autosync")
    assert reply.status_code == 200, reply.text
    return reply.json()


def run_due(c, clock, syncs, mode="ok", base=API, **amount):
    """Let the schedule come due, pass once and wait for the run to end."""
    syncs.mode = mode
    clock.pass_time(**(amount or {"hours": 2}))
    c.tick()
    wait_idle(c, base)
    return settings(c, base)


def start_sleeping(c, clock, syncs, base=API):
    """Start an automatic sync that does not end by itself, and wait until its process works."""
    syncs.mode = "sleep"
    clock.pass_time(hours=2)
    c.tick()
    name = base.rsplit("/", 1)[1]
    building = c.workspace / name / "warehouse.duckdb.building"
    until(building.exists, "the sync process")
    return hub(c, name).proc.pid, building


# --- the settings file and the schedule -----------------------------------------------------------

def test_when_a_schedule_comes_due():
    moment = dt.datetime(2026, 12, 11, 14, 30, 5)
    assert autosync.next_run("off", None, moment) is None
    assert autosync.next_run("1h", None, moment) == "2026-12-11T15:30:05"
    assert autosync.next_run("6h", None, moment) == "2026-12-11T20:30:05"
    assert autosync.next_run("24h", "20:00", moment) == "2026-12-11T20:00:00"
    assert autosync.next_run("24h", "14:30", moment) == "2026-12-12T14:30:00"  # today's has passed
    assert autosync.next_run("24h", "02:00", moment) == "2026-12-12T02:00:00"


def test_a_damaged_file_runs_nothing_and_is_kept(tmp_path, clock):
    project = Project(tmp_path / "p")
    project.init()
    assert autosync.read(project) == (autosync.default(), False) and not project.local.exists()
    path = autosync.file_of(project)
    path.parent.mkdir()
    good = {**autosync.default(), "every": "1h"}
    for bad in ("{", "[]", json.dumps({**good, "every": "5h"}), json.dumps({**good, "every": "24h"}),
                json.dumps({**good, "next": "2026-12-11T00:00:00+09:00"}), json.dumps({**good, "fails": "1"}),
                json.dumps({**good, "version": 3}), "[" * 100_000):
        path.write_text(bad, encoding="utf-8")
        assert autosync.read(project) == (autosync.default(), True), bad
        assert autosync.summary(project) == {"auto": {"every": "off", "next": None, "paused": False, "fails": 0}}
        autosync.record(project, "ok", "", "2026-12-11T00:00:00")
        assert path.read_text(encoding="utf-8") == bad
    autosync.change(project, "6h", "10:00", False)  # the person saves: the old file is set aside
    assert path.with_name("autosync.json.bad").read_text(encoding="utf-8") == "[" * 100_000
    data, damaged = autosync.read(project)
    assert not damaged and (data["every"], data["at"], data["next"]) == ("6h", None, clock.after(hours=6))
    assert not path.with_name("autosync.json.tmp").exists()


def test_only_the_newest_runs_are_kept(tmp_path, clock):
    project = Project(tmp_path / "p")
    project.init()
    autosync.change(project, "1h", None, False)
    for number in range(autosync.HISTORY + 5):
        autosync.record(project, "ok", str(number), "2026-12-11T00:00:00")
    history = autosync.read(project)[0]["history"]
    assert len(history) == 30 and (history[0]["reason"], history[-1]["reason"]) == ("5", "34")


def test_the_routes_check_what_they_save(server, clock):
    c = server
    shown = {key: value for key, value in settings(c).items() if key != "summary"}  # `summary`: web_auto's own
    assert shown == {**autosync.default(), "damaged": False, "running": False, "entries": [], "upcoming": [],
                     "waiting": None}
    for data in ({}, {"every": "1h"}, {"every": "5h", "paused": False}, {"every": ["1h"], "paused": False},
                 {"every": "24h", "paused": False}, {"every": "24h", "at": "24:00", "paused": False},
                 {"every": "1h", "paused": "no"}, {"every": "1h", "at": 3, "paused": False}):
        assert post(c, f"{API}/autosync", data, method="PUT").status_code == 400, data
    assert not (c.workspace / "shop" / "local" / "autosync.json").exists()
    saved = schedule(c, "24h", "03:00").json()
    assert (saved["every"], saved["at"]) == ("24h", "03:00") and saved["next"].endswith("T03:00:00")
    assert schedule(c, "1h", "03:00").json()["at"] is None
    first = settings(c)["next"]
    clock.pass_time(minutes=5)
    assert schedule(c, "1h").json()["next"] == first  # saving the same schedule does not move it
    off = schedule(c, "off").json()
    assert off["next"] is None
    summary = c.get("/api/status").json()["projects"][0]["auto"]
    assert summary == {"every": "off", "next": None, "paused": False, "fails": 0}
    assert c.get("/api/projects/none/autosync").status_code == 404


# --- the scheduler --------------------------------------------------------------------------------

def test_a_due_project_is_synced_and_the_run_is_recorded(server, clock, syncs, backups):
    c = server
    c.tick()
    assert backups == ["shop"] and syncs.calls == []  # idle, but nothing is scheduled
    assert schedule(c).status_code == 200
    c.tick()
    assert syncs.calls == []  # not yet
    data = run_due(c, clock, syncs)
    assert syncs.calls == [("shop", True, True)]
    [run] = data["history"]
    assert (run["result"], run["reason"], run["stats"]) == ("ok", "", {"tables": 3, "documents": 2, "skipped": 1})
    assert run["started_at"] and run["ended_at"] == clock.after()
    assert (data["next"], data["fails"], data["running"]) == (clock.after(hours=1), 0, False)
    assert c.get(API).json()["sync"]["auto"] is True
    assert c.get("/api/status").json()["projects"][0]["auto"]["next"] == data["next"]


def test_a_wiki_build_does_not_delay_a_due_sync(server, clock, syncs):
    schedule(server)
    found = hub(server)
    found.wiki["running"] = True
    try:
        data = run_due(server, clock, syncs)
        assert data["history"][-1]["result"] == "ok"
    finally:
        found.wiki.clear()


def test_writers_and_maintenance_still_hold_an_automatic_sync(server, clock, syncs, backups):
    c = server
    schedule(c)
    clock.pass_time(hours=2)
    found = hub(c)

    def refused(why):
        c.tick()
        assert syncs.calls == [] and settings(c)["history"] == [], why

    c.portal.call(found.edit.acquire)
    refused("editing")
    c.portal.call(found.edit.release)
    assert backups == []  # none of these is idle
    for name in ("backup", "eval"):
        getattr(found, name)["running"] = True
        refused(name)
        getattr(found, name).clear()
    found.sync["applying"] = True
    refused("applying a saved change")
    found.sync.pop("applying")
    syncs.mode = "ok"
    c.tick()
    wait_idle(c)
    assert syncs.calls == [("shop", True, True)]


def test_a_project_without_sources_is_left_alone(server, clock, syncs):
    c = server
    assert post(c, "/api/projects", {"name": "empty"}).status_code == 201
    schedule(c, base="/api/projects/empty")
    clock.pass_time(hours=2)
    c.tick()
    assert syncs.calls == []


@pytest.mark.parametrize("finished", [False, True], ids=["answering", "just-answered"])
def test_an_automatic_sync_can_begin_during_or_immediately_after_a_question(server, clock, syncs, gate, backups, finished):  # noqa: F811
    c = server
    schedule(c)
    cid = new_chat(c)
    assert ask(c, cid, "질문").status_code == 202
    until(lambda: gate.started, "the question")
    if finished:
        gate.opened = True
        assert answered(c, cid)["entries"][-1]["error"] is None
    clock.pass_time(hours=2)
    c.tick()
    try:
        assert c.app.state.ctx.autoq["waiting"] == {}
        until(lambda: syncs.calls, "the automatic sync")
        assert syncs.calls == [("shop", True, True)] and not backups
    finally:
        gate.opened = True
    wait_idle(c)
    assert answered(c, cid)["entries"][-1]["error"] is None
    assert settings(c)["history"][-1]["result"] == "ok"


def test_questions_leave_the_same_automatic_sync_running(server, clock, syncs, gate):  # noqa: F811
    c = server
    schedule(c)
    warehouse = c.workspace / "shop" / "warehouse.duckdb"
    before = warehouse.read_bytes()
    pid, building = start_sleeping(c, clock, syncs)
    assert settings(c)["running"] and c.get(API).json()["busy"] == "sync"
    gate.opened = True
    cid = new_chat(c)
    for question in ("첫 질문", "둘째 질문"):
        assert ask(c, cid, question).status_code == 202
        entry = answered(c, cid)["entries"][-1]
        assert entry["error"] is None and entry["sync_note"]["syncing"]
        active = hub(c)
        assert active.sync["running"] and active.proc.pid == pid and active.proc.returncode is None
        assert building.exists() and warehouse.read_bytes() == before
        data = settings(c)
        assert not data["history"] and not data["yields"]
    assert post(c, f"{API}/sync/cancel").json() == {"cancelled": True}
    wait_idle(c)
    assert gone(pid) and not building.exists()
    assert settings(c)["history"][-1]["result"] == "cancelled"


def test_yields_for_operations_requiring_exclusive_access_are_still_counted(server, clock, syncs):
    c = server
    schedule(c)
    for expected in (1, 2, 3):
        start_sleeping(c, clock, syncs)
        c.portal.call(autosync.yield_to_person, hub(c))
        data = settings(c)
        assert data["yields"] == expected and data["next"] == clock.after(minutes=15)
        assert data["history"][-1]["result"] == "yielded"
    later = (clock.now + dt.timedelta(minutes=1)).timestamp()
    warehouse = c.workspace / "shop" / "warehouse.duckdb"
    kept = warehouse.stat().st_mtime
    os.utime(warehouse, (later, later))  # synced by hand afterwards: the row is broken
    assert settings(c)["yields"] == 0
    os.utime(warehouse, (kept, kept))
    assert run_due(c, clock, syncs)["yields"] == 0


def test_a_sync_by_hand_replaces_the_automatic_one(server, clock, syncs):
    c = server
    schedule(c)
    pid, _ = start_sleeping(c, clock, syncs)
    syncs.mode = "ok"
    assert post(c, f"{API}/sync").status_code == 202
    found = wait_idle(c)
    assert gone(pid) and "auto" not in found["sync"] and found["sync"]["result"]["tables"] == 3
    assert [call[2] for call in syncs.calls] == [True, False]
    data = settings(c)
    assert [(run["result"], run["reason"]) for run in data["history"]] == [("cancelled", autosync.REPLACED)]
    assert (data["yields"], data["fails"], data["next"]) == (0, 0, clock.after(hours=1))


def test_stopping_it_does_not_start_it_again_a_minute_later(server, clock, syncs):
    c = server
    schedule(c)
    pid, building = start_sleeping(c, clock, syncs)
    assert post(c, f"{API}/sync/cancel").json() == {"cancelled": True}
    wait_idle(c)
    assert gone(pid) and not building.exists()
    [run] = settings(c)["history"]
    assert (run["result"], run["reason"]) == ("cancelled", autosync.STOPPED)
    clock.pass_time(minutes=1)
    c.tick()
    assert len(syncs.calls) == 1


def test_three_failures_in_a_row_pause_it(server, clock, syncs):
    c = server
    schedule(c)
    for expected in (1, 2):
        data = run_due(c, clock, syncs, "fail")
        assert (data["fails"], data["paused"], data["next"]) == (expected, False, clock.after(hours=1))
    assert run_due(c, clock, syncs)["fails"] == 0  # a success starts the count again
    for _ in range(3):
        data = run_due(c, clock, syncs, "fail")
    assert (data["fails"], data["paused"]) == (3, True)
    assert data["history"][-1]["result"] == "failed" and "연결할 수 없습니다" in data["history"][-1]["reason"]
    assert c.get("/api/status").json()["projects"][0]["auto"]["paused"] is True
    count = len(syncs.calls)
    clock.pass_time(days=2)
    c.tick()
    assert len(syncs.calls) == count
    resumed = schedule(c, paused=False).json()
    assert (resumed["fails"], resumed["paused"], resumed["next"]) == (0, False, clock.after(hours=1))
    assert run_due(c, clock, syncs)["history"][-1]["result"] == "ok"


def test_one_automatic_sync_in_the_whole_server(server, clock, syncs, monkeypatch):
    monkeypatch.setattr(sync_queue, "cap", lambda: 1)  # the default allows two (test_sync_queue.py)
    c = server
    shutil.copytree(c.workspace / "shop", c.workspace / "other", ignore=shutil.ignore_patterns("chats", "local"))
    other = "/api/projects/other"
    schedule(c, base=other)
    clock.pass_time(minutes=1)
    schedule(c)
    start_sleeping(c, clock, syncs, other)  # the one that has been due longest
    c.tick()
    assert [name for name, _, _ in syncs.calls] == ["other"] and c.get(API).json()["busy"] is None
    post(c, f"{other}/sync/cancel")
    wait_idle(c, other)
    syncs.mode = "ok"
    c.tick()
    wait_idle(c)
    assert [name for name, _, _ in syncs.calls] == ["other", "shop"]


def test_closing_the_server_stops_the_scheduler_and_its_sync(copied, syncs, backups, monkeypatch):  # noqa: F811
    passes, real = [], autosync.tick

    async def counted(ctx):
        passes.append(1)
        await real(ctx)

    monkeypatch.setattr(autosync, "tick", counted)
    monkeypatch.setattr(web, "AUTO_FIRST", 0)
    monkeypatch.setattr(web, "AUTO_EVERY", 0.01)
    project = Project(copied / "shop")
    autosync.write(project, {**autosync.default(), "every": "1h", "next": "2000-01-01T00:00:00"})
    syncs.mode = "sleep"
    building = project.root / "warehouse.duckdb.building"
    with client(copied) as c:
        until(building.exists, "the sync process")
        pid = hub(c).proc.pid
    stopped = len(passes)
    time.sleep(0.1)
    assert gone(pid) and len(passes) == stopped and len(syncs.calls) == 1
    assert not building.exists()
    assert [run["result"] for run in autosync.read(project)[0]["history"]] == ["cancelled"]


# --- a failed source never empties the warehouse --------------------------------------------------

def two_folders(tmp_path):
    for name in ("one", "two"):
        shutil.copytree(SHOP / "data", tmp_path / name)
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    for name in ("one", "two"):
        sources.add(project, str(tmp_path / name), name)
    model.sync(project)
    return project


def test_keep_if_source_fails_leaves_the_warehouse(tmp_path):
    project = two_folders(tmp_path)
    before = project.warehouse.read_bytes()
    shutil.rmtree(tmp_path / "two")
    with pytest.raises(SystemExit) as caught:
        model.sync(project, keep_if_source_fails=True)
    assert str(caught.value) == "소스 실패로 웨어하우스를 바꾸지 않았습니다: two"
    assert project.warehouse.read_bytes() == before
    assert not project.warehouse.with_name("warehouse.duckdb.building").exists()
    with pytest.raises(SystemExit, match="two"):
        model.sync(project)
    assert project.warehouse.read_bytes() == before


def test_the_automatic_run_itself_keeps_the_warehouse(tmp_path, clock, backups, monkeypatch):
    project = two_folders(tmp_path)
    before = project.warehouse.read_bytes()
    shutil.rmtree(tmp_path / "two")
    real, captured = autosync.tick, []

    async def capture(ctx):
        captured.append(ctx)

    monkeypatch.setattr(autosync, "tick", capture)
    monkeypatch.setattr(web, "AUTO_FIRST", 0)
    with client(tmp_path / "ws") as c:
        until(lambda: captured, "the first pass")
        schedule(c)
        clock.pass_time(hours=2)
        c.portal.call(real, captured[0])
        wait_idle(c)
        [run] = settings(c)["history"]
    assert run["result"] == "failed" and "소스 실패로 웨어하우스를 바꾸지 않았습니다: two" in run["reason"]
    assert project.warehouse.read_bytes() == before


def skipped(project):
    return run_query(project.warehouse, "SELECT source, path, reason FROM agents.skipped")["rows"]


def test_an_unreachable_repository_is_read_from_the_copy(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "guide.md").write_text("# 안내\n환불은 7일 안에\n", encoding="utf-8")

    def git(*args, cwd=origin):
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=cwd, check=True,
                       capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "first")
    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": [{"name": "docs", "type": "github", "url": str(origin), "dir": "docs"}]})
    project.repos.mkdir()
    git("clone", "-q", str(origin), str(project.repos / "docs"), cwd=tmp_path)
    osdep.rmtree(origin)  # git's objects are read-only
    model.sync(project, keep_if_source_fails=True)  # not a failed source
    [row] = [row for row in skipped(project) if row[1] == "(소스 전체)"]
    assert row[0] == "docs" and row[2].startswith("갱신 실패, 이전 사본 사용: ")
    assert run_query(project.warehouse, "SELECT count(*) FROM docs.files")["rows"] == [[1]]

    osdep.rmtree(project.repos)  # without a copy it is a failed source as before
    with pytest.raises(SystemExit, match="모든 소스"):
        model.sync(project)


def test_an_unreachable_site_is_read_from_the_copy(tmp_path, monkeypatch):
    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": [{"name": "web", "type": "site", "url": "https://example.invalid/", "dir": "web"}]})

    def refuse(*args, **kwargs):
        raise RuntimeError("연결하지 못했습니다")

    monkeypatch.setattr(website, "crawl", refuse)
    with pytest.raises(SystemExit, match="모든 소스"):
        model.sync(project)
    (project.sites / "web").mkdir(parents=True)
    (project.sites / "web" / "pages.csv").write_text("url,path\nhttps://example.invalid/,index.md\n",
                                                     encoding="utf-8")
    (project.sites / "web" / "index.md").write_text("# 첫 화면\n", encoding="utf-8")
    model.sync(project, keep_if_source_fails=True)
    assert ["web", "(소스 전체)", "갱신 실패, 이전 사본 사용: 연결하지 못했습니다"] in skipped(project)

    def forbidden(*args, **kwargs):  # as `crawl` raises for an address it may not contact
        try:
            raise website.Failed("연결하지 않는 주소입니다", refused=True)
        except website.Failed as exc:
            raise RuntimeError(exc.reason) from None

    monkeypatch.setattr(website, "crawl", forbidden)
    before = project.warehouse.read_bytes()
    with pytest.raises(SystemExit, match="모든 소스"):
        model.sync(project, keep_if_source_fails=True)
    assert project.warehouse.read_bytes() == before


# --- richer choices (0.8.5) ------------------------------------------------------------------------

AT_NOON = dt.datetime(2026, 12, 11, 12, 30, 5)  # a Friday


def due_at(every, at=None, moment=AT_NOON, **extra):
    return autosync.next_run(every, at, moment, **extra)


def test_every_interval_choice_counts_from_now():
    for key, hours in {"1h": 1, "2h": 2, "3h": 3, "4h": 4, "6h": 6, "8h": 8, "12h": 12}.items():
        assert due_at(key) == (AT_NOON + dt.timedelta(hours=hours)).isoformat(timespec="seconds"), key
    assert due_at("custom", hours=5) == "2026-12-11T17:30:05"
    assert due_at("custom", hours=168) == "2026-12-18T12:30:05"


def test_weekdays_skip_the_weekend_and_weekly_waits_for_its_day():
    assert due_at("weekdays", "09:00") == "2026-12-14T09:00:00"  # Friday noon -> Monday
    assert due_at("weekdays", "13:00") == "2026-12-11T13:00:00"
    saturday = dt.datetime(2026, 12, 12, 8, 0)
    assert due_at("weekdays", "09:00", saturday) == "2026-12-14T09:00:00"
    assert due_at("weekly", "09:00", day=0) == "2026-12-14T09:00:00"  # Monday
    assert due_at("weekly", "13:00", day=4) == "2026-12-11T13:00:00"  # today, still ahead
    assert due_at("weekly", "09:00", day=4) == "2026-12-18T09:00:00"  # today's has passed
    assert due_at("weekly", "09:00", day=6) == "2026-12-13T09:00:00"


def test_a_window_moves_a_run_to_the_time_it_opens():
    window = {"from": "07:00", "to": "22:00"}
    assert due_at("3h", window=window) == "2026-12-11T15:30:05"
    late = dt.datetime(2026, 12, 11, 20, 0)
    assert due_at("3h", moment=late, window=window) == "2026-12-12T07:00:00"
    early = dt.datetime(2026, 12, 11, 2, 0)
    assert due_at("3h", moment=early, window=window) == "2026-12-11T07:00:00"
    night = {"from": "22:00", "to": "06:00"}  # passes midnight
    assert due_at("1h", moment=dt.datetime(2026, 12, 11, 23, 0), window=night) == "2026-12-12T00:00:00"
    assert due_at("1h", moment=dt.datetime(2026, 12, 11, 10, 0), window=night) == "2026-12-11T22:00:00"


def test_the_computation_is_wall_clock_across_a_change_of_summer_time():
    # The module never uses a zone: the night the clocks change, "03:00" is still 03:00 and 6h is 6 hours of the wall.
    moment = dt.datetime(2026, 3, 28, 23, 0)
    assert due_at("24h", "02:30", moment) == "2026-03-29T02:30:00"
    assert due_at("6h", moment=moment) == "2026-03-29T05:00:00"


def test_a_version_1_file_keeps_working(tmp_path, clock):
    project = Project(tmp_path / "p")
    project.init()
    path = autosync.file_of(project)
    path.parent.mkdir()
    old = {"version": 1, "every": "24h", "at": "03:00", "paused": True, "fails": 1, "yields": 2,
           "next": "2026-12-12T03:00:00", "history": []}
    path.write_text(json.dumps(old), encoding="utf-8")
    data, damaged = autosync.read(project)
    assert not damaged and {key: data[key] for key in old if key != "version"} == {key: old[key] for key in old if key != "version"}
    assert (data["catch_up"], data["window"], data["day"], data["hours"]) == (True, None, None, None)
    for every in ("off", "1h", "6h"):
        path.write_text(json.dumps({**old, "every": every, "at": None}), encoding="utf-8")
        assert autosync.read(project)[1] is False
    autosync.change(project, "24h", "03:00", False)  # saving writes version 2 and loses nothing
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 2


def test_changes_are_checked_strictly(tmp_path, clock):
    project = Project(tmp_path / "p")
    project.init()
    window = {"from": "07:00", "to": "22:00"}
    for kwargs in ({"every": "weekly", "at": "09:00"}, {"every": "weekly", "at": "09:00", "day": 7},
                   {"every": "weekly", "at": "09:00", "day": True}, {"every": "weekly", "day": 1},
                   {"every": "weekdays"}, {"every": "custom"}, {"every": "custom", "hours": 0},
                   {"every": "custom", "hours": 169}, {"every": "custom", "hours": 2.5}, {"every": "custom", "hours": True},
                   {"every": "1h", "window": {"from": "07:00", "to": "07:00"}}, {"every": "1h", "window": {"from": "7:00", "to": "22:00"}},
                   {"every": "1h", "window": {"from": "07:00"}}, {"every": "1h", "window": "07:00-22:00"},
                   {"every": "1h", "catch_up": "yes"}, {"every": "1h", "at": "25:00"}, {"every": "yearly"}):
        kwargs = {"at": None, **kwargs}
        with pytest.raises(ValueError) as caught:
            autosync.change(project, kwargs.pop("every"), kwargs.pop("at"), False, **kwargs)
        assert caught.value.args[0], kwargs
    assert not autosync.file_of(project).exists()
    autosync.change(project, "custom", None, False, hours=30, window=window, catch_up=False)
    data = autosync.read(project)[0]
    assert (data["hours"], data["window"], data["catch_up"]) == (30, window, False)
    autosync.change(project, "weekdays", "08:00", False)  # a window means nothing for a fixed time
    data = autosync.read(project)[0]
    assert (data["window"], data["hours"], data["day"]) == (None, None, None) and data["catch_up"] is False


def test_the_routes_roundtrip_the_new_choices(server, clock):
    c = server
    body = {"every": "weekly", "at": "09:30", "day": 2, "paused": False, "catch_up": False}
    saved = post(c, f"{API}/autosync", body, method="PUT")
    assert saved.status_code == 200, saved.text
    assert (saved.json()["day"], saved.json()["at"], saved.json()["catch_up"]) == (2, "09:30", False)
    assert dt.datetime.fromisoformat(saved.json()["next"]).weekday() == 2
    assert settings(c)["every"] == "weekly"
    window = {"from": "07:00", "to": "22:00"}
    saved = post(c, f"{API}/autosync", {"every": "custom", "hours": 5, "window": window, "paused": False}, method="PUT").json()
    assert (saved["hours"], saved["window"], saved["catch_up"], saved["day"]) == (5, window, False, None)
    for body in ({"every": "custom", "hours": 500, "paused": False}, {"every": "weekly", "at": "09:00", "paused": False},
                 {"every": "1h", "window": [], "paused": False}):
        reply = post(c, f"{API}/autosync", body, method="PUT")
        assert reply.status_code == 400, body
    assert settings(c)["hours"] == 5


def test_an_overdue_run_starts_once_or_is_let_go(server, clock, syncs):
    c = server
    assert schedule(c, "2h").status_code == 200
    clock.pass_time(hours=9)  # the PC slept through four runs
    c.tick()
    wait_idle(c)
    runs = settings(c)["history"]
    assert [run["result"] for run in runs] == ["ok"]  # once, not four times
    assert settings(c)["next"] == clock.after(hours=2)
    post(c, f"{API}/autosync", {"every": "2h", "paused": False, "catch_up": False}, method="PUT")
    clock.pass_time(hours=9)
    c.tick()
    wait_idle(c)
    data = settings(c)
    assert len(data["history"]) == 1 and data["next"] == clock.after(hours=2)  # let go, and rescheduled
    clock.pass_time(hours=3)  # only a little late: runs even with catch_up off
    c.tick()
    wait_idle(c)
    assert len(settings(c)["history"]) == 2


def test_a_run_outside_the_window_waits_for_it(server, clock, syncs):
    c = server
    base = clock.now.replace(hour=23, minute=0, second=0)
    clock.now = base
    window = {"from": "07:00", "to": "22:00"}
    assert post(c, f"{API}/autosync", {"every": "1h", "window": window, "paused": False}, method="PUT").status_code == 200
    clock.pass_time(hours=2)  # 01:00, outside
    c.tick()
    wait_idle(c)
    data = settings(c)
    assert data["history"] == [] and data["next"].endswith("T07:00:00")
    clock.pass_time(hours=7)
    c.tick()
    wait_idle(c)
    assert len(settings(c)["history"]) == 1


def test_projects_start_a_few_seconds_apart(tmp_path):
    shifts = {autosync.jitter(Project(tmp_path / name)).total_seconds() for name in "abcdefghij"}
    assert len(shifts) > 1 and all(0 <= shift <= autosync.JITTER for shift in shifts)


def test_the_card_offers_every_choice():
    text = (__import__("pathlib").Path(autosync.__file__).parent / "static" / "sources.js").read_text(encoding="utf-8")
    for word in ("2시간마다", "3시간마다", "4시간마다", "8시간마다", "12시간마다", "평일만 매일", "매주", "직접 입력", "실행 시간대 제한",
                 "askdb가 켜져 있을 때만 실행됩니다", "꺼져 있던 동안 놓친 동기화는 시작할 때 한 번 실행", "다음 동기화"):
        assert word in text, word
    card = text[text.index("function autoWords"):text.index("// Time · result")]
    assert "질문을 보내도 동기화는 계속됩니다" in card and "질문이 5분" not in card
    assert "회사" not in card  # markup and style rules are checked for every script by test_static


# --- entries (autosync v2) -----------------------------------------------------------------------------

def old_checked(data):
    """`autosync._checked` of the app before entries existed, frozen: what an older app makes of our file."""
    default = {"version": 2, "every": "off", "at": None, "day": None, "hours": None, "window": None,
               "catch_up": True, "paused": False, "fails": 0, "yields": 0, "next": None, "history": []}
    every_ = {"off", "1h", "2h", "3h", "4h", "6h", "8h", "12h", "24h", "weekdays", "weekly", "custom"}
    fixed = {"24h", "weekdays", "weekly"}
    clocked = __import__("re").compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")

    def time_(value):
        return isinstance(value, str) and clocked.fullmatch(value) is not None

    def window(value):
        return value is None or (isinstance(value, dict) and set(value) == {"from", "to"}
                                 and time_(value["from"]) and time_(value["to"]) and value["from"] != value["to"])

    def number(value, low, high):
        return type(value) is int and low <= value <= high

    if not isinstance(data, dict):
        return None
    data = {**default, **data}
    every, at = data["every"], data["at"]
    good = (data["version"] in (1, 2) and isinstance(every, str) and every in every_
            and (at is None or time_(at)) and (data["day"] is None or number(data["day"], 0, 6))
            and (data["hours"] is None or number(data["hours"], 1, 168)) and window(data["window"])
            and ((every not in fixed or at is not None) and (every != "weekly" or data["day"] is not None)
                 and (every != "custom" or data["hours"] is not None))
            and isinstance(data["catch_up"], bool) and isinstance(data["paused"], bool)
            and all(type(data[key]) is int and data[key] >= 0 for key in ("fails", "yields"))
            and (data["next"] is None or dt.datetime.fromisoformat(data["next"]).tzinfo is None)
            and isinstance(data["history"], list))
    return data if good else None


def made(tmp_path, clock):
    project = Project(tmp_path / "p")
    project.init()
    return project


def entry_of(kind="at", **extra):
    base = ({"kind": "at", "days": list(autosync.sync_plan.DAYS), "at": "09:00"} if kind == "at"
            else {"kind": "every", "hours": 3})
    return {**base, **extra}


def file_json(project):
    return json.loads(autosync.file_of(project).read_text(encoding="utf-8"))


def test_an_old_file_is_read_as_one_entry_and_never_rewritten_by_reading(tmp_path, clock):
    project = made(tmp_path, clock)
    path = autosync.file_of(project)
    path.parent.mkdir()
    old = {"version": 2, "every": "weekdays", "at": "08:30", "paused": False, "fails": 0, "yields": 0,
           "next": clock.after(hours=2), "history": []}
    path.write_text(json.dumps(old), encoding="utf-8")
    before = path.read_bytes()
    shown = autosync.view(project)
    [one] = shown["entries"]
    assert one["legacy"] is True and one["days"] == ["mon", "tue", "wed", "thu", "fri"] and one["at"] == "08:30"
    assert shown["upcoming"][0]["at"] == clock.after(hours=2) and shown["waiting"] is None
    assert (shown["every"], shown["at"]) == ("weekdays", "08:30") and "entries" not in autosync.read(project)[0]
    autosync.summary(project)
    assert path.read_bytes() == before


def test_saving_entries_writes_version_2_with_a_mirror_the_old_app_accepts(tmp_path, clock):
    project = made(tmp_path, clock)
    autosync.change_entries(project, [entry_of(scope={"sources": ["a"]}, mode="full"), entry_of("every")], False)
    saved = file_json(project)
    assert saved["version"] == 2 and [e["scope"] for e in saved["entries"]] == [{"sources": ["a"], "categories": []}, "all"]
    assert (saved["every"], saved["at"]) == ("24h", "09:00") and saved["next"] == min(e["next"] for e in saved["entries"])
    assert saved["entries"][0]["next"].endswith("T09:00:00") and saved["entries"][1]["next"] == clock.after(hours=3)
    for entries in ([], [entry_of(days=["mon", "wed"], at="07:15")], [entry_of("every", hours=5)], [entry_of("every", hours=2)],
                    [entry_of(days=["mon", "tue", "wed", "thu", "fri"])], [entry_of(on=False), entry_of("every", hours=12)]):
        autosync.change_entries(project, entries, False)
        data = file_json(project)
        assert old_checked(data) is not None, entries
        assert autosync.read(project)[1] is False and autosync.read(project)[0]["entries"] == data["entries"]
    last = old_checked(file_json(project))
    assert (last["every"], last["hours"]) == ("12h", None)
    for every, expected in ((1, "1h"), (24, "custom")):
        autosync.change_entries(project, [entry_of("every", hours=every)], False)
        assert old_checked(file_json(project))["every"] == expected


def test_an_older_app_that_saves_its_own_schedule_replaces_the_entries(tmp_path, clock):
    project = made(tmp_path, clock)
    autosync.change_entries(project, [entry_of(), entry_of(at="18:00")], False)
    data = file_json(project)
    assert len(autosync.read(project)[0]["entries"]) == 2
    older = old_checked(data)  # the old app saves "every 6 hours", and keeps keys it does not know
    older.update(every="6h", at=None, next=clock.after(hours=6))
    autosync.write(project, {**older, "entries": data["entries"]})
    shown = autosync.view(project)
    assert "entries" not in autosync.read(project)[0]
    [one] = shown["entries"]
    assert (one["legacy"], one["kind"], one["hours"], one["next"]) == (True, "every", 6, clock.after(hours=6))
    # the same entries with matching keys are trusted
    autosync.change_entries(project, [entry_of()], False)
    assert len(autosync.read(project)[0]["entries"]) == 1


def test_a_changed_file_that_cannot_be_trusted_is_damaged(tmp_path, clock):
    project = made(tmp_path, clock)
    autosync.change_entries(project, [entry_of()], False)
    good = file_json(project)
    for bad in ({**good, "entries": "x"}, {**good, "entries": [{"kind": "at"}]}, {**good, "entries": [good["entries"][0]] * 2},
                {**good, "entries": [{**good["entries"][0], "kind": "every", "hours": 0}]},
                {**good, "entries": [{**good["entries"][0], "id": None}]}):
        autosync.write(project, bad)
        assert autosync.read(project) == (autosync.default(), True), bad


def test_saving_entries_is_checked_and_keeps_the_next_time_of_what_did_not_change(tmp_path, clock):
    project = made(tmp_path, clock)
    for bad in ([{"kind": "x"}], "no", [entry_of()] * 25):
        with pytest.raises(ValueError):
            autosync.change_entries(project, bad, False)
    with pytest.raises(ValueError):
        autosync.change_entries(project, [], "no")
    with pytest.raises(ValueError):
        autosync.change_entries(project, [], False, catch_up="yes")
    assert not autosync.file_of(project).exists()
    autosync.change_entries(project, [entry_of(), entry_of(at="21:00", on=False)], False, catch_up=False)
    first = autosync.read(project)[0]
    ids = [e["id"] for e in first["entries"]]
    assert first["catch_up"] is False and first["entries"][1]["next"] is None and first["history"] == []
    clock.pass_time(minutes=5)
    unchanged = [{**e, "next": "2000-01-01T00:00:00"} for e in first["entries"]]  # `next` from outside is ignored
    autosync.change_entries(project, unchanged, False)
    again = autosync.read(project)[0]
    assert again["entries"] == first["entries"] and again["catch_up"] is False  # not given: kept
    autosync.change_entries(project, [{**again["entries"][0], "at": "10:00"}, {**again["entries"][1], "on": True}], True)
    moved = autosync.read(project)[0]
    assert [e["id"] for e in moved["entries"]] == ids and moved["paused"] is True
    assert [e["next"][11:] for e in moved["entries"]] == ["10:00:00", "21:00:00"]
    autosync.change_entries(project, [], False)
    assert autosync.read(project)[0]["every"] == "off" and autosync.read(project)[0]["next"] is None


def test_the_old_body_replaces_entries_it_moves_and_leaves_the_others(tmp_path, clock):
    project = made(tmp_path, clock)
    autosync.change_entries(project, [entry_of(scope="changed", mode="full")], False)
    kept = file_json(project)["entries"]
    autosync.change(project, "24h", "09:00", True)  # what the card shows, and only pause changed
    assert file_json(project)["entries"] == kept and file_json(project)["paused"] is True
    autosync.change(project, "6h", None, False)
    data = file_json(project)
    assert "entries" not in data and data["every"] == "6h"
    assert autosync.view(project)["entries"][0]["legacy"] is True


def test_recording_a_run_moves_the_entries_it_merged_and_only_those(tmp_path, clock):
    project = made(tmp_path, clock)
    autosync.change_entries(project, [entry_of(at="09:00"), entry_of(at="09:00", days=["mon"]), entry_of(at="21:00")], False)
    ids = [e["id"] for e in autosync.read(project)[0]["entries"]]
    clock.pass_time(days=2)
    autosync.record(project, "ok", "", "2026-12-11T00:00:00", {"tables": 1}, scheduled_at="2026-12-11T09:00:00",
                    entries=ids[:2], note="예약 2건을 합쳐 실행")
    data = autosync.read(project)[0]
    [run] = data["history"]
    assert (run["scheduled_at"], run["entries"], run["note"]) == ("2026-12-11T09:00:00", ids[:2], "예약 2건을 합쳐 실행")
    nexts = [e["next"] for e in data["entries"]]
    assert nexts[0] > clock.after() and nexts[1] > clock.after()
    assert nexts[2].endswith("T21:00:00") and nexts[2] < clock.after()  # not in the run: left as it was
    assert data["next"] == min(nexts)
    autosync.record(project, "yielded", autosync.YIELDED, "2026-12-11T00:00:00", entries=ids[:1])
    data = autosync.read(project)[0]
    assert data["entries"][0]["next"] == clock.after(minutes=15) and data["yields"] == 1
    autosync.record(project, "ok", "", "2026-12-11T00:00:00")  # an older caller: no keys, no entries moved
    assert set(autosync.read(project)[0]["history"][-1]) == {"started_at", "ended_at", "result", "reason", "stats"}


def test_a_hand_written_entry_without_a_time_is_given_one(server, clock, syncs):
    c = server
    project = Project(c.workspace / "shop")
    autosync.write(project, {**autosync.default(), "every": "1h", "entries": [{**entry_of("every", hours=1), "id": "e0000abcd", "next": None}],
                             "next": None})
    c.tick()
    assert autosync.read(project)[0]["entries"][0]["next"] == clock.after(hours=1) and syncs.calls == []
