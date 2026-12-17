"""A picture of each slide of a deck plan (askdb/slide_plan.py), drawn with Pillow: PowerPoint and LibreOffice are
not here, so this is how a person (or a test) looks at a deck before the .pptx is opened.

Approximate but faithful to the plan: every box is drawn where the plan puts it, and text is wrapped with
askdb/slide_measure.py exactly as the planner and the checks wrap it. Text that does not fit its box is drawn anyway
and the box is outlined in red, so an overflow is seen rather than hidden. Drawn at twice the size and scaled down
(LANCZOS) for smooth edges.

    render_slide(plan, slide, dpi=96) -> PIL.Image
    render_png(plan, slide, dpi=96) -> bytes
    contact_sheet(plan, columns=3, thumb_w=640) -> PIL.Image
    write_previews(plan, folder, prefix="slide") -> [path, ...]
"""
from __future__ import annotations

import io
import math
import os

from PIL import Image, ImageDraw, ImageFont

from . import slide_measure as sm

SS = 2                      # supersampling factor
OVERFLOW = (255, 0, 51)     # #ff0033
BANNER = "미리보기(근사치) — PowerPoint 화면이 아닙니다"
_CYCLE = ("2F6FEB", "F59E0B", "10B981", "EF4444", "8B5CF6", "06B6D4", "EC4899", "84CC16", "64748B")


# ---------------------------------------------------------------- small helpers

def _rgb(value, default=None):
    if value is None or value == "":
        return default
    value = str(value).lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return default


def _font(px: float, bold: bool = False, mono: bool = False):
    px = max(1, int(round(px)))
    font = sm.pil_font(px, bold, mono)
    if font is not None:
        return font
    try:
        return ImageFont.load_default(size=px)
    except TypeError:       # an old Pillow without sized default fonts
        return ImageFont.load_default()


def _textlen(font, text: str) -> float:
    try:
        return font.getlength(text)
    except Exception:
        return len(text) * getattr(font, "size", 10) * .6


class _Canvas:
    """A supersampled page: inches and points in, pixels out."""

    def __init__(self, size_in, dpi, paper):
        self.dpi = dpi
        self.k = dpi * SS                       # pixels per inch on the big canvas
        self.out = (max(1, round(size_in[0] * dpi)), max(1, round(size_in[1] * dpi)))
        self.paper = paper
        self.img = Image.new("RGB", (self.out[0] * SS, self.out[1] * SS), paper)
        self.draw = ImageDraw.Draw(self.img)
        self.overflow: list[tuple] = []

    def px(self, inches: float) -> float:
        return inches * self.k

    def pt(self, points: float) -> float:
        return points * self.k / 72.0

    def xy(self, x, y):
        return (x * self.k, y * self.k)

    def font_pt(self, size_pt, bold=False, mono=False):
        return _font(self.pt(size_pt), bold, mono)

    def finish(self) -> Image.Image:
        for box in self.overflow:
            x0, y0, x1, y1 = box
            self.draw.rectangle([x0, y0, x1, y1], outline=OVERFLOW, width=2 * SS)
        return self.img.resize(self.out, Image.LANCZOS)


# ---------------------------------------------------------------- strokes

def _dash_pattern(dash, width_px):
    w = max(width_px, SS)
    if dash == "dash":
        return (4 * w, 3 * w)
    if dash == "dot":
        return (w, 2 * w)
    return None


def _stroke(draw, points, color, width_px, dash=None, closed=False):
    """A polyline (closed when asked), solid or dashed."""
    if color is None or width_px <= 0 or len(points) < 2:
        return
    pts = list(points) + ([points[0]] if closed else [])
    width = max(1, int(round(width_px)))
    pattern = _dash_pattern(dash, width_px)
    if not pattern:
        draw.line(pts, fill=color, width=width, joint="curve")
        return
    on, off = pattern
    phase, drawing = 0.0, True
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        seg = math.hypot(bx - ax, by - ay)
        t = 0.0
        while t < seg - 1e-9:
            left = (on if drawing else off) - phase
            step = min(left, seg - t)
            if drawing:
                p0 = (ax + (bx - ax) * t / seg, ay + (by - ay) * t / seg)
                p1 = (ax + (bx - ax) * (t + step) / seg, ay + (by - ay) * (t + step) / seg)
                draw.line([p0, p1], fill=color, width=width)
            t += step
            phase += step
            if phase >= (on if drawing else off) - 1e-9:
                phase, drawing = 0.0, not drawing


