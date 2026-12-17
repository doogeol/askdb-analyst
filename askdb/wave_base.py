"""The shared ground of the waveform drawings (askdb/wave_svg.py, wave_analog.py): the looks (one class per
drawn element), the limits, the CSS, and `Canvas`, the one writer of the picture. A leaf module: it imports only
`look` and `diagram.esc`, so `diagram_svg` can read `CLASSES` and `rules()` while `wave_svg` imports `diagram_svg`.

Everything is plain items (lines, polylines, polygons, curves, rects, dots, words) in px. `Canvas.svg` writes
them as one self-contained SVG; `Canvas.pptx` puts the same items on a slide as native shapes. Same items, same
bytes. Every word goes through `diagram.esc`.
"""
from __future__ import annotations

import math
import re

from . import look as lk
from .diagram import esc

PADL, PADR = 12, 16
LIMITS = {
    "source": 60_000, "lanes": 256, "ticks": 2_000, "cells": 40_000, "name": 60, "label": 40, "edges": 60,
    "markers": 20, "spans": 20, "depth": 3, "traces": 12, "overlay": 6, "samples": 20_000, "points": 20_000,
    "notes": 6, "title": 120, "note": 200, "note_lines": 4, "head": 120,
}
MODES = lk.MODES
SANS, MONO, SERIF = lk.font("sans"), lk.font("mono"), lk.font("serif")
FAMILIES = {"sans": SANS, "mono": MONO, "serif": SERIF}
_SW, _DASH, _TEXT = lk.get("stroke"), lk.get("dash"), lk.get("text")
SIG = 1.5          # a signal stroke
HAIR = float(_SW["hair"])
BUS_TONES = ("orange", "blue", "teal", "purple", "red", "green", "gray")   # `3`..`9`
SERIES = 6


def _type(style: str, fill: str = "ink", **extra) -> dict:
    spec = _TEXT[style]
    return {"fill": fill, "font": spec["font"], "size": spec["size"], "weight": spec["weight"], **extra}


def _text(font: str, size: int, fill: str, weight: int = 400, **extra) -> dict:
    return {"fill": fill, "font": font, "size": size, "weight": weight, **extra}


def _build() -> dict[str, dict]:
    looks: dict[str, dict] = {
        "bg": {"fill": "paper"},
        "grid": {"stroke": "grid", "sw": HAIR, "fill": "none"},
        "sig": {"stroke": "ink", "sw": SIG, "fill": "none"},
        "sig-z": {"stroke": "muted", "sw": SIG, "dash": "4 3", "fill": "none"},
        "sig-pu": {"stroke": "muted", "sw": SIG, "dash": "1 3", "fill": "none"},
        "b2": {"fill": "node", "stroke": "ink", "sw": SIG},
        "bx": {"fill": "paper2", "stroke": "muted", "sw": SIG},
        "f2": {"fill": "node"},
        "fx": {"fill": "paper2"},
        "hatch": {"stroke": "muted", "sw": HAIR, "fill": "none"},
        "ox": {"stroke": "muted", "sw": SIG, "fill": "none"},
        "o2": {"stroke": "ink", "sw": SIG, "fill": "none"},
        "arw": {"fill": "ink"},
        "mask": {"fill": "paper"},
        "gap": {"stroke": "ink", "sw": SIG, "fill": "none"},
        "mark": {"stroke": "acc", "sw": HAIR, "dash": "5 4", "fill": "none"},
        "cur": {"stroke": "focus", "sw": HAIR, "fill": "none"},
        "span": {"stroke": "muted", "sw": HAIR, "fill": "none"},
        "ext": {"stroke": "rule2", "sw": HAIR, "fill": "none"},
        "shd": {"fill": "muted"},
        "e": {"stroke": "acc", "sw": 1.2, "fill": "none"},
        "ehd": {"fill": "acc"},
        "node": {"fill": "acc"},
        "brk": {"stroke": "rule2", "sw": HAIR, "fill": "none"},
        "axis": {"stroke": "axis", "sw": HAIR, "fill": "none"},
        "zero": {"stroke": "rule2", "sw": HAIR, "dash": "2 3", "fill": "none"},
        "frame": {"fill": "wash", "stroke": "rule2", "sw": HAIR, "dash": "4 3"},
        "tbl": {"fill": "node", "stroke": "rule", "sw": HAIR},
        "tblh": {"fill": "wash", "stroke": "rule", "sw": HAIR},
        "title": _type("title"),
        "name": _text("sans", 12, "ink", 500),
        "grp": _text("sans", 11, "soft", 600, track=.04),
        "val": _text("sans", 11, "ink"),
        "tick": _text("mono", 11, "soft"),
        "axl": _text("mono", 11, "soft"),
        "meas": _text("mono", 11, "muted"),
        "lbl": _text("sans", 11, "muted", halo=True),
        "leg": _text("sans", 12, "soft"),
        "note": _text("sans", 12, "soft"),
        "code": _text("mono", 12, "ink"),
    }
    for number, tone in zip(range(3, 10), BUS_TONES):
        looks[f"b{number}"] = {"fill": f"{tone}-t", "stroke": tone, "sw": SIG}
        looks[f"f{number}"] = {"fill": f"{tone}-t"}
        looks[f"o{number}"] = {"stroke": tone, "sw": SIG, "fill": "none"}
    for i in range(1, SERIES + 1):
        looks[f"tr{i}"] = {"stroke": f"s{i}", "sw": SIG, "fill": "none", **({"dash": "6 3"} if i >= 4 else {})}
        looks[f"bd{i}"] = {"fill": f"s{i}", "opacity": .28}
        looks[f"fl{i}"] = {"fill": f"s{i}"}
    return looks


