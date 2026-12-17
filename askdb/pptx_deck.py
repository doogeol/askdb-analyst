"""The .pptx writer of a deck plan (askdb/slide_plan.py), with python-pptx.

The file carries a real design system a person can restyle in PowerPoint: the theme's colours and fonts come from
look.json (slide_theme), the master holds the title/body/footer styles, and the eleven slide layouts (제목, 구역
제목, 제목 및 내용, 두 단, 제목 및 표, 제목 및 차트, 제목 및 다이어그램, 핵심 지표, 인용·강조, 그림 및 설명,
부록·출처) have placeholders that the slides fill. Tables, charts and pictures go into their placeholders; diagrams
are groups of native shapes whose connectors are glued to connection sites (stCxn/endCxn), so they stay connected
when someone moves a box. Every run names its Latin, East Asian and complex-script face (a:latin, a:ea, a:cs) so
Korean never falls back to a wrong font.

`write(plan)` gives the bytes; the same plan gives the same bytes (fixed zip times, fixed document dates from the
answer's date, fixed workbook dates inside the charts), so tests can compare files.
"""
from __future__ import annotations

import copy
import datetime as dt
import io
import re
import zipfile

from lxml import etree

from . import look, slide_theme as T

EMU = 914400
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
A, P = "{%s}" % NS["a"], "{%s}" % NS["p"]
RT_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
NO_STYLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"   # 스타일 없음, 표 눈금 없음
PRESET = {"rect": "rect", "roundRect": "roundRect", "ellipse": "ellipse", "diamond": "diamond", "can": "can",
          "foldedCorner": "foldedCorner", "parallelogram": "parallelogram", "pill": "roundRect",
          "predefined": "flowChartPredefinedProcess"}
# Connection sites of the presets: rect-like shapes number top, left, bottom, right; an ellipse has eight.
SITES = {"top": 0, "left": 1, "bottom": 2, "right": 3}
ELLIPSE_SITES = {"top": 0, "left": 2, "bottom": 4, "right": 6}
_BAD = re.compile("[\x00-\x08\x0b-\x1f\ud800-\udfff￾￿]")


def emu(inches: float) -> int:
    return int(round(inches * EMU))


def _clean(text) -> str:
    return _BAD.sub(" ", str(text))


def _el(tag: str, attrs: dict | None = None, *children) -> etree._Element:
    from pptx.oxml.xmlchemy import OxmlElement   # python-pptx's element classes, so its own code can walk them

    node = OxmlElement(tag)
    for key, value in (attrs or {}).items():
        node.set(key, str(value))
    for child in children:
        if child is not None:
            node.append(child)
    return node


def _solid(colour: str) -> etree._Element:
    return _el("a:solidFill", None, _el("a:srgbClr", {"val": colour}))


def _scheme(name: str) -> etree._Element:
    return _el("a:solidFill", None, _el("a:schemeClr", {"val": name}))


def _fonts(rpr: etree._Element, mono: bool = False, major: bool = False) -> None:
    """a:latin, a:ea, a:cs in that order (after fills), all named: Hangul takes 맑은 고딕 (charset 129)."""
    for tag in ("a:latin", "a:ea", "a:cs", "a:sym"):
        old = rpr.find(tag.replace("a:", A))
        if old is not None:
            rpr.remove(old)
    latin = T.FONT_MONO if mono else ("+mj-lt" if major else T.FONT_LATIN)
    rpr.append(_el("a:latin", {"typeface": latin}))
    rpr.append(_el("a:ea", {"typeface": T.FONT_EA, "charset": "-127"} if not major else {"typeface": "+mj-ea"}))
    rpr.append(_el("a:cs", {"typeface": T.FONT_MONO if mono else T.FONT_CS}))


# ---- theme, master, layouts -----------------------------------------------------------------------------------

def _theme_xml(blob: bytes, template: str) -> bytes:
    root = etree.fromstring(blob)
    root.set("name", f"askdb {T.TEMPLATES.get(template, '밝은 테마')}")
    elements = root.find(A + "themeElements")
    scheme = elements.find(A + "clrScheme")
    scheme.set("name", f"askdb {template}")
    for child in list(scheme):
        scheme.remove(child)
    for key, value in T.theme_colours(template).items():
        scheme.append(_el(f"a:{key}", None, _el("a:srgbClr", {"val": value})))
    fonts = elements.find(A + "fontScheme")
    fonts.set("name", "askdb 맑은 고딕")
    for which in ("majorFont", "minorFont"):
        node = fonts.find(A + which)
        for child in list(node):
            node.remove(child)
        node.append(_el("a:latin", {"typeface": T.FONT_LATIN}))
        node.append(_el("a:ea", {"typeface": T.FONT_EA}))
        node.append(_el("a:cs", {"typeface": T.FONT_CS}))
        node.append(_el("a:font", {"script": "Hang", "typeface": T.FONT_EA}))
        node.append(_el("a:font", {"script": "Jpan", "typeface": "Yu Gothic"}))
        node.append(_el("a:font", {"script": "Hans", "typeface": "Microsoft YaHei"}))
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _lvl(level: int, size: float, colour_scheme: str = "tx1", bullet: str | None = None, bold: bool = False,
         mar_l: float = 0.0, indent: float = 0.0, after: float = 6, major: bool = False, align: str = "l",
         line: int | None = None) -> etree._Element:
    ppr = _el(f"a:lvl{level}pPr", {"marL": emu(mar_l), "indent": emu(indent), "algn": align, "defTabSz": emu(0.5),
                                   "rtl": "0", "eaLnBrk": "1", "latinLnBrk": "1", "hangingPunct": "1"})
    if line:
        ppr.append(_el("a:lnSpc", None, _el("a:spcPct", {"val": line})))
    ppr.append(_el("a:spcBef", None, _el("a:spcPts", {"val": 0})))
    ppr.append(_el("a:spcAft", None, _el("a:spcPts", {"val": int(after * 100)})))
    if bullet:
        ppr.append(_el("a:buClr", None, _el("a:schemeClr", {"val": "accent1" if level == 1 else "tx2"})))
        ppr.append(_el("a:buFont", {"typeface": "Arial"}))
        ppr.append(_el("a:buChar", {"char": bullet}))
    else:
        ppr.append(_el("a:buNone"))
    rpr = _el("a:defRPr", {"lang": "ko-KR", "altLang": "en-US", "sz": int(size * 100), "b": "1" if bold else "0",
                           "kern": "1200"})
    rpr.append(_scheme(colour_scheme))
    if major:
        rpr.append(_el("a:latin", {"typeface": "+mj-lt"}))
        rpr.append(_el("a:ea", {"typeface": "+mj-ea"}))
        rpr.append(_el("a:cs", {"typeface": "+mj-cs"}))
    else:
        rpr.append(_el("a:latin", {"typeface": "+mn-lt"}))
        rpr.append(_el("a:ea", {"typeface": "+mn-ea"}))
        rpr.append(_el("a:cs", {"typeface": "+mn-cs"}))
    ppr.append(rpr)
    return ppr