def _arrow(draw, tip, came_from, color, width_px):
    """A filled triangle pointing at `tip`, along the segment from `came_from`."""
    dx, dy = tip[0] - came_from[0], tip[1] - came_from[1]
    length = math.hypot(dx, dy)
    if length == 0:
        return
    ux, uy = dx / length, dy / length
    size = max(width_px * 3.2, 7 * SS)
    half = size * .5
    bx, by = tip[0] - ux * size, tip[1] - uy * size
    draw.polygon([tip, (bx - uy * half, by + ux * half), (bx + uy * half, by - ux * half)], fill=color)


def _draw_path(cv, points_in, color, width_pt, dash, head, tail):
    color = _rgb(color, (0, 0, 0))
    pts = [cv.xy(x, y) for x, y in points_in]
    if len(pts) < 2:
        return
    width_px = cv.pt(width_pt or .75)
    _stroke(cv.draw, pts, color, width_px, dash)
    if head:
        _arrow(cv.draw, pts[0], pts[1], color, width_px)
    if tail:
        _arrow(cv.draw, pts[-1], pts[-2], color, width_px)


# ---------------------------------------------------------------- text

def _layout_paras(cv, paras, box_w_px):
    """[(para, lines, size, spacing, indent_px, text_px)] and the total height in pixels."""
    out, total = [], 0.0
    for para in paras or []:
        runs = [r for r in para.get("runs") or [] if r is not None]
        first = runs[0] if runs else {"size": 12}
        size = float(first.get("size") or 12)
        bold, mono = bool(first.get("bold")), bool(first.get("mono"))
        level = int(para.get("level") or 0)
        indent = cv.px(.35 * level)
        text_off = indent + (cv.px(.25) if para.get("bullet") else 0)
        text = "".join(str(r.get("text", "")) for r in runs)
        most_pt = max(0.0, (box_w_px - text_off)) * 72.0 / cv.k
        lines = sm.wrap(text, most_pt, size, bold, mono)
        spacing = float(para.get("line_spacing") or sm.LINE)
        height = len(lines) * cv.pt(size * spacing) + cv.pt(float(para.get("space_after") or 0))
        out.append((para, runs, text, lines, size, spacing, indent, text_off))
        total += height
    return out, total


def _run_segments(runs, text, start, line):
    """The pieces of `line` (found at `start` in `text`) split at run boundaries: [(string, run)]."""
    bounds, pos = [], 0
    for run in runs:
        t = str(run.get("text", ""))
        bounds.append((pos, pos + len(t), run))
        pos += len(t)
    segs = []
    for i, ch in enumerate(line):
        at = start + i
        run = next((r for a, b, r in bounds if a <= at < b), runs[-1] if runs else {})
        if segs and segs[-1][1] is run:
            segs[-1][0] += ch
        else:
            segs.append([ch, run])
    return [(s, r) for s, r in segs]


def _draw_text(cv, el, x, y, w, h, default_anchor="top", default_inset=.1):
    paras = el.get("paras") or []
    if not paras:
        return
    inset = el.get("inset")
    inset = default_inset if inset is None else float(inset)
    inset_v = float(el.get("inset_v", inset))
    bx0, by0 = cv.px(x + float(el.get("inset_l", inset))), cv.px(y + inset_v)
    bw, bh = cv.px(w - inset - float(el.get("inset_l", inset))), cv.px(h - 2 * inset_v)
    laid, total = _layout_paras(cv, paras, bw)
    anchor = el.get("anchor") or default_anchor
    if anchor == "middle":
        top = by0 + (bh - total) / 2
    elif anchor == "bottom":
        top = by0 + bh - total
    else:
        top = by0
    over = total > bh + cv.pt(1)
    cur = top
    for para, runs, text, lines, size, spacing, indent, text_off in laid:
        line_h = cv.pt(size * spacing)
        first = runs[0] if runs else {}
        ptr = 0
        for li, line in enumerate(lines):
            found = text.find(line, ptr) if line else ptr
            start = found if found >= 0 else ptr
            ptr = start + len(line)
            segs = _run_segments(runs, text, start, line) if runs else []
            widths = []
            for s, r in segs:
                mono = bool(r.get("mono")) and not any(ord(c) > 0x2E7F for c in s)   # Hangul: the sans face, as a:ea
                f = cv.font_pt(float(r.get("size") or size), bool(r.get("bold")), mono)
                widths.append((s, r, f, _textlen(f, s)))
            line_w = sum(wd for *_, wd in widths)
            avail = bw - text_off
            if line_w > avail + cv.pt(2):
                over = True
            align = para.get("align") or "left"
            if align == "center":
                lx = bx0 + text_off + (avail - line_w) / 2
            elif align == "right":
                lx = bx0 + bw - line_w
            else:
                lx = bx0 + text_off
            mid = cur + line_h / 2
            if li == 0 and para.get("bullet"):
                bf = cv.font_pt(size, False, False)
                cv.draw.text((bx0 + indent, mid), para["bullet"], font=bf, anchor="lm",
                             fill=_rgb(first.get("color"), (0, 0, 0)))
            for s, r, f, wd in widths:
                cv.draw.text((lx, mid), s, font=f, anchor="lm", fill=_rgb(r.get("color"), (0, 0, 0)))
                lx += wd
            cur += line_h
        cur += cv.pt(float(para.get("space_after") or 0))
    if over:
        cv.overflow.append((cv.px(x), cv.px(y), cv.px(x + w), cv.px(y + h)))


