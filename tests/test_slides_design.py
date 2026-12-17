"""The redesigned PowerPoint export read back: native objects per block kind, the design system, geometry,
package validity, deterministic bytes, robustness. Nothing here opens PowerPoint: the checks are structural and
geometric (askdb/pptx_check.py), the same ones the release notes describe."""
import io
import json
import zipfile

import pytest
from lxml import etree
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn

import pptfixture
from askdb import keywords, pptx_check, slide_measure, slide_plan, slide_preview, slide_theme, slides

# The evidence table (also in docs/release-notes-pptpolish.md): what each block kind was before this branch
# (d118c83, what users have) and what it must be now. pptfixture.inventory classifies a deck.
BEFORE = {
    "result_table_5": "native", "result_table_40": "native", "markdown_table": "native", "chart_bar": "native",
    "chart_line": "code text", "chart_area": "code text", "chart_stacked": "code text", "chart_scatter": "code text",
    "chart_donut": "code text", "kpi": "code text", "flow_lr": "code text", "flow_tb": "code text",
    "sequence": "code text", "state": "code text", "box_diagram": "code text", "mermaid_subset": "code text",
    "svg_block": "code text", "code_sql": "native", "code_python": "native", "callout": "code text",
    "picture": "plain text", "long_text_headings": "native", "webapp": "missing", "related_pictures": "missing",
    "keyword_marks": "code text"}
AFTER = {**{k: "native" for k in BEFORE}, "svg_block": "picture", "picture": "picture", "related_pictures": "picture"}
RANK = {"missing": 0, "notes only": 0, "code text": 1, "plain text": 2, "picture": 3, "native": 3}


def build(rows=40, template="light", **extra):
    opts = slides.options({"template": template, **extra})
    deck = slides.deck(pptfixture.entry(rows), "sample", "auto", options=opts)
    return deck, slides.to_pptx(deck, "sample", pptfixture.pictures, opts)


@pytest.fixture(scope="module")
def light():
    return build()


@pytest.fixture(scope="module")
def dark():
    return build(template="dark")


def every(shapes):
    for shape in shapes:
        yield shape
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from every(shape.shapes)


def frames(data):
    prs = Presentation(io.BytesIO(data))
    return prs, [(i, s) for i, slide in enumerate(prs.slides, 1) for s in every(slide.shapes)]


# ---- before / after -------------------------------------------------------------------------------------------

def test_every_block_kind_is_drawn_natively_now(light):
    got = pptfixture.inventory(light[1])
    got["result_table_5"] = pptfixture.inventory(build(5)[1])["result_table_5"]
    assert got == AFTER
    for kind, before in BEFORE.items():
        assert RANK[got[kind]] >= RANK[before], kind


def test_no_text_frame_shows_code_of_a_drawing(light):
    _, shapes = frames(light[1])
    for _, shape in shapes:
        if shape.has_text_frame:
            text = shape.text_frame.text
            for marker in ("```", "graph TD", "flowchart", "sequenceDiagram", '"nodes":', '{"label"', "<svg", "<!doctype",
                           "{{k:", "[!warn]"):
                assert marker not in text, (marker, text[:80])


# ---- native objects ---------------------------------------------------------------------------------------------

def test_native_tables_charts_connectors_and_groups(light):
    deck, data = light
    prs, shapes = frames(data)
    tables = [s for _, s in shapes if s.has_table]
    assert len(tables) == sum(1 for s in deck["slides"] for b in s["blocks"] if b["type"] == "table")
    kinds = {s.chart.chart_type for _, s in shapes if s.has_chart}
    assert {XL_CHART_TYPE.COLUMN_CLUSTERED, XL_CHART_TYPE.LINE_MARKERS, XL_CHART_TYPE.AREA_STACKED,
            XL_CHART_TYPE.COLUMN_STACKED, XL_CHART_TYPE.XY_SCATTER, XL_CHART_TYPE.DOUGHNUT} <= kinds
    donut = next(s.chart for _, s in shapes if s.has_chart and s.chart.chart_type == XL_CHART_TYPE.DOUGHNUT)
    assert len(list(donut.plots[0].categories)) <= 6 and list(donut.plots[0].categories)[-1] == "기타"
    xml = "".join(slide._element.xml for slide in prs.slides)
    assert xml.count("<a:stCxn") >= 20 and xml.count("<a:endCxn") >= 20   # glued at both ends
    groups = [s for _, s in shapes if s.shape_type == MSO_SHAPE_TYPE.GROUP and s.name == "dg:diagram"]
    assert len(groups) == sum(1 for s in deck["slides"] if s["kind"] == "diagram")
    assert all(g._element.find(qn("p:nvGrpSpPr")).find(qn("p:cNvPr")).get("descr") for g in groups)
    # node shapes by role: decision diamonds, data cylinders, process boxes
    presets = {sp.get("prst") for sp in etree.fromstring(xml.join(["<x>", "</x>"]).encode()).iter(qn("a:prstGeom"))} \
        if False else set(__import__("re").findall(r'prst="(\w+)"', xml))
    assert {"diamond", "roundRect", "can", "bentConnector3", "straightConnector1"} <= presets