def _txstyles() -> etree._Element:
    title = _el("p:titleStyle", None, _lvl(1, T.SIZE["title"], "tx1", bold=True, after=0, major=True, line=90000))
    body = _el("p:bodyStyle", None,
               _lvl(1, T.SIZE["body"], "tx1", "•", mar_l=0.25, indent=-0.25, after=8),
               _lvl(2, T.SIZE["body_min"], "tx2", "–", mar_l=0.6, indent=-0.25, after=4),
               _lvl(3, 14, "tx2", "–", mar_l=0.95, indent=-0.25, after=4))
    for level in range(4, 10):
        body.append(_lvl(level, 14, "tx2", None, mar_l=0.95, after=4))
    other = _el("p:otherStyle", None, _lvl(1, T.SIZE["body"], "tx1", after=0))
    return _el("p:txStyles", None, title, body, other)


def _ph_sp(ident: int, name: str, kind: str, idx: int, box, size: float | None = None, colour: str | None = None,
           anchor: str = "t", prompt: str = "", bullet: bool | None = None, align: str = "l", bold: bool | None = None,
           autofit: bool = True) -> etree._Element:
    x, y, w, h = box
    ph_attrs = {"type": kind} if kind != "body" or idx == 1 and False else {"type": kind}
    if idx:
        ph_attrs["idx"] = idx
    if kind in ("ftr", "sldNum", "dt"):
        ph_attrs["sz"] = "quarter"
    nv = _el("p:nvSpPr", None, _el("p:cNvPr", {"id": ident, "name": name}),
             _el("p:cNvSpPr", None, _el("a:spLocks", {"noGrp": "1"})), _el("p:nvPr", None, _el("p:ph", ph_attrs)))
    sppr = _el("p:spPr", None, _el("a:xfrm", None, _el("a:off", {"x": emu(x), "y": emu(y)}),
                                   _el("a:ext", {"cx": emu(w), "cy": emu(h)})),
               _el("a:prstGeom", {"prst": "rect"}, _el("a:avLst")))
    body = _el("a:bodyPr", {"vert": "horz", "wrap": "square", "lIns": 0, "tIns": 0, "rIns": 0, "bIns": 0,
                            "rtlCol": "0", "anchor": anchor})
    body.append(_el("a:normAutofit") if autofit else _el("a:noAutofit"))
    lst = _el("a:lstStyle")
    if size is not None or colour is not None or bullet is not None or align != "l" or bold is not None:
        ppr = _el("a:lvl1pPr", {"algn": align, **({"marL": 0, "indent": 0} if bullet is False else {})})
        if bullet is False:
            ppr.append(_el("a:buNone"))
        rpr = _el("a:defRPr", {k: v for k, v in (("sz", int(size * 100) if size else None),
                                                 ("b", ("1" if bold else "0") if bold is not None else None)) if v is not None})
        if colour:
            rpr.append(_scheme(colour) if colour in ("tx1", "tx2", "bg1", "bg2", "accent1") else _solid(colour))
        ppr.append(rpr)
        lst.append(ppr)
    paragraph = _el("a:p")
    if kind == "sldNum":
        fld = _el("a:fld", {"id": "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}", "type": "slidenum"},
                  _el("a:rPr", {"lang": "ko-KR"}))
        t = _el("a:t")
        t.text = "‹#›"
        fld.append(t)
        paragraph.append(fld)
    elif prompt:
        run = _el("a:r", None, _el("a:rPr", {"lang": "ko-KR", "altLang": "en-US"}))
        t = _el("a:t")
        t.text = prompt
        run.append(t)
        paragraph.append(run)
    paragraph.append(_el("a:endParaRPr", {"lang": "ko-KR", "altLang": "en-US"}))
    return _el("p:sp", None, nv, sppr, _el("p:txBody", None, body, lst, paragraph))


def _rule_sp(ident: int, x, y, w, h, colour_scheme="accent1", name="강조선") -> etree._Element:
    nv = _el("p:nvSpPr", None, _el("p:cNvPr", {"id": ident, "name": name}), _el("p:cNvSpPr"), _el("p:nvPr", {"userDrawn": "1"}))
    sppr = _el("p:spPr", None, _el("a:xfrm", None, _el("a:off", {"x": emu(x), "y": emu(y)}),
                                   _el("a:ext", {"cx": emu(w), "cy": emu(h)})),
               _el("a:prstGeom", {"prst": "rect"}, _el("a:avLst")), _solid(colour_scheme), _el("a:ln", None, _el("a:noFill")))
    return _el("p:sp", None, nv, sppr)


def _tree(element: etree._Element) -> etree._Element:
    tree = element.find(f"{P}cSld/{P}spTree")
    for child in list(tree)[2:]:
        tree.remove(child)
    return tree


PROMPTS = {"title": "제목을 입력하세요", "ctrTitle": "발표 제목", "subTitle": "부제목", "body": "내용을 입력하세요",
           "tbl": "표", "chart": "차트", "pic": "그림"}


