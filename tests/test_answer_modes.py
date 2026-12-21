"""답 방식 자동 / 가벼운 / 보통 / 깊은: the pick, the helpers (askdb/deepchat.py) with fake models, the window cap, a
stop, the queue, and the old values 빠른 답 / 자세히 read as 가벼운 / 깊은."""
import asyncio
import json

import pytest

from askdb import agent, backends, chats, deepchat, modepick, runq, subwork, web
from askdb.config import Project
from test_web import CHATS, client, new_chat, post, show, synced, until  # noqa: F401  (fixtures)

DEEP = "국내와 해외 매출 추이를 비교 분석하고 환불 원인을 전부 정리해서 보고서로 만들어줘?"
SPLIT = "국내와 해외의 차이 알려줘"


@pytest.mark.parametrize("text, mode", [
    ("안녕하세요!", "light"),
    ("환불 금액 합계 알려줘", "light"),
    ("이번 달 주문 몇 건이야?", "light"),
    ("지난달 매출?", "light"),
    (SPLIT, "normal"),
    (DEEP, "deep"),
    ("지난 1년 환불 데이터를 전반적으로 분석하고, 원인을 조목조목 비교해서 개선안을 만들어 주세요. 채널별 차이도 정리해 줘.", "deep"),
])
def test_korean_questions_are_classified(text, mode):
    assert modepick.classify(text).mode == mode


def test_a_fixed_mode_skips_the_classifier():
    for asked in ("light", "normal", "deep", "fast", "detailed"):
        pick = modepick.classify(DEEP, asked=asked)
        assert pick.mode == pick.asked == modepick.normalize(asked)
    assert modepick.classify(DEEP, asked="light").helpers == 0
    assert modepick.classify("안녕", asked="deep").mode == "deep"


def test_old_stored_values_are_read_as_new_ones(tmp_path):
    store = chats.ChatStore(Project(tmp_path / "p"))
    cid = store.create("chat", None)["id"]
    store._nodes[cid]["answer_mode"] = "detailed"  # as an older version wrote it
    assert [n["answer_mode"] for n in store.tree()[1]] == ["deep"]
    assert store.update(cid, answer_mode="fast")["answer_mode"] == "light"
    assert store.update(cid, answer_mode="auto")["answer_mode"] == "auto"
    assert backends.defaults()["answer_mode"] == "auto"
    backends.update_settings({"answer_mode": "detailed"})
    assert backends.load_settings()[0]["answer_mode"] == "deep"
    # 0.8.10: the counts of a question are the person's own settings, the same in every answer mode
    assert backends.budget_of("deep") == backends.budget_of("detailed") == backends.budget_of("normal")
    assert backends.budget_of("light") == backends.budget_of("fast") == (backends.FAST_TURNS, backends.FAST_TOOLS)


# --- the helpers with fake calls ------------------------------------------------------------------

def plan_reply(*parts):
    return json.dumps({"questions": list(parts)}, ensure_ascii=False)


class Fake:
    """`ask_model` and `investigate` of deepchat.gather; `delay` by part, `fail` the parts that break."""

    def __init__(self, plan=("가 조사", "나 조사", "다 조사"), review='{"problems": [], "more": []}',
                 delay=None, fail=()):
        self.plan, self.review, self.delay, self.fail = plan, review, delay or {}, set(fail)
        self.prompts, self.parts, self.running, self.most = [], [], 0, 0

    async def ask_model(self, prompt):
        self.prompts.append(prompt)
        return plan_reply(*self.plan) if "하위 질문" in prompt else self.review

    async def investigate(self, key, part):
        self.parts.append(part)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(self.delay.get(part, 0.01))
            if part in self.fail:
                raise RuntimeError("고장")
            return f"{part} 결과 [3]"
        finally:
            self.running -= 1

    def gather(self, mode="deep", split=(), unit="c1", cap=3, **more):
        return deepchat.gather(question="질문", mode=mode, split=list(split), unit=unit, cap=cap,
                               ask_model=self.ask_model, investigate=self.investigate,
                               slot=lambda role: _Nothing(), **more)


class _Nothing:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *_):
        return False


