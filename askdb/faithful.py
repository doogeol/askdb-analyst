"""One static view of every block kind, for every place an answer or a note leaves the app (design: the
faithful share, export and hand-off, docs/release-notes-0.8.8.md).

What the chat shows must come out the same in a shared HTML file or link, a PDF, a wiki share and a
dashboard export: tables as tables, charts and diagrams as drawings, pictures as pictures, and a web app
the model wrote as the working app. Every outlet calls this module; nothing here reads a store or the
disk. Pure functions over text, deterministic except for `View.nonce` (one per page).

Pieces, all escaped here and all made of a short list of tags, attributes and classes (`attribute_ok`,
used by the checkers of `chat_share` and `wiki_share`, which refuse a page with anything else):
  table(...)    the chat's table: numbers right, secret columns masked by the caller, a row cap
  chart(spec)   an inline SVG drawn here from the chart spec (bar, line, area, stacked, scatter, donut) in
                the one look (`look.json`): no script, prints as vectors
  diagram(...)  `diagram_svg.figure_html` (the source in a closed <details>)
  svg(text)     a model's ```svg rebuilt from an allow-list: no script, foreignObject, event handler,
                style element, animation or reference outside the drawing (`clean_svg`)
  picture(...)  a data: address, size-capped
  kpi(...)      the chat's one-number tile
  code(...)     the chat's code block
  app(...)      the web app, running: an <iframe srcdoc> with the chat's sandbox (`allow-scripts
                allow-forms`, never allow-same-origin), the chat's boot script (`htmlapp.run_page`) and the
                app-fit size script; a banner says it is AI-made and isolated, and its code is behind
                `코드 보기`. In a PDF (`View(shots=...)`) it is a picture of its first screen, or, without a
                browser, a box that says so: an app is never silently dropped.

The page policy (`View.policy`): a srcdoc frame inherits the policy of the page around it, so the page
allows exactly the scripts of the page itself (one nonce, put on the resize handler and on every
<script> of every app here) plus the hashes of the apps' inline event handlers ('unsafe-hashes'), and
'unsafe-eval' (calculators use it). connect-src, form-action, frame-src, worker-src and base-uri are
'none', images only data: and blob:. The page itself holds no other script: the checkers refuse any.
Residual risk, said in the release notes: an app runs in the reader's browser; a script of an app can
still start a navigation of its own frame, and a browser may resolve a name before a policy refuses it.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import json
import math
import re
import secrets
from html.parser import HTMLParser

from . import codecolor, diagram_svg, htmlapp, layout_qa, look, md, schedule_svg

MAX_PICTURE = 5_000_000  # bytes of one embedded picture
MAX_POINTS = 500  # of one chart series
SERIES = 8
BANNER = "AI가 만든 앱입니다 · 격리된 상태로 실행됩니다"
CODE_VIEW = "코드 보기"
SHOT_BANNER = "AI가 만든 앱의 첫 화면입니다"
SHOT_CAPTION = "앱 화면(실행하려면 HTML로 공유)"
NO_SHOT = "이 PC에서 Edge·Chrome을 찾지 못해 앱 화면을 넣지 못했습니다. HTML로 공유하면 실행됩니다."
NOT_INCLUDED = "이 파일에는 앱을 실행하는 상태로 넣지 않았습니다(공유할 때 끈 설정)."
TOO_BIG_APP = "앱이 너무 커서(512KB 초과) 실행하지 않고 코드만 넣었습니다."
DATA_NOTE = "답의 표가 읽기 전용 사본으로 앱에 들어 있습니다."
SANDBOX = "allow-scripts allow-forms"  # exactly the chat's (ask.js runFrame); never allow-same-origin
ON = re.compile(r"on[a-z]+", re.IGNORECASE)

# --- the resize handler of the page --------------------------------------------------------------------
# Believes a size only from the window of one of its own app frames (opaque origin) and clamps it.
RESIZE = ("(function(){var F=document.getElementsByClassName(\"fx-frame\");"
          "addEventListener(\"message\",function(e){var d=e.data;if(!d||d.askdbApp!==1||d.kind!==\"fit\")return;"
          "for(var i=0;i<F.length;i++){if(F[i].contentWindow===e.source){var h=Math.ceil(Number(d.height));"
          "if(h>0&&h===h)F[i].style.height=Math.max(120,Math.min(h,2400))+\"px\";return;}}});})();")


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


# --- scripts of an app get the page's nonce -------------------------------------------------------------

class _Scripts(HTMLParser):
    """Where each <script> start tag ends (its `>`), and every inline event handler's value."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.text, self.ends, self.handlers = text, [], []
        self._lines = [0]
        for found in re.finditer("\n", text):
            self._lines.append(found.end())
        self.feed(text)
        self.close()

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        start = self._offset()
        raw = self.get_starttag_text() or ""
        if tag == "script" and self.text.startswith(raw, start):
            self.ends.append(start + len(raw) - (2 if raw.endswith("/>") else 1))
        self.handlers += [value for name, value in attrs if value and ON.fullmatch(name)]

    handle_startendtag = handle_starttag


def with_nonce(page: str, nonce: str) -> tuple[str, list[str]]:
    """(the page with ` nonce="..."` on every <script> start tag, the hashes of its inline event handlers)."""
    found = _Scripts(page)
    out, last = [], 0
    for end in found.ends:
        out += [page[last:end], f' nonce="{nonce}"']
        last = end
    out.append(page[last:])
    return "".join(out), sorted({_hash(h) for h in found.handlers})


# --- numbers and words ---------------------------------------------------------------------------------

