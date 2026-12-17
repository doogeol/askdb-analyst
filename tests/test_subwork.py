"""병렬 일꾼 (askdb/subwork.py) and the run queue's priority, with fake work only: parallelism bounded by the
crew and the queue, a person's question first, the shared budget, a failing worker, resume, the reviewer round,
the merge in plan order, the window cap, depth one level, and nothing left running after a stop."""
import asyncio
import random

import pytest

from askdb import runq, subwork


def items(n):
    return [subwork.Item(f"k{i}", f"일 {i}", i) for i in range(n)]


def test_parallel_work_is_bounded_by_the_crew_and_by_the_queue():
    queue = runq.RunQueue(lambda: 3)
    seen = {"crew": 0, "most": 0, "queue_most": 0}

    async def model(i):
        seen["queue_most"] = max(seen["queue_most"], queue.held())
        await asyncio.sleep(random.random() / 200)
        return i * 10

    async def work(item, crew):
        seen["crew"] += 1
        seen["most"] = max(seen["most"], seen["crew"])
        try:
            return await crew.call("investigate", model, item.data)
        finally:
            seen["crew"] -= 1

    async def go():
        crew = subwork.Crew(workers=5, slot=lambda role: queue.take("c1", priority=runq.BACKGROUND))
        return await crew.run(items(12), work)

    outcome = asyncio.run(go())
    assert outcome.values() == [i * 10 for i in range(12)]  # plan order, whatever finished first
    assert seen["most"] <= 5
    assert 1 <= seen["queue_most"] <= 2  # three places: a background call never takes the last one


def test_a_background_call_never_takes_the_last_place():
    async def go():
        queue = runq.RunQueue(lambda: 2)
        order = []
        first = queue.ticket("c", priority=runq.BACKGROUND)
        await queue.wait(first)  # one background call runs; the other place is kept for a person

        async def bg(name):
            async with queue.take("c", priority=runq.BACKGROUND):
                order.append(name)
                await asyncio.sleep(0)

        tasks = [asyncio.create_task(bg(f"bg{n}")) for n in range(3)]
        await asyncio.sleep(0)
        assert queue.held() == 1  # the waiting background calls do not take the second place
        person = queue.ticket("c")
        await asyncio.wait_for(queue.wait(person), 1)  # granted at once
        order.append("person")
        queue.give_back(person)
        queue.give_back(first)
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
        return order, queue.held()

    order, held = asyncio.run(go())
    assert order[0] == "person" and sorted(order[1:]) == ["bg0", "bg1", "bg2"] and held == 0


def test_a_waiting_person_is_granted_before_older_background_tickets():
    async def go():
        queue = runq.RunQueue(lambda: 1)
        held = queue.ticket("c")
        await queue.wait(held)
        bg = queue.ticket("c", priority=runq.BACKGROUND)
        person = queue.ticket("c")
        got = []
        t1 = asyncio.create_task(queue.wait(bg))
        t2 = asyncio.create_task(queue.wait(person))
        await asyncio.sleep(0)
        assert queue.position(person) == 1 and queue.position(bg) == 2
        queue.give_back(held)
        await asyncio.sleep(0)
        got.append("person" if person.granted else "bg")
        queue.give_back(person)
        await asyncio.gather(t1, t2)
        queue.give_back(bg)
        return got

    assert asyncio.run(go()) == ["person"]


def test_the_shared_budget_stops_what_is_not_started_and_keeps_what_is_done():
    async def work(item, crew):
        return await crew.call("write", asyncio.sleep, 0, item.data)

    async def go():
        budget = subwork.Budget(4)
        crew = subwork.Crew(workers=2, budget=budget)
        outcome = await crew.run(items(10), work)
        return outcome, budget, crew

    outcome, budget, crew = asyncio.run(go())
    assert outcome.limit and budget.used == 4
    assert [k for k, _ in outcome.results] == ["k0", "k1", "k2", "k3"]
    assert len(outcome.skipped) == 6 and not outcome.failed
    assert "한도 도달" in crew.view()["line"]


