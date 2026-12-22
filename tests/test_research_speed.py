"""The speed work of 딥리서치 (docs/research-speed.md): reads of one turn at once, the research's shared pages, a slow
host skipped, a question told to answer when nothing new comes, '바로 쓰기' in the tool server, report ids in plan
order, and the outline asked during the last review. Fake pages and fake models only: nothing leaves this machine."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from askdb import agent, live, research
from test_research import Fake, new

SITE = {"name": "site", "url": "https://docs.example/", "type": "site", "live": True, "live_agreed": "x"}


@pytest.fixture
def project(tmp_path):
    from askdb.config import Project

    project = Project(tmp_path / "ws" / "shop")
    project.init()
    project.warehouse.touch()
    return project


@pytest.fixture
def pages(monkeypatch):
    """Fake pages under the real reader: {url: seconds the fetch takes}; every fetch is counted."""
    state = SimpleNamespace(slow={}, fetched=[], failing=set())

    def fetch(self, site, url):
        state.fetched.append(url)
        time.sleep(state.slow.get(url, 0))
        if url in state.failing:
            from askdb import website
            raise website.Failed("시간 초과")
        return {"source": site.name, "url": url, "fetched_at": "2026-12-17T10:00:00", "title": url[-3:],
                "text": f"{url} 본문 " * 5, "tables": [], "links": [], "anchors": []}

    monkeypatch.setattr(live.Reader, "_fetch", fetch)
    monkeypatch.setattr(live.Reader, "_pages_of", lambda self, site: {f"https://docs.example/p{i}" for i in range(20)})
    return state


def reader_of(project, rid="r0123456789", **kw):
    (project.root / "research" / rid).mkdir(parents=True, exist_ok=True)
    return live.Reader(project, ["site"], sources=[SITE], research=rid, pages=kw.get("pages", 50), requests=100)


def url(i):
    return f"https://docs.example/p{i}"


def test_a_page_read_by_one_sub_question_serves_the_others(project, pages):
    first, second = reader_of(project), reader_of(project)
    first.read(url(1))
    got = second.read(url(1))
    assert pages.fetched == [url(1)] and got["url"] == url(1) and "본문" in got["text"]
    other = live.Reader(project, ["site"], sources=[SITE], research="r9999999999")  # another research: its own
    other.read(url(1))
    assert pages.fetched == [url(1), url(1)]


def test_a_host_slow_twice_is_skipped_with_a_note(project, pages, monkeypatch):
    monkeypatch.setattr(live, "SLOW_PAGE", 0.05)
    # A Windows monotonic tick can be 15.6 ms. Keep both delays clearly beyond the threshold.
    pages.slow = {url(1): 0.15, url(2): 0.15}
    one = reader_of(project)
    one.read(url(1))
    one.read(url(2))
    with pytest.raises(live.Refused) as refused:
        reader_of(project).read(url(3))  # another sub-question of the same research skips it too
    assert live.SLOW in refused.value.reason and "docs.example" in refused.value.reason
    assert url(3) not in pages.fetched


def test_reads_with_nothing_new_end_in_a_request_to_answer(project, pages):
    reader = reader_of(project)
    reader.read(url(1))
    for _ in range(live.NO_NEW):
        reader.read(url(1))  # the same page again: nothing new
    with pytest.raises(live.Refused) as refused:
        reader.read(url(2))
    assert refused.value.reason == live.NOTHING_NEW
    fresh = reader_of(project)
    fresh.read(url(1))
    fresh.read(url(2))  # a new page in between starts the count again
    fresh.read(url(1))
    fresh.read(url(2))
    fresh.read(url(3))


def test_write_now_stops_reading(project, pages):
    reader = reader_of(project)
    reader.read(url(1))
    (project.root / "research" / "r0123456789" / "write-now").write_text("x")
    for target in (url(2), url(1)):
        with pytest.raises(live.Refused) as refused:
            reader.read(target)
        assert refused.value.reason == live.WRITING_NOW


def test_a_chat_question_reader_is_unchanged(project, pages):
    reader = live.Reader(project, ["site"], sources=[SITE])
    for _ in range(6):
        reader.read(url(1))  # no research: no nothing-new rule, no shared pages
    assert reader.folder is None


# --- reads of one turn at once ---------------------------------------------------------------------------

class Session:
    def __init__(self):
        self.now = self.most = 0
        self.order = []

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(name="read_web", description="", input_schema={})])

    async def call_tool(self, name, args):
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(0.2 if args["url"].endswith("1") else 0.05)
        self.now -= 1
        self.order.append(args["url"])
        text = json.dumps({"url": args["url"], "title": args["url"], "log": [
            {"t": "web", "kind": "page", "url": args["url"], "state": "ok", "title": "", "source": "site", "at": ""}]})
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], is_error=False)


class Client:
    def __init__(self):
        self.beta = SimpleNamespace(messages=self)
        self.seen = []

    def stream(self, **request):
        owner = self

        class Stream:
            async def __aenter__(self):
                owner.seen.append(list(request["messages"]))
                n = sum(1 for m in request["messages"] if m["role"] == "assistant")
                if n == 0:
                    content = [SimpleNamespace(type="tool_use", id=f"t{k}", name="read_web", input={"url": url(k)})
                               for k in (1, 2, 3)]
                else:
                    content = [SimpleNamespace(type="tool_use", id="r", name="report", input={"answer": "끝"})]
                usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                                        cache_creation_input_tokens=0)
                self.message = SimpleNamespace(content=content, stop_reason="tool_use", usage=usage)
                return self

            async def __aexit__(self, *_):
                return False

            async def get_final_message(self):
                return self.message

        return Stream()


def test_reads_asked_in_one_turn_run_at_once_and_answer_in_order(project, monkeypatch):
    monkeypatch.setattr(agent, "prepare", lambda *a: ("", agent.Found(), []))
    session, client = Session(), Client()
    began = time.monotonic()
    found = asyncio.run(agent.ask_once(project, "질문", client, session, [], model="fake", cite=True))
    took = time.monotonic() - began
    assert found.text == "끝" and session.most == 3 and took < 0.4  # 0.2 + 0.05 + 0.05 one after another
    results = client.seen[1][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2", "t3"]
    assert [json.loads(r["content"])["url"] for r in results] == [url(1), url(2), url(3)]
    assert [w["url"] for w in found.web] == [url(1), url(2), url(3)]


# --- report ids and the outline -----------------------------------------------------------------------------

def test_report_ids_follow_the_plan_not_the_finishing_order():
    questions = [{"id": "q1"}, {"id": "q2"}, {"id": "q3"}]
    sources = {"S1": {"id": "S1", "key": "web:b", "questions": ["q3"]},
               "S2": {"id": "S2", "key": "web:z", "questions": ["q1"]},
               "S3": {"id": "S3", "key": "web:a", "questions": ["q2", "q1"]}}
    mapping = research.display_ids(sources, questions)
    assert mapping == {"S3": "S1", "S2": "S2", "S1": "S3"}  # q1's sources by address, then q2's, then q3's
    assert research.renumbered("가 [S1, S3] 나 [S9] 다 S1", mapping) == "가 [S3, S1] 나 [S9] 다 S1"


def test_the_same_findings_give_the_same_report_whatever_finishes_first(project):
    def slow_first(order):
        def sub(prompt, live_, n):
            reply = Fake().sub(prompt, live_, n)
            reply.evidence[0]["path"] = f"policy-{prompt[-1]}.md"
            reply.evidence[1]["path"] = f"노트/{prompt[-1]}.md"  # the same answer whichever is asked first
            return reply
        return sub

    reports = []
    for delays in ((0.05, 0.0, 0.0), (0.0, 0.0, 0.05)):
        store = new(project, max_rounds=0, concurrency=3)
        fake = Fake(plan=["질문 a", "질문 b", "질문 c"], sub=slow_first(delays))
        original = fake.run

        async def run(purpose, *, _orig=original, _d=delays, **kw):
            if kw.get("tools"):
                await asyncio.sleep(_d["abc".index(kw["prompt"][-1])])
            return await _orig(purpose, **kw)
        fake.run = run
        state = asyncio.run(research.Engine(project, store.id, models=fake, live_names=[]).run())
        assert state["status"] == "done"
        order = [s["id"] for s in store.ledger().listed()]
        text = store.report().split("## 출처 목록")[1]
        reports.append((text.split("\n| S1 |")[1].split("|")[1], [s["path"] for s in research.ledger_view(project, store.id)]))
    assert reports[0] == reports[1]


def test_the_outline_is_asked_with_the_last_review_and_kept_when_nothing_is_added(project):
    store = new(project, max_rounds=1)
    fake = Fake(delay=0.01)
    calls = []
    original = fake.run

    async def run(purpose, **kw):
        calls.append(purpose)
        return await original(purpose, **kw)
    fake.run = run
    state = asyncio.run(research.Engine(project, store.id, models=fake, live_names=[]).run())
    assert state["status"] == "done" and calls.count("research-outline") == 1
    at = calls.index("research-review")
    assert calls.index("research-outline") == at + 1  # asked together, before any section


def test_an_outline_asked_ahead_is_dropped_when_the_review_adds_follow_ups(project):
    store = new(project, max_rounds=1)

    def more(prompt, fake):
        return {"contradictions": [], "gaps": [], "followups": [{"text": "새로 더 볼 점", "scopes": ["docs"]}]}

    fake = Fake(review=more)
    state = asyncio.run(research.Engine(project, store.id, models=fake, live_names=[]).run())
    assert state["status"] == "done"
    assert fake.count("research-outline") in (1, 2)  # the early one (if it started) unused, the real one after
    outline = json.loads((store.sections / "outline.json").read_text(encoding="utf-8"))
    assert outline["sections"]


def test_combined_planning_and_outline_preserve_confirmation_and_evidence(project):
    store = new(project, confirm=True, max_rounds=2)
    fake = Fake()
    original = fake.run

    async def run(purpose, **kw):
        reply = await original(purpose, **kw)
        if purpose == "research-clarify":
            reply.text = json.dumps({"questions": [], "plan": [{"text": text, "scopes": ["docs"]} for text in fake.plan]})
        if purpose == "research-review":
            reply.text = json.dumps({"contradictions": [], "gaps": [], "followups": [], "outline": {
                "title": "통합 목차", "sections": [{"title": "규정", "questions": ["q1", "q2"]},
                                              {"title": "숫자", "questions": ["q3", "q4"]}]}})
        return reply

    fake.run = run
    def execute():
        return asyncio.run(research.Engine(project, store.id, models=fake, live_names=[]).run())

    assert execute()["status"] == "waiting_plan"
    assert not fake.count("research-plan") and not fake.count("research")
    assert all(q["scopes"] == ["docs"] for q in store.plan()["questions"])
    research.approve(project, store.id)
    state = execute()
    assert state["status"] == "done" and not state["check"]["unknown_ids"]
    assert fake.count("research") == 4 and fake.count("research-review") == 1
    assert not fake.count("research-outline") and "통합 목차" in store.report()
    assert store.ledger().sources and fake.count("research-section") == 2


def test_condense_parallel_chunks_keep_order_and_worker_cap(project, monkeypatch):
    store = new(project, concurrency=2)
    monkeypatch.setattr(research, "global_limit", lambda: 3)
    engine = research.Engine(project, store.id, models=Fake(), live_names=[])
    monkeypatch.setattr(research.rr, "room", lambda *args, **kw: 108)
    active = peak = 0
    async def write(purpose, prompt):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        index = next(i for i in range(4) if f"line{i}" in prompt)
        await asyncio.sleep(0.03 if index == 0 else 0)
        active -= 1
        return f"- result{index}"

    monkeypatch.setattr(engine, "text", write)
    lines = [f"line{i}" + "x" * 95 for i in range(4)]
    assert asyncio.run(engine._condense(lines, 140)) == [f"- result{i}" for i in range(4)]
    assert peak == 2 and not active


def test_a_followup_uses_the_same_subquestion_deadline(project, monkeypatch):
    store = new(project, max_rounds=0)
    fake = Fake(plan=["한 건의 질문"])
    original = fake.run
    monkeypatch.setattr(research.waits, "get", lambda key: 0.1 if key == "research_sub" else None)
    async def run(purpose, **kw):
        reply = await original(purpose, **kw)
        if purpose == "research":
            if fake.subs == 1:
                reply.clarification = "기준 기간은?"
            else:
                await asyncio.sleep(0.4)
        return reply

    fake.run = run
    engine = research.Engine(project, store.id, models=fake, live_names=[])
    asyncio.run(engine.run())
    assert fake.subs == 2 and store.plan()["questions"][0]["status"] == "failed"
    assert not engine.inflight and not engine.tasks and not any(engine.held)


def test_sql_finished_returns_to_model_without_stale_db_status(project, monkeypatch):
    from askdb import backends, timing, web

    store = new(project)
    engine = research.Engine(project, store.id, live_names=[])
    monkeypatch.setattr(research, "connection", lambda purpose: object())
    monkeypatch.setattr(backends, "labels", lambda choice: ("test", "test"))
    sub = engine.subs["q1"] = {"hold": engine.meter.hold("model", "q1")}
    phases = []

    async def answer(project, question, history, choice, queried, on_phase, **kwargs):
        queried("select 1")
        for phase in ("db", "model", "other"):
            timing.current().phase(phase)
            phases.append((sub["cat"], engine.meter.inflight()))
        return None, "end"

    monkeypatch.setattr(web, "answer", answer)
    token = research.EVENTS.set(lambda kind, info: engine._event("q1", kind, info))
    try:
        asyncio.run(research.Models().run("research", project=project, prompt="단계 확인", tools=True))
    finally:
        research.EVENTS.reset(token)
    assert [kind for kind, _ in phases] == ["db", "model", "app"]
    assert all(inflight.get(kind) == 1 for kind, inflight in phases)
