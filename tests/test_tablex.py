"""Tables and chart series out of untrusted documents (askdb/tablex.py): merged cells, headers, captions,
headings, caps and the safety limits. Every fixture is made here."""
import json
import re
import time
import zipfile

import pytest

from askdb import extract, tablex

W = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')


def _p(text, style=None):
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _tc(*paras, span=1, vmerge=None):
    pr = ""
    if span > 1 or vmerge is not None:
        pr = "<w:tcPr>" + (f'<w:gridSpan w:val="{span}"/>' if span > 1 else "")
        pr += ('<w:vMerge w:val="restart"/>' if vmerge == "restart" else "<w:vMerge/>" if vmerge else "") + "</w:tcPr>"
    return f"<w:tc>{pr}{''.join(_p(t) for t in paras) or '<w:p/>'}</w:tc>"


def _tr(*cells, header=False):
    pr = "<w:trPr><w:tblHeader/></w:trPr>" if header else ""
    return f"<w:tr>{pr}{''.join(cells)}</w:tr>"


def _docx(path, body, extra=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {W}><w:body>{body}</w:body></w:document>')
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return path


def test_docx_merged_cells_caption_heading(tmp_path):
    table = ("<w:tbl>"
             + _tr(_tc("핀"), _tc("전압", span=2), _tc("비고"))
             + _tr(_tc("VCC"), _tc("3.3"), _tc("V"), _tc("전원", "주의", vmerge="restart"))
             + _tr(_tc("GND"), _tc("0"), _tc("V"), _tc(vmerge=True))
             + "</w:tbl>")
    body = _p("전원 핀", "Heading1") + _p("표 1 핀 전압", "Caption") + table + _p("본문 이어짐")
    got = tablex.tables_of(_docx(tmp_path / "a.docx", body))
    assert len(got) == 1
    t = got[0]
    json.dumps(t, ensure_ascii=False)
    assert (t["origin"], t["kind"], t["locator"], t["page"]) == ("docx", "table", "표 1", None)
    assert t["caption"] == "표 1 핀 전압" and t["heading"] == "전원 핀"
    assert t["header"] == ["핀", "전압", "전압_2", "비고"]
    assert t["rows"] == [["VCC", "3.3", "V", "전원 / 주의"], ["GND", "0", "V", "전원 / 주의"]]
    assert (t["n_rows"], t["n_cols"], t["truncated"]) == (2, 4, False)


def test_docx_caption_after_table_and_tbl_header(tmp_path):
    table = ("<w:tbl>"
             + _tr(_tc("신호"), _tc("전압", span=2), header=True)
             + _tr(_tc(""), _tc("최소"), _tc("최대"), header=True)
             + _tr(_tc("RESET"), _tc("0.8"), _tc("2.0"))
             + "</w:tbl>")
    body = _p("개요", "제목 1") + table + _p("Table 2 levels") + _p("다음 문단")
    t, = tablex.tables_of(_docx(tmp_path / "b.docx", body))
    assert t["header"] == ["신호", "전압 / 최소", "전압 / 최대"]
    assert t["rows"] == [["RESET", "0.8", "2.0"]]
    assert t["caption"] == "Table 2 levels" and t["heading"] == "개요"


def test_layout_and_empty_tables_skipped_nested_folds(tmp_path):
    one_col = "<w:tbl>" + _tr(_tc("a")) + _tr(_tc("b")) + "</w:tbl>"
    empty = "<w:tbl>" + _tr(_tc(""), _tc("")) + _tr(_tc(""), _tc("")) + "</w:tbl>"
    header_only = "<w:tbl>" + _tr(_tc("x"), _tc("y")) + "</w:tbl>"
    inner = "<w:tbl>" + _tr(_tc("i1"), _tc("i2")) + _tr(_tc("i3"), _tc("i4")) + "</w:tbl>"
    nested = ("<w:tbl>" + _tr(_tc("k"), _tc("v"))
              + _tr(_tc("n"), f"<w:tc>{_p('앞')}{inner}{_p('뒤')}</w:tc>") + "</w:tbl>")
    got = tablex.tables_of(_docx(tmp_path / "c.docx", one_col + empty + header_only + nested))
    assert [t["locator"] for t in got] == ["표 4"]
    assert got[0]["rows"] == [["n", "앞 / i1 | i2 / i3 | i4 / 뒤"]]


def test_caps_rows_columns_cell(tmp_path):
    rows = "".join(_tr(_tc(str(i)), _tc("x")) for i in range(tablex.MAX_ROWS + 20))
    long = "<w:tbl>" + _tr(_tc("n"), _tc("긴 칸")) + _tr(_tc("1"), _tc("가" * 2000)) + "</w:tbl>"
    wide = "<w:tbl>" + _tr(*[_tc(f"c{i}") for i in range(tablex.MAX_COLS + 5)]) + _tr(*[_tc("1")] * 120) + "</w:tbl>"
    got = tablex.tables_of(_docx(tmp_path / "d.docx", f"<w:tbl>{_tr(_tc('a'), _tc('b'))}{rows}</w:tbl>{long}{wide}"))
    big, cell, broad = got
    assert big["n_rows"] == tablex.MAX_ROWS + 20 and len(big["rows"]) == tablex.MAX_ROWS and big["truncated"]
    assert len(cell["rows"][0][1]) == tablex.MAX_CELL and cell["truncated"]
    assert broad["n_cols"] == tablex.MAX_COLS and len(broad["header"]) == tablex.MAX_COLS and broad["truncated"]


def test_max_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(tablex, "MAX_TABLES", 3)
    table = "<w:tbl>" + _tr(_tc("a"), _tc("b")) + _tr(_tc("1"), _tc("2")) + "</w:tbl>"
    notes = []
    got = tablex.tables_of(_docx(tmp_path / "e.docx", table * 5), notes=notes)
    assert len(got) == 3 and notes == [tablex.NOTE_COUNT]


def test_doctype_part_refused(tmp_path):
    path = tmp_path / "x.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", '<!DOCTYPE d [<!ENTITY a "aaaa">]>'
                   f'<w:document {W}><w:body><w:tbl>{_tr(_tc("&a;"), _tc("b"))}{_tr(_tc("1"), _tc("2"))}</w:tbl>'
                   "</w:body></w:document>")
    notes = []
    assert tablex.tables_of(path, notes=notes) == []
    assert len(notes) == 1 and "DTD" in notes[0]


