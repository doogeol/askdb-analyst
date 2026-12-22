"""Fast answer notifications are scoped to one question and never carry content."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest

from askdb import agent, web
from askdb.config import Project
from test_web import CHATS, ask, client, new_chat, post, show, until


@pytest.fixture
def chat(tmp_path, monkeypatch):
    project = Project(tmp_path / "ws/shop")
    project.init()
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setattr(web.ctxwindow, "ask_anthropic", AsyncMock())
    with client(project.root.parent) as c:
        yield c, new_chat(c, mode="plain")


@pytest.mark.parametrize("outcome", ["ok", "cancel", "failed"])
def test_chat_update_waits_for_draft_then_saved_answer(chat, monkeypatch, outcome):
    c, cid = chat
    draft = threading.Event()
    finish = threading.Event()

    async def answer(*args, on_report, **kwargs):
        while not draft.is_set():
            await asyncio.sleep(.01)
        on_report("처리 중인 답변")
        while not finish.is_set():
            await asyncio.sleep(.01)
        if outcome == "failed":
            return None, "작업 오류"
        return agent.Answer(text="최종 답변"), None

    monkeypatch.setattr(web, "answered", answer)
    result = ask(c, cid, "개인 질문")
    assert result.status_code == 202, result.text
    key = result.json()["id"]
    endpoint = f"{CHATS}/{cid}/answer-update?id={key}"
    item = c.app.state.hubs["shop"].asks[cid]
    assert c.get(endpoint + "x").json() == {"changed": True}
    with ThreadPoolExecutor(max_workers=4) as pool:
        task = pool.submit(c.get, endpoint)
        until(lambda: item.listeners == 1)
        assert not task.done()
        draft.set()
        assert task.result(timeout=3).json() == {"changed": True}
        # No notification is lost when the report arrives before the request.
        assert c.get(endpoint).json() == {"changed": True}
        assert show(c, cid)["running"]["draft"] == "처리 중인 답변"
        watchers = [pool.submit(c.get, endpoint + "&draft=1") for _ in range(4)]
        until(lambda: item.listeners == 4)
        assert c.get(endpoint + "&draft=1").json() == {"changed": False, "busy": True}
        if outcome == "cancel":
            assert post(c, f"{CHATS}/{cid}/cancel").json()["cancelled"]
        else:
            finish.set()
        for task in watchers:
            assert task.result(timeout=3).json() == {"changed": True}
    saved = show(c, cid)
    assert saved["running"] is None
    assert item.listeners == 0
    entry = saved["entries"][-1]
    assert entry["id"] == key
    assert bool(entry.get("error")) == (outcome != "ok")
    if outcome == "ok":
        assert 0 < entry["timing"]["first_text"] <= entry["timing"]["time_split"]["total"]
    else:
        assert "first_text" not in entry["timing"]
    assert c.get(endpoint).json() == {"changed": True}


def test_chat_update_timeout_cannot_end_the_question(chat, monkeypatch):
    c, cid = chat

    async def answer(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(web, "answered", answer)
    monkeypatch.setattr(web, "ANSWER_WAIT", .03)
    key = ask(c, cid).json()["id"]
    url = f"{CHATS}/{cid}/answer-update?id={key}"
    assert c.get(url).json() == {"changed": False}
    assert show(c, cid)["running"]["id"] == key
    assert c.app.state.hubs["shop"].asks[cid].listeners == 0
    assert post(c, f"{CHATS}/{cid}/cancel").json()["cancelled"]


def test_many_windows_do_not_block_cancel_or_keep_the_model_alive(chat, monkeypatch):
    import httpx2
    from test_web import BASE, PORT, POST, TOKEN

    c, cid = chat

    async def answer(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(web, "answered", answer)
    key = ask(c, cid).json()["id"]
    item = c.app.state.hubs["shop"].asks[cid]
    url = f"{CHATS}/{cid}/answer-update?id={key}"

    monkeypatch.setattr(web, "ANSWER_WAIT", 15)

    async def windows():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=c.app), base_url=BASE) as http:
            assert (await http.get(url)).status_code == 401
            http.cookies.set(f"askdb_{PORT}", TOKEN)
            requests = [asyncio.create_task(http.get(url)) for _ in range(100)]
            async def settled():
                while sum(r.done() for r in requests) < 96:
                    await asyncio.sleep(.01)
            await asyncio.wait_for(settled(), 8)
            done, pending = await asyncio.wait(requests, timeout=0)
            assert len(pending) == item.listeners == 4
            assert all(r.result().json() == {"changed": False, "busy": True} for r in done)
            reply = await http.post(f"{CHATS}/{cid}/cancel", json={}, headers=POST)
            assert reply.json()["cancelled"]
            assert all(r.json() == {"changed": True} for r in await asyncio.gather(*pending))
            assert item.listeners == 0

    c.portal.call(windows)


def test_retry_drops_the_failed_first_text():
    item = web.Ask("q", "c", "question", 0, "key", None, None)
    item.heard_report("   ")
    assert item.first_text is None
    item.heard_report("temporary")
    assert item.first_text is not None
    item.retrying({"n": 1, "of": 3, "why": "network"})
    assert item.first_text is None and item.draft is None
    item.heard_report("accepted")
    assert item.first_text is not None