def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def number_text(value) -> str:
    if isinstance(value, bool) or value is None:
        return "" if value is None else str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float) and math.isfinite(value):
        return f"{value:,.0f}" if abs(value) >= 1e6 else f"{value:,.6g}" if abs(value) < 1000 else f"{value:,.2f}".rstrip("0").rstrip(".")
    return str(value)


def _e(text) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def _f(value: float) -> str:
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def ticks(low: float, high: float, count: int = 5) -> list[float]:
    """Round steps covering [low, high] (as chart.js drawChart.ticks)."""
    if not high > low:
        high = low + 1
    raw = (high - low) / max(count - 1, 1)
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)
    start = math.floor(low / step) * step
    out, value = [], start
    while value < high + step * 0.5 and len(out) < 12:
        out.append(round(value, 10))
        value += step
    return out


# --- charts ---------------------------------------------------------------------------------------------

W, H = 640, 300
LEFT, RIGHT, TOP, BOTTOM = 56, 16, 14, 44
KIND_WORD = {"bar": "막대 차트", "line": "선 차트", "area": "영역 차트", "stacked": "누적 막대 차트",
             "scatter": "산점도", "donut": "도넛 차트"}


def _series(spec: dict, mask) -> tuple[list[str], list[dict]]:
    labels = [mask(str(x))[:40] for x in (spec.get("x") or [])][:MAX_POINTS]
    series = []
    for one in (spec.get("series") or [])[:SERIES]:
        if not isinstance(one, dict):
            continue
        values = [v if _num(v) else None for v in (one.get("values") or [])[:len(labels)]]
        values += [None] * (len(labels) - len(values))
        series.append({"name": mask(str(one.get("name") or ""))[:60], "values": values})
    return labels, series


def chart(spec, mask=lambda s: s) -> str:
    """The chart as HTML: title, an inline SVG, a legend and the numbers behind it in a closed <details>.
    "" when the spec holds nothing to draw. Every word is `mask`ed and escaped."""
    if not isinstance(spec, dict):
        return ""
    kind = spec.get("type") if spec.get("type") in KIND_WORD else "bar"
    labels, series = _series(spec, mask)
    values = [v for s in series for v in s["values"] if v is not None]
    if not labels or not series or not values:
        return ""
    title = mask(str(spec.get("title") or ""))[:120]
    label = f"{title} · {KIND_WORD[kind]}" if title else KIND_WORD[kind]
    if kind == "donut":
        drawing = _donut(labels, series[0]["values"], label)
    else:
        drawing = _axes(kind, labels, series, spec, label)
    if not drawing:
        return ""
    legend_items = labels if kind == "donut" else [s["name"] for s in series]
    legend = "".join(f'<span class="fx-key"><span class="fx-sw fc-s{n % SERIES + 1}"></span>{_e(name)}</span>'
                     for n, name in enumerate(legend_items[:SERIES * 2]))
    head = f'<p class="fx-chart-title">{_e(title)}</p>' if title else ""
    table = _chart_table(labels, series)
    return (f'<figure class="fx-chart">{head}<div class="fx-chart-box">{drawing}</div>'
            f'<p class="fx-legend">{legend}</p><details class="fx-more"><summary>표로 보기</summary>{table}</details>'
            "</figure>")


