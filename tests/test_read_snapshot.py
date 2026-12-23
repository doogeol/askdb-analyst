"""Concurrent answers read one published version. No personal files, AI, or external services."""
import asyncio
import os
import shutil
import threading
from types import SimpleNamespace

import pytest

from askdb import read_snapshot, scoped
from askdb.config import Project


@pytest.fixture
def data(tmp_path):
    project = Project(tmp_path / "shop")
    project.init()
    project.warehouse.write_bytes(b"old")
    return project, SimpleNamespace(sync={}, readers=0)


def swap(project):
    replacement = project.root / "publish"
    shutil.copy2(project.warehouse, replacement)
    before = replacement.stat()
    replacement.write_bytes(b"new")
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(project.warehouse)


@pytest.mark.parametrize("copy_file", [True, False])
def test_single_read_copy_per_version_during_a_real_atomic_replace(data, monkeypatch, copy_file):
    project, hub = data
    if not copy_file and os.name == "nt":
        pytest.skip("The Windows file sharing mode uses a separate copy.")
    monkeypatch.setattr(read_snapshot, "COPY_FILE", copy_file)

    async def test():
        async with read_snapshot.use(project, hub) as early:
            assert hub.readers == 0
            assert early.root == project.root and early.warehouse != project.warehouse
            async with read_snapshot.use(project, hub) as also:
                assert also.warehouse == early.warehouse
            swap(project)
            async with read_snapshot.use(project, hub) as later:
                assert early.warehouse.read_bytes() == b"old"
                assert later.warehouse.read_bytes() == b"new"
                assert later.warehouse != early.warehouse
            assert not later.warehouse.exists()
        assert not early.warehouse.exists() and project.warehouse.read_bytes() == b"new"

    asyncio.run(test())


def test_consecutive_scoped_requests_reuse_one_restricted_copy_until_publication(data, monkeypatch):
    project, hub = data
    monkeypatch.setattr(scoped, "_strip", lambda path, sources: None)

    async def test():
        versions = []
        for _ in range(2):
            async with read_snapshot.use(project, hub) as pinned:
                versions.append(scoped.narrowed(pinned, ["selected"]).warehouse)
        assert versions[0] == versions[1]
        swap(project)
        async with read_snapshot.use(project, hub) as pinned:
            result = scoped.narrowed(pinned, ["selected"])
            assert result.warehouse != versions[0] and result.warehouse.read_bytes() == b"new"

    asyncio.run(test())


def test_filesystem_without_snapshots_keeps_publication_safe_and_allows_nested_use(data, monkeypatch):
    project, hub = data

    def unavailable(*_):
        raise PermissionError("unavailable")

    monkeypatch.setattr(read_snapshot, "_retain", unavailable)

    async def test():
        async with read_snapshot.use(project, hub) as fallback:
            assert hub.readers == 1 and fallback.warehouse == project.warehouse
            hub.sync["swapping"] = True
            async with read_snapshot.use(fallback, hub) as nested:
                assert nested is fallback and hub.readers == 1
        assert not hub.readers and project.warehouse.exists()

    asyncio.run(asyncio.wait_for(test(), 3))


def test_cancel_while_acquiring_keeps_the_gate_and_drops_the_temporary_copy(data, monkeypatch):
    project, hub = data
    ready, finish = threading.Event(), threading.Event()
    real = read_snapshot._retain

    def delayed(source):
        ready.set()
        assert finish.wait(10)
        return real(source)

    monkeypatch.setattr(read_snapshot, "_retain", delayed)

    async def start():
        async with read_snapshot.use(project, hub):
            pytest.fail("cancelled before publication")

    async def test():
        task = asyncio.create_task(start())
        try:
            assert await asyncio.to_thread(ready.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert hub.readers == 1
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not hub.readers
        assert not list((project.root / "scoped" / "answers").glob("*"))
        assert project.warehouse.read_bytes() == b"old"

    asyncio.run(test())


def test_reader_waiting_for_publication_never_occupies_the_last_model_slot(data):
    """A research reader on the fallback path may need this slot before it can let the writer swap."""
    from askdb import backends, web

    project, _ = data

    async def test():
        hub = web.Hub()
        hub.sync.update(running=True, swapping=True)
        slots = asyncio.Semaphore(1)
        ask = web.Ask("new", "chat", "question", 1, "k", None, None, scheduled_result={})
        job = asyncio.create_task(web.run_ask(project, hub, ask, backends.Choice("opencode", None, None), slots))
        try:
            await asyncio.sleep(0)
            assert not job.done()
            assert not slots.locked()
        finally:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        assert not hub.readers and not slots.locked()

    asyncio.run(test())


def test_next_reader_reclaims_only_copies_left_by_a_dead_owner(data):
    from askdb import osdep

    project, hub = data
    folder = project.root / "scoped" / "answers"
    folder.mkdir(parents=True)
    stale = folder / ("a" * 20 + "-0-1-2-3.lock")
    busy = folder / ("b" * 20 + "-0-2-3-4.lock")
    other = folder / "user.lock"
    for entry in (stale, busy, other):
        entry.touch()
        entry.with_suffix(".duckdb").write_bytes(b"example")
        entry.with_suffix(".building").touch()

    async def test():
        with busy.open("r+b") as reader:
            assert osdep.try_lock(reader)
            try:
                async with read_snapshot.use(project, hub) as pinned:
                    assert pinned.warehouse.read_bytes() == b"old"
                    for suffix in (".duckdb", ".building", ".lock"):
                        assert busy.with_suffix(suffix).is_file()
                        assert other.with_suffix(suffix).is_file()
                        assert not stale.with_suffix(suffix).exists()
            finally:
                osdep.unlock(reader)

    asyncio.run(test())


def test_model_queue_does_not_hold_up_a_publication_on_a_volume_without_copies(data, monkeypatch):
    from askdb import backends, web

    project, _ = data

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr(read_snapshot, "_retain", fail)

    async def test():
        hub = web.Hub()
        slots = asyncio.Semaphore(0)
        ask = web.Ask("new", "chat", "question", 1, "k", None, None, scheduled_result={})
        job = asyncio.create_task(web.run_ask(project, hub, ask, backends.Choice("opencode", None, None), slots))
        try:
            await asyncio.sleep(.05)
            assert not job.done()
            assert hub.readers == 0
            hub.sync.update(running=True, swapping=True)
            slots.release()
            await asyncio.sleep(.05)
            assert not job.done() and not slots.locked() and not hub.readers
        finally:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job

    asyncio.run(test())
