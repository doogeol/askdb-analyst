"""askdb.md and askdb.slides: the fence rule, the Markdown subset, decks and the .pptx file."""
import io
import time
import zipfile

import pytest
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE
from pptx.oxml.ns import qn
from pptx.util import Inches

from askdb import md, slides
from askdb.agent import Answer
from askdb.chart import write_report
from askdb.config import Project

CHART = {"type": "bar", "title": "월 매출", "x": ["2026-10", "2026-11", "2026-12"],
         "series": [{"name": "매출", "values": [80000, None, 155000]}]}
RESULT = {"columns": ["월", "매출"], "rows": [["2026-10", 80000], ["2026-11", None], ["2026-12", 155000]],
          "truncated": False}


def entry(**over):
    return {"id": "e1", "question": "월별 매출은?", "at": "2026-12-11T09:30:00",
            "text": "## 요약\n11월 값이 **비어** 있습니다.\n\n- 10월 `80,000`\n- 12월 155,000\n  - 최대",
            "assumptions": ["부가세 포함"], "sql": "SELECT month, revenue\nFROM sales",
            "result": RESULT, "chart": CHART, **over}


def opened(deck, project_id="sample"):
    return Presentation(io.BytesIO(slides.to_pptx(deck, project_id)))


def texts(slide):
    return [s.text_frame.text for s in slide.shapes if s.has_text_frame and s.text_frame.text]


def charts(prs):
    return [s.chart for slide in prs.slides for s in slide.shapes if s.has_chart]


def tables(prs):
    return [s.table for slide in prs.slides for s in slide.shapes if s.has_table]


def blocks_of(deck, kind):
    return [b for s in deck["slides"] for b in s["blocks"] if b["type"] == kind]


# ---- md --------------------------------------------------------------------------------------

def test_fence_rule_vectors():
    assert md.fences("a\n````md\n```html\nx\n```\n````\n") == [("md", "```html\nx\n```", 1)]
    assert md.fences("~~~ sql\nselect 1\n```\n~~~") == [("sql", "select 1\n```", 0)]
    assert md.fences("```html\n<p>\n") == [("html", "<p>", 0)]  # unclosed runs to the end
    assert md.fences("    ```html\n    x\n    ```") == []
    assert md.fences("   ```python title\n   x\n     y\n```  ") == [("python", "x\n  y", 0)]
    # a closer needs the same character, at least as many, and nothing after it
    assert md.fences("````\n```\n~~~~\n```` x\n`````")[0][1] == "```\n~~~~\n```` x"
    assert md.fences("a ``` b\n> ```html\n``x``") == []
    assert md.fences("```c++\r\nx\r\n```\r\n") == [("c++", "x", 0)]


def test_html_fences_are_indexed_in_document_order():
    text = "```HTML\none\n```\n````slides\n```html\nnested\n```\n````\n- item\n\n```html\ntwo\n```"
    assert [body for lang, body, _ in md.fences(text) if lang == "html"] == ["one", "two"]
    assert [b["text"] for b in md.blocks(text) if b["type"] == "code" and b["lang"] == "html"] == ["one", "two"]


def test_blocks():
    found = md.blocks("""# 제목 #
##### 깊은
첫 줄
둘째 줄
- [ ] 할 일
- [x] 끝
  - 하위
      - 더 하위
1. 하나

| 이름 | 값 |
|:-----|---:|
| a\\|b | 1 |
| c |
---
> 인용
> - 항목
***""")
    assert [b["type"] for b in found] == ["heading", "heading", "paragraph", "list", "list", "table",
                                          "rule", "quote", "rule"]
    assert found[0] == {"type": "heading", "level": 1, "text": "제목"} and found[1]["level"] == 4
    assert found[2]["text"] == "첫 줄\n둘째 줄"
    assert [(i["text"], i["level"], i["checked"]) for i in found[3]["items"]] == [
        ("할 일", 0, False), ("끝", 0, True), ("하위", 1, None), ("더 하위", 2, None)]
    assert found[4]["ordered"] and found[4]["items"][0]["text"] == "하나"
    assert found[5]["align"] == ["left", "right"]
    assert found[5]["rows"] == [["a|b", "1"], ["c", ""]]
    assert [b["type"] for b in found[7]["blocks"]] == ["paragraph", "list"]