def test_deep_is_planner_helpers_review_and_a_merge_in_plan_order():
    fake = Fake(delay={"가 조사": 0.05}, fail={"나 조사"}, review='{"problems": ["근거 없음"], "more": ["빠진 것"]}')
    told = []
    got = asyncio.run(fake.gather(on_progress=told.append))
    assert got.mode == "deep" and got.helpers == 4 and got.failed == 1 and got.calls == 1 + 3 + 1 + 1
    note = got.notes[0]
    assert note.index("1) 가 조사") < note.index("2) 다 조사") < note.index("3) 빠진 것")  # plan order, not finish order
    assert "[3]" not in note and "근거 없음" in note and "4개 중 1개가 실패" in note
    lines = [entry["line"] for entry in told]
    assert "보조 계획 중" in lines and any(line.endswith("조사 중") for line in lines)
    assert any("점검 중" in line for line in lines)


def test_an_unreadable_plan_is_an_ordinary_answer():
    fake = Fake()

    async def said(prompt):
        return "나눌 수 없어요"

    fake.ask_model = said
    got = asyncio.run(fake.gather())
    assert (got.mode, got.notes, got.helpers, got.calls) == ("normal", [], 0, 1) and not fake.parts


def test_normal_has_one_helper_and_no_planner():
    fake = Fake()
    got = asyncio.run(fake.gather(mode="normal", split=["국내 매출", "해외 매출"]))
    assert fake.parts == ["해외 매출"] and not fake.prompts and (got.helpers, got.calls) == (1, 1)
    assert "해외 매출 결과" in got.notes[0]


def test_every_helper_failing_is_said():
    got = asyncio.run(Fake(plan=("가",), fail={"가"}).gather())
    assert got.notes == [deepchat.ALL_FAILED] and got.failed == 1


def test_one_window_never_has_more_helpers_than_its_cap():
    fake = Fake(plan=("가", "나", "다"), delay={"가": 0.03, "나": 0.03, "다": 0.03})

    async def go():
        await asyncio.gather(fake.gather(unit="same", cap=2), fake.gather(unit="same", cap=2))

    asyncio.run(go())
    assert fake.most == 2 and subwork.WINDOWS.count("same") == 0


def test_a_stop_cancels_the_helpers_and_leaves_no_task():
    fake = Fake(delay={"가 조사": 60, "나 조사": 60, "다 조사": 60})

    async def go():
        task = asyncio.create_task(fake.gather(unit="stop"))
        while fake.running < 3:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(go()) == [] and fake.running == 0 and subwork.WINDOWS.count("stop") == 0


def test_the_main_run_lends_its_place_and_a_chat_goes_before_a_background_job(tmp_path, monkeypatch):
    """A connection that takes one run at a time: the helpers go while the main run's place is given back, ahead
    of a waiting background call; the main run has its place again afterwards."""
    order = []

    async def answer(project, question, history, choice, *a, **kwargs):
        order.append(question)
        return agent.Answer(text=f"{question} 결과"), None

    monkeypatch.setattr(web, "answer", answer)

    async def go():
        queue = runq.RunQueue(lambda: 1, lambda _id: 1)
        ask = web.Ask("e", "c-lend", SPLIT, 1, "k", None, None, mode="normal", connection="claude_api",
                      pick=modepick.classify(SPLIT, asked="normal"))
        ask.ticket = queue.ticket("claude_api", ask.chat)
        await queue.wait(ask.ticket)

        async def job():
            async with queue.take("claude_api", priority=runq.BACKGROUND):
                order.append("background")

        waiting = asyncio.create_task(job())
        await asyncio.sleep(0.01)
        got = await web.run_helpers(Project(tmp_path / "p"), ask, backends.Choice("claude_api", None, "saved"),
                                    queue, [], {})
        assert ask.ticket.granted and ask.crew is None
        queue.give_back(ask.ticket)
        await waiting
        return got

    got = asyncio.run(go())
    assert got.helpers == 1 and order == ["해외", "background"]


# --- through the app ------------------------------------------------------------------------------

