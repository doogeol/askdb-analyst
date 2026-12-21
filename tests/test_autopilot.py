"""알아서 다하기 (askdb/autopilot.py): a run that never waits for the person. Fake models that try to ask
questions or wait for a plan check; the guards that stay; the settings; the chat and wiki-job paths."""
from __future__ import annotations

import json
import time

import pytest

from askdb import agent, autopilot as ap, backends, research, web, wiki
from askdb import research_plan as rp
from askdb.research import Reply

from test_research import Fake, default_sub, new, project, run  # noqa: F401
from test_wiki import CHOICE, HEADERS, READY, client, project as wiki_project  # noqa: F401
from test_wiki_ai import Model, given, note

B = "/api/projects/shop"


def auto(project, **settings):
    """A research in the mode, with a plan check and clarifying questions it must not wait for."""
    return new(project, confirm=True, autopilot=True, **settings)


def asking_sub(times):
    """A sub-question run that asks the person back its first `times` runs of each question."""
    seen: dict[str, int] = {}

    def sub(prompt, live, n):
        seen[prompt] = seen.get(prompt, 0) + 1
        if seen[prompt] <= times:
            return Reply(text="기간을 알려 주세요?", clarification="어느 기간을 원하시나요?", tokens=(1, 1))
        return default_sub(prompt, live, n)
    return sub


# --- the module ----------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["분석 기간을 알려 주세요.", "어느 쪽을 원하시나요?", "이대로 진행할까요?",
                                  "결과를 표로 드릴까요?", "Could you clarify the period?", "기준을 정해 주세요"])
def test_a_reply_that_asks_the_person(text):
    assert ap.asks_person(f"조사했습니다.\n{text}") and ap.question_of(f"앞\n{text}")


@pytest.mark.parametrize("text", ["매출은 100입니다.", "환불은 7일 이내 가능하다 [S1].", "", "왜 늘었을까? 계절 탓이다.\n표 참고.\n끝.\n정리."])
def test_a_reply_that_does_not(text):
    assert not ap.asks_person(text)


def test_only_safe_pauses_are_decided_and_every_guard_is_refused():
    for kind in ap.SAFE:
        made = ap.decide(kind, "세부")
        assert made["text"].startswith("위임으로 자동 결정: ") and "세부" in made["text"]
    for kind in [*ap.GUARDED, "anything_else"]:
        with pytest.raises(ap.Refused) as refused:
            ap.decide(kind)
        assert "자동으로 허락하지 않습니다" in str(refused.value)
    assert set(ap.GUARDED) >= {"write_outside", "network", "add_tool", "delete", "over_limit", "write_sql", "edit_page"}


def test_the_setting_is_off_until_turned_on_and_stays(project):
    assert ap.load() == {"research": False, "wiki": False}
    assert ap.save({"research": True})["research"] is True
    assert ap.load() == {"research": True, "wiki": False}
    with pytest.raises(ValueError):
        ap.save({"wiki": "yes"})
    ap.settings_path().write_text("{broken", encoding="utf-8")
    assert ap.load() == {"research": False, "wiki": False}
    assert ap.chat_on(project, "c0123456789") is False
    ap.set_chat(project, "c0123456789", True)
    assert ap.chat_on(project, "c0123456789") is True
    ap.set_chat(project, "c0123456789", False)
    assert ap.chat_on(project, "c0123456789") is False


# --- 딥리서치 ------------------------------------------------------------------------------------

