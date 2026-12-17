"""'AI에게 시키기' on the sub-worker crew: sections and parts at once, the answer modes, the checks, the run
queue, the call budget and stop. A scripted model."""
import asyncio
import contextlib
import json
import re

import pytest

from askdb import backends, runq, subwork, wiki, wiki_ai, wiki_longgen

from test_wiki import CHOICE, READY, client, post, project  # noqa: F401
from test_wiki_ai import AI, finished, given, held_text, note, sent_scope  # noqa: F401

HEADS = ["배경", "규칙", "예외", "일정"]


class Model:
    """`backends.complete`: the outline, the sections (the later ones end first), the checks."""

    def __init__(self):
        self.calls, self.running, self.peak = [], 0, 0
        self.verdict = {"problems": []}
        self.fail = None  # a section number that fails
        self.delay = 0.02
        self.heads = HEADS

    def of(self, words):
        return [p for p in self.calls if words in p]

    async def __call__(self, choice, prompt, project_root, max_tokens=4000, loose=False):
        self.calls.append(prompt)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            found = re.search(r"^\[이번 섹션\] (\d+)/", prompt, re.M)
            number = int(found[1]) if found else 0
            await asyncio.sleep(self.delay * (len(self.heads) + 1 - number) if number else 0)
            if "자료 읽기" in prompt:
                return "- 고른 사실"
            if "새 문서의 개요" in prompt:
                return "제목: 문서\n요약: 요약.\n===\n" + "\n".join(f"- {h}" for h in self.heads)
            if "일관성 점검" in prompt or "위키 작업(점검)" in prompt:
                return json.dumps(self.verdict, ensure_ascii=False)
            if number:
                if number == self.fail:
                    raise backends.BackendError("모델 오류")
                return f"===\n본문{number} " + ("다시" if "[점검에서 나온 문제]" in prompt else "처음")
            if "번째 부분" in prompt:
                return "===\n" + sent_scope(prompt)
            return "제목: 하나\n요약: 요약.\n===\n한 번에 쓴 글"
        finally:
            self.running -= 1


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *args: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    return fake


def queue_slot(total, seen):
    """A slot factory on a real run queue, as the route's."""
    def make():
        queue = runq.RunQueue(lambda: total)

        @contextlib.asynccontextmanager
        async def slot():
            async with queue.take("c", priority=runq.BACKGROUND):
                seen.append(queue.held())
                yield
        return slot
    return make()


@pytest.fixture
def long_material(project, monkeypatch):
    monkeypatch.setattr(wiki_longgen, "SOURCE_DIRECT", 100)
    return [note(project, "# 자료\n\n" + "내용 " * 200 + "\n", "자료")]


def made(project, request, **kw):
    return asyncio.run(wiki_ai.propose(project, CHOICE, request, **kw))


def ask(mode, refs=(), words="써 줘"):
    return {"mode": "new", "ask": words, "evidence": False, "answer_mode": mode, "refs": list(refs)}


def bodies(result):
    return re.findall(r"본문\d \S+", result["text"])


def test_sections_run_at_once_in_plan_order_and_are_checked_together(project, model, long_material):
    seen = []
    model.verdict = {"problems": [{"section": 2, "problem": "앞 섹션과 어긋남"}, {"section": 9, "problem": "없는 것"}]}
    result = made(project, ask("normal", long_material), slot=queue_slot(10, seen))
    assert 1 < model.peak <= 3 and max(seen) <= 3  # the window's cap
    assert bodies(result) == ["본문1 처음", "본문2 다시", "본문3 처음", "본문4 처음"]
    assert [p.index(f"## {h}") for p in [result["text"]] for h in HEADS] == sorted(result["text"].index(f"## {h}") for h in HEADS)
    assert len(model.of("일관성 점검")) == 1 and len(model.of("[이번 섹션] 2/4")) == 2
    assert "앞 섹션과 어긋남" in model.of("[이번 섹션] 2/4")[-1]
    assert not model.of("위키 작업(점검)")


def test_the_run_queue_bounds_the_sections(project, model, long_material):
    seen = []
    made(project, ask("normal", long_material), slot=queue_slot(2, seen))
    assert model.peak == 1 and max(seen) <= 2  # a background call never takes the last place of two