def test_inline():
    runs = md.inline("a **굵게 *기울임*** `x*y` [문서](https://e.com/a_(b)) snake_case_name ~~old~~")
    got = [(r["text"], r["bold"], r["italic"], r["code"], r["href"]) for r in runs]
    assert ("굵게 ", True, False, False, None) in got
    assert ("기울임", True, True, False, None) in got
    assert ("x*y", False, False, True, None) in got
    assert ("문서", False, False, False, "https://e.com/a_(b)") in got
    assert any("snake_case_name" in r["text"] for r in runs)
    assert [r["text"] for r in runs if r["strike"]] == ["old"]
    assert md.plain("**중요**합니다 2 * 3 * 4 \\*그대로\\*") == "중요합니다 2 * 3 * 4 *그대로*"
    assert md.plain("SELECT COUNT(*), SUM(*) FROM t") == "SELECT COUNT(*), SUM(*) FROM t"
    assert md.plain("**매출(원)**은 ~5% 늘고 ~3% 줄었습니다") == "매출(원)은 ~5% 늘고 ~3% 줄었습니다"
    assert [b["type"] for b in md.blocks("기준일은\n2026. 12월입니다")] == ["paragraph"]
    assert md.plain("![그림](https://e.com/x.png)") == "[이미지: 그림]"
    assert md.plain("[x](javascript:alert(1))") == "[x](javascript:alert(1))"
    assert [r["href"] for r in md.inline("보기: https://e.com/a). <mailto:a@b.kr>") if r["href"]] == [
        "https://e.com/a", "mailto:a@b.kr"]


def test_to_html_escapes_everything():
    out = md.to_html("<script>alert(1)</script> &amp;\n\n[a\"><b>](https://e.com/\"onmouseover=x)\n\n"
                     "| <i> |\n|---|\n| <img src=x> |\n\n```html\n<script>x</script>\n```\n\n"
                     "```slides\n# <b>\n```\n\n# <u>\n\n- <s>")
    assert "<script" not in out and "<img" not in out and "<b>" not in out and "<u>" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp;amp;" in out
    assert "href" not in out and "(https://e.com/&quot;onmouseover=x)" in out
    assert '<pre><code><span class="t-t">&lt;script&gt;</span>x<span class="t-t">&lt;/script&gt;</span></code></pre>' in out
    assert md.to_html("- a\n  - b\n- c") == "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul>"


@pytest.mark.parametrize("unit", ["`", "*", "_", "~", "[", "](", "![](", "<", "\\", "`` ` ", "*a ", " **a",
                                  "_a_", "[a](http://", "http://", "- ", "> ", "# ", "|", "a|\n",
                                  "- a\n\n", "\n", "```\n", "[x](", "---\n"])
def test_hostile_input_is_linear(unit):
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    md.fences(text)
    md.to_html(text)
    md.plain(text)
    slides.from_block(text, {})
    assert time.perf_counter() - started < 8


# ---- decks -----------------------------------------------------------------------------------

def test_deck_from_a_block():
    block = ("# 분기 보고\n매출 요약\n---\n## 핵심\n- **상승**\n  - 11월\n---\n## 그림\n{{chart}}\n---\n{{table}}\n"
             "---\n## 코드\n```diff\n---\n+x\n```")
    deck = slides.from_block(block, entry())
    first, points, chart, table, code = deck["slides"]
    assert deck["source"] == "block" and deck["title"] == "분기 보고"
    notes = first.pop("notes")
    assert notes.startswith("질문: 월별 매출은?") and "SELECT month" in notes and "부가세 포함" in notes
    assert first == {"title": "분기 보고", "kind": "title", "subtitle": "매출 요약", "blocks": []}
    assert points["blocks"] == [{"type": "bullets", "items": [{"text": "**상승**", "level": 0},
                                                            {"text": "11월", "level": 1}]}]
    assert chart["kind"] == "chart" and chart["blocks"] == [{"type": "chart", "spec": CHART, "note": ""}]
    assert table["kind"] == "table" and table["title"] == "표" and table["blocks"][0]["rows"] == RESULT["rows"]
    assert code["blocks"][0] == {"type": "code", "lang": "diff", "text": "---\n+x", "more": 0}


def test_missing_chart_and_table():
    deck = slides.from_block("## 없음\n{{chart}}\n{{table}}", entry(chart=None, result=None))
    assert [b["text"] for b in blocks_of(deck, "note")] == ["넣을 차트가 없습니다.", "넣을 표가 없습니다."]


