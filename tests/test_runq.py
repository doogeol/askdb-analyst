"""The queue of model runs (askdb/runq.py) on its own: fairness, spacing, back-off, the Semaphore of older callers,
and a stress of many runs with random failures and stops. No web server, no CLI."""
import asyncio
import random
import time

import pytest

from askdb import runq


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Watch:
    """Counts what runs at once, overall and per connection."""

    def __init__(self, queue):
        self.queue, self.most, self.most_on = queue, 0, {}
        self.now_on, self.order = {}, []

    async def job(self, connection, name, hold=0.0, chat=None, ticket=None):
        async with self.queue.take(connection, chat, ticket):
            self.order.append(name)
            self.now_on[connection] = self.now_on.get(connection, 0) + 1
            self.most_on[connection] = max(self.most_on.get(connection, 0), self.now_on[connection])
            self.most = max(self.most, sum(self.now_on.values()))
            assert self.queue.held() <= self.queue.total()
            try:
                await asyncio.sleep(hold)
            finally:
                self.now_on[connection] -= 1


async def settle(times=5):
    for _ in range(times):
        await asyncio.sleep(0)


def test_total_and_per_connection_limits():
    async def main():
        queue = runq.RunQueue(lambda: 4, lambda id: 2 if id == "a" else 4)
        watch = Watch(queue)
        await asyncio.gather(*[watch.job("a", f"a{i}", 0.01) for i in range(8)],
                             *[watch.job("b", f"b{i}", 0.01) for i in range(8)])
        assert watch.most <= 4 and watch.most_on["a"] <= 2 and watch.most_on["b"] <= 4
        assert queue.held() == 0 and not queue.waiting and queue.running == {}
    run(main())


def test_a_full_connection_does_not_block_another():
    async def main():
        queue = runq.RunQueue(lambda: 10, lambda id: 1 if id == "app" else 10)
        release = asyncio.Event()

        async def hold(name, connection):
            async with queue.take(connection):
                started.append(name)
                await release.wait()

        started = []
        tasks = [asyncio.create_task(hold("app1", "app")), asyncio.create_task(hold("app2", "app"))]
        await settle()
        tasks += [asyncio.create_task(hold("x1", "x")), asyncio.create_task(hold("x2", "x"))]
        await settle()
        assert started == ["app1", "x1", "x2"]  # app2 waits for its own connection; the others pass it
        assert queue.counts("app") == {"running": 1, "waiting": 1}
        release.set()
        await asyncio.gather(*tasks)
        assert started == ["app1", "x1", "x2", "app2"] and queue.held() == 0
    run(main())


def test_the_oldest_eligible_goes_first_and_nobody_starves():
    async def main():
        queue = runq.RunQueue(lambda: 1)
        gates = [asyncio.Event() for _ in range(6)]
        order = []

        async def job(i):
            async with queue.take(f"c{i % 2}"):
                order.append(i)
                await gates[i].wait()

        tasks = []
        for i in range(6):
            tasks.append(asyncio.create_task(job(i)))
            await settle()
        assert order == [0]
        for i in range(6):
            gates[i].set()
            await settle(10)
        await asyncio.gather(*tasks)
        assert order == [0, 1, 2, 3, 4, 5]  # one place: strictly the order they asked in
        assert queue.held() == 0
    run(main())


def test_a_late_run_of_a_free_connection_passes_a_blocked_older_one():
    async def main():
        queue = runq.RunQueue(lambda: 3, lambda id: 1)
        release, started = asyncio.Event(), []

        async def job(name, connection):
            async with queue.take(connection):
                started.append(name)
                await release.wait()

        t = [asyncio.create_task(job("a1", "a"))]
        await settle()
        t.append(asyncio.create_task(job("a2", "a")))
        await settle()
        t.append(asyncio.create_task(job("b1", "b")))
        await settle()
        assert started == ["a1", "b1"]
        a2 = next(x for x in queue.waiting if x.connection == "a")
        assert queue.position(a2) == 1  # only its own connection's older runs count
        release.set()
        await asyncio.gather(*t)
        assert started == ["a1", "b1", "a2"]
    run(main())


def test_position_counts_down_while_others_finish():
    async def main():
        queue = runq.RunQueue(lambda: 2)
        gates = [asyncio.Event() for _ in range(5)]

        async def job(i, ticket):
            async with queue.take("x", None, ticket):
                await gates[i].wait()

        tickets = [queue.ticket("x") for _ in range(5)]
        tasks = [asyncio.create_task(job(i, tickets[i])) for i in range(5)]
        await settle()
        assert [queue.position(t) for t in tickets] == [0, 0, 1, 2, 3]
        gates[0].set()
        await settle()
        assert [queue.position(t) for t in tickets] == [0, 0, 0, 1, 2]
        for g in gates:
            g.set()
        await asyncio.gather(*tasks)
        assert [queue.position(t) for t in tickets] == [0] * 5
    run(main())