def test_a_research_in_the_mode_never_waits(project):
    store = auto(project)
    fake = Fake(clarify=["기간은 언제부터인가요?", "어느 지역인가요?"])
    state, engine = run(project, store, fake)
    assert state["status"] == "done", state
    assert fake.count("research-clarify") == 0  # nothing to ask, so not even asked for
    texts = [d["text"] for d in state["decisions"]]
    assert any("넓고 흔한 뜻" in t for t in texts) and any("계획을 확인 없이 승인" in t for t in texts)
    assert all(t.startswith("위임으로 자동 결정: ") for t in texts)
    assert all(ap.NOTE in c["extra"].notes for c in fake.calls if c["tools"])
    assert all(ap.NOTE in c["prompt"] for c in fake.calls if not c["tools"])
    report = store.report()
    assert "## 알아서 다하기 요약" in report and "### 가정한 것" in report and "### 확인할 것" in report
    assert "### 자동으로 정한 것" in report and "넓고 흔한 뜻" in report.split("### 가정한 것")[1]
    shown = research.view(project, store.id)
    assert shown["autopilot"] is True and shown["decisions"] and shown["open_questions"] == []


def test_without_the_mode_the_pauses_are_as_before(project):
    store = new(project, confirm=True)
    state, _ = run(project, store, Fake(clarify=["기간은?"]))
    assert state["status"] == "clarifying" and not state.get("decisions")
    research.answer_clarify(project, store.id, None, True)
    state, _ = run(project, store, Fake())
    assert state["status"] == "waiting_plan"
    assert research.view(project, store.id)["autopilot"] is False


def test_a_sub_question_that_asks_is_asked_once_more_and_then_answered(project):
    store = auto(project)
    fake = Fake(sub=asking_sub(1))
    state, _ = run(project, store, fake)
    assert state["status"] == "done" and state["open_questions"] == []
    runs = [c for c in fake.calls if c["tools"]]
    assert len(runs) == 8  # 4 sub-questions, each asked twice
    again = [c for c in runs if ap.RETRY in c["extra"].notes]
    assert len(again) == 4 and all(c["extra"].notes[-1].startswith("[딥리서치 하위 질문]") for c in again)
    assert sum("되물어" in d["text"] for d in state["decisions"]) == 4


def test_a_sub_question_that_keeps_asking_ends_with_the_best_it_has(project):
    store = auto(project)
    fake = Fake(sub=asking_sub(99))
    state, _ = run(project, store, fake)
    assert state["status"] == "done", state  # never hangs on an answer that cannot come
    assert len([c for c in fake.calls if c["tools"]]) == 8  # asked once more, not again and again
    assert "어느 기간을 원하시나요?" in state["open_questions"]
    report = store.report()
    assert "어느 기간을 원하시나요?" in report.split("### 확인할 것")[1]


def test_a_writer_that_asks_is_asked_once_more(project):
    store = auto(project)
    fake = Fake(section=lambda prompt, f: "어느 쪽을 원하시나요?" if ap.RETRY not in prompt else "환불은 7일 [S1].")
    state, _ = run(project, store, fake)
    assert state["status"] == "done" and state["open_questions"] == []
    prompts = [c["prompt"] for c in fake.calls if c["purpose"] == "research-section"]
    assert len(prompts) == 4 and sum(ap.RETRY in p for p in prompts) == 2


def test_a_plan_that_is_a_question_falls_back_to_the_question_itself(project):
    class Asking(Fake):
        async def run(self, purpose, **kw):
            if purpose == "research-plan":
                self.calls.append({"purpose": purpose, "prompt": kw["prompt"], "tools": False, "extra": None})
                return Reply(text="어떤 기간을 원하시나요?")
            return await super().run(purpose, **kw)

    store = auto(project)
    fake = Asking()
    state, _ = run(project, store, fake)
    assert state["status"] == "done", state
    assert fake.count("research-plan") == 2  # asked once more
    assert [q["text"] for q in store.plan()["questions"]] == ["환불 정책과 매출의 관계는?"]
    assert any("원래 질문 하나로" in d["text"] for d in state["decisions"])
    plain = new(project)
    state, _ = run(project, plain, Asking())
    assert state["status"] == "failed"  # without the mode: as before


def test_the_call_ceiling_still_stops_a_run_in_the_mode(project):
    store = auto(project, max_calls=4)
    fake = Fake(sub=asking_sub(99))
    state, _ = run(project, store, fake)
    assert state["status"] == "limit" and state["calls"] <= 4


