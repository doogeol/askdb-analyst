"""The same answer must be designed for its reader, without changing the stored evidence."""
import io
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from askdb import report_layout, writing_styles as styles, writing_templates as forms

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
BODY = """# 응답 개선

## 결론

**시범팀**의 첫 응답 시간이 7분 단축됐습니다.
주말은 제외했습니다. [S3]

## 핵심 지표

| 지표 | 결과 |
|---|---:|
| 시간 | 11분 |
| 재문의율 | **8.1%** |

## 위험

- 추가 검증
  - `weekend` 확인
- 표본 부족

## 결정 필요 사항

> 도입은 보류합니다.

1. 근거 확인
2. 재검토

```text
**여기는 코드**
## 제목 아님
```
"""


def output(key, fmt="html", text=BODY):
    model = styles.BUILTIN[key]
    return report_layout.export(text, model["numbered"], fmt, model=model)


def document(package):
    with ZipFile(io.BytesIO(package)) as f:
        assert f.testzip() is None
        for name in f.namelist():
            assert b'TargetMode="External"' not in f.read(name)
            ET.fromstring(f.read(name))
        return ET.fromstring(f.read("word/document.xml"))


@pytest.mark.parametrize("key", list(styles.BUILTIN))
def test_every_template_has_a_section_plan_and_safe_export(key):
    model = styles.BUILTIN[key]
    parts = forms.parts(model)
    assert list(parts) == model["sections"]
    if key == "general":
        assert styles.instruction(model) == ""
        return
    prompt = styles.instruction(model)
    assert "빈 줄" in prompt and "문단" in prompt
    assert all(item["tip"] in prompt and item["role"] for item in parts.values())
    made = "# 업무 개선\n\n" + "\n\n".join(f"## {name}\n\n실제 내용 {i}." for i, name in enumerate(parts))
    page = output(key, text=made).decode()
    assert f'data-writing="{key}"' in page
    assert "<title>업무 개선</title>" in page and "실제 내용 0" in page
    xml = document(output(key, "docx", made))
    assert xml.find(f".//{W}sectPr/{W}pgSz") is not None
    assert len(xml.findall(f".//{W}outlineLvl")) >= len(parts)
    assert "실제 내용 0" in "".join(xml.itertext())


def test_executive_is_compact_screen_and_paper_and_not_a_toc():
    web = output("executive").decode()
    assert "<nav" not in web and "표 목차" not in web and 'data-part="decision"' in web
    assert "<strong>시범팀</strong>" in web and "<strong>8.1%</strong>" in web
    assert all(k in web for k in ("<ol>", "<ul>", "<blockquote>", "<code>weekend</code>", "주말은 제외했습니다. [3]"))
    assert "**여기는 코드**" in web and "## 제목 아님" in web
    assert "목차" not in output("executive", "md").decode()
    word = document(output("executive", "docx"))
    visible = "".join(word.itertext())
    assert "목차" not in visible and "**8.1%**" not in visible and "**여기는 코드**" in visible
    assert len(word.findall(f".//{W}numPr")) == 5 and word.find(f".//{W}tbl") is not None
    assert any("시범팀" in "".join(r.itertext()) and r.find(f".//{W}b") is not None for r in word.iter(W+"r"))
    assert any("단축됐습니다." in "".join(p.itertext()) and "주말은" in "".join(p.itertext()) for p in word.iter(W+"p"))


def test_copy_retains_presentation_only_and_imported_data_cannot_inject_layout():
    candidate = {**styles.BUILTIN["meeting"], "name": "회의 후속", "sections": ["결정", "담당"]}
    clone = styles.template(candidate, "custom-0123456789abcdef")
    assert forms.layout(clone) == "meeting"
    assert "담당" in styles.instruction(clone) and "## 안건" not in styles.instruction(clone)
    bogus = styles.template({**clone, "layout": "x;background:url(evil)"}, clone["id"])
    html = report_layout.export("# <script>\n\n## 결정\n\n<script>alert()</script>", False, "html", model=bogus).decode()
    assert "evil" not in html and "<script>" not in html and "&lt;script&gt;" in html


