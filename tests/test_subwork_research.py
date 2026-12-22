"""딥리서치 on the sub-worker crew (askdb/subwork.py): the run queue bounds it, '깊게', the check of each section,
failures, the call ceiling, resume and stop. Fake models only."""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.testclient import TestClient

from askdb import backends, research, runq, subwork, web, web_connections
from askdb.config import Project
from test_research import Crash, Fake, default_sub, new, run
from test_research_web import BASE, READY, new_chat, send, until


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    project.warehouse.touch()
    return project


@pytest.fixture(autouse=True)
def limit(monkeypatch):
    monkeypatch.setattr(research, "global_limit", lambda: 8)


class Checking(Fake):
    """A `Fake` that also answers the check of a section: `verdicts(prompt)` -> the reviewer's JSON."""

    def __init__(self, verdicts=None, **kw):
        super().__init__(**kw)
        self.verdicts = verdicts or (lambda prompt: {"problems": [], "more": []})

    async def run(self, purpose, **kw):
        if purpose == "research-section-check":
            self.calls.append({"purpose": purpose, "prompt": kw["prompt"], "tools": False})
            return research.Reply(text=json.dumps(self.verdicts(kw["prompt"]), ensure_ascii=False))
        return await super().run(purpose, **kw)


def deep_store(project, **settings):
    return new(project, depth="deep", max_rounds=0, **settings)


def test_the_run_queue_bounds_the_workers_and_they_are_background(project, monkeypatch):
    choice = backends.Choice("claude_api", "fake-1", "saved")
    monkeypatch.setattr(backends, "current", lambda: ({}, choice, dict(READY)))
    monkeypatch.setattr(web_connections, "total", lambda: 2)
    taken = []
    real = runq.RunQueue.wait

    async def wait(self, ticket):
        await real(self, ticket)
        taken.append((ticket.priority, ticket.connection, self.held()))

    monkeypatch.setattr(runq.RunQueue, "wait", wait)
    fake = Fake(plan=[f"병렬 질문 {i}" for i in range(6)], delay=0.02)
    monkeypatch.setattr(research, "MODELS", fake)
    research.save_settings({"used": True, "concurrency": 6})
    with TestClient(web.create_app(project.root.parent, 8765, "tok"), base_url=BASE) as c:
        c.cookies.set("askdb_8765", "tok")
        cid = new_chat(c)
        rid = send(c, "POST", "/api/projects/shop/research", {"chat": cid, "question": "조사"}).json()["research"]["id"]
        assert until(c, rid, {"done", "failed"})["status"] == "done"
    assert len(taken) >= 6 + 2  # each sub-question and each section holds a place of its own
    assert {(p, conn) for p, conn, _ in taken} == {(runq.BACKGROUND, "claude_api")}
    assert max(held for _, _, held in taken) <= 2


def test_workers_follow_the_agent_setting_until_the_research_one_is_saved(project):
    subwork.save_settings({"workers": 2})
    assert research.settings_view()["concurrency"] == 2 and new(project).state()["concurrency"] == 2
    research.save_settings({"used": True})  # other settings saved: still the agent one
    assert research.concurrency() == 2
    research.save_settings({"concurrency": 3})
    assert research.concurrency() == 3 and new(project).state()["concurrency"] == 3


def test_deep_plans_up_to_24_and_reviews_three_rounds(project):
    subwork.save_settings({"depth": "deep"})
    research.save_settings({"max_calls": 500})
    store = new(project)
    state = store.state()
    assert state["depth"] == "deep" and state["max_rounds"] == 3

    def more(prompt, fake):
        n = fake.count("research-review")
        return {"contradictions": [], "gaps": [], "followups": [{"text": f"점검 {n} 추가 질문", "scopes": ["docs"]}]}

    fake = Checking(plan=[f"깊은 질문 {i}" for i in range(40)], review=more)
    state, _ = run(project, store, fake)
    assert state["status"] == "done", state
    assert fake.count("research-review") == 3
    assert len([q for q in store.plan()["questions"] if q["origin"] == "plan"]) == 24
    assert "24개" in next(c["prompt"] for c in fake.calls if c["purpose"] == "research-plan")
    assert fake.count("research-section-check") == 2
    assert "깊게" in state["estimate"]["text"] and subwork.COST_NOTE in state["estimate"]["text"]
    assert research.view(project, store.id)["max_rows"] > 24


def test_normal_depth_keeps_sixteen_and_checks_no_section(project):
    store = new(project, max_rounds=0)
    fake = Checking(plan=[f"질문 {i}" for i in range(40)])
    state, _ = run(project, store, fake)
    assert state["status"] == "done" and len(store.plan()["questions"]) == 16
    assert "4~16개" in next(c["prompt"] for c in fake.calls if c["purpose"] == "research-plan")
    assert fake.count("research-section-check") == 0 and research.view(project, store.id)["max_rows"] == 22


