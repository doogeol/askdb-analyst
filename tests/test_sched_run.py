"""The engine: budgets, stop, failures, catch-up, recovery, model gate, the ask kind."""
import asyncio
import datetime as dt
import time

import pytest

from askdb import (app_usage, apps, backends, connections, sched, sched_model, sched_run, sched_when, sched_wiki,
                   wiki)
from schedfix import CHOICE, FOLDER, change_doc, definition, engine, fake, page, project, run  # noqa: F401


def two_pages(fake):
    fake.ops = [{"op": "create", "page": "하나", "title": "하나", "from": ["d1"]},
                {"op": "create", "page": "둘", "title": "둘", "from": ["d2"]}]


def test_the_run_budget_stops_and_the_rest_follows_next_time(project, fake, engine):
    two_pages(fake)
    job = sched.add(project, definition(budget={"calls_run": 2}))
    record = run(engine, job)
    assert record["result"] == "limit" and record["word"] == "한도에 닿아 멈춤" and record["calls"] == 2
    assert record["pages"]["created"] == [f"{FOLDER}/하나"]
    cursor = sched.state_of(project, job["id"])["cursor"]["shop"]
    assert set(cursor) == {"glossary.md"}
    fake.ops = [{"op": "create", "page": "둘", "title": "둘", "from": ["d1"]}]
    assert run(engine, job)["pages"]["created"] == [f"{FOLDER}/둘"]
    assert set(sched.state_of(project, job["id"])["cursor"]["shop"]) == {"glossary.md", "guide.md"}


def test_day_and_pc_budgets(project, fake, engine):
    job = sched.add(project, definition(budget={"calls_day": 1}))
    assert run(engine, job)["result"] == "limit"
    sched.save_settings({"calls_day_all": 1})
    other = sched.add(project, definition(name="다른"))
    record = run(engine, other)
    assert record["result"] == "limit" and record["calls"] == 0


def test_pages_budget(project, fake, engine):
    two_pages(fake)
    job = sched.add(project, definition(budget={"pages_run": 1}))
    record = run(engine, job)
    assert record["result"] == "limit" and len(record["pages"]["created"]) == 1
    assert set(sched.state_of(project, job["id"])["cursor"].get("shop", {})) <= {"glossary.md"}


def test_three_failures_pause_and_enable_clears(project, fake, engine):
    fake.fail = backends.BackendError("모델 오류")
    job = sched.add(project, definition())
    for n in range(3):
        assert run(engine, job)["result"] == "failed"
    state = sched.state_of(project, job["id"])
    assert state["fails"] == 3 and "3번" in state["paused"]
    view = engine.view("shop", project, job)["status"]
    assert view["state"] == "paused" and view["word"] == "멈춤" and view["reason"]
    sched.update_state(project, job["id"], paused=None, fails=0)
    fake.fail = None
    assert run(engine, job)["result"] == "ok" and sched.state_of(project, job["id"])["fails"] == 0


def test_a_limit_ends_the_run_without_a_retry(project, fake, engine):
    fake.fail = sched_model.Limited("429")
    job = sched.add(project, definition())
    record = run(engine, job)
    assert record["result"] == "limit" and len(fake.calls) == 1 and sched.state_of(project, job["id"])["fails"] == 0


def test_stop_cancels_the_running_call(project, fake, engine, monkeypatch):
    started = []

    async def slow(*args, **kwargs):
        started.append(1)
        await asyncio.sleep(60)

    monkeypatch.setattr(sched_model, "run_model", slow)
    job = sched.add(project, definition())

    async def go():
        rid = engine.start("shop", job["id"], "manual")
        with pytest.raises(sched.SchedError) as raised:
            engine.start("shop", job["id"], "manual")
        assert raised.value.code == "running"
        while not started:
            await asyncio.sleep(0.01)
        status = engine.view("shop", project, job)["status"]
        assert status["state"] == "running" and status["running"]["run"] == rid
        await engine.stop("shop", job["id"])
        return rid

    rid = asyncio.run(go())
    assert sched.run_of(project, job["id"], rid)["result"] == "stopped" and not engine.entries


