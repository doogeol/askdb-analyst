"""Automatic sync v2, admission (askdb/sync_queue.py) and the scheduler pass that uses it: several
projects at once under a cap, one run for entries due together, a limit on one server, memory,
backups and reports that never wait for a sync, and the clock that wakes the pass."""
import asyncio
import datetime as dt
import shutil
import threading
import time
from collections import Counter

import pytest

from askdb import autosync, backends, backup, categories, keepsession_run, reports, sync_plan, sync_queue, web
from askdb.config import Project
from test_autosync import (API, FAKE, Clock, Syncs, backups, clock, hub, server, settings, syncs)  # noqa: F401
from test_web import copied, post, synced, until, wait_idle  # noqa: F401


def candidate(name, due="2026-12-18T09:00:00", since="2026-12-18T09:00:00", skipped=0, hosts=()):
    return sync_queue.Candidate(name, due, since, skipped, frozenset(hosts))


# --- admission, as a function ------------------------------------------------------------------------------

def test_the_order_is_starved_then_oldest_due_then_longest_waiting_then_a_fixed_hash():
    starved = candidate("z", due="2026-12-18T09:05:00", skipped=3)
    older = candidate("y", due="2026-12-18T08:59:00")
    waited = candidate("x", since="2026-12-18T08:00:00")
    plain = candidate("w")
    assert [c.name for c in sync_queue.order([plain, waited, older, starved])] == ["z", "y", "x", "w"]
    ties = [candidate(name) for name in "abcdefgh"]
    first = [c.name for c in sync_queue.order(ties)]
    assert first == [c.name for c in sync_queue.order(list(reversed(ties)))]  # the same whatever the order given
    assert sorted(first) == list("abcdefgh") and first != sorted(first)  # a hash, not the alphabet


def test_the_cap_and_the_memory_say_how_many_start():
    three = [candidate(name) for name in "abc"]
    started, waits = sync_queue.admit(three, 2, Counter(), 0, False)
    assert len(started) == 2 and list(waits.values()) == [(sync_queue.WHY_FULL, 0)]
    started, waits = sync_queue.admit(three, 1, Counter(), 1, False)
    assert len(started) == 1
    started, waits = sync_queue.admit(three, 0, Counter(), 2, False)
    assert started == [] and {why for why, _ in waits.values()} == {sync_queue.WHY_FULL}
    started, waits = sync_queue.admit(three, 2, Counter(), 0, True)  # low memory: one, when nothing runs
    assert len(started) == 1 and {why for why, _ in waits.values()} == {sync_queue.WHY_MEMORY}
    started, waits = sync_queue.admit(three, 1, Counter(), 1, True)  # one runs already: none
    assert started == [] and {why for why, _ in waits.values()} == {sync_queue.WHY_MEMORY}


def test_one_server_takes_two_syncs_at_a_time_and_a_starved_run_keeps_it():
    a, b, c = (candidate(name, hosts=["git.example.com"]) for name in "abc")
    started, waits = sync_queue.admit([a, b, c], 3, Counter(), 0, False)
    assert len(started) == 2 and len(waits) == 1
    [(why, skipped)] = waits.values()
    assert why == "같은 서버(git.example.com)에 이미 2건이 동기화 중" and skipped == 1
    started, waits = sync_queue.admit([a], 3, Counter({"git.example.com": 2}), 2, False)  # a manual one counts as well
    assert started == [] and waits["a"][1] == 2
    other = candidate("o", hosts=["other.example.com"])
    started, _ = sync_queue.admit([candidate("p", hosts=["git.example.com"]), other], 3, Counter({"git.example.com": 2}), 0, False)
    assert started == [other]
    # a starved run that is refused reserves its servers: a later one that shares one is not slipped in
    starved = candidate("s", due="2026-12-18T09:30:00", skipped=3, hosts=["git.example.com", "site.example.com"])
    later = candidate("t", due="2026-12-18T09:31:00", hosts=["site.example.com"])
    free = candidate("u", due="2026-12-18T09:32:00", hosts=["free.example.com"])
    started, waits = sync_queue.admit([later, starved, free], 3, Counter({"git.example.com": 2}), 0, False)
    assert started == [free] and set(waits) == {"s", "t"} and waits["s"][1] == 4 and waits["t"][1] == 1