def _setup(prs, template: str, accent: str) -> dict:
    """Theme colours and fonts, the master's styles and the eleven layouts; returns layout name -> layout."""
    master = prs.slide_master
    theme = master.part.part_related_by(RT_THEME)
    theme._blob = _theme_xml(theme.blob, template)
    m = master._element
    csld = m.find(P + "cSld")
    csld.set("name", "askdb")
    bg = csld.find(P + "bg")
    if bg is not None:
        csld.remove(bg)
    csld.insert(0, _el("p:bg", None, _el("p:bgPr", None, _scheme("bg1"), _el("a:effectLst"))))
    clrmap = m.find(P + "clrMap")
    pairs = ({"bg1": "dk1", "tx1": "lt1", "bg2": "dk2", "tx2": "lt2"} if template == "dark"
             else {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"})
    for key, value in pairs.items():
        clrmap.set(key, value)
    tree = _tree(m)
    tree.append(_ph_sp(2, "제목 개체 틀", "title", 0, (T.MARGIN, T.TITLE_Y, T.CONTENT_W, T.TITLE_H), anchor="b"))
    tree.append(_ph_sp(3, "텍스트 개체 틀", "body", 1, (T.MARGIN, T.BODY_Y, T.CONTENT_W, T.BODY_H)))
    tree.append(_ph_sp(4, "바닥글 개체 틀", "ftr", 11, T.FOOTER["ftr"], T.SIZE["foot"], "tx2", "ctr", bullet=False,
                       autofit=False))
    tree.append(_ph_sp(5, "슬라이드 번호 개체 틀", "sldNum", 12, T.FOOTER["sldNum"], T.SIZE["foot"], "tx2", "ctr",
                       bullet=False, align="r", autofit=False))
    old = m.find(P + "txStyles")
    if old is not None:
        m.replace(old, _txstyles())
    layouts = {}
    names = list(T.LAYOUTS)
    for layout, name in zip(prs.slide_layouts, names):
        spec = T.LAYOUTS[name]
        el = layout._element
        el.set("type", spec["type"])
        el.set("preserve", "1")
        el.find(P + "cSld").set("name", spec["label"])
        tree = _tree(el)
        ident = 2
        for kind, idx, x, y, w, h in spec["placeholders"]:
            extra = {}
            if name == "title" and kind == "ctrTitle":
                extra = {"size": T.SIZE["cover"], "anchor": "b"}
            elif name == "title" and kind == "subTitle":
                extra = {"size": T.SIZE["body"], "colour": "tx2", "bullet": False}
            elif name == "section" and kind == "title":
                extra = {"size": T.SIZE["section"], "anchor": "b"}
            elif name == "section" and kind == "body":
                extra = {"size": T.SIZE["body"], "colour": "tx2", "bullet": False}
            elif kind == "title":
                extra = {"anchor": "b"}
            elif idx == 14:
                extra = {"size": T.SIZE["caption"], "colour": "tx2", "bullet": False}
            elif name == "quote" and idx == 1:
                extra = {"size": T.SIZE["quote"], "bullet": False, "anchor": "ctr"}
            elif name == "quote" and idx == 2:
                extra = {"size": T.SIZE["small"], "colour": "tx2", "bullet": False}
            elif name == "appendix":
                extra = {"size": T.SIZE["small"] + 2}
            elif name == "kpi" and kind == "body":
                extra = {"size": T.SIZE["small"], "colour": "tx2", "bullet": False}
            label = {"title": "제목", "ctrTitle": "제목", "subTitle": "부제목", "body": "내용", "tbl": "표",
                     "chart": "차트", "pic": "그림"}[kind]
            tree.append(_ph_sp(ident, f"{label} 개체 틀 {ident - 1}", kind, idx if kind not in ("title", "ctrTitle") else 0,
                               (x, y, w, h), prompt=PROMPTS[kind], **extra))
            ident += 1
        if name not in ("title", "section", "quote"):
            tree.append(_rule_sp(ident, T.MARGIN, T.RULE_Y, T.RULE_W, T.RULE_H))
            ident += 1
        elif name in ("title", "section"):
            top = T.placeholder(name, "ctrTitle" if name == "title" else "title")[1]
            tree.append(_rule_sp(ident, T.MARGIN, top - (0.22 if name == "title" else 0.2),
                                 T.RULE_W * (1.4 if name == "title" else 1), 0.06 if name == "title" else T.RULE_H))
            ident += 1
        if name != "title":
            tree.append(_ph_sp(ident, "바닥글 개체 틀", "ftr", 11, T.FOOTER["ftr"], autofit=False))
            tree.append(_ph_sp(ident + 1, "슬라이드 번호 개체 틀", "sldNum", 12, T.FOOTER["sldNum"], autofit=False))
        layouts[name] = layout
    return layouts


# ---- text -------------------------------------------------------------------------------------------------------

def _fill_frame(txbody: etree._Element, paras: list[dict], anchor: str = "t", inset=(0, 0, 0, 0), wrap: bool = True,
                autofit: bool = False) -> None:
    """Replace a txBody's bodyPr and paragraphs with the plan's (sizes, colours, fonts on every run)."""
    for child in list(txbody):
        if child.tag in (A + "p", A + "bodyPr"):
            txbody.remove(child)
    l, t, r, b = inset
    body = _el("a:bodyPr", {"wrap": "square" if wrap else "none", "lIns": emu(l), "tIns": emu(t), "rIns": emu(r),
                            "bIns": emu(b), "rtlCol": "0", "anchor": {"top": "t", "middle": "ctr", "bottom": "b"}.get(anchor, "t")})
    body.append(_el("a:normAutofit") if autofit else _el("a:noAutofit"))
    txbody.insert(0, body)
    if txbody.find(A + "lstStyle") is None:
        txbody.insert(1, _el("a:lstStyle"))
    for pdata in paras or [{"runs": []}]:
        txbody.append(_paragraph(pdata))


def _paragraph(pdata: dict) -> etree._Element:
    p = _el("a:p")
    level = int(pdata.get("level") or 0)
    bullet = pdata.get("bullet")
    indent = 0.35 * level + (0.25 if bullet else 0)
    ppr = _el("a:pPr", {"marL": emu(indent), "indent": emu(-0.25) if bullet else 0, "lvl": level,
                        "algn": {"left": "l", "center": "ctr", "right": "r"}.get(pdata.get("align", "left"), "l")})
    spacing = float(pdata.get("line_spacing") or 1.2)
    if abs(spacing - 1.2) > 1e-3:
        ppr.append(_el("a:lnSpc", None, _el("a:spcPct", {"val": int(round(spacing / 1.2 * 100000))})))
    ppr.append(_el("a:spcBef", None, _el("a:spcPts", {"val": 0})))
    ppr.append(_el("a:spcAft", None, _el("a:spcPts", {"val": int(round(float(pdata.get("space_after") or 0) * 100))})))
    runs = pdata.get("runs") or []
    if bullet:
        colour = runs[0]["color"] if runs else "000000"
        ppr.append(_el("a:buClr", None, _el("a:srgbClr", {"val": colour})))
        ppr.append(_el("a:buSzPct", {"val": 100000}))
        ppr.append(_el("a:buFont", {"typeface": "Arial"}))
        ppr.append(_el("a:buChar", {"char": bullet}))
    else:
        ppr.append(_el("a:buNone"))
    p.append(ppr)
    size = 18
    for run in runs:
        size = run.get("size") or size
        pieces = _clean(run.get("text", "")).split("\n")
        for i, piece in enumerate(pieces):
            if i:
                p.append(_el("a:br", None, _rpr(run)))
            if not piece and len(pieces) > 1:
                continue
            if run.get("field") == "slidenum":
                node = _el("a:fld", {"id": "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}", "type": "slidenum"}, _rpr(run))
            else:
                node = _el("a:r", None, _rpr(run))
            t = _el("a:t")
            t.text = piece
            node.append(t)
            p.append(node)
    p.append(_el("a:endParaRPr", {"lang": "ko-KR", "altLang": "en-US", "sz": int(size * 100)}))
    return p


def _rpr(run: dict) -> etree._Element:
    attrs = {"lang": "ko-KR", "altLang": "en-US", "sz": int(round(float(run.get("size") or 18) * 100)),
             "b": "1" if run.get("bold") else "0", "i": "1" if run.get("italic") else "0", "dirty": "0"}
    rpr = _el("a:rPr", attrs)
    rpr.append(_solid(run.get("color") or "000000"))
    _fonts(rpr, mono=bool(run.get("mono")))
    return rpr


# ---- shapes -------------------------------------------------------------------------------------------------------

class _Ids:
    """Shape ids of one slide, numbered in the order shapes are made (stable for the same plan)."""

    def __init__(self, start: int):
        self.next = start

    def take(self) -> int:
        value = self.next
        self.next += 1
        return value


def _xfrm(x, y, w, h, rot: int = 0, flip_h: bool = False, flip_v: bool = False, tag: str = "a:xfrm") -> etree._Element:
    attrs = {}
    if rot:
        attrs["rot"] = rot
    if flip_h:
        attrs["flipH"] = "1"
    if flip_v:
        attrs["flipV"] = "1"
    return _el(tag, attrs, _el("a:off", {"x": emu(x), "y": emu(y)}), _el("a:ext", {"cx": max(emu(w), 0), "cy": max(emu(h), 0)}))


def _line(colour: str | None, width_pt: float, dash: str | None = None, head: bool | str = False,
          tail: bool | str = False) -> etree._Element:
    if not colour:
        return _el("a:ln", None, _el("a:noFill"))
    ln = _el("a:ln", {"w": int(round(width_pt * 12700))}, _solid(colour))
    if dash:
        ln.append(_el("a:prstDash", {"val": "sysDot" if dash == "dot" else "dash"}))
    ln.append(_el("a:round"))
    if head:   # True: a filled head; "open": two strokes (a sequence's async message)
        ln.append(_el("a:headEnd", {"type": "arrow" if head == "open" else "triangle", "w": "med", "len": "med"}))
    if tail:
        ln.append(_el("a:tailEnd", {"type": "arrow" if tail == "open" else "triangle", "w": "med", "len": "med"}))
    return ln


def _nv(tag: str, ident: int, name: str, descr: str = "", extra: etree._Element | None = None,
        textbox: bool = False) -> etree._Element:
    attrs = {"id": ident, "name": _clean(name)[:250]}
    if descr:
        attrs["descr"] = _clean(descr)[:4000]
    inner = {"p:nvSpPr": "p:cNvSpPr", "p:nvCxnSpPr": "p:cNvCxnSpPr", "p:nvPicPr": "p:cNvPicPr",
             "p:nvGrpSpPr": "p:cNvGrpSpPr", "p:nvGraphicFramePr": "p:cNvGraphicFramePr"}[tag]
    c = _el(inner, {"txBox": "1"} if textbox else None)
    if extra is not None:
        c.append(extra)
    return _el(tag, None, _el("p:cNvPr", attrs), c, _el("p:nvPr"))


def _shape_xml(el: dict, ids: _Ids, glue: dict) -> etree._Element:
    kind = el["kind"]
    ident = ids.take()
    if el.get("id"):
        glue[el["id"]] = (ident, el.get("shape"))
    if kind == "text":
        prst, fill, line = "rect", el.get("fill"), el.get("line")
    else:
        prst = PRESET.get(el.get("shape"), "rect")
        fill, line = el.get("fill"), el.get("line")
    geom = _el("a:prstGeom", {"prst": prst}, _el("a:avLst"))
    if prst == "roundRect":
        radius = el.get("radius")
        short = max(min(el["w"], el["h"]), 1e-6)
        value = 50000 if el.get("shape") == "pill" else int(min(50000, (radius or 0.08) / short * 100000))
        geom.find(A + "avLst").append(_el("a:gd", {"name": "adj", "fmla": f"val {value}"}))
    if prst == "foldedCorner":
        geom.find(A + "avLst").append(_el("a:gd", {"name": "adj", "fmla": "val 16667"}))
    sppr = _el("p:spPr", None, _xfrm(el["x"], el["y"], el["w"], el["h"]), geom,
               _solid(fill) if fill else _el("a:noFill"),
               _line(line, el.get("line_w", 0.75), el.get("dash")) if kind == "shape" else
               (_line(line, 0.75) if line else _el("a:ln", None, _el("a:noFill"))))
    sp = _el("p:sp", None, _nv("p:nvSpPr", ident, el.get("name", "shape"), el.get("alt", ""), textbox=kind == "text"), sppr)
    paras = el.get("paras") or []
    if paras or kind == "text":
        tx = _el("p:txBody", None, _el("a:bodyPr"), _el("a:lstStyle"))
        inset = float(el.get("inset") or 0)
        left = float(el.get("inset_l", inset))
        _fill_frame(tx, paras, el.get("anchor", "top"), (left, inset, inset, inset), el.get("wrap", True))
        sp.append(tx)
    return sp


def _connector_xml(el: dict, ids: _Ids, glue: dict) -> etree._Element:
    """A connector along the plan's route: straight, or an elbow (bentConnector3 or 5, turned a quarter when it
    leaves vertically), glued at both ends; a route no elbow preset follows is a free polyline."""
    pts = [tuple(q) for q in el["points"]]
    ident = ids.take()
    segs = len(pts) - 1
    x0, y0 = pts[0]
    xn, yn = pts[-1]
    dx, dy = xn - x0, yn - y0
    vertical_first = segs >= 1 and abs(pts[1][0] - x0) < 1e-6 and abs(pts[1][1] - y0) > 1e-6
    prst, adjs, rot, flip_h, flip_v = None, [], 0, False, False
    if segs == 1:
        prst = "straightConnector1"
        flip_h, flip_v = dx < 0, dy < 0
        box = (min(x0, xn), min(y0, yn), abs(dx), abs(dy))
    elif segs in (3, 5) and abs(dx) > 1e-6 and abs(dy) > 1e-6:
        prst = f"bentConnector{segs}"
        if not vertical_first:
            flip_h, flip_v = dx < 0, dy < 0
            fr = [(pts[1][0] - x0) / dx, (pts[2][1] - y0) / dy, (pts[3][0] - x0) / dx] if segs == 5 else [(pts[1][0] - x0) / dx]
            box = (min(x0, xn), min(y0, yn), abs(dx), abs(dy))
        else:   # turned 90° clockwise: local x runs down the page, local y runs right to left
            rot = 5400000
            flip_h, flip_v = dy < 0, dx > 0
            fr = [(pts[1][1] - y0) / dy, (pts[2][0] - x0) / dx, (pts[3][1] - y0) / dy] if segs == 5 else [(pts[1][1] - y0) / dy]
            cx, cy = (x0 + xn) / 2, (y0 + yn) / 2
            box = (cx - abs(dy) / 2, cy - abs(dx) / 2, abs(dy), abs(dx))
        adjs = [int(round(f * 100000)) for f in fr]
    if prst is None:   # a free polyline (custom geometry), not glued
        return _freeform_xml(el, pts, ident)
    extra = _el("p:cNvCxnSpPr")
    for key, tag in (("begin", "a:stCxn"), ("end", "a:endCxn")):
        end = el.get(key)
        if end and end[0] in glue:
            target, shape = glue[end[0]]
            sites = ELLIPSE_SITES if shape == "ellipse" else SITES
            extra.append(_el(tag, {"id": target, "idx": sites[end[1]]}))
    nv = _el("p:nvCxnSpPr", None, _el("p:cNvPr", {"id": ident, "name": _clean(el.get("name", "connector"))[:250]}),
             extra, _el("p:nvPr"))
    geom = _el("a:prstGeom", {"prst": prst}, _el("a:avLst"))
    for i, value in enumerate(adjs, 1):
        geom.find(A + "avLst").append(_el("a:gd", {"name": f"adj{i}", "fmla": f"val {value}"}))
    sppr = _el("p:spPr", None, _xfrm(*box, rot=rot, flip_h=flip_h, flip_v=flip_v), geom,
               _line(el["color"], el.get("width", 1), el.get("dash"), el.get("head"), el.get("tail")))
    return _el("p:cxnSp", None, nv, sppr)


def _freeform_xml(el: dict, pts: list, ident: int) -> etree._Element:
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    left, top = min(xs), min(ys)
    w, h = max(max(xs) - left, 1e-4), max(max(ys) - top, 1e-4)
    path = _el("a:path", {"w": emu(w), "h": emu(h)})
    for i, (x, y) in enumerate(pts):
        path.append(_el("a:moveTo" if i == 0 else "a:lnTo", None, _el("a:pt", {"x": emu(x - left), "y": emu(y - top)})))
    geom = _el("a:custGeom", None, _el("a:avLst"), _el("a:gdLst"), _el("a:ahLst"), _el("a:cxnLst"),
               _el("a:rect", {"l": "0", "t": "0", "r": "r", "b": "b"}), _el("a:pathLst", None, path))
    name = el.get("name", "line")
    if "free" not in name:
        name += " free"
    sppr = _el("p:spPr", None, _xfrm(left, top, w, h), geom, _el("a:noFill"),
               _line(el["color"], el.get("width", 1), el.get("dash"), el.get("head"), el.get("tail")))
    return _el("p:sp", None, _nv("p:nvSpPr", ident, name), sppr)


def _line_xml(el: dict, ids: _Ids) -> etree._Element:
    name = el.get("name", "line")
    return _connector_xml({**el, "name": name if "free" in name else name + " free",
                           "points": [[el["x1"], el["y1"]], [el["x2"], el["y2"]]], "color": el["color"],
                           "begin": None, "end": None}, ids, {})


def _group_xml(el: dict, ids: _Ids, glue: dict, slide_part) -> etree._Element:
    ident = ids.take()
    grp = _el("p:grpSp", None, _nv("p:nvGrpSpPr", ident, el.get("name", "group"), el.get("alt", "")),
              _el("p:grpSpPr", None, _el("a:xfrm", None, _el("a:off", {"x": emu(el["x"]), "y": emu(el["y"])}),
                                         _el("a:ext", {"cx": emu(el["w"]), "cy": emu(el["h"])}),
                                         _el("a:chOff", {"x": emu(el["x"]), "y": emu(el["y"])}),
                                         _el("a:chExt", {"cx": emu(el["w"]), "cy": emu(el["h"])}))))
    connectors = []
    for child in el["children"]:
        if child["kind"] == "connector":
            connectors.append(child)   # after every shape: they glue to shapes made before them
            continue
        made = _element_xml(child, ids, glue, slide_part)
        if made is not None:
            grp.append(made)
    insert_at = 2   # connectors paint under the boxes, after the group bands
    for child in el["children"]:
        if child["kind"] == "shape" and child.get("name", "").startswith(("dg:bg", "dg:group")):
            insert_at += 1
        elif child["kind"] == "text" and child.get("name", "").startswith("dg:group label"):
            insert_at += 1
    for child in connectors:
        grp.insert(insert_at, _connector_xml(child, ids, glue))
        insert_at += 1
    return grp


def _picture_xml(el: dict, ids: _Ids, slide_part) -> etree._Element:
    from pptx.parts.image import Image

    image = Image.from_blob(el["data"])
    _, rid = slide_part.get_or_add_image_part(io.BytesIO(el["data"]))
    ident = ids.take()
    nv = _el("p:nvPicPr", None, _el("p:cNvPr", {"id": ident, "name": _clean(el.get("name", "picture"))[:250],
                                                "descr": _clean(el.get("alt") or "그림")[:4000]}),
             _el("p:cNvPicPr", None, _el("a:picLocks", {"noChangeAspect": "1"})), _el("p:nvPr"))
    blip = _el("p:blipFill", None, _el("a:blip", {"{%s}embed" % NS["r"]: rid}), _el("a:stretch", None, _el("a:fillRect")))
    del image
    sppr = _el("p:spPr", None, _xfrm(el["x"], el["y"], el["w"], el["h"]), _el("a:prstGeom", {"prst": "rect"}, _el("a:avLst")))
    return _el("p:pic", None, nv, blip, sppr)


def _element_xml(el: dict, ids: _Ids, glue: dict, slide_part):
    kind = el["kind"]
    if kind in ("text", "shape"):
        return _shape_xml(el, ids, glue)
    if kind == "connector":
        return _connector_xml(el, ids, glue)
    if kind == "line":
        return _line_xml(el, ids)
    if kind == "group":
        return _group_xml(el, ids, glue, slide_part)
    if kind == "picture":
        return _picture_xml(el, ids, slide_part)
    return None


# ---- tables and charts --------------------------------------------------------------------------------------------

def _table(graphic_frame, el: dict) -> None:
    from pptx.util import Emu

    table = graphic_frame.table
    tbl = table._tbl
    tbl.tblPr.set("firstRow", "1")
    tbl.tblPr.set("bandRow", "0")
    style = tbl.tblPr.find(A + "tableStyleId")
    if style is None:
        style = _el("a:tableStyleId")
        tbl.tblPr.append(style)
    style.text = NO_STYLE
    for column, width in zip(table.columns, el["cols"]):
        column.width = Emu(emu(width))
    for r, height in enumerate(el["rows"]):
        table.rows[r].height = Emu(emu(height))
        for c in range(len(el["cols"])):
            data = el["cells"][r][c]
            cell = table.cell(r, c)
            tc = cell._tc
            tx = tc.find(A + "txBody")
            inset = data.get("inset", 0.07)
            _fill_frame(tx, data["paras"], data.get("anchor", "middle"), (inset, 0.045, inset, 0.045))
            tx.remove(tx.find(A + "bodyPr"))
            tx.insert(0, _el("a:bodyPr"))
            tcpr = tc.get_or_add_tcPr()
            for child in list(tcpr):
                tcpr.remove(child)
            tcpr.set("marL", str(emu(inset)))
            tcpr.set("marR", str(emu(inset)))
            tcpr.set("marT", str(emu(0.045)))
            tcpr.set("marB", str(emu(0.045)))
            tcpr.set("anchor", "ctr" if data.get("anchor", "middle") == "middle" else "t")
            for side in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
                bottom = side == "a:lnB" or (side == "a:lnT" and r == 0)
                ln = _el(side, {"w": 9525 if bottom else 0})
                ln.append(_solid(el["line"]) if bottom else _el("a:noFill"))
                tcpr.append(ln)
            tcpr.append(_solid(data["fill"]))


def _chart(shapes_or_ph, el: dict, placeholder: bool):
    from pptx.chart.data import CategoryChartData, XyChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE
    from pptx.util import Emu, Pt

    ch = el["chart"]
    kind = ch["type"]
    fmt = ch["number_format"]
    labels = [_workbook_text(v) for v in ch["categories"]]
    if kind == "scatter":
        data = XyChartData(number_format=fmt)
        for s in ch["series"]:
            xy = data.add_series(_workbook_text(s["name"]))
            for xv, yv in zip(s.get("xv") or [], s["values"]):
                if xv is not None and yv is not None:
                    xy.add_data_point(xv, yv)
        chart_type = XL_CHART_TYPE.XY_SCATTER
    else:
        data = CategoryChartData(number_format=fmt)
        data.categories = labels
        for s in ch["series"]:
            data.add_series(_workbook_text(s["name"]), s["values"])
        chart_type = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "hbar": XL_CHART_TYPE.BAR_CLUSTERED,
                      "stacked": XL_CHART_TYPE.COLUMN_STACKED, "line": XL_CHART_TYPE.LINE_MARKERS,
                      "area": XL_CHART_TYPE.AREA_STACKED if len(ch["series"]) > 1 and all(
                          v is None or v >= 0 for s in ch["series"] for v in s["values"]) else XL_CHART_TYPE.AREA,
                      "pie": XL_CHART_TYPE.PIE, "donut": XL_CHART_TYPE.DOUGHNUT}[kind]
    if placeholder:
        frame = shapes_or_ph.insert_chart(chart_type, data)
    else:
        frame = shapes_or_ph.add_chart(chart_type, Emu(emu(el["x"])), Emu(emu(el["y"])), Emu(emu(el["w"])),
                                       Emu(emu(el["h"])), data)
    frame.left, frame.top, frame.width, frame.height = Emu(emu(el["x"])), Emu(emu(el["y"])), Emu(emu(el["w"])), Emu(emu(el["h"]))
    frame.name = el.get("name", "chart")
    frame._element.nvGraphicFramePr.cNvPr.set("descr", _clean(el.get("alt") or "차트")[:4000])
    chart = frame.chart
    _chart_font(chart.font, 12, ch["muted"])
    plot = chart.plots[0]
    pie = kind in ("pie", "donut")
    plot.vary_by_categories = pie
    if pie:
        series = plot.series[0]
        for i, colour in enumerate(ch.get("point_colors") or []):
            point = series.points[i]
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = RGBColor.from_string(colour)
            point.format.line.color.rgb = RGBColor.from_string(ch.get("paper", "FFFFFF"))
            point.format.line.width = Pt(1.5)
        if kind == "donut":
            hole = plot._element.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}holeSize")
            if hole is not None:
                hole.set("val", "58")
        plot.has_data_labels = True
        dl = plot.data_labels
        dl.show_percentage, dl.show_value, dl.show_category_name = True, False, True
        dl.number_format, dl.number_format_is_linked = "0%", False
        dl.position = XL_LABEL_POSITION.OUTSIDE_END if kind == "pie" else XL_LABEL_POSITION.BEST_FIT \
            if False else dl.position
        _chart_font(dl.font, 12, ch["ink"])
        chart.has_legend = False
    else:
        for i, series in enumerate(plot.series):
            colour = RGBColor.from_string(ch["series"][i]["color"])
            if kind in ("line", "scatter"):
                if kind == "line":
                    series.smooth = False
                    series.format.line.color.rgb = colour
                    series.format.line.width = Pt(look.get("chart", "line"))  # 2 pt, as the 2 px of the screen
                else:
                    series.format.line.fill.background()
                series.marker.style = XL_MARKER_STYLE.CIRCLE
                series.marker.size = 7
                series.marker.format.fill.solid()
                series.marker.format.fill.fore_color.rgb = colour
                series.marker.format.line.color.rgb = RGBColor.from_string(ch.get("paper", "FFFFFF"))
            elif kind == "area":
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = colour
                series.format.line.color.rgb = colour
                series.format.line.width = Pt(1.5)
            else:
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = colour
                if kind == "stacked":
                    series.format.line.color.rgb = RGBColor.from_string(ch.get("paper", "FFFFFF"))
                    series.format.line.width = Pt(1)
        if kind in ("bar", "hbar", "stacked"):
            plot.gap_width = 70
            if kind == "stacked":
                plot.overlap = 100
        value_axis = chart.value_axis
        value_axis.tick_labels.number_format, value_axis.tick_labels.number_format_is_linked = fmt, False
        value_axis.has_major_gridlines = True
        value_axis.major_gridlines.format.line.color.rgb = RGBColor.from_string(ch["grid"])
        value_axis.major_gridlines.format.line.width = Pt(0.75)
        value_axis.format.line.fill.background()
        _chart_font(value_axis.tick_labels.font, 12, ch["muted"])
        category_axis = chart.category_axis
        category_axis.format.line.color.rgb = RGBColor.from_string(ch["grid"])
        category_axis.has_major_gridlines = False
        _chart_font(category_axis.tick_labels.font, 12, ch["muted"])
        if kind == "scatter":
            category_axis.tick_labels.number_format, category_axis.tick_labels.number_format_is_linked = "#,##0.##", False
        _axis_title(value_axis, ch.get("y_title") or "", ch["muted"])
        _axis_title(category_axis, ch.get("x_title") or "", ch["muted"])
        chart.has_legend = bool(ch.get("legend"))
        if chart.has_legend:
            chart.legend.position = XL_LEGEND_POSITION.BOTTOM
            chart.legend.include_in_layout = False
            _chart_font(chart.legend.font, 12, ch["muted"])
        if not ch.get("labels"):
            if kind != "scatter":
                plot.has_data_labels = False
        else:
            plot.has_data_labels = True
            dl = plot.data_labels
            dl.number_format, dl.number_format_is_linked = fmt, False
            dl.show_value = True
            if kind in ("bar", "hbar"):
                dl.position = XL_LABEL_POSITION.OUTSIDE_END
            elif kind == "line":
                dl.position = XL_LABEL_POSITION.ABOVE
            _chart_font(dl.font, 12, ch["ink"])
    chart.has_title = False   # the slide's title says it; False also stops a lone series' name becoming one


