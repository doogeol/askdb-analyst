"""병렬 일꾼 in the 지식 정리(백과사전) job: pages written by several workers at once through the run queue, one
writer for applying them (journal and undo stay right), human edits still win, the run's budget shared, a
failing page, 중지, the reviewer round of 깊게, and the pages listed in the order of the plan."""
import asyncio
import json
import random

from askdb import runq, sched, sched_model, sched_run, sched_wiki, subwork, wiki
from schedfix import FOLDER, definition, edit, engine, fake, page, project, run  # noqa: F401

PAGES = ["가", "나", "다", "라", "마", "바"]


def ops(names=PAGES):
    return [{"op": "create", "page": name, "title": f"용어 {name}", "from": ["d1", "d2"], "why": "용어"}
            for name in names]


class Parallel:
    """`sched_model.run_model` that takes a run-queue ticket as the real one does, sleeps a little at random (so
    workers finish out of order) and records how many calls were in at once."""

    def __init__(self, engine, total=None):
        self.engine, self.now, self.most, self.held_most, self.calls = engine, 0, 0, 0, []
        self.plan, self.fail, self.review = json.dumps(ops(), ensure_ascii=False), set(), None
        self.priorities = set()

    async def __call__(self, ctx, job, purpose, prompt, *, project, choice):
        ticket = ctx.slots.ticket(choice.backend, priority=runq.BACKGROUND)
        self.priorities.add(ticket.priority)
        async with ctx.slots.take(choice.backend, ticket=ticket):
            self.held_most = max(self.held_most, ctx.slots.held())
            self.now += 1
            self.most = max(self.most, self.now)
            try:
                self.calls.append(purpose)
                if purpose == "plan":
                    return self.plan
                await asyncio.sleep(random.random() / 100)
                if purpose == "review":
                    return self.review or '{"problems": [], "more": []}'
                name = next((n for n in PAGES if f'"용어 {n}"' in prompt), "")
                if name in self.fail:
                    raise RuntimeError(f"{name} 실패")
                return f"용어 {name}의 뜻은 총매출에서 환불을 뺀 값이다 [1]."
            finally:
                self.now -= 1


def setup(project, engine, monkeypatch, workers=3, depth="normal", total=20, **job):
    subwork.save_settings({"workers": workers, "depth": depth})
    engine.ctx.slots = runq.RunQueue(lambda: total)
    model = Parallel(engine)
    monkeypatch.setattr(sched_model, "run_model", model)
    return model, sched.add(project, definition(**job))


def rels(names):
    return [f"{FOLDER}/{n}" for n in names]


def test_pages_are_written_by_several_workers_in_plan_order(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=3)
    record = run(engine, job)
    assert record["result"] == "ok" and record["pages"]["created"] == rels(PAGES)
    assert 2 <= model.most <= 3  # three workers at once, never more
    assert model.priorities == {runq.BACKGROUND}
    lines = sched.journal_read(project, record["id"])
    assert len(lines) == 6 and [line["n"] for line in lines] == [1, 2, 3, 4, 5, 6]  # no interleaved or lost line
    assert all(line["done"] for line in lines)
    assert all(page(project, n).meta["job"] == job["id"] for n in PAGES)


def test_the_queue_bounds_the_workers(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=8, total=3)
    record = run(engine, job)
    assert record["result"] == "ok" and len(record["pages"]["created"]) == 6
    assert model.held_most <= 2  # three places; a background call never takes the last one


def test_one_worker_at_a_time_is_the_old_order(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=1)
    record = run(engine, job)
    assert model.most == 1 and record["pages"]["created"] == rels(PAGES)


def test_undo_after_parallel_work_restores_every_page(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=4)
    first = run(engine, job)
    befores = {n: page(project, n).raw for n in PAGES}
    sched.update_state(project, job["id"], cursor={})  # read everything again: every page is updated
    model.plan = json.dumps([{**op, "op": "update"} for op in ops()], ensure_ascii=False)
    second = run(engine, job)
    assert second["pages"]["updated"] == rels(PAGES)
    result = sched_wiki.undo(project, job, second["id"])
    assert sorted(result["restored"]) == sorted(rels(PAGES)) and not result["skipped"]
    assert {n: page(project, n).raw for n in PAGES} == befores
    assert sched_wiki.undo(project, job, first["id"])["restored"]