def test_hosts_come_from_git_and_website_sources_in_scope(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": [
        {"name": "a", "type": "github", "url": "https://GitHub.com/o/r", "dir": "a"},
        {"name": "b", "type": "github", "url": "git@git.corp.example:team/r.git", "dir": "b"},
        {"name": "c", "type": "github", "url": "ssh://git@git.corp.example:2222/team/r.git", "dir": "c"},
        {"name": "d", "type": "site", "url": "https://docs.example.com/x", "dir": "d"},
        {"name": "e", "type": "folder", "path": str(tmp_path)}]})
    assert sync_queue.hosts_of(project, ()) == {"github.com", "git.corp.example", "docs.example.com"}
    assert sync_queue.hosts_of(project, ["a", "e"]) == {"github.com"}
    assert sync_queue.hosts_of(project, ["e"]) == frozenset()
    assert [sync_queue.host_of(v) for v in (None, "", "owner/repo", "/tmp/x", "file:///tmp/x", "C:\\x")] == [None] * 6


def test_the_cap_is_one_to_four_and_two_when_unset_or_wrong(monkeypatch):
    for value, expected in ((None, 2), (1, 1), (4, 4), (3, 3), (0, 2), (5, 2), ("3", 2), (True, 2), (2.0, 2)):
        monkeypatch.setattr(backends, "load_settings", lambda value=value: ({} if value is None else {"autosync_concurrency": value}, None))
        assert sync_queue.cap() == expected, value

    def broken():
        raise OSError("x")

    monkeypatch.setattr(backends, "load_settings", broken)
    assert sync_queue.cap() == 2


def test_the_pass_sleeps_to_one_second_past_the_minute_and_wakes_early_not_twice_in_five_seconds(monkeypatch):
    assert web.until_next_minute(100.0) == 21.0 and web.until_next_minute(119.5) == pytest.approx(1.5)
    assert web.until_next_minute(120.0) == 61.0  # just after a boundary: the next one

    async def woken(last, gap):
        monkeypatch.setattr(web, "AUTO_WAKE_GAP", gap)
        queue = {"wake": asyncio.Event()}
        queue["wake"].set()
        began = time.monotonic()
        await web.next_pass(queue, last)
        return time.monotonic() - began, queue["wake"].is_set()

    monkeypatch.setattr(web, "AUTO_EVERY", 30)
    seconds, left = asyncio.run(woken(time.monotonic() - 100, 5))
    assert seconds < 0.5 and not left
    seconds, _ = asyncio.run(woken(time.monotonic(), 0.3))  # a pass just now: the early one is held back
    assert 0.25 <= seconds < 2

    async def idle():
        monkeypatch.setattr(web, "AUTO_EVERY", 0.2)
        queue = {"wake": asyncio.Event()}
        began = time.monotonic()
        await web.next_pass(queue, time.monotonic())
        return time.monotonic() - began

    assert 0.15 <= asyncio.run(idle()) < 2


def test_a_thread_can_wake_the_scheduler():
    async def main():
        queue = sync_queue.state(type("Ctx", (), {})())
        threading.Thread(target=sync_queue.wake_all).start()
        await asyncio.wait_for(queue["wake"].wait(), 2)

    asyncio.run(main())


# --- the scheduler pass --------------------------------------------------------------------------------------

def others(c, *names):
    """Copies of the shop project, each with its own folder."""
    for name in names:
        shutil.copytree(c.workspace / "shop", c.workspace / name, ignore=shutil.ignore_patterns("chats", "local"))
    return [Project(c.workspace / name) for name in ("shop", *names)]


def daily(project, at="09:00", **extra):
    autosync.change_entries(project, [{"kind": "at", "days": list(sync_plan.DAYS), "at": at, **extra}], False)


def at_nine(clock):
    """The clock a minute before 09:00 (the entries are saved then) and a function that moves it to 09:00:00."""
    clock.now = clock.now.replace(hour=8, minute=59, second=0)

    def arrive():
        clock.now = clock.now.replace(hour=9, minute=0, second=0)

    return arrive


