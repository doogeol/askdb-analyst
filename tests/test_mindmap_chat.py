"""Mind map in a conversation: the rule that goes with a question, and the mending of the answer (design mindmap §5.4)."""
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from askdb import agent, mindmap as m, plainchat, visuals, web

RULE_LINES = [
    "[마인드맵] 사용자가 마인드맵을 요청했다. 답에 ```mindmap 블록 하나를 넣는다. 들여쓰기 목록으로 쓴다.",
    "- 첫 줄은 `제목: …`. 그다음부터 한 줄에 항목 하나, `- 이름`. 하위 항목은 두 칸 더 들여쓴다.",
    "- 맨 위 항목은 하나(중심 주제). 그 아래 큰 가지 3~7개, 가지마다 하위 2~5개, 깊이는 3단계 안팎.",
    "- 이름은 20자 이내 명사구. 설명이 필요하면 바로 아래 줄에 `> 한 줄 설명`.",
    "- 근거가 위키 노트이면 바로 아래 줄에 `@ 노트 경로#소제목`. 모르는 근거는 쓰지 않는다.",
    "- JSON, mermaid, 선 문자로 그리지 않는다. 블록 앞에 무엇을 정리했는지 한 문장을 쓴다.",
]


def test_the_rule_is_pinned_word_for_word():
    assert m.RULE.split("\n")[:6] == RULE_LINES
    block = m.FENCE.search(m.RULE)
    assert block["lang"] == "mindmap" and block["body"] == "제목: 주문 처리\n- 주문 처리\n  - 접수\n    > 주문서 확인과 재고 조회\n    - 재고 확인\n  - 출고\n"
    assert m.parse(block["body"])[0]["root"]["children"][0]["summary"] == "주문서 확인과 재고 조회"   # the example is readable
    assert m.canonical(block["body"])


@pytest.mark.parametrize("question", ["이 내용을 마인드맵으로 보여줘", "마인드 맵 그려 줘", "mind map of this", "Mind-Map please", "mindmap",
                                      "개념 지도로 정리해 줘", "생각 지도를 만들어", "마인드맵"])
def test_the_rule_goes_with_a_question_that_asks_for_a_map(question):
    assert m.extra_hook(None, None, None, {"question": question}) == ([m.RULE], None, {})


@pytest.mark.parametrize("question", ["지도 앱에서 길 찾는 법", "맵 데이터를 설명해 줘", "mind를 어떻게 다스려?", "지도", "환불은 어떻게 처리하나요?", "", "개념을 설명해 줘", "map reduce"])
def test_other_questions_get_no_rule(question):
    assert m.extra_hook(None, None, None, {"question": question}) == ([], None, {})
    assert m.extra_hook(None, None, None, {}) == ([], None, {})


def test_system_and_format_do_not_carry_the_rule():
    for text in (agent.SYSTEM, agent.FORMAT, agent.PLAIN_SYSTEM):
        assert "마인드맵" not in text and "mindmap" not in text
    assert "mindmap" not in Path(agent.__file__).read_text(encoding="utf-8")


def fixed(text, asked=True):
    return m.repair_fences(text, asked)


MERMAID = "```mermaid\nmindmap\n  root((주문 처리))\n    접수\n      ::icon(fa fa-book)\n      재고[재고 확인]\n    출고(배송)\n    :::urgent\n```"
OUTLINE = "```mindmap\n제목: 주문\n- 주문\n  - 접수\n  - 출고\n```"