def test_the_live_web_is_not_opened_by_the_mode(project):
    store = auto(project)
    fake = Fake()
    state, engine = run(project, store, fake, live_names=None)  # no site the person turned live and agreed to
    assert state["status"] == "done" and "web" not in engine.available()
    assert not any(c["live"] for c in fake.calls if c["tools"])


def test_the_engine_never_decides_a_guarded_kind(project):
    store = auto(project)
    engine = research.Engine(project, store.id, models=Fake(), live_names=[])
    for kind in ap.GUARDED:
        with pytest.raises(ap.Refused):
            engine.decided(kind)
    assert engine.state["decisions"] == []


# --- the web routes ------------------------------------------------------------------------------

@pytest.fixture
def connected(monkeypatch):
    monkeypatch.setattr(backends, "status_of", lambda *a: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))


def send(c, method, path, data=None):
    return c.request(method, path, json={} if data is None else data, headers=HEADERS)


def wait(found, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = found()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("never came")


def data_chat(c) -> str:
    made = send(c, "POST", f"{B}/chats", {"type": "chat", "parent": None, "mode": "data"})
    assert made.status_code in (200, 201), made.text
    return made.json()["node"]["id"]


def test_the_settings_route(wiki_project, connected):
    with client(wiki_project.root.parent) as c:
        assert c.get("/api/autopilot").json() == {"research": False, "wiki": False}
        assert send(c, "PUT", "/api/autopilot", {"wiki": True}).json() == {"research": False, "wiki": True}
        assert send(c, "PUT", "/api/autopilot", {"research": 1}).status_code == 400
    with client(wiki_project.root.parent) as c:  # kept for the person, across a restart
        assert c.get("/api/autopilot").json()["wiki"] is True


def test_a_research_started_in_the_mode_from_the_web(wiki_project, connected, monkeypatch):
    fake = Fake(clarify=["기간은?"], delay=0.01)
    monkeypatch.setattr(research, "MODELS", fake)
    with client(wiki_project.root.parent) as c:
        cid = data_chat(c)
        made = send(c, "POST", f"{B}/research", {"chat": cid, "question": "환불과 매출의 관계는?", "autopilot": True})
        assert made.status_code == 202, made.text
        rid = made.json()["research"]["id"]
        seen = set()

        def finished():
            shown = c.get(f"{B}/research/{rid}").json()["research"]
            seen.add(shown["status"])
            return shown if shown["status"] in ("done", "failed") else None
        shown = wait(finished)
        assert shown["status"] == "done" and shown["autopilot"] is True and not seen & {"clarifying", "waiting_plan"}
        entry = c.get(f"{B}/chats/{cid}").json()["entries"][-1]
        assert "## 알아서 다하기 요약" in entry["text"]
        # the person's setting is the default of a request that does not say
        send(c, "PUT", "/api/autopilot", {"research": True})
        made = send(c, "POST", f"{B}/research", {"chat": cid, "question": "다른 질문입니다"})
        assert made.json()["research"]["autopilot"] is True


class Answers:
    """A chat question's answer, as the test scripts it: a clarification `asks` times, then a text."""

    def __init__(self, asks=0):
        self.asks, self.calls = asks, []

    async def __call__(self, project, question, history, choice, on_query, enter, **more):
        self.calls.append(more.get("extra"))
        if len(self.calls) <= self.asks:
            return agent.Answer(text="", clarification="어느 기간을 원하시나요?", backend="opencode", model="x"), None
        return agent.Answer(text="매출은 100입니다.", assumptions=["기간은 전체로 봤습니다"], backend="opencode",
                            model="x"), None


def ask(c, cid, **body):
    reply = send(c, "POST", f"{B}/chats/{cid}/ask", {"question": "매출 추이는?", **body})
    assert reply.status_code == 202, reply.text
    wait(lambda: c.get(f"{B}/chats/{cid}").json()["running"] is None)
    return c.get(f"{B}/chats/{cid}").json()["entries"][-1]


def test_a_chat_question_in_the_mode_asks_again_once(wiki_project, connected, monkeypatch):
    answers = Answers(asks=1)
    monkeypatch.setattr(web, "answer", answers)
    with client(wiki_project.root.parent) as c:
        cid = data_chat(c)
        entry = ask(c, cid, autopilot=True)
        assert len(answers.calls) == 2 and ap.NOTE in answers.calls[0].notes and ap.RETRY in answers.calls[1].notes
        assert entry["clarification"] is None and entry["text"].startswith("매출은 100입니다.")
        assert "## 알아서 다하기 요약" in entry["text"] and "기간은 전체로 봤습니다" in entry["text"]
        log = entry["autopilot"]
        assert log["retried"] is True and log["open"] == [] and log["steps"][-1] == "답을 썼습니다"


def test_a_chat_question_that_keeps_asking_ends_with_its_question_open(wiki_project, connected, monkeypatch):
    answers = Answers(asks=99)
    monkeypatch.setattr(web, "answer", answers)
    with client(wiki_project.root.parent) as c:
        cid = data_chat(c)
        entry = ask(c, cid, autopilot=True)
        assert len(answers.calls) == 2  # never a third time, never a wait
        assert entry["clarification"] is None and entry["autopilot"]["open"] == ["어느 기간을 원하시나요?"]
        assert "어느 기간을 원하시나요?" in entry["text"].split("### 확인할 것")[1]


def test_even_without_autopilot_legacy_clarifications_get_one_retry(wiki_project, connected, monkeypatch):
    answers = Answers(asks=1)
    monkeypatch.setattr(web, "answer", answers)
    with client(wiki_project.root.parent) as c:
        cid = data_chat(c)
        entry = ask(c, cid)
        assert len(answers.calls) == 2 and entry["clarification"] is None and "autopilot" not in entry
        assert ap.DIRECT in answers.calls[-1].notes
        assert entry["text"] == "매출은 100입니다." and entry["assumptions"] == ["기간은 전체로 봤습니다"]
        assert all(ap.NOTE not in (getattr(e, "notes", None) or []) for e in answers.calls)


def test_keep_on_for_a_conversation(wiki_project, connected, monkeypatch):
    answers = Answers()
    monkeypatch.setattr(web, "answer", answers)
    with client(wiki_project.root.parent) as c:
        cid = data_chat(c)
        assert c.get(f"{B}/autopilot/chats", params={"chat": cid}).json() == {"on": False}
        assert send(c, "PUT", f"{B}/autopilot/chats", {"chat": cid, "on": True}).json() == {"on": True}
        assert c.get(f"{B}/autopilot/chats", params={"chat": cid}).json() == {"on": True}
        assert ask(c, cid)["autopilot"]["on"] is True
        assert "autopilot" not in ask(c, cid, autopilot=False)  # this question only: off
        assert send(c, "PUT", f"{B}/autopilot/chats", {"chat": cid, "on": False}).json() == {"on": False}
        assert "autopilot" not in ask(c, cid)
        assert send(c, "PUT", f"{B}/autopilot/chats", {"chat": "nope", "on": True}).status_code == 404
        assert send(c, "POST", f"{B}/chats/{cid}/ask", {"question": "q", "autopilot": "yes"}).status_code == 400


# --- 'AI에게 시키기' wiki jobs ----------------------------------------------------------------------

AI = B + "/wiki/ai"


@pytest.fixture
def wiki_model(monkeypatch):
    fake = Model("제목: 환불 정리\n===\n환불 본문")
    monkeypatch.setattr(backends, "complete", fake)
    monkeypatch.setattr(backends, "status_of", lambda *a: READY)
    monkeypatch.setattr(backends, "current", lambda: ({}, CHOICE, READY))
    yield fake
    fake.hold = False


def job_done(c):
    """The newest wiki job of the project once it has ended, as the jobs list shows it (aijobs.py)."""
    return wait(lambda: (d := (c.get(AI).json()["jobs"] or [{"running": True}])[-1])["running"] is False and d)


def test_a_new_note_job_in_the_mode_makes_the_note(wiki_project, wiki_model):
    with client(wiki_project.root.parent) as c:
        assert send(c, "POST", AI, {"mode": "new", "ask": "환불", "evidence": False, "autopilot": True}).status_code == 202
        done = job_done(c)
        assert done["autopilot"] is True and done["error"] is None
        made = done["result"]["made"]
        assert made == {"path": done["result"]["saved"]["path"], "title": done["result"]["saved"]["title"]}  # the job's own save
        page = c.get(f"{B}/wiki/pages/{made['path']}").json()
        assert made["title"] == "환불 정리" and "환불 본문" in page["text"] and page["status"] == "draft"
        assert ap.NOTE in wiki_model.calls[0].prompt
        assert any(line.startswith("위임으로 자동 결정: 새 문서") for line in done["result"]["log"])
        send(c, "POST", AI + "/cancel", {"id": done["id"]})  # the kept result is let go; the note stays
        send(c, "POST", AI, {"mode": "new", "ask": "환불", "evidence": False, "autopilot": True})
        again = job_done(c)["result"]
        assert again["made"]["title"] == "환불 정리 (2)" and any("번호를 붙였습니다" in x for x in again["log"])


def test_the_delegated_note_is_saved_through_the_journal_like_any_job(wiki_project, wiki_model):
    from askdb import aijobs
    with client(wiki_project.root.parent) as c:
        send(c, "POST", AI, {"mode": "new", "ask": "환불", "evidence": False, "autopilot": True})
        done = job_done(c)
        records = aijobs.journal_all(wiki_project)  # one code path: the record is there until the person has seen the job
        assert [r["id"] for r in records] == [done["id"]] and records[0]["path"] == done["result"]["made"]["path"]
        send(c, "POST", AI + "/cancel", {"id": done["id"]})
        assert aijobs.journal_all(wiki_project) == []


def test_a_job_without_the_mode_makes_nothing_of_its_own(wiki_project, wiki_model):
    with client(wiki_project.root.parent) as c:
        send(c, "POST", AI, {"mode": "new", "ask": "환불", "evidence": False})
        done = job_done(c)
        assert done["autopilot"] is False and "made" not in done["result"] and "log" not in done["result"]
        assert done["result"]["saved"]["title"] == "환불 정리"  # saved at once, as every new note is (aijobs-bg)
        assert ap.NOTE not in wiki_model.calls[0].prompt


def test_an_edit_job_in_the_mode_stays_a_proposal(wiki_project, wiki_model):
    rel = note(wiki_project)
    before = (wiki_project.wiki / rel).read_bytes()
    wiki_model.reply = "요약: 고쳤습니다.\n===\n새 문단입니다."
    with client(wiki_project.root.parent) as c:
        started = send(c, "POST", AI, {**given(wiki_project, rel), "autopilot": True})
        assert started.status_code == 202, started.text
        done = job_done(c)
        assert done["error"] is None and "made" not in done["result"]
        assert any("제안으로 남겼습니다" in x for x in done["result"]["log"])
        assert (wiki_project.wiki / rel).read_bytes() == before  # an existing page waits for the person


def test_legacy_question_twice_without_auto_mode_is_not_returned_as_a_prompt(wiki_project, connected, monkeypatch):
    answers = Answers(asks=5)
    monkeypatch.setattr(web, "answer", answers)
    with client(wiki_project.root.parent) as c:
        entry = ask(c, data_chat(c))
        assert len(answers.calls) == 2
        assert entry["clarification"] is None and "어느 기간" not in entry["text"]
        assert entry["assumptions"] and "autopilot" not in entry
        assert "clarification" not in agent.REPORT_TOOL["input_schema"]["properties"]