def _simple_text(cv, xy, text, size_pt, color, anchor="la", bold=False):
    f = cv.font_pt(size_pt, bold)
    cv.draw.text(xy, str(text), font=f, anchor=anchor, fill=color)


# ---------------------------------------------------------------- elements

def _box(el):
    return float(el.get("x", 0)), float(el.get("y", 0)), float(el.get("w", 0)), float(el.get("h", 0))


def _ellipse_pts(cx, cy, rx, ry, a0=0.0, a1=360.0, n=72):
    steps = max(2, int(n * abs(a1 - a0) / 360))
    return [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
             cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)]


def _round_rect_pts(x0, y0, x1, y1, r):
    r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    if r <= 0:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    pts = []
    pts += _ellipse_pts(x1 - r, y0 + r, r, r, 270, 360, 48)
    pts += _ellipse_pts(x1 - r, y1 - r, r, r, 0, 90, 48)
    pts += _ellipse_pts(x0 + r, y1 - r, r, r, 90, 180, 48)
    pts += _ellipse_pts(x0 + r, y0 + r, r, r, 180, 270, 48)
    return pts


def _darker(color, f=.82):
    return tuple(int(c * f) for c in color)


def _draw_shape(cv, el):
    x, y, w, h = _box(el)
    x0, y0, x1, y1 = cv.px(x), cv.px(y), cv.px(x + w), cv.px(y + h)
    fill = _rgb(el.get("fill"))
    line = _rgb(el.get("line"))
    lw = cv.pt(float(el.get("line_w") or .75))
    dash = el.get("dash")
    kind = el.get("shape") or "rect"
    draw = cv.draw
    outlines: list[list] = []
    if kind == "can":
        ry = min((y1 - y0) * .25, (x1 - x0) * .18)
        cx, rx = (x0 + x1) / 2, (x1 - x0) / 2
        body = [(x0, y0 + ry), (x0, y1 - ry)] + _ellipse_pts(cx, y1 - ry, rx, ry, 180, 0, 72) + [(x1, y0 + ry)]
        top = _ellipse_pts(cx, y0 + ry, rx, ry)
        if fill:
            draw.polygon(body, fill=fill)
            draw.polygon(top, fill=_darker(fill, .92) if fill else None)
        outlines = [body + [(x0, y0 + ry)], top]
        text_box = (x, y + 2 * ry / cv.k, w, h - 2 * ry / cv.k)
        for pts in outlines:
            _stroke(draw, pts, line, lw if line else 0, dash)
        _draw_text(cv, el, *text_box, default_anchor="middle")
        return
    if kind == "ellipse":
        pts = _ellipse_pts((x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2)
    elif kind == "diamond":
        pts = [((x0 + x1) / 2, y0), (x1, (y0 + y1) / 2), ((x0 + x1) / 2, y1), (x0, (y0 + y1) / 2)]
    elif kind == "parallelogram":
        off = min((y1 - y0) * .25, (x1 - x0) * .3)
        pts = [(x0 + off, y0), (x1, y0), (x1 - off, y1), (x0, y1)]
    elif kind == "pill":
        pts = _round_rect_pts(x0, y0, x1, y1, (y1 - y0) / 2)
    elif kind == "roundRect":
        r = el.get("radius")
        r = cv.px(float(r)) if r is not None else min(x1 - x0, y1 - y0) * .1667
        pts = _round_rect_pts(x0, y0, x1, y1, r)
    elif kind == "foldedCorner":
        fold = min(x1 - x0, y1 - y0) * .1667
        pts = [(x0, y0), (x1, y0), (x1, y1 - fold), (x1 - fold, y1), (x0, y1)]
    else:
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if fill:
        draw.polygon(pts, fill=fill)
    if kind == "foldedCorner":
        fold = min(x1 - x0, y1 - y0) * .1667
        flap = [(x1, y1 - fold), (x1 - fold * .8, y1 - fold * .8), (x1 - fold, y1)]
        draw.polygon(flap, fill=_darker(fill or (255, 255, 255)))
        if line:
            _stroke(draw, flap, line, lw, dash, closed=True)
    if line:
        _stroke(draw, pts, line, lw, dash, closed=True)
    inset = .1 if kind in ("rect", "roundRect", "pill", "foldedCorner", "parallelogram") else .05
    if kind in ("ellipse", "diamond"):       # text sits inside the inscribed rectangle
        k = .707 if kind == "ellipse" else .5
        tx, ty, tw, th = x + w * (1 - k) / 2, y + h * (1 - k) / 2, w * k, h * k
    elif kind == "parallelogram":
        off_in = (pts[0][0] - x0) / cv.k
        tx, ty, tw, th = x + off_in, y, w - 2 * off_in, h
    else:
        tx, ty, tw, th = x, y, w, h
    el2 = dict(el)
    if el2.get("inset") is None:
        el2["inset"] = inset
    _draw_text(cv, el2, tx, ty, tw, th, default_anchor="middle")


def _draw_textbox(cv, el):
    x, y, w, h = _box(el)
    fill, line = _rgb(el.get("fill")), _rgb(el.get("line"))
    if fill or line:
        cv.draw.rectangle([cv.px(x), cv.px(y), cv.px(x + w), cv.px(y + h)], fill=fill, outline=line,
                          width=max(1, int(cv.pt(.75))) if line else 0)
    _draw_text(cv, el, x, y, w, h, default_anchor="top")


def _draw_table(cv, el):
    x, y, _w, _h = _box(el)
    cols = [float(c) for c in el.get("cols") or []]
    rows = [float(r) for r in el.get("rows") or []]
    cells = el.get("cells") or []
    grid = _rgb(el.get("line"), (191, 191, 191))
    xs = [x]
    for c in cols:
        xs.append(xs[-1] + c)
    ys = [y]
    for r in rows:
        ys.append(ys[-1] + r)
    for ri, row in enumerate(cells[:len(rows)]):
        for ci, cell in enumerate((row or [])[:len(cols)]):
            if not cell:
                continue
            fill = _rgb(cell.get("fill"))
            if fill:
                cv.draw.rectangle([cv.px(xs[ci]), cv.px(ys[ri]), cv.px(xs[ci + 1]), cv.px(ys[ri + 1])], fill=fill)
    hair = max(1, SS)
    if not el.get("rules_only"):   # the writer's tables have row rules only
        for gx in xs:
            cv.draw.line([cv.xy(gx, ys[0]), cv.xy(gx, ys[-1])], fill=grid, width=hair)
    for gy in ys:
        cv.draw.line([cv.xy(xs[0], gy), cv.xy(xs[-1], gy)], fill=grid, width=hair)
    for ri, row in enumerate(cells[:len(rows)]):
        for ci, cell in enumerate((row or [])[:len(cols)]):
            if cell:
                _draw_text(cv, cell, xs[ci], ys[ri], xs[ci + 1] - xs[ci], ys[ri + 1] - ys[ri],
                           default_anchor="top", default_inset=.05)


def _draw_picture(cv, el):
    x, y, w, h = _box(el)
    data = el.get("data")
    size = (max(1, int(round(cv.px(w)))), max(1, int(round(cv.px(h)))))
    try:
        pic = Image.open(io.BytesIO(data)).convert("RGBA").resize(size, Image.LANCZOS)
    except Exception:
        x0, y0 = cv.px(x), cv.px(y)
        cv.draw.rectangle([x0, y0, x0 + size[0], y0 + size[1]], fill=(230, 230, 230), outline=(150, 150, 150))
        cv.draw.line([(x0, y0), (x0 + size[0], y0 + size[1])], fill=(150, 150, 150), width=SS)
        cv.draw.line([(x0 + size[0], y0), (x0, y0 + size[1])], fill=(150, 150, 150), width=SS)
        return
    cv.img.paste(pic, (int(round(cv.px(x))), int(round(cv.px(y)))), pic)


# ---------------------------------------------------------------- charts

def _fmt(value, number_format: str = "") -> str:
    if value is None:
        return ""
    fmt = number_format or ""
    pct = "%" in fmt
    v = value * 100 if pct else value
    decimals = 0
    if "." in fmt:      # Excel style: "#,##0.0%" -> one decimal
        frac = fmt.split(";")[0].split(".", 1)[1]
        decimals = sum(1 for ch in frac if ch in "0#")
    elif not fmt:
        decimals = 0 if float(v).is_integer() or abs(v) >= 100 else (1 if abs(v) >= 10 else 2)
    comma = "," in fmt or not fmt
    text = f"{v:,.{decimals}f}" if comma else f"{v:.{decimals}f}"
    return text + ("%" if pct else "")


def _nice_ticks(lo, hi, count=4):
    if hi == lo:
        hi = lo + 1
    raw = (hi - lo) / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step + 1e-9) * step
    end = math.ceil(hi / step - 1e-9) * step
    ticks, t = [], start
    while t <= end + step * 1e-6:
        ticks.append(round(t, 10))
        t += step
    return ticks


