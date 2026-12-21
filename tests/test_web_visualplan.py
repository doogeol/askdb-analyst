"""The 시각화 만들기 route and the answer hook of web_visualplan (design F): the whole answer, each target and want,
400/404/409, merge order and the cap of 8, a plain-chat answer, and that only `visual_plan` is ever written."""
from __future__ import annotations

import json

import pytest

from askdb import chats, plainchat, visual_plan, visuals, web, web_visualplan
from askdb.config import Project
from test_web import client, new_chat, post, show

BASE = "/api/projects/shop"
CHATS = BASE + "/chats"
SETTINGS = {"visual_types": visual_plan.default_types(), "visual_max": 4}
STEPS = "처리 절차입니다.\n1. 접수한다\n2. 확인한다\n3. 승인한다\n4. 지급한다\n"
TABLE = "| 월 | 매출 |\n|---|---|\n| 1월 | 10 |\n| 2월 | 20 |\n| 3월 | 15 |\n| 4월 | 30 |\n"
RESULT = {"columns": ["월", "매출"], "rows": [[f"{m}월", 100 + m] for m in range(1, 6)], "truncated": False}


@pytest.fixture
def workspace(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    return tmp_path / "ws"


def add(workspace, cid, eid="e1", **fields):
    store = chats.ChatStore(Project(workspace / "shop"))
    entry = {"id": eid, "question": "월별 매출은?", "at": "2026-12-17T10:00:00", "text": STEPS + "\n" + TABLE, "result": RESULT,
             "chart": None, "sql": "SELECT 1", "assumptions": [], "error": None, "visuals": "off", "digest": "d", **fields}
    store.append(cid, entry)
    return entry


def url(cid, eid="e1"):
    return f"{CHATS}/{cid}/entries/{eid}/visuals"


def stored(c, cid, eid="e1"):
    return next(e for e in show(c, cid)["entries"] if e["id"] == eid)


def test_the_whole_answer_makes_a_plan_and_replaces_the_stored_one(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid)
        got = post(c, url(cid), {"target": None, "want": None})
        assert got.status_code == 200, got.text
        plan = got.json()["visual_plan"]
        assert plan["forced"] is True and plan["level"] == "off" and got.json()["added"] == len(plan["figures"]) >= 3
        assert {f["source"]["from"] for f in plan["figures"]} == {"sql", "md_table", "text"}
        assert stored(c, cid)["visual_plan"] == plan                                  # stored, and shown with the chat
        again = post(c, url(cid), {}).json()["visual_plan"]
        assert [f["id"] for f in again["figures"]] == [f["id"] for f in plan["figures"]]   # twice: one copy, replaced
        assert len([e for e in show(c, cid)["entries"] if e["id"] == "e1"]) == 1


def test_a_target_is_merged_in_front_and_the_list_is_cut_at_eight(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid, visual_plan={"v": 1, "level": "auto", "forced": False, "ms": 0.1, "decisions": [],
                                         "figures": [{"id": f"vp-0000000{i}", "kind": "diagram", "type": "flow", "category": "flow",
                                                      "caption": "x", "source": {"from": "text", "n": 0, "label": "답의 글"}, "score": .6,
                                                      "lang": "diagram", "text": "a -> b"} for i in range(8)]})
        got = post(c, url(cid), {"target": {"from": "md_table", "n": 0}, "want": "chart"}).json()
        plan = got["visual_plan"]
        assert got["added"] == 1 and plan["figures"][0]["source"] == {"from": "md_table", "n": 0, "label": "답의 표 1"}
        assert len(plan["figures"]) == 8 and plan["figures"][1]["id"] == "vp-00000000" and plan["forced"] is True
        assert plan["decisions"][0]["what"] == "답의 표 1" and plan["decisions"][0]["made"] == "선 그래프"
        twice = post(c, url(cid), {"target": {"from": "md_table", "n": 0}, "want": "chart"}).json()
        assert twice["added"] == 0 and [f["id"] for f in twice["visual_plan"]["figures"]] == [f["id"] for f in plan["figures"]]


@pytest.mark.parametrize("target, want, made", [
    ({"from": "sql", "n": 0}, "chart", "line"), ({"from": "md_table", "n": 0}, "chart", "line"),
    ({"from": "text", "n": 0}, "flow", "flow"), ({"from": "text", "n": 0}, None, "flow"),
    ({"from": "sql", "n": 0}, None, "line"), (None, "chart", "line"), (None, "flow", "flow")])
def test_each_target_and_want(workspace, target, want, made):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid)
        got = post(c, url(cid), {"target": target, "want": want})
        assert got.status_code == 200, got.text
        assert made in [f["type"] for f in got.json()["visual_plan"]["figures"]]
        if target:
            assert got.json()["added"] == 1


def test_a_miss_is_a_normal_200_with_its_reason(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid, text="서울이 가장 큽니다.", result={"columns": ["이름", "역할"], "rows": [["a", "x"], ["b", "y"]], "truncated": False})
        got = post(c, url(cid), {"target": {"from": "sql", "n": 0}, "want": "chart"})
        assert got.status_code == 200 and got.json()["added"] == 0
        assert got.json()["visual_plan"]["decisions"][0] == {"what": "SQL 결과", "made": None, "why": "건너뜀: 숫자 열이 없음"}


@pytest.mark.parametrize("body", [{"target": {"from": "nope", "n": 0}}, {"target": {"from": "sql", "n": -1}}, {"target": {"from": "sql", "n": "0"}},
                                  {"target": {"from": "sql", "n": True}}, {"target": {"from": "md_table", "n": 10000}},
                                  {"target": "sql"}, {"target": 3}, {"want": "pie"}, {"want": 1}, {"target": {"n": 0}}])
