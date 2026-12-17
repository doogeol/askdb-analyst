"""Schedule blocks (```kanban, ```timeline) drawn without a script, for every place a note leaves the app:
share files, the answer report, PDF, md.to_html (design-boards.md 7).

`figure_html` gives one `<figure class="sc-fig">`: a caption, one `<svg class="sc-svg">` made of
`g rect line path circle text title` with numeric geometry only, and the same schedule as a table under
`표로 보기`. There is no script, no `style` attribute, no link, no image and no `foreignObject`; every word
is escaped by `diagram.esc`; colours come only from classes (`page_css()`, built from look.json). A block
that cannot be drawn gives the table alone with a one-line reason, and its source in a closed `<details>`.

No clock: `today` is an argument (None: no 오늘 line, no 기한 지남, the year is always written).
"""
from __future__ import annotations

import html
import math

from . import diagram, look, schedule, svg as svgcheck

LANGS = frozenset(schedule.LANGS)
COLS_MOST, CARDS_MOST = 6, 60
COL_W, COL_GAP, CARD_PAD = 220, 12, 10
NAMES_W, ROW_H, HEAD_ROW = 160, 26, 20
LABELS = 8

CLASSES = frozenset({"sc-fig", "sc-cap", "sc-data", "sc-scroll", "sc-note", "sc-svg", "sc-col", "sc-colh", "sc-card",
                     "sc-t", "sc-t2", "sc-bar", "sc-fill", "sc-ms", "sc-today", "sc-todayt", "sc-grid", "sc-wk",
                     "sc-dep", "sc-late", "sc-sec", "sc-head", *(f"sc-l{n}" for n in range(1, LABELS + 1))})
TAGS = frozenset({"figure", "figcaption", "details", "summary", "svg", "g", "rect", "line", "path", "circle", "text",
                  "title", "div", "table", "thead", "tbody", "tr", "th", "td", "p", "pre", "code"})


def attribute_ok(tag: str, name: str, value: str) -> bool | None:
    """True for a class this module writes; None for everything else (the other lists judge it)."""
    return True if name == "class" and value in CLASSES else None


def fnv1a32(text: str) -> int:
    """The label colour function (dashobj.js fnv1a32 over the UTF-8 bytes)."""
    h = 0x811C9DC5
    for byte in text.encode("utf-8"):
        h = ((h ^ byte) * 0x01000193) & 0xFFFFFFFF
    return h


def label_class(label: str) -> str:
    return f"sc-l{fnv1a32(label) % LABELS + 1}"


