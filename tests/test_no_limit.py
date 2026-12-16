"""No AI task has a time limit: it ends when it answers, when its process or connection ends, or when a
person stops it, and a reply that was cut off is refused."""
import asyncio
import json

import pytest

from askdb import agent, backends, cli_opencode, osdep, wiki_build
from conftest import gone
from test_backends import ask, chosen, prove, shop  # noqa: F401


def test_there_is_no_time_limit_unless_somebody_sets_one(monkeypatch):
    assert backends.time_limit() is None
    for given in ("", "0", "-5", "자주"):
        monkeypatch.setenv("ASKDB_CLI_TIMEOUT", given)
        assert backends.time_limit() is None
    monkeypatch.setenv("ASKDB_CLI_TIMEOUT", "90")
    assert backends.time_limit() == 90


def hanging(fake_cli, shop):
    assert prove()["ok"]
    fake_cli.mode("hang")

    async def start(run):
        task = asyncio.create_task(run)
        while not fake_cli.pids():
            assert not task.done(), task
            await asyncio.sleep(0.05)
        return task

    return start


def test_a_stopped_question_kills_the_whole_group(fake_cli, shop):
    start = hanging(fake_cli, shop)

    async def go():
        task = await start(backends.ask_cli(shop, "금액은?", [], chosen()))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert all(gone(pid) for pid in fake_cli.pids())


def test_a_stopped_wiki_call_kills_the_whole_group(fake_cli, shop):
    start = hanging(fake_cli, shop)

    async def go():
        task = await start(backends.complete(chosen(), "고치세요\n" + wiki_build.TOOL_LINE, shop.root))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert all(gone(pid) for pid in fake_cli.pids())


def test_a_server_that_dies_ends_the_run_with_an_error(fake_cli, shop, monkeypatch):
    start = hanging(fake_cli, shop)
    monkeypatch.setattr(backends, "SERVER_GONE_WAIT", 0.2)
    servers, real = [], backends.start_server

    async def spy(adapter, exe, run_dir, server):
        await real(adapter, exe, run_dir, server)
        servers.append(server.proc)

    monkeypatch.setattr(backends, "start_server", spy)

    async def go():
        task = await start(backends.ask_cli(shop, "금액은?", [], chosen()))
        osdep.kill_tree(servers[0].pid, True)
        with pytest.raises(backends.BackendError, match=backends.SERVER_GONE):
            await asyncio.wait_for(task, 20)

    asyncio.run(go())
    assert all(gone(pid) for pid in fake_cli.pids())


def test_a_step_that_ended_at_the_length_limit_is_seen():
    def event(kind, **part):
        return cli_opencode.parse_event(json.dumps({"type": kind, "part": part}))

    assert event("step_finish", reason="length") == event("step-finish", finish="max_tokens") == {"cut": True}
    assert event("step_start") is None
    # An ordinary end of a step: counted for the 시간 내역 and the budget of turns, with its tokens when given.
    assert event("step_finish", reason="stop") == {"step": {}}
    assert event("step_finish", reason="stop", tokens={"input": 12, "output": 3}) == {"step": {"in": 12, "out": 3}}


def test_a_broken_stream_is_said_in_words():
    class ReadError(Exception):
        pass

    ReadError.__module__ = "httpx2"
    assert agent.describe_error(ReadError("x")) == "API 와의 연결이 끊겼습니다. 다시 시도하세요."


def test_a_model_with_a_lower_output_limit_is_asked_again_with_its_own():
    import anthropic

    from conftest import Streams

    def bad(message):
        exc = anthropic.BadRequestError.__new__(anthropic.BadRequestError)
        Exception.__init__(exc, message)
        return exc

    asked = []

    async def create(**request):
        asked.append(request["max_tokens"])
        if request["max_tokens"] > 32000:
            raise bad("max_tokens: 64000 > 32000, which is the maximum allowed number of output tokens "
                      "for claude-opus-4-1")
        return "reply"

    class Client:
        class beta:
            messages = Streams(create)

    assert asyncio.run(agent.create(Client, model="m", max_tokens=agent.MAX_OUTPUT, messages=[])) == "reply"
    assert asked == [agent.MAX_OUTPUT, 32000]

    async def refused(**request):  # any other refusal is the caller's
        asked.append(request["max_tokens"])
        raise bad("messages: bad")

    Client.beta.messages = Streams(refused)
    asked.clear()
    with pytest.raises(anthropic.BadRequestError):
        asyncio.run(agent.create(Client, model="m", max_tokens=agent.MAX_OUTPUT, messages=[]))
    assert asked == [agent.MAX_OUTPUT]