def _draw_chart(cv, el):
    x, y, w, h = _box(el)
    ch = el.get("chart") or {}
    kind = ch.get("type") or "bar"
    ink = _rgb(ch.get("ink"), (34, 34, 34))
    muted = _rgb(ch.get("muted"), (110, 110, 110))
    grid = _rgb(ch.get("grid"), (220, 220, 220))
    cats = [str(c) for c in ch.get("categories") or []]
    series = [s for s in ch.get("series") or [] if s]
    fmt = ch.get("number_format") or ""
    small = 9.0
    x0, y0, x1, y1 = cv.px(x), cv.px(y), cv.px(x + w), cv.px(y + h)
    pad = cv.pt(4)
    top, bottom, left, right = y0 + pad, y1 - pad, x0 + pad, x1 - pad
    if ch.get("title"):
        _simple_text(cv, ((x0 + x1) / 2, top), ch["title"], 12, ink, anchor="ma", bold=True)
        top += cv.pt(12 * sm.LINE + 4)
    pie = kind in ("pie", "donut")
    if ch.get("legend"):
        names = cats if pie else [s.get("name", "") for s in series]
        colors = _pie_colors(series, len(cats)) if pie else [_series_color(s, i) for i, s in enumerate(series)]
        f = cv.font_pt(small)
        sw = cv.pt(8)
        items = [(str(n), c, sw + cv.pt(4) + _textlen(f, str(n)) + cv.pt(12)) for n, c in zip(names, colors)]
        total = sum(i[2] for i in items)
        lx = max(left, (left + right - total) / 2)
        ly = bottom - cv.pt(small * sm.LINE) / 2
        for name, color, wd in items:
            cv.draw.rectangle([lx, ly - sw / 2, lx + sw, ly + sw / 2], fill=color)
            cv.draw.text((lx + sw + cv.pt(4), ly), name, font=f, anchor="lm", fill=muted)
            lx += wd
        bottom -= cv.pt(small * sm.LINE + 6)
    if ch.get("x_title") and not pie:
        _simple_text(cv, ((left + right) / 2, bottom), ch["x_title"], small, muted, anchor="md")
        bottom -= cv.pt(small * sm.LINE + 2)
    if ch.get("y_title") and not pie:
        f = cv.font_pt(small)
        tw = int(_textlen(f, ch["y_title"])) + 4
        th = int(cv.pt(small * sm.LINE)) + 2
        layer = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((tw / 2, th / 2), ch["y_title"], font=f, anchor="mm", fill=muted + (255,))
        layer = layer.rotate(90, expand=True)
        cv.img.paste(layer, (int(left), int((top + bottom) / 2 - layer.size[1] / 2)), layer)
        left += th + cv.pt(2)
    if pie:
        _draw_pie(cv, ch, series, cats, (left, top, right, bottom), kind == "donut", ink, fmt)
        return
    _draw_axes_chart(cv, ch, kind, series, cats, (left, top, right, bottom), ink, muted, grid, fmt, small)


