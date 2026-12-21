"""The notes of 자동 시각화 (askdb/visual_hints.py, design B.6): the rules, exactly six drawable examples, the size
budget, every level and mode, the old VISUAL_RULE* constants untouched, and the hook registered for 일반 대화 too."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from askdb import backends, chart, chats, diagram_svg, plainchat, visual_hints, visual_plan, visuals, web
from askdb.config import Project

RULE = "수치 결과에는 반드시 차트를, 절차에는 반드시 흐름도를 함께 낸다."
MODES = ("data", "plain", "fast")


def test_each_level_and_mode_has_its_note():
    for mode in MODES:
        assert visuals.note_for("off", mode) is None
        for level in ("less", "auto", "always"):
            assert visuals.note_for(level, mode), (level, mode)
    assert visuals.note_for("always", "fast") == visuals.VISUAL_FAST          # 빠른 답: tables and one picture, as before
    assert visual_hints.note("off") is None and visual_hints.note("always", "fast") is None


def test_the_old_constants_are_unchanged_and_always_is_the_old_body_with_a_tail():
    golden = Path(__file__).parent / "golden" / "notes"
    for name, text in {"visual-rule": visuals.VISUAL_RULE, "visual-rule-plain": visuals.VISUAL_RULE_PLAIN,
                       "visual-fast": visuals.VISUAL_FAST, "visual-auto": visuals.VISUAL_AUTO}.items():
        assert text == (golden / f"{name}.txt").read_text(encoding="utf-8")
    assert visuals.note_for("always").startswith(visuals.VISUAL_RULE + "\n") and visuals.note_for("always").endswith(visual_hints.TAIL)
    assert visuals.note_for("always", "plain").startswith(visuals.VISUAL_RULE_PLAIN + "\n")
    assert RULE in visual_hints.TAIL


@pytest.mark.parametrize("mode", ["data", "plain"])
def test_auto_has_the_rules_and_exactly_six_examples_within_the_budget(mode):
    note = visuals.note_for("auto", mode)
    assert note.startswith("[시각화: 자동]") and RULE in note
    assert len(note) <= visual_hints.MAX_AUTO <= 1400
    assert len(re.findall(r"^예\d\)", note, re.MULTILINE)) == 6
    assert "한 줄 이유" in note and "선 문자로 그리지 않는다" in note and ("결과에 있는" in note or "표에 있는" in note) and "한 문장 답" in note
    assert "회사" not in note
    assert all(len(block.splitlines()) <= 6 for block in re.split(r"(?m)^(?=예\d\))", note)[1:])   # each example is compact


def test_the_data_rules_name_report_chart_and_the_plain_rules_do_not():
    assert "report.chart" in visuals.note_for("auto") and "Markdown 표" in visuals.note_for("auto")
    plain = visuals.note_for("auto", "plain")
    assert "report" not in plain and "| 월 | 매출 |" in plain                 # example 1 is a table: no report tool
    assert '"chart"' in visuals.note_for("auto") and '"chart"' not in plain


def test_less_asks_for_one_figure_and_has_examples_one_and_two():
    note = visuals.note_for("less")
    assert note.startswith("[시각화: 적게]") and "가장 중요한 그림 하나만" in note
    assert re.findall(r"^예\d\)", note, re.MULTILINE) == ["예1)", "예2)"]


@pytest.mark.parametrize("level, mode", [("auto", "data"), ("auto", "plain"), ("less", "data"), ("less", "plain")])
def test_every_example_is_drawn_and_the_chart_example_fits(level, mode):
    note = visuals.note_for(level, mode)
    fences = list(visuals.FENCE.finditer(note))
    assert fences
    for found in fences:
        assert "<svg" in diagram_svg.render(found["lang"], found["body"].rstrip("\n")).svg, found["body"]
    chart_example = re.search(r'"chart": (\{.*\})', note)
    if mode == "data":
        spec = chart.chart_spec({"columns": ["월", "매출"], "rows": [["1월", 10], ["2월", 12]], "truncated": False},
                                json.loads(chart_example[1]))
        assert spec["type"] == "line"
    else:
        text = note[note.index("| 월"):].split("예2)")[0]
        plan = visual_plan.plan(text, None, None, "", "always", {})
        assert [f["type"] for f in plan["figures"]] == ["line"]                    # the table example is itself drawn by the app


def test_the_examples_are_readable_by_the_planner_too():
    note = visuals.note_for("auto")
    plan = visual_plan.plan(note, None, None, "", "auto", {})
    for figure in plan["figures"]:
        assert figure["source"]["from"] in ("text", "list", "fence", "md_table")


def test_the_visual_hook_is_registered_for_plain_chat_and_marked_plain_safe():
    source = Path(web.__file__).read_text(encoding="utf-8")
    assert "plain_hooks: list = [diagram.extra_hook, wave_svg.extra_hook, htmlapp.extra_hook, visuals.extra_hook]" in source
    assert "plainchat.mark(*plain_hooks" in source                                      # every plain hook is marked there


def test_the_levels_and_their_words():
    assert visuals.LEVELS == ("off", "less", "auto", "always") == chats.VISUAL_LEVELS
    assert visuals.WORDS == {"off": "끄기", "less": "적게", "auto": "자동", "always": "많이"}
    with pytest.raises(ValueError, match="off, less, auto, always"):
        visuals.check_level("sometimes")
    assert visuals.check_level("less") == "less" and visuals.level_of({"visuals": "less"}, {"visuals": "auto"}) == "less"