def _chart_table(labels: list[str], series: list[dict]) -> str:
    head = "<th></th>" + "".join(f"<th>{_e(s['name'])}</th>" for s in series)
    rows = "".join("<tr><th>" + _e(x) + "</th>" + "".join(f'<td class="r">{_e(number_text(s["values"][n]))}</td>'
                                                            for s in series) + "</tr>"
                   for n, x in enumerate(labels[:200]))
    wide = layout_qa.table_scan(["", *(str(s["name"]) for s in series)],
                                [[x, *(number_text(s["values"][n]) for s in series)] for n, x in enumerate(labels[:200])])
    return (f'<div class="scroll{" wide" if wide["wide"] else ""}"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def _axes(kind: str, labels: list[str], series: list[dict], spec: dict, label: str) -> str:
    stacked = kind == "stacked" or (kind == "area" and all(v is None or v >= 0 for s in series for v in s["values"]))
    if stacked:
        tops = [sum(s["values"][n] or 0 for s in series if (s["values"][n] or 0) > 0) for n in range(len(labels))]
        lows = [sum(s["values"][n] or 0 for s in series if (s["values"][n] or 0) < 0) for n in range(len(labels))]
        low, high = min([0, *lows]), max([0, *tops])
    else:
        found = [v for s in series for v in s["values"] if v is not None]
        low, high = min(0, min(found)), max(0, max(found))
    marks = ticks(low, high)
    low, high = min(low, marks[0]), max(high, marks[-1])
    span = (high - low) or 1
    inner_w, inner_h = W - LEFT - RIGHT, H - TOP - BOTTOM

    def y(v: float) -> float:
        return TOP + inner_h - (v - low) / span * inner_h

    out = [f'<svg class="fx-chart-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" '
           f'aria-label="{_e(label)}"><title>{_e(label)}</title>']
    for t in marks:
        out.append(f'<line class="fc-grid" x1="{LEFT}" y1="{_f(y(t))}" x2="{W - RIGHT}" y2="{_f(y(t))}"/>'
                   f'<text class="fc-tick" x="{LEFT - 6}" y="{_f(y(t) + 4)}" text-anchor="end">{_e(number_text(t))}</text>')
    count = len(labels)
    xs: list[float]
    if kind == "scatter":
        raw = spec.get("xv") if isinstance(spec.get("xv"), list) else [None] * count
        numbers = [v if _num(v) else None for v in raw[:count]] + [None] * max(0, count - len(raw))
        known = [v for v in numbers if v is not None] or [0, 1]
        xmarks = ticks(min(known), max(known))
        xlow, xhigh = min(min(known), xmarks[0]), max(max(known), xmarks[-1])
        xspan = (xhigh - xlow) or 1
        xs = [LEFT + ((v if v is not None else xlow) - xlow) / xspan * inner_w for v in numbers]
        for t in xmarks:
            out.append(f'<text class="fc-tick" x="{_f(LEFT + (t - xlow) / xspan * inner_w)}" y="{H - BOTTOM + 18}" '
                       f'text-anchor="middle">{_e(number_text(t))}</text>')
        for index, one in enumerate(series):
            for n, v in enumerate(one["values"]):
                if v is not None and numbers[n] is not None:
                    out.append(f'<circle class="fc-dot fc-s{index % SERIES + 1}" cx="{_f(xs[n])}" cy="{_f(y(v))}" r="4"/>')
    else:
        step = inner_w / count
        xs = [LEFT + step * (n + 0.5) for n in range(count)]
        every = max(1, math.ceil(count / 10))
        for n, name in enumerate(labels):
            if n % every == 0:
                short = name if len(name) <= 10 else name[:9] + "…"
                out.append(f'<text class="fc-tick" x="{_f(xs[n])}" y="{H - BOTTOM + 18}" text-anchor="middle">{_e(short)}</text>')
        if kind in ("bar", "stacked"):
            out += _bars(series, xs, step, y, stacked)
        else:
            out += _lines(kind, series, xs, y, stacked, low)
    out.append(f'<line class="fc-axis" x1="{LEFT}" y1="{_f(y(0))}" x2="{W - RIGHT}" y2="{_f(y(0))}"/></svg>')
    return "".join(out)


def _bars(series, xs, step, y, stacked) -> list[str]:
    out = []
    width = min(step * 0.8, 48 * (1 if stacked else len(series)))
    if stacked:
        for n, x in enumerate(xs):
            up = down = 0.0
            for index, one in enumerate(series):
                v = one["values"][n]
                if not v:
                    continue
                base = up if v > 0 else down
                top, bottom = sorted((y(base + v), y(base)))
                if v > 0:
                    up += v
                else:
                    down += v
                out.append(f'<rect class="fc-bar fc-s{index % SERIES + 1}" x="{_f(x - width / 2)}" y="{_f(top)}" '
                           f'width="{_f(width)}" height="{_f(max(bottom - top, 0.5))}"/>')
        return out
    each = width / len(series)
    for index, one in enumerate(series):
        for n, v in enumerate(one["values"]):
            if v is None:
                continue
            top, bottom = sorted((y(v), y(0)))
            out.append(f'<rect class="fc-bar fc-s{index % SERIES + 1}" x="{_f(xs[n] - width / 2 + each * index + 1)}" '
                       f'y="{_f(top)}" width="{_f(max(each - 2, 1))}" height="{_f(max(bottom - top, 0.5))}"/>')
    return out


def _lines(kind, series, xs, y, stacked, low) -> list[str]:
    out, below = [], [0.0] * len(xs)
    for index, one in enumerate(series):
        colour = f"fc-s{index % SERIES + 1}"
        points = []
        for n, v in enumerate(one["values"]):
            if v is None:
                continue
            level = below[n] + v if stacked else v
            points.append((xs[n], y(level), n))
        if not points:
            continue
        line = "M" + " L".join(f"{_f(px)} {_f(py)}" for px, py, _ in points)
        if kind == "area":
            base = [(xs[n], y(below[n] if stacked else max(low, 0))) for _, _, n in reversed(points)]
            shape = line + " L" + " L".join(f"{_f(px)} {_f(py)}" for px, py in base) + " Z"
            out.append(f'<path class="fc-area {colour}" d="{shape}"/>')
        out.append(f'<path class="fc-line {colour}" d="{line}"/>')
        if len(points) <= 40:
            out += [f'<circle class="fc-dot {colour}" cx="{_f(px)}" cy="{_f(py)}" r="3"/>' for px, py, _ in points]
        if stacked:
            for _, _, n in points:
                below[n] += one["values"][n] or 0
    return out


def _donut(labels: list[str], values: list, label: str) -> str:
    parts = [(name, v) for name, v in zip(labels, values) if v is not None and v > 0]
    total = sum(v for _, v in parts)
    if not parts or total <= 0:
        return ""
    cx, cy, outer, inner = W / 2, H / 2, 120, 72
    out = [f'<svg class="fx-chart-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" '
           f'aria-label="{_e(label)}"><title>{_e(label)}</title>']
    angle = -math.pi / 2
    for index, (name, v) in enumerate(parts):
        sweep = v / total * 2 * math.pi
        colour = f"fc-s{labels.index(name) % SERIES + 1}"
        if sweep >= 2 * math.pi - 1e-9:
            out.append(f'<circle class="fc-ring {colour}" cx="{_f(cx)}" cy="{_f(cy)}" r="{(outer + inner) / 2}"/>')
            break
        end = angle + sweep
        big = 1 if sweep > math.pi else 0
        p = [(cx + r * math.cos(a), cy + r * math.sin(a)) for r, a in ((outer, angle), (outer, end), (inner, end), (inner, angle))]
        out.append(f'<path class="fc-slice {colour}" d="M{_f(p[0][0])} {_f(p[0][1])} A{outer} {outer} 0 {big} 1 '
                   f'{_f(p[1][0])} {_f(p[1][1])} L{_f(p[2][0])} {_f(p[2][1])} A{inner} {inner} 0 {big} 0 '
                   f'{_f(p[3][0])} {_f(p[3][1])} Z"/>')
        middle = angle + sweep / 2
        if sweep > 0.25:
            share = f"{v / total * 100:.0f}%"
            out.append(f'<text class="fc-value" x="{_f(cx + (outer + 18) * math.cos(middle))}" '
                       f'y="{_f(cy + (outer + 18) * math.sin(middle) + 4)}" text-anchor="middle">{_e(share)}</text>')
        angle = end
    out.append(f'<text class="fc-total" x="{_f(cx)}" y="{_f(cy + 6)}" text-anchor="middle">{_e(number_text(total))}</text></svg>')
    return "".join(out)


# --- a model's SVG, rebuilt from an allow-list -------------------------------------------------------------

SVG_ELEMENTS = frozenset({"svg", "g", "defs", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
                          "text", "tspan", "title", "desc", "lineargradient", "radialgradient", "stop", "clippath",
                          "mask", "pattern", "marker", "symbol", "use"})
SVG_CASE = {"lineargradient": "linearGradient", "radialgradient": "radialGradient", "clippath": "clipPath"}
SVG_DROP = frozenset({"script", "style", "foreignobject", "iframe", "object", "embed", "a", "image", "audio", "video",
                      "animate", "animatetransform", "animatemotion", "set", "switch", "metadata", "link", "meta",
                      "base", "feimage", "handler", "listener", "filter"})
SVG_ATTRS = frozenset("""x y x1 y1 x2 y2 cx cy r rx ry width height d points viewbox fill stroke stroke-width
stroke-linecap stroke-linejoin stroke-dasharray stroke-dashoffset stroke-opacity fill-opacity fill-rule clip-rule
opacity transform text-anchor dominant-baseline font-size font-family font-weight font-style letter-spacing
offset stop-color stop-opacity gradientunits gradienttransform patternunits patterncontentunits
preserveaspectratio id class role aria-label aria-hidden dx dy rotate markerwidth markerheight refx refy orient
markerunits clip-path mask marker-start marker-mid marker-end href xlink:href xmlns xmlns:xlink spreadmethod
fx fy visibility display vector-effect paint-order textlength lengthadjust""".split())
SVG_CASE_ATTRS = {"viewbox": "viewBox", "gradientunits": "gradientUnits", "gradienttransform": "gradientTransform",
                  "patternunits": "patternUnits", "patterncontentunits": "patternContentUnits",
                  "preserveaspectratio": "preserveAspectRatio", "markerwidth": "markerWidth",
                  "markerheight": "markerHeight", "refx": "refX", "refy": "refY", "markerunits": "markerUnits",
                  "spreadmethod": "spreadMethod", "textlength": "textLength", "lengthadjust": "lengthAdjust"}
_URL = re.compile(r"url\s*\(", re.IGNORECASE)
_LOCAL_URL = re.compile(r"url\(\s*#[A-Za-z][\w.-]{0,80}\s*\)")
_ID = re.compile(r"[A-Za-z][\w.-]{0,80}")
_BAD_VALUE = re.compile(r"javascript:|data:|vbscript:|expression\(|@import|\\|&#|<", re.IGNORECASE)
MAX_SVG = 300_000


class _SvgClean(HTMLParser):
    def __init__(self, prefix: str):
        super().__init__(convert_charrefs=True)
        self.prefix, self.out, self.stack, self.drop, self.dropped, self.ok = prefix, [], [], 0, 0, False

    def _start(self, tag: str, attrs, closed: bool) -> None:
        if self.drop or tag in SVG_DROP or tag not in SVG_ELEMENTS or (tag != "svg" and not self.stack) \
                or (tag == "svg" and not self.stack and self.ok):
            self.dropped += 1
            if not closed:
                self.drop += 1  # its end tag, and every tag inside, is counted off
            return
        if tag == "svg" and not self.stack:
            self.ok = True
        kept = [' class="fx-user-svg"'] if not self.stack else []
        for name, value in attrs:
            value = (value or "").strip()
            if name not in SVG_ATTRS or ON.fullmatch(name) or _BAD_VALUE.search(value) or len(value) > 20_000:
                self.dropped += 1
                continue
            if name == "class":
                if not self.stack:
                    continue
                value = " ".join("u-" + c for c in value.split() if re.fullmatch(r"[\w-]{1,40}", c))
                if not value:
                    continue
            elif name in ("href", "xlink:href"):
                if not (value.startswith("#") and _ID.fullmatch(value[1:])):
                    self.dropped += 1
                    continue
                value = "#" + self.prefix + value[1:]
            elif name == "id":
                if not _ID.fullmatch(value):
                    continue
                value = self.prefix + value
            elif name in ("xmlns", "xmlns:xlink"):
                if (name, value) not in (("xmlns", "http://www.w3.org/2000/svg"), ("xmlns:xlink", "http://www.w3.org/1999/xlink")):
                    continue
            elif _URL.search(value):
                if not _LOCAL_URL.fullmatch(value):
                    self.dropped += 1
                    continue
                value = "url(#" + self.prefix + value[value.index("#") + 1:]
            kept.append(f' {SVG_CASE_ATTRS.get(name, name)}="{_e(value)}"')
        self.out.append(f"<{SVG_CASE.get(tag, tag)}{''.join(kept)}{'/' if closed else ''}>")
        if not closed:
            self.stack.append(tag)

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, True)

    def handle_endtag(self, tag):
        if self.drop:
            self.drop -= 1
            return
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
            self.out.append(f"</{SVG_CASE.get(tag, tag)}>")
        elif tag in self.stack:  # a tag left open: closed with its parent
            while self.stack and self.stack[-1] != tag:
                self.out.append(f"</{SVG_CASE.get(self.stack[-1], self.stack.pop())}>")
            self.out.append(f"</{SVG_CASE.get(tag, self.stack.pop())}>")

    def handle_data(self, data):
        if not self.drop and self.stack:
            self.out.append(html.escape(data, quote=False))

    def handle_comment(self, data):
        self.dropped += 1

    handle_decl = handle_pi = unknown_decl = handle_comment


