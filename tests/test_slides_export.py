"""The .pptx of an answer read back: native tables, charts, pictures and diagram shapes, notes, limits."""
import io
import time

import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from pptx.util import Inches

from askdb import diagram, pptx_check, slide_plan, slide_theme, slides

EMU = 914400


def picture(width, height, kind="PNG", colour=(10, 98, 102)):
    out = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(out, kind)
    return out.getvalue()


WIDE, TALL = "0123456789abcdef0123.png", "abcdef0123456789abcd.jpg"
PICTURES = {WIDE: picture(1600, 900), TALL: picture(600, 1200, "JPEG"), "f" * 64: picture(80, 60, "WEBP")}


def entry(**over):
    return {"id": "e1", "question": "지역별 매출은?", "at": "2026-12-16T10:00:00", "text": "", "assumptions": [],
            "sql": None, "result": None, "chart": None, **over}


def build(deck, pictures=None):
    data = slides.to_pptx(deck, "sample", pictures)
    return Presentation(io.BytesIO(data)), data


def every_shape(shapes):
    for shape in shapes:
        yield shape
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from every_shape(shape.shapes)


def shapes_of(prs, test=lambda s: True):
    return [s for slide in prs.slides for s in every_shape(slide.shapes) if test(s)]


def notes_of(prs):
    return [s.notes_slide.notes_text_frame.text if s.has_notes_slide else "" for s in prs.slides]


# ---- widths ------------------------------------------------------------------------------------------

def test_hangul_is_measured_twice_as_wide():
    assert slides._width("가나다") == 6 and slides._width("abc") == 3 and slides._width("가a") == 3
    assert slides._cut_width("가나다라", 5) == "가나…"
    cols, _, _ = slide_plan.table_measure(["이름", "name"], [["가나다라마바사아자차", "abcdefghij"]], None, 12.0, 14)
    assert cols[0] > cols[1] * 1.3
    # a date or a code keeps its whole word; a long free text takes what is left
    cols, _, lines = slide_plan.table_measure(["월", "설명"], [["2026-01", "아주 긴 설명이 들어가는 칸입니다 " * 6]], None, 12.0, 14)
    assert lines[1][0] == ["2026-01"] and abs(sum(cols) - 12.0) < 1e-6
    assert slides._cell(0.5700000000000001) == "0.57" and slides._cell(26.0) == "26" and slides._cell(1234567) == "1,234,567"


# ---- tables -------------------------------------------------------------------------------------------

def result(rows=45, columns=11):
    names = ["월", "지역", "상품명", "매출(원)", "비율", "건수", "평균", "상태", "담당", "비고", "번호"][:columns]
    names += [f"열{i}" for i in range(len(names), columns)]
    data = [[f"2026-{i % 12 + 1:02d}", "서울특별시 강남구", f"상품 {i} 설명", 1_000_000 + i, i / 100, i, i * 2.5, "정상", f"담당{i}",
             "비고", i][:columns] + [i] * max(columns - 11, 0) for i in range(rows)]
    return {"columns": names, "rows": data, "truncated": False}


def test_a_long_wide_table_is_split_with_its_whole_in_the_notes():
    deck = slides.from_entry(entry(result=result()), "sample")
    found = [(s, b) for s in deck["slides"] for b in s["blocks"] if b["type"] == "table"]
    pages = [b["page"] for _, b in found]
    assert pages[0][1] == len(found) and sum(len(b["rows"]) for _, b in found) >= 45   # every row, columns in parts
    assert all(s["kind"] == "table" for s, _ in found) and "(계속)" in found[1][0]["title"]
    prs, _ = build(deck)
    tables = [s.table for s in shapes_of(prs, lambda s: s.has_table)]
    first = tables[0]
    for r, row in enumerate(found[0][1]["rows"], 1):
        assert [first.cell(r, c).text for c in range(len(row))] == [slides._cell(v) for v in row]
    # header styled, zebra rows, numbers to the right, never under 11 pt
    head = slide_theme.palette()["head_fill"]
    assert str(first.cell(0, 0).fill.fore_color.rgb) == head
    assert first.cell(1, 0).fill.fore_color.rgb != first.cell(2, 0).fill.fore_color.rgb
    numbers = found[0][1]["columns"].index("매출(원)")
    assert first.cell(1, numbers).text_frame.paragraphs[0].alignment == 3
    sizes = {r.font.size.pt for t in tables for row in t.rows for cell in row.cells for p in cell.text_frame.paragraphs for r in p.runs}
    assert min(sizes) >= 11
    notes = notes_of(prs)
    whole = next(n for n in notes if n.startswith("표 전체"))
    lines = whole.split("\n")
    assert lines[1].split("\t") == result()["columns"] and lines[46].split("\t")[-1] == "44"
    for frame in shapes_of(prs, lambda s: s.has_table):   # inside the slide, above the footer
        assert frame.top + sum(r.height for r in frame.table.rows) <= Inches(slide_theme.FOOT_Y)


