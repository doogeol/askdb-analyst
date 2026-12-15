"""A diagram asked for in a conversation is drawn, not typed out in characters."""
from pathlib import Path

import pytest

from askdb import diagram

STATIC = Path(diagram.__file__).parent / "static"


@pytest.mark.parametrize("question", ["환불 절차 순서도 그려줘", "flow 로 설명해줘", "시퀀스 다이어그램", "Flowchart please"])
def test_a_question_for_a_diagram_carries_the_rule(question):
    notes, _, _ = diagram.extra_hook(None, None, None, {"question": question})
    assert notes == [diagram.RULE]


@pytest.mark.parametrize("question", ["월별 매출 알려줘", "", "환불은 며칠 안에 해야 해?"])
def test_an_ordinary_question_is_sent_as_before(question):
    assert diagram.extra_hook(None, None, None, {"question": question})[0] == []


def test_the_example_in_the_rule_is_one_askdb_can_draw():
    source = diagram.RULE.split("```mermaid\n")[1].split("```")[0]
    assert "<svg" in diagram.render(source, "light").svg


def test_an_answer_draws_its_mermaid_block():
    text = (STATIC / "ask.js").read_text(encoding="utf-8")
    assert "diagram: (code) => diagramNode(app, code)," in text


@pytest.mark.parametrize("line", ["A{{육각}} --> B", "A>깃발] --> B", "A & B --> C", "C --> D & E", "A --x B", "A --o B",
                                  "A <--> B", "A --x|실패| B"])
def test_forms_a_model_writes_are_drawn(line):
    assert "<svg" in diagram.render("flowchart TD\n  " + line, "light").svg


def test_names_joined_by_an_ampersand_each_get_the_arrow():
    _, edges, _ = diagram.read_flow([(2, "A & B --> C & D")])
    assert [(e.a, e.b) for e in edges] == [("A", "C"), ("A", "D"), ("B", "C"), ("B", "D")]
