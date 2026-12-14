"""이어서 물어보기 (design-ask-dashboard §A4): an optional argument of `report`, three chips under the
last answer."""
import asyncio
import re

import pytest

from askdb import agent, backends, textmode, web
from askdb.mcp_server import build_server
from test_scope import CHOICE, HISTORY, QUESTION, TEXT, project, sent  # noqa: F401
from test_web import client, post, question


@pytest.mark.parametrize("given, kept", [
    (["월별 추이는?", "지역별로 나눠 줘"], ["월별 추이는?", "지역별로 나눠 줘"]),
    (["a", "a ", "b", "c", "d"], ["a", "b", "c"]),
    (["  여러\n줄\t질문  "], ["여러 줄 질문"]),
    (["x" * 200], ["x" * 80]),
    (["나쁜\x00\x1b글‮자"], ["나쁜글자"]),
    (["", "  ", 3, None, {"q": "a"}, "남는 것"], ["남는 것"]),
    ("글 하나", []), (None, []), ({"a": 1}, []),
])
def test_only_plain_short_lines_are_kept(given, kept):
    assert agent.followups(given) == kept


def test_finish_takes_them_and_a_clarification_has_none(project):
    answer = agent.Answer()
    assert agent.finish(project, "q", {"answer": "a", "followups": ["다음은?"]}, answer) is None
    assert answer.followups == ["다음은?"]
    agent.finish(project, "q", {"answer": "a", "clarification": "기준은?", "followups": ["다음은?"]}, answer)
    assert answer.followups == []
    agent.finish(project, "q", {"answer": "a", "followups": "글"}, answer)  # a wrong shape is no error
    assert answer.followups == []


def test_the_tools_offer_the_argument(project, tmp_path):
    assert "followups" in agent.REPORT_TOOL["input_schema"]["properties"]
    assert "followups" not in agent.REPORT_TOOL["input_schema"]["required"]
    tools = asyncio.run(build_server(project, tmp_path / "trace").list_tools())
    report = next(t for t in tools if t.name == "report")
    assert "followups" in report.input_schema["properties"]


def test_a_model_without_tools_is_asked_in_words_only_when_it_is_wanted(fake_cli, project):
    plain = sent(fake_cli, project, "text-only")
    asked = sent(fake_cli, project, "text-only", followups=True)
    assert plain == TEXT and textmode.FOLLOWUPS not in plain
    assert asked.replace("\n" + textmode.FOLLOWUPS, "") == plain != asked
    kind, value = textmode.read('```json\n{"answer": "a", "followups": ["b"]}\n```')
    assert kind == "answer" and value["followups"] == ["b"]


def test_the_setting_round_trips():
    assert backends.defaults()["followups"] is True and backends.load_settings()[0]["followups"] is True
    backends.update_settings({"followups": False})
    assert backends.load_settings()[0]["followups"] is False
    backends.update_settings({"cite": False})  # another switch keeps it
    assert backends.load_settings()[0]["followups"] is False
    with pytest.raises(ValueError):
        backends.update_settings({"followups": "no"})


@pytest.mark.parametrize("on", [True, False])
def test_the_entry_keeps_them_only_while_the_switch_is_on(project, monkeypatch, on):
    backends.update_settings({"followups": on})

    async def answer(*args, **more):
        found = agent.Answer(text="답")
        agent.finish(project, "q", {"answer": "답", "followups": ["다음은?"]}, found)
        return found

    monkeypatch.setattr(backends, "ask_cli", answer)
    monkeypatch.setattr(backends, "current", lambda: (
        {}, backends.Choice("opencode", "corp/llm-a", "settings"), {"ready": True, "reason": None}))
    with client(project.root.parent) as c:
        entry = question(c, "금액은?")
    assert entry.get("followups") == (["다음은?"] if on else None)


def test_the_chips_are_text_under_the_last_answer_only():
    chips = (web.STATIC / "followups.js").read_text(encoding="utf-8")
    ask = (web.STATIC / "ask.js").read_text(encoding="utf-8")
    assert "entry.error" in chips and "entry.clarification" in chips and "slice(0, 3)" in chips
    assert re.search(r"chat\.entries\[chat\.entries\.length - 1\]", ask) and "!runningItem()" in ask
    assert "submit(text)" in ask and '"후속 질문 제안"' in (web.STATIC / "settings.js").read_text(encoding="utf-8")
