"""Shared state under ~20 overlapping runs: stores written from threads, the settings file, narrowed
copies, and the per-account turn limit."""
import asyncio
import threading
import time

import pytest

from askdb import app_usage, backends, chats, scoped
from askdb.chats import ChatStore
from askdb.config import Project

N = 20


def together(work, n=N):
    gate, errors = threading.Barrier(n), []

    def run(i):
        try:
            gate.wait()
            work(i)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors, errors


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "p")
    p.init()
    return p


def test_chat_appends_from_many_threads_lose_nothing(project):
    store = ChatStore(project)
    ids = [store.create("chat", None)["id"] for _ in range(4)]

    def work(i):
        cid = ids[i % 4]
        store.append(cid, {"id": f"e{i}", "question": f"q{i}", "at": "2026-12-11T10:00:00", "error": None})
        store.record_time("k", float(i))
        other = ChatStore(project)  # a second store on the same folder shares the lock
        other.create("folder", None, f"f{i}")

    together(work)
    assert sum(n["count"] for n in store.tree()[1] if n["type"] == "chat") == N
    assert sum(len(store.entries(c)) for c in ids) == N
    assert len({e["id"] for c in ids for e in store.entries(c)}) == N
    assert store.estimate("k")["n"] == min(N, chats.SAMPLES)


def test_concurrent_record_proof_keeps_all_proofs(tmp_path):
    keep = backends.KEEP_PROOFS
    count = min(N, keep)

    def work(i):
        backends.record_proof(f"key{i}", True, [])

    together(work, count)
    settings, error = backends.load_settings()
    assert error is None
    assert {p["key"] for p in settings["proofs"]} == {f"key{i}" for i in range(count)}


def test_same_scope_narrowed_at_once_builds_once_and_every_caller_has_a_copy(project, monkeypatch):
    import duckdb

    duckdb.connect(str(project.warehouse)).close()
    built = []

    def fake_strip(path, only):
        built.append(path)
        time.sleep(0.2)

    monkeypatch.setattr(scoped, "_strip", fake_strip)
    got = []

    def work(i):
        got.append(scoped.narrowed(project, ["a", "b"]).warehouse)

    together(work)
    assert len(built) == 1 and len(set(got)) == 1 and got[0].is_file()
    assert [p.name for p in got[0].parent.iterdir()] == [got[0].name]  # no .building left


def test_app_lock_default_is_a_lock_and_parallel_a_semaphore():
    async def go():
        one = backends.app_lock("x")
        assert isinstance(one, asyncio.Lock) and backends.app_lock("x") is one
        many = backends.app_lock("x", 3)
        assert isinstance(many, asyncio.Semaphore) and backends.app_lock("x", 3) is many and many is not one
        for _ in range(3):
            await many.acquire()
        assert many.locked()

    asyncio.run(go())


def test_turn_admits_parallel_and_the_next_waits():
    async def go():
        inside, release, told = [], asyncio.Event(), []

        async def one(i):
            async with app_usage.turn("claude_code", "click", lambda: told.append(i), poll=0.02, parallel=3):
                inside.append(i)
                await release.wait()

        tasks = [asyncio.ensure_future(one(i)) for i in range(4)]
        await asyncio.sleep(0.4)
        assert len(inside) == 3 and len(told) == 1  # the fourth waits
        assert app_usage._running.get("claude_code") == "click"
        release.set()
        await asyncio.gather(*tasks)
        assert len(inside) == 4
        assert "claude_code" not in app_usage._running and "claude_code" not in app_usage._turns

    asyncio.run(go())


def test_turn_parallel_one_still_serialises():
    async def go():
        inside, release = [], asyncio.Event()

        async def one(i):
            async with app_usage.turn("claude_code", "click", poll=0.02):
                inside.append(i)
                await release.wait()

        tasks = [asyncio.ensure_future(one(i)) for i in range(2)]
        await asyncio.sleep(0.3)
        assert len(inside) == 1
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(go())
