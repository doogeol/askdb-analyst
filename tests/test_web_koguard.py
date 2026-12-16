"""언어 점검 at the seams (askdb/web_koguard.py): the rule with a question, the repaired answer and its
notice in 근거, the one rewrite and its verification, the settings and the per-chat choice, the
escalation for Qwen and for models that drift, the wiki save path."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from askdb import agent, backends, koguard, web_koguard, wiki_ai
from test_web import CHATS, new_chat, post, question, scripted, synced  # noqa: F401
from test_wiki_ai import given, model, note, propose  # noqa: F401
from test_wiki import project  # noqa: F401

PINNED_NOTE = ("[답변 언어] 한국어(한글)로만 답한다. 한자·일본어·다른 문자를 섞지 않는다(출처를 그대로 "
               "인용하거나 사용자가 그 언어로 쓴 경우만 예외). 한자어는 한글로 쓴다. Answer in Korean (Hangul) "
               "only; no Chinese characters, Japanese or other scripts unless quoting a source verbatim.")


def test_the_language_note_is_pinned_and_short():
    assert koguard.LANGUAGE_NOTE == PINNED_NOTE
    assert len(koguard.LANGUAGE_NOTE) < 300 and len(koguard.FOLLOW_NOTE) < 200 and len(koguard.TAIL) < 100
    assert koguard.note("ko") == PINNED_NOTE and koguard.note("follow") == koguard.FOLLOW_NOTE
    assert koguard.note("any") == ""
    assert "SYSTEM" not in PINNED_NOTE and PINNED_NOTE not in agent.SYSTEM  # added by the hook, not the prompt


def answer(text, **more):
    return agent.Answer(text=text, **more)


def context(**more):
    return koguard.Context(**{"sensitivity": "high", **more})


def test_guard_answer_repairs_text_and_prose_fields_but_never_sql_or_rows():
    found = answer("데이터를 分析합니다。매출은 10% 늘었습니다.", sql="SELECT '分析' AS x",
                   assumptions=["理由는 계절"], clarification="기준은 年度인가요？", followups=["数据를 더 볼까요?"],
                   chart={"type": "bar", "title": "월별 结果", "series": []},
                   result={"columns": ["名前"], "rows": [["東京"]]})
    outcome = web_koguard.guard_answer(found, context())
    assert found.text == "데이터를 분석합니다. 매출은 10% 늘었습니다."
    assert found.sql == "SELECT '分析' AS x" and found.result == {"columns": ["名前"], "rows": [["東京"]]}
    assert found.assumptions == ["이유는 계절"] and found.followups == ["데이터를 더 볼까요?"]
    assert found.clarification.endswith("?")
    summary = outcome.summary()
    assert summary["notice"].startswith("언어 점검: 한자 1곳 자동 수정")
    assert summary["original"] == "데이터를 分析합니다。매출은 10% 늘었습니다."


def test_the_rewrite_is_taken_only_when_it_keeps_everything():
    text = "결과は以下の通りです。매출은 1,200원이고 [1] 근거입니다."
    calls = []

    def run_async(fn, outcome, ctx, choice):
        calls.append(outcome.text)
        return asyncio.run(fn(outcome, ctx, choice))

    async def good(choice, prompt, root, max_tokens=0, loose=False):
        fence = prompt.split("<<<", 1)[1].split("\n", 1)[0]
        return f"<<<{fence}\n결과는 다음과 같습니다. 매출은 1,200원이고 [1] 근거입니다.\n{fence}>>>"

    async def bad(choice, prompt, root, max_tokens=0, loose=False):
        return "결과는 다음과 같습니다. 매출은 1,300원입니다."  # a number changed, the citation lost

    choice = backends.Choice("claude_api", "qwen3.8", "settings", None)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(backends, "complete", good)
        found = answer(text)
        outcome = web_koguard.guard_answer(found, context(), choice, run_async)
        assert found.text == "결과는 다음과 같습니다. 매출은 1,200원이고 [1] 근거입니다."
        assert outcome.rewritten and "재작성" in outcome.summary()["notice"] and len(calls) == 1
        mp.setattr(backends, "complete", bad)
        found = answer(text)
        outcome = web_koguard.guard_answer(found, context(), choice, run_async)
        assert "以下" in found.text and "1,200" in found.text  # the deterministic result is kept
        assert "수정하지 못한 부분" in outcome.summary()["notice"]

        async def broken(*args, **kwargs):
            raise backends.BackendError("연결 끊김")
        mp.setattr(backends, "complete", broken)
        found = answer(text)
        web_koguard.guard_answer(found, context(), choice, run_async)
        assert "以下" in found.text
    found = answer(text)
    web_koguard.guard_answer(found, context(repair=False), choice, run_async)
    assert len(calls) == 3  # repair off: no call


def test_a_qwen_model_gets_the_rule_again_at_the_end_from_the_first_answer(tmp_path):
    project = NS(local=tmp_path)
    ask = NS(chat="c0123456789", question="매출은?", entry={})
    qwen = backends.Choice("direct", "Qwen4-1M", "settings", None)
    other = backends.Choice("direct", "llama-x", "settings", None)
    assert web_koguard.question_for(project, ask, qwen) == "매출은?" + koguard.TAIL
    assert web_koguard.question_for(project, ask, other) == "매출은?"
    for _ in range(3):
        koguard.record_drift(koguard.model_key("direct", "llama-x"), True)
    assert web_koguard.question_for(project, ask, other).endswith(koguard.TAIL)
    koguard.set_chat_language(tmp_path, "c0123456789", "any")
    assert web_koguard.question_for(project, ask, qwen) == "매출은?"  # 제한 없음: nothing repeated
    koguard.set_chat_language(tmp_path, "c0123456789", "follow")
    japanese = NS(chat="c0123456789", question="売上はどうですか", entry={})
    assert web_koguard.question_for(project, japanese, qwen) == "売上はどうですか"


def test_the_hint_comes_from_the_counter_not_the_name():
    key = koguard.model_key("direct", "qwen3.8")
    assert koguard.drift_of(key)["often"] is False  # a Qwen model is not marked before it drifts
    clean = koguard.process("매출은 10% 늘었습니다.", context())
    assert web_koguard.drifted(clean) is False
    assert web_koguard.drifted(koguard.process("데이터를 分析합니다.", context())) is True
    assert web_koguard.drifted(koguard.process("값，합계。", context())) is False  # punctuation only


def test_settings_and_the_per_chat_choice_through_the_api(synced):  # noqa: F811
    shown = synced.get("/api/koguard").json()
    assert shown["settings"] == koguard.DEFAULTS and shown["models"] == {}
    saved = post(synced, "/api/koguard", {"language": "follow", "sensitivity": "high", "gloss": True}, "PUT")
    assert saved.json()["settings"]["language"] == "follow" and saved.json()["settings"]["gloss"] is True
    assert post(synced, "/api/koguard", {"language": "zh"}, "PUT").status_code == 400
    assert post(synced, "/api/koguard", {"repair": "yes"}, "PUT").status_code == 400
    cid = new_chat(synced)
    path = f"{CHATS}/{cid}/koguard"
    assert synced.get(path).json() == {"language": None, "effective": "follow"}
    assert post(synced, path, {"language": "any"}, "PUT").json() == {"language": "any", "effective": "any"}
    assert post(synced, path, {"language": "en"}, "PUT").status_code == 400
    assert post(synced, path, {"language": None}, "PUT").json()["language"] is None
    assert synced.get(f"{CHATS}/c0000000000/koguard").status_code == 404
    post(synced, "/api/koguard", dict(koguard.DEFAULTS), "PUT")


def test_the_hook_sends_the_rule_and_the_answer_comes_back_repaired(synced, monkeypatch):  # noqa: F811
    ctx = synced.app.state.ctx
    assert ctx.answer_hooks[0].__qualname__.startswith("routes.") and "koguard" in ctx.answer_hooks[0].__module__
    cid = new_chat(synced)
    _, project, hub = ctx.open_named("shop")
    node = ctx.chat_node(hub.store, cid)
    rule = next(h for h in ctx.extra_hooks if h.__module__ == "askdb.web_koguard")
    assert rule(project, hub, node, {"question": "?"}) == ([koguard.LANGUAGE_NOTE], None, {})
    koguard.set_chat_language(project.local, cid, "any")
    assert rule(project, hub, node, {"question": "?"}) == ([], None, {})
    koguard.set_chat_language(project.local, cid, None)

    scripted(monkeypatch, [("report", {"answer": "데이터를 分析합니다。<think>x</think>결과입니다.",
                                       "followups": ["数据를 볼까요?"]})])
    entry = question(synced, "매출 분석해 줘", cid)
    assert entry["text"] == "데이터를 분석합니다. 결과입니다."
    assert entry["koguard"]["notice"].startswith("언어 점검:") and "<think>" not in entry["koguard"]["original"]
    assert "分析" in entry["koguard"]["original"] and entry["koguard"]["left"] == 0
    scripted(monkeypatch, [("report", {"answer": "매출은 10% 늘었습니다."})])
    entry = question(synced, "다음", cid)
    assert "koguard" not in entry  # a clean answer carries nothing


def test_the_wiki_draft_is_repaired_before_it_is_saved(project, model):  # noqa: F811
    rel = note(project)
    model.reply = "요약: 고쳤습니다.\n===\n데이터를 分析합니다。새 문단입니다."
    done = propose(project, given(project, rel))
    text = done.get("text") or done.get("now") or str(done)
    assert "分析" not in text and "분석합니다" in text
    assert any(n.get("code") == "koguard" and n["text"].startswith("언어 점검:") for n in done["notices"])


def test_guard_text_keeps_terms_the_source_holds():
    source = "[자료] 「東京本社」 매출 보고서"
    assert koguard.guard_text("東京本社 매출이 늘었습니다", evidence=(source,))[0] == "東京本社 매출이 늘었습니다"
    fixed, said = koguard.guard_text("데이터를 分析합니다")
    assert fixed == "데이터를 분석합니다" and said.startswith("언어 점검:")
    assert wiki_ai.koguard is koguard
