"""Presentation editing is local. Check the visible claims separately from the private speaker notes."""
import io
import json
import re

import pytest
from pptx import Presentation

from askdb import slides, writing_templates


TEXT = """# 고객 문의 응답 개선

## 핵심 메시지

먼저 요청하신 내용을 다음과 같이 정리해 보겠습니다. 11월 응답 시간은 18분에서 11분으로 줄었습니다. 주말 문의는 집계하지 않았습니다. 11월 응답 시간은 18분에서 11분으로 줄었습니다.

---

## 근거

시범 운영 기간을 중심으로 여러 가지 사항을 구체적으로 설명해 드리겠습니다. 평일 문의 420건을 비교했습니다. 재문의율은 8.4%에서 8.1%로 낮아졌습니다. 표본이 적어 품질 개선은 확정할 수 없습니다.

| 지표 | 10월 | 11월 |
|---|---:|---:|
| 재문의율 | 8.4% | 8.1% |

---

## 제안

아래와 같이 향후 진행할 사안들을 정리해 보았습니다. 전면 도입은 보류합니다. 운영팀은 12월 15일까지 주말 문의 100건을 추가 검증합니다. 전면 도입은 보류합니다.
"""
ENTRY = {"text": TEXT, "question": "길고 자세하게 보고할 수 있도록 슬라이드로 잘 정리해 줘",
         "writing_style": writing_templates.BUILTIN["slides"]}


def visible(deck):
    for page in deck["slides"]:
        yield page["title"]
        yield page.get("lead", "")
        for b in page["blocks"]:
            yield b.get("text", "")
            yield from (i["text"] for i in b.get("items", []))


def test_report_promotes_findings_preserves_caveats_and_avoids_a_second_summary():
    deck = slides.deck(ENTRY, "demo")
    pages = deck["slides"]
    assert [p["kind"] for p in pages] == ["title", "content", "table", "content"]
    assert pages[0]["title"] == "고객 문의 응답 개선"
    assert "18분에서 11분" in pages[1]["title"] and "보류" in pages[3]["title"]
    text = "\n".join(visible(deck))
    assert "정리해" not in text and "설명해" not in text and "…" not in text
    assert text.count("11분으로") == text.count("전면 도입은 보류") == 1
    for fact in ("420건", "8.4%에서 8.1%", "확정할 수 없습니다", "집계하지 않았습니다", "12월 15일", "100건"):
        assert fact in text
    assert "요청하신" in pages[1]["notes"] and "설명해" in pages[2]["notes"]
    ppt = Presentation(io.BytesIO(slides.to_pptx(deck, "demo")))
    assert len(ppt.slides) == 4 and any(s.has_table for s in ppt.slides[2].shapes)
    assert "12월 15일" in "\n".join(s.text for s in ppt.slides[3].shapes if s.has_text_frame)
    assert "설명해" in ppt.slides[2].notes_slide.notes_text_frame.text


@pytest.mark.parametrize("density", ["normal", "brief"])
def test_late_decision_not_truncated_to_the_first_paragraph_and_no_hidden_notes(density):
    text = "## 결론\n" + "여러 대안을 검토했습니다. " * 48 + "1차 검수는 미완료입니다. 출시는 보류합니다."
    opts = {"density": density, "notes": False, "cover": False}
    made = slides.deck({"text": text, "question": "검수"}, "test", options=opts)
    words = "\n".join(visible(made))
    assert "미완료" in words and "출시는 보류" in words and "…" not in words
    assert len(made["slides"]) == 1 and not any("notes" in s for s in made["slides"])
    assert all(len(b.get("items", [])) <= 3 for s in made["slides"] for b in s["blocks"])


def test_deck_repeats_neither_intro_nor_source_numbers_but_keeps_different_values():
    text = ("2026년 3월 오류율은 0.2%였습니다. 4월 오류율은 0.5%였습니다.\n\n"
            "## 결과\n- 4월 오류율은 0.5%였습니다. [1]\n- 5월 오류율은 0.05%였습니다.\n- 6월은 아직 집계 전입니다.")
    deck = slides.deck({"text": text}, "demo")
    shown = "\n".join(visible(deck))
    assert shown.count("4월 오류율") == 1 and "[1]" not in shown
    assert all(token in shown for token in ("0.2%", "0.5%", "0.05%", "아직 집계 전"))