def started(c, names):
    """Names whose sync process is running: they leave their half-built file behind."""
    return [name for name in names if (c.workspace / name / "warehouse.duckdb.building").exists()]


def stop_all(c, names):
    for name in names:
        post(c, f"/api/projects/{name}/sync/cancel")
        wait_idle(c, f"/api/projects/{name}")


def test_two_projects_due_at_nine_start_in_one_pass_with_the_scheduled_time(server, clock, syncs):
    c = server
    projects = others(c, "other")
    arrive = at_nine(clock)
    for project in projects:
        daily(project)
    arrive()
    syncs.mode = "sleep"
    c.tick()
    until(lambda: len(started(c, ["shop", "other"])) == 2, "both syncs")
    assert sorted(call[0] for call in syncs.calls) == ["other", "shop"]
    for name in ("shop", "other"):
        state = hub(c, name).sync
        assert state["scheduled_at"] == clock.now.isoformat(timespec="seconds") and state["auto"] and state["running"]
    stop_all(c, ["shop", "other"])
    [run] = settings(c)["history"]
    assert run["scheduled_at"] == clock.now.isoformat(timespec="seconds") and run["result"] == "cancelled"


def test_cap_one_queues_the_second_and_a_new_cap_applies_at_the_next_pass(server, clock, syncs, monkeypatch):
    c = server
    projects = others(c, "other")
    arrive = at_nine(clock)
    for project in projects:
        daily(project)
    arrive()
    monkeypatch.setattr(sync_queue, "cap", lambda: 1)
    syncs.mode = "sleep"
    c.tick()
    until(lambda: started(c, ["shop", "other"]), "a sync")
    assert len(syncs.calls) == 1
    queue = c.app.state.ctx.autoq
    [(name, item)] = queue["waiting"].items()
    assert name != syncs.calls[0][0] and item["why"] == sync_queue.WHY_FULL and item["skipped"] == 0
    assert item["due"] == clock.now.isoformat(timespec="seconds") and item["note"] is None
    shown = c.portal.call(lambda: sync_queue.overview(c.app.state.ctx))
    assert shown["concurrency"] == 1 and shown["memory_low"] is False
    assert [w["project"] for w in shown["waiting"]] == [name] and [r["project"] for r in shown["running"]] == [syncs.calls[0][0]]
    assert sorted(p["project"] for p in shown["projects"]) == ["other", "shop"]
    assert autosync.view(projects[0] if name == "shop" else projects[1], c.app.state.ctx)["waiting"]["why"] == sync_queue.WHY_FULL
    monkeypatch.setattr(sync_queue, "cap", lambda: 2)
    c.tick()
    until(lambda: len(started(c, ["shop", "other"])) == 2, "the second sync")
    assert queue["waiting"] == {}
    stop_all(c, ["shop", "other"])


def test_low_memory_allows_one_sync_and_none_beside_a_running_one(server, clock, syncs, monkeypatch):
    c = server
    projects = others(c, "other", "third")
    arrive = at_nine(clock)
    for project in projects:
        daily(project)
    arrive()
    monkeypatch.setattr(keepsession_run, "low_memory", lambda: True)
    syncs.mode = "sleep"
    c.tick()
    until(lambda: started(c, ["shop", "other", "third"]), "a sync")
    assert len(syncs.calls) == 1
    waiting = c.app.state.ctx.autoq["waiting"]
    assert len(waiting) == 2 and {w["why"] for w in waiting.values()} == {sync_queue.WHY_MEMORY}
    assert c.portal.call(lambda: sync_queue.overview(c.app.state.ctx))["memory_low"] is True
    c.tick()
    assert len(syncs.calls) == 1  # still one
    monkeypatch.setattr(keepsession_run, "low_memory", lambda: False)
    c.tick()
    until(lambda: len(started(c, ["shop", "other", "third"])) == 2, "up to the cap")
    assert len(syncs.calls) == 2  # the cap of two, memory is back
    stop_all(c, [call[0] for call in syncs.calls])


def with_github(project, url="https://git.example.com/team/repo"):
    project.save({"sources": [{"name": "docs", "type": "github", "url": url, "dir": "docs"}]})