def n(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def esc(text) -> str:
    return diagram.esc(str(text))


# --- the style sheet ---------------------------------------------------------------------------------------------

def page_css() -> str:
    """The rules of the figure's classes. No colour is written here: they are the `--lk-*` custom properties of look.json
    (`look.page_css()`, which every page that holds figures carries: light, dark where the reader's system is dark on
    screen, light in print)."""
    labels = "".join(f".sc-svg .sc-l{i}{{fill:var(--lk-s{i})}}" for i in range(1, LABELS + 1))
    return (".sc-fig{margin:0 0 1.2em}"
            ".sc-cap{font-weight:600;margin:0 0 .4em}.sc-note{margin:.2em 0 .5em;color:var(--lk-soft);font-size:.9rem}"
            ".sc-scroll{overflow-x:auto}.sc-svg{display:block;max-width:none;font-family:var(--lk-font-sans,sans-serif)}"
            ".sc-svg .sc-col{fill:var(--lk-wash);stroke:var(--lk-rule);stroke-width:1}"
            ".sc-svg .sc-card{fill:var(--lk-node);stroke:var(--lk-rule2);stroke-width:1}"
            ".sc-svg .sc-colh,.sc-svg .sc-t{fill:var(--lk-ink);font-size:13px;font-weight:600}"
            ".sc-svg .sc-sec{fill:var(--lk-muted);font-size:12px;font-weight:600}"
            ".sc-svg .sc-t2,.sc-svg .sc-head{fill:var(--lk-soft);font-size:12px}"
            ".sc-svg .sc-bar{fill:var(--lk-blue)}.sc-svg .sc-fill{fill:var(--lk-muted)}"
            ".sc-svg .sc-ms{fill:var(--lk-acc)}"
            ".sc-svg .sc-grid{stroke:var(--lk-grid);stroke-width:1}.sc-svg .sc-wk{fill:var(--lk-paper2)}"
            ".sc-svg .sc-today{stroke:var(--lk-acc);stroke-width:1.5}"
            ".sc-svg .sc-todayt{fill:var(--lk-acc);font-size:12px;font-weight:600}"
            ".sc-svg .sc-dep{fill:none;stroke:var(--lk-muted);stroke-width:1.2}"
            ".sc-svg .sc-late{fill:var(--lk-acc);stroke:none;font-size:12px;font-weight:600}"
            ".sc-svg path.sc-late{fill:none;stroke:var(--lk-acc);stroke-width:1.5}"
            + labels
            + "@media print{.sc-fig{break-inside:avoid}.sc-scroll{overflow:visible}.sc-svg{max-width:100%;height:auto}"
              ".sc-data{display:none}}")


# --- words -------------------------------------------------------------------------------------------------------

def _day(iso: str, today) -> str:
    year, month, day = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
    return (f"{month}월 {day}일" if today is not None and today.year == year else f"{year}년 {month}월 {day}일")


def date_word(it: schedule.Item, today) -> str:
    if "range" in it.warn:
        return "날짜 확인"
    if it.start and it.end:
        return f"{_day(it.start, today)}~{_day(it.end, today)}"
    return _day(it.end or it.start, today) if (it.end or it.start) else ""


def _meta_words(m: schedule.Model, it: schedule.Item, today) -> list:
    out = [f"#{x}" for x in it.labels[:3]] + [f"@{x}" for x in it.assignees[:2]]
    if it.end or it.start:
        out.append(date_word(it, today))
    if it.priority in ("high", "low"):
        out.append(schedule.PRIORITY_WORD[it.priority])
    if it.checks:
        out.append(f"{sum(1 for s in it.checks if s.done)}/{len(it.checks)}")
    if it.progress is not None:
        out.append(f"{it.progress}%")
    return out


# --- the board ---------------------------------------------------------------------------------------------------

def _text(cls: str, x: float, y: float, words, anchor: str = "") -> str:
    mark = f' text-anchor="{anchor}"' if anchor else ""
    return f'<text class="{cls}" x="{n(x)}" y="{n(y)}"{mark}>{esc(words)}</text>'


def _board(m: schedule.Model, today):
    """(svg parts, width, height) or the reason it is not drawn."""
    cols = []
    if any(it.section < 0 for it in m.items):
        cols.append(("미분류", [it for it in m.items if it.section < 0]))
    cols += [(s.name, [it for it in m.items if it.section == k]) for k, s in enumerate(m.sections)]
    if not cols:
        return "항목이 없습니다."
    if len(cols) > COLS_MOST or len(m.items) > CARDS_MOST:
        return "열이나 카드가 많아 표로 보여 줍니다."
    parts, height = [], 0.0
    inner = COL_W - 2 * CARD_PAD
    for k, (name, items) in enumerate(cols):
        x = k * (COL_W + COL_GAP)
        y = 34.0
        cards = []
        for it in items:
            title = it.shown or "(제목 없음)"
            lines, cut = look.fit_label(title, inner - 20, 3, "name")
            words = _meta_words(m, it, today)
            late = schedule.overdue(m, it, today)
            meta = look.fit_label(" · ".join(words), inner - 20, 2, "sub")[0] if words else []
            rows = len(meta) + (1 if late else 0)
            h = 10 + len(lines) * 17 + rows * 16 + (8 if rows else 0) + 8
            g = [f"<g>{'<title>' + esc(title) + '</title>' if cut else ''}"
                 f'<rect class="sc-card" x="{n(x + CARD_PAD)}" y="{n(y)}" width="{inner}" height="{n(h)}"/>']
            for j, line in enumerate(lines):
                g.append(_text("sc-t", x + CARD_PAD + 10, y + 20 + j * 17, line))
            my = y + 10 + len(lines) * 17 + 14
            for j, line in enumerate(meta):
                g.append(_text("sc-t2", x + CARD_PAD + 10, my + j * 16, line))
            if late:   # the word after the meta, never colour alone
                g.append(_text("sc-late", x + CARD_PAD + 10, my + len(meta) * 16, "기한 지남"))
            for j, label in enumerate(it.labels[:3]):
                g.append(f'<circle class="{label_class(label)}" cx="{n(x + CARD_PAD + inner - 10 - j * 12)}" '
                         f'cy="{n(y + 10)}" r="4"/>')
            cards.append("".join(g) + "</g>")
            y += h + 8
        height = max(height, y + 4)
        parts.append(f'<rect class="sc-col" x="{x}" y="0" width="{COL_W}" height="HEIGHT"/>'
                     + _text("sc-colh", x + CARD_PAD, 22, f"{name} {len(items)}") + "".join(cards))
    width = len(cols) * COL_W + (len(cols) - 1) * COL_GAP
    return "".join(parts).replace("HEIGHT", n(height)), width, math.ceil(height)


# --- the timeline ------------------------------------------------------------------------------------------------

def _months(first: int, last: int):
    """(day number, year, month) of every first day of a month inside [first, last] and of `first`."""
    import datetime as dt
    out = []
    d = dt.date.fromordinal(first)
    out.append((first, d.year, d.month))
    year, month = d.year, d.month
    while True:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        start = dt.date(year, month, 1).toordinal()
        if start > last:
            return out
        out.append((start, year, month))


def _timeline(m: schedule.Model, today):
    import datetime as dt
    unit = schedule.pick_unit(m, today)
    geo = schedule.geometry(m, unit, today)
    if geo is None:
        return ("날짜가 있는 항목이 없어 표로 보여 줍니다." if not any(schedule.span(it) for it in m.items)
                else "기간이 너무 길어 표로 보여 줍니다.")
    first, last = schedule.axis_range(m, unit, today)
    px = schedule.UNIT_PX[unit]
    rows = schedule.layout_rows(m)
    x0 = NAMES_W
    top = 2 * HEAD_ROW
    height = top + len(rows) * ROW_H + 4
    width = x0 + geo["width"] + 8
    bars = {b["item"]: b for b in geo["bars"]}
    parts = []

    def axis(day: int) -> float:
        return x0 + (day - first) * px

    # the axis: weekends, then units and their words
    if unit in ("day", "week"):
        for d in range(first, last + 1):
            if (d + 6) % 7 >= 5:
                parts.append(f'<rect class="sc-wk" x="{n(axis(d))}" y="{top}" width="{n(px)}" height="{n(height - top)}"/>')
    for start, year, month in _months(first, last):
        end = dt.date(year + (month == 12), month % 12 + 1, 1).toordinal() - 1
        label_x = axis(max(start, first)) + 4
        if unit in ("day", "week"):
            parts.append(_text("sc-head", label_x, 14, f"{year}년 {month}월"))
        if unit == "month":
            parts.append(_text("sc-head", axis(start) + (min(end, last) - start + 1) * px / 2, top - 6, f"{month}월",
                               "middle"))
        parts.append(f'<line class="sc-grid" x1="{n(axis(start))}" y1="{HEAD_ROW if unit != "month" else 0}" '
                     f'x2="{n(axis(start))}" y2="{n(height)}"/>')
    if unit == "day":
        for d in range(first, last + 1):
            parts.append(_text("sc-head", axis(d) + px / 2, top - 6, dt.date.fromordinal(d).day, "middle"))
    elif unit == "week":
        d = first
        while d <= last:
            week = dt.date.fromordinal(d).isocalendar()[1]
            parts.append(f'<line class="sc-grid" x1="{n(axis(d))}" y1="{top - 8}" x2="{n(axis(d))}" y2="{n(height)}"/>')
            parts.append(_text("sc-head", axis(d) + 3, top - 6, f"{week}주"))
            d += 7
    elif unit == "quarter":
        for start, year, month in _months(first, last):
            if month in (1, 4, 7, 10):
                parts.append(_text("sc-head", axis(start) + 4, top - 6, f"{year}년 {(month - 1) // 3 + 1}분기"))
    if unit == "month":
        for start, year, month in _months(first, last):
            if month == 1 or start == first:
                parts.append(_text("sc-head", axis(start) + 4, 14, f"{year}년"))
    # rows
    index = {}
    for r, (kind, k) in enumerate(rows):
        y = top + r * ROW_H
        if kind == "section":
            parts.append(_text("sc-sec", 8, y + 17, look.fit_label(m.sections[k].name, NAMES_W - 16, 1, "name")[0][0]))
            continue
        it = m.items[k]
        index[k] = (r, y)
        name = look.fit_label(it.shown or "(제목 없음)", NAMES_W - 16, 1, "name")[0][0]
        parts.append(f"<g><title>{esc(it.shown)}</title>" + _text("sc-t", 8, y + 17, name) + "</g>")
        bar = bars.get(k)
        if bar is None:
            parts.append(_text("sc-t2", x0 + 6, y + 17, "날짜 없음"))
            continue
        bx, bw = x0 + bar["x"], bar["w"]
        words = f"{it.shown}, {date_word(it, today)}" + (f", {it.progress}%" if it.progress is not None else "")
        if it.milestone:
            cx, cy = bx + bw / 2, y + ROW_H / 2
            parts.append(f"<g><title>{esc(words)}</title>"
                         f'<path class="sc-ms" d="M {n(cx)} {n(cy - 8)} L {n(cx + 8)} {n(cy)} L {n(cx)} {n(cy + 8)} '
                         f'L {n(cx - 8)} {n(cy)} Z"/></g>')
        else:
            body = f'<rect class="sc-bar" x="{n(bx)}" y="{n(y + 5)}" width="{n(bw)}" height="16"/>'
            if it.progress:
                body += f'<rect class="sc-fill" x="{n(bx)}" y="{n(y + 5)}" width="{n(bw * it.progress / 100)}" height="16"/>'
            parts.append(f"<g><title>{esc(words)}</title>{body}</g>")
    # dependencies, after the bars
    ids = {it.id: k for k, it in enumerate(m.items) if it.id}
    for k, it in enumerate(m.items):
        for ref in it.after:
            before = ids.get(ref)
            if before is None or before not in bars or k not in bars:
                continue
            a, b = bars[before], bars[k]
            x1, y1 = x0 + a["x"] + a["w"], index[before][1] + ROW_H / 2
            x2, y2 = x0 + b["x"], index[k][1] + ROW_H / 2
            late = x2 < x1
            mid = x1 + 6 if not late else x2 - 6
            cls = "sc-late" if late else "sc-dep"
            parts.append(f'<path class="{cls}" d="M {n(x1)} {n(y1)} L {n(mid)} {n(y1)} L {n(mid)} {n(y2)} L {n(x2)} {n(y2)}"/>')
            if late:
                parts.append(_text("sc-late", x0 + 6, index[k][1] + 17, "순서 확인") if bars[k]["x"] > 60
                             else _text("sc-late", 8 + NAMES_W / 2, index[k][1] + 17, "순서 확인", "middle"))
    if geo["todayX"] is not None:
        tx = x0 + geo["todayX"]
        parts.append(f'<line class="sc-today" x1="{n(tx)}" y1="{HEAD_ROW}" x2="{n(tx)}" y2="{n(height)}"/>')
        parts.append(_text("sc-todayt", tx, 14, "오늘", "middle"))
    return "".join(parts), math.ceil(width), math.ceil(height)


# --- the figure --------------------------------------------------------------------------------------------------

def table_html(m: schedule.Model) -> str:
    head, rows, cut = schedule.to_rows(m)
    th = "".join(f'<th scope="col">{html.escape(c)}</th>' for c in head)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>" for row in rows)
    out = f'<div class="scroll fx-table"><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>'
    if cut:
        out += f'<p class="sc-note">… 외 {len(m.items) - schedule.MAX_ITEMS:,}행은 이 파일에 없습니다.</p>'
    return out


def _caption(m: schedule.Model, lang: str, today) -> str:
    title = m.meta["title"] or ("칸반 보드" if lang == "kanban" else "타임라인")
    when = f" · 기준일 {today.isoformat()}" if today is not None else ""
    return f'<figcaption class="sc-cap">{html.escape(title)}{html.escape(when)}</figcaption>'


def figure_html(lang: str, body: str, today, number: int = 1) -> tuple[str, bool]:
    """(HTML, drawn). `drawn` is True when the figure holds the picture (the table is then under it)."""
    lang = lang if lang in LANGS else "kanban"
    m = schedule.read(body, lang)
    cap = _caption(m, lang, today)
    source = (f'<details class="fx-code"><summary>코드 보기</summary><pre><code>{html.escape(str(body or ""))}</code></pre>'
              "</details>")
    if schedule.over_limit(m):
        return (f'<figure class="sc-fig">{cap}<p class="sc-note">항목이 많아 표로만 보여 줍니다.</p>'
                f"{table_html(m)}{source}</figure>"), False
    if not m.items and not m.sections:
        return f'<figure class="sc-fig">{cap}<p class="sc-note">{"카드가 없습니다." if lang == "kanban" else "항목이 없습니다."}</p>{source}</figure>', False
    view = m.meta["view"] or ("board" if lang == "kanban" else "timeline")
    if view == "table":
        return f'<figure class="sc-fig">{cap}{table_html(m)}</figure>', False
    made = _board(m, today) if view == "board" else _timeline(m, today)
    if isinstance(made, str):
        return f'<figure class="sc-fig">{cap}<p class="sc-note">{html.escape(made)}</p>{table_html(m)}{source}</figure>', False
    parts, width, height = made
    what = "칸반 보드" if view == "board" else "타임라인"
    label = f"{what}: {m.meta['title']}" if m.meta["title"] else what
    drawing = (f'<svg class="sc-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
               f'height="{height}" role="img" aria-label="{esc(label[:200])}">{parts}</svg>')
    if not svgcheck.safe(drawing):    # fails closed
        return (f'<figure class="sc-fig">{cap}<p class="sc-note">그림을 만들지 못해 표로 보여 줍니다.</p>'
                f"{table_html(m)}{source}</figure>"), False
    return (f'<figure class="sc-fig">{cap}<div class="sc-scroll">{drawing}</div>'
            f'<details class="sc-data"><summary>표로 보기</summary>{table_html(m)}</details></figure>'), True