def test_continuation_slides():
    deck = slides.from_block("## 목록\n" + "\n".join(f"- {i}" for i in range(17)), entry())
    assert [s["title"] for s in deck["slides"]] == ["목록", "목록 (계속)"]
    assert deck["slides"][0]["kind"] == "two_column"   # a long list of short items: two columns, not three slides
    counts = [len(s["blocks"][0]["items"]) for s in deck["slides"]]
    assert sum(counts) == 17 and counts[0] > slides.MAX_BULLETS

    wide = {"columns": [f"c{i}" for i in range(10)], "rows": [list(range(10))] * 30, "truncated": False}
    deck = slides.from_block("## 표\n{{table}}", entry(result=wide))
    found = blocks_of(deck, "table")
    assert [len(t["rows"]) for t in found] == [12, 12, 6] and len(found[0]["columns"]) == 10
    assert "전체 30행" in found[-1]["note"] and "(계속)" in deck["slides"][1]["title"]

    deck = slides.from_block("## 코드\n```py\n" + "x\n" * 30 + "```", entry())
    code = blocks_of(deck, "code")[0]
    assert code["text"].split("\n") == ["x"] * 20 and code["more"] == 10


def test_long_text_does_not_overflow_one_slide():
    # Full pagination lives under 자세히. The default condenses repeated sentences to one point.
    answer = entry(text="## 본문\n" + "\n\n".join("긴 문장입니다. " * 60 for _ in range(7)))
    compact = slides.from_entry(answer, "p")
    assert [p["blocks"] for p in compact["slides"] if p["title"] == "본문"] == [
        [{"type": "para", "text": "긴 문장입니다."}]]
    deck = slides.from_entry(answer, "p", {"density": "detailed"})
    body = [s for s in deck["slides"] if s["title"].startswith("본문") and s["kind"] == "content"]
    assert len(body) >= 3
    for slide in body:
        assert sum(slides.text_height(b) for b in slide["blocks"]) <= slides.slide_theme.BODY_H


def test_sixty_slide_cap():
    deck = slides.from_block("\n---\n".join(f"## {i}\n- x" for i in range(120)), entry())
    assert len(deck["slides"]) == 60 and deck["slides"][-1]["title"] == "이하 생략"
    deck = slides.from_entry(entry(text="\n".join(f"- {i}" for i in range(2000))), "p")
    assert len(deck["slides"]) == 60
    assert len(opened(deck).slides) == 60


def test_auto_deck():
    text = "머리말\n\n## 첫째\n문단 " + "가" * 400 + "\n\n```html\n<p>x</p>\n```\n```slides\n# s\n```\n## 둘째\n- a"
    deck = slides.from_entry(entry(text=text), "sample")
    assert deck["source"] == "auto"
    titles = [s["title"] for s in deck["slides"]]
    assert titles[0] == "월별 매출은?" and "첫째" in titles and "둘째" in titles and "월 매출" in titles
    assert titles[-2:] == ["가정과 한계", "부록: 근거 SQL"] and "조회 결과" in titles
    assert deck["slides"][0]["subtitle"] == "답변 2026-12-11 · sample"
    first = next(s for s in deck["slides"] if s["title"] == "첫째")
    assert first["blocks"][0]["type"] == "para" and len(first["blocks"][0]["text"]) == 400
    assert blocks_of(deck, "app")   # the html page: a card, never its code
    assert [b["lang"] for b in blocks_of(deck, "code")] == ["sql"]
    bare = slides.from_entry(entry(text="", chart=None, result=None, sql=None, assumptions=[]), "p")
    assert [s["kind"] for s in bare["slides"]] == ["title"]


def test_many_categories_become_a_table():
    spec = {"type": "line", "title": "일", "x": [str(i) for i in range(60)],
            "series": [{"name": "v", "values": list(range(60))}]}
    deck = slides.from_entry(entry(chart=spec, result=None), "p")
    assert not blocks_of(deck, "chart") and blocks_of(deck, "table")[0]["columns"] == ["항목", "v"]


def test_deck_picks_a_block():
    e = entry(text="```slides\n# A\n```\n```slides\n# B\n```")
    assert slides.deck(e, "p", 1)["title"] == "B" and slides.deck(e, "p", "0")["title"] == "A"
    assert slides.deck(e, "p")["source"] == "auto"
    for missing in (2, -1, "x", None):
        with pytest.raises(LookupError):
            slides.deck(e, "p", missing)


# ---- .pptx -----------------------------------------------------------------------------------