def test_a_bad_body_is_400(workspace, body):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid)
        assert post(c, url(cid), body).status_code == 400
        assert "visual_plan" not in stored(c, cid)


def test_a_body_over_one_kilobyte_is_refused(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid)
        assert post(c, url(cid), {"want": "chart", "pad": "x" * 2000}).status_code == 400


def test_unknown_entry_chat_target_and_stranger(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid, text="글만 있는 답입니다.", result=None)
        assert post(c, url(cid, "nope"), {}).status_code == 404
        assert post(c, url("c000000000000", "e1"), {}).status_code == 404
        assert post(c, url("bad id", "e1"), {}).status_code == 404
        for target in ({"from": "sql", "n": 0}, {"from": "md_table", "n": 0}, {"from": "md_table", "n": 5}):
            got = post(c, url(cid), {"target": target})
            assert got.status_code == 404 and got.json()["error"] == visual_plan.MISSING, target
        assert "visual_plan" not in stored(c, cid)
    with client(workspace, signed_in=False) as c:
        assert post(c, url(cid), {}).status_code in (401, 403)


def test_a_conversation_that_is_answering_is_409(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        add(workspace, cid)
        hub = c.app.state.hubs["shop"]
        hub.asks[cid] = object()                    # a question of this conversation is being answered
        try:
            got = post(c, url(cid), {})
            assert got.status_code == 409 and got.json()["code"] == "busy"
        finally:
            hub.asks.clear()
        assert "visual_plan" not in stored(c, cid)
        assert post(c, url(cid), {}).status_code == 200


def test_only_visual_plan_is_written_and_the_chat_node_does_not_move(workspace):
    with client(workspace) as c:
        cid = new_chat(c)
        before = add(workspace, cid)
        node = c.get(CHATS).json()
        post(c, url(cid), {})
        after = stored(c, cid)
        assert {k: v for k, v in after.items() if k != "visual_plan"} == before
        assert c.get(CHATS).json() == node


def test_a_plain_chat_answer_has_a_plan_from_its_text_alone(workspace):
    with client(workspace) as c:
        cid = new_chat(c, mode="plain")
        add(workspace, cid, result=None, sql=None, mode="plain", text=STEPS)
        got = post(c, url(cid), {}).json()["visual_plan"]
        assert [f["type"] for f in got["figures"]] == ["flow"] and got["figures"][0]["source"]["from"] == "text"


def test_the_hook_is_registered_plain_safe_and_the_status_carries_the_settings(workspace):
    with client(workspace) as c:
        assert plainchat.plain_safe(visual_plan.hook) is True          # marked when the routes are built
        status = c.get("/api/status").json()
        assert status["visual_types"] == visual_plan.default_types() and status["visual_max"] == 4 and status["visuals"] == "always"


def test_the_module_is_listed_in_web():
    source = open(web.__file__, encoding="utf-8").read()
    assert "web_relpics, web_visualplan," in source and "from . import web_visualplan" in source


# --- through a real answer ---------------------------------------------------------------------------------------------

import time
from types import SimpleNamespace as NS

import anthropic

from askdb import agent, sources
from askdb.model import sync
from conftest import Streams


@pytest.fixture
def api(monkeypatch):
    """A model that answers with what `reply` holds."""
    reply = {"answer": STEPS}

    class Messages(Streams):
        async def create(self, **kwargs):
            usage = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
            return NS(content=[NS(type="tool_use", id="t1", name="report", input=dict(reply))], stop_reason="tool_use", usage=usage)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    return NS(reply=reply)


@pytest.fixture
def synced(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "orders.csv").write_text("order_id,amount\n1,100\n", encoding="utf-8")
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    sources.add(project, str(tmp_path / "data"), "shop")
    sync(project)
    return tmp_path / "ws"


def answered(c, cid):
    for _ in range(600):
        shown = show(c, cid)
        if shown["running"] is None:
            return shown["entries"][-1]
        time.sleep(0.1)
    raise AssertionError("no answer")


def test_an_answer_gets_its_plan_from_the_hook_and_off_gets_none(api, synced):
    from askdb import backends

    with client(synced) as c:
        cid = new_chat(c)
        assert post(c, f"{CHATS}/{cid}/ask", {"question": "처리 절차는?", "keywords": "off"}).status_code == 202
        entry = answered(c, cid)
        plan = entry["visual_plan"]
        assert entry["visuals"] == "always" and plan["level"] == "always" and plan["forced"] is False
        assert [f["type"] for f in plan["figures"]] == ["flow"] and entry["text"].count("1. 접수한다") == 1   # the text is untouched
        off = new_chat(c)
        assert post(c, f"{CHATS}/{off}", {"visuals": "off"}, method="PATCH").status_code == 200
        assert post(c, f"{CHATS}/{off}/ask", {"question": "처리 절차는?", "keywords": "off"}).status_code == 202
        assert "visual_plan" not in answered(c, off)
        assert post(c, url(off, answered(c, off)["id"]), {}).json()["visual_plan"]["figures"]        # the button still works
        less = new_chat(c)
        assert post(c, f"{CHATS}/{less}", {"visuals": "less"}, method="PATCH").status_code == 200
        api.reply["answer"] = "서울이 가장 큽니다."
        assert post(c, f"{CHATS}/{less}/ask", {"question": "?", "keywords": "off"}).status_code == 202
        entry = answered(c, less)
        assert entry["visual_plan"]["level"] == "less" and entry["visual_plan"]["figures"] == []