def test_human_edits_still_win_while_workers_write(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=3)
    run(engine, job)
    edit(project, f"{FOLDER}/다", "환불을", "사람이 고친 환불을")
    edited = page(project, "다").raw
    sched.update_state(project, job["id"], cursor={})
    model.plan = json.dumps([{**op, "op": "update"} for op in ops()], ensure_ascii=False)
    record = run(engine, job)
    assert page(project, "다").raw == edited
    assert record["pages"]["proposed"] == rels(["다"]) and len(record["pages"]["updated"]) == 5


def test_a_failing_page_does_not_stop_the_others(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=3)
    model.fail = {"나"}
    record = run(engine, job)
    assert record["result"] == "partial" and record["pages"]["created"] == rels(["가", "다", "라", "마", "바"])
    assert "나 실패" in record["error"]


def test_the_runs_budget_is_shared_by_the_workers(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=3, budget={"calls_run": 4})
    record = run(engine, job)
    assert record["result"] == "limit" and record["calls"] == 4
    assert len(record["pages"]["created"]) == 3  # one plan call and three pages: the rest waits for the next run
    assert all(line["done"] for line in sched.journal_read(project, record["id"]))


def test_stop_cancels_the_workers_and_leaves_what_was_written(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=2)

    async def slow(ctx, job_, purpose, prompt, *, project, choice):
        if purpose == "plan":
            return model.plan
        await asyncio.sleep(30)

    monkeypatch.setattr(sched_model, "run_model", slow)

    async def go():
        engine.start("shop", job["id"], "manual")
        entry = engine.entries["shop", job["id"]]
        for _ in range(200):
            if entry.crew is not None and entry.crew.view()["running"] == 2:
                break
            await asyncio.sleep(0.01)
        shown = engine.view("shop", project, sched.get(project, job["id"]))["status"]["running"]
        await engine.stop("shop", job["id"])
        left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return shown, left

    shown, left = asyncio.run(go())
    assert shown["workers"]["running"] == 2 and shown["workers"]["line"].startswith("일꾼 2/2")
    assert left == []
    record = sched.runs(project, job["id"])[0]
    assert record["result"] == "stopped" and not record["pages"]["created"]


def test_deep_adds_one_review_and_at_most_one_more_round(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=2, depth="deep")
    model.plan = json.dumps(ops(["가"]), ensure_ascii=False)
    model.review = '{"problems": ["[2]의 근거가 없습니다."], "more": ["환불 기간"]}'
    record = run(engine, job)
    assert record["result"] == "ok" and record["pages"]["created"] == rels(["가"])
    assert model.calls == ["plan", "write", "review", "write"]  # reviewed once, written again, not reviewed again


def test_deep_with_a_clean_review_writes_once(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=2, depth="deep")
    model.plan = json.dumps(ops(["가", "나"]), ensure_ascii=False)
    record = run(engine, job)
    assert record["result"] == "ok" and sorted(model.calls) == ["plan", "review", "review", "write", "write"]


def test_the_job_says_its_estimate_before_it_runs(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=4)
    shown = engine.view("shop", project, job)["status"]
    assert "일꾼 4명" in shown["estimate"] and subwork.COST_NOTE in shown["estimate"]
    assert shown["running"] is None
    assert sched_run.estimate_of({**job, "kind": "ask"}) is None


def test_same_title_from_two_workers_is_written_once(project, fake, engine, monkeypatch):
    model, job = setup(project, engine, monkeypatch, workers=2)
    model.plan = json.dumps([{"op": "create", "page": "가", "title": "같은 제목", "from": ["d1"], "why": "x"},
                             {"op": "create", "page": "나", "title": "같은 제목", "from": ["d2"], "why": "y"}],
                            ensure_ascii=False)
    record = run(engine, job)
    assert len(record["pages"]["created"]) == 1
    assert any("같은 제목" in item["reason"] for item in record["pages"]["skipped"])
    titles = [p.title for p in wiki.pages(project) if p.rel.startswith(FOLDER + "/")]
    assert titles.count("같은 제목") == 1