def test_pptx_opens_with_native_chart_and_table():
    deck = slides.from_entry(entry(), "sample")
    prs = opened(deck)
    assert len(prs.slides) == len(deck["slides"])
    assert (prs.slide_width, prs.slide_height) == (12192000, 6858000)
    assert abs(prs.slide_width - Inches(13.333)) < Inches(.01) and prs.slide_height == Inches(7.5)
    [chart] = charts(prs)
    assert chart.chart_type == XL_CHART_TYPE.COLUMN_CLUSTERED
    assert list(chart.plots[0].categories) == CHART["x"]
    assert list(chart.plots[0].series[0].values) == [80000, None, 155000]
    assert chart.plots[0].series[0].format.fill.fore_color.rgb == (0x25, 0x7D, 0xE0)  # look.json series slot 1
    assert not chart.has_legend and chart.plots[0].has_data_labels
    [table] = tables(prs)
    assert [[table.cell(r, c).text for c in range(2)] for r in range(4)] == [
        ["월", "매출"], ["2026-10", "80,000"], ["2026-11", ""], ["2026-12", "155,000"]]


def test_line_chart_legend_and_formula_text():
    spec = {"type": "line", "title": "", "x": ["=1+1", "b"],
            "series": [{"name": "=SUM(A1)", "values": [1.5, 2]}, {"name": "둘", "values": [None, 3]}]}
    data = slides.to_pptx(slides.from_block("## 선\n{{chart}}", entry(chart=spec)), "p")
    [chart] = charts(Presentation(io.BytesIO(data)))
    assert chart.chart_type == XL_CHART_TYPE.LINE_MARKERS
    assert chart.has_legend and not chart.has_title and chart.plots[0].has_data_labels  # few points: labelled
    assert [list(s.values) for s in chart.plots[0].series] == [[1.5, 2.0], [None, 3.0]]
    book = chart.part.chart_workbook.xlsx_part.blob
    with zipfile.ZipFile(io.BytesIO(book)) as z:
        assert not any(b"<f>" in z.read(n) for n in z.namelist() if n.startswith("xl/worksheets/"))


def test_pptx_fonts_and_korean_text():
    text = "## 한글 제목\n- **굵은** 글과 `코드`\n\n| 지역 |\n|---|\n| 서울 |"
    prs = opened(slides.from_entry(entry(question="질문\x00\x0b입니다", text=text), "프로젝트"), "프로젝트")
    all_text = "\n".join(t for s in prs.slides for t in texts(s))
    for expected in ("한글 제목", "굵은 글과 코드", "답변 2026-12-11 · 프로젝트", "askdb · 프로젝트"):
        assert expected in all_text
    assert any(t.cell(1, 0).text == "서울" for t in tables(prs))
    runs = [r for slide in prs.slides for r in slide.element.iter(qn("a:rPr"))]
    assert runs
    for run in runs:
        assert run.find(qn("a:ea")).get("typeface") == "맑은 고딕"
        assert run.find(qn("a:latin")).get("typeface") in ("Malgun Gothic", "Consolas")
        assert run.find(qn("a:cs")) is not None
    [chart] = charts(prs)
    assert [e.get("typeface") for e in chart._chartSpace.iter(qn("a:ea"))].count("맑은 고딕") >= 1


def test_each_visual_has_its_own_slide_inside_it():
    deck = slides.from_block("## 둘\n{{chart}}\n{{table}}", entry())
    assert [s["kind"] for s in deck["slides"]] == ["chart", "table"]
    prs = opened(deck)
    for slide in prs.slides:
        assert sum(1 for s in slide.shapes if s.has_chart or s.has_table) == 1
        for shape in slide.shapes:
            assert shape.left + shape.width <= prs.slide_width and shape.top + shape.height <= prs.slide_height


@pytest.mark.parametrize("count", [1, 7, 8, 12, 13])
def test_chart_with_a_table_of_any_length(count):
    result = {"columns": ["a"], "rows": [[i] for i in range(count)], "truncated": False}
    deck = slides.from_block("## 둘\n{{chart}}\n{{table}}", entry(result=result))
    found = blocks_of(deck, "table")
    assert sum(len(t["rows"]) for t in found) == count
    assert len(deck["slides"]) == 1 + -(-count // 12)   # the chart, then the table's pages of 12 rows


def test_saved_report_renders_markdown(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    answer = Answer(text="## 요약\n- **<b>x</b>**\n\n```html\n<script>y</script>\n```", sql="SELECT 1",
                    result={"columns": ["a"], "rows": [[1]], "truncated": False})
    page = write_report(project, "질문", answer).read_text(encoding="utf-8")
    assert "<h2>요약</h2>" in page and "<ul><li><strong>&lt;b&gt;x&lt;/b&gt;</strong></li></ul>" in page
    assert '<pre><code><span class="t-t">&lt;script&gt;</span>y<span class="t-t">&lt;/script&gt;</span></code></pre>' in page