def test_charts_follow_the_rules(light):
    _, shapes = frames(light[1])
    for _, shape in shapes:
        if not shape.has_chart:
            continue
        chart = shape.chart
        series = list(chart.plots[0].series)
        points = len(list(chart.plots[0].categories)) * len(series) if chart.chart_type != XL_CHART_TYPE.XY_SCATTER else 99
        if chart.chart_type not in (XL_CHART_TYPE.DOUGHNUT, XL_CHART_TYPE.PIE, XL_CHART_TYPE.XY_SCATTER):
            assert chart.has_legend == (len(series) >= 2)
            if points > 12:
                assert not chart.plots[0].has_data_labels
        assert shape._element.nvGraphicFramePr.cNvPr.get("descr")


def test_kpi_tiles_are_rounded_cards_with_big_numbers(light):
    prs, shapes = frames(light[1])
    tiles = [s for _, s in shapes if s.name.startswith("kpi ")]
    assert len(tiles) == 4 and all(t.auto_shape_type is not None for t in tiles)
    sizes = [r.font.size.pt for t in tiles for p in t.text_frame.paragraphs for r in p.runs]
    assert max(sizes) >= 32 and "12.3억원" in tiles[0].text_frame.text


def test_keyword_marks_become_coloured_runs_or_plain_words():
    text = "매출은 {{n:12.3%}} 늘었고 {{w:주의}} 가 필요합니다. {{z:모름}}"
    assert slides.strip_marks(text) == "매출은 12.3% 늘었고 주의 가 필요합니다. 모름"
    parts = slides.mark_parts(text)
    # keywords.split, the app's one rule: an unknown letter keeps its words inside the plain text around it
    assert {"kind": "n", "text": "12.3%"} in parts and parts[-1] == {"text": " 가 필요합니다. 모름"}
    assert slide_plan.MARK_COLOURS["light"] == keywords.COLOURS and slide_plan.MARK_COLOURS["dark"] == keywords.COLOURS_DARK
    ctx = {"opts": slides.options(), "mode": "light"}
    coloured = slide_plan.runs(text, 18, "000000", ctx)
    marked = [r for r in coloured if r["text"] == "12.3%"]
    assert marked and marked[0]["bold"] and marked[0]["color"] == slide_plan.MARK_COLOURS["light"]["n"]
    plain = slide_plan.runs(text, 18, "000000", {**ctx, "opts": slides.options({"marks": "0"})})
    assert all(r["color"] == "000000" and not r["bold"] for r in plain)
    inside = slide_plan.runs("**굵게 {{k:핵심}} 끝**", 18, "000000", ctx)   # a mark inside bold, as the page reads it
    assert [(r["text"], r["bold"], r["color"]) for r in inside] == [
        ("굵게 ", True, "000000"), ("핵심", True, keywords.COLOURS["k"]), (" 끝", True, "000000")]


# ---- design system ----------------------------------------------------------------------------------------------