def test_one_server_takes_two_syncs_and_the_third_waits_and_counts(server, clock, syncs, monkeypatch):
    c = server
    projects = others(c, "two", "three")
    for project in projects:
        with_github(project)
    arrive = at_nine(clock)
    for project in projects:
        daily(project)
    arrive()
    monkeypatch.setattr(sync_queue, "cap", lambda: 4)
    syncs.mode = "sleep"
    c.tick()
    until(lambda: len(started(c, ["shop", "two", "three"])) == 2, "two syncs")
    assert len(syncs.calls) == 2
    [(name, item)] = c.app.state.ctx.autoq["waiting"].items()
    assert item["why"] == "같은 서버(git.example.com)에 이미 2건이 동기화 중" and item["skipped"] == 1
    c.tick()
    assert c.app.state.ctx.autoq["waiting"][name]["skipped"] == 2 and len(syncs.calls) == 2
    assert sorted(hub(c, n).sync["hosts"] for n in ("shop", "two", "three") if hub(c, n).sync["running"]) == [["git.example.com"]] * 2
    stop_all(c, [call[0] for call in syncs.calls])
    syncs.mode = "ok"
    c.tick()
    until(lambda: len(syncs.calls) == 3, "the third one, when a place is free")
    wait_idle(c, f"/api/projects/{name}")
    assert len(syncs.calls) == 3  # a child without a pin must not trigger a chain of follow-ups


def test_a_manual_sync_counts_against_the_server_too(server, clock, syncs, monkeypatch):
    c = server
    projects = others(c, "two", "three")
    for project in projects:
        with_github(project)
    arrive = at_nine(clock)
    for project in projects[1:]:
        daily(project)
    arrive()
    monkeypatch.setattr(sync_queue, "cap", lambda: 4)
    syncs.mode = "sleep"
    assert post(c, f"{API}/sync").status_code == 202  # by hand, in the first project
    until(lambda: started(c, ["shop"]), "the manual sync")
    assert hub(c).sync["hosts"] == ["git.example.com"] and not hub(c).sync.get("auto")
    c.tick()
    until(lambda: started(c, ["two", "three"]), "one automatic sync")
    time.sleep(0.2)
    assert len(started(c, ["two", "three"])) == 1  # 1 manual + 1 automatic: the server has two
    stop_all(c, ["shop", *[call[0] for call in syncs.calls[1:]]])


def test_a_publish_does_not_hold_up_the_syncs_of_other_projects(server, clock, syncs, monkeypatch):
    c = server
    projects = others(c, "other")
    daily(projects[1], "09:00")
    arrive = at_nine(clock)
    daily(projects[1])
    arrive()
    monkeypatch.setattr(sync_queue, "cap", lambda: 1)
    publishing = hub(c)
    publishing.sync = web.new_sync_state(running=True, auto=True, kind="publish")
    syncs.mode = "sleep"
    try:
        c.tick()
        until(lambda: started(c, ["other"]), "the sync beside a publish")
    finally:
        publishing.sync["running"] = False
    stop_all(c, ["other"])


def test_reports_and_backups_go_first_and_a_backup_holds_its_own_projects_sync_for_a_moment(server, clock, syncs, monkeypatch):
    c = server
    projects = others(c, "other")
    arrive = at_nine(clock)
    for project in projects:
        daily(project)
    arrive()
    order = []
    monkeypatch.setattr(reports, "tick", lambda ctx, found: order.append("reports"))

    async def auto_pass(ctx, project, hub_):
        order.append("backup " + project.root.name)
        if project.root.name == "shop" and "backup shop" not in order[:-1]:  # a backup begins in this pass
            hub_.backup.update(running=True)

    monkeypatch.setattr(backup, "auto_pass", auto_pass)
    real = syncs.command

    def command(root, pull, auto=False, **kwargs):
        order.append("sync " + root.name)
        return real(root, pull, auto, **kwargs)

    monkeypatch.setattr(web, "sync_command", command)
    syncs.mode = "sleep"
    c.tick()
    until(lambda: started(c, ["other"]), "the other project's sync")
    assert order[0] == "reports" and order.index("sync other") > max(order.index("backup shop"), order.index("backup other"))
    assert c.app.state.ctx.autoq["waiting"]["shop"]["why"] == sync_queue.WHY_BACKUP and "sync shop" not in order
    hub(c).backup.clear()  # the backup ended
    c.tick()
    until(lambda: started(c, ["shop"]), "the sync that waited for the backup")
    stop_all(c, ["shop", "other"])


