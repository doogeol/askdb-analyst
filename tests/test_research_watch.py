"""딥리서치 that does not move: the watchdog, '건너뛰기', '다시 시도', '바로 쓰기', a connection that dies, a queue that
never grants, stop and resume, the diagnostic, and the 성능 meter (perf.py) with a fake clock. Fake models only."""
from __future__ import annotations

import asyncio
import json

import pytest

from askdb import perf, research
from test_research import Fake, default_sub, new


@pytest.fixture
def project(tmp_path):
    from askdb.config import Project

    project = Project(tmp_path / "ws" / "shop")
    project.init()
    project.warehouse.touch()
    return project


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(research, "global_limit", lambda: 8)
    monkeypatch.setattr(research, "HEARTBEAT", 0.05)
    monkeypatch.setattr(research, "SAVE_EVERY", 0.0)


class Stuck(Fake):
    """Sub-questions whose prompt is in `stuck` never return (until let go); `before` is told first."""

    def __init__(self, stuck=(), before=None, fail=None, **kw):
        super().__init__(**kw)
        self.stuck, self.before, self.fail = set(stuck), before, fail or {}
        self.release = None
        self.tries: dict[str, int] = {}

    async def run(self, purpose, **kw):
        if kw.get("tools"):
            prompt = kw["prompt"]
            self.tries[prompt] = self.tries.get(prompt, 0) + 1
            if self.before:
                self.before(prompt)
            if self.fail.get(prompt, 0) >= self.tries[prompt]:
                raise ConnectionError("연결이 끊겼습니다")
            if prompt in self.stuck and self.tries[prompt] == 1:
                self.release = self.release or asyncio.Event()
                async with kw["gate"]:
                    await self.release.wait()
        return await super().run(purpose, **kw)


async def until(check, steps=400):
    for _ in range(steps):
        await asyncio.sleep(0.01)
        if check():
            return True
    return False


def engine_for(project, store, fake, **kw):
    engine = research.Engine(project, store.id, models=fake, live_names=[], **kw)
    engine.settings["watch_seconds"] = 0.2
    return engine


def qid_of(store, text):
    return next(q["id"] for q in store.plan()["questions"] if q["text"] == text)


def test_a_hung_model_is_shown_and_skipping_it_lets_the_rest_finish(project):
    store = new(project, max_rounds=0)
    fake = Stuck(stuck={"멈춘 질문"}, plan=["멈춘 질문", "보통 질문 하나", "보통 질문 둘"])

    async def scenario():
        engine = engine_for(project, store, fake)
        task = asyncio.create_task(engine.run())
        assert await until(lambda: any(w["qid"] == qid_of(store, "멈춘 질문") for w in store.state().get("watch") or []))
        seen = store.state()["watch"][0]
        assert "원인 추정: 모델 연결이 답하지 않음" in seen["line"] and seen["label"] == "멈춘 질문"
        assert "응답 없음" in research.view(project, store.id, running=True)["watch"][0]["line"]
        assert engine.skip(seen["qid"])
        return await task

    state = asyncio.run(scenario())
    assert state["status"] == "done", state
    statuses = {q["text"]: q["status"] for q in store.plan()["questions"]}
    assert statuses["멈춘 질문"] == "skipped" and statuses["보통 질문 하나"] == "done"
    assert "(조사하지 않음) 멈춘 질문" in store.report()
    assert "watch" not in store.state()