def test_one_failing_worker_does_not_end_the_others():
    async def work(item, crew):
        await asyncio.sleep(0)
        if item.data == 2:
            raise RuntimeError("부서짐")
        return item.data

    outcome = asyncio.run(subwork.Crew(workers=3).run(items(5), work))
    assert outcome.values() == [0, 1, 3, 4] and outcome.failed == {"k2": "부서짐"}
    assert not outcome.limit and not outcome.stopped


def test_resume_runs_only_what_was_not_done(tmp_path):
    progress = subwork.Progress(tmp_path / "progress.json")
    ran = []

    async def first_try():
        async def work(item, crew):
            ran.append(item.key)
            if item.data == 3:
                await asyncio.sleep(30)  # the program ends while this one runs
            return item.data * 2

        runner = asyncio.create_task(subwork.Crew(workers=1).run(items(5), work, on_result=progress.keep))
        while len(ran) < 4:
            await asyncio.sleep(0.001)
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner

    asyncio.run(first_try())
    assert progress.done() == {"k0": 0, "k1": 2, "k2": 4}
    ran.clear()

    async def work(item, crew):
        ran.append(item.key)
        return item.data * 2

    outcome = asyncio.run(subwork.Crew(workers=2).run(items(5), work, done=progress.done(),
                                                      on_result=progress.keep))
    assert sorted(ran) == ["k3", "k4"] and outcome.values() == [0, 2, 4, 6, 8]


def test_reviewer_asks_for_at_most_one_more_round():
    calls = []

    async def investigate(item, asks, before):
        calls.append(("investigate", asks))
        return (before or []) + (asks or ["처음"])

    async def write(item, evidence, problems):
        calls.append(("write", problems))
        return f"초안 {len(evidence)}"

    async def review(item, draft, evidence):
        calls.append(("review", None))
        return subwork.parse_review('{"problems": ["[S2] 근거 없음"], "more": ["환불 기간", "교환", "x", "y"]}', 2)

    async def work(item, crew):
        return await subwork.staged(crew, item, investigate=investigate, write=write, review=review)

    outcome = asyncio.run(subwork.Crew(workers=1).run(items(1), work))
    draft, evidence, verdict = outcome.values()[0]
    assert [c[0] for c in calls] == ["investigate", "write", "review", "investigate", "write"]
    assert verdict.more == ["환불 기간", "교환"] and draft == "초안 3"
    assert calls[-1] == ("write", ["[S2] 근거 없음"])


def test_a_clean_review_ends_the_item_and_an_unreadable_one_is_clean():
    assert subwork.parse_review("모르겠음").clean
    assert subwork.parse_review('{"problems": [], "more": []}').clean
    assert subwork.parse_review('["not", "a", "dict"]').clean


def test_merge_is_in_plan_order_when_workers_finish_out_of_order():
    async def work(item, crew):
        await asyncio.sleep((10 - item.data) / 1000)  # the last item finishes first
        return f"<{item.data}>"

    outcome = asyncio.run(subwork.Crew(workers=10).run(items(10), work))
    assert outcome.merged("".join) == "".join(f"<{i}>" for i in range(10))


def test_a_worker_never_makes_a_crew():
    async def work(item, crew):
        subwork.Crew(workers=2)

    async def nested_run(item, crew):
        await crew.run(items(1), work)

    first = asyncio.run(subwork.Crew(workers=1).run(items(1), work))
    second = asyncio.run(subwork.Crew(workers=1).run(items(1), nested_run))
    assert subwork.NESTED in first.failed["k0"] and subwork.NESTED in second.failed["k0"]