def test_automatic_export_of_slide_fence_uses_its_pages_and_never_shows_its_source():
    source = "# 첫 응답 개선\n---\n## 결론\n" + "단계별로 점검했습니다. " * 40 + "출시는 보류합니다.\n---\n## 근거\n{{table}}"
    entry = {**ENTRY, "text": "```slides\n" + source + "\n```",
             "result": {"columns": ["주", "건수"], "rows": [["토요일", 3]]}}
    for block in ("auto", 0):
        made = slides.deck(entry, "demo", block)
        shown = "\n".join(visible(made))
        assert made["slides"][0]["title"] == "첫 응답 개선"
        assert "출시는 보류" in shown and shown.count("단계별") <= 1 and "```" not in shown
        assert sum(s["kind"] == "table" for s in made["slides"]) == 1


def test_composed_headings_do_not_repeat_the_label_or_introduce_a_topic_claim():
    text = ("# 운영 결정\n\n## 제안 — 주말 운영 보류\n\n- 운영팀이 12월 15일까지 다시 검증합니다.\n\n"
            "## 예외\n\n- 단, 긴급 요청은 처리합니다.")
    made = slides.deck({**ENTRY, "text": text}, "test")
    page = made["slides"][1]
    assert (page["title"], page["topic"]) == ("주말 운영 보류", "제안")
    assert "단, 긴급 요청은 처리합니다." in "\n".join(visible(made))


def test_an_english_number_a_decimal_and_a_condition_are_never_merged_or_clipped():
    text = ("## Results\n\nDr. Kim measured 1.2 MW. Dr. Kim measured 1.2 mW. "
            "Only the weekday sample was tested.\n\n## 제안\n\n"
            "주말의 결과가 같을 경우에만 도입합니다. 결과가 다르면 도입하지 않습니다.")
    shown = "\n".join(visible(slides.deck({"text": text}, "demo")))
    assert "1.2 MW" in shown and "1.2 mW" in shown and "Only the weekday" in shown
    assert "경우에만 도입" in shown and "도입하지 않습니다" in shown
    assert "…" not in shown and "Dr. Kim" in shown


def test_automatic_slides_in_a_short_intro_use_the_fence_and_only_the_best_three_points():
    text = ("발표 자료를 준비했습니다.\n\n```slides\n# 작업 계획\n---\n# 제안\n- 우선 검토\n- 이번 주 공유\n"
            "- 일정 협의\n- 처리 시간 22% 감소\n- 시범 운영으로 범위 제한\n- 확대 보류\n```")
    for block in ("auto", 0):
        deck = slides.deck({"text": text}, "demo", block)
        visible_text = "\n".join(visible(deck))
        assert "확대 보류" in visible_text and "처리 시간 22%" in visible_text
        assert "범위 제한" in visible_text and "일정 협의" not in visible_text
        assert "일정 협의" in deck["slides"][-1]["notes"]
        full = slides.deck({"text": text}, "demo", block, {"density": "detailed"})
        assert "일정 협의" in "\n".join(visible(full))


def test_a_chart_does_not_overwrite_the_only_selected_conclusion():
    chart = {"type": "bar", "title": "월별 문의량", "x": ["3월", "4월"], "series": [{"name": "문의", "values": [8, 4]}]}
    text = '## 근거\n\n문의량이 절반으로 줄었습니다.\n\n```chart\n' + json.dumps(chart, ensure_ascii=False) + '\n```'
    deck = slides.deck({"text": text}, "demo")
    assert "절반" in "\n".join(visible(deck))
    assert any(s["kind"] == "chart" for s in deck["slides"])