def test_cancel_while_waiting_leaves_the_queue_and_cancel_while_running_gives_the_place_back():
    async def main():
        queue = runq.RunQueue(lambda: 1)
        release = asyncio.Event()

        async def job(ticket):
            async with queue.take("x", None, ticket):
                await release.wait()

        first, second, third = queue.ticket("x"), queue.ticket("x"), queue.ticket("x")
        t1, t2, t3 = (asyncio.create_task(job(t)) for t in (first, second, third))
        await settle()
        assert queue.waiting == [second, third]
        t2.cancel()
        await settle()
        assert queue.waiting == [third] and queue.held() == 1
        t1.cancel()  # the running one: its place goes to the next waiting
        await settle()
        assert third.granted and queue.held() == 1 and not queue.waiting
        release.set()
        await t3
        assert queue.held() == 0 and queue.running == {}
        with pytest.raises(asyncio.CancelledError):
            await t1
    run(main())


def test_cancel_in_the_same_moment_as_the_grant_does_not_leak_a_place():
    async def main():
        queue = runq.RunQueue(lambda: 1)
        release = asyncio.Event()

        async def holder():
            async with queue.take("x"):
                await release.wait()

        async def waiter():
            async with queue.take("x"):
                pass

        h = asyncio.create_task(holder())
        await settle()
        w = asyncio.create_task(waiter())
        await settle()
        release.set()
        await settle(1)  # the holder gives its place back and the waiter is granted ...
        w.cancel()  # ... and is stopped in the same moment
        await asyncio.gather(h, w, return_exceptions=True)
        await settle()
        assert queue.held() == 0 and not queue.waiting
    run(main())


def test_starts_are_spaced_by_the_stagger(monkeypatch):
    monkeypatch.setattr(runq, "STAGGER", 0.1)

    async def main():
        queue = runq.RunQueue(lambda: 20)
        stamps = []

        async def start():
            await queue.stagger()
            stamps.append(time.monotonic())

        await asyncio.gather(*[start() for _ in range(6)])
        return stamps
    stamps = run(main())
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    # Each stamp is taken when its task wakes, so one gap may lose a clock tick (about 16 ms on Windows) that
    # the next gap gains; the starts as a whole are still spaced by the stagger.
    assert len(gaps) == 5 and min(gaps) >= 0.075, gaps
    assert stamps[-1] - stamps[0] >= 5 * 0.1 - 0.02, gaps


def test_stagger_keeps_the_order_they_asked_in(monkeypatch):
    monkeypatch.setattr(runq, "STAGGER", 0.02)

    async def main():
        queue, order = runq.RunQueue(lambda: 20), []

        async def start(i):
            await queue.stagger()
            order.append(i)

        tasks = []
        for i in range(8):
            tasks.append(asyncio.create_task(start(i)))
            await asyncio.sleep(0)
        await asyncio.gather(*tasks)
        return order
    assert run(main()) == list(range(8))


def test_a_backed_off_connection_waits_while_others_run_and_goes_on_by_the_timer():
    async def main():
        until = {"a": time.time() + 0.4}
        queue = runq.RunQueue(lambda: 5, None, lambda id: until.get(id) if until.get(id, 0) > time.time() else None)
        done = []

        async def job(name, connection):
            async with queue.take(connection):
                done.append((name, time.monotonic()))

        began = time.monotonic()
        tasks = [asyncio.create_task(job("a1", "a")), asyncio.create_task(job("a2", "a")),
                 asyncio.create_task(job("b1", "b")), asyncio.create_task(job("b2", "b"))]
        await asyncio.sleep(0.1)
        assert sorted(n for n, _ in done) == ["b1", "b2"]  # a is held back, b is not
        waiting = [t for t in queue.waiting]
        assert [t.connection for t in waiting] == ["a", "a"] and queue.position(waiting[0]) == 1
        await asyncio.gather(*tasks)  # nobody pokes the queue: the timer does
        late = {n: t - began for n, t in done}
        assert late["a1"] >= 0.35 and late["a2"] >= 0.35 and late["b1"] < 0.2
        assert queue.held() == 0 and not queue.waiting
    run(main())