@pytest.fixture
def models(monkeypatch):
    """Fake models behind a chat question: `seen` is every run as (question, its notes, mode)."""
    seen: list = []
    plans: list = []

    async def answer(project, question, history, choice, on_query, enter, extra=None, mode=None, **kwargs):
        notes = "\n".join(extra.notes) if extra is not None else ""
        seen.append((question, notes, mode))
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": "답"}]
        return agent.Answer(text=f"{question}의 답"), None

    async def complete(choice, prompt, root, max_tokens=4000, **kwargs):
        plans.append(prompt)
        if "하위 질문" in prompt:
            return plan_reply("국내 추이", "해외 추이", "환불 원인")
        return '{"problems": [], "more": []}'

    monkeypatch.setattr(web, "answer", answer)
    monkeypatch.setattr(backends, "complete", complete)
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    return seen, plans


def answered(c, cid, text, **data):
    assert post(c, f"{CHATS}/{cid}/ask", {"question": text, **data}).status_code == 202
    return until(lambda: (found := show(c, cid))["running"] is None and found["entries"])[-1]


def test_auto_picks_deep_and_answers_once_with_the_findings(synced, models):  # noqa: F811
    seen, plans = models
    cid = new_chat(synced)
    entry = answered(synced, cid, DEEP)
    assert entry["error"] is None and entry["answer_mode"] == "deep"
    info = entry["mode_info"]
    assert (info["asked"], info["mode"], info["helpers"], info["failed"], info["calls"]) == ("auto", "deep", 3, 0, 6)
    assert len(plans) == 2 and len(seen) == 4
    question, notes, mode = seen[-1]
    assert question == DEEP and mode == "deep"
    assert notes.index("1) 국내 추이") < notes.index("2) 해외 추이") < notes.index("3) 환불 원인")
    assert all("[보조 조사]" in n and m == "normal" for _, n, m in seen[:3])


def test_a_chosen_mode_is_kept_and_an_old_value_is_accepted(synced, models):  # noqa: F811
    seen, plans = models
    cid = new_chat(synced)
    entry = answered(synced, cid, DEEP, mode="fast")
    assert entry["answer_mode"] == "light" and not plans and len(seen) == 1
    assert entry["mode_info"]["asked"] == "light" and entry["mode_info"]["calls"] == 1
    assert show(synced, cid)["node"]["answer_mode"] == "light"
    assert post(synced, f"{CHATS}/{cid}/ask", {"question": "?", "mode": "slow"}).status_code == 400
    assert post(synced, f"{CHATS}/{cid}", {"answer_mode": "detailed"}, "PATCH").json()["node"]["answer_mode"] == "deep"


def test_a_short_question_in_auto_runs_once(synced, models):  # noqa: F811
    seen, plans = models
    entry = answered(synced, new_chat(synced), "환불 금액 합계 알려줘")
    assert entry["mode_info"]["mode"] == "light" and len(seen) == 1 and not plans


def test_stopping_a_deep_question_stops_its_helpers(synced, monkeypatch, models):  # noqa: F811
    started: list = []

    async def slow(project, question, *args, **kwargs):
        started.append(question)
        await asyncio.sleep(60)

    monkeypatch.setattr(web, "answer", slow)
    cid = new_chat(synced)
    assert post(synced, f"{CHATS}/{cid}/ask", {"question": DEEP}).status_code == 202
    crew = until(lambda: len(started) == 3 and show(synced, cid)["running"].get("crew"))
    assert crew["line"] == "보조 0/3 · 조사 중"
    assert post(synced, f"{CHATS}/{cid}/cancel").json() == {"cancelled": True}
    found = show(synced, cid)
    assert found["running"] is None and found["entries"][-1]["error"] == web.STOPPED
    assert subwork.WINDOWS.count(cid) == 0


def test_comparison_split_stays_responsive_for_pasted_documents():
    import time
    from askdb import modepick
    started = time.monotonic()
    assert modepick.parts_of("장" * 100_000) == []
    assert modepick.parts_of("장" * 100_000 + ", 첫 분기와 둘째 분기 비교") == ["첫 분기", "둘째 분기"]
    assert time.monotonic() - started < 1.0