def test_keep_short_statuses_in_separate_topics_and_ordered_steps_intact():
    text = ("## 영업팀\n\n- 검토 완료\n\n## 운영팀\n\n- 검토 완료\n\n## 순서\n\n"
            "1. 백업합니다.\n2. 종료합니다.\n3. 교체합니다.\n4. 시작합니다.\n5. 점검합니다.")
    deck = slides.deck({"text": text}, "demo")
    shown = "\n".join(visible(deck))
    assert "영업팀" in shown and "운영팀" in shown
    assert [int(v) for v in re.findall(r"^(\d)\.", shown, re.M)] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("markup", ["## 판정", "# 판정"])
def test_switching_off_the_cover_does_not_hide_the_only_conclusion(markup):
    source = markup + "\n상담원 추가 배치는 보류합니다."
    for use in ("auto", 0):
        deck = slides.deck({"text": f"```slides\n{source}\n```"}, "demo", use, {"cover": False})
        assert len(deck["slides"]) == 1
        assert "보류" in "\n".join(visible(deck))
        assert deck["slides"][0]["kind"] == "content"


def test_detailed_breaks_long_text_on_sentence_boundaries_and_keeps_the_last_condition():
    text = " ".join(f"{n}팀이 고객사별 처리 시간을 검토했습니다." for n in range(1, 50))
    for body in ("## 현황\n" + text, "```slides\n## 현황\n" + text + "\n```"):
        made = slides.deck({"text": body}, "demo", options={"density": "detailed", "cover": False})
        pieces = [b["text"] for slide in made["slides"] for b in slide["blocks"] if b["type"] == "para"]
        assert " ".join(pieces) == text and all(p.endswith(".") for p in pieces)
        assert all(sum(slides.text_height(b) for b in p["blocks"]) <= slides.slide_theme.BODY_H
                   for p in made["slides"] if p["kind"] == "content")


def test_keep_primary_heading_scope_and_parents_for_team_results():
    text = ("### 주말\n- 서울\n  - 처리 시간 20분\n- 제주\n  - 처리 시간 13분\n\n"
            "### 평일\n- 경기\n  - 처리 시간 19분\n- 인천\n  - 처리 시간 14분")
    pages = slides.deck({"text": text}, "demo", options={"cover": False})["slides"]
    assert [p["title"] for p in pages] == ["주말", "평일"]
    for p, values in zip(pages, [("서울", "20분", "제주", "13분"), ("경기", "19분", "인천", "14분")]):
        text = " ".join(visible({"slides": [p]}))
        assert all(value in text for value in values)


def test_do_not_promote_a_long_headingless_paragraph_as_a_clipped_title():
    body = ("요청하신 내용을 설명해 드리겠습니다. " * 10 + "미승인 건은 3건입니다. 출시는 연기합니다.")
    made = slides.from_block(body, {})
    words = "\n".join(visible(made))
    assert "출시는 연기" in words and "3건" in words and "…" not in words and "요청하신" not in words


def test_present_measured_changes_and_assignments_as_native_editable_text():
    deck = slides.deck(ENTRY, "demo")
    _, number, exhibit, action = deck["slides"]
    assert number["topic"] == "11월 응답 시간" and number["comparison"] == ["18분", "11분"]
    assert exhibit["headline"] == "재문의율 8.4% → 8.1%"
    assert action["headline"] == "전면 도입 보류"
    assert action["action"] == {"담당": "운영팀", "기한": "12월 15일까지", "할 일": "주말 문의 100건을 추가 검증"}
    assert "검증합니다." in action["notes"]
    for template in ("light", "dark"):
        from askdb import pptx_check
        data = slides.to_pptx(deck, "demo", options={"template": template})
        assert not pptx_check.validate_package(data)
        assert not pptx_check.check_geometry(data)
        ppt = Presentation(io.BytesIO(data))
        content = ["\n".join(s.text for s in p.shapes if s.has_text_frame) for p in ppt.slides]
        assert "18분 → 11분" in content[1] and "집계하지 않았습니다" in content[1]
        assert "재문의율 8.4% → 8.1%" in content[2]
        assert all(value in content[3] for value in ("담당", "운영팀", "12월 15일까지", "주말 문의 100건을 추가 검증"))
        assert "검증합니다." not in content[3]