def clean_svg(text: str, prefix: str = "s1-") -> tuple[str | None, int]:
    """(the drawing rebuilt from the allow-list, how many things were taken out); None when there is no
    standalone <svg> to draw. Ids are prefixed so that two drawings of one page never share one."""
    if not isinstance(text, str) or len(text) > MAX_SVG:
        return None, 0
    body = re.sub(r"^\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--.*?-->\s*)*", "", text.strip(), flags=re.S)
    if not body[:4].lower() == "<svg":
        return None, 0
    parser = _SvgClean(prefix)
    try:
        parser.feed(body)
        parser.close()
    except Exception:  # noqa: BLE001 - whatever the parser chokes on is not drawn
        return None, 0
    while parser.stack:
        parser.out.append(f"</{SVG_CASE.get(parser.stack[-1], parser.stack.pop())}>")
    out = "".join(parser.out)
    if not parser.ok or not out.startswith("<svg"):
        return None, parser.dropped
    return out, parser.dropped


# --- the view of one page -------------------------------------------------------------------------------

class View:
    """One page's pieces. `apps`: run apps in their frames (False: a box that says the app was left out).
    `shots`: a dict page -> PNG bytes or None, for a page that cannot run scripts (a PDF): an app becomes its
    picture, or a box without one. `mask`: every word goes through it (the caller's secret masking)."""

    def __init__(self, apps: bool = True, shots: dict | None = None, mask=lambda s: s):
        self.apps, self.shots, self.mask = apps, shots, mask
        self.nonce = secrets.token_urlsafe(18)
        self.handlers: set[str] = set()
        self.counts = dict.fromkeys(("tables", "charts", "diagrams", "diagrams_failed", "diagrams_fixed", "diagrams_unfixed",
                                     "svgs", "svgs_failed",
                                     "pictures", "kpis", "code", "apps", "apps_running", "apps_shot", "apps_boxed",
                                     "apps_data", "schedules", "schedules_table"), 0)
        self._svgs = 0
        self.today = dt.date.today()  # the export's date: a schedule's 오늘 line is this day's (the one clock read)

    # policy ---------------------------------------------------------------------------------------------

    WALLS = ("style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; "
             "connect-src 'none'; form-action 'none'; frame-src 'none'; child-src 'none'; worker-src 'none'; "
             "manifest-src 'none'; object-src 'none'; base-uri 'none'")

    def policies(self) -> list[str]:
        """The page's Content-Security-Policies, each enforced on its own (a srcdoc frame inherits them all).
        Without a running app: one, with no script at all. With one: (1) only the page's nonce, the apps'
        handler hashes and eval, (2) only inline scripts and eval, no address: together, a script runs only
        when it is inline and carries the nonce, so no nonce'd `<script src>` can fetch anything."""
        if not self.counts["apps_running"]:
            return [f"default-src 'none'; script-src 'none'; {self.WALLS}"]
        hashes = ["'unsafe-hashes'", *sorted(self.handlers)] if self.handlers else []
        first = " ".join([f"'nonce-{self.nonce}'", "'unsafe-eval'", *hashes])
        return [f"default-src 'none'; script-src {first}; {self.WALLS}",
                f"default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; {self.WALLS}"]

    def policy(self) -> str:
        """The first of `policies` (tests and the inner page read it)."""
        return self.policies()[0]

    def metas(self) -> str:
        return ('<meta http-equiv="x-dns-prefetch-control" content="off">\n'
                + "".join(f'<meta http-equiv="Content-Security-Policy" content="{_e(p)}">\n' for p in self.policies()))

    def header_policy(self) -> str:
        """The same walls as one response header of a share link (comma: several policies), with what only a
        header can say: no framing, and a sandbox of its own (scripts only when the page runs apps)."""
        sandbox = f"sandbox {SANDBOX}" if self.counts["apps_running"] else "sandbox"
        return ", ".join(p + f"; frame-ancestors 'none'; {sandbox}" for p in self.policies())

    def script(self) -> str:
        """The page's one script (the resize handler), or nothing when no app runs."""
        return f'<script nonce="{self.nonce}">{RESIZE}</script>' if self.counts["apps_running"] else ""

    # pieces ---------------------------------------------------------------------------------------------

    def table(self, columns, rows, secret=(), limit: int = 1000, truncated: bool = False,
              hidden: str = htmlapp.HIDDEN) -> str:
        columns = [self.mask(str(c)) for c in (columns or [])][:100]
        rows = [r for r in (rows or []) if isinstance(r, (list, tuple))]
        shown = rows[:limit]
        self.counts["tables"] += 1
        grid = []   # what each cell says, once masked: the text the static checker reads
        for row in shown:
            cells = []
            for n in range(len(columns)):
                value = row[n] if n < len(row) else None
                if n < len(secret) and secret[n] and value is not None:
                    cells.append(hidden)
                elif _num(value):
                    cells.append(number_text(value))
                else:
                    cells.append("" if value is None else self.mask(" ".join(str(value).split())[:300]))
            grid.append(cells)
        found = layout_qa.table_scan(columns, grid)
        wordy = {n: ' class="any"' for n in found["tokens"]}
        head = "".join(f'<th scope="col"{wordy.get(n, "")}>{_e(c)}</th>' for n, c in enumerate(columns))
        body = []
        for row, texts in zip(shown, grid):
            cells = []
            for n in range(len(columns)):
                value = row[n] if n < len(row) else None
                text = layout_qa.bind_arrows(texts[n])
                if n < len(secret) and secret[n] and value is not None:
                    cells.append(f"<td>{_e(text)}</td>")
                elif _num(value):
                    cells.append(f'<td class="r">{_e(text)}</td>')
                else:
                    cells.append(f"<td{wordy.get(n, '')}>{_e(text)}</td>")
            body.append("<tr>" + "".join(cells) + "</tr>")
        keep = " fx-keep" if len(shown) <= 25 else ""
        wide = " wide" if found["wide"] else ""
        out = (f'<div class="scroll fx-table{keep}{wide}"><table><thead><tr>{head}</tr></thead>'
               f'<tbody>{"".join(body)}</tbody></table></div>')
        more = len(rows) - len(shown)
        if more > 0:
            out += f'<p class="meta">… 외 {more:,}행은 이 파일에 없습니다.</p>'
        elif truncated:
            out += '<p class="meta">조회 결과가 더 있었지만 일부만 가져온 것입니다.</p>'
        return out

    def chart(self, spec) -> str:
        drawn = chart(spec, self.mask)
        if drawn:
            self.counts["charts"] += 1
        return drawn

    def diagram(self, lang: str, source: str) -> str:
        number = self.counts["diagrams"] + self.counts["diagrams_failed"] + 1
        figure, drawn, qa = diagram_svg.figure_parts(lang, self.mask(source), number)
        self.counts["diagrams" if drawn else "diagrams_failed"] += 1
        diagram_svg.tally_qa(self.counts, qa)
        return figure

    def schedule(self, lang: str, source: str) -> str:
        figure, drawn = schedule_svg.figure_html(lang, self.mask(source), self.today)
        self.counts["schedules" if drawn else "schedules_table"] += 1
        return figure

    def svg(self, source: str) -> str:
        self._svgs += 1
        drawn, _ = clean_svg(self.mask(source), f"u{self._svgs}-")
        code = f'<details class="fx-code"><summary>{CODE_VIEW}</summary><pre><code>{_e(source)}</code></pre></details>'
        if drawn is None:
            self.counts["svgs_failed"] += 1
            return f'<div class="fx-box"><p>SVG 그림을 그리지 못했습니다.</p>{code}</div>'
        self.counts["svgs"] += 1
        return f'<figure class="fx-svg">{drawn}{code}</figure>'

    def picture(self, data: bytes, kind: str, alt: str = "") -> str:
        if kind not in ("image/png", "image/jpeg", "image/webp", "image/gif") or len(data) > MAX_PICTURE:
            return f'<p class="gone">[그림: {_e(self.mask(alt))} — 너무 커서 넣지 않았습니다]</p>'
        self.counts["pictures"] += 1
        address = f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
        return f'<figure class="fx-pic"><img src="{address}" alt="{_e(self.mask(alt))}"></figure>'

    def kpi(self, label, value) -> str:
        self.counts["kpis"] += 1
        text = number_text(value) if _num(value) else self.mask(str("" if value is None else value))
        return (f'<div class="fx-kpi"><span class="fx-kpi-label">{_e(self.mask(str(label)))}</span>'
                f"<strong>{_e(text)}</strong></div>")

    def code(self, lang: str, text: str) -> str:
        self.counts["code"] += 1
        text = self.mask(text)
        extra = "\n" if text.startswith("\n") else ""
        note = codecolor.note(text)
        return (f"<pre><code>{extra}{codecolor.render(lang or '', text)}</code></pre>"
                + (f'<p class="codenote">{_e(note)}</p>' if note else ""))

    def app(self, page: str, title: str = "", data: dict | None = None) -> str:
        """A web app: running in its frame, its picture, or a box (see the class)."""
        self.counts["apps"] += 1
        name = self.mask(title or _page_title(page) or "웹 앱")[:80]
        code = (f'<details class="fx-code"><summary>{CODE_VIEW}</summary>'
                f'<pre><code>{codecolor.render("html", self.mask(page))}</code></pre></details>')
        bar = f'<div class="fx-app-bar"><span class="fx-app-name">{_e(name)}</span><span class="fx-app-note">{BANNER}</span></div>'
        if len(page.encode("utf-8", "replace")) > htmlapp.MAX_APP:
            self.counts["apps_boxed"] += 1
            return f'<figure class="fx-app">{bar}<p class="fx-app-say">{TOO_BIG_APP}</p>{code}</figure>'
        if self.shots is not None:
            bar = bar.replace(BANNER, SHOT_BANNER)
            shot = self.shots.get(page)
            if shot:
                self.counts["apps_shot"] += 1
                address = "data:image/png;base64," + base64.b64encode(shot).decode("ascii")
                return (f'<figure class="fx-app fx-shot">{bar}<img src="{address}" alt="{_e(name)} 앱 화면">'
                        f"<figcaption>{SHOT_CAPTION}</figcaption></figure>")
            self.counts["apps_boxed"] += 1
            peek = "\n".join(self.mask(page).splitlines()[:8])
            return (f'<figure class="fx-app fx-shot">{bar}<p class="fx-app-say">{NO_SHOT}</p>'
                    f'<details class="fx-code"><summary>코드 앞부분</summary><pre><code>{_e(peek)}</code></pre></details></figure>')
        if not self.apps:
            self.counts["apps_boxed"] += 1
            return f'<figure class="fx-app">{bar}<p class="fx-app-say">{NOT_INCLUDED}</p>{code}</figure>'
        self.counts["apps_running"] += 1
        if data is not None:
            self.counts["apps_data"] += 1
        fit = secrets.token_hex(12)
        inner = htmlapp.run_page(page, data, fit).decode("utf-8", "replace")
        inner, handlers = with_nonce(inner, self.nonce)
        self.handlers.update(handlers)
        meta = self.metas().replace("\n", "")
        inner, found = re.subn(r"^\s*(<!doctype[^>]*>)", lambda m: m[1] + meta, inner, count=1, flags=re.IGNORECASE)
        if not found:
            inner = meta + inner
        said = f'<p class="fx-app-data">{DATA_NOTE}</p>' if data is not None else ""
        return (f'<figure class="fx-app">{bar}{said}<iframe class="fx-frame" sandbox="{SANDBOX}" '
                f'referrerpolicy="no-referrer" title="{_e(name)} 실행 화면" srcdoc="{_e(inner)}"></iframe>{code}</figure>')

    # Markdown ---------------------------------------------------------------------------------------------

    def fence(self, lang: str, text: str, top: bool = True, apps_data: dict | None = None,
              app_number: list | None = None, svg_ok=None) -> str | None:
        """A fenced block as the chat draws it, or None for an ordinary code block (the caller draws it)."""
        if not top:
            return None
        if lang in diagram_svg.LANGS:
            return self.diagram(lang, text)
        if lang in schedule_svg.LANGS:
            return self.schedule(lang, text)
        if htmlapp.is_page(lang, text):
            return self.app(text, data=apps_data)
        if lang == "svg" and (svg_ok is None or svg_ok()):
            return self.svg(text)
        if lang == "chart":
            try:
                spec = json.loads(text)
            except ValueError:
                return None
            return self.chart(spec) or None
        if lang == "kpi":
            try:
                spec = json.loads(text)
            except ValueError:
                return None
            if isinstance(spec, dict) and "label" in spec:
                return self.kpi(spec.get("label"), spec.get("value"))
            return None
        return None


