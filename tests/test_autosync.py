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

from askdb import autosync, backup, model, osdep, sources, web, website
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
        self.mode, self.calls = "ok", []

    def command(self, root, pull, auto=False):
        self.calls.append((root.name, pull, auto))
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
    for bad in ("{", "[]", json.dumps({**good, "every": "2h"}), json.dumps({**good, "every": "24h"}),
                json.dumps({**good, "next": "2026-12-11T00:00:00+09:00"}), json.dumps({**good, "fails": "1"}),
                json.dumps({**good, "version": 2}), "[" * 100_000):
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
    assert settings(c) == {**autosync.default(), "damaged": False, "running": False}
    for data in ({}, {"every": "1h"}, {"every": "2h", "paused": False}, {"every": ["1h"], "paused": False},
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


def test_nothing_starts_while_the_project_is_in_use(server, clock, syncs, backups):
    c = server
    schedule(c)
    clock.pass_time(hours=2)
    found = hub(c)

    def refused(why):
        c.tick()
        assert syncs.calls == [] and settings(c)["history"] == [], why

    found.last_ask = time.monotonic() - autosync.ASK_QUIET + 5
    refused("a question four minutes ago")
    found.last_ask = float("-inf")
    found.asks["c"] = object()
    refused("answering")
    found.asks.clear()
    c.portal.call(found.edit.acquire)
    refused("editing")
    c.portal.call(found.edit.release)
    assert backups == []  # none of these is idle
    for name in ("backup", "eval", "wiki"):
        getattr(found, name)["running"] = True
        refused(name)
        getattr(found, name).clear()
    found.last_ask = time.monotonic() - autosync.ASK_QUIET - 1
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


def test_a_question_cancels_the_running_sync_and_is_answered(server, clock, syncs, gate):  # noqa: F811
    c = server
    schedule(c)
    warehouse = c.workspace / "shop" / "warehouse.duckdb"
    before = warehouse.read_bytes()
    pid, building = start_sleeping(c, clock, syncs)
    assert settings(c)["running"] and c.get(API).json()["busy"] == "sync"
    gate.opened = True
    cid = new_chat(c)
    assert ask(c, cid).status_code == 202
    assert answered(c, cid)["entries"][-1]["error"] is None
    assert gone(pid) and not building.exists() and warehouse.read_bytes() == before
    data = settings(c)
    [run] = data["history"]
    assert (run["result"], run["reason"], run["stats"]) == ("yielded", autosync.YIELDED, None)
    assert (data["next"], data["yields"], data["fails"], data["running"]) == (clock.after(minutes=15), 1, 0, False)


def test_yields_are_counted_until_a_sync_succeeds(server, clock, syncs, gate):  # noqa: F811
    c = server
    schedule(c)
    gate.opened = True
    for expected in (1, 2, 3):
        hub(c).last_ask = float("-inf")
        start_sleeping(c, clock, syncs)
        cid = new_chat(c)
        assert ask(c, cid).status_code == 202
        answered(c, cid)
        assert settings(c)["yields"] == expected
    later = (clock.now + dt.timedelta(minutes=1)).timestamp()
    warehouse = c.workspace / "shop" / "warehouse.duckdb"
    kept = warehouse.stat().st_mtime
    os.utime(warehouse, (later, later))  # synced by hand afterwards: the row is broken
    assert settings(c)["yields"] == 0
    os.utime(warehouse, (kept, kept))
    hub(c).last_ask = float("-inf")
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


def test_one_automatic_sync_in_the_whole_server(server, clock, syncs):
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
    assert model.sync(project)["tables"] > 0 and project.warehouse.read_bytes() != before  # by hand, as before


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