@pytest.mark.parametrize("statement", [
    "주말을 제외한 응답 시간이 18분에서 11분으로 줄었습니다.",
    "시범 운영 예상 시간은 18분에서 11분으로 줄었습니다.",
    "예상치와 달리 응답 시간은 18분에서 11분으로 줄지 않았습니다.",
    "처리 시간은 2시간에서 30분으로 줄었습니다.",
    "응답 시간은 18분에서 11분으로 줄어들 수 있습니다.",
    "전체 도입은 보류하지 않습니다.",
    "일부 지역에 한해 승인을 보류합니다.",
])
def test_no_visual_rewording_of_negation_projections_different_units_or_limited_scope(statement):
    made = slides.deck({"text": "## 결론\n" + statement + " 세부 조건은 부록을 참조하세요."}, "demo")
    assert all("headline" not in p and "comparison" not in p and "action" not in p for p in made["slides"])
    assert statement.rstrip(".") in "\n".join(visible(made))


TASKS = [
    ("물류팀", "5월 12일까지", "지연 원인 24건을 분석"),
    ("기획팀", "5월 13일까지", "개선안을 작성"),
    ("운영팀", "다음 주 금요일까지", "시범 운영 결과를 검토"),
    ("지원팀", "다다음 주까지", "새 가이드를 공유"),
    ("정산팀", "2027년 1월 6일까지", "환불 내역을 확인"),
]


@pytest.mark.parametrize("density,limit", [("brief", 2), ("normal", 3)])
@pytest.mark.parametrize("count", [2, 4, 5])
def test_assignments_keep_all_owners_dates_and_tasks_in_editable_rows(density, limit, count):
    items = TASKS[:count]
    text = "## 실행 항목\n" + "\n".join(f"- **{a}**은 {b} {c}합니다." for a, b, c in items)
    opts = {"density": density, "cover": False, "notes": True}
    made = slides.deck({"text": text}, "demo", options=opts)
    pages = made["slides"]
    assert len(pages) == (count + limit - 1) // limit
    assert all(p["kind"] == "table" and p["title"].startswith("실행 항목") for p in pages)
    assert all(1 <= len(p["blocks"][0]["rows"]) <= limit for p in pages)
    ppt = Presentation(io.BytesIO(slides.to_pptx(made, "demo", options=opts)))
    rows = []
    widths = set()
    for slide in ppt.slides:
        table, = (shape.table for shape in slide.shapes if shape.has_table)
        widths.add(tuple(col.width for col in table.columns))
        assert [c.text for c in table.rows[0].cells] == ["담당", "기한", "할 일"]
        for i in range(1, len(table.rows)):
            cells = tuple(cell.text.replace("\n", "") for cell in table.rows[i].cells)
            rows.append(cells)
            assert f"{cells[0]}은 {cells[1]} {cells[2]}합니다." in slide.notes_slide.notes_text_frame.text
    assert rows == items
    assert len(widths) == 1


def test_assignment_sentences_together_with_a_decision_and_no_notes():
    body = ("## 다음 단계\n\n전면 적용은 보류합니다. 물류팀은 5월 12일까지 지연 원인 24건을 분석합니다. "
            "기획팀은 5월 13일까지 개선안을 작성합니다.")
    opts = {"cover": False, "notes": False}
    page, = slides.deck({"text": body}, "demo", options=opts)["slides"]
    assert "보류" in page.get("lead", "") + page["title"]
    assert "notes" not in page and "action" not in page
    assert page["blocks"][0]["rows"] == [list(x) for x in TASKS[:2]]


def test_ambiguous_deadlines_stay_in_order_without_making_one_person_the_title():
    lines = ["운영팀은 5월 12일까지 자료를 검토합니다.", "단, 합의한 경우에만 금요일까지 2차 검토합니다.",
             "현장 검증 기한은 미정입니다.", "지원팀은 다음 주까지 지침을 작성합니다."]
    body = "## 후속 조치\n" + "\n".join("- " + line for line in lines)
    made = slides.deck({"text": body}, "demo", options={"cover": False, "density": "brief"})
    assert all(p["title"].startswith("후속 조치") and "action" not in p for p in made["slides"])
    assert [line for line in visible(made) if line in lines] == lines