def _page_title(page: str) -> str:
    found = re.search(r"<title[^>]*>([^<]{1,200})</title", page or "", re.IGNORECASE)
    return " ".join(found[1].split()) if found else ""


# --- what a page may hold of these pieces (the checkers of chat_share and wiki_share) ---------------------

TAGS = frozenset({"figure", "figcaption", "details", "summary", "iframe", "svg", "g", "rect", "circle", "path", "line",
                  "text", "title", "desc", "defs", "ellipse", "polyline", "polygon", "tspan", "lineargradient",
                  "radialgradient", "stop", "clippath", "mask", "pattern", "marker", "symbol", "use", "img"})
CLASSES = frozenset({"any", "scroll wide", "scroll fx-table wide", "scroll fx-table fx-keep wide",
                     "fx-chart", "fx-chart-title", "fx-chart-box", "fx-chart-svg", "fx-legend", "fx-key", "fx-more",
                     "fx-code", "fx-box", "fx-svg", "fx-user-svg", "fx-pic", "fx-kpi", "fx-kpi-label", "fx-app",
                     "fx-app fx-shot", "fx-app-bar", "fx-app-name", "fx-app-note", "fx-app-say", "fx-app-data",
                     "fx-frame", "scroll fx-table", "scroll fx-table fx-keep", "fc-grid", "fc-tick", "fc-axis",
                     "fc-total", "fc-value",
                     *(f"fx-sw fc-s{n}" for n in range(1, SERIES + 1)),
                     *(f"fc-{k} fc-s{n}" for k in ("bar", "dot", "line", "area", "slice", "ring") for n in range(1, SERIES + 1))})
