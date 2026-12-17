"""askdb.pptx_check: a clean deck passes both checks; each kind of damage is found and named."""
import io
import re
import time
import zipfile

import pytest
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.util import Inches, Pt

from askdb import pptx_check


def _png() -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (30, 80, 140)).save(buf, "PNG")
    buf.seek(0)
    return buf


def _run(frame, text, size, color="1F2937"):
    run = frame.paragraphs[0].add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor.from_string(color)
    return run


def add_slide(prs, *, glue=True, pic_descr=True, title_first=True, tiny=False, offslide=False,
              overflow=False, low_contrast=False, dup_id=False, loose_dg=False):
    s = prs.slides.add_slide(prs.slide_layouts[5])          # Title Only
    s.shapes.title.text = "분기 매출 요약"
    tb = s.shapes.add_textbox(Inches(7 if offslide else 0.5), Inches(1.7), Inches(4), Inches(1))
    tb.name = "body"
    _run(tb.text_frame, "매출이 전 분기보다 12% 늘었다.", 8 if tiny else 18, "D9D9D9" if low_contrast else "1F2937")
    if overflow:
        small = s.shapes.add_textbox(Inches(0.5), Inches(2.75), Inches(1.5), Inches(0.2))
        small.name = "small"
        small.text_frame.word_wrap = True
        _run(small.text_frame, "이번 분기에는 서울과 부산 지역의 매출이 크게 늘었고 대구는 줄었습니다. " * 3, 14)

    table = s.shapes.add_table(2, 2, Inches(5), Inches(1.7), Inches(4.5), Inches(1.5)).table
    for r, row in enumerate([["지역", "매출"], ["서울", "1,200"]]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value

    data = CategoryChartData()
    data.categories = ["10월", "11월", "12월"]
    data.add_series("매출", (80, 120, 155))
    chart = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.5), Inches(3.0), Inches(4), Inches(2.5), data)
    chart._element.nvGraphicFramePr.cNvPr.set("descr", "월별 매출 막대 차트")

    pic = s.shapes.add_picture(_png(), Inches(5), Inches(3.5), Inches(2), Inches(1.5))
    if pic_descr:
        pic._element.nvPicPr.cNvPr.set("descr", "지역 지도")

    grp = s.shapes.add_group_shape()
    grp.name = "dg:diagram"
    boxes = []
    for i, x in enumerate((7.2, 8.6)):
        box = grp.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(3.5), Inches(0.9), Inches(0.6))
        box.fill.solid()
        box.fill.fore_color.rgb = RGBColor.from_string("1F4E79")
        _run(box.text_frame, "AB"[i], 14, "FFFFFF")
        boxes.append(box)
    conn = grp.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(8.1), Inches(3.8), Inches(8.6), Inches(3.8))
    if glue:
        conn.begin_connect(boxes[0], 3)
        conn.end_connect(boxes[1], 1)
    grp._element.nvGrpSpPr.cNvPr.set("descr", "A에서 B로")
    if loose_dg:
        loose = s.shapes.add_shape(MSO_SHAPE.OVAL, Inches(8), Inches(5.5), Inches(0.5), Inches(0.5))
        loose.name = "dg:stray"

    if dup_id:
        tb._element.nvSpPr.cNvPr.set("id", s.shapes.title._element.nvSpPr.cNvPr.get("id"))
    if not title_first:
        title = s.shapes.title._element
        tree = title.getparent()
        tree.remove(title)
        tree.append(title)
    return s