def test_poke_looks_again_after_the_backoff_is_lifted():
    async def main():
        state = {"until": time.time() + 60}
        queue = runq.RunQueue(lambda: 5, None, lambda id: state["until"])
        task = asyncio.create_task(queue.wait(queue.ticket("a")))
        await settle()
        assert len(queue.waiting) == 1
        state["until"] = None
        queue.poke()
        await asyncio.wait_for(task, 1)
        assert queue.held() == 1
    run(main())


def test_move_changes_the_connection_of_a_waiting_and_a_running_ticket():
    async def main():
        queue = runq.RunQueue(lambda: 5, lambda id: 1)
        t1 = queue.ticket("a")
        await queue.wait(t1)
        assert queue.running == {"a": 1}
        queue.move(t1, "b")
        assert queue.running == {"b": 1} and t1.connection == "b"
        queue.give_back(t1)
        assert queue.running == {} and queue.held() == 0
    run(main())


def test_it_is_a_semaphore_for_the_older_callers():
    async def main():
        queue = runq.RunQueue(lambda: 2)
        assert not queue.locked()
        async with queue:
            assert queue.held() == 1 and not queue.locked()
            await queue.acquire()
            assert queue.held() == 2 and queue.locked()
            blocked = asyncio.create_task(queue.acquire())
            await settle()
            assert not blocked.done()
            queue.release()
            await asyncio.wait_for(blocked, 1)
            assert queue.held() == 2
            queue.release()
            assert queue.held() == 1
        await settle()
        assert queue.held() == 0 and not queue.locked() and not queue.waiting
        queue.release()  # more releases than acquires is harmless
        assert queue.held() == 0
    run(main())


def test_the_total_can_change_between_decisions():
    async def main():
        size = {"n": 1}
        queue = runq.RunQueue(lambda: size["n"])
        release, started = asyncio.Event(), []

        async def job(i):
            async with queue.take("x"):
                started.append(i)
                await release.wait()

        tasks = [asyncio.create_task(job(i)) for i in range(4)]
        await settle()
        assert started == [0]
        size["n"] = 3
        queue.poke()
        await settle()
        assert started == [0, 1, 2]
        release.set()
        await asyncio.gather(*tasks)
    run(main())


# --- stress ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("seed", [1, 2])
def test_two_hundred_runs_over_twenty_workers_with_failures_and_stops(seed):
    rng = random.Random(seed)
    ids = ["a", "b", "c", "d"]
    limits = {"a": 3, "b": 20, "c": 1, "d": 7}

    async def main():
        queue = runq.RunQueue(lambda: 20, lambda id: limits[id])
        watch, recorded, tasks = Watch(queue), [], {}

        async def question(n):
            connection = ids[n % 4]
            ticket = queue.ticket(connection, f"chat{n}")
            try:
                async with queue.take(connection, f"chat{n}", ticket):
                    watch.order.append(n)
                    watch.now_on[connection] = watch.now_on.get(connection, 0) + 1
                    watch.most_on[connection] = max(watch.most_on.get(connection, 0), watch.now_on[connection])
                    watch.most = max(watch.most, sum(watch.now_on.values()))
                    try:
                        await asyncio.sleep(rng.random() * 0.02)
                        if rng.random() < 0.15:
                            raise RuntimeError("boom")
                    finally:
                        watch.now_on[connection] -= 1
                recorded.append((n, "ok"))
            except asyncio.CancelledError:
                recorded.append((n, "stopped"))
            except RuntimeError:
                recorded.append((n, "failed"))

        async def worker(w):
            for n in range(w, 200, 20):
                tasks[n] = asyncio.create_task(question(n))
                await asyncio.sleep(rng.random() * 0.003)
                if rng.random() < 0.2:
                    tasks[n].cancel()
                await asyncio.wait({tasks[n]})
                assert tasks[n].done()

        await asyncio.gather(*[worker(w) for w in range(20)])
        return queue, watch, recorded

    queue, watch, recorded = run(main())
    assert sorted(n for n, _ in recorded) == list(range(200))  # each question exactly once
    assert {s for _, s in recorded} == {"ok", "failed", "stopped"}
    assert watch.most <= 20 and all(watch.most_on[i] <= limits[i] for i in ids)
    assert queue.waiting == [] and queue.held() == 0 and queue.running == {}


def test_two_hundred_runs_all_at_once_over_a_small_total():
    async def main():
        queue = runq.RunQueue(lambda: 20, lambda id: 5 if id == "a" else 20)
        watch = Watch(queue)
        await asyncio.gather(*[watch.job("a" if n % 3 == 0 else "b", n, 0.001) for n in range(200)])
        return queue, watch
    queue, watch = run(main())
    assert sorted(watch.order) == list(range(200)) and watch.most <= 20 and watch.most_on["a"] <= 5
    assert queue.held() == 0 and not queue.waiting