def test_no_false_match_from_subheading_empty_sections_and_overlong_slides():
    selected = styles.BUILTIN["slides"]
    assert "빠진 절 근거" in styles.check(selected, "## 핵심 메시지\n\n### 근거\n\n자료\n\n## 제안\n\n대기")
    assert "내용 없는 절" in styles.check(selected, "## 핵심 메시지\n\n## 근거\n\n기록\n\n## 제안\n\n대기")
    assert "줄이기" in styles.check(selected, "## 핵심 메시지\n\n" + "보고를 합니다. " * 40 +
                                  "\n\n## 근거\n\n자료\n\n## 제안\n\n제안")
    assert "##" not in styles.instruction(selected, edit=True)


def test_long_reports_keep_all_anchors_and_do_not_mix_titles_into_the_header():
    source = BODY + "\n\n# 두 번째 제목\n\n계속"
    web = output("technical", text=source).decode()
    assert web.index("주말은 제외") < web.index("두 번째 제목")
    assert set(re.findall('href="#(r[0-9a-f]+)"', web)) == set(re.findall('id="(r[0-9a-f]+)"', web))
    assert "표 목차" in web and "<nav" in output("wiki").decode()
    xml = document(output("technical", "docx", source))
    assert xml.find(f".//{W}tblHeader") is not None and xml.find(f".//{W}cantSplit") is not None
    assert xml.find(f".//{W}keepNext") is not None
    assert set(b.get(W+"name") for b in xml.iter(W+"bookmarkStart")) == set(h.get(W+"anchor") for h in xml.iter(W+"hyperlink"))


def test_only_recognized_standalone_labels_become_headings_without_changing_the_saved_answer():
    model = styles.BUILTIN["meeting"]
    original = ("# 회의\n\n**안건**\n\n금요일 배포\n\n**논의:**\n\n여러 일정 검토\n\n"
                "결정:\n\n보류\n\n**실행 항목**\n\n- 재검증\n\n**그 밖의 일**\n\n"
                "```text\n**결정**\n```\n\n| 할 일 | 담당 |\n|---|---|\n| 재검증 | 미정 |")
    annotated = styles.annotated(model, original)
    assert "style_notice" not in annotated and len(annotated["writing_headings"]) == 4
    assert "text" not in annotated
    web = output("meeting", text=original).decode()
    assert '<section data-part="decision"><h2' in web
    assert "<strong>그 밖의 일</strong>" in web and "<pre>**결정**</pre>" in web
    marked = output("meeting", "md", original).decode()
    assert "## 결정" in marked and "```text\n**결정**\n```" in marked
    assert "**안건**" in original
    assert "writing_headings" not in styles.annotated(model, "**안건**\n예시 하나만 있을 때")


def test_readable_paragraphs_do_not_break_inline_markers_or_fragments():
    prose = "시범팀의 문의 내용을 분류하고 각 항목의 작업 시간을 두 달에 걸쳐 비교했습니다. " * 6
    web = output("business", text="## 현황\n\n"+prose).decode()
    assert web.count("시범팀의") == 6
    assert web.count("비교했습니다.</p>") >= 3
    bold = output("business", text="## 현황\n\n**"+prose.strip()+"**").decode()
    assert bold.count("<strong>시범팀의") == 1
    assert "<p>**" not in bold


def test_word_breaks_wide_tables_into_readable_groups_without_dropping_values():
    text = "## 결과\n\n" + "\n".join("| " + " | ".join(items) + " |" for items in [
        ["항목", *(f"기준{n}" for n in range(14))], ["---"]*15, ["검사", *(f"측정값{n:02d}개" for n in range(14))]])
    doc = document(output("data", "docx", text))
    tables = list(doc.iter(W+"tbl"))
    assert len(tables) > 1
    for t in tables:
        assert len(list(t.iter(W+"gridCol"))) <= 7
        assert "항목" in "".join(t.itertext()) and "검사" in "".join(t.itertext())
    for n in range(14):
        assert "".join(doc.itertext()).count(f"측정값{n:02d}개") == 1