def test_unpacked_limit_stops(tmp_path, monkeypatch):
    table = "<w:tbl>" + _tr(_tc("a"), _tc("b")) + _tr(_tc("1"), _tc("2")) + "</w:tbl>"
    path = _docx(tmp_path / "bomb.docx", table + "<w:p/>" * 2_000_000)  # ~12 MB unpacked, small packed
    assert path.stat().st_size < 200_000
    monkeypatch.setattr(tablex, "MAX_UNPACKED", 100_000)
    notes = []
    assert tablex.tables_of(path, notes=notes) == []
    assert notes == [tablex.NOTE_SIZE]


def test_deadline_passed(tmp_path):
    table = "<w:tbl>" + _tr(_tc("a"), _tc("b")) + _tr(_tc("1"), _tc("2")) + "</w:tbl>"
    notes = []
    got = tablex.tables_of(_docx(tmp_path / "f.docx", table), deadline=time.monotonic() - 1, notes=notes)
    assert got == [] and notes == [tablex.NOTE_TIME]


def test_not_a_zip(tmp_path):
    pdf = tmp_path / "pdf.docx"
    pdf.write_bytes(b"%PDF-1.4 not a word file")
    notes = []
    assert tablex.tables_of(pdf, notes=notes) == [] and "zip" in notes[0]
    garbage = tmp_path / "drm.docx"  # first bytes fit no known format: treated as encrypted, like extract does
    garbage.write_bytes(bytes(range(256)) * 10)
    with pytest.raises(extract.Unreadable):
        tablex.tables_of(garbage)
    assert tablex.tables_of(tmp_path / "x.txt") == []


def test_broken_xml_and_bad_member_no_crash(tmp_path):
    path = tmp_path / "g.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document {W}><w:body><w:tbl><w:tr><w:tc><w:p><w:r><w:t>a<<<</w:t")
    assert tablex.tables_of(path, notes=[]) == []