def test_light_writes_one_by_one_without_checks(project, model, long_material):
    picked = []
    result = made(project, ask("light", long_material), on_pick=picked.append)
    assert model.peak == 1 and bodies(result) == [f"본문{n} 처음" for n in range(1, 5)]
    assert not model.of("일관성 점검") and picked[0]["mode"] == "light" and picked[0]["asked"] == "light"


def test_deep_checks_each_section_once(project, model):
    model.verdict = {"problems": ["빠진 것이 있음"]}
    picked = []
    result = made(project, ask("deep"), on_pick=picked.append)
    assert picked[0]["label"] == "깊은"
    assert len(model.of("위키 작업(점검)")) == 4 and len(model.of("[이번 섹션]")) == 8
    assert bodies(result) == [f"본문{n} 다시" for n in range(1, 5)]


def test_deep_checks_a_single_reply_once(project, model):
    model.heads, model.verdict = ["하나"], {"problems": ["더 짧게"]}
    made(project, ask("deep"))
    # an outline of one heading is no outline: then the note, its check, the rewrite
    assert len(model.calls) == 4 and "더 짧게" in model.calls[-1]


def test_auto_picks_by_the_request(project, model):
    picked = []
    made(project, ask("auto"), on_pick=picked.append)
    assert picked[0]["label"] == "자동 → 가볍게" and len(model.calls) == 1
    picked.clear()
    words = "환불 규칙과 교환 규칙의 차이를 비교 분석해서 전부 정리해 줘. 원인도 조사해 줘. 장단점도 알려 줘."
    made(project, ask("auto", words=words), on_pick=picked.append)
    assert picked[0]["mode"] == "deep" and picked[0]["label"] == "자동 → 깊게"


def test_a_note_too_long_for_one_call_is_not_checked_together_and_says_so(project, model, monkeypatch):
    body = "# 긴\n\n" + "\n\n".join(f"## 절 {n}\n\n" + "고칠 말입니다. " * 400 for n in range(20)) + "\n"
    rel = note(project, body, "긴")
    result = made(project, given(project, rel, answer_mode="normal"))
    assert result["sent"]["sections"] >= 2 and not model.of("일관성 점검")
    assert [n["text"] for n in result["notices"] if n["code"] == "consistency"] == [wiki_ai.NO_CONSISTENCY]


def test_a_failing_section_is_named_and_nothing_is_made(project, model, long_material):
    model.fail = 2

    async def run():
        with pytest.raises(backends.BackendError, match="2번 섹션 '규칙'을 쓰지 못했습니다"):
            await wiki_ai.propose(project, CHOICE, ask("normal", long_material))
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(run())
    assert not model.of("일관성 점검")


def test_the_call_budget_stops_the_request(project, model, long_material):
    subwork.save_settings({"max_calls": 10})
    model.heads = [f"절{n}" for n in range(12)]
    with pytest.raises(wiki.WikiError) as stopped:
        made(project, ask("normal", long_material))
    assert stopped.value.code == "limit" and "10회" in str(stopped.value) and len(model.calls) == 10


def test_stopping_cancels_every_section(project, model, long_material):
    model.delay = 5

    async def run():
        task = asyncio.create_task(wiki_ai.propose(project, CHOICE, ask("normal", long_material)))
        for _ in range(500):
            await asyncio.sleep(0.01)
            if model.running == 3:
                break
        assert model.running == 3
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert asyncio.all_tasks() == {asyncio.current_task()} and model.running == 0
        assert not subwork.WINDOWS.held

    asyncio.run(run())


def test_the_route_takes_a_background_place_per_call_and_shows_the_pick(project, model, long_material, monkeypatch):
    taken = []
    real = runq.RunQueue.wait

    async def wait(self, ticket):
        await real(self, ticket)
        taken.append((ticket.priority, ticket.connection))

    monkeypatch.setattr(runq.RunQueue, "wait", wait)
    with client(project.root.parent) as c:
        assert post(c, AI, ask("normal", long_material)).status_code == 202
        done = finished(c)
    assert done["error"] is None and done["pick"]["label"] == "보통"
    assert len(taken) == len(model.calls) and set(taken) == {(runq.BACKGROUND, CHOICE.backend)}