def _series_color(s, i):
    return _rgb(s.get("color"), _rgb(_CYCLE[i % len(_CYCLE)]))


def _pie_colors(series, n):
    first = _rgb(series[0].get("color")) if series else None
    if len(series) >= n and n > 1:
        return [_series_color(s, i) for i, s in enumerate(series[:n])]
    cycle = [first] if first else []
    cycle += [_rgb(c) for c in _CYCLE if _rgb(c) != first]
    return [cycle[i % len(cycle)] for i in range(n)]


def _draw_pie(cv, ch, series, cats, box, donut, ink, fmt):
    left, top, right, bottom = box
    values = [max(0.0, float(v or 0)) for v in (series[0].get("values") if series else [])]
    total = sum(values)
    r = max(1.0, min(right - left, bottom - top) / 2)
    cx, cy = (left + right) / 2, (top + bottom) / 2
    colors = _pie_colors(series, len(values))
    if total <= 0:
        cv.draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ink, width=SS)
        return
    a = -90.0
    for i, v in enumerate(values):
        sweep = 360.0 * v / total
        if sweep > 0:
            cv.draw.pieslice([cx - r, cy - r, cx + r, cy + r], a, a + sweep, fill=colors[i],
                             outline=(255, 255, 255), width=SS)
        a += sweep
    if donut:
        hole = r * .6
        cv.draw.ellipse([cx - hole, cy - hole, cx + hole, cy + hole], fill=cv.paper)
    if ch.get("labels"):
        a = -90.0
        for v in values:
            sweep = 360.0 * v / total
            mid = math.radians(a + sweep / 2)
            rr = r * (.8 if donut else .65)
            label = _fmt(v, fmt) if fmt else f"{v / total * 100:.0f}%"
            if sweep > 8:
                _simple_text(cv, (cx + rr * math.cos(mid), cy + rr * math.sin(mid)), label, 9,
                             (255, 255, 255), anchor="mm", bold=True)
            a += sweep