def test_the_window_cap_holds_over_two_crews_of_the_same_window():
    seen = {"now": 0, "most": 0}

    async def work(item, crew):
        seen["now"] += 1
        seen["most"] = max(seen["most"], seen["now"])
        await asyncio.sleep(0.002)
        seen["now"] -= 1
        return item.data

    async def go():
        one = subwork.Crew(workers=3, window="chat-a", window_cap=3)
        two = subwork.Crew(workers=3, window="chat-a", window_cap=3)
        other = subwork.Crew(workers=3, window="chat-b", window_cap=3)
        return await asyncio.gather(one.run(items(6), work), two.run(items(6), work), other.run(items(1), work))

    asyncio.run(go())
    assert seen["most"] <= 4  # three of chat-a and the one of chat-b
    assert subwork.WINDOWS.count("chat-a") == 0


def test_window_cap_is_three_at_most():
    seen = {"now": 0, "most": 0}

    async def work(item, crew):
        seen["now"] += 1
        seen["most"] = max(seen["most"], seen["now"])
        await asyncio.sleep(0.002)
        seen["now"] -= 1

    asyncio.run(subwork.Crew(workers=8, window="note-x", window_cap=8).run(items(8), work))
    assert seen["most"] == 3


def test_stop_cancels_every_worker_and_leaves_no_task():
    async def go():
        started = asyncio.Event()

        async def work(item, crew):
            started.set()
            await asyncio.sleep(30)

        crew = subwork.Crew(workers=3)
        runner = asyncio.create_task(crew.run(items(6), work))
        await started.wait()
        crew.stop()
        outcome = await asyncio.wait_for(runner, 2)
        left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return outcome, left, crew

    outcome, left, crew = asyncio.run(go())
    assert outcome.stopped and not outcome.results and left == []
    assert {s.state for s in crew.statuses} <= {"stopped", "skipped"}


def test_cancelling_the_caller_cancels_the_workers():
    async def go():
        async def work(item, crew):
            await asyncio.sleep(30)

        crew = subwork.Crew(workers=2)
        runner = asyncio.create_task(crew.run(items(4), work))
        await asyncio.sleep(0.01)
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(go()) == []


def test_view_says_what_each_worker_does():
    async def go():
        gate = asyncio.Event()
        crew = subwork.Crew(workers=2)

        async def work(item, crew_):
            crew_.role("investigate")
            await gate.wait()
            return 1

        runner = asyncio.create_task(crew.run(items(3), work))
        await asyncio.sleep(0.01)
        shown = crew.view()
        gate.set()
        await runner
        return shown, crew.view()

    during, after = asyncio.run(go())
    assert during["line"].startswith("일꾼 2/2 · 조사 중 · 끝 0/3")
    assert [i["state"] for i in during["items"]].count("running") == 2
    assert after["done"] == 3


def test_settings_are_checked_and_kept():
    assert subwork.load_settings() == subwork.DEFAULTS
    saved = subwork.save_settings({"workers": 6, "depth": "deep", "window_helpers": 2})
    assert saved["workers"] == 6 and subwork.deep() and subwork.window_most() == 2
    assert subwork.workers(ceiling=3) == 3
    for bad in ({"workers": 9}, {"workers": 0}, {"depth": "아주"}, {"window_helpers": 4}, {"other": 1}):
        with pytest.raises(ValueError):
            subwork.save_settings(bad)
    assert subwork.load_settings()["workers"] == 6


def test_estimate_is_said_before_it_starts():
    shown = subwork.estimate(10, 2, 4, fixed=1)
    assert shown["calls"] == 21 and shown["workers"] == 4 and subwork.COST_NOTE in shown["text"]
    assert subwork.estimate(0, 2, 4)["calls"] == 0


def test_session_seam_is_empty_until_a_hook_is_set():
    assert subwork.session_for("chat-1", "main") is None
    subwork.set_session_hook(lambda unit, role: f"{unit}/{role}")
    try:
        assert subwork.session_for("chat-1", "helper:k1") == "chat-1/helper:k1"
    finally:
        subwork.set_session_hook(None)