def test_retry_asks_again_and_a_dead_connection_is_retried_three_times(project, monkeypatch):
    from askdb import retry

    async def pause(seconds):
        assert seconds == 30
        await asyncio.sleep(0)

    monkeypatch.setattr(retry, "configured", lambda: 20)
    monkeypatch.setattr(retry, "sleep", pause)
    store = new(project, max_rounds=0)
    fake = Stuck(stuck={"다시 할 질문"}, fail={"끊긴 질문": 1, "계속 끊김": 9},
                 plan=["다시 할 질문", "끊긴 질문", "계속 끊김", "보통 질문"])

    async def scenario():
        engine = engine_for(project, store, fake)
        task = asyncio.create_task(engine.run())
        assert await until(lambda: qid_of(store, "다시 할 질문") in engine.tasks and fake.release is not None)
        assert engine.retry(qid_of(store, "다시 할 질문"))
        state = await task
        assert engine.inflight == 0  # every place was given back
        return state

    state = asyncio.run(scenario())
    statuses = {q["text"]: q["status"] for q in store.plan()["questions"]}
    assert state["status"] == "done" and statuses == {"다시 할 질문": "done", "끊긴 질문": "done", "계속 끊김": "failed",
                                                      "보통 질문": "done"}
    assert fake.tries["다시 할 질문"] == 2 and fake.tries["끊긴 질문"] == 2 and fake.tries["계속 끊김"] == 4


class Never:
    """A run-queue place that is never granted."""

    async def __aenter__(self):
        await asyncio.Event().wait()

    async def __aexit__(self, *exc):
        return False


def test_a_queue_that_never_grants_is_named(project):
    store = new(project, max_rounds=0)
    fake = Fake(plan=["자리 없는 질문", "둘째 질문"])

    async def scenario():
        engine = engine_for(project, store, fake, gate=Never())
        task = asyncio.create_task(engine.run())
        assert await until(lambda: len(store.state().get("watch") or []) == 2)
        assert all("대기열 자리를 기다림" in w["reason"] for w in store.state()["watch"])
        text = json.dumps(engine.diagnostic(), ensure_ascii=False)
        assert "자리 없는 질문" not in text and '"queued": true' in text  # numbers and states, never a question
        for w in store.state()["watch"]:
            engine.skip(w["qid"])
        return await task

    state = asyncio.run(scenario())
    assert state["status"] == "done" and {q["status"] for q in store.plan()["questions"]} == {"skipped"}


def test_a_blocked_query_is_named(project):
    store = new(project, max_rounds=0)
    fake = Stuck(stuck={"느린 조회"}, before=lambda prompt: research._tell("sql"), plan=["느린 조회", "둘째"])

    async def scenario():
        engine = engine_for(project, store, fake)
        task = asyncio.create_task(engine.run())
        assert await until(lambda: any("DB 조회가 끝나지 않음" in w["reason"] for w in store.state().get("watch") or []))
        fake.release.set()
        return await task

    assert asyncio.run(scenario())["status"] == "done"


def test_write_now_keeps_the_evidence_and_skips_the_rest(project, monkeypatch):
    monkeypatch.setattr(research, "WRITE_NOW_GRACE", 0.2)
    store = new(project, max_rounds=2, concurrency=2)
    fake = Stuck(stuck={"긴 질문 1"}, plan=["빠른 질문", "긴 질문 1", "남은 질문 1", "남은 질문 2"], delay=0.05)

    async def scenario():
        engine = engine_for(project, store, fake)
        task = asyncio.create_task(engine.run())
        assert await until(lambda: any(q["status"] == "done" for q in store.plan()["questions"]))
        engine.write_now_please()
        assert (store.dir / research.WRITE_NOW_FILE).is_file()  # the tool servers read no more pages
        return await task

    state = asyncio.run(scenario())
    statuses = {q["text"]: q["status"] for q in store.plan()["questions"]}
    assert state["status"] == "done" and statuses["빠른 질문"] == "done" and statuses["긴 질문 1"] == "skipped"
    assert fake.count("research-review") == 0 and store.report() and store.ledger().sources
    assert not (store.dir / research.WRITE_NOW_FILE).exists()
    assert state["write_now"] is True