def test_data_document_includes_the_visible_query_once_in_the_results_section_without_sensitive_values():
    from askdb import web_writing
    result = {"columns": ["팀", "시간", "password"], "rows": [["가 | 나", 11, "never-include-me"], ["시범", 12, "never-include-me"]]}
    text = "# 응대 시간\n\n## 질문\n\n몇 분인가요?\n\n## 결과\n\n시범팀을 조사했습니다.\n\n## 해석\n\n검토 중입니다."
    entry = dict(writing_style=styles.BUILTIN["data"], text=text, report_layout={"enabled": True}, result=result)
    page = web_writing.document_of(entry, "html").decode()
    assert page.count("<table>") == 1 and "가 | 나" in page and "never-include-me" not in page
    assert page.index("시범팀을 조사했습니다.") < page.index("<table>") < page.index("검토 중입니다.")
    assert "시범" in "".join(document(web_writing.document_of(entry, "docx")).itertext())
    assert text == entry["text"] and "never-include-me" in str(result)
    assert "가 | 나" not in web_writing.document_of({**entry, "text": BODY}, "html").decode()
    assert "가 | 나" not in web_writing.document_of({**entry, "edited_at": "2026-12-22"}, "html").decode()


def test_executive_document_labels_a_limited_excerpt_and_never_interprets_markup_from_cells():
    from askdb import web_writing
    entry = {"writing_style": styles.BUILTIN["executive"], "text": "# 경영 보고\n\n## 핵심 지표\n\n지난 주 실적입니다.",
             "result": {"columns": ["지표", "값"], "rows": [["**점검**", i] for i in range(10)]}}
    page = web_writing.document_of(entry, "html").decode()
    assert "앞 5행" in page and "<strong>점검</strong>" not in page and "점검" in page



@pytest.mark.parametrize("prefix", ["- ", "> "])
def test_quote_and_list_with_a_pipe_do_not_create_a_broken_word_table(prefix):
    text = prefix + "업무 | 기간\n---|---\n작성|3일"
    assert "업무" in "".join(document(output("business", "docx", text)).itertext())
    assert "업무" in output("business", "html", text).decode()


def test_saved_query_fills_the_correct_section_without_a_false_table_warning():
    style = forms.BUILTIN["business"]
    text = "## 핵심 결론\n\n보류\n\n## 현황\n\n## 향후 계획\n\n추가 확인"
    result = {"columns": ["요일", "건"], "rows": [["월", 2]]}
    assert "표 확인 필요" in styles.check(style, text)
    assert not styles.check(style, text, result)
    assert "표 확인 필요" in styles.check(style, text.replace("현황", "메모"), result)


def test_word_keeps_short_korean_headers_readable_beside_long_descriptions():
    rows = [["담당부서", "기한", *(f"절차{n}" for n in range(5))], ["---"]*7,
            ["운영지원", "내일", *["처리 이력과 최종 승인 결과를 별도로 확인합니다."]*5]]
    text = "## 결과\n\n" + "\n".join("| " + " | ".join(row) + " |" for row in rows)
    table, = document(output("data", "docx", text)).iter(W+"tbl")
    widths = [int(c.get(W+"w")) for c in table.iter(W+"gridCol")]
    assert min(widths) >= 960
    assert sum(widths) == int(next(table.iter(W+"tblW")).get(W+"w"))
    for row in table.iter(W+"tr"):
        assert [int(c.get(W+"w")) for c in row.iter(W+"tcW")] == widths


def test_word_last_pair_from_a_wide_table_keeps_its_original_column_headers():
    rows = [["부서", *(f"지표{n}" for n in range(1, 8))], ["---"]*8,
            ["운영", *["4건"]*7], ["지원", *["3건"]*7]]
    text = "## 핵심 지표\n\n" + "\n".join("| " + " | ".join(row) + " |" for row in rows)
    _, last = document(output("executive", "docx", text)).iter(W+"tbl")
    assert [["".join(c.itertext()) for c in r.iter(W+"tc")] for r in last.iter(W+"tr")] == [
        ["부서", "지표7"], ["운영", "4건"], ["지원", "3건"]]
