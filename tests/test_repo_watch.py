"""Repository analytics, near real time (design repo-analytics section 4 and the matrix of 3.3):
who polls, who starts the job, who publishes, and who gives way. Offline: every remote is made in
tmp_path and served as file://; the clock is patched; the real `askdb repo` and `askdb sync
--publish` run where a test is about the whole cycle, and stand-ins elsewhere."""
import asyncio
import datetime as dt
import hashlib
import json
import os
import socket
import stat
import sys
import threading
import time
from types import SimpleNamespace

import duckdb
import pytest

from conftest import vanished
from gitfix import Remote
from askdb import autosync, config, model, repo_git, repo_publish, repo_store, repo_sync, repo_watch, sources, web
from askdb.config import Project

PORT, TOKEN = 4747, "t" * 24
SECRET = "https://example.test/acme/shop.git"
SLEEPER = """
import os, pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path(sys.argv[1]).write_text(f"{os.getpid()} {child.pid}")
time.sleep(60)
"""


@pytest.fixture(autouse=True)
def own_git_config(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


class Clock:
    def __init__(self):
        self.at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)

    def __call__(self):
        return self.at

    def pass_time(self, **amount):
        self.at += dt.timedelta(**amount)

    def iso(self, **amount):
        return repo_watch.stamp(self.at + dt.timedelta(**amount))


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(repo_watch, "now", clock)
    return clock


@pytest.fixture
def shop(tmp_path) -> Remote:
    remote = Remote(tmp_path)
    remote.commit({"src/app.py": "a\nb\n", "README.md": "# shop\n"}, "first")
    remote.commit({"src/app.py": "a\nb\nc\n"}, "second")
    remote.push_all()
    return remote


def make(tmp_path, url, names=("shop",), analytics=True) -> Project:
    project = Project(tmp_path / "proj")
    project.init()
    entries = []
    for name in names:
        entry = {"name": name, "type": "github", "url": url, "dir": name}
        if analytics:
            entry["analytics"] = {}
        entries.append(entry)
    project.save({"sources": entries})
    return project


def source_of(project, name="shop") -> dict:
    return next(s for s in project.load()["sources"] if s["name"] == name)


def fake(project) -> tuple:
    """(ctx, hub, found): the parts of the server that `repo_watch` uses."""
    hub = web.Hub()
    ctx = SimpleNamespace(repo={"poll": None}, hubs={project.root.name: hub}, run_sync=web.run_sync,
                          new_sync_state=web.new_sync_state, project_names=lambda: [project.root.name],
                          open_named=lambda name: (name, project, hub))
    return ctx, hub, [(project, hub)]


def put(project, source, **fields) -> None:
    repo_watch.write_watch(project, source, {**repo_watch._blank(), **fields})


def got(project, source="shop") -> dict:
    return repo_watch.read_watch(project, source_of(project, source))


