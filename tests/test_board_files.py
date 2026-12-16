"""The dashboard as files (design-ask-dashboard §B6): workbook, presentation, page."""
import io
import re
import zipfile

from pptx import Presentation

from askdb import boardfiles, dashboard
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
        assert c.get(BOARD + "/export.xlsx").status_code == 409  # a sync: no file of half-computed cards
        c.app.state.hubs["shop"].sync["running"] = False