def test_master_layouts_theme_and_fonts(light, dark):
    for data, template in ((light[1], "light"), (dark[1], "dark")):
        prs = Presentation(io.BytesIO(data))
        names = [layout.name for layout in prs.slide_layouts]
        assert names == [spec["label"] for spec in slide_theme.LAYOUTS.values()] and len(names) == 11
        table = next(l for l in prs.slide_layouts if l.name == "제목 및 표")
        assert {p.placeholder_format.type for p in table.placeholders} >= {1, 12}   # title, table
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            theme = z.read("ppt/theme/theme1.xml").decode()
        assert 'typeface="맑은 고딕"' in theme and 'script="Hang"' in theme
        assert slide_theme.theme_colours(template)["accent1"] in theme
        for slide in prs.slides:
            for rpr in slide._element.iter(qn("a:rPr")):
                assert rpr.find(qn("a:ea")).get("typeface") == "맑은 고딕"
                assert rpr.find(qn("a:latin")) is not None and rpr.find(qn("a:cs")) is not None
    assert Presentation(io.BytesIO(dark[1])).slide_master._element.find(qn("p:clrMap")).get("bg1") == "dk1"


@pytest.mark.parametrize("template", ["light", "dark"])
def test_palette_pairs_meet_contrast(template):
    p = slide_theme.palette(template)
    pairs = [("ink", "paper"), ("muted", "paper"), ("soft", "paper"), ("ink", "card"), ("muted", "card"),
             ("head_ink", "head_fill"), ("ink", "zebra"), ("ink", "code_fill"), ("good", "card"), ("bad", "card"),
             ("soft", "paper2")]
    for text, ground in pairs:
        assert slide_measure.contrast(p[text], p[ground]) >= 4.5, (template, text, ground)
    for colour in slide_plan.MARK_COLOURS["dark" if template == "dark" else "light"].values():
        assert slide_measure.contrast(colour, p["paper"]) >= 4.5


def test_type_scale_and_grid(light):
    prs, shapes = frames(light[1])
    for _, shape in shapes:
        if shape.is_placeholder and shape.placeholder_format.type in (1,):   # titles
            sizes = [r.font.size.pt for p in shape.text_frame.paragraphs for r in p.runs]
            assert sizes and 28 <= min(sizes) <= 32
    lefts = {round(s.left / 914400, 2) for _, s in shapes if s.is_placeholder and s.placeholder_format.type == 1}
    assert lefts == {slide_theme.MARGIN}


# ---- geometry and package -----------------------------------------------------------------------------------------

def allow(_slide, a, b):
    return pptx_check.default_allow_overlap(_slide, a, b) or "lead" in (a, b)


@pytest.mark.parametrize("which", ["light", "dark"])
def test_geometry_of_every_fixture_slide(which, light, dark):
    data = (light if which == "light" else dark)[1]
    problems = pptx_check.check_geometry(data, allow_overlap=allow)
    assert problems == []


def test_diagram_labels_hold_when_the_face_is_wider_than_the_table(monkeypatch):
    """Windows measures with 맑은 고딕, wider than the width table the diagram layout counted with: the nodes grow a
    little round their centre instead of wrapping a label into a second line (found on a Windows runner)."""
    real = slide_measure.width
    monkeypatch.setattr(slide_measure, "width", lambda *a, **k: real(*a, **k) * 1.15)
    data = build()[1]
    assert [p for p in pptx_check.check_geometry(data, allow_overlap=allow) if "dg:node" in p] == []