def _workbook_text(value) -> str:
    """The chart's embedded workbook would turn "=…" into a formula and an address into a link."""
    text = _clean(value)
    if text.startswith(("=", "{=", "+", "-", "@", "http://", "https://", "ftp://", "mailto:", "internal:", "external:")):
        return "​" + text
    return text


def _chart_font(font, size, colour):
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    font.size = Pt(size)
    font.color.rgb = RGBColor.from_string(colour)
    rpr = font._element if font._element.tag.endswith("defRPr") or font._element.tag.endswith("rPr") else font._rPr
    _fonts(rpr)


def _axis_title(axis, text: str, colour: str):
    if not text:
        axis.has_title = False
        return
    axis.has_title = True
    frame = axis.axis_title.text_frame
    frame.text = _clean(text)
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            _chart_font(run.font, 12, colour)
            run.font.bold = False


# ---- slides ---------------------------------------------------------------------------------------------------------

def _placeholders(slide) -> dict:
    return {ph.placeholder_format.idx: ph for ph in slide.placeholders}


def _place(shape, el):
    from pptx.util import Emu

    shape.left, shape.top, shape.width, shape.height = Emu(emu(el["x"])), Emu(emu(el["y"])), Emu(emu(el["w"])), Emu(emu(el["h"]))


def _write_slide(prs, layouts: dict, plan_slide: dict, plan: dict) -> None:
    layout = layouts.get(plan_slide["layout"], layouts["content"])
    slide = prs.slides.add_slide(layout)
    holders = _placeholders(slide)
    used: set[int] = set()
    tree = slide.shapes._spTree
    ids = _Ids(max([int(x) for x in tree.xpath("//p:cNvPr/@id")] + [1]) + 1)
    glue: dict = {}
    for el in plan_slide["elements"]:
        if el.get("layout"):
            continue
        ph = el.get("placeholder")
        if ph and ph[0] in ("ftr", "sldNum"):
            layout_ph = {p.placeholder_format.idx: p for p in layout.placeholders}.get(ph[1])
            if layout_ph is None:
                continue
            shape = slide.shapes.clone_placeholder(layout_ph) or None
            shape = _placeholders(slide)[ph[1]]
            _place(shape, el)
            _fill_frame(shape._element.get_or_add_txBody(), el["paras"], el.get("anchor", "middle"),
                        wrap=True)
            shape.name = el.get("name", shape.name)
            used.add(ph[1])
            continue
        if ph and ph[1] in holders and ph[1] not in used:
            holder = holders[ph[1]]
            used.add(ph[1])
            if el["kind"] == "text":
                _place(holder, el)
                inset = float(el.get("inset") or 0)
                _fill_frame(holder._element.get_or_add_txBody(), el["paras"], el.get("anchor", "top"),
                            (inset, inset, inset, inset), autofit=False)
                holder.name = el.get("name", holder.name)
                continue
            if el["kind"] == "table":
                frame = holder.insert_table(len(el["rows"]), len(el["cols"]))
                _place(frame, el)
                frame.name = el.get("name", "table")
                frame._element.nvGraphicFramePr.cNvPr.set("descr", _clean(el.get("alt") or "표")[:4000])
                _table(frame, el)
                continue
            if el["kind"] == "chart":
                _chart(holder, el, True)
                continue
            if el["kind"] == "picture":
                picture = holder.insert_picture(io.BytesIO(el["data"]))
                picture.crop_left = picture.crop_right = picture.crop_top = picture.crop_bottom = 0
                _place(picture, el)
                picture.name = el.get("name", "picture")
                picture._element.nvPicPr.cNvPr.set("descr", _clean(el.get("alt") or "그림")[:4000])
                continue
        if el["kind"] == "table":
            from pptx.util import Emu

            frame = slide.shapes.add_table(len(el["rows"]), len(el["cols"]), Emu(emu(el["x"])), Emu(emu(el["y"])),
                                           Emu(emu(el["w"])), Emu(emu(el["h"])))
            frame.name = el.get("name", "table")
            frame._element.nvGraphicFramePr.cNvPr.set("descr", _clean(el.get("alt") or "표")[:4000])
            _table(frame, el)
            ids.next = max(ids.next, frame.shape_id + 1)
            continue
        if el["kind"] == "chart":
            _chart(slide.shapes, el, False)
            ids.next = max(ids.next, max(int(x) for x in tree.xpath("//p:cNvPr/@id")) + 1)
            continue
        ids.next = max(ids.next, max(int(x) for x in tree.xpath("//p:cNvPr/@id")) + 1)
        made = _element_xml(el, ids, glue, slide.part)
        if made is not None:
            tree.append(made)
    for idx, holder in holders.items():   # an empty placeholder would say "click to add" in edit view
        if idx not in used:
            holder._element.getparent().remove(holder._element)
    if plan_slide.get("notes"):
        slide.notes_slide.notes_text_frame.text = _clean(plan_slide["notes"])[:20000]


