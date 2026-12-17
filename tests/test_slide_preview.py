"""askdb/slide_preview.py: a deck plan drawn with Pillow (no PowerPoint here)."""
import io
import os

from PIL import Image

from askdb import slide_preview as sp


def run(text, size=18, color="1F2937", bold=False):
    return {"text": text, "size": size, "color": color, "bold": bold, "italic": False, "mono": False}


def para(*runs, align="left", bullet=None, level=0, after=0):
    return {"runs": list(runs), "align": align, "level": level, "bullet": bullet, "space_after": after,
            "line_spacing": 1.2}


def text_el(x, y, w, h, paras, **kw):
    el = {"kind": "text", "x": x, "y": y, "w": w, "h": h, "name": "t", "paras": paras, "fill": None,
          "line": None, "anchor": "top", "inset": .05, "wrap": True}
    el.update(kw)
    return el


def shape_el(shape, x, y, w, h, fill, **kw):
    el = {"kind": "shape", "shape": shape, "x": x, "y": y, "w": w, "h": h, "name": shape, "fill": fill,
          "line": "1F2937", "line_w": 1, "dash": None, "paras": [], "anchor": "middle", "inset": .05,
          "id": shape}
    el.update(kw)
    return el


def chart_el(kind, x, y, w, h):
    series = [{"name": "매출", "values": [12, 18, 9, 22], "color": "2F6FEB", "xv": [1, 2, 3, 4]},
              {"name": "비용", "values": [7, 11, None, 14], "color": "F59E0B", "xv": [1.5, 2.5, 3, 4.5]}]
    if kind in ("pie", "donut"):
        series = series[:1]
    return {"kind": "chart", "x": x, "y": y, "w": w, "h": h, "name": kind,
            "chart": {"type": kind, "title": f"{kind} 차트", "categories": ["1분기", "2분기", "3분기", "4분기"],
                      "series": series, "number_format": "#,##0", "labels": True, "legend": True,
                      "x_title": "", "y_title": "억 원", "ink": "1F2937", "muted": "6B7280", "grid": "E5E7EB"}}


def picture_bytes():
    img = Image.new("RGB", (200, 100), (0, 160, 80))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


TITLE = text_el(.6, .4, 12, .9, [para(run("분기 매출 요약 — 전년 대비 증가", 32, "111111", True))])


def make_plan():
    cell = lambda t, fill="FFFFFF", bold=False: {"paras": [para(run(t, 12, "111111", bold))], "fill": fill,
                                                 "anchor": "middle", "inset": .05}
    table = {"kind": "table", "x": .6, "y": 1.6, "w": 6, "h": 2, "name": "tbl", "cols": [2, 2, 2],
             "rows": [.5, .5, .5, .5], "header_rows": 1, "line": "9CA3AF",
             "cells": [[cell("지역", "DBEAFE", True), cell("매출", "DBEAFE", True), cell("비중", "DBEAFE", True)],
                       [cell("서울"), cell("1,234"), cell("41%")],
                       [cell("부산"), cell("880"), cell("29%")],
                       [cell("대구"), cell("910"), cell("30%")]]}
    group = {"kind": "group", "x": 7, "y": 1.6, "w": 6, "h": 5, "name": "diagram", "children": [
        shape_el("rect", 7.2, 1.8, 1.6, .9, "FDE68A", paras=[para(run("수집", 14), align="center")]),
        shape_el("roundRect", 9.6, 1.8, 1.6, .9, "BBF7D0", radius=.15),
        shape_el("ellipse", 7.2, 3.2, 1.6, .9, "BFDBFE"),
        shape_el("diamond", 9.6, 3.2, 1.6, .9, "FBCFE8"),
        shape_el("can", 11.4, 1.8, 1.2, 1.4, "DDD6FE"),
        shape_el("foldedCorner", 7.2, 4.6, 1.6, .9, "FED7AA"),
        shape_el("parallelogram", 9.6, 4.6, 1.6, .9, "CFFAFE", dash="dash"),
        shape_el("pill", 11.4, 4.6, 1.4, .6, "E5E7EB", dash="dot"),
        {"kind": "connector", "x": 8.8, "y": 2.25, "w": .8, "h": 0, "name": "c1",
         "points": [[8.8, 2.25], [9.6, 2.25]], "begin": ["rect", "right"], "end": ["roundRect", "left"],
         "color": "374151", "width": 1.5, "dash": None, "head": False, "tail": True},
        {"kind": "connector", "x": 8, "y": 2.7, "w": 2.4, "h": 1.9, "name": "c2",
         "points": [[8, 2.7], [8, 3.0], [10.4, 3.0], [10.4, 3.2]], "begin": None, "end": None,
         "color": "DC2626", "width": 1, "dash": "dash", "head": True, "tail": True},
    ]}
    overflow = text_el(.6, 4.2, 2.0, .5, [para(run("이 상자에는 들어갈 수 없을 만큼 아주 긴 한국어 문장이 들어 있습니다 " * 3, 14))],
                       name="overflow")
    bullets = text_el(.6, 5.0, 6, 1.6, [para(run("첫 번째 항목 ", 14), run("강조", 14, "DC2626", True), bullet="•"),
                                        para(run("하위 항목", 12), bullet="–", level=1, after=6),
                                        para(run("오른쪽 정렬", 12), align="right")],
                      anchor="bottom", fill="F9FAFB", line="D1D5DB")
    line = {"kind": "line", "x": .6, "y": 7.0, "w": 12, "h": 0, "name": "rule", "x1": .6, "y1": 7.0, "x2": 12.6,
            "y2": 7.0, "color": "9CA3AF", "width": .75, "dash": None, "head": False, "tail": False}
    s1 = {"layout": "title_body", "title": "요약", "number": 1, "notes": "", "footer": None,
          "elements": [TITLE, table, group, overflow, bullets, line]}
    charts = []
    kinds = ["bar", "hbar", "stacked", "line", "area", "pie", "donut", "scatter"]
    for i, k in enumerate(kinds):
        r, c = divmod(i, 4)
        charts.append(chart_el(k, .4 + c * 3.2, 1.4 + r * 3, 3.1, 2.9))
    s2 = {"layout": "charts", "title": "차트", "number": 2, "notes": "", "footer": None,
          "elements": [dict(TITLE, paras=[para(run("차트 여덟 종류", 32, "111111", True))])] + charts}
    pic = {"kind": "picture", "x": 4, "y": 2, "w": 4, "h": 2, "name": "pic", "data": picture_bytes(), "ext": "png",
           "px": [200, 100]}
    s3 = {"layout": "picture", "title": "그림", "number": 3, "notes": "", "footer": None, "elements": [TITLE, pic]}
    return {"size": [13.333, 7.5], "theme": "light", "palette": {"paper": "FFFFFF"}, "title": "시험 덱",
            "slides": [s1, s2, s3]}