@pytest.mark.parametrize("trigger", ["manual", "schedule", "catch_up"])
def test_sync_and_recent_chat_do_not_block_jobs_using_a_completed_snapshot(project, fake, engine, trigger):
    job = sched.add(project, definition())
    hub = engine.ctx.hub
    hub.sync["running"] = True
    hub.last_ask = time.monotonic()

    async def go():
        rid = engine.start("shop", job["id"], trigger)
        entry = engine.entries["shop", job["id"]]
        assert entry.waiting_for is None
        await asyncio.wait_for(entry.task, 30)
        return sched.run_of(project, job["id"], rid)

    record = asyncio.run(go())
    assert record["result"] == "ok" and record["pages"]["created"]
    assert record["delay"] is None and fake.calls and hub.sync["running"]


def test_a_first_sync_without_any_snapshot_resumes_the_waiting_job(project, fake, engine):
    job = sched.add(project, definition())
    hub = engine.ctx.hub
    hub.sync["running"] = True
    building = project.warehouse.with_suffix(".building")
    project.warehouse.rename(building)

    async def go():
        rid = engine.start("shop", job["id"], "schedule")
        entry = engine.entries["shop", job["id"]]
        await asyncio.sleep(.05)
        assert "첫 동기화" in entry.waiting_for and not fake.calls
        assert not sched.runs(project, job["id"])
        building.replace(project.warehouse)
        hub.sync["running"] = False
        await asyncio.wait_for(entry.task, 30)
        return sched.run_of(project, job["id"], rid)

    result = asyncio.run(go())
    assert result["result"] == "ok" and "첫 동기화" in result["delay"]
    assert sched.state_of(project, job["id"])["fails"] == 0


def test_maintenance_and_backup_still_wait_even_with_a_snapshot(engine):
    hub = engine.ctx.hub
    hub.sync["running"] = True
    entry = sched_run.Entry("shop", "j1", "r1", "schedule", "x")
    for state, field in [(hub.backup, "running"), (engine.ctx.maintenance, "moving")]:
        state[field] = True
        assert not engine.may_go(entry, hub)
        assert "백업" in entry.waiting_for
        state[field] = False
    assert engine.may_go(entry, hub)


def test_at_most_one_per_project_and_two_overall(engine):
    one = sched_run.Entry("shop", "j1", "r1", "manual", "x", executing=True)
    engine.entries["shop", "j1"] = one
    assert not engine.may_go(sched_run.Entry("shop", "j2", "r2", "manual", "x"), engine.ctx.hub)
    engine.entries["other", "j3"] = sched_run.Entry("other", "j3", "r3", "manual", "x", executing=True)
    assert not engine.may_go(sched_run.Entry("third", "j4", "r4", "manual", "x"), engine.ctx.hub)