LOOKS: dict[str, dict] = _build()
CLASSES = frozenset({"dg-svg wv-svg", "wv-lane", "wv-e", "wv-a", "wv-t", *(f"wv-{name}" for name in LOOKS)})
_SERIES_ROLE = re.compile(r"s[1-6]")


def role(name: str) -> str:
    """The CSS variable of a colour role: a look token (`--dg-ink`) or one of the six series (`--wv-s1`)."""
    return f"--wv-{name}" if _SERIES_ROLE.fullmatch(name) else f"--dg-{name}"


def colour(name: str, mode: str = "light") -> str:
    """The hex colour of a role in `mode` (for the slide shapes)."""
    if _SERIES_ROLE.fullmatch(name):
        return lk.series(mode)[int(name[1:]) - 1]
    return lk.colours(mode)[name]


def _series(mode: str) -> str:
    return ";".join(f"--wv-s{i + 1}:{c}" for i, c in enumerate(lk.series(mode)[:SERIES]))


def _vars(theme: str, paper: str | None) -> str:   # the same text as diagram_svg._vars
    tokens = dict(lk.colours("dark" if theme == "dark" else "light"))
    if paper:
        tokens["paper"] = paper
    return ";".join(f"--dg-{key}:{value}" for key, value in tokens.items())


def _look_rules() -> str:
    out = []
    for name, look in LOOKS.items():
        rule = []
        if "fill" in look:
            rule.append("fill:none" if look["fill"] == "none" else f"fill:var({role(look['fill'])})")
        if "opacity" in look:
            rule.append(f"fill-opacity:{look['opacity']}")
        if "stroke" in look:
            rule.append(f"stroke:var({role(look['stroke'])});stroke-width:{look['sw']:g}")
        if "dash" in look:
            rule.append(f"stroke-dasharray:{look['dash']}")
        if "font" in look:
            rule.append(f"font-family:{FAMILIES[look['font']]};font-size:{look['size']}px")
            if look.get("weight", 400) != 400:
                rule.append(f"font-weight:{look['weight']}")
            if look.get("track"):
                rule.append(f"letter-spacing:{look['track']}em")
            if look.get("halo"):   # a paper outline under the letters keeps a label readable over a line
                rule.append("paint-order:stroke;stroke:var(--dg-paper);stroke-width:3px;stroke-linejoin:round")
        out.append(f".dg-svg .wv-{name}{{{';'.join(rule)}}}")
    return "".join(out)


_RULES_CACHE: dict = {}


def rules() -> str:
    """What a page that holds `diagram_svg.page_css()` adds for the wave classes. Every such page also holds
    `look.page_css()` (faithful.css, the report), so the series colours are the look's own variables (light,
    dark and print follow it); no colour value is written twice."""
    if "rules" not in _RULES_CACHE:
        series = ";".join(f"--wv-s{i + 1}:var(--lk-s{i + 1})" for i in range(SERIES))
        _RULES_CACHE["rules"] = f".wv-svg{{{series}}}" + _look_rules()
    return _RULES_CACHE["rules"]