CLASSES |= schedule_svg.CLASSES  # a drawn 칸반 보드 / 타임라인 (the checkers take their classes from here)
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_PATH = re.compile(r"[MLAZ0-9 .\-]+")


def attribute_ok(tag: str, name: str, value: str, in_user_svg: bool = False) -> bool | None:
    """True or False for what this module puts in a page; None when it is not this module's to judge."""
    if in_user_svg:
        if name == "class":
            return value == "fx-user-svg" or all(c.startswith("u-") for c in value.split())
        if ON.fullmatch(name) or _BAD_VALUE.search(value):
            return False
        if name in ("href", "xlink:href"):
            return value.startswith("#") and bool(_ID.fullmatch(value[1:]))
        if _URL.search(value) and not _LOCAL_URL.fullmatch(value.strip()):
            return False
        return name in SVG_ATTRS
    if name == "class" and value in CLASSES:
        return True
    if tag == "iframe":
        return {"class": value == "fx-frame", "sandbox": value == SANDBOX, "referrerpolicy": value == "no-referrer",
                "title": True, "srcdoc": True}.get(name, False)
    # The chart's own drawing: what fits is allowed here; anything else is left to the other lists (None).
    if tag == "svg" and name in ("xmlns", "viewbox", "role", "aria-label"):
        ok = {"xmlns": value == "http://www.w3.org/2000/svg", "role": value == "img",
              "viewbox": bool(re.fullmatch(r"0 0 \d+ \d+", value)), "aria-label": True}[name]
        return True if ok else None
    if tag in ("rect", "line", "circle", "text", "path") and name in ("x", "y", "width", "height", "x1", "y1", "x2",
                                                                    "y2", "cx", "cy", "r", "d", "text-anchor"):
        if name == "d":
            ok = bool(_PATH.fullmatch(value))
        elif name == "text-anchor":
            ok = value in ("start", "middle", "end")
        else:
            ok = bool(_NUMBER.fullmatch(value))
        return True if ok else None
    if tag == "th" and name == "scope":
        return value == "col"
    return None