def test_catch_up_once_after_start(project, fake, engine, monkeypatch):
    now = [dt.datetime(2026, 12, 16, 12, 0)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    when = {"every": "24h", "at": "07:00"}
    jobs = [sched.add(project, definition(name=f"작업{n}", when=when)) for n in range(2)]
    for job in jobs:
        sched.update_state(project, job["id"], next_due="2026-12-10T07:00:00")
    engine.recover()
    due = [sched.state_of(project, j["id"])["next_due"] for j in jobs]
    assert due == ["2026-12-16T12:02:00", "2026-12-16T12:02:15"]
    started = []
    monkeypatch.setattr(engine, "start", lambda name, jid, trigger: started.append((jid, trigger)))
    engine.pass_once()
    assert started == []
    now[0] += dt.timedelta(minutes=3)
    engine.pass_once()
    assert started == [(jobs[0]["id"], "catch_up"), (jobs[1]["id"], "catch_up")]


def test_after_a_run_the_next_slot_is_set(project, fake, engine):
    job = sched.add(project, definition(when={"every": "1h"}))
    sched.update_state(project, job["id"], next_due="2020-01-01T00:00:00", catching=True)
    run(engine, job, "catch_up")
    state = sched.state_of(project, job["id"])
    assert state["next_due"] > sched_when.stamp(sched_when.now()) and state["catching"] is False


def test_recovery_on_start(project, fake, engine):
    job = sched.add(project, definition())
    rid = "r" + "2" * 12
    sched_wiki.write(project, rid, f"{FOLDER}/x.md", "# x\n", None)
    text = sched.journal_path(project, rid).read_text(encoding="utf-8").splitlines()[0]
    sched.journal_path(project, rid).write_text(text + "\n", encoding="utf-8")
    sched.update_state(project, job["id"], running={"id": rid, "started": "2026-12-16T07:00:00", "trigger": "schedule"})
    engine.recover()
    record = sched.run_of(project, job["id"], rid)
    assert record["result"] == "interrupted" and record["word"] == "중단됨"
    assert not (project.wiki / FOLDER / "x.md").exists()
    assert sched.state_of(project, job["id"])["running"] is None


def test_a_cut_run_is_due_again_even_without_catch_up(project, fake, engine):
    job = sched.add(project, definition(when={"every": "24h", "at": "07:00", "catch_up": False}))
    sched.update_state(project, job["id"], running={"id": "r" + "3" * 12, "started": "x", "trigger": "schedule"})
    engine.recover()
    state = sched.state_of(project, job["id"])
    assert state["catching"] and state["next_due"] < sched_when.stamp(sched_when.now() + dt.timedelta(minutes=3))


def test_refused_connection_leaves_a_reason_without_a_model_call(project, fake, engine, monkeypatch):
    def refused(project, job):
        raise sched_model.Refused(apps.UNATTENDED)

    monkeypatch.setattr(sched_model, "resolve", refused)
    job = sched.add(project, definition())

    async def go():
        engine.start("shop", job["id"], "schedule")
        engine.ctx.hub.last_ask = float("-inf")
        await engine.entries["shop", job["id"]].task

    asyncio.run(go())
    [record] = sched.runs(project, job["id"])
    assert record["result"] == "blocked" and record["error"] == apps.UNATTENDED
    assert record["calls"] == 0 and not fake.calls
    status = engine.view("shop", project, job)["status"]
    assert status["reason"] == apps.UNATTENDED and status["word"] == "연결 불가"


def test_an_app_connection_needs_the_wider_switch(monkeypatch):
    app = next(iter(apps.ADAPTERS))
    with pytest.raises(sched_model.Refused) as raised:
        sched_model.check_app(app)
    assert str(raised.value) == apps.UNATTENDED
    app_usage.set_feature(app, "sched", True, agreed=True)
    sched_model.check_app(app)
    app_usage.set_caps(app, 1, 1)
    app_usage.record(app, "sched")
    with pytest.raises(sched_model.Limited):
        sched_model.check_app(app)
    assert "sched" not in connections.UNATTENDED and "sched" in connections.FEATURES


def test_run_model_takes_one_ticket_and_marks_the_purpose(monkeypatch, engine, project):
    seen = []

    async def complete(choice, prompt, root, *args, **kwargs):
        seen.append((apps.current_purpose(), engine.ctx.slots.held(), (root / "warehouse.duckdb").is_file()))
        return "ok"

    monkeypatch.setattr(backends, "complete", complete)

    async def go():
        return await sched_model.run_model(engine.ctx, {}, "plan", "p", project=project, choice=CHOICE)

    assert asyncio.run(go()) == "ok"
    assert seen == [("sched", 1, True)] and engine.ctx.slots.held() == 0

    async def limited(*args, **kwargs):
        raise backends.BackendError("429 rate limit")

    monkeypatch.setattr(backends, "complete", limited)
    with pytest.raises(sched_model.Limited):
        asyncio.run(go())
    assert engine.ctx.slots.held() == 0


def test_skipped_slot_has_a_record_and_future_due(project, engine, monkeypatch):
    now = dt.datetime(2026, 12, 16, 7, 15)
    monkeypatch.setattr(sched_when, "now", lambda: now)
    job = sched.add(project, definition(when={"every": "24h", "at": "07:00", "catch_up": False}))
    for passes, reason in ((engine.recover, "꺼져"), (engine.pass_once, "지연")):
        sched.update_state(project, job["id"], next_due="2026-12-16T07:00:00")
        passes()
        record = sched.runs(project, job["id"])[0]
        assert record["result"] == "missed" and reason in record["error"]
        assert sched.state_of(project, job["id"])["next_due"] == "2026-12-17T07:00:00"


def test_manual_trial_does_not_postpone_a_scheduled_run(project, engine, fake, monkeypatch):
    monkeypatch.setattr(sched_when, "now", lambda: dt.datetime(2026, 12, 16, 7, 15))
    job = sched.add(project, definition(when={"every": "1h"}))
    sched.update_state(project, job["id"], next_due="2026-12-16T07:30:00")
    run(engine, job)
    assert sched.state_of(project, job["id"])["next_due"] == "2026-12-16T07:30:00"


def test_manual_trial_crossing_seven_preserves_the_automatic_run(project, engine, fake, monkeypatch):
    now = [dt.datetime(2026, 12, 16, 6, 59)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    job = sched.add(project, definition(when={"every": "24h", "at": "07:00"}))
    sched.update_state(project, job["id"], next_due="2026-12-16T07:00:00")

    async def crossing(run):
        now[0] = now[0].replace(hour=7, minute=0, second=15)
        return "ok", None

    monkeypatch.setattr(engine, "go", crossing)
    run(engine, job)
    assert sched.state_of(project, job["id"])["next_due"] == "2026-12-16T07:00:00"

    async def tick():
        engine.pass_once()
        engine.pass_once()
        await engine.entries["shop", job["id"]].task
        engine.pass_once()
        assert not engine.entries

    asyncio.run(tick())
    assert [r["trigger"] for r in sched.runs(project, job["id"])] == ["schedule", "manual"]
    assert sched.state_of(project, job["id"])["next_due"] == "2026-12-17T07:00:00"


def test_recover_a_missing_slot_once_without_replaying_a_finished_slot(project, engine, fake, monkeypatch):
    now = [dt.datetime(2026, 12, 16, 6, 55)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    job = sched.add(project, definition(when={"every": "24h", "at": "07:00"}))
    now[0] = dt.datetime(2026, 12, 16, 7, 15)
    engine.recover()
    state = sched.state_of(project, job["id"])
    assert state["catching"] and state["next_due"] == "2026-12-16T07:17:00"
    now[0] += dt.timedelta(minutes=3)
    run(engine, job, "catch_up")
    sched.save_states(project, {})
    engine.recover()
    state = sched.state_of(project, job["id"])
    assert not state["catching"] and state["next_due"] == "2026-12-17T07:00:00"


def test_a_bad_job_and_a_temporary_workspace_error_do_not_stop_the_clock(project, engine, monkeypatch):
    monkeypatch.setattr(sched_when, "now", lambda: dt.datetime(2026, 12, 16, 7, 0, 8))
    good = sched.add(project, definition(when={"every": "24h", "at": "07:00"}))
    sched.save_jobs(project, [{"id": "j1234567890", "enabled": True}, good])
    sched.update_state(project, good["id"], next_due="2026-12-16T07:00:00")
    started = []
    monkeypatch.setattr(engine, "start", lambda name, jid, trigger: started.append((jid, trigger)))
    names = engine.ctx.project_names

    def missing():
        raise OSError("temporary workspace error")

    monkeypatch.setattr(engine.ctx, "project_names", missing)
    engine.pass_once()
    assert not started
    monkeypatch.setattr(engine.ctx, "project_names", names)
    engine.pass_once()
    assert started == [(good["id"], "schedule")]


@pytest.mark.parametrize("available_at_start", [True, False])
def test_recovery_keeps_a_saved_result_if_the_slot_update_was_interrupted(project, engine, fake, monkeypatch,
                                                                         available_at_start):
    now = [dt.datetime(2026, 12, 16, 7, 0, 12)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    job = sched.add(project, definition(when={"every": "24h", "at": "07:00"}))
    record = run(engine, job, "schedule")
    assert record["result"] == "ok"
    # Simulate exit after save_run but before writing the updated state.
    sched.update_state(project, job["id"], next_due="2026-12-16T07:00:00",
                       running={key: record[key] for key in ("id", "started", "trigger")})
    now[0] += dt.timedelta(minutes=5)
    with monkeypatch.context() as opening:
        if not available_at_start:
            opening.setattr(engine.ctx, "project_names", lambda: [])
        engine.recover()
    starts = []
    monkeypatch.setattr(engine, "start", lambda *args: starts.append(args))
    engine.pass_once()
    assert not starts
    assert sched.runs(project, job["id"]) == [record]
    state = sched.state_of(project, job["id"])
    assert state["running"] is None and state["next_due"] == "2026-12-17T07:00:00"
    assert not state["catching"]


def test_restarting_again_after_a_catch_up_is_due_does_not_delay_it(project, engine, monkeypatch):
    now = [dt.datetime(2026, 12, 16, 7, 15)]
    monkeypatch.setattr(sched_when, "now", lambda: now[0])
    job = sched.add(project, definition(when={"every": "24h", "at": "07:00"}))
    sched.update_state(project, job["id"], next_due="2026-12-16T07:00:00")
    engine.recover()
    now[0] += dt.timedelta(minutes=5)
    engine.recover()
    started = []
    monkeypatch.setattr(engine, "start", lambda name, jid, trigger: started.append((jid, trigger)))
    engine.pass_once()
    assert started == [(job["id"], "catch_up")]