def css(theme: str = "auto", paper: str | None = None) -> str:
    """The rules of a standalone picture: light, dark, or `auto` (light, and dark where the reader's system is
    dark; print stays light)."""
    mode = "dark" if theme == "dark" else "light"
    out = [f".dg-svg{{{_vars(mode, paper)};font-family:{SANS}}}"]
    if theme == "auto":
        out.append(f"@media screen and (prefers-color-scheme:dark){{.dg-svg{{{_vars('dark', paper)}}}}}")
    out.append(f".wv-svg{{{_series(mode)}}}")
    if theme == "auto":
        out.append(f"@media screen and (prefers-color-scheme:dark){{.wv-svg{{{_series('dark')}}}}}")
    out.append(_look_rules())
    return "".join(out)


# --- numbers and text --------------------------------------------------------------------------------------

def fmt(value: float) -> str:
    text = f"{value:.1f}".removesuffix(".0")
    return "0" if text == "-0" else text


def sx(value: float) -> float:
    """Snap to a pixel centre: floor + 0.5."""
    return math.floor(value) + 0.5


def measure(words: str, look: str) -> float:
    spec = LOOKS[look]
    return lk.width(words, spec["size"], spec["font"] == "mono", spec.get("weight", 400) >= 600, spec.get("track", 0))


def shorten(words: str, look: str, most: float) -> tuple[str, bool]:
    """(text that fits in `most` px, whether it was shortened). Not even one letter fits: ("", True)."""
    words = str(words)
    if measure(words, look) <= most:
        return words, False
    best = ""
    for k in range(1, len(words)):
        if measure(words[:k] + "…", look) > most:
            break
        best = words[:k] + "…"
    return best, True


def _pts(points) -> str:
    return " ".join(f"{fmt(x)} {fmt(y)}" for x, y in points)


# --- the canvas --------------------------------------------------------------------------------------------

class Canvas:
    """Items in painting order; one writer for the SVG and one for the slide."""

    def __init__(self):
        self.items: list = []

    def line(self, x1, y1, x2, y2, look):
        self.items.append(("line", x1, y1, x2, y2, look))

    def pl(self, points, look):
        if len(points) >= 2:
            self.items.append(("pl", list(points), look))

    def pg(self, points, look):
        if len(points) >= 3:
            self.items.append(("pg", list(points), look))

    def segs(self, segments, look):
        if segments:
            self.items.append(("segs", list(segments), look))

    def curve(self, start, quads, look):
        self.items.append(("curve", tuple(start), list(quads), look))

    def rect(self, x, y, w, h, look, rx=0):
        self.items.append(("rect", x, y, w, h, rx, look))

    def dot(self, cx, cy, r, look):
        self.items.append(("dot", cx, cy, r, look))

    def text(self, x, y, words, look, anchor="start", tip=None):
        if words or tip:
            self.items.append(("text", x, y, words, look, anchor, tip))

    def open(self, cls, tip=None):
        self.items.append(("open", cls, tip))

    def close(self):
        self.items.append(("close",))

    def boxes(self) -> list[tuple]:
        """(x0, y0, x1, y1, words, look) of every text drawn: what the layout checks read."""
        out = []
        for item in self.items:
            if item[0] != "text" or not item[3]:
                continue
            _, x, y, words, look, anchor, _ = item
            w = measure(words, look)
            size = LOOKS[look]["size"]
            left = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
            out.append((left, y - size * .8, left + w, y + size * .25, words, look))
        return out

    # -- the SVG --

    def _write(self, item) -> str:
        kind = item[0]
        if kind == "line":
            _, x1, y1, x2, y2, look = item
            return f'<path class="wv-{look}" d="M{fmt(x1)} {fmt(y1)}L{fmt(x2)} {fmt(y2)}"/>'
        if kind == "pl":
            pts = item[1]
            return f'<path class="wv-{item[2]}" d="M{fmt(pts[0][0])} {fmt(pts[0][1])}L{_pts(pts[1:])}"/>'
        if kind == "pg":
            return f'<polygon class="wv-{item[2]}" points="{" ".join(f"{fmt(x)},{fmt(y)}" for x, y in item[1])}"/>'
        if kind == "segs":
            d = "".join(f"M{fmt(a)} {fmt(b)}L{fmt(c)} {fmt(e)}" for a, b, c, e in item[1])
            return f'<path class="wv-{item[2]}" d="{d}"/>'
        if kind == "curve":
            _, start, quads, look = item
            d = f"M{fmt(start[0])} {fmt(start[1])}" + "".join(
                f"Q{fmt(a)} {fmt(b)} {fmt(c)} {fmt(e)}" for a, b, c, e in quads)
            return f'<path class="wv-{look}" d="{d}"/>'
        if kind == "rect":
            _, x, y, w, h, rx, look = item
            corner = f' rx="{fmt(rx)}"' if rx else ""
            return f'<rect class="wv-{look}" x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}"{corner}/>'
        if kind == "dot":
            _, cx, cy, r, look = item
            return f'<circle class="wv-{look}" cx="{fmt(cx)}" cy="{fmt(cy)}" r="{fmt(r)}"/>'
        if kind == "text":
            _, x, y, words, look, anchor, tip = item
            body = ""
            if words:
                align = "" if anchor == "start" else f' text-anchor="{anchor}"'
                body = f'<text class="wv-{look}" x="{fmt(x)}" y="{fmt(y)}"{align}>{esc(words)}</text>'
            return f'<g class="wv-t"><title>{esc(tip[:400])}</title>{body}</g>' if tip else body
        if kind == "open":
            title = f"<title>{esc(item[2][:400])}</title>" if item[2] else ""
            return f'<g class="{item[1]}">{title}'
        return "</g>"

    def svg(self, width, height, name, desc, theme="auto", paper=None, page=False) -> str:
        width, height = int(width), int(height)
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" class="dg-svg wv-svg" width="{width}" height="{height}" '
               f'viewBox="0 0 {width} {height}" role="img" aria-label="{esc(str(name)[:200])}">'
               f"<title>{esc(str(name)[:200])}</title><desc>{esc(str(desc)[:1500])}</desc>"]
        if not page:
            out.append(f"<style>{css(theme, paper)}</style>")
            out.append(f'<rect class="wv-bg" x="0" y="0" width="{width}" height="{height}"/>')
        out.extend(self._write(item) for item in self.items)
        out.append("</svg>")
        return "".join(out)

    # -- the slide --

    def pptx(self, shapes, x_in, y_in, w_in, h_in, width, height) -> int:
        """Put the items on a slide as native shapes; returns how many shapes were added (see §10)."""
        return _pptx(self, shapes, x_in, y_in, w_in, h_in, width, height)