def px(img, x_in, y_in, dpi=96):
    return img.convert("RGB").getpixel((int(x_in * dpi), int(y_in * dpi)))


def near(a, b, tol=14):
    return all(abs(p - q) <= tol for p, q in zip(a, b))


def test_size_title_and_fills():
    plan = make_plan()
    imgs = [sp.render_slide(plan, s) for s in plan["slides"]]
    assert all(i.size == (1280, 720) for i in imgs)
    # the title band has dark (text) pixels
    band = imgs[0].convert("L").crop((int(.6 * 96), int(.4 * 96), int(12.6 * 96), int(1.3 * 96)))
    assert band.getextrema()[0] < 80
    # a filled shape shows its colour at its centre (the roundRect, no text in it)
    assert near(px(imgs[0], 10.4, 2.25), (0xBB, 0xF7, 0xD0))
    assert near(px(imgs[0], 8.0, 3.65), (0xBF, 0xDB, 0xFE))      # ellipse
    # the picture shows its pixels
    assert near(px(imgs[2], 6, 3), (0, 160, 80))
    # a table header cell fill
    assert near(px(imgs[0], .7, 1.65), (0xDB, 0xEA, 0xFE))


def test_overflow_box_is_outlined_red():
    plan = make_plan()
    img = sp.render_slide(plan, plan["slides"][0]).convert("RGB")
    # left edge of the overflowing box (x = .6 in), halfway down it
    edge = [img.getpixel((int(.6 * 96) + d, int(4.45 * 96))) for d in range(-2, 3)]
    assert any(p[0] > 200 and p[1] < 80 and p[2] < 110 for p in edge)
    # a box that fits is not outlined: the title's left edge
    edge = [img.getpixel((int(.6 * 96) + d, int(.85 * 96))) for d in range(-2, 3)]
    assert not any(p[0] > 200 and p[1] < 80 and p[2] < 110 for p in edge)


def test_png_bytes_and_paper():
    plan = make_plan()
    plan["palette"]["paper"] = "102030"
    img = Image.open(io.BytesIO(sp.render_png(plan, plan["slides"][2])))
    assert img.size == (1280, 720)
    assert near(img.convert("RGB").getpixel((5, 700)), (0x10, 0x20, 0x30), 2)


def test_contact_sheet_deterministic():
    plan = make_plan()
    a, b = sp.contact_sheet(plan), sp.contact_sheet(plan)
    assert a.size == (24 + 3 * (640 + 24), 48 + 1 * (360 + 26 + 24) + 12)
    assert a.tobytes() == b.tobytes()


def test_write_previews(tmp_path):
    plan = make_plan()
    paths = sp.write_previews(plan, tmp_path)
    names = [os.path.basename(p) for p in paths]
    assert names == ["slide-01.png", "slide-02.png", "slide-03.png", "contact.png"]
    for p in paths:
        assert os.path.getsize(p) > 0
    assert Image.open(paths[0]).size == (1280, 720)
    again = sp.write_previews(plan, tmp_path / "again")
    assert [open(p, "rb").read() for p in paths] == [open(p, "rb").read() for p in again]
