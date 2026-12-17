"""Review fixes of 대화 세션 유지: a per-turn tool budget on a kept server, servers a crash left, and the
settings payload. The stand-ins only."""
import asyncio
import json
import os
import subprocess
import sys
import threading

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from askdb import backends, keepsession, keepsession_run
from askdb.mcp_server import Tally
from test_apps import shop  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX")


def lines(trace):
    return [json.loads(x) for x in trace.read_text(encoding="utf-8").splitlines()]


def test_the_tool_budget_is_each_turns_own(tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.write_text("")
    tally = Tally(trace, 2)

    def call():
        with tally.call("run_sql"):
            pass

    for _ in range(2):
        call()
    with pytest.raises(ToolError):
        call()
    with pytest.raises(ToolError):
        call()
    assert [e["t"] for e in lines(trace)].count("budget") == 1
    trace.write_text("")  # the kept server's next turn: askdb emptied the trace
    call()
    call()
    with pytest.raises(ToolError):
        call()
    assert [e["t"] for e in lines(trace)].count("budget") == 1  # said again for this turn


def test_one_trace_is_one_budget(tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.write_text("")
    tally = Tally(trace, 1)
    with tally.call("run_sql"):
        pass
    for _ in range(3):
        with pytest.raises(ToolError):
            with tally.call("run_sql"):
                pass


def serving(tmp_path, name="serve"):
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", name], start_new_session=True)


@pytest.fixture
def area(tmp_path, monkeypatch):
    monkeypatch.setattr(keepsession, "base", lambda: tmp_path / "sessions")
    return tmp_path / "sessions"


def test_leftover_servers_of_a_crashed_askdb_are_killed_and_others_not(area):
    mine, other, reused = serving(area), serving(area), serving(area, "something")
    dead_owner = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_owner.wait()
    try:
        keepsession_run._record(mine.pid)
        keepsession_run._record(other.pid)
        entries = keepsession_run._pid_read()
        assert {e["pid"] for e in entries} == {mine.pid, other.pid}
        assert oct(os.stat(area / keepsession_run.PIDFILE).st_mode & 0o777) == "0o600"
        # mine and `reused` belong to a crashed askdb; `reused` is no longer the process recorded
        crashed = {mine.pid, reused.pid}
        for e in entries:
            if e["pid"] in crashed:
                e["owner"] = dead_owner.pid
        wrong = {"pid": reused.pid, "start": "1", "owner": dead_owner.pid, "owner_start": "1"}
        keepsession_run._pid_write([*entries, wrong])
        assert keepsession_run.reap_leftovers() == 1
        mine.wait(timeout=5)
        assert other.poll() is None and reused.poll() is None  # live owner; and a pid that is not the recorded one
        assert [e["pid"] for e in keepsession_run._pid_read()] == [other.pid]
    finally:
        for p in (mine, other, reused):
            p.kill()
            p.wait()


def test_a_pool_closing_a_server_forgets_its_pid(area):
    child = serving(area)
    try:
        keepsession_run._record(child.pid)
        keepsession_run._unrecord(child.pid)
        assert keepsession_run._pid_read() == []
    finally:
        child.kill()
        child.wait()


def test_the_settings_payload_has_keep_session():
    shown = asyncio.run(backends.overview())["settings"]["keep_session"]
    assert shown == keepsession.check(None) or shown["on"] in (True, False)
    assert set(keepsession.DEFAULTS) <= set(shown)


def test_a_deletion_from_another_thread_is_done_on_the_pools_loop(shop, monkeypatch):
    async def work():
        pool = keepsession_run.pool()
        mark = (str(keepsession.area(shop)), keepsession.unit_key("chat", "x"))
        pool.entries[mark] = keepsession_run.Pooled(backends.Server(), "l", False, 0.0)
        seen = []
        real = pool.discard
        monkeypatch.setattr(pool, "discard", lambda m=None: seen.append(threading.get_ident()) or real(m))
        thread = threading.Thread(target=keepsession_run._dropped, args=(str(shop.root.resolve()), mark[1], "삭제"))
        thread.start()
        await asyncio.to_thread(thread.join)
        for _ in range(50):
            if not pool.entries:
                break
            await asyncio.sleep(0.01)
        assert not pool.entries and seen == [threading.get_ident()]

    asyncio.run(work())