def test_two_entries_at_one_time_run_once_with_the_scopes_together(server, clock, syncs):
    c = server
    [project] = others(c)
    names = categories.names(project)
    assert names
    node, _ = categories.create(project, "묶음")
    categories.assign(project, names[0], node["id"])
    arrive = at_nine(clock)
    autosync.change_entries(project, [
        {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00", "scope": {"categories": [node["id"]]}},
        {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00", "scope": {"sources": ["gone"]}, "mode": "full"},
        {"kind": "at", "days": ["mon"], "at": "03:00"}], False)
    arrive()
    syncs.mode = "ok"
    c.tick()
    wait_idle(c)
    assert len(syncs.calls) == 1
    kwargs = syncs.kwargs[0]
    assert kwargs["only"] == (names[0],) and "changed" not in kwargs and kwargs["full"] is True
    data = autosync.read(project)[0]
    [run] = data["history"]
    assert run["note"] == "예약 2건을 합쳐 실행" and run["result"] == "ok" and len(run["entries"]) == 2
    assert run["scheduled_at"] == clock.now.isoformat(timespec="seconds")
    nexts = [e["next"] for e in data["entries"]]
    assert nexts[0].startswith((clock.now + dt.timedelta(days=1)).date().isoformat()) and nexts[1] == nexts[0]
    assert data["next"] == min(nexts)


def test_scope_all_wins_and_changed_goes_to_the_process(server, clock, syncs):
    c = server
    [project] = others(c)
    arrive = at_nine(clock)
    autosync.change_entries(project, [
        {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00", "scope": "changed"},
        {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00", "scope": {"sources": [categories.names(project)[0]]}}], False)
    arrive()
    c.tick()
    wait_idle(c)
    assert syncs.kwargs[0]["changed"] is True and syncs.kwargs[0]["only"] == (categories.names(project)[0],)
    autosync.change_entries(project, [
        {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00", "scope": "all"},
        {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00", "scope": "changed"}], False)
    clock.now = clock.now.replace(hour=8, minute=59) + dt.timedelta(days=1)
    autosync.change_entries(project, autosync.read(project)[0]["entries"], False)
    clock.now = clock.now.replace(hour=9, minute=0)
    c.tick()
    wait_idle(c)
    assert syncs.kwargs[1] == {}


def test_a_run_whose_sources_are_gone_is_recorded_as_cancelled(server, clock, syncs):
    c = server
    [project] = others(c)
    arrive = at_nine(clock)
    autosync.change_entries(project, [{"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00",
                                       "scope": {"sources": ["gone"], "categories": ["k0000"]}}], False)
    arrive()
    c.tick()
    wait_idle(c)
    assert syncs.calls == []
    data = autosync.read(project)[0]
    [run] = data["history"]
    assert (run["result"], run["reason"]) == ("cancelled", "대상 자료가 없어 건너뜀") and data["fails"] == 0
    assert data["entries"][0]["next"].startswith((clock.now + dt.timedelta(days=1)).date().isoformat())


def test_a_long_overdue_entry_is_let_go_when_catch_up_is_off_and_the_others_still_run(server, clock, syncs):
    c = server
    [project] = others(c)
    clock.now = clock.now.replace(hour=8, minute=0, second=0)
    autosync.change_entries(project, [{"kind": "every", "hours": 2}, {"kind": "at", "days": list(sync_plan.DAYS), "at": "09:00"}],
                            False, catch_up=False)
    clock.pass_time(hours=9, minutes=30)  # the PC slept: the interval is long overdue, 09:00 only a little
    clock.now -= dt.timedelta(days=0)
    autosync.write(project, {**autosync.read(project)[0], "entries": [
        {**e, "next": ("2026-01-01T09:00:00" if e["kind"] == "every" else (clock.now - dt.timedelta(minutes=5)).isoformat(timespec="seconds"))}
        for e in autosync.read(project)[0]["entries"]]})
    c.tick()
    wait_idle(c)
    data = autosync.read(project)[0]
    [run] = data["history"]
    assert len(run["entries"]) == 1 and "note" not in run  # only the 09:00 one; the old interval was let go
    assert data["entries"][0]["next"] == (clock.now + dt.timedelta(hours=2)).isoformat(timespec="seconds")
    assert syncs.calls == [("shop", True, True)]


def test_an_entry_outside_its_window_waits_for_it_to_open(server, clock, syncs):
    c = server
    [project] = others(c)
    clock.now = clock.now.replace(hour=23, minute=0, second=0)
    autosync.change_entries(project, [{"kind": "every", "hours": 1, "window": {"from": "07:00", "to": "22:00"}}], False)
    clock.pass_time(hours=2)
    c.tick()
    wait_idle(c)
    data = autosync.read(project)[0]
    assert data["history"] == [] and data["entries"][0]["next"].endswith("T07:00:00") and data["next"].endswith("T07:00:00")
    assert c.app.state.ctx.autoq["waiting"] == {}


def test_the_waiting_item_is_dropped_when_nothing_is_due_any_more(server, clock, syncs):
    c = server
    [project] = others(c)
    arrive = at_nine(clock)
    daily(project)
    arrive()
    hub(c).backup["running"] = True  # another writer still holds the project
    c.tick()
    waiting = c.app.state.ctx.autoq["waiting"]["shop"]
    assert waiting["why"] == sync_queue.WHY_BACKUP and syncs.calls == []
    since = waiting["since"]
    c.tick()
    assert c.app.state.ctx.autoq["waiting"]["shop"]["since"] == since
    autosync.change_entries(project, [], False)
    hub(c).backup["running"] = False
    c.tick()
    assert c.app.state.ctx.autoq["waiting"] == {}


# --- what the sync process is told to read (--only, --only-changed) ----------------------------------------

def test_the_sync_command_carries_the_scope():
    from pathlib import Path

    plain = web.sync_command(Path("/w/p"), True, auto=True)
    assert "--only" not in plain and "--only-changed" not in plain
    scoped = web.sync_command(Path("/w/p"), True, auto=True, only=("a", "b c"), changed=True, full=True)
    assert "--full" in scoped
    assert scoped[scoped.index("--only"):] == ["--only", "a", "--only", "b c", "--only-changed", "--swap-gate"]


def test_the_cli_sets_the_scope_for_the_build(tmp_path, monkeypatch):
    from askdb import cli, ingest, model

    seen = {}
    monkeypatch.setattr(ingest, "SCOPE", None)
    monkeypatch.setattr(model, "sync", lambda project, **kwargs: seen.update(scope=ingest.SCOPE) or {"tables": 0})
    project = Project(tmp_path / "p")
    project.init()
    cli.main(["sync", str(project.root), "--only", "a", "--only", "b", "--only-changed"])
    assert seen["scope"] == {"only": {"a", "b"}, "changed": True}
    ingest.SCOPE = None
    cli.main(["sync", str(project.root)])
    assert seen["scope"] is None
    cli.main(["sync", str(project.root), "--only-changed"])
    assert seen["scope"] == {"only": None, "changed": True}


def test_what_is_outside_the_scope(tmp_path, monkeypatch):
    from askdb import ingest

    configured = [{"name": "docs", "type": "github", "url": "u1", "dir": "docs"},
                  {"name": "wiki", "type": "github", "url": "u2", "dir": "wiki"},
                  {"name": "site", "type": "site", "url": "https://x.example/", "dir": "site"},
                  {"name": "files", "type": "folder", "path": str(tmp_path)}]
    project = Project(tmp_path / "p")
    project.init()
    assert ingest.outside(project, configured, None) == set() == ingest.outside(project, configured, {"only": None, "changed": False})
    assert ingest.outside(project, configured, {"only": {"docs"}, "changed": False}) == {"wiki", "site", "files"}
    monkeypatch.setattr(ingest, "cached", lambda p, s: True)
    monkeypatch.setattr(ingest, "moved", lambda p, s: s["name"] == "wiki")
    assert ingest.outside(project, configured, {"only": None, "changed": True}) == {"docs"}  # sites and folders look after themselves
    assert ingest.outside(project, configured, {"only": {"docs"}, "changed": True}) == set()  # named: always read
    monkeypatch.setattr(ingest, "cached", lambda p, s: s["name"] != "docs")
    monkeypatch.setattr(ingest, "moved", lambda p, s: False)
    assert ingest.outside(project, configured, {"only": None, "changed": True}) == {"wiki"}  # no copy: read as usual


def test_a_source_outside_the_scope_is_not_pulled_when_it_has_a_copy(tmp_path, monkeypatch):
    from askdb import ingest, model
    from test_autosync import two_folders

    project = two_folders(tmp_path)
    pulls = {}
    real = ingest.sources.resolve

    def resolve(project_, source, pull=True, *args, **kwargs):
        pulls[source["name"]] = pull
        return real(project_, source, pull, *args, **kwargs)

    monkeypatch.setattr(ingest.sources, "resolve", resolve)
    monkeypatch.setattr(ingest, "SCOPE", {"only": {"one"}, "changed": False})
    model.sync(project)
    assert pulls == {"one": True, "two": True}  # a folder has no copy to keep: read as usual
    monkeypatch.setattr(ingest, "cached", lambda p, s: s["name"] == "two")
    pulls.clear()
    model.sync(project)
    assert pulls == {"one": True, "two": False}
    monkeypatch.setattr(ingest, "SCOPE", None)
    pulls.clear()
    model.sync(project)
    assert pulls == {"one": True, "two": True}


def test_mail_outside_the_scope_comes_from_its_store_and_is_not_opened(tmp_path, monkeypatch):
    import duckdb
    from askdb import ingest, mailbox

    store, summary = tmp_path / "s.duckdb", tmp_path / "s.json"
    monkeypatch.setattr(mailbox, "store_paths", lambda folder, source, rel: (store, summary))
    monkeypatch.setattr(mailbox, "summary_of", lambda path: {"generation": 7})
    loaded, opened = [], []
    monkeypatch.setattr(mailbox, "load", lambda con, loader, source, rel, path: loaded.append(source))

    def read(*args, **kwargs):
        opened.append(args[1])
        return {"load": False, "notes": ["n"], "token": 1, "summary": {}}

    monkeypatch.setattr(mailbox, "sync", read)
    loader = ingest.Loader(duckdb.connect(":memory:"), tmp_path)
    loader.mailbox_dir = tmp_path
    loader.frozen = {"mail"}
    loader.mailbox("mail", tmp_path / "a.pst", "a.pst")
    assert opened == ["mail"] and loaded == []  # no store yet: read as usual
    opened.clear()
    store.write_bytes(b"x")
    loader.mailbox("mail", tmp_path / "a.pst", "a.pst")  # a store: the data file is not opened
    assert opened == [] and loaded == ["mail"] and loader.mailbox_tokens["mail", "a.pst"] == 7
    assert mailbox.key_of("mail", "a.pst") in loader.mailbox_keys  # the store is not pruned
    loader.frozen = set()
    loader.mailbox("other", tmp_path / "b.pst", "b.pst")
    assert opened == ["other"]


def test_heads_that_moved_are_found_without_fetching(tmp_path):
    import shutil as shell
    import subprocess
    from askdb import ingest

    if not shell.which("git"):
        pytest.skip("git is not installed")
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(*args, cwd=origin):
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=cwd, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (origin / "a.md").write_text("one\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "first")
    project = Project(tmp_path / "p")
    project.init()
    source = {"name": "docs", "type": "github", "url": str(origin), "dir": "docs"}
    project.save({"sources": [source]})
    project.repos.mkdir()
    git("clone", "-q", str(origin), str(project.repos / "docs"), cwd=tmp_path)
    assert ingest.moved(project, source) is False and ingest.unmoved(project, source) is True
    (origin / "a.md").write_text("two\n", encoding="utf-8")
    git("commit", "-qam", "second")
    assert ingest.moved(project, source) is True and ingest.unmoved(project, source) is False
    assert ingest.moved(project, {**source, "url": str(tmp_path / "missing")}) is True  # unclear: read as usual
    assert ingest.moved(project, {**source, "dir": "none"}) is True