def test_repair_fences_table():
    # the languages models give
    for lang in ("markmap", "mind", "mind-map", "mindmap-json", "마인드맵"):
        out, n = fixed(f"앞\n\n```{lang}\n- 주문\n  - 접수\n```\n뒤")
        assert out == "앞\n\n```mindmap\n- 주문\n  - 접수\n```\n뒤" and n == 1, lang
    # Mermaid
    out, n = fixed("정리했습니다.\n\n" + MERMAID + "\n끝")
    assert n == 1 and out.startswith("정리했습니다.\n\n```mindmap\n") and out.endswith("```\n끝")
    body = m.FENCE.search(out)["body"]
    assert [x["label"] for x, _, _ in m.walk(m.parse(body)[0])] == ["주문 처리", "접수", "재고 확인", "배송"]
    assert "mermaid" not in out and "::icon" not in out and ":::" not in out
    assert m.from_mermaid("mindmap\n  a\n    b\n") == "  - a\n    - b\n"
    # a mermaid block that is not a mindmap is left to the diagram check
    flow = "```mermaid\nflowchart TD\n  A --> B\n```"
    assert fixed(flow) == (flow, 0)
    # JSON, in a mindmap fence, and in a json fence only when it was asked for
    tree = json.dumps({"title": "주문", "root": {"label": "주문", "children": [{"label": "접수"}, {"label": "출고"}]}}, ensure_ascii=False)
    out, n = fixed(f"```mindmap\n{tree}\n```")
    assert n == 1 and m.parse(m.FENCE.search(out)["body"])[0]["root"]["children"][1]["label"] == "출고"
    out, n = fixed(f"```json\n{tree}\n```", asked=True)
    assert n == 1 and out.startswith("```mindmap\n제목: 주문\n")
    assert fixed(f"```json\n{tree}\n```", asked=False) == (f"```json\n{tree}\n```", 0)
    assert fixed("```json\n{\"a\": 1}\n```", asked=True)[1] == 0
    # an outline that is not as `dump` writes it is rewritten; a canonical one is left alone
    assert fixed(OUTLINE) == (OUTLINE, 0)
    out, n = fixed("```mindmap\n# 주문\n## 접수\n## 출고\n```")
    assert n == 1 and m.canonical(m.FENCE.search(out)["body"]) and "^r" in out and m.parse(m.FENCE.search(out)["body"])[0]["root"]["children"][0]["label"] == "접수"
    for crooked in ("- 주문\n\t- 접수\n", "* 주문\n  * 접수\n", "- 주문\n     - 접수\n", "- 주문\n  - 접수\n\n\n  - 출고\n  more text\n"):
        out, n = fixed(f"```mindmap\n{crooked}```")
        assert n == 1, crooked
        assert m.canonical(m.FENCE.search(out)["body"]) or "^" in m.FENCE.search(out)["body"]
    # one that cannot be read stays as it is
    for hopeless in ("```mindmap\n그냥 글입니다\n```", "```mindmap\n- 하나뿐\n```", "```mindmap\n{ 깨진\n```"):
        assert fixed(hopeless)[0] == hopeless
    assert fixed("```python\nprint(1)\n```") == ("```python\nprint(1)\n```", 0) and fixed("글만") == ("글만", 0) and fixed(None) == (None, 0)
    # a text with two of them
    out, n = fixed(MERMAID + "\n\n" + OUTLINE + "\n\n```markmap\n- 가\n  - 나\n```")
    assert n == 2 and out.count("```mindmap") == 3


def test_check_fences_names_the_ones_that_hold_no_map():
    text = OUTLINE + "\n\n```mindmap\n그냥 글\n```\n\n```mindmap\n- 하나뿐\n```\n"
    assert m.check_fences(text) == [{"n": 1, "why": "읽을 수 있는 항목이 없습니다."}, {"n": 2, "why": "읽을 수 있는 항목이 없습니다."}]
    assert m.check_fences(OUTLINE) == [] and m.check_fences("") == []


def test_the_answer_hook():
    found = NS(text="먼저 정리했습니다.\n\n" + MERMAID + "\n")
    out = m.answer_hook(None, None, NS(question="이 내용을 마인드맵으로 보여줘"), found)
    assert out == {"mindmap_check": {"fixed": 1, "failed": []}} and "```mindmap" in found.text and "mermaid" not in found.text
    found = NS(text="```mindmap\n그냥\n```")
    assert m.answer_hook(None, None, NS(question="x"), found) == {"mindmap_check": {"fixed": 0, "failed": [
        {"n": 0, "why": "읽을 수 있는 항목이 없습니다."}]}} and found.text == "```mindmap\n그냥\n```"
    assert m.answer_hook(None, None, NS(question="x"), NS(text=OUTLINE)) == {}
    assert m.answer_hook(None, None, NS(question="x"), NS(text="코드 없음")) == {}
    assert m.answer_hook(None, None, NS(question="x"), NS(text=None)) == {}


def test_it_runs_before_the_visuals_hook_in_the_app(tmp_path):
    app = web.create_app(tmp_path, 8765, "token")
    ctx = app.state.ctx
    hooks = ctx.answer_hooks
    assert hooks.index(m.answer_hook) < hooks.index(visuals.answer_hook) and hooks.index(m.answer_hook) <= 1
    assert m.extra_hook in ctx.extra_hooks and m.extra_hook in ctx.plain_hooks
    assert [h for h in ctx.extra_hooks if h.__name__ == "ask_hook"] and not [h for h in ctx.plain_hooks if h.__name__ == "ask_hook"]
    assert plainchat.plain_safe(m.answer_hook) and plainchat.plain_safe(m.extra_hook)
    found = NS(text=MERMAID)
    result = {}
    for hook in (m.answer_hook, visuals.answer_hook):   # as `run_ask` runs them
        result.update(hook(None, None, NS(question="마인드맵으로"), found))
    assert "mindmap_check" in result and "visual_check" not in result and found.text.startswith("```mindmap")
    for hook in (visuals.answer_hook,):   # without the first, the Mermaid mindmap is reported as a drawing that failed
        assert visuals.answer_hook(None, None, NS(question="x"), NS(text=MERMAID))["visual_check"]["failed"]