# --- the style sheet --------------------------------------------------------------------------------------

def _css_string(text: str) -> str:
    return '"' + "".join(c if c.isalnum() or c in " ·-_:./()[]" or ord(c) > 127 else f"\\{ord(c):x} " for c in text) + '"'


def css(title: str = "", date: str = "") -> str:
    """What a page with these pieces adds to its style sheet; `title` and `date` go in the printed page's
    margins (Chrome 131+ draws @page margin boxes; older browsers print without them)."""
    series = "".join(f".fc-s{n}{{--fc:var(--lk-s{n})}}" for n in range(1, SERIES + 1))
    margins = ""
    if title or date:
        margins = (f"@page{{margin:16mm 14mm;@top-left{{content:{_css_string(title[:80])};font-size:9pt;color:#5a6580}}"
                   f"@top-right{{content:{_css_string(date)};font-size:9pt;color:#5a6580}}"
                   '@bottom-right{content:counter(page) " / " counter(pages);font-size:9pt;color:#5a6580}}')
    return (look.page_css() + series + """
.fx-chart{margin:0 0 1.2em}.fx-chart-title{font-weight:600;margin:0 0 .3em}
.fx-chart-svg{display:block;width:100%;max-width:720px;height:auto;font-family:var(--lk-font-sans)}
.fc-grid{stroke:var(--lk-grid);stroke-width:1}.fc-axis{stroke:var(--lk-axis);stroke-width:1}
.fc-tick{fill:var(--lk-soft);font-size:12px}.fc-value{fill:var(--lk-ink);font-size:12px;font-weight:600}
.fc-total{fill:var(--lk-ink);font-size:20px;font-weight:600}
.fc-bar,.fc-dot,.fc-slice{fill:var(--fc)}.fc-line{fill:none;stroke:var(--fc);stroke-width:2}
.fc-area{fill:var(--fc);fill-opacity:.16;stroke:none}.fc-ring{fill:none;stroke:var(--fc);stroke-width:48}
.fc-slice{stroke:var(--lk-paper);stroke-width:2}
.fx-legend{display:flex;flex-wrap:wrap;gap:.3em 1em;margin:.3em 0 0;font-size:.85rem;color:var(--soft)}
.fx-sw{display:inline-block;width:.75em;height:.75em;border-radius:2px;margin-right:.35em;background:var(--fc);vertical-align:-.05em}
.fx-more,.fx-code{margin:.4em 0 0}.fx-more summary,.fx-code summary{cursor:pointer;font-size:.85rem;color:var(--soft)}
.fx-more table{margin-top:.4em}
.fx-svg,.fx-pic{margin:0 0 1em}.fx-user-svg{display:block;max-width:100%;height:auto}
.fx-pic img{display:block;max-width:100%;height:auto;border-radius:6px}
.fx-kpi{display:inline-flex;flex-direction:column;gap:.1em;margin:0 0 1em;padding:.7rem 1rem;border:1px solid var(--line);border-radius:10px;background:var(--sub);min-width:10rem}
.fx-kpi-label{font-size:.85rem;color:var(--soft)}.fx-kpi strong{font-size:1.9rem;line-height:1.2;font-variant-numeric:tabular-nums}
.fx-box{border:1px dashed var(--line);border-radius:8px;padding:.6rem .8rem;margin:0 0 1em}
.fx-app{margin:0 0 1.2em;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--bg)}
.fx-app-bar{display:flex;flex-wrap:wrap;gap:.2em .8em;align-items:baseline;padding:.45rem .8rem;background:var(--sub);border-bottom:1px solid var(--line);font-size:.85rem}
.fx-app-name{font-weight:600}.fx-app-note{color:var(--soft)}
.fx-app-say,.fx-app-data{margin:.6rem .8rem;color:var(--soft);font-size:.9rem}
.fx-frame{display:block;width:100%;height:360px;border:0;background:#fff}
.fx-app>.fx-code{margin:0;padding:.3rem .8rem .5rem;border-top:1px solid var(--line)}
.fx-shot img{display:block;width:100%;height:auto}.fx-shot figcaption{padding:.3rem .8rem;font-size:.85rem;color:var(--soft)}
.fx-table th[scope]{white-space:normal;word-break:keep-all}
.any{overflow-wrap:anywhere;min-width:12ch}
.wide::after{content:"옆으로 밀어 더 보기";display:block;position:sticky;left:0;font-size:.85rem;color:var(--soft)}
@media print{
  .fx-chart,.fx-svg,.fx-pic,.fx-kpi,.fx-app,.fx-box,.fx-keep,.dg-fig,.callout,pre{break-inside:avoid}
  thead{display:table-header-group}tr{break-inside:avoid}
  .fx-more,.fx-code,.dg-src,.dg-tools{display:none}
  .fx-frame{display:none}.wide::after{display:none}
}
""" + schedule_svg.page_css() + margins)