# --- pptx -----------------------------------------------------------------------------------------------

def _pptx(path):
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    prs = Presentation()
    first = prs.slides.add_slide(prs.slide_layouts[5])
    first.shapes.title.text = "표지"
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "타이밍 표"
    shape = slide.shapes.add_table(4, 3, Inches(1), Inches(2), Inches(6), Inches(2))
    tab = shape.table
    for r, row in enumerate([["항목", "최소", "최대"], ["T1", "5", "10"], ["T2", "", ""], ["T3", "1", "2"]]):
        for c, value in enumerate(row):
            tab.cell(r, c).text = value
    tab.cell(2, 1).merge(tab.cell(2, 2))
    tab.cell(2, 1).text = "정의 안 됨"
    tab.cell(1, 0).merge(tab.cell(2, 0))
    third = prs.slides.add_slide(prs.slide_layouts[5])
    third.shapes.title.text = "매출"
    data = CategoryChartData()
    data.categories = ["1분기", "2분기", "3분기"]
    data.add_series("서울", (10, 20, 30))
    data.add_series("부산", (1.5, 2.5, 3.5))
    third.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(6), Inches(4), data)
    prs.save(path)
    return path


def test_pptx_table_and_chart(tmp_path):
    got = tablex.tables_of(_pptx(tmp_path / "s.pptx"))
    table, chart = got
    assert (table["origin"], table["page"], table["locator"], table["heading"]) == ("pptx", 2, "슬라이드 2 · 표 1", "타이밍 표")
    assert table["header"] == ["항목", "최소", "최대"]
    # python-pptx moves the text of merged cells into the first one (T1 / T2), which repeats down
    assert table["rows"] == [["T1 / T2", "5", "10"], ["T1 / T2", "정의 안 됨", "정의 안 됨"], ["T3", "1", "2"]]
    assert (chart["origin"], chart["kind"], chart["page"], chart["locator"]) == ("chart", "chart", 3, "슬라이드 3 · 차트 1")
    assert chart["heading"] == "매출"
    assert chart["header"] == ["항목", "서울", "부산"]
    assert chart["rows"] == [["1분기", "10", "1.5"], ["2분기", "20", "2.5"], ["3분기", "30", "3.5"]]


def test_xlsx_chart_only(tmp_path):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference

    wb = Workbook()
    ws = wb.active
    ws.title = "실적"
    for row in [["월", "매출", "비용"], ["1월", 10, 4], ["2월", 20, 8]]:
        ws.append(row)
    chart = BarChart()
    chart.title = "월별 실적"
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_col=3, max_row=3), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=3))
    ws.add_chart(chart, "E2")
    path = tmp_path / "b.xlsx"
    wb.save(path)
    # openpyxl writes references only; put the caches Excel would have written in place
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    name = next(n for n in parts if n.startswith("xl/charts/chart"))
    xml = parts[name].decode()
    names = iter(["매출", "비용"])
    values = iter([("10", "20"), ("4",)])
    xml = re.sub(r"</f></strRef></tx>", lambda m: f'</f><strCache><ptCount val="1"/><pt idx="0"><v>{next(names)}</v></pt>'
                 "</strCache></strRef></tx>", xml)
    xml = xml.replace("</f></numRef></cat>", '</f><strCache><ptCount val="2"/><pt idx="0"><v>1월</v></pt>'
                      '<pt idx="1"><v>2월</v></pt></strCache></numRef></cat>')
    xml = re.sub(r"</f></numRef></val>", lambda m: "</f><numCache>" + "".join(
        f'<pt idx="{i}"><v>{v}</v></pt>' for i, v in enumerate(next(values))) + "</numCache></numRef></val>", xml)
    parts[name] = xml.encode()
    with zipfile.ZipFile(path, "w") as z:
        for n, data in parts.items():
            z.writestr(n, data)
    notes = []
    t, = tablex.tables_of(path, notes=notes)
    assert (t["origin"], t["kind"], t["locator"], t["caption"], t["page"]) == ("chart", "chart", "실적 · 차트 1", "월별 실적", None)
    assert t["header"] == ["항목", "매출", "비용"]
    assert t["rows"] == [["1월", "10", "4"], ["2월", "20", ""]]