def write(plan: dict) -> bytes:
    """The plan as .pptx bytes: the same plan, the same bytes."""
    from pptx import Presentation
    from pptx.util import Emu

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(T.EMU_W), Emu(T.EMU_H)
    layouts = _setup(prs, plan.get("theme", "light"), plan["palette"]["accent"])
    for plan_slide in plan["slides"]:
        _write_slide(prs, layouts, plan_slide, plan)
    props = prs.core_properties
    props.title = _clean(plan.get("title", ""))[:255]
    props.author = props.last_modified_by = "askdb"
    props.subject = "askdb 답변 슬라이드"
    props.language = "ko-KR"
    when = _fixed_time(plan.get("date"))
    props.created = props.modified = when
    props.revision = 1
    out = io.BytesIO()
    prs.save(out)
    return stable(out.getvalue(), when)


def _fixed_time(date: str | None) -> dt.datetime:
    try:
        return dt.datetime.strptime(str(date)[:10], "%Y-%m-%d")
    except ValueError:
        return dt.datetime(2000, 1, 1)


_STAMP = re.compile(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)")


def stable(data: bytes, when: dt.datetime) -> bytes:
    """The same package with fixed zip times and fixed document dates (the embedded chart workbooks too)."""
    stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            blob = src.read(info.filename)
            if info.filename.endswith("core.xml"):
                blob = _STAMP.sub(rb"\g<1>" + stamp + rb"\g<2>", blob)
            elif info.filename.endswith(".xlsx"):
                blob = stable(blob, when)
            fixed = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            fixed.compress_type = zipfile.ZIP_DEFLATED
            fixed.external_attr = 0o600 << 16
            dst.writestr(fixed, blob)
    return out.getvalue()