def deck(**opts) -> bytes:
    prs = Presentation()
    add_slide(prs, **opts)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def rezip(data: bytes, *, drop=(), edit=None) -> bytes:
    """A copy of the package without the members in `drop`, with edit(name, bytes) -> bytes applied."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            if info.filename in drop:
                continue
            blob = src.read(info.filename)
            if edit:
                blob = edit(info.filename, blob)
            dst.writestr(info.filename, blob)
    return out.getvalue()


def has(problems, *patterns):
    return all(any(re.search(p, msg) for msg in problems) for p in patterns)


@pytest.fixture(scope="module")
def clean():
    return deck()


def test_clean_deck_passes_both(clean):
    assert pptx_check.validate_package(clean) == []
    assert pptx_check.check_geometry(clean) == []


def test_inspect_lists_kinds_bounds_and_sizes(clean):
    (slide,) = pptx_check.inspect(clean)
    assert slide["layout"] == "Title Only"
    kinds = {s["name"]: s for s in slide["shapes"]}
    assert slide["shapes"][0]["kind"] == "placeholder" and slide["shapes"][0]["font_sizes"] == [44.0]
    assert kinds["body"]["kind"] == "textbox" and kinds["body"]["font_sizes"] == [18.0]
    table = next(s for s in slide["shapes"] if s["kind"] == "table")
    assert (table["rows"], table["cols"]) == (2, 2) and table["font_sizes"] == [18.0]
    chart = next(s for s in slide["shapes"] if s["kind"] == "chart")
    assert chart["chart_type"] == "COLUMN_CLUSTERED"
    group = kinds["dg:diagram"]
    assert [c["kind"] for c in group["children"]] == ["autoshape", "autoshape", "connector"]
    assert group["children"][0]["bounds"] == {"left": 7.2, "top": 3.5, "width": 0.9, "height": 0.6}
    assert next(s for s in slide["shapes"] if s["kind"] == "picture")["bounds"]["left"] == 5.0


def test_group_child_transform_scales_children():
    prs = Presentation()
    s = add_slide(prs)
    grp = next(sh for sh in s.shapes if sh.name == "dg:diagram")
    xfrm = grp._element.grpSpPr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}xfrm")
    ext = xfrm.find("{http://schemas.openxmlformats.org/drawingml/2006/main}ext")
    ext.set("cx", str(int(ext.get("cx")) // 2))            # the group drawn at half width
    buf = io.BytesIO()
    prs.save(buf)
    (slide,) = pptx_check.inspect(buf.getvalue())
    group = next(sh for sh in slide["shapes"] if sh["name"] == "dg:diagram")
    first, second = group["children"][:2]
    assert first["bounds"]["left"] == 7.2 and first["bounds"]["width"] == pytest.approx(0.45, abs=.002)
    assert second["bounds"]["left"] == pytest.approx(7.2 + 1.4 / 2, abs=.002)


def test_shape_off_the_slide():
    problems = pptx_check.check_geometry(deck(offslide=True))
    assert has(problems, r"slide 1: shape 'body' extends past the right edge by 1\.00 in")


def test_tiny_run():
    assert has(pptx_check.check_geometry(deck(tiny=True)), r"slide 1: 8 pt text '매출이.*' in 'body' is below 12 pt")


def test_overflowing_korean_text():
    assert has(pptx_check.check_geometry(deck(overflow=True)), r"text in 'small' needs about .* \(overflow\)")


def test_low_contrast():
    assert has(pptx_check.check_geometry(deck(low_contrast=True)),
               r"'body' has contrast 1\.\d+:1 \(D9D9D9 on FFFFFF\), below 4\.5:1")


def test_duplicate_shape_id():
    assert has(pptx_check.validate_package(deck(dup_id=True)), r"ppt/slides/slide1\.xml: duplicate shape id \d+")


def test_missing_relationship_target(clean):
    media = next(n for n in zipfile.ZipFile(io.BytesIO(clean)).namelist() if n.startswith("ppt/media/"))
    problems = pptx_check.validate_package(rezip(clean, drop={media}))
    assert has(problems, r"slide1\.xml\.rels: relationship rId\d+ target .*image.* does not exist")


def test_missing_content_type(clean):
    edit = lambda name, blob: (re.sub(rb'<Override PartName="/ppt/slides/slide1\.xml"[^>]*/>', b"", blob)
                               if name == "[Content_Types].xml" else blob)
    assert has(pptx_check.validate_package(rezip(clean, edit=edit)), r"ppt/slides/slide1\.xml: no content type")


def test_unglued_connector():
    assert has(pptx_check.check_geometry(deck(glue=False)),
               r"connector 'Connector \d+' \(in group 'dg:diagram'\) is not glued at its start and end")


def test_loose_diagram_shape():
    assert has(pptx_check.check_geometry(deck(loose_dg=True)), r"diagram shape 'dg:stray' is not inside a dg: group")


def test_picture_without_alt_text():
    assert has(pptx_check.check_geometry(deck(pic_descr=False)), r"slide 1: picture 'Picture \d+' has no alt text")


def test_chart_workbook_removed(clean):
    book = next(n for n in zipfile.ZipFile(io.BytesIO(clean)).namelist() if n.startswith("ppt/embeddings/"))
    problems = pptx_check.validate_package(rezip(clean, drop={book}))
    assert has(problems, r"ppt/charts/chart\d+\.xml: chart workbook .* is missing")


def test_title_not_first():
    assert has(pptx_check.check_geometry(deck(title_first=False)), r"title 'Title 1' is shape \d+ in reading order")


def test_not_a_zip_and_broken_xml(clean):
    assert has(pptx_check.validate_package(b"nope"), r"not a valid zip")
    broken = rezip(clean, edit=lambda n, b: b[:-20] if n == "ppt/slides/slide1.xml" else b)
    assert has(pptx_check.validate_package(broken), r"ppt/slides/slide1\.xml: not well-formed XML")


def test_overlap_rules():
    prs = Presentation()
    s = add_slide(prs)
    over = s.shapes.add_textbox(Inches(0.6), Inches(1.8), Inches(2), Inches(0.5))
    over.name = "stamp"
    _run(over.text_frame, "주의", 14)
    band = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(6.8), Inches(10), Inches(0.7))
    band.name = "bg:band"
    band.fill.background()
    buf = io.BytesIO()
    prs.save(buf)
    data = buf.getvalue()
    assert has(pptx_check.check_geometry(data), r"shapes 'body' and 'stamp' overlap by 1\.00 in²")
    assert not any("bg:band" in p for p in pptx_check.check_geometry(data))
    assert pptx_check.check_geometry(data, allow_overlap=lambda i, a, b: True) == []


def test_text_hidden_under_a_later_shape():
    prs = Presentation()
    s = add_slide(prs)
    cover = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.4), Inches(1.6), Inches(4.2), Inches(1.2))
    cover.name = "bg:cover"
    assert has(pptx_check.check_geometry(_save(prs)), r"text in 'body' is hidden under 'bg:cover'")


def _save(prs) -> bytes:
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_forty_slides_are_fast():
    prs = Presentation()
    for _ in range(40):
        add_slide(prs)
    data = _save(prs)
    started = time.perf_counter()
    assert pptx_check.validate_package(data) == []
    assert pptx_check.check_geometry(data) == []
    assert time.perf_counter() - started < 4      # well under 2 s on this Mac; slack for a busy CI