def test_the_deck_shows_at_most_max_cells_and_says_where_the_rest_is():
    text = "\n\n".join(f"## 표 {i}\n| a | b | c | d | e | f | g | h |\n|" + "---|" * 8 + "\n"
                       + "\n".join("| " + " | ".join(str(j) for j in range(8)) + " |" for _ in range(40)) for i in range(30))
    deck = slides.from_entry(entry(text=text), "p")
    cells = sum(len(b["rows"]) * len(b["columns"]) for s in deck["slides"] for b in s["blocks"] if b["type"] == "table")
    assert cells <= slides.MAX_CELLS
    assert len(deck["slides"]) <= slides.MAX_SLIDES


def test_cells_when_the_budget_is_spent_go_to_the_notes():
    budget = slides._Budget()
    budget.cells = 0
    [note] = slides.table_pages(["a"], [[1], [2]], "", 12, budget)
    assert note["type"] == "note" and "노트에만" in note["text"]
    assert note["notes"].split("\n")[1:] == ["a", "1", "2"]


# ---- charts -------------------------------------------------------------------------------------------

def test_a_single_series_names_its_axis():
    spec = {"type": "bar", "title": "", "x": ["a", "b"], "series": [{"name": "매출", "values": [1, 2]}]}
    prs, _ = build(slides.from_block("{{chart}}", entry(chart=spec)))
    [chart] = [s.chart for s in shapes_of(prs, lambda s: s.has_chart)]
    assert chart.value_axis.axis_title.text_frame.text == "매출" and not chart.has_legend and not chart.has_title


# ---- pictures -----------------------------------------------------------------------------------------

def read(ref):
    return PICTURES.get(ref.get("chat") or ref.get("read"))


def test_pictures_go_in_with_their_shape_and_words():
    e = entry(images=[{"name": WIDE, "width": 1600, "height": 900}, {"name": TALL, "width": 600, "height": 1200}],
              evidence=[{"n": 1, "kind": "image", "image": "f" * 64, "source": "docs", "path": "설계/구조.pptx"}],
              text=f"사진을 보세요.\n\n![매장 사진](/api/projects/p/chats/c1/images/{WIDE}) 그리고 ![밖](https://e.com/x.png)")
    deck = slides.from_entry(e, "sample")
    titles = [s["title"] for s in deck["slides"]]
    assert "질문과 함께 보낸 사진" in titles and "관련 그림" in titles
    prs, data = build(deck, read)
    found = shapes_of(prs, lambda s: s.shape_type == MSO_SHAPE_TYPE.PICTURE)
    assert len(found) == 4   # two sent, one in the text, one of the evidence
    for shape in found:
        source = Image.open(io.BytesIO(shape.image.blob))
        assert abs(shape.width / shape.height - source.width / source.height) < .01
        assert shape.left >= Inches(slide_theme.MARGIN) - 1
        assert shape.left + shape.width <= Inches(slide_theme.MARGIN + slide_theme.CONTENT_W) + 1
        assert shape.top + shape.height <= Inches(slide_theme.BODY_Y + slide_theme.BODY_H)
        assert shape._element.nvPicPr.cNvPr.get("descr")
    assert {s.image.content_type for s in found} == {"image/png", "image/jpeg"}   # the WebP went in as a PNG
    assert [s._element.nvPicPr.cNvPr.get("descr") for s in found][:2] == ["질문과 함께 보낸 사진 1", "질문과 함께 보낸 사진 2"]
    words = "\n".join(s.text_frame.text for s in shapes_of(prs, lambda s: s.has_text_frame))
    assert "그림 '밖'은 바깥 주소에 있어 넣지 않았습니다." in words and b"https://e.com/x.png" not in data
    assert b"TargetMode=\"External\"" not in data