# --- hwpx -----------------------------------------------------------------------------------------------

HP = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"'


def _hc(text, col, row, cs=1, rs=1):
    return (f'<hp:tc><hp:subList><hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
            f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')


def test_hwpx_spans_caption_heading(tmp_path):
    tbl = ('<hp:tbl rowCnt="3" colCnt="3"><hp:caption side="TOP"><hp:subList><hp:p><hp:run><hp:t>표 2 레지스터</hp:t>'
           '</hp:run></hp:p></hp:subList></hp:caption>'
           f'<hp:tr>{_hc("이름", 0, 0)}{_hc("주소", 1, 0, cs=2)}</hp:tr>'
           f'<hp:tr>{_hc("CTRL", 0, 1, rs=2)}{_hc("0x00", 1, 1)}{_hc("RW", 2, 1)}</hp:tr>'
           f'<hp:tr>{_hc("0x04", 1, 2)}{_hc("RO", 2, 2)}</hp:tr></hp:tbl>')
    section = (f'<hs:sec {HP} xmlns:hs="x"><hp:p styleIDRef="2"><hp:run><hp:t>레지스터 맵</hp:t></hp:run></hp:p>'
               f'<hp:p><hp:run>{tbl}</hp:run></hp:p></hs:sec>')
    path = tmp_path / "h.hwpx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/header.xml", f'<hh:head {HP}><hh:styles><hh:style id="0" type="PARA" name="바탕글"/>'
                   '<hh:style id="2" type="PARA" name="개요 1" engName="Outline 1"/></hh:styles></hh:head>')
        z.writestr("Contents/section0.xml", section)
    t, = tablex.tables_of(path)
    assert (t["origin"], t["locator"], t["caption"], t["heading"]) == ("hwpx", "표 1", "표 2 레지스터", "레지스터 맵")
    assert t["header"] == ["이름", "주소", "주소_2"]
    assert t["rows"] == [["CTRL", "0x00", "RW"], ["CTRL", "0x04", "RO"]]


# --- html -----------------------------------------------------------------------------------------------

def test_html_tables():
    page = """<html><body><h1>문서</h1><h2>전기적 특성</h2>
    <table><caption>표 3 전압 범위</caption>
      <tr><th>항목</th><th colspan="2">전압</th></tr>
      <tr><td rowspan="2">VCC</td><td>3.0</td><td>3.6</td></tr>
      <tr><td>2.7</td><td>3.3<br>권장</td></tr>
      <tr><td>내부</td><td colspan="2"><table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table></td></tr>
    </table>
    <table><tr><td>레이아웃</td></tr><tr><td>한 열</td></tr></table>
    <figure><table><thead><tr><td>키</td><td></td></tr></thead><tbody><tr><td>k</td><td>v</td></tr></tbody></table>
      <figcaption>그림 속 표</figcaption></figure>
    </body></html>"""
    notes = []
    first, second = tablex.html_tables(page, notes)
    json.dumps(first, ensure_ascii=False)
    assert (first["origin"], first["locator"], first["caption"], first["heading"]) == ("html", "표 1", "표 3 전압 범위", "전기적 특성")
    assert first["header"] == ["항목", "전압", "전압_2"]
    assert first["rows"] == [["VCC", "3.0", "3.6"], ["VCC", "2.7", "3.3 / 권장"],
                             ["내부", "a | b / c | d", "a | b / c | d"]]
    assert (first["n_rows"], first["n_cols"]) == (3, 3)
    assert (second["locator"], second["caption"], second["header"]) == ("표 3", "그림 속 표", ["키", "열 2"])
    assert notes == []


def test_html_caps():
    rows = "".join(f"<tr><td>{i}</td><td>{'x' * (1000 if i == 0 else 1)}</td></tr>" for i in range(tablex.MAX_ROWS + 80))
    t, = tablex.html_tables(f"<table><tr><th>n</th><th>v</th></tr>{rows}</table>")
    assert t["n_rows"] == tablex.MAX_ROWS + 80 and len(t["rows"]) == tablex.MAX_ROWS and t["truncated"]
    assert len(t["rows"][0][1]) == tablex.MAX_CELL