def _draw_axes_chart(cv, ch, kind, series, cats, box, ink, muted, grid, fmt, small):
    left, top, right, bottom = box
    f = cv.font_pt(small)
    line_h = cv.pt(small * sm.LINE)
    scatter = kind == "scatter"
    horizontal = kind == "hbar"
    n = max([len(cats)] + [len(s.get("values") or []) for s in series] + [1])
    # value range
    if kind == "stacked":
        pos = [sum(max(0.0, float((s.get("values") or [])[i] or 0)) if i < len(s.get("values") or []) else 0
                   for s in series) for i in range(n)]
        neg = [sum(min(0.0, float((s.get("values") or [])[i] or 0)) if i < len(s.get("values") or []) else 0
                   for s in series) for i in range(n)]
        vals = pos + neg
    else:
        vals = [float(v) for s in series for v in (s.get("values") or []) if v is not None]
    lo, hi = min(vals + [0.0]), max(vals + [0.0])
    if kind in ("line", "scatter") and vals:
        lo = min(vals) if min(vals) > 0 and (max(vals) - min(vals)) < max(vals) * .5 else lo
    ticks = _nice_ticks(lo, hi)
    vlo, vhi = ticks[0], ticks[-1]
    xticks = None
    if scatter:
        xs_all = [float(v) for s in series for v in (s.get("xv") or range(1, len(s.get("values") or []) + 1))]
        xticks = _nice_ticks(min(xs_all + [0.0]), max(xs_all + [1.0]))
    tick_labels = [_fmt(t, fmt) for t in ticks]
    if horizontal:
        cat_w = min((right - left) * .35, cv.pt(max([sm.width(c, small) for c in cats] + [0]) + 8))
        pl, pr, pt_, pb = left + cat_w, right - cv.pt(4), top, bottom - line_h - cv.pt(2)
    else:
        lab_w = max(_textlen(f, t) for t in tick_labels) + cv.pt(4)
        pl, pr, pt_, pb = left + lab_w, right - cv.pt(4), top + cv.pt(4), bottom - line_h - cv.pt(2)
    if pr <= pl or pb <= pt_:
        return

    def vpos(v):                     # value -> pixel along the value axis
        t = (v - vlo) / (vhi - vlo or 1)
        return pl + t * (pr - pl) if horizontal else pb - t * (pb - pt_)

    # gridlines and value labels
    for t, label in zip(ticks, tick_labels):
        p = vpos(t)
        if horizontal:
            cv.draw.line([(p, pt_), (p, pb)], fill=grid, width=SS)
            cv.draw.text((p, pb + cv.pt(2)), label, font=f, anchor="ma", fill=muted)
        else:
            cv.draw.line([(pl, p), (pr, p)], fill=grid, width=SS)
            cv.draw.text((pl - cv.pt(3), p), label, font=f, anchor="rm", fill=muted)
    zero = vpos(0.0) if vlo <= 0 <= vhi else (vpos(vlo))
    labels_on = bool(ch.get("labels"))

    if scatter:
        xlo, xhi = xticks[0], xticks[-1]

        def xpos(v):
            return pl + (v - xlo) / (xhi - xlo or 1) * (pr - pl)
        for t in xticks:
            cv.draw.text((xpos(t), pb + cv.pt(2)), _fmt(t), font=f, anchor="ma", fill=muted)
        cv.draw.line([(pl, pb), (pr, pb)], fill=muted, width=SS)
        rr = cv.pt(3.2)
        for i, s in enumerate(series):
            color = _series_color(s, i)
            values = s.get("values") or []
            xv = s.get("xv") or list(range(1, len(values) + 1))
            for xvv, v in zip(xv, values):
                if v is None or xvv is None:
                    continue
                px_, py_ = xpos(float(xvv)), vpos(float(v))
                cv.draw.ellipse([px_ - rr, py_ - rr, px_ + rr, py_ + rr], fill=color)
        return

    slot = ((pb - pt_) if horizontal else (pr - pl)) / n

    def cpos(i):                     # category index -> pixel centre along the category axis
        return (pt_ if horizontal else pl) + slot * (i + .5)

    # category labels
    for i, c in enumerate(cats[:n]):
        if horizontal:
            text = sm.cut_to(c, (pl - left - cv.pt(4)) * 72 / cv.k, small)
            cv.draw.text((pl - cv.pt(3), cpos(i)), text, font=f, anchor="rm", fill=muted)
        else:
            text = sm.cut_to(c, slot * .95 * 72 / cv.k, small)
            cv.draw.text((cpos(i), pb + cv.pt(2)), text, font=f, anchor="ma", fill=muted)

    def vals_of(s):
        v = list(s.get("values") or [])
        return v + [None] * (n - len(v))

    lab_f = cv.font_pt(8)
    if kind in ("bar", "hbar"):
        group = slot * .72
        k = max(1, len(series))
        bar = group / k
        for si, s in enumerate(series):
            color = _series_color(s, si)
            for i, v in enumerate(vals_of(s)[:n]):
                if v is None:
                    continue
                a = cpos(i) - group / 2 + bar * si
                b = a + bar * .92
                p = vpos(float(v))
                if horizontal:
                    cv.draw.rectangle([min(zero, p), a, max(zero, p), b], fill=color)
                    if labels_on:
                        cv.draw.text((max(zero, p) + cv.pt(2), (a + b) / 2), _fmt(v, fmt), font=lab_f,
                                     anchor="lm", fill=ink)
                else:
                    cv.draw.rectangle([a, min(zero, p), b, max(zero, p)], fill=color)
                    if labels_on:
                        cv.draw.text(((a + b) / 2, min(zero, p) - cv.pt(1)), _fmt(v, fmt), font=lab_f,
                                     anchor="md", fill=ink)
    elif kind == "stacked":
        bar = slot * .6
        up = [0.0] * n
        down = [0.0] * n
        for si, s in enumerate(series):
            color = _series_color(s, si)
            for i, v in enumerate(vals_of(s)[:n]):
                if not v:
                    continue
                v = float(v)
                base = up[i] if v >= 0 else down[i]
                end = base + v
                a, b = cpos(i) - bar / 2, cpos(i) + bar / 2
                p0, p1 = vpos(base), vpos(end)
                cv.draw.rectangle([a, min(p0, p1), b, max(p0, p1)], fill=color)
                if labels_on and abs(p1 - p0) > cv.pt(9):
                    cv.draw.text(((a + b) / 2, (p0 + p1) / 2), _fmt(v, fmt), font=lab_f, anchor="mm",
                                 fill=(255, 255, 255))
                if v >= 0:
                    up[i] = end
                else:
                    down[i] = end
    elif kind in ("line", "area"):
        for si, s in enumerate(series):
            color = _series_color(s, si)
            pts = [(cpos(i), vpos(float(v))) if v is not None else None for i, v in enumerate(vals_of(s)[:n])]
            runs, cur = [], []
            for p in pts:
                if p is None:
                    if cur:
                        runs.append(cur)
                    cur = []
                else:
                    cur.append(p)
            if cur:
                runs.append(cur)
            for run in runs:
                if kind == "area" and len(run) >= 2:
                    poly = run + [(run[-1][0], zero), (run[0][0], zero)]
                    layer = Image.new("RGBA", cv.img.size, (0, 0, 0, 0))
                    ImageDraw.Draw(layer).polygon(poly, fill=color + (170,))
                    cv.img.paste(layer, (0, 0), layer)
                if len(run) >= 2:
                    cv.draw.line(run, fill=color, width=max(1, int(cv.pt(2))), joint="curve")
                if kind == "line":
                    rr = cv.pt(2.6)
                    for px_, py_ in run:
                        cv.draw.ellipse([px_ - rr, py_ - rr, px_ + rr, py_ + rr], fill=color,
                                        outline=(255, 255, 255), width=SS)
            if labels_on:
                for p, v in zip(pts, vals_of(s)):
                    if p is not None:
                        cv.draw.text((p[0], p[1] - cv.pt(4)), _fmt(v, fmt), font=lab_f, anchor="md", fill=ink)
    # value-axis base line
    if horizontal:
        cv.draw.line([(zero, pt_), (zero, pb)], fill=muted, width=SS)
    else:
        cv.draw.line([(pl, zero), (pr, zero)], fill=muted, width=SS)