def test_the_package_is_valid_and_deterministic(light):
    assert pptx_check.validate_package(light[1]) == []
    again = build()[1]
    assert again == light[1]
    with zipfile.ZipFile(io.BytesIO(light[1])) as z:
        assert {i.date_time for i in z.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        assert any(n.endswith(".xlsx") for n in z.namelist())   # charts carry their workbooks


def test_reading_order_alt_text_and_notes(light):
    prs = Presentation(io.BytesIO(light[1]))
    for slide in prs.slides:
        first = slide.shapes[0]
        if slide.shapes.title is not None:
            assert first.shape_id == slide.shapes.title.shape_id or first.name.startswith("bg:")
        assert slide.has_notes_slide and "askdb가" in slide.notes_slide.notes_text_frame.text
    notes = "\n".join(s.notes_slide.notes_text_frame.text for s in prs.slides)
    assert "SELECT" in notes and "다이어그램 원본" in notes and "표 전체" in notes


def test_the_plan_matches_the_file_and_previews_draw(light, tmp_path):
    deck = light[0]
    plan = slides.plan_of(deck, "sample", pptfixture.pictures, slides.options())
    assert len(plan["slides"]) == len(Presentation(io.BytesIO(light[1])).slides)
    paths = slide_preview.write_previews({**plan, "slides": plan["slides"][:3]}, tmp_path)
    assert len(paths) == 4 and all(p.endswith(".png") for p in paths)


# ---- content mapping ----------------------------------------------------------------------------------------------

def test_summary_first_and_tables_paginated(light):
    deck = light[0]
    assert [s["kind"] for s in deck["slides"][:2]] == ["title", "summary"]
    assert deck["slides"][1]["title"] == slides.SUMMARY_TITLE and 2 <= len(deck["slides"][1]["blocks"][0]["items"]) <= 5
    result = [s for s in deck["slides"] if s["title"].startswith("조회 결과")]
    assert len(result) == 4 and all("(계속)" in s["title"] for s in result[1:])
    pages = [s["blocks"][0] for s in result]
    assert [len(p["rows"]) for p in pages] == [12, 12, 12, 4] and all(p["columns"] == pages[0]["columns"] for p in pages)


def test_options_change_the_deck():
    full = slides.deck(pptfixture.entry(40), "p", "auto", options=slides.options())
    brief = slides.deck(pptfixture.entry(40), "p", "auto", options=slides.options({"density": "brief", "cover": "0",
                                                                                  "code": "0", "notes": "0", "rows": "8"}))
    assert len(brief["slides"]) < len(full["slides"]) and brief["slides"][0]["kind"] != "title"
    assert not any(b["type"] == "code" for s in brief["slides"] for b in s["blocks"])
    assert not any(s.get("notes") for s in brief["slides"])
    assert all(len(b["rows"]) <= 8 for s in brief["slides"] for b in s["blocks"] if b["type"] == "table")
    detailed = slides.deck(pptfixture.entry(40), "p", "auto", options=slides.options({"density": "detailed"}))
    assert any(s["kind"] == "section" for s in detailed["slides"])


def test_a_thousand_rows_show_one_page_and_say_csv():
    deck = slides.deck(pptfixture.entry(1000), "p")
    pages = [b for s in deck["slides"] if s["title"].startswith("조회 결과") for b in s["blocks"]]
    assert len(pages) == 1 and len(pages[0]["rows"]) == 12
    assert "CSV로 전체 내려받기" in pages[0]["note"] and "합계" in pages[0]["summary"]


def test_a_very_wide_table_goes_on_in_column_slides():
    columns = ["코드"] + [f"아주 긴 열 이름 {i}" for i in range(24)]
    rows = [[f"K{r:04d}"] + [f"값 {r}-{c} 설명이 붙은 칸" for c in range(24)] for r in range(5)]
    pages = slides.table_pages(columns, rows, "", 12)
    assert len(pages) >= 2 and all(p["columns"][0] == "코드" for p in pages) and "열 1/" in pages[0]["note"]


def test_invalid_specs_fall_back_visibly():
    text = "## 깨진 것\n```chart\n{not json\n```\n```kpi\n[1, 2]\n```\n```mermaid\ngantt\n```\n```svg\n<svg><!DOCTYPE x></svg>\n```"
    deck = slides.deck({"question": "q", "text": text}, "p")
    notes = [b["text"] for s in deck["slides"] for b in s["blocks"] if b["type"] == "note"]
    assert any("차트 블록을 읽지 못했습니다" in n for n in notes) and any("KPI" in n for n in notes)
    assert any("다이어그램을 그리지 못했습니다" in n for n in notes)
    data = slides.to_pptx(deck, "p")
    prs, shapes = frames(data)
    words = " ".join(s.text_frame.text for _, s in shapes if s.has_text_frame)
    assert "SVG 그림을 그리지 못했습니다" in words and pptx_check.validate_package(data) == []


def test_empty_answer_and_empty_table():
    deck = slides.deck({"question": "", "text": "", "result": {"columns": ["a"], "rows": []}}, "p")
    data = slides.to_pptx(deck, "p")
    assert pptx_check.validate_package(data) == []
    assert any("0행" in (b.get("note") or "") for s in deck["slides"] for b in s["blocks"])


def test_a_huge_diagram_is_an_overview_and_parts_with_readable_text():
    nodes = "\n".join(f"  N{i}[단계 {i} 처리] --> N{i + 1}[단계 {i + 1} 처리]" for i in range(36))
    deck = slides.deck({"question": "q", "text": f"## 큰 흐름\n```mermaid\nflowchart TB\n{nodes}\n```"}, "p")
    drawn = [s for s in deck["slides"] if s["kind"] == "diagram"]
    assert len(drawn) >= 3 and "개요" in drawn[0]["blocks"][0]["caption"]
    data = slides.to_pptx(deck, "p")
    assert pptx_check.check_geometry(data) == []
    _, shapes = frames(data)
    sizes = [r.font.size.pt for _, s in shapes if s.name.startswith("dg:") and s.has_text_frame
             for p in s.text_frame.paragraphs for r in p.runs]
    assert sizes and min(sizes) >= slide_theme.SIZE["diagram_min"]


def test_sequence_layout_is_one_engine_with_activation_bars():
    from askdb import diagram, diagram_svg

    source = "sequenceDiagram\nA->>+B: 요청\nB-->>-A: 응답\nactivate A\nA->>A: 기록\ndeactivate A"
    spec = diagram_svg.sequence_spec(diagram.lines_of(source)[1:])
    lay = diagram_svg.layout_sequence(spec)
    assert [b["key"] for b in lay["bars"]] == ["B", "A"] and len(lay["messages"]) == 3
    scene = diagram_svg.scene_of("mermaid", source)
    assert scene.model["sequence"]["bars"] == lay["bars"] and "활성 구간 2개" in scene.desc


def test_mixed_korean_english_widths_are_measured():
    korean, latin = slide_measure.width("가나다라마바", 12), slide_measure.width("abcdef", 12)
    assert korean > latin * 1.4
    assert slide_measure.width("2026-12-16 매출", 12) >= slide_measure.table_width("2026-12-16 매출", 12) * .9
    lines = slide_measure.wrap("가" * 60, 100, 12)
    assert len(lines) > 1 and all(slide_measure.width(l, 12) <= 100 + 1e-6 for l in lines)   # a long word breaks
    assert slide_measure.wrap("서울특별시 강남구", 75, 12)[0] == "서울특별시"


def test_size_and_time_are_bounded():
    import time

    started = time.perf_counter()
    deck, data = build(1000)
    assert time.perf_counter() - started < 20 and len(data) < 5_000_000
    assert len(deck["slides"]) <= slides.MAX_SLIDES
    json.dumps(deck)   # the viewer's JSON: nothing but data


# ---- ported onto 0.8.9: default-visuals' sequences, relpics' related pictures, faithful's SVG allow-list ----------

FULL_SEQUENCE = ("sequenceDiagram\n  autonumber\n  actor 고객\n  participant W as 웹 화면\n  participant API as 주문 API\n"
                 "  고객->>W: 결제\n  W->>+API: POST /orders\n  API->>+API: 번호 발급\n  API-)W: 알림 (비동기)\n"
                 "  rect rgb(240, 240, 240)\n    W<<->>API: 상태 맞추기\n  end\n  API-->>-W: 접수\n")


def test_sequence_layout_keeps_nested_bars_numbers_actors_and_open_heads():
    from askdb import diagram, diagram_svg

    lay = diagram_svg.layout_sequence(diagram_svg.sequence_spec(diagram.lines_of(FULL_SEQUENCE)[1:]))
    assert lay["actors"] == ["고객"] and lay["numbered"]
    assert [m["tag"] for m in lay["messages"]] == ["1", "2", "3", "4", "5", "6"]
    ends = [(m["start"], m["end"]) for m in lay["messages"]]
    assert ("none", "open") in ends and ("head", "head") in ends
    depths = sorted((b["key"], b["depth"]) for b in lay["bars"])
    assert depths == [("API", 0), ("API", 1)]   # the self call nests one step right
    assert [f[4] for f in lay["frames"]] == [""]   # rect: a plain zone
    scene = diagram_svg.scene_of("mermaid", FULL_SEQUENCE)
    assert scene.model["sequence"]["bars"] == lay["bars"] and "번호 매김" in scene.desc and "활성 구간 2개" in scene.desc


def test_sequence_on_a_slide_is_native_shapes_with_the_same_features():
    deck = slides.deck({"question": "q", "text": "## 주문 흐름\n```mermaid\n" + FULL_SEQUENCE + "```"}, "p")
    data = slides.to_pptx(deck, "p")
    assert pptx_check.validate_package(data) == [] and pptx_check.check_geometry(data) == []
    _, shapes = frames(data)
    names = [s.name for _, s in shapes]
    assert sum(n.startswith("dg:number m") for n in names) == 6
    assert sum(n.startswith("dg:activation") for n in names) == 2
    assert not any(n.startswith("dg:frame tab") for n in names)   # the rect zone has no operator tab
    actor = next(s for _, s in shapes if s.name == "dg:node 고객")
    assert actor.adjustments[0] == pytest.approx(0.5)   # a pill, as the SVG rounds an actor
    package = zipfile.ZipFile(io.BytesIO(data))
    xml = b"".join(package.read(n) for n in package.namelist() if n.startswith("ppt/slides/slide"))
    assert b'<a:tailEnd type="arrow"' in xml and b'<a:headEnd type="triangle"' in xml


def test_related_pictures_come_from_relpics_items_and_skip_sensitive_and_tables():
    entry = pptfixture.entry(5)
    sent, read = slides._entry_pictures(entry)
    related = [r for r in read if r["ref"].get("related")]
    assert len(related) == len(pptfixture.RELATED_SHAS)
    assert all(r["ref"]["rid"] == r["ref"]["read"][:10] and r["ref"]["source"] == "wiki" for r in related)
    assert "f" * 64 not in {r["ref"]["read"] for r in read}   # sensitive: never on a slide
    assert related[0]["width"] == 640 and related[0]["alt"].startswith("관련 사진 1")


def test_svg_goes_through_the_faithful_allow_list():
    text = '```svg\n<svg viewBox="0 0 10 10"><script>alert(1)</script><rect width="5" height="5" onclick="x()"/></svg>\n```'
    deck = slides.deck({"question": "q", "text": text}, "p")
    images = [b for s in deck["slides"] for b in s["blocks"] if b["type"] == "image"]
    assert images and "script" not in images[0]["svg"] and "onclick" not in images[0]["svg"]
    assert pptx_check.validate_package(slides.to_pptx(deck, "p")) == []


def test_a_split_sequence_goes_on_with_its_numbers_and_open_bars():
    lines = ["sequenceDiagram", "  autonumber 5 5", "  participant A", "  participant B", "  A->>+B: 시작"]
    lines += [f"  B->>A: 메시지 {i}" for i in range(40)] + ["  B-->>-A: 끝"]
    parts = slides.split_sequence("\n".join(lines))
    assert len(parts) >= 2
    second = parts[1]["sequence"].split("\n")
    first_count = sum(1 for t in parts[0]["sequence"].split("\n") if "->>" in t or "-->>" in t)
    assert f"autonumber {5 + 5 * first_count} 5" in second and "activate B" in second
    from askdb import diagram, diagram_svg

    lay = diagram_svg.layout_sequence(diagram_svg.sequence_spec(diagram.lines_of(parts[1]["sequence"])[1:]))
    assert lay["messages"][0]["tag"] == str(5 + 5 * first_count) and any(b["key"] == "B" for b in lay["bars"])


def test_a_web_app_card_takes_the_picture_of_its_first_screen_when_the_caller_has_one():
    page = "<!doctype html><title>계산기</title><body><button>계산</button><script>1</script></body>"
    deck = slides.deck({"question": "q", "text": "## 앱\n```html\n" + page + "\n```"}, "p")
    assert slides.app_pages(deck) == [page]
    shot = pptfixture._png("app first screen", 7)
    names = lambda data: [s.name for _, s in frames(data)[1]]   # noqa: E731
    assert "app-thumb" in names(slides.to_pptx(deck, "p", shots={page: shot}))
    without = slides.to_pptx(deck, "p")
    assert "app-thumb" not in names(without) and "bg:app-placeholder" in names(without)