async def finished(ctx, hub=None, timeout=90) -> None:
    """Until no poll, no job and no publish is running."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        poll = ctx.repo["poll"]
        if ((poll is None or poll.done()) and not any(h.repo.get("job") or h.sync["running"]
                                                      for h in ctx.hubs.values())):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("still running")


async def ticks(ctx, found, done, timeout=120) -> None:
    """The scheduler: passes until `done()`."""
    end = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < end, "the cycle never ended"
        await repo_watch.tick(ctx, found)
        await asyncio.sleep(0.1)
    await finished(ctx)


def counting(monkeypatch, result="same", wait: threading.Event | None = None) -> list:
    """Replaces `poll`: records the source names; waits for `wait`; answers `result`."""
    calls = []

    def poll(project, source):
        calls.append(source["name"])
        if wait is not None:
            assert wait.wait(30)
        return result(source) if callable(result) else result

    monkeypatch.setattr(repo_watch, "poll", poll)
    return calls


# --- 1 due -----------------------------------------------------------------------------------------

def test_a_source_is_due_when_its_next_at_has_come(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET)
    calls = counting(monkeypatch)
    ctx, hub, found = fake(project)

    async def go():
        repo_watch.poll_pass(ctx, found)  # no watch.json: due
        await finished(ctx)
        assert calls == ["shop"]
        data = got(project)
        assert (data["result"], data["fails"], data["interval"]) == ("same", 0, 10)
        assert data["next_at"] == clock.iso(minutes=10) and data["checked_at"] == clock.iso()

        clock.pass_time(minutes=9)
        repo_watch.poll_pass(ctx, found)
        assert ctx.repo["poll"].done() and calls == ["shop"]  # not yet: the old task, no new one
        clock.pass_time(minutes=1)
        repo_watch.poll_pass(ctx, found)
        await finished(ctx)
        assert calls == ["shop", "shop"]

    asyncio.run(go())
    put(project, source_of(project), next_at=None)  # a source switched off is not polled at all
    project.save({"sources": [{**source_of(project), "analytics": {"watch": None}}]})
    assert repo_watch.sources_of(project) == []


# --- 2 one poll at a time --------------------------------------------------------------------------

def test_one_poll_at_a_time_over_the_whole_server(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET, names=("one", "two"))
    release = threading.Event()
    calls = counting(monkeypatch, wait=release)
    ctx, hub, found = fake(project)
    put(project, source_of(project, "two"), next_at=clock.iso(minutes=-30))  # the more overdue one first
    put(project, source_of(project, "one"), next_at=clock.iso(minutes=-5))

    async def go():
        await repo_watch.tick(ctx, found)
        first = ctx.repo["poll"]
        await asyncio.sleep(0.2)  # the thread is inside poll
        await repo_watch.tick(ctx, found)
        await repo_watch.tick(ctx, found)
        assert ctx.repo["poll"] is first and not first.done() and calls == ["two"]
        release.set()
        await finished(ctx)
        await repo_watch.tick(ctx, found)  # only now the other one
        await finished(ctx)
        assert calls == ["two", "one"]

    asyncio.run(go())


def test_a_poll_that_takes_too_long_fails_and_shutdown_cancels_a_poll(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET)
    release = threading.Event()
    counting(monkeypatch, wait=release)
    monkeypatch.setattr(repo_watch, "POLL_LIMIT", 0.2)
    ctx, hub, found = fake(project)

    async def go():
        repo_watch.poll_pass(ctx, found)
        await finished(ctx)
        data = got(project)
        assert (data["result"], data["fails"], data["interval"]) == ("failed", 1, 20)
        assert data["next_at"] == clock.iso(minutes=20)
        monkeypatch.setattr(repo_watch, "POLL_LIMIT", 30)
        clock.pass_time(minutes=20)
        repo_watch.poll_pass(ctx, found)
        task = ctx.repo["poll"]
        await asyncio.sleep(0.1)
        await repo_watch.shutdown(ctx)
        assert task.cancelled() and got(project)["fails"] == 1  # nothing recorded for a cancelled poll
        release.set()

    asyncio.run(go())


# --- 3 and 4: the real cycle ----------------------------------------------------------------------

def test_unchanged_heads_start_no_job(tmp_path, shop, clock):
    project = make(tmp_path, shop.url)
    ctx, hub, found = fake(project)

    async def go():
        assert repo_watch.start_job(ctx, project, hub, "shop")
        await finished(ctx)
        status = repo_store.read_status(repo_store.paths(project, source_of(project)))
        assert status["state"] == "ready" and status["complete"] is True
        assert repo_watch.poll(project, source_of(project)) == "same"
        clock.pass_time(minutes=11)
        repo_watch.poll_pass(ctx, found)
        await finished(ctx)
        assert "job" not in hub.repo and got(project)["result"] == "same"

        shop.commit({"new.txt": "x\n"}, "third")
        shop.push("main")
        assert repo_watch.poll(project, source_of(project)) == "changed"

    asyncio.run(go())


def cycle_project(tmp_path, shop):
    """A built warehouse made before `analytics:` was switched on, as in a project of before."""
    project = make(tmp_path, shop.url, analytics=False)
    model.sync(project)
    project.save({"sources": [{**source_of(project), "analytics": {}}]})
    return project


def test_a_change_starts_the_job_and_then_a_publish(tmp_path, shop, clock):
    project = cycle_project(tmp_path, shop)
    ctx, hub, found = fake(project)
    p = repo_store.paths(project, source_of(project))
    before = hashlib.sha256(project.warehouse.read_bytes()).hexdigest()
    seen = []

    async def go():
        async def watching():
            while True:
                job = hub.repo.get("job")
                if job and job["proc"] is not None:
                    seen.append(job)
                await asyncio.sleep(0.02)

        spy = asyncio.create_task(watching())
        await ticks(ctx, found, lambda: p.published.is_file() and not hub.sync["running"])
        spy.cancel()

    asyncio.run(go())
    assert seen and seen[0]["source"] == "shop"  # the job was in hub.repo, not in hub.sync
    status = repo_store.read_status(p)
    published = json.loads(p.published.read_text("utf-8"))
    assert status["state"] == "ready" and published["snapshot_id"] == status["snapshot_id"]
    assert repo_publish.stale_sources(project) == []
    assert hashlib.sha256(project.warehouse.read_bytes()).hexdigest() != before
    assert got(project)["result"] == "changed"
    assert hub.repo["toast"]["text"] == f"새 커밋 {status['new_commits']}개 반영" and status["new_commits"] == 2
    assert autosync.read(project)[0]["history"] == []  # a publish is not an automatic sync
    assert "job" not in hub.repo and not hub.sync["running"] and hub.sync["kind"] == "publish"
    rows = duckdb.connect(str(project.warehouse), read_only=True).execute(
        "SELECT count(*) FROM model.git_commits").fetchone()
    assert rows == (2,)


def test_no_socket_listens_during_a_cycle(tmp_path, shop, clock, monkeypatch):
    def boom(self, *args):
        raise AssertionError("a listening socket")

    project = cycle_project(tmp_path, shop)
    ctx, hub, found = fake(project)
    p = repo_store.paths(project, source_of(project))
    with asyncio.Runner() as runner:
        runner.get_loop()  # on Windows a new loop listens on loopback to make its own socket pair
        monkeypatch.setattr(socket.socket, "listen", boom)
        runner.run(ticks(ctx, found, lambda: p.published.is_file() and not hub.sync["running"]))
    assert hub.sync["error"] is None and repo_publish.stale_sources(project) == []


# --- 5 backoff and 6 authentication -----------------------------------------------------------------

def test_backoff_doubles_to_an_hour_and_resets(tmp_path, clock):
    project = make(tmp_path, SECRET)
    source = source_of(project)
    seen = []
    for _ in range(6):
        data = repo_watch.record(project, source, "failed")
        seen.append((data["interval"], data["fails"]))
        assert data["next_at"] == clock.iso(minutes=data["interval"])
        clock.pass_time(minutes=data["interval"])
    assert seen == [(20, 1), (40, 2), (60, 3), (60, 4), (60, 5), (60, 6)]
    clock.pass_time(hours=24)
    data = repo_watch.record(project, source, "failed")  # an hour later it is still polled, hourly
    assert data["interval"] == 60 and data["next_at"] == clock.iso(minutes=60)
    failing = got(project)["failing_since"]
    assert failing is not None and failing < clock.iso(hours=-24)  # shown as "하루 동안 확인하지 못했습니다"
    data = repo_watch.record(project, source, "same")
    assert (data["fails"], data["interval"], data["failing_since"], data["auth"]) == (0, 10, None, False)
    assert repo_watch.record(project, source, "failed")["interval"] == 20  # a new streak starts again


def test_an_authentication_failure_stops_polling_until_check_now(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET)
    calls = counting(monkeypatch, result="auth")
    ctx, hub, found = fake(project)

    async def go():
        repo_watch.poll_pass(ctx, found)
        await finished(ctx)
        data = got(project)
        assert (data["auth"], data["result"], data["next_at"]) == (True, "auth", None)
        clock.pass_time(days=3)
        await repo_watch.tick(ctx, found)
        await finished(ctx)
        assert calls == ["shop"]
        again = repo_watch.check_now(project, "shop")
        assert again["auth"] is False and again["next_at"] == clock.iso()
        monkeypatch.setattr(repo_watch, "poll", lambda project, source: "same")
        await repo_watch.tick(ctx, found)
        await finished(ctx)
        assert got(project)["result"] == "same" and got(project)["auth"] is False

    asyncio.run(go())


def test_poll_classifies_git_failures_and_keeps_their_text_away(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET)
    source = source_of(project)

    def failing(text):
        def remote_heads(url, names=None):
            raise RuntimeError(text)
        return remote_heads

    for text, expected in (("git ls-remote 실패: fatal: Authentication failed for 'https://example.test/x'", "auth"),
                           ("git ls-remote 실패: fatal: could not read Username for 'https://example.test'", "auth"),
                           ("git ls-remote 실패: Could not resolve host: example.test", "failed"),
                           ("git ls-remote 시간 초과(30초)", "failed")):
        monkeypatch.setattr(repo_git, "remote_heads", failing(text))
        # a snapshot that is complete, so that the network is asked
        p = repo_store.paths(project, source)
        p.data.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(str(p.snapshot))
        con.execute("CREATE OR REPLACE TABLE git_branches(branch VARCHAR, head_sha VARCHAR)")
        con.close()
        repo_store.write_status(p, state="ready", complete=True)
        assert repo_watch.poll(project, source) == expected
        repo_watch.record(project, source, expected)
        stored = repo_watch.watch_path(project, source).read_text("utf-8")
        assert "example" not in stored and "Authentication" not in stored and "://" not in stored


# --- 7 catch-up and the first pass ------------------------------------------------------------------

def test_the_first_pass_is_early_and_a_long_closed_askdb_is_caught_up(tmp_path, clock, monkeypatch):
    order = []

    async def repo_tick(ctx, found):
        order.append("repo")

    async def auto_tick(ctx):
        order.append("auto")

    monkeypatch.setattr(repo_watch, "tick", repo_tick)
    monkeypatch.setattr(autosync, "tick", auto_tick)
    monkeypatch.setattr(web, "AUTO_EVERY", 30)
    ctx = SimpleNamespace(project_names=lambda: [], open_named=None)

    async def scheduler(first, repo_first):
        monkeypatch.setattr(web, "AUTO_FIRST", first)
        monkeypatch.setattr(repo_watch, "FIRST", repo_first)
        order.clear()
        task = asyncio.create_task(web.run_scheduler(ctx))
        await asyncio.sleep(first * 0.6 + 0.05 if first else 0.1)
        early = list(order)
        await asyncio.sleep(first * 0.8 + 0.1)
        task.cancel()
        return early, list(order)

    assert asyncio.run(scheduler(0.5, 0.1)) == (["repo"], ["repo", "auto"])
    assert asyncio.run(scheduler(0, 0.1)) == (["auto"], ["auto"])  # autosync's own start comes first

    monkeypatch.undo()  # the real tick, and a watch.json from before askdb was closed
    clock2 = Clock()
    monkeypatch.setattr(repo_watch, "now", clock2)
    project = make(tmp_path, SECRET)
    put(project, source_of(project), checked_at="2024-01-01T00:00:00Z", next_at="2024-01-01T00:10:00Z", fails=0)
    calls = counting(monkeypatch)
    ctx, hub, found = fake(project)

    async def first_pass():
        await repo_watch.pass_once(ctx)
        await finished(ctx)

    asyncio.run(first_pass())
    assert calls == ["shop"] and got(project)["next_at"] == clock2.iso(minutes=10)


# --- 9 one job per server ---------------------------------------------------------------------------

def test_one_job_per_server(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET, names=("one", "two"))
    pids = tmp_path / "pids"
    monkeypatch.setattr(repo_watch, "command", lambda project, name, reset: [sys.executable, "-c", SLEEPER, str(pids)])
    ctx, hub, found = fake(project)
    other = web.Hub()
    ctx.hubs["elsewhere"] = other

    async def go():
        assert repo_watch.start_job(ctx, project, hub, "one") is True
        # the slot is taken before the process exists: nobody else can start in the same turn
        assert hub.repo["job"]["proc"] is None
        assert repo_watch.start_job(ctx, project, hub, "two") is False
        assert repo_watch.start_job(ctx, project, other, "two") is False
        for _ in range(200):
            if pids.exists() and hub.repo["job"]["proc"] is not None:
                break
            await asyncio.sleep(0.05)
        assert repo_watch.view(project, "one", hub)["running"] is True
        assert repo_watch.view(project, "two", hub)["running"] is False
        assert await repo_watch.stop_job(hub) is True
        await finished(ctx)
        assert await repo_watch.stop_job(hub) is False
        assert repo_watch.start_job(ctx, project, other, "two") is True  # free again
        await repo_watch.stop_job(other)
        await finished(ctx)

    asyncio.run(go())
    for pid in map(int, pids.read_text().split()):
        assert vanished(pid)


# --- 10 shutdown ------------------------------------------------------------------------------------

def test_leaving_the_server_ends_a_running_job_and_its_children(tmp_path, monkeypatch):
    project = make(tmp_path, SECRET)
    pids = tmp_path / "pids"
    monkeypatch.setattr(repo_watch, "command", lambda project, name, reset: [sys.executable, "-c", SLEEPER, str(pids)])
    (tmp_path / "ws").mkdir()
    app = web.create_app(tmp_path / "ws", PORT, TOKEN)

    async def go():
        async with app.router.lifespan_context(app):
            hub = app.state.hubs["proj"] = web.Hub()
            assert repo_watch.start_job(SimpleNamespace(hubs=app.state.hubs), project, hub, "shop")
            for _ in range(200):
                if pids.exists():
                    break
                await asyncio.sleep(0.05)
            assert pids.exists()
        return hub

    hub = asyncio.run(go())
    assert "job" not in hub.repo
    for pid in map(int, pids.read_text().split()):
        assert vanished(pid)


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell stand-in for git")
def test_stopping_a_job_makes_it_write_stopped(tmp_path, shop, monkeypatch):
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "git").write_text("#!/bin/sh\nexec sleep 60\n")
    (shim / "git").chmod((shim / "git").stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")  # the job inherits this
    project = make(tmp_path, shop.url)
    ctx, hub, found = fake(project)
    p = repo_store.paths(project, source_of(project))

    async def go():
        assert repo_watch.start_job(ctx, project, hub, "shop")
        for _ in range(300):  # the job is at its first git call
            if repo_store.read_status(p).get("state") == "fetching" and hub.repo["job"]["proc"] is not None:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)
        assert await repo_watch.stop_job(hub)
        await finished(ctx)

    asyncio.run(go())
    status = repo_store.read_status(p)
    assert (status["state"], status["message"]) == ("stopped", "중지했습니다.")
    assert "://" not in json.dumps(status)


# --- 11 a question cancels a publish ---------------------------------------------------------------

def stand_in(monkeypatch, calls):
    def command(root, pull, auto=False, quick=False, publish=False):
        calls.append({"auto": auto, "publish": publish})
        return [sys.executable, "-c", "import time; time.sleep(60)"]

    monkeypatch.setattr(web, "sync_command", command)


def waiting_warehouse(tmp_path, monkeypatch):
    project = make(tmp_path, SECRET)
    con = duckdb.connect(str(project.warehouse))
    con.execute("CREATE TABLE t AS SELECT 1 AS a")
    con.close()
    monkeypatch.setattr(repo_publish, "stale_sources", lambda project: ["shop"])
    monkeypatch.setattr(repo_watch, "poll_pass", lambda ctx, found: None)  # the publish half only
    return project


def test_a_question_cancels_a_publish_and_it_is_tried_again_later(tmp_path, monkeypatch):
    project = waiting_warehouse(tmp_path, monkeypatch)
    calls = []
    stand_in(monkeypatch, calls)
    ctx, hub, found = fake(project)
    before = hashlib.sha256(project.warehouse.read_bytes()).hexdigest()
    proc = []

    async def go():
        await repo_watch.tick(ctx, found)
        assert hub.sync["running"] and hub.sync["auto"] and hub.sync["kind"] == "publish"
        for _ in range(100):
            if hub.proc is not None:
                break
            await asyncio.sleep(0.05)
        proc.append(hub.proc)
        assert calls == [{"auto": True, "publish": True}]
        hub.last_ask = time.monotonic()
        await autosync.yield_to_person(hub)  # what `ask` does first
        assert not hub.sync["running"] and hub.sync["stopped_by"] == "yielded"
        assert 55 < hub.repo["hold_until"] - time.monotonic() <= 60
        await repo_watch.tick(ctx, found)  # held (and the question was just now)
        assert not hub.sync["running"] and len(calls) == 1
        hub.last_ask = time.monotonic() - 100
        await repo_watch.tick(ctx, found)  # still held
        assert not hub.sync["running"]
        hub.repo["hold_until"] = 0
        await repo_watch.tick(ctx, found)
        assert hub.sync["running"]
        await asyncio.sleep(0.2)  # the process is started by the task
        assert len(calls) == 2
        await autosync.make_way(hub)

    asyncio.run(go())
    assert proc[0].returncode is not None
    assert hashlib.sha256(project.warehouse.read_bytes()).hexdigest() == before
    assert not (project.root / "warehouse.duckdb.building").exists()
    assert autosync.read(project)[0]["history"] == [] and "toast" not in hub.repo


def test_a_publish_waits_for_a_quiet_moment(tmp_path, monkeypatch):
    project = waiting_warehouse(tmp_path, monkeypatch)
    stand_in(monkeypatch, [])
    ctx, hub, found = fake(project)

    async def go():
        hub.last_ask = time.monotonic() - 5
        await repo_watch.tick(ctx, found)
        assert not hub.sync["running"]  # a question 5 s ago
        hub.last_ask = time.monotonic() - 21
        async with hub.edit:
            await repo_watch.tick(ctx, found)
        assert not hub.sync["running"]  # a change to the project is being written
        hub.eval["running"] = True
        await repo_watch.tick(ctx, found)
        assert not hub.sync["running"]
        hub.eval["running"] = False
        hub.asks["c"] = object()
        await repo_watch.tick(ctx, found)
        assert not hub.sync["running"]  # an answer is being written
        del hub.asks["c"]
        other = web.Hub()
        other.sync = web.new_sync_state(running=True, auto=True)
        ctx.hubs["elsewhere"] = other
        from askdb import sync_queue
        monkeypatch.setattr(sync_queue, "cap", lambda: 1)
        await repo_watch.tick(ctx, found)
        assert not hub.sync["running"]  # the only slot is busy
        monkeypatch.setattr(sync_queue, "cap", lambda: 2)
        assert repo_watch.quiet(ctx, hub)  # the spare slot is available
        other.sync["kind"] = "publish"
        assert not repo_watch.quiet(ctx, hub)  # still at most one simultaneous publish
        other.sync["running"] = False
        await repo_watch.tick(ctx, found)
        assert hub.sync["running"]
        await repo_watch.tick(ctx, found)  # and never a second one
        await autosync.make_way(hub)

    asyncio.run(go())


def test_a_failed_publish_is_held_and_a_good_one_leaves_a_toast(tmp_path, monkeypatch, capsys):
    project = waiting_warehouse(tmp_path, monkeypatch)
    ctx, hub, found = fake(project)
    p = repo_store.paths(project, source_of(project))
    repo_store.write_status(p, state="ready", new_commits=3, complete=True)
    script = {"mode": "fail"}

    def command(root, pull, auto=False, quick=False, publish=False):
        code = ("import sys; sys.exit('git 실패: https://user:secret@example.test/x')" if script["mode"] == "fail" else
                "import json; print(json.dumps({'stage': 'done', 'stats': {'published': ['shop']}}))")
        return [sys.executable, "-c", code]

    monkeypatch.setattr(web, "sync_command", command)

    async def go():
        await repo_watch.tick(ctx, found)
        await finished(ctx)
        assert hub.sync["error"] and 290 < hub.repo["hold_until"] - time.monotonic() <= 300
        assert "toast" not in hub.repo
        script["mode"] = "ok"
        hub.repo["hold_until"] = 0
        await repo_watch.tick(ctx, found)
        await finished(ctx)

    asyncio.run(go())
    err = capsys.readouterr().err
    assert "[repo] 반영하지 못했습니다" in err and "secret" not in err and "Traceback" not in err
    assert hub.repo["toast"]["text"] == "새 커밋 3개 반영" and len(hub.repo["toast"]["id"]) == 32
    assert autosync.read(project)[0]["history"] == []


# --- 12 what the interface reads --------------------------------------------------------------------

def test_summary_and_view(tmp_path, clock):
    project = make(tmp_path, SECRET, names=("a", "b"))
    project.save({"sources": [source_of(project, "a"),
                              {**source_of(project, "b"), "analytics": {"watch": None}}]})
    a, b = source_of(project, "a"), source_of(project, "b")
    pa, pb = repo_store.paths(project, a), repo_store.paths(project, b)
    hub = web.Hub()

    def state(name, **fields):
        pa.data.mkdir(parents=True, exist_ok=True)
        pb.data.mkdir(parents=True, exist_ok=True)
        repo_store.write_status(pa if name == "a" else pb, **fields)

    assert repo_watch.summary(make_empty(tmp_path), None) == {}
    assert repo_watch.summary(project, hub) == {"repo": {"watching": 1, "pending": 0, "last": None, "state": "ready"}}

    state("a", state="ready", snapshot_id="s1", complete=True)
    pa.published.write_text(json.dumps({"snapshot_id": "s1", "published_at": "2026-12-12T01:00:00"}))
    state("b", state="ready", snapshot_id="s2", complete=True)
    pb.published.write_text(json.dumps({"snapshot_id": "s0", "published_at": "2026-12-11T01:00:00"}))
    found = repo_watch.summary(project, hub)["repo"]
    assert found == {"watching": 1, "pending": 1, "last": "2026-12-12T01:00:00", "state": "pending"}

    hub.repo["job"] = {"source": "a", "events": [{"stage": "repo", "phase": "fetch", "percent": 40}]}
    assert repo_watch.summary(project, hub)["repo"]["state"] == "running"  # running over pending
    state("a", state="limit")
    assert repo_watch.summary(project, hub)["repo"]["state"] == "limit"  # over running
    put(project, b, fails=2, result="failed")
    assert repo_watch.summary(project, hub)["repo"]["state"] == "failed"  # over limit
    put(project, b, auth=True, result="auth")
    assert repo_watch.summary(project, hub)["repo"]["state"] == "auth"  # worst of all

    shown = repo_watch.view(project, a, hub)
    assert set(shown) == {"status", "watch", "published", "running", "events", "pending"}
    assert shown["running"] is True and shown["events"] == hub.repo["job"]["events"] and shown["pending"] is False
    assert repo_watch.view(project, "b", None)["running"] is False
    assert repo_watch.view(project, "b", None)["watch"]["auth"] is True
    for text in (json.dumps(shown), json.dumps(repo_watch.view(project, "b", hub)),
                 json.dumps(repo_watch.summary(project, hub))):
        assert "example.test" not in text and "://" not in text

    (project.root / "project.yaml").write_text("sources: [\n", encoding="utf-8")  # broken: still no error
    assert repo_watch.summary(project, hub) == {}


def make_empty(tmp_path) -> Project:
    project = Project(tmp_path / "plain")
    project.init()
    project.save({"sources": [{"name": "docs", "type": "github", "url": SECRET, "dir": "docs"}]})
    return project


def test_progress_lines_are_cleaned():
    assert repo_watch.clean_event('{"stage": "repo", "phase": "fetch", "percent": 5, "url": "x"}') == {
        "stage": "repo", "phase": "fetch", "percent": 5}
    assert repo_watch.clean_event('{"stage": "repo", "message": "from https://example.test/a"}') == {"stage": "repo"}
    assert repo_watch.clean_event("fatal: unable to access https://example.test/") is None
    assert repo_watch.clean_event('{"stage": "done", "stats": {"changed": true, "x": "https://a"}}') == {
        "stage": "done", "stats": {"changed": True}}


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell stand-in for git and SIGTERM")
def test_a_stopped_sync_leaves_no_git_behind(tmp_path, monkeypatch):
    import shutil
    import signal
    import subprocess

    remote = Remote(tmp_path)
    remote.commit({"a.py": "1\n"}, "first")
    remote.push_all()
    shim, pids = tmp_path / "bin", tmp_path / "pids"
    shim.mkdir()
    (shim / "git").write_text(
        "#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in clone|fetch) echo $$ >> '%s'; exec sleep 60;; esac; done\n"
        "exec '%s' \"$@\"\n" % (pids, shutil.which("git")))
    (shim / "git").chmod((shim / "git").stat().st_mode | stat.S_IXUSR)
    project = make(tmp_path, remote.url)
    env = {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "askdb", "sync", str(project.root)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        for _ in range(300):  # sync is at its first clone
            if pids.exists() and pids.read_text().strip():
                break
            time.sleep(0.1)
        assert pids.exists()
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=15)
        for pid in map(int, pids.read_text().split()):
            assert vanished(pid)
        assert proc.returncode != 0
    finally:
        if proc.poll() is None:
            proc.kill()
        for pid in map(int, pids.read_text().split()) if pids.exists() else ():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


# --- stopped stays stopped; a failed job backs off -------------------------------------------------

@pytest.mark.parametrize("state", ["stopped", "limit"])
def test_a_scheduled_pass_leaves_a_stopped_source_alone_but_check_resumes_it(tmp_path, clock, monkeypatch, state):
    project = make(tmp_path, SECRET)
    source = source_of(project)
    p = repo_store.paths(project, source)
    repo_store.write_status(p, state=state)
    put(project, source, next_at=clock.iso(minutes=-5))
    calls = counting(monkeypatch, result="changed")
    started = []
    monkeypatch.setattr(repo_watch, "start_job", lambda *a, **k: started.append(a[3]) or True)
    ctx, hub, found = fake(project)

    async def go():
        await repo_watch.tick(ctx, found)
        await finished(ctx)
        assert calls == [] and started == []
        assert await repo_watch.poll_now(ctx, project, hub, source) == "changed"  # the explicit check
        assert calls == ["shop"] and started == ["shop"]

    asyncio.run(go())


def test_a_failed_job_backs_the_source_off_and_a_good_one_clears_it(tmp_path, clock, monkeypatch):
    project = make(tmp_path, SECRET)
    source = source_of(project)
    p = repo_store.paths(project, source)
    monkeypatch.setattr(repo_watch, "command", lambda project, name, reset: [sys.executable, "-c", "pass"])
    ctx, hub, found = fake(project)

    async def run(state):
        repo_store.write_status(p, state=state)
        assert repo_watch.start_job(ctx, project, hub, "shop", watched=True)
        await finished(ctx)

    async def go():
        await run("failed")
        data = got(project)
        assert (data["fails"], data["interval"], data["result"]) == (1, 20, "failed")
        await run("failed")
        assert (got(project)["fails"], got(project)["interval"]) == (2, 40)
        await run("ready")
        assert (got(project)["fails"], got(project)["failing_since"]) == (0, None)

    asyncio.run(go())


def test_a_new_repository_is_analysed_from_the_start(tmp_path):
    project = Project(tmp_path / "ws" / "added")
    project.init()
    entry = sources.add(project, "https://github.example.test/o/r.git", verify=False, analytics=True)
    assert config.analytics(entry) == config.ANALYTICS_DEFAULTS  # every branch, full history, watched
    plain = sources.add(project, "https://github.example.test/o/s.git", verify=False)
    assert "analytics" not in plain
    assert sources.add(project, "https://github.example.test/o/t.git", verify=False, analytics=False)["analytics"] is False
    folder = tmp_path / "plain-folder"
    folder.mkdir()
    assert "analytics" not in sources.add(project, str(folder), analytics=True)


def test_branches_made_and_deleted_on_the_server_follow_on_refresh(tmp_path, shop, clock):
    project = make(tmp_path, shop.url)

    def stored():
        return set(repo_watch.stored_heads(repo_store.paths(project, source_of(project)).snapshot))

    repo_sync.run(project, source_of(project))
    before = stored()
    shop.checkout("main")
    shop.branch("topic/new")
    shop.commit({"new.py": "n\n"}, "on the new branch", branch="topic/new")
    shop.push("topic/new")
    assert repo_watch.poll(project, source_of(project)) == "changed"
    repo_sync.run(project, source_of(project))
    assert stored() == before | {"topic/new"}
    shop.delete_remote_branch("topic/new")
    assert repo_watch.poll(project, source_of(project)) == "changed"
    repo_sync.run(project, source_of(project))
    assert stored() == before


def test_repositories_of_an_earlier_version_are_adopted_once_and_a_declined_one_is_not(tmp_path):
    project = Project(tmp_path / "ws" / "old")
    project.init()
    repo = {"type": "github", "url": "https://github.example.test/o/r.git", "dir": "r"}
    project.save({"sources": [{"name": "old", **repo}, {"name": "off", **repo, "analytics": False},
                              {"name": "files", "type": "folder", "path": str(tmp_path)}]})
    os.utime(project.config_path, ns=(1_000_000_000_000, 1_000_000_000_000))
    assert sources.adopt_repositories(project) == ["old"]
    kept = {s["name"]: s.get("analytics", "-") for s in project.load()["sources"]}
    assert kept == {"old": {}, "off": False, "files": "-"}
    assert project.config_path.stat().st_mtime_ns == 1_000_000_000_000  # not reported as out of date
    assert sources.adopt_repositories(project) == []