# ---------------------------------------------------------------- dispatch

def _draw_element(cv, el):
    kind = el.get("kind")
    try:
        if kind == "text":
            _draw_textbox(cv, el)
        elif kind == "shape":
            _draw_shape(cv, el)
        elif kind == "line":
            _draw_path(cv, [(el.get("x1", 0), el.get("y1", 0)), (el.get("x2", 0), el.get("y2", 0))],
                       el.get("color"), el.get("width"), el.get("dash"), el.get("head"), el.get("tail"))
        elif kind == "connector":
            _draw_path(cv, [tuple(p) for p in el.get("points") or []], el.get("color"), el.get("width"),
                       el.get("dash"), el.get("head"), el.get("tail"))
        elif kind == "table":
            _draw_table(cv, el)
        elif kind == "chart":
            _draw_chart(cv, el)
        elif kind == "picture":
            _draw_picture(cv, el)
        elif kind == "group":
            for child in el.get("children") or []:
                _draw_element(cv, child)
    except (ValueError, TypeError, ZeroDivisionError, KeyError, IndexError):
        # one malformed element must not hide the rest of the slide: mark its box instead
        x, y, w, h = _box(el)
        cv.overflow.append((cv.px(x), cv.px(y), cv.px(x + w), cv.px(y + h)))


