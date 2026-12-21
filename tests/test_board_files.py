"""The dashboard as files (design-ask-dashboard §B6): workbook, presentation, page."""
import io
import re
import zipfile

from pptx import Presentation

import pytest

from askdb import boardfiles, dashboard, wiki_share
from test_board import BOARD, SQL, answer, load, project, seed  # noqa: F401
from test_web import client


def cards(project):
    dashboard.add_card(project, answer(), "c1", "chart", "<b>매출</b>")
    dashboard.add_card(project, answer(sql="SELECT sum(amount) AS total FROM sales", chart=False,
                                       result={"columns": ["total"], "rows": [[7]]}), "c1", "number", "합계")
    dashboard.add_card(project, answer(sql="SELECT nothing FROM sales", chart=False), "c1", "table", "=실패")
    return boardfiles.computed(project, dashboard.load_cards(project))


def text_of(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xml"))


def test_three_files_hold_the_numbers_the_time_and_no_sql(project):
    shown = cards(project)
    assert [c["state"] for c in shown] == ["ok", "ok", "error"]
    at = boardfiles.time_text(boardfiles.data_time(shown))
    page = boardfiles.to_html(shown, "주간 <매출>", ["자료가 3일 전 것입니다"])
    assert at in page and "자료가 3일 전 것입니다" in page and "&lt;b&gt;매출" in page and "<b>매출" not in page
    assert 'class="fx-chart-svg"' in page and "drawChart" not in page and "default-src &#x27;none&#x27;" in page
    assert dashboard.FAILED in page and "FROM sales" not in page and "<script" not in page
    assert not re.search(r'(?:src|href)="https?:', page)
    book = text_of(boardfiles.to_xlsx(shown, "대시보드"))
    assert at in book and dashboard.FAILED in book and "FROM sales" not in book and "<f>" not in book
    deck = boardfiles.to_pptx(shown, "대시보드", "shop")
    slides = list(Presentation(io.BytesIO(deck)).slides)
    words = [s.text_frame.text for slide in slides for s in slide.shapes if s.has_text_frame]
    assert any(at in w for w in words) and dashboard.FAILED in words
    assert any(s.has_chart for slide in slides for s in slide.shapes)
    assert "FROM sales" not in text_of(deck)


def test_an_unknown_data_time_is_said(project):
    (project.local / "data-time.json").unlink()
    shown = cards(project)
    assert boardfiles.data_time(shown) is None and "알 수 없습니다" in boardfiles.heading(shown)


def test_the_export_routes_compute_what_is_out_of_date(project):
    cid, eid = seed(project, answer())
    with client(project.root.parent) as c:
        assert c.get(BOARD + "/export.xlsx").status_code == 404  # no cards
        dashboard.add_card(project, answer(), cid, "table")
        load(project, "INSERT INTO sales VALUES ('z', 123456)")
        reply = c.get(BOARD + "/export.xlsx")
        assert reply.status_code == 200 and "attachment" in reply.headers["content-disposition"]
        assert "123456" in text_of(reply.content)
        assert c.get(BOARD + "/export.pptx").status_code == 200
        c.app.state.hubs["shop"].sync["running"] = True
        load(project, "INSERT INTO sales VALUES ('y', 1)")
        reply = c.get(BOARD + "/export.xlsx")  # a sync builds beside it: the cards are computed from the warehouse of before
        assert reply.status_code == 200 and "1" in text_of(reply.content)
        c.app.state.hubs["shop"].sync["running"] = False


def test_a_diagram_card_is_drawn_on_its_slide_not_written_as_code():
    cards = [{"type": "diagram", "title": "흐름", "lang": "mermaid", "source": "flowchart LR\n  A[주문] --> B[결제]"},
             {"type": "svg", "title": "그림", "source": '<svg viewBox="0 0 10 10"><script>x</script><rect width="5" height="5"/></svg>'}]
    deck = boardfiles.to_pptx(cards, "대시보드", "shop")
    def every(shapes):
        for shape in shapes:
            yield shape
            if shape.shape_type == 6:   # a group: the diagram's shapes are inside
                yield from every(shape.shapes)

    shapes = [s for slide in Presentation(io.BytesIO(deck)).slides for s in every(slide.shapes)]
    assert any(s.name.startswith("dg:node") for s in shapes) and any(s.shape_type == 13 for s in shapes)   # 13: picture
    with zipfile.ZipFile(io.BytesIO(deck)) as z:   # the source is only in the speaker notes
        on_slides = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("ppt/slides/slide"))
    assert "flowchart" not in on_slides and "<script" not in text_of(deck)