SHAPE_BUDGET = 1_500


def _pptx(canvas: Canvas, shapes, x_in, y_in, w_in, h_in, width, height) -> int:
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_LINE
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Emu, Pt

    scale = min(w_in * 96 / width, h_in * 96 / height, 1.25) / 96   # inches per px
    left = x_in + (w_in - width * scale) / 2
    emu = 914400 * scale

    def at(x, y):
        return Emu(int((left + x * scale) * 914400)), Emu(int((y_in + y * scale) * 914400))

    def rgb(name):
        return RGBColor.from_string(colour(name).lstrip("#"))

    def weight(look):
        return Pt(max(.5, look["sw"] * .75 * scale * 96))

    def dash(look):
        return MSO_LINE.ROUND_DOT if look["dash"] == _DASH["dotted"] else MSO_LINE.DASH

    def paint(shape, look, closed=True):
        shape.shadow.inherit = False
        if closed and look.get("fill") not in (None, "none"):
            shape.fill.solid()
            shape.fill.fore_color.rgb = rgb(look["fill"])
        else:
            shape.fill.background()
        if look.get("stroke"):
            shape.line.color.rgb = rgb(look["stroke"])
            shape.line.width = weight(look)
            if look.get("dash"):
                shape.line.dash_style = dash(look)
        else:
            shape.line.fill.background()

    def freeform(points, look, closed):
        points = [(int(round(x)), int(round(y))) for x, y in points]
        # the freeform is built in px units, then mapped by `scale` to inches: EMU per px = 914400 * scale
        x0, y0 = at(points[0][0], points[0][1])
        builder = shapes.build_freeform(x0, y0, scale=1.0)
        pts = [at(x, y) for x, y in points[1:]]
        builder.add_line_segments([(int(a), int(b)) for a, b in pts], close=closed)
        shape = builder.convert_to_shape()
        paint(shape, look, closed)
        return shape

    def textbox(x, y, words, look_name, anchor):
        look = LOOKS[look_name]
        size = look["size"]
        wide = measure(words, look_name) + 8
        x0 = x - wide / 2 if anchor == "middle" else x - wide + 4 if anchor == "end" else x - 4
        (ex, ey) = at(x0, y - size * 1.05)
        box = shapes.add_textbox(ex, ey, Emu(int(wide * emu)), Emu(int(size * 1.5 * emu)))
        frame = box.text_frame
        frame.word_wrap = False
        frame.vertical_anchor = MSO_ANCHOR.TOP
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        paragraph = frame.paragraphs[0]
        paragraph.alignment = {"middle": PP_ALIGN.CENTER, "end": PP_ALIGN.RIGHT}.get(anchor, PP_ALIGN.LEFT)
        run = paragraph.add_run()
        run.text = "".join(c for c in str(words) if c >= " " and c != "\x7f")
        font = run.font
        font.size = Pt(max(5.0, size * .75 * scale * 96))
        font.bold = look.get("weight", 400) >= 600
        font.name = "Consolas" if look["font"] == "mono" else "Malgun Gothic"
        font.color.rgb = rgb(look["fill"])

    def drawable(it):
        if it[0] in ("open", "close") or (it[0] == "segs" and it[2] == "hatch"):   # the x cell keeps its fill and outline
            return False
        return it[0] != "text" or bool(it[3])
    items = [it for it in canvas.items if drawable(it)]
    if len(items) > SHAPE_BUDGET:   # first the grid, then the tick numbers
        items = [it for it in items if it[-1] != "grid"]
    if len(items) > SHAPE_BUDGET:
        items = [it for it in items if not (it[0] == "text" and it[4] == "tick")]
    if len(items) > SHAPE_BUDGET:
        box = shapes.add_textbox(*at(0, 0), Emu(int(min(width, 520) * emu)), Emu(int(24 * emu)))
        box.text_frame.text = "슬라이드에 넣기엔 큰 파형입니다. 보고서 내보내기를 쓰세요."
        return 1
    count = 0
    for it in items:
        kind = it[0]
        if kind == "line":
            _, x1, y1, x2, y2, name = it
            look = LOOKS[name]
            conn = shapes.add_connector(MSO_CONNECTOR.STRAIGHT, *at(x1, y1), *at(x2, y2))
            conn.line.color.rgb = rgb(look["stroke"])
            conn.line.width = weight(look)
            if look.get("dash"):
                conn.line.dash_style = dash(look)
        elif kind == "segs":
            look = LOOKS[it[2]]
            for x1, y1, x2, y2 in it[1]:
                conn = shapes.add_connector(MSO_CONNECTOR.STRAIGHT, *at(x1, y1), *at(x2, y2))
                conn.line.color.rgb = rgb(look["stroke"])
                conn.line.width = weight(look)
                if look.get("dash"):
                    conn.line.dash_style = dash(look)
        elif kind == "pl":
            freeform(it[1], LOOKS[it[2]], False)
        elif kind == "pg":
            freeform(it[1], LOOKS[it[2]], True)
        elif kind == "curve":
            _, start, quads, name = it
            pts = [start]
            cur = start
            for cx, cy, x, y in quads:
                for k in range(1, 9):
                    t = k / 8
                    pts.append(((1 - t) ** 2 * cur[0] + 2 * (1 - t) * t * cx + t * t * x,
                                (1 - t) ** 2 * cur[1] + 2 * (1 - t) * t * cy + t * t * y))
                cur = (x, y)
            freeform(pts, LOOKS[name], False)
        elif kind == "rect":
            _, x, y, w, h, rx, name = it
            shape = shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rx else MSO_SHAPE.RECTANGLE, *at(x, y),
                                     Emu(int(w * emu)), Emu(int(h * emu)))
            if rx:
                shape.adjustments[0] = min(.5, rx / max(min(w, h), 1))
            paint(shape, LOOKS[name])
        elif kind == "dot":
            _, cx, cy, r, name = it
            shape = shapes.add_shape(MSO_SHAPE.OVAL, *at(cx - r, cy - r), Emu(int(2 * r * emu)), Emu(int(2 * r * emu)))
            paint(shape, LOOKS[name])
        elif kind == "text":
            _, x, y, words, name, anchor, _ = it
            textbox(x, y, words, name, anchor)
        count += 1
    return count