def test_stop_and_resume_keep_the_ledger(project):
    store = new(project, max_rounds=0, concurrency=1)
    fake = Fake(plan=[f"질문 {i}" for i in range(4)], delay=0.05)

    async def scenario():
        engine = engine_for(project, store, fake)
        task = asyncio.create_task(engine.run())
        assert await until(lambda: sum(q["status"] == "done" for q in store.plan()["questions"]) >= 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    kept = dict(store.ledger().sources)
    assert store.state()["status"] == "stopped" and kept
    again = Fake(plan=[f"질문 {i}" for i in range(4)])
    state = asyncio.run(engine_for(project, store, again).run())
    assert state["status"] == "done" and set(kept) <= set(store.ledger().sources)
    assert again.count("research") <= 2  # only what was not done


def test_the_view_has_live_perf_and_eta(project):
    store = new(project, max_rounds=0, concurrency=2)
    seen = []
    fake = Fake(plan=[f"질문 {i}" for i in range(6)], delay=0.05)
    engine = engine_for(project, store, fake)
    engine.on_change = lambda rid: seen.append(research.view(project, rid, running=True))
    state = asyncio.run(engine.run())
    assert state["status"] == "done"
    lines = [v["live"]["line"] for v in seen if v.get("live")]
    assert any(line.startswith("하위 질문 ") for line in lines)
    assert any(v["live"]["eta_text"] for v in seen if v.get("live"))
    final = research.view(project, store.id)["perf"]
    assert sum(c["share"] for c in final["cats"]) == 100 and final["wall_ms"] > 0
    assert {c["key"] for c in final["cats"]} >= {"model"}


# --- the meter ----------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_parallel_time_is_summed_not_double_counted_and_shares_add_up():
    clock = Clock()
    meter = perf.Meter(clock=clock, slots=2)
    clock.t += 1  # 1 s before anything: idle
    a = meter.begin("model", "plan")
    b = meter.begin("db", "run_sql", sub="q1")
    clock.t += 2
    meter.end(b, rows=5)
    clock.t += 1
    meter.end(a, tokens_in=38000, tokens_out=400)
    clock.t += 1  # idle again
    meter.finish()
    out = meter.summary()
    by = {c["key"]: c for c in out["cats"]}
    assert out["wall_ms"] == 5000 and out["busy_ms"] == 5000  # model 3 s + db 2 s (overlapping) = 5 s summed
    assert by["model"]["total_ms"] == 3000 and by["db"]["total_ms"] == 2000 and by["idle"]["total_ms"] == 2000
    assert sum(c["share"] for c in out["cats"]) == 100
    assert by["model"]["slowest"] == "모델 응답 3.0초 · 입력 38k tokens"
    assert out["tokens"]["in"] == 38000 and out["tokens"]["per_s"] == round(400 / 3, 1)
    assert out["subs"] == [{"qid": "q1", "label": "", "total_ms": 2000, "split": {"db": 2000}, "slowest": "DB 조회(SQL)"}]


def test_held_runs_keep_idle_away_and_say_what_they_do():
    clock = Clock()
    meter = perf.Meter(clock=clock)
    held = meter.hold("model", sub="q1")
    clock.t += 3
    meter.add("model", 2000, sub="q1", tokens_in=10)
    meter.add("web_read", 1000, "read_web", sub="q1")
    meter.move("web_read", "render", 600, "https://seller.example/a", sub="q1", host="seller.example")
    meter.doing(held, "db")
    clock.t += 2
    assert meter.now_line() == "지금: DB 조회 중 · 2.0초"
    meter.end(held)
    meter.finish()
    out = meter.summary()
    by = {c["key"]: c for c in out["cats"]}
    assert "idle" not in by and by["web_read"]["total_ms"] == 400 and by["render"]["total_ms"] == 600
    assert by["render"]["slowest"] == "seller.example 그리기 0.6초"


def test_diagnosis_lines_and_compare():
    summary = {"cats": [{"key": "model", "share": 71, "avg_ms": 1, "max_ms": 1},
                        {"key": "queue", "share": 25, "avg_ms": 1, "max_ms": 1},
                        {"key": "db", "share": 4, "avg_ms": 4000, "max_ms": 12000}], "wall_ms": 650}
    lines = perf.diagnose(summary, {"queue_reason": "연결 한도 3", "queue_link": "connection"})
    texts = [d["text"] for d in lines]
    assert texts[0].startswith("모델 응답이 시간의 71%를 차지합니다 →") and lines[0]["setting"] == "research"
    assert "대기열에서 25% 기다렸습니다 → 연결 한도 3" in texts and lines[1]["setting"] == "connection"
    assert any(t.startswith("DB 조회가 느립니다(가장 느린 12초)") for t in texts)
    assert perf.compare(summary, {"wall_ms": 1000})["text"] == "지난 실행 대비 -35%"
    assert perf.line_of({"model": 71, "web_read": 10, "render": 8, "db": 2, "queue": 9}) == "모델 71% · 웹 18% · 대기 9% · DB 2%"


def test_timeline_steps_map_to_categories():
    clock = Clock()
    meter = perf.Meter(clock=clock)
    for kind, name in (("model", "model_turn_1"), ("tool", "run_sql"), ("tool", "read_web"), ("tool", "site_search"),
                       ("docs", "docs_search"), ("start", "mcp_ready"), ("wait", "queue"), ("model", "closing")):
        perf.from_timeline_step(meter, kind, name, 1000, "q1", {"tokens": {"in": 5, "out": 1}} if kind == "model" else {})
    by = {c["key"]: c["count"] for c in meter.summary()["cats"] if c["key"] != "idle"}
    assert by == {"model": 1, "db": 1, "web_read": 1, "web_search": 1, "rag": 1, "app": 1, "queue": 1}


def test_app_breakdown_has_fixed_labels_and_no_raw_input_or_duplicate_time():
    meter = perf.Meter(clock=Clock())
    secret = "ext__private_sql_name__https://private.invalid/SELECT_secret"
    for kind, name, ms in (("start", "mcp_ready", 5000), ("start", "mcp_ready", 4500),
                           ("start", "cli_start", 2100), ("tool", "report", 100), ("post", "report_check", 200),
                           ("post", "hooks", 100), ("tool", secret, 1000), ("post", secret, 250),
                           ("tool", "mcp__askdb__read_web", 700), ("tool", "mcp__askdb.find_pages", 300),
                           ("tool", "askdb_run_sql", 750)):
        perf.from_timeline_step(meter, kind, name, ms, "q1", {"question": secret, "sql": secret, "url": secret})
    out = meter.summary()
    assert "private" not in json.dumps(out)
    totals = {c["key"]: c["total_ms"] for c in out["cats"]}
    assert totals == {"app": 13250, "web_read": 700, "web_search": 300, "db": 750}
    assert out["summed_ms"] == sum(totals.values()) == out["busy_ms"]
    details = {d["key"]: (d["count"], d["total_ms"]) for d in out["app_steps"]}
    assert details == {"mcp_ready": (2, 9500), "cli_start": (1, 2100), "report": (1, 100), "report_check": (1, 200),
                       "hooks": (1, 100), "external": (1, 1000), "other": (1, 250)}
    assert sum(ms for _, ms in details.values()) == totals["app"]


@pytest.mark.parametrize("failures,configured,tries,expected", [(1, 20, 2, "done"), (2, 20, 3, "done"),
                                                               (3, 20, 4, "done"), (4, 20, 4, "failed"), (1, 0, 1, "failed"),
                                                               (2, 1, 2, "failed")])
def test_only_the_missing_app_report_is_retried(project, monkeypatch, failures, configured, tries, expected):
    from askdb import backends, retry

    seen, waits = [], []
    monkeypatch.setattr(retry, "configured", lambda *a: configured)

    async def pause(seconds):
        waits.append(seconds)
        assert engine.inflight == 0

    monkeypatch.setattr(retry, "sleep", pause)

    class Missing(Fake):
        async def run(self, purpose, **kw):
            if kw.get("tools"):
                prompt = kw["prompt"]
                seen.append(prompt)
                if prompt == "항목 2":
                    if seen.count(prompt) > 1:
                        assert "report" in kw["extra"].notes[-1]
                    if seen.count(prompt) <= failures:
                        async with kw["gate"]:
                            raise backends.IncompleteResearchReply("결과 누락", [])
            return await super().run(purpose, **kw)

    store = new(project, max_rounds=0, concurrency=1)
    fake = Missing(plan=[f"항목 {n}" for n in range(1, 9)])
    engine = engine_for(project, store, fake)
    state = asyncio.run(engine.run())
    assert state["status"] == "done"
    assert waits == [30] * (tries - 1)
    assert state["calls"] == len(fake.calls) + min(tries, failures)
    for question in store.plan()["questions"]:
        unlucky = question["text"] == "항목 2"
        assert question["status"] == (expected if unlucky else "done")
        assert seen.count(question["text"]) == (tries if unlucky else 1)
        assert question.get("retries", 0) == (tries - 1 if unlucky else 0)
    assert engine.inflight == 0


def test_a_permanent_backend_refusal_is_not_repeated(project):
    from askdb import backends

    seen = []

    class Refusal(Fake):
        async def run(self, purpose, **kw):
            if kw.get("tools") and kw["prompt"] == self.plan[0]:
                seen.append(purpose)
                raise backends.BackendError("로그인이 필요합니다")
            return await super().run(purpose, **kw)

    store = new(project, max_rounds=0)
    asyncio.run(engine_for(project, store, Refusal()).run())
    assert seen == ["research"]
    assert store.plan()["questions"][0]["error"] == "로그인이 필요합니다"


@pytest.mark.parametrize("code,reason,missing", [
    (0, "", True), (1, "", True), (1, "401 authentication_error", False),
    (1, "rate_limit_error 429", False), (1, "model_not_found", False), (1, "HTTP 503", False),
])
def test_missing_report_is_distinct_from_a_provider_error(code, reason, missing):
    from askdb import backends, cli_claude, live

    run = backends.Run(code=code, done=not code, final="작성한 내용" if not code else "", error=reason)
    assert not isinstance(backends.app_failure(cli_claude, run), backends.IncompleteResearchReply)
    token = live.RESEARCH.set(("r1234567890", 0, 0))
    try:
        error = backends.app_failure(cli_claude, run)
        assert isinstance(error, backends.IncompleteResearchReply) is missing
        if missing:
            assert "연결 테스트" not in str(error)
    finally:
        live.RESEARCH.reset(token)


def test_parallel_first_pass_and_fifo_retries_share_one_slot(project, monkeypatch):
    from askdb import backends, retry

    monkeypatch.setattr(retry, "configured", lambda: 20)
    store = new(project, max_rounds=0, concurrency=2)
    plan = ["조사 A", "조사 B", "조사 C", "조사 D"]
    first_two, allow, fresh = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts, waits, order = {}, [], []
    active = 0

    async def pause(seconds):
        waits.append(seconds)
        await allow.wait()
        await asyncio.sleep(0)

    monkeypatch.setattr(retry, "sleep", pause)

    class Parallel(Fake):
        async def run(self, purpose, **kw):
            nonlocal active
            if kw.get("tools"):
                text = kw["prompt"]
                n = attempts[text] = attempts.get(text, 0) + 1
                if n == 1:
                    if text == plan[0]:
                        await first_two.wait()
                    if text == plan[1]:
                        first_two.set()
                        await asyncio.sleep(0)
                    if text == plan[-1]:
                        fresh.set()
                    if text in plan[:2]:
                        raise backends.IncompleteResearchReply("결과 미수신", [])
                else:
                    active += 1
                    order.append((text, n, active))
                    try:
                        async with kw["gate"]:
                            await asyncio.sleep(.01)
                            if n == 2:
                                raise ConnectionError("연결 끊김")
                    finally:
                        active -= 1
            return await super().run(purpose, **kw)

    async def scenario():
        engine = engine_for(project, store, Parallel(plan=plan))
        task = asyncio.create_task(engine.run())
        await asyncio.wait_for(fresh.wait(), timeout=12)
        assert await until(lambda: sum(q["status"] == "done" for q in store.plan()["questions"]) == 2)
        view = research.view(project, store.id, running=True)
        queued = [q for q in view["plan"]["questions"] if q["retry_waiting"]]
        assert [q["text"] for q in queued] == plan[:2]
        assert all(q["retry_max"] == 3 and not q["retries"] for q in queued)
        assert engine.inflight == 0 and not engine.subs and not engine.watch()
        assert view["workers"]["running"] == 0
        allow.set()
        return await asyncio.wait_for(task, timeout=12)

    assert asyncio.run(scenario())["status"] == "done"
    assert waits == [30] * 4
    assert order == [(key, n, 1) for n in (2, 3) for key in plan[:2]]
    assert attempts == dict(zip(plan, [3, 3, 1, 1]))
    assert all(q["status"] == "done" and not q.get("retry_waiting") for q in store.plan()["questions"])


@pytest.mark.parametrize("action", ["skip", "write", "stop"])
def test_retry_wait_can_be_interrupted_without_another_model_call(project, monkeypatch, action):
    from askdb import retry

    monkeypatch.setattr(retry, "configured", lambda: 3)
    waiting = asyncio.Event()

    async def pause(seconds):
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(retry, "sleep", pause)
    store = new(project, max_rounds=0, concurrency=2)
    fake = Stuck(plan=["실패할 질문", "정상 질문"], fail={"실패할 질문": 4})

    async def scenario():
        engine = engine_for(project, store, fake)
        task = asyncio.create_task(engine.run())
        await asyncio.wait_for(waiting.wait(), timeout=10)
        assert await until(lambda: any(q["status"] == "done" for q in store.plan()["questions"]))
        if action == "stop":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            if action == "skip":
                assert engine.skip(qid_of(store, "실패할 질문"))
            else:
                engine.write_now_please()
            assert (await asyncio.wait_for(task, timeout=10))["status"] == "done"
        assert not engine.tasks and not engine.inflight

    asyncio.run(scenario())
    assert fake.tries == {"실패할 질문": 1, "정상 질문": 1}
    q = research.view(project, store.id)["plan"]["questions"][0]
    assert q["status"] == ("stopped" if action == "stop" else "skipped")
    assert not q["retry_waiting"] and not q["retries"]


def test_two_reports_do_not_retry_at_the_same_time(project, monkeypatch):
    from askdb import retry

    monkeypatch.setattr(retry, "configured", lambda: 3)
    running = []
    peak = 0

    async def pause(seconds):
        assert seconds == 30
        await asyncio.sleep(0)

    monkeypatch.setattr(retry, "sleep", pause)

    class Throttled(Fake):
        failed = False

        async def run(self, purpose, **kw):
            nonlocal peak
            if kw.get("tools") and kw["prompt"] == self.plan[0]:
                if not self.failed:
                    self.failed = True
                    return research.Reply(error="HTTP 429 Too Many Requests", web=[{"state": "ok"}])
                running.append(kw["prompt"])
                peak = max(peak, len(running))
                await asyncio.sleep(.05)
                running.pop()
            return await super().run(purpose, **kw)

    async def scenario():
        engines = [engine_for(project, new(project, max_rounds=0), Throttled(plan=[text, "두 번째"]))
                   for text in ("조사 하나", "조사 둘")]
        return await asyncio.gather(*(engine.run() for engine in engines))

    states = asyncio.run(scenario())
    assert peak == 1 and all(s["status"] == "done" for s in states)
    assert all(s["web"]["requests"] == s["web"]["pages"] == 1 for s in states)


@pytest.mark.parametrize("guard", ["written", "permanent", "timeout", "budget"])
def test_retry_respects_writes_refusals_time_and_call_limits(project, monkeypatch, guard):
    from askdb import backends, retry, waits

    monkeypatch.setattr(retry, "configured", lambda: 3)
    monkeypatch.setattr(retry, "wrote", lambda: guard == "written")
    if guard == "timeout":
        original = waits.get
        monkeypatch.setattr(waits, "get", lambda key: .15 if key == "research_sub" else original(key))
    delays = []

    async def pause(seconds):
        delays.append(seconds)
        await asyncio.Event().wait()

    monkeypatch.setattr(retry, "sleep", pause)

    class Failing(Fake):
        count_bad = 0

        async def run(self, purpose, **kw):
            if kw.get("tools") and kw["prompt"] == self.plan[1]:
                self.count_bad += 1
                if guard == "permanent":
                    raise backends.BackendError("HTTP 429 insufficient_quota")
                raise backends.IncompleteResearchReply("결과 없음", [{"state": "ok"}])
            return await super().run(purpose, **kw)

    fake = Failing(plan=["정상 조사", "실패 조사"])
    store = new(project, max_rounds=0, concurrency=1)
    engine = engine_for(project, store, fake)
    if guard == "budget":
        engine.state["max_calls"] = 4  # clarify + plan + two questions
    state = asyncio.run(asyncio.wait_for(engine.run(), timeout=12))
    assert fake.count_bad == 1
    assert (state["status"], delays) == (("limit", []) if guard == "budget" else
                                          ("done", [30] if guard == "timeout" else []))
    assert not engine.retry_waiting and not engine.inflight
    assert not store.plan()["questions"][1].get("retries")


def test_resuming_an_interrupted_retry_keeps_the_budget_and_the_queue(project, monkeypatch):
    from askdb import retry

    delays = []

    async def pause(seconds):
        delays.append(seconds)

    monkeypatch.setattr(retry, "configured", lambda: 20)
    monkeypatch.setattr(retry, "sleep", pause)
    store = new(project, max_rounds=0, confirm=True)
    fake = Stuck(plan=["중단된 조사", "처음 조사"], fail={"중단된 조사": 9})
    assert asyncio.run(engine_for(project, store, fake).run())["status"] == "waiting_plan"
    research.approve(project, store.id)
    plan = store.plan()
    plan["questions"][0].update(status="stopped", retries=2, retry_waiting=False)
    store.save_plan(plan)
    state = asyncio.run(engine_for(project, store, fake).run())
    assert state["status"] == "done" and delays == [30]
    assert fake.tries == {"중단된 조사": 1, "처음 조사": 1}
    q = store.plan()["questions"][0]
    assert q["status"] == "failed" and q["retries"] == 3


def test_clarification_and_missing_result_charge_both_reads_before_retry(project, monkeypatch):
    from askdb import backends, retry

    monkeypatch.setattr(retry, "configured", lambda: 3)
    counted = []

    async def pause(seconds):
        counted.append((engine.state["web"]["pages"], engine.state["web"]["requests"]))

    monkeypatch.setattr(retry, "sleep", pause)

    class Clarifying(Fake):
        attempts = 0

        async def run(self, purpose, **kw):
            if kw.get("tools") and kw["prompt"] == self.plan[0]:
                self.attempts += 1
                if self.attempts == 1:
                    return research.Reply(clarification="더 자세한 범위는?", web=[{"state": "ok"}])
                if self.attempts == 2:
                    raise backends.IncompleteResearchReply("결과 누락", [{"state": "ok"}])
            return await super().run(purpose, **kw)

    fake = Clarifying(plan=["실시간 자료", "저장된 자료"])
    store = new(project, max_rounds=0, concurrency=1)
    engine = engine_for(project, store, fake)
    state = asyncio.run(engine.run())
    assert state["status"] == "done" and fake.attempts == 3
    assert counted == [(2, 2)]
    assert state["web"]["pages"] == state["web"]["requests"] == 2