# --- the grid page (design-dash-grid §3.3) ---------------------------------------------------------------------------

def grid_cards(n=3):
    return [{"id": f"d{k:010x}", "type": "text", "text": f"글 {k}"} for k in range(n)]


def test_a_grid_page_places_each_section_by_one_rule_and_passes_the_check():
    cards = grid_cards()
    items = {cards[0]["id"]: [0, 0, 6, 4], cards[1]["id"]: [6, 0, 6, 8], cards[2]["id"]: [0, 4, 12, 2]}
    text = boardfiles.to_html(cards, "격자", layout=items)
    body = text.split("<body>")[1]
    assert body.count('<div class="dg">') == 1 and re.findall(r'<section class="(dg-\d+)">', body) == ["dg-0", "dg-1", "dg-2"]
    style = text.split("<style>")[1].split("</style>")[0]
    for rule in (".dg-0{grid-column:1/span 6;grid-row:1/span 4}", ".dg-1{grid-column:7/span 6;grid-row:1/span 8}",
                 ".dg-2{grid-column:1/span 12;grid-row:5/span 2}"):
        assert style.count(rule) == 1
    assert len(re.findall(r"\.dg-\d+\{", style)) == 3 and "body{max-width:80rem}" in style
    for fixed in (".dg{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));grid-auto-rows:minmax(40px,auto);gap:16px;margin:0 0 2rem}",
                  ".dg>section{margin:0;min-width:0;overflow:visible}",
                  "@media (max-width:699px){.dg{display:block}.dg>section{margin:0 0 2rem;overflow:visible}}",
                  "@media print{.dg{display:block}.dg>section{margin:0 0 2rem;overflow:visible;break-inside:avoid}}"):
        assert fixed in style
    assert " style=" not in body


def test_without_a_layout_the_cards_stack_as_before():
    text = boardfiles.to_html(grid_cards(), "쌓기")
    body = text.split("<body>")[1]
    assert "<div class=\"dg\">" not in body and body.count("<section>") == 3 and "body{max-width:80rem}" not in text
    assert re.findall(r"\.dg-\d+\{", text) == []


def test_a_card_left_out_leaves_its_cell_empty_and_the_numbers_follow_the_list():
    cards = grid_cards(2)
    items = {cards[0]["id"]: [0, 0, 6, 4], "dgone": [6, 0, 6, 4], cards[1]["id"]: [0, 4, 6, 4]}
    body = boardfiles.to_html(cards, "빈 칸", layout=items).split("<body>")[1]
    assert re.findall(r'<section class="(dg-\d+)">', body) == ["dg-0", "dg-1"]
    assert ".dg-1{grid-column:1/span 6;grid-row:5/span 4}" in boardfiles.to_html(cards, "빈 칸", layout=items)


@pytest.mark.parametrize("html", [
    '<section class="dg-24">x</section>', '<section class="dg-">x</section>', '<section class="dg-1 x">x</section>',
    '<section class="dg x">x</section>', '<section class="dg">x</section>', '<section class="dg-01">x</section>',
    '<section style="grid-column:1">x</section>', '<section class="dg-1" id="a">x</section>',
    '<section id="a">x</section>', '<div class="dg x">x</div>', '<div class="dg" id="a">x</div>',
    '<div class="dg" style="color:red">x</div>', '<div class="dgs">x</div>'])
def test_the_page_check_refuses_every_class_and_attribute_outside_the_two_new_shapes(html):
    with pytest.raises(wiki_share.ShareError):
        boardfiles.check(html)


@pytest.mark.parametrize("html", ['<div class="dg"><section class="dg-0">x</section><section class="dg-23">y</section></div>',
                                  "<section>x</section>", '<section class="dg-9">x</section>'])
def test_the_page_check_accepts_the_grid_shapes(html):
    boardfiles.check(html)