# ---------------------------------------------------------------- public API

def _paper(plan):
    return _rgb((plan.get("palette") or {}).get("paper"), (255, 255, 255))


def render_slide(plan: dict, slide: dict, dpi: int = 96) -> Image.Image:
    """The slide drawn on its page (plan["size"] inches) at `dpi`."""
    size = plan.get("size") or [13.333, 7.5]
    cv = _Canvas(size, dpi, _paper(plan))
    for el in slide.get("elements") or []:
        _draw_element(cv, el)
    return cv.finish()


def _png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def render_png(plan: dict, slide: dict, dpi: int = 96) -> bytes:
    return _png(render_slide(plan, slide, dpi))


def contact_sheet(plan: dict, columns: int = 3, thumb_w: int = 640) -> Image.Image:
    """Every slide as a thumbnail, numbered and labelled with its layout, under a banner saying it is a preview."""
    slides = plan.get("slides") or []
    size = plan.get("size") or [13.333, 7.5]
    columns = max(1, int(columns))
    thumb_h = max(1, round(thumb_w * size[1] / size[0]))
    gap, label_h, banner_h = 24, 26, 48
    rows = max(1, math.ceil(len(slides) / columns))
    cols = min(columns, max(1, len(slides)))
    sheet_w = gap + cols * (thumb_w + gap)
    sheet_h = banner_h + rows * (thumb_h + label_h + gap) + gap // 2
    sheet = Image.new("RGB", (sheet_w, sheet_h), (214, 214, 214))
    draw = ImageDraw.Draw(sheet)
    draw.text((gap, banner_h / 2), BANNER, font=_font(20, True), anchor="lm", fill=(40, 40, 40))
    label_font = _font(14)
    for i, slide in enumerate(slides):
        r, c = divmod(i, columns)
        tx = gap + c * (thumb_w + gap)
        ty = banner_h + r * (thumb_h + label_h + gap)
        thumb = render_slide(plan, slide, 96).resize((thumb_w, thumb_h), Image.LANCZOS)
        draw.rectangle([tx - 1, ty - 1, tx + thumb_w, ty + thumb_h], outline=(160, 160, 160))
        sheet.paste(thumb, (tx, ty))
        number = slide.get("number") or i + 1
        draw.text((tx, ty + thumb_h + 5), f"{number}  {slide.get('layout') or ''}", font=label_font,
                  anchor="la", fill=(60, 60, 60))
    return sheet


def write_previews(plan: dict, folder, prefix: str = "slide") -> list[str]:
    """One PNG per slide at 96 dpi ({prefix}-01.png, ...) and contact.png; the paths written."""
    os.makedirs(folder, exist_ok=True)
    paths = []
    for i, slide in enumerate(plan.get("slides") or [], 1):
        path = os.path.join(str(folder), f"{prefix}-{i:02d}.png")
        with open(path, "wb") as fh:
            fh.write(render_png(plan, slide, 96))
        paths.append(path)
    path = os.path.join(str(folder), "contact.png")
    with open(path, "wb") as fh:
        fh.write(_png(contact_sheet(plan)))
    paths.append(path)
    return paths