def test_a_section_check_asks_once_more_and_rewrites_once(project):
    store = deep_store(project)
    fake = Checking(lambda prompt: {"problems": ["인용이 근거와 다르다"],
                                    "more": [f"더 조사 {fake.count('research-section-check')}-{i}" for i in range(5)]})
    state, _ = run(project, store, fake)
    assert state["status"] == "done", state
    assert fake.count("research-section-check") == 2  # the rewrite is not checked again
    assert fake.count("research-section") == 4
    assert fake.count("research") == 4 + 2 * research.SECTION_MORE
    added = [q for q in store.plan()["questions"] if q.get("section")]
    assert [q["status"] for q in added] == ["done"] * 4 and {q["section"] for q in added} == {1, 2}
    rewrite = [c["prompt"] for c in fake.calls if c["purpose"] == "research-section"][-1]
    assert "[점검에서 나온 문제]" in rewrite and "인용이 근거와 다르다" in rewrite


def test_a_check_stopped_midway_does_not_ask_again(project):
    store = deep_store(project)
    verdict = lambda prompt: {"problems": [], "more": ["빠진 내용 조사"]}
    crash = Checking(verdict, crash_at=lambda purpose, fake: purpose == "research-section"
                     and fake.count("research-section") == 2)
    with pytest.raises(Crash):
        run(project, store, crash)
    asked = [q for q in store.plan()["questions"] if q.get("section")]
    assert research.view(project, store.id)["status"] == "interrupted" and asked
    again = Checking(verdict)
    state, _ = run(project, store, again)
    assert state["status"] == "done", state
    texts = [q["text"] for q in store.plan()["questions"]]
    assert texts.count("빠진 내용 조사") == 1


class Slow(Fake):
    """Sections end in the reverse order they began."""

    async def run(self, purpose, **kw):
        if purpose == "research-section":
            first = "규정" in kw["prompt"].split("\n", 1)[0]
            await asyncio.sleep(0.05 if first else 0.0)
            reply = await super().run(purpose, **kw)
            reply.text = "첫 절 [S1]." if first else "둘째 절 [S1]."
            return reply
        return await super().run(purpose, **kw)


def test_sections_are_merged_in_plan_order_however_they_end(project):
    store = new(project)
    state, _ = run(project, store, Slow())
    report = store.report()
    assert state["status"] == "done"
    assert report.index("## 규정") < report.index("첫 절") < report.index("## 숫자") < report.index("둘째 절")
    assert [p.name for p in sorted(store.sections.glob("0*.md"))] == ["01.md", "02.md"]


def test_one_failing_worker_leaves_the_others(project):
    def sub(prompt, live, n):
        if prompt == "하위 질문 2":
            raise RuntimeError("터짐")
        return default_sub(prompt, live, n)

    store = new(project)
    state, _ = run(project, store, Fake(sub=sub))
    assert state["status"] == "done"
    assert [q["status"] for q in store.plan()["questions"]] == ["done", "failed", "done", "done"]
    assert "workers" not in store.state()


def test_a_failing_section_stops_the_report_and_only_it_is_written_again(project):
    def section(prompt, fake):
        if "숫자" in prompt.split("\n", 1)[0]:
            raise research.ResearchError("모델 오류")
        return "본문 [S1]."

    store = new(project)
    state, _ = run(project, store, Fake(section=section))
    assert state["status"] == "failed" and state["error"] == "모델 오류" and store.report() is None
    assert [p.name for p in store.sections.glob("0*.md")] == ["01.md"]
    again = Fake()
    state, _ = run(project, store, again)
    assert state["status"] == "done" and again.count("research-section") == 1


def test_the_ceiling_keeps_what_finished_and_the_status_is_shown(project):
    store = new(project, max_calls=5, concurrency=2)
    lines = []
    fake = Fake(plan=[f"질문 {i}" for i in range(6)], delay=0.02)
    state, _ = run(project, store, fake, on_change=lambda rid: lines.append(
        (research.view(project, rid, running=True).get("workers") or {}).get("line")))
    assert state["status"] == "limit" and state["calls"] == 5 == len(fake.calls)
    done = [q for q in store.plan()["questions"] if q["status"] == "done"]
    assert len(done) == 3 and all(store.finding(q["id"]) for q in done)
    assert any(line and line.startswith("일꾼 2/2 · 조사 중 · 끝 0/6") for line in lines), lines
    assert research.view(project, store.id)["workers"] is None
    research.save_settings({"max_calls": 100})
    research.prepare_continue(project, store.id)
    again = Fake()
    state, _ = run(project, store, again)
    assert state["status"] == "done" and again.count("research") == 3


def test_stop_leaves_no_task_behind(project):
    store = deep_store(project, concurrency=3)

    async def scenario():
        fake = Checking(plan=[f"느린 질문 {i}" for i in range(6)], delay=5)
        engine = research.Engine(project, store.id, models=fake, live_names=[])
        task = asyncio.create_task(engine.run())
        for _ in range(500):
            await asyncio.sleep(0.01)
            if fake.running == 3:
                break
        assert fake.running == 3
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert asyncio.all_tasks() == {asyncio.current_task()} and fake.running == 0

    asyncio.run(scenario())
    assert store.state()["status"] == "stopped" and "workers" not in store.state()