def test_a_picture_that_cannot_be_read_is_said_on_its_slide():
    e = entry(images=[{"name": WIDE, "width": 1600, "height": 900}])
    for reader in (None, lambda ref: b"not a picture", lambda ref: None, lambda ref: 1 / 0,
                   lambda ref: picture(9000, 9000)[:100]):
        prs, _ = build(slides.from_entry(e, "p"), reader)
        assert not shapes_of(prs, lambda s: s.shape_type == MSO_SHAPE_TYPE.PICTURE)
        words = [s.text_frame.text for s in shapes_of(prs, lambda s: s.has_text_frame)]
        assert "사진을 읽지 못해 넣지 못했습니다: 질문과 함께 보낸 사진 1" in words


def test_a_big_picture_is_made_smaller_and_a_bomb_is_refused():
    got = slides._picture_bytes(picture(5000, 1000))
    assert got[1] == "png" and max(got[2], got[3]) == slides.MAX_PICTURE_SIDE
    bomb = io.BytesIO()
    Image.new("1", (10000, 10000)).save(bomb, "PNG")
    assert slides._picture_bytes(bomb.getvalue()) is None
    assert slides._picture_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100) is None and slides._picture_bytes("x") is None


def test_at_most_max_pictures():
    names = [f"{i:020x}.png" for i in range(30)]
    text = "\n\n".join(f"![p{i}](images/{n})" for i, n in enumerate(names))
    deck = slides.from_entry(entry(text=text, images=[{"name": n, "width": 10, "height": 10} for n in names]), "p")
    images = [b for s in deck["slides"] for b in s["blocks"] if b["type"] == "image"]
    assert len(images) == slides.MAX_PICTURES


# ---- diagrams -----------------------------------------------------------------------------------------

FLOW = "```mermaid\nflowchart TD\n  A[주문 접수] --> B{재고 있음?}\n  B -->|예| C[결제]\n  B -->|아니오| D[입고 대기]\n  C --> E((완료))\n```"


def connectors(prs):
    return shapes_of(prs, lambda s: s._element.tag == qn("p:cxnSp"))


# ---- text, notes, limits ---------------------------------------------------------------------------

def test_every_text_fits_its_box_and_the_slide():
    text = ("## " + "아주 긴 제목 " * 12 + "\n" + "\n\n".join("긴 문장입니다. " * 40 for _ in range(4))
            + "\n\n" + "\n".join(f"- 항목 {i} " + "설명 " * (i * 5) for i in range(12)))
    deck = slides.from_entry(entry(question="질문 " * 80, text=text, assumptions=["가정"] * 3), "p")
    _, data = build(deck)
    assert pptx_check.check_geometry(data) == [] and pptx_check.validate_package(data) == []


def test_notes_hold_the_sources_and_sql_and_are_bounded():
    e = entry(sql="SELECT 1", assumptions=["부가세 포함"], evidence=[{"n": 1, "kind": "sql"},
              {"n": 2, "source": "docs", "path": "규정/환불.md", "lines": "3-9"}])
    prs, _ = build(slides.from_entry(e, "p"))
    first = notes_of(prs)[0]
    assert "[2] docs/규정/환불.md:3-9" in first and "근거 SQL:\nSELECT 1" in first and "부가세 포함" in first
    huge = slides.from_entry(entry(text="```py\n" + "x = 1\n" * 50000 + "```"), "p")
    assert all(len(s.get("notes", "")) <= slides.MAX_NOTES for s in huge["slides"])


HOSTILE = ["\x00\x0b\ud800<script>alert(1)</script>&amp;", "=HYPERLINK(\"http://e.com\")", "가" * 5000, "*" * 3000]


@pytest.mark.parametrize("word", HOSTILE)
def test_hostile_words_stay_text_everywhere(word):
    text = (f"## {word}\n- {word}\n\n| {word} | b |\n|---|---|\n| {word} | 1 |\n\n```diagram\n제목: {word[:200]}\n"
            f"a: {word[:200]} | {word[:200]}\nb\na -> b: {word[:100]}\n```\n\n![{word[:50]}](javascript:alert(1))")
    spec = {"type": "pie", "title": word, "x": [word, "b"], "series": [{"name": word, "values": [1, float("nan")]}]}
    started = time.perf_counter()
    deck = slides.from_entry(entry(question=word, text=text, chart=spec, sql=word, images=[{"name": word}],
                                   evidence=[{"kind": "image", "image": word, "source": word}]), word)
    prs, data = build(deck, lambda ref: word.encode())
    assert time.perf_counter() - started < 20
    assert b"<script>" not in data and len(prs.slides) <= slides.MAX_SLIDES