def test_an_action_beneath_a_single_qualification_stays_conditional():
    body = ("## 다음 단계\n\n승인이 없는 경우에는 일정을 진행하지 않습니다.\n\n"
            "- 운영팀은 이번 주까지 마감 내역을 검토합니다.\n- 총무팀은 다음 주까지 계획을 작성합니다.")
    page, = slides.deck({"text": body}, "demo", options={"cover": False})["slides"]
    assert "승인이 없는 경우에는 일정을 진행하지 않습니다." in page["lead"]
    assert page["blocks"][0]["rows"][1] == ["총무팀", "다음 주까지", "계획을 작성"]


def test_dates_in_retrospective_prose_are_not_assignments():
    body = ("## 결과\n\n지금까지 여러 차례 경과를 설명해 드리겠습니다. "
            "현재까지 비교를 진행했습니다. 자료를 다시 살펴보겠습니다. "
            "12월까지 반품률은 3%에서 2%로 낮아졌습니다. 주말 자료는 제외했습니다.")
    made = slides.deck({"text": body}, "demo", options={"cover": False, "density": "brief"})
    assert len(made["slides"]) == 1
    assert "설명해" not in "".join(visible(made))
    assert "주말" in "".join(visible(made))


def test_a_leading_condition_is_repeated_when_the_assignments_continue():
    body = ("## 실행 항목\n\n승인이 난 경우에만 진행합니다.\n\n"
            + "\n".join(f"- {a}은 {b} {c}합니다." for a, b, c in TASKS))
    made = slides.deck({"text": body}, "demo", options={"cover": False, "density": "brief"})
    assert len(made["slides"]) == 3
    assert all(s["lead"] == "승인이 난 경우에만 진행합니다." for s in made["slides"])


def _same_rows_entry():
    return {"question": "접수 현황", "text": "## 처리 현황\n\n| 구분 | 수량 |\n|---|---:|\n| 완료 | **4** |\n| 보류 | 2 |",
            "result": {"columns": ["구분", "수량"], "rows": [["완료", 4], ["보류", 2]]}}


@pytest.mark.parametrize("density", ["brief", "normal", "detailed"])
def test_a_matching_result_table_is_shown_once_in_its_section(density):
    entry = _same_rows_entry()
    unchanged = json.dumps(entry)
    opts = {"cover": False, "density": density}
    deck = slides.deck(entry, "demo", options=opts)
    page, = deck["slides"]
    assert page["title"] == "처리 현황" and page["blocks"][0]["columns"] == ["구분", "수량"]
    slide, = Presentation(io.BytesIO(slides.to_pptx(deck, "demo", options=opts))).slides
    table, = [shape.table for shape in slide.shapes if shape.has_table]
    assert [[c.text for c in r.cells] for r in table.rows] == [["구분", "수량"], ["완료", "4"], ["보류", "2"]]
    assert json.dumps(entry) == unchanged


@pytest.mark.parametrize("change", ["truncated", "one_more", "changed_last", "order", "heading", "unit", "sign", "id"])
def test_do_not_hide_other_results_even_with_matching_leading_rows(change):
    entry = _same_rows_entry()
    entry["text"] += "".join(f"\n| 확인 | {i} |" for i in range(24))
    result = entry["result"]
    rows = result["rows"]
    rows.extend([["확인", i] for i in range(24)])
    if change == "truncated":
        result["truncated"] = True
    elif change == "one_more":
        rows.append(["추가", 1])
    elif change == "changed_last":
        rows[-1][1] = 150
    elif change == "order":
        rows.reverse()
    elif change == "heading":
        result["columns"][1] = "개수"
    else:
        rows[-1][1] = {"unit": "23%", "sign": "-23", "id": "023"}[change]
    deck = slides.deck(entry, "demo", options={"cover": False})
    assert any(page["title"].startswith("조회 결과") for page in deck["slides"])
