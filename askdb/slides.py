"""One deck model for the web viewer and the .pptx file, so the preview is what downloads.

Deck  = {"title": str, "source": "block"|"auto", "date": "YYYY-MM-DD", "project": str, "template": str,
         "slides": [Slide]}                                                   at most MAX_SLIDES slides
Slide = {"title": str, "kind": KIND, "subtitle"?: str, "blocks": [Block], "notes"?: str}
KIND  = "title" (the cover) | "summary" (한눈에 보기) | "section" | "content" | "two_column" | "table" | "chart"
        | "diagram" | "kpi" | "quote" | "image" | "appendix"     (askdb/slide_theme.LAYOUTS names the layouts)
Block = bullets{items:[{text, level 0-2}]} | para{text} | note{text} | callout{kind, title, text}
      | code{lang, text, more}                     a monospace panel; `more` lines went to the appendix
      | table{columns, rows, note, numeric}       one page of a table (rows per slide: the 표 최대 행 option)
      | chart{spec, note}                          a native chart (chart.chart_spec's dict)
      | diagram{lang, text, svg, width, height, piece?, caption}
                                                   a ```diagram / ```mermaid fence laid out by diagram_svg; the
                                                   viewer shows `svg`, the .pptx draws the scene as native shapes;
                                                   `piece` {spec}: one part of a drawing too big for one slide
      | kpi{items:[{label, value, unit, delta}]}  tiles of a ```kpi fence
      | image{ref: {chat: name} | {read: sha, source}, alt, width, height} | image{svg, alt}
      | app{title, text}                           a web app the answer made: a card, never its HTML
Texts keep inline Markdown and keyword marks ({{k:…}}): the writers draw them (slide_plan); table cells and
code are literal. A slide's notes (the speaker notes) hold the full explanation, the whole table, the chart's
numbers, a diagram's source, where the data came from and how the slides were made.

Options (OPTION_DEFAULTS, the export dialog): template, density (brief: summary and drawings; detailed: every
text, section slides, full code), rows per table slide, code, notes, cover, marks. Everything from outside is
cleaned and cut, and the work is bounded: MAX_SLIDES slides, MAX_CELLS table cells, MAX_PICTURES pictures.
"""
from __future__ import annotations

import io
import json
import math
import re
import unicodedata

from . import chart as chart_spec_layer, cite, diagram_svg, keywords, layout_qa, md, visual_plan, slide_measure, slide_theme, slide_focus

MAX_SLIDES = 60
MAX_BULLETS = 7
MAX_TABLE_ROWS = 12          # of one slide, by default (option rows)
MAX_TABLE_PAGES = 4          # a longer table: its first page, a summary line and the whole in the notes
MAX_COLUMN_PAGES = 3         # a table too wide: its columns on at most this many slides
MAX_CELLS = 6000             # table cells shown in one deck; the rest are in the notes
MAX_CODE_LINES = 20
MAX_APPENDIX_CODE_SLIDES = 5
MAX_CATEGORIES = 50
MAX_PICTURES = 12
MAX_PICTURE_BYTES = 20_000_000
MAX_PICTURE_PIXELS = 40_000_000
MAX_PICTURE_SIDE = 2400      # a bigger picture is made smaller before it goes in the file
MAX_DIAGRAM_PIECES = 6
MAX_NOTES = 20000            # characters of one slide's notes
MAX_NOTE_ROWS = 2000
MAX_KPI = 8
MORE = " (계속)"
SUMMARY_TITLE = "한눈에 보기"

PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
# The light look's chart colours (look.json), as the writer takes them: series slots, grid, muted text, 기타.
SERIES = tuple(slide_theme.series("light"))
CHART_GRID, CHART_MUTED, CHART_OTHER = (slide_theme.palette("light")[k] for k in ("grid", "muted", "axis"))

# The export dialog's choices (static/slides.js remembers them; the route reads them from the query string).
#   template  밝은 / 어두운 테마        density  간단 / 보통 / 자세히 (how many slides)
#   rows      표 최대 행 (per slide)     code     코드 포함        notes  노트 포함
#   cover     제목 슬라이드 포함         marks    키워드 색 포함 ({{k:..}} marks as coloured runs, else plain)
OPTION_DEFAULTS = {"template": "light", "density": "normal", "rows": 12, "code": True, "notes": True,
                   "cover": True, "marks": True}
TEMPLATES, DENSITIES = ("light", "dark"), ("brief", "normal", "detailed")
ROWS_RANGE = (6, 20)


def options(given=None) -> dict:
    """The export options, every one checked: unknown or bad values take the default. `given` may be a dict
    or a query string mapping ("0"/"1", "false"/"true" for the switches)."""
    given = given or {}
    out = dict(OPTION_DEFAULTS)
    if given.get("template") in TEMPLATES:
        out["template"] = given["template"]
    if given.get("density") in DENSITIES:
        out["density"] = given["density"]
    rows = given.get("rows")
    if isinstance(rows, str) and rows.isascii() and rows.isdigit() and len(rows) <= 3:
        rows = int(rows)
    if type(rows) is int:
        out["rows"] = min(max(rows, ROWS_RANGE[0]), ROWS_RANGE[1])
    for key in ("code", "notes", "cover", "marks"):
        value = given.get(key)
        if value in (True, "1", "true", "on"):
            out[key] = True
        elif value in (False, "0", "false", "off"):
            out[key] = False
    return out


_BAD_XML = re.compile("[\x00-\x08\x0b-\x1f\ud800-\udfff￾￿]")
_NUMERIC = re.compile(r"[+-]?[0-9][0-9,]*(\.[0-9]+)?%?")
_CHAT_PICTURE = re.compile(r"(?:^|/)images/([0-9a-f]{20}\.(?:png|jpg|webp))$")
_CALLOUT = re.compile(r"\[!(note|info|tip|warn|warning|caution|important)\][ \t]*(.*)", re.IGNORECASE | re.DOTALL)
_SENTENCE = re.compile(r"(?<=[.!?。])\s+|(?<=다\.)|(?<=요\.)|\n+")


def _clean(value) -> str:
    return _BAD_XML.sub(" ", str(value))


def _cut(text: str, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _width(text: str) -> int:
    """Display width: a Korean (wide) character counts two."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _cut_width(text: str, limit: int) -> str:
    used = 0
    for i, char in enumerate(text[:limit + 1]):
        used += 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if used > limit:
            return text[:i] + "…"
    return text


# ---- keyword marks ({{k:..}}) ----------------------------------------------------------------------------

MARK_KINDS = keywords.KINDS


def mark_parts(text: str) -> list[dict]:
    """[{text} | {kind, text}] of a text with keyword marks `{{x:words}}`: keywords.split, the one rule of the app
    (an unknown letter or a broken marker keeps its words, at most keywords.MAX_MARKS marks a line)."""
    text = str(text or "")
    if "{{" not in text:
        return [{"text": text}] if text else []
    return [p for p in keywords.split(text)[0] if p["text"]]


def strip_marks(text) -> str:
    """The words alone, every keyword mark taken out (titles, table cells, notes, code)."""
    return "".join(part["text"] for part in mark_parts(text)) if "{{" in str(text or "") else str(text or "")


# ---- tables -------------------------------------------------------------------------------------------------

def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):  # as the page shows it (ui.js `num`): at most 10 decimals, no trailing zeros
        if not math.isfinite(value):
            return str(value)
        return f"{value:,.10f}".rstrip("0").rstrip(".")
    return strip_marks(str(value))


def _shows_result(sections, result: dict) -> bool:
    """Keep an answer's table in context. Suppress only an exact, complete duplicate.

    Compare the entire source table before pagination, not a prefix, rounded numbers or
    shortened cells from the slide. Different row order, units and identifiers matter.
    """
    columns, rows = result.get("columns"), result.get("rows")
    if not columns or not rows or result.get("truncated") or len(columns) * len(rows) > MAX_CELLS:
        return False
    for _, blocks in sections:
        for block in blocks:
            if block["type"] != "table" or block["columns"] != columns or len(block["rows"]) != len(rows):
                continue
            if all(len(line) == len(values) == len(columns)
                   and all(value is not None and cell == str(value) for cell, value in zip(line, values))
                   for line, values in zip(block["rows"], rows)):
                return True
    return False


def _numeric_columns(columns: list, rows: list) -> list[bool]:
    flags = []
    for i in range(len(columns)):
        values = [r[i] for r in rows if i < len(r) and r[i] not in (None, "")]
        flags.append(bool(values) and all(
            (isinstance(v, (int, float)) and not isinstance(v, bool))
            or (isinstance(v, str) and _NUMERIC.fullmatch(v.strip())) for v in values))
    return flags


def _tsv(columns: list, rows: list, limit: int = MAX_NOTES) -> str:
    """A table as tab-separated lines for the notes, cut at `limit` characters with the rows left said."""
    def line(values) -> str:
        return "\t".join(" ".join(_cell(v).split()) for v in values)

    out, used = [line(columns)], 0
    for i, row in enumerate(rows[:MAX_NOTE_ROWS]):
        text = line(row)
        used += len(text) + 1
        if used > limit - 200:
            out.append(f"… 이하 {len(rows) - i:,}행은 askdb 에서 내려받으세요(CSV·Excel).")
            return "\n".join(out)
        out.append(text)
    if len(rows) > MAX_NOTE_ROWS:
        out.append(f"… 이하 {len(rows) - MAX_NOTE_ROWS:,}행은 askdb 에서 내려받으세요(CSV·Excel).")
    return "\n".join(out)


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    if isinstance(value, str) and _NUMERIC.fullmatch(value.strip()) and not value.strip().endswith("%"):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return None
    return None


def _totals(columns: list, rows: list) -> str:
    """A one-line summary of a long table's number columns: 합계 and 평균."""
    numeric = _numeric_columns(columns, rows)
    parts = []
    for i, (name, flag) in enumerate(zip(columns, numeric)):
        if not flag or "비율" in str(name) or "%" in str(name):
            continue
        values = [n for n in (_number(r[i]) for r in rows if i < len(r)) if n is not None]
        if values:
            total = sum(values)
            parts.append(f"{strip_marks(name)} 합계 {_cell(round(total, 2))}, 평균 {_cell(round(total / len(values), 2))}")
    return " · ".join(parts[:4])


def table_pages(columns: list, rows: list, note: str, per_page: int, budget: "_Budget | None" = None) -> list[dict]:
    """A table as table blocks, one a slide: at most `per_page` rows each, the header repeated; a table of more
    than MAX_TABLE_PAGES pages shows its first page and a summary line (the whole is in the notes and in askdb as
    CSV); columns that do not fit one slide at the smallest size go to continuation slides with the first column
    repeated. Each block carries its own `notes` and `page`."""
    budget = budget or _Budget()
    every_columns = [_cut(strip_marks(str(c)), 200) for c in columns]
    total = len(rows)
    if not columns:
        return [{"type": "note", "text": "넣을 표가 없습니다."}]
    if not rows:
        return [{"type": "table", "columns": [_cut(c, 80) for c in every_columns], "rows": [],
                 "note": " · ".join(x for x in (note, "조회 결과가 없습니다(0행).") if x), "numeric": [False] * len(columns)}]
    clean_rows = [[v if v is None or isinstance(v, (int, float)) else _cut(_cell(v), 120) for v in list(r)[:len(columns)]]
                  + [None] * max(0, len(columns) - len(r)) for r in rows[:MAX_NOTE_ROWS]]
    groups = column_groups(every_columns, clean_rows)
    long = total > per_page * MAX_TABLE_PAGES
    shown_rows = clean_rows[:per_page] if long else clean_rows[:per_page * MAX_TABLE_PAGES]
    most = max(budget.cells // max(len(columns), 1), 0)
    if most < len(shown_rows):
        shown_rows = shown_rows[:most]
    if not shown_rows:
        return [{"type": "note", "text": f"표가 많아 이 표({total:,}행)는 슬라이드 노트에만 넣었습니다.",
                 "notes": "표 전체(탭으로 나눔):\n" + _tsv(every_columns, rows)}]
    budget.cells -= len(shown_rows) * len(columns)
    pages = [shown_rows[i:i + per_page] for i in range(0, len(shown_rows), per_page)]
    out = []
    whole_notes = "표 전체(탭으로 나눔):\n" + _tsv(every_columns, rows)
    for g, group in enumerate(groups):
        for p, chunk in enumerate(pages):
            words = []
            if len(pages) > 1 or len(groups) > 1:
                where = [f"{p * per_page + 1}–{p * per_page + len(chunk)}행"]
                if len(groups) > 1:
                    where.append(f"열 {g + 1}/{len(groups)}")
                words.append(" · ".join(where))
            if long:
                words.append(f"전체 {total:,}행 중 {len(shown_rows):,}행 표시 · CSV로 전체 내려받기(askdb 답변의 표)")
            elif len(pages) > 1 and p == len(pages) - 1:
                words.append(f"전체 {total:,}행")
            if note and p == len(pages) - 1:
                words.append(note)
            cols = [every_columns[i] for i in group]
            block = {"type": "table", "columns": [_cut(c, 80) for c in cols],
                     "rows": [[row[i] for i in group] for row in chunk], "note": " · ".join(words),
                     "numeric": [flag for i, flag in enumerate(_numeric_columns(every_columns, clean_rows)) if i in group],
                     "page": [g * len(pages) + p + 1, len(pages) * len(groups)]}
            if long and g == 0 and p == 0:
                summary = _totals(every_columns, rows)
                if summary:
                    block["summary"] = summary
            if g == 0 and p == 0:
                block["notes"] = whole_notes
            out.append(block)
    return out


def column_groups(columns: list, rows: list) -> list[list[int]]:
    """Which columns go on which slide: all on one when they fit the body at the table's smallest size, else the
    first column repeated with as many of the rest as fit (at most MAX_COLUMN_PAGES slides; beyond, the last
    slide names what it left out)."""
    widths = [min_column_width(c, [r[i] for r in rows[:40]]) for i, c in enumerate(columns)]
    room = slide_theme.CONTENT_W
    if sum(widths) <= room:
        return [list(range(len(columns)))]
    groups, current, used = [], [0], widths[0]
    for i in range(1, len(columns)):
        if used + widths[i] > room and len(current) > 1:
            groups.append(current)
            current, used = [0], widths[0]
        current.append(i)
        used += widths[i]
    groups.append(current)
    return groups[:MAX_COLUMN_PAGES]


def min_column_width(name: str, values: list) -> float:
    """Inches a column needs at the table's smallest size: its longest word (a date or a code never breaks) or a
    short header, whichever is wider, with the cell insets; never more than 3.2 in."""
    size = slide_theme.SIZE["table_min"]
    texts = [str(name)] + [_cell(v) for v in values]
    word = max(slide_measure.width(w, size) for t in texts for w in (t.split() or [""]))
    head = min(slide_measure.width(str(name), size, bold=True), 90)
    return min(max(word, head, 36) / 72 + 0.2, 3.2)


# ---- diagrams -----------------------------------------------------------------------------------------------

def diagram_scene(block: dict):
    """The scene of a diagram block: a piece's own spec, else the fence's source; DiagramError when neither draws."""
    piece = block.get("piece")
    if piece and piece.get("spec"):
        return diagram_svg.box_scene(piece["spec"])
    if piece and piece.get("sequence"):
        return diagram_svg.sequence_scene(diagram.lines_of(piece["sequence"])[1:], "")
    return diagram_svg.scene_of(block.get("lang", "diagram"), block.get("text", ""))


from . import diagram  # noqa: E402  (diagram_svg imports it too; kept here for diagram_scene's sequence pieces)

CANVAS_W, CANVAS_H = slide_theme.CANVAS[2], slide_theme.CANVAS[3]
DIAGRAM_MAX_SCALE = 1.5 / 96       # inches per px: never more than 1.5 times the screen's size
LEGEND_H = 0.0


def diagram_fit(scene) -> float:
    """Inches per px at which a scene fills the diagram canvas (its title and legend inside)."""
    left, top, right, bottom = diagram_svg.bounds(scene)
    width = right - left + 2 * diagram_svg.PAD
    height = bottom - top + 2 * diagram_svg.PAD
    return min(CANVAS_W / max(width, 1), CANVAS_H / max(height, 1), DIAGRAM_MAX_SCALE)


def smallest_text_px(scene) -> float:
    """The smallest text of the boxes (names, notes, fields); edge labels, eyebrows and the key are set at the
    10 pt minimum by the writer whatever the scale, inside boxes that are measured for them."""
    sizes = [diagram_svg.LOOKS[item[4]]["size"] for item in scene.items
             if item[0] == "text" and item[4] in ("name", "sub", "mono", "fail")]
    return min(sizes) if sizes else 12


LIFT_FLOOR = 7.7   # points: box text fitted this small is lifted to 10 pt by the writer (boxes have the room)


def readable(scene) -> bool:
    """Whether the scene, fitted to the canvas, keeps its box text readable: at least LIFT_FLOOR points, which
    the writer lifts to the 10 pt diagram minimum (a box is padded 16 px a side and tall enough for one more
    line, so the lift fits; the geometry checks measure it)."""
    return diagram_fit(scene) * 72 * smallest_text_px(scene) >= LIFT_FLOOR - 1e-6


def _flip_direction(text: str) -> str | None:
    """The same Mermaid flowchart or state diagram running the other way (LR <-> TB), or None."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        words = line.split()
        if not words or line.strip().startswith("%%"):
            continue
        if words[0] in ("flowchart", "graph"):
            way = words[1] if len(words) > 1 else None
            lines[i] = f"{words[0]} {'TB' if way == 'LR' else 'LR'}"
            return "\n".join(lines)
        if words[0] in ("stateDiagram", "stateDiagram-v2") and len(words) == 1:
            said = [j for j, l in enumerate(lines) if l.strip().lower().startswith("direction ")]
            if said:
                way = lines[said[0]].split()[1].upper()
                lines[said[0]] = f"direction {'TB' if way in ('LR', 'RL') else 'LR'}"
            else:
                lines.insert(i + 1, "direction LR")
            return "\n".join(lines)
        return None
    return None


def _graph_of(scene) -> dict | None:
    model = scene.model
    if not model.get("nodes"):
        return None
    return model


def _role_of(shape: str) -> str:
    return diagram_svg.SHAPE_ROLE.get(shape, "process")


def _piece_spec(title: str, nodes: list[tuple], edges: list[tuple], groups: list[dict] | None = None) -> dict:
    """A box-diagram spec (diagram_svg.parse_spec's shape) for an overview or a detail part."""
    groups = groups or []
    spec = {"title": title, "groups": [{"name": g["name"], "colour": g.get("colour"), "index": i} for i, g in enumerate(groups)],
            "nodes": [], "edges": []}
    for key, label, role, group, colour in nodes:
        spec["nodes"].append({"id": key, "label": _cut(label or key, 80), "note": "", "colour": colour, "group": group,
                              "line": 0, "role": role})
    for a, b, label, style in edges:
        spec["edges"].append({"from": a, "to": b, "both": False, "label": _cut(label, 80), "style": style})
    return spec


def _safe_id(i: int) -> str:
    return f"n{i}"


def split_graph(scene, title: str, most: int = 8) -> list[dict]:
    """Pieces of a graph too big for one slide: an overview (one box a group, or a stage of the flow) and a detail
    for each part, its arrows to other parts drawn to dashed 'external' boxes. [{spec, caption}]"""
    model = scene.model
    nodes = model["nodes"]
    keys = list(nodes)
    ids = {k: _safe_id(i) for i, k in enumerate(keys)}
    edges = model["edges"]
    groups = [g for g in model.get("groups", []) if g.get("name")]
    part_of: dict[str, int] = {}
    names: list[str] = []
    if len(groups) >= 2:
        for gi, g in enumerate(groups):
            names.append(g["name"])
            for k in g.get("ids") or []:
                if k in nodes and k not in part_of:
                    part_of[k] = gi
        rest = [k for k in keys if k not in part_of]
        if rest:
            names.append("기타")
            for k in rest:
                part_of[k] = len(names) - 1
    else:   # stages: cut the reading order (rank by position) into parts of at most 8 boxes
        across = (max(n["x"] for n in nodes.values()) - min(n["x"] for n in nodes.values())
                  > max(n["y"] for n in nodes.values()) - min(n["y"] for n in nodes.values()))
        order = sorted(keys, key=lambda k: ((nodes[k]["x"], nodes[k]["y"]) if across else (nodes[k]["y"], nodes[k]["x"])))
        size = max(3, min(most, math.ceil(len(order) / max(2, math.ceil(len(order) / most)))))
        for i, k in enumerate(order):
            part_of[k] = i // size
        names = [f"{i + 1}단계" for i in range(max(part_of.values()) + 1)]
    count = len(names)
    label = {k: (nodes[k]["label"] or {"start": "시작", "end": "끝"}.get(nodes[k]["shape"], k)) for k in keys}
    pieces = []
    # the overview
    o_nodes, o_edges, seen = [], [], {}
    for i, name in enumerate(names):
        members = [label[k] for k in keys if part_of.get(k) == i]
        o_nodes.append((f"p{i}", f"{name} ({len(members)})" if len(groups) >= 2 else
                        f"{name}: {members[0]} … {members[-1]}" if len(members) > 1 else f"{name}: {members[0]}",
                        "process", None, None))
    for e in edges:
        a, b = part_of.get(e["a"]), part_of.get(e["b"])
        if a is None or b is None or a == b:
            continue
        seen[(a, b)] = seen.get((a, b), 0) + 1
    for (a, b), n in seen.items():
        o_edges.append((f"p{a}", f"p{b}", f"화살표 {n}개" if n > 1 else "", "solid"))
    pieces.append({"spec": _piece_spec(f"{title} · 개요" if title else "개요", o_nodes, o_edges),
                   "caption": f"개요: {count}부분으로 나눠 다음 장부터 자세히 보여 줍니다."})
    for i, name in enumerate(names):
        inside = [k for k in keys if part_of.get(k) == i]
        if not inside:
            continue
        d_nodes = [(ids[k], label[k], _role_of(nodes[k]["shape"]) if nodes[k]["shape"] not in ("start", "end", "state", "entity", "pill")
                    else "actor" if nodes[k]["shape"] in ("start", "end", "pill") else "process", None,
                    "accent" if str(nodes[k].get("look", "")).endswith("-acc") else None) for k in inside]
        d_edges, outside = [], {}
        for e in edges:
            a_in, b_in = e["a"] in inside, e["b"] in inside
            if not (a_in or b_in):
                continue
            style = diagram_svg.STYLE_OF_LINE.get(e["look"], "solid")
            a, b = ids.get(e["a"]), ids.get(e["b"])
            if not a_in:
                outside.setdefault(e["a"], f"x{len(outside)}")
                a = outside[e["a"]]
            if not b_in:
                outside.setdefault(e["b"], f"x{len(outside)}")
                b = outside[e["b"]]
            d_edges.append((a, b, e.get("label") or "", style))
        for k, ident in outside.items():
            d_nodes.append((ident, f"{names[part_of[k]]}: {label[k]}", "external", None, None))
        pieces.append({"spec": _piece_spec(f"{title} · {name}" if title else name, d_nodes, d_edges),
                       "caption": f"{i + 1}/{count} {name}" + (" · 점선 상자는 다른 부분입니다." if outside else "")})
    return pieces


def split_sequence(text: str) -> list[dict]:
    """A sequence diagram too tall for one slide: its messages cut at top-level steps (never inside a frame),
    each part with every participant. A part goes on where the one before stopped: its autonumber goes on from
    the next number, and a bar still open at the cut is opened again at its top. [{sequence, caption}]"""
    lines = diagram.lines_of(text)
    head, body = lines[0], lines[1:]
    declared = [t for _, t in body if t.split(" ", 1)[0] in ("participant", "actor")]
    steps, depth, current, boxed = [], 0, [], False
    for _, t in body:
        first = t.split(" ", 1)[0].lower()
        if first in ("participant", "actor"):
            continue
        if first == "box" and depth == 0:   # a box only groups participants: nothing of it is drawn
            boxed = True
            continue
        if boxed and t == "end":
            boxed = False
            continue
        current.append(t)
        if first in diagram.FRAMES:
            depth += 1
        elif t == "end":
            depth -= 1
        if depth == 0 and len(current) >= 1:
            steps.append(current)
            current = []
    if current:
        steps.append(current)
    size = max(3, math.ceil(len(steps) / max(2, math.ceil(len(steps) / 10))))
    parts = [steps[i:i + size] for i in range(0, len(steps), size)]
    number, step = None, 1   # the autonumber state where a part begins
    active: dict[str, int] = {}   # open activation bars by participant (as written)
    out = []
    for i, part in enumerate(parts):
        carry = []
        if i and number is not None:
            carry.append(f"autonumber {number} {step}")
        if i:
            carry += [f"activate {key}" for key, n in active.items() for _ in range(min(n, 8))]
        source = "\n".join([head[1], *declared, *carry, *(t for step_ in part for t in step_)])
        out.append({"sequence": source, "caption": f"{i + 1}/{len(parts)} 부분"})
        for t in (t for step_ in part for t in step_):
            first, _, rest = t.partition(" ")
            low, rest = first.lower(), rest.strip()
            if low == "autonumber":
                words = rest.split()
                if words[:1] == ["off"]:
                    number = None
                else:
                    numbers = [int(w) for w in words[:2] if w.isdigit() and len(w) <= 6]
                    number, step = (numbers[0] if numbers else 1), (numbers[1] if len(numbers) > 1 else 1)
            elif low in ("activate", "deactivate"):
                active[rest] = max(0, active.get(rest, 0) + (1 if low == "activate" else -1))
            elif diagram.note_of(t) is None and (message := diagram.shorthand_of(t)):
                if number is not None:
                    number += step
                if message[4] == "+":
                    active[message[2]] = active.get(message[2], 0) + 1
                elif message[4] == "-":
                    active[message[0]] = max(0, active.get(message[0], 0) - 1)
        if number is not None and number > 999_999:
            number = None
    return out


def _best_scene(spec: dict):
    """(direction, scene) of a part, laid out the way that fits the canvas larger."""
    tried = []
    for way in ("TB", "LR"):
        made = diagram_svg.box_scene({**spec, "direction": way})
        tried.append((diagram_fit(made), way, made))
    if not spec["groups"]:   # rows that wrap: the box diagram's band, which breaks a long row at 880 px
        wrapped = {**spec, "groups": [{"name": "", "colour": None, "index": 0}],
                   "nodes": [{**n, "group": 0} for n in spec["nodes"]]}
        made = diagram_svg.box_scene(wrapped)
        tried.append((diagram_fit(made), "wrap", made))
    _, way, made = max(tried, key=lambda t: t[0])
    return way, made


def diagram_blocks(lang: str, text: str, title: str = "") -> list[dict]:
    """A ```diagram / ```mermaid fence as diagram blocks, one a slide: the drawing as written when it stays
    readable on the canvas, else turned (LR <-> TB) when that reads better, else an overview and its parts.
    A fence that cannot be drawn is a note that says why, with its source in the notes (never code on a slide)."""
    text = str(text)
    source_note = f"다이어그램 원본({lang}):\n{_cut(text, MAX_NOTES - 40)}"
    try:
        scene, qa = diagram_svg.checked_scene(lang, text, 1100)   # the layout gate's pick (flipped, wrapped, or clean)
    except diagram_svg.DiagramError as exc:
        return [{"type": "note", "text": f"다이어그램을 그리지 못했습니다. {_cut(diagram_svg.why(exc), 200)} (원본은 슬라이드 노트에)",
                 "notes": source_note, "failed": True}]
    if lang == "wave":   # a waveform is a picture on the slide (its own renderer's SVG), source in the notes
        svg, width, height = diagram_svg.to_svg(scene, "light")
        return [{"type": "image", "svg": svg, "alt": _cut(scene.desc, 200), "notes": f"{source_note}\n\n설명: {_cut(scene.desc, 2000)}"}]
    chosen_text = text
    if qa.get("state") in ("fallback", "unfixed"):   # the gate could not make it clean: said in the notes
        source_note += "\n\n" + layout_qa.headline(qa)
    if not readable(scene) and scene.kind in ("flow", "state"):
        flipped = _flip_direction(text)
        if flipped:
            try:
                other = diagram_svg.scene_of(lang, flipped)
                if diagram_fit(other) > diagram_fit(scene):
                    scene, chosen_text = other, flipped
            except diagram_svg.DiagramError:
                pass
    desc = scene.desc
    if readable(scene):
        svg, width, height = diagram_svg.to_svg(scene, "light")
        return [{"type": "diagram", "lang": lang, "text": chosen_text, "svg": svg, "width": width, "height": height,
                 "caption": "", "alt": _cut(desc, 1000), "notes": f"{source_note}\n\n설명: {_cut(desc, 2000)}"}]
    pieces = []
    if scene.kind == "sequence":
        for piece in split_sequence(chosen_text)[:MAX_DIAGRAM_PIECES]:
            pieces.append(({"sequence": piece["sequence"]}, piece["caption"]))
    elif _graph_of(scene):
        found = []
        for most in (8, 6, 4, 3):   # smaller parts until every part reads at the diagram minimum
            found = split_graph(scene, scene.title or title, most)
            if all(readable(_best_scene(piece["spec"])[1]) for piece in found):
                break
        if len(found) > MAX_DIAGRAM_PIECES + 1:
            found = found[:MAX_DIAGRAM_PIECES + 1]
            found[-1]["caption"] += " · 이하 생략: 원본은 슬라이드 노트에"
        for piece in found:
            pieces.append(({"spec": piece["spec"]}, piece["caption"]))
    out = []
    for i, (piece, caption) in enumerate(pieces):
        block = {"type": "diagram", "lang": lang, "text": chosen_text, "piece": piece, "caption": caption,
                 "alt": _cut(f"{caption} — {desc}", 1000)}
        try:
            if "spec" in piece:   # a part reads best the way that fits the canvas larger
                way, part = _best_scene(piece["spec"])
                if way == "wrap":
                    piece["spec"]["groups"] = [{"name": "", "colour": None, "index": 0}]
                    piece["spec"]["nodes"] = [{**n, "group": 0} for n in piece["spec"]["nodes"]]
                else:
                    piece["spec"]["direction"] = way
            else:
                part = diagram_scene(block)
        except diagram_svg.DiagramError:
            continue
        block["svg"], block["width"], block["height"] = diagram_svg.to_svg(part, "light")
        if i == 0:
            block["notes"] = f"{source_note}\n\n설명: {_cut(desc, 2000)}\n\n그림이 커서 {len(pieces)}장으로 나눴습니다."
        out.append(block)
    if not out:   # nothing to cut by: the whole at the smallest scale, said under it
        svg, width, height = diagram_svg.to_svg(scene, "light")
        out = [{"type": "diagram", "lang": lang, "text": chosen_text, "svg": svg, "width": width, "height": height,
                "caption": "그림이 커서 글씨가 작습니다. 원본은 슬라이드 노트에 있습니다.", "alt": _cut(desc, 1000),
                "notes": f"{source_note}\n\n설명: {_cut(desc, 2000)}"}]
    return out


# ---- pictures -------------------------------------------------------------------------------------------------

def _picture_bytes(data) -> tuple[bytes, str, int, int] | None:
    """(bytes, extension, width, height) a presentation takes: PNG or JPEG as they came, anything else
    readable (WebP, GIF, BMP) and anything too big made a PNG or JPEG. None for what cannot be read."""
    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > MAX_PICTURE_BYTES:
        return None
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as probe:
            kind, (width, height) = probe.format, probe.size
            if width < 1 or height < 1 or width * height > MAX_PICTURE_PIXELS:
                return None
            probe.verify()
        if kind in ("PNG", "JPEG") and max(width, height) <= MAX_PICTURE_SIDE:
            return bytes(data), "png" if kind == "PNG" else "jpg", width, height
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            image.thumbnail((MAX_PICTURE_SIDE, MAX_PICTURE_SIDE))
            out = io.BytesIO()
            if kind == "JPEG":
                image.convert("RGB").save(out, "JPEG", quality=88)
                return out.getvalue(), "jpg", image.width, image.height
            image = image.convert("RGBA") if image.mode in ("P", "LA", "PA", "RGBA") else image.convert("RGB")
            image.save(out, "PNG", optimize=True)
            return out.getvalue(), "png", image.width, image.height
    except Exception:  # anything a broken or hostile file makes PIL raise: the picture is left out, visibly
        return None


def _entry_pictures(entry: dict) -> tuple[list[dict], list[dict]]:
    """(the pictures sent with the question, the pictures the answer's evidence read and its related pictures)."""
    sent, read = [], []
    for item in entry.get("images") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and _CHAT_PICTURE.search("images/" + item["name"]):
            sent.append({"type": "image", "ref": {"chat": item["name"]}, "alt": f"질문과 함께 보낸 사진 {len(sent) + 1}",
                         "width": item.get("width") if isinstance(item.get("width"), int) else None,
                         "height": item.get("height") if isinstance(item.get("height"), int) else None})
    for item in entry.get("evidence") or []:
        if isinstance(item, dict) and item.get("kind") == "image" and isinstance(item.get("image"), str) \
                and re.fullmatch(r"[0-9a-f]{64}", item["image"]) and isinstance(item.get("source"), str):
            place = " ".join(str(item.get("path") or "").split())
            read.append({"type": "image", "ref": {"read": item["image"], "source": item["source"][:200]},
                         "alt": _cut(f"근거 [{item.get('n')}] {place}".strip(), 200), "width": None, "height": None})
    # 관련 그림 (relpics, entry["related"]): {"kind": "image", "sha", "doc": {source, path, name}, "alt", "caption",
    # "w", "h", "sensitive", "thumb"}; the original from the picture store, else the thumbnail kept with the
    # conversation. A picture of a source marked sensitive is never put on a slide (the page shows a placeholder).
    seen = {r["ref"]["read"] for r in read}
    for item in entry.get("related") or []:
        if not isinstance(item, dict) or item.get("kind") != "image" or item.get("sensitive") is not False:
            continue
        sha, doc = item.get("sha"), item.get("doc") if isinstance(item.get("doc"), dict) else {}
        if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)) or sha in seen \
                or not isinstance(doc.get("source"), str):
            continue
        seen.add(sha)
        ref = {"read": sha, "source": doc["source"][:200], "related": True}
        if isinstance(item.get("id"), str) and re.fullmatch(r"[0-9a-f]{8,64}", item["id"]):
            ref["rid"] = item["id"]
        if isinstance(item.get("thumb"), str) and item["thumb"] in (f"{sha}.png", f"{sha}.jpg"):
            ref["thumb"] = item["thumb"]
        words = " ".join(str(item.get("caption") or item.get("alt") or "").split()) or "관련 그림"
        read.append({"type": "image", "ref": ref, "alt": _cut(words, 200),
                     "width": item.get("w") if isinstance(item.get("w"), int) else None,
                     "height": item.get("h") if isinstance(item.get("h"), int) else None})
    return sent[:MAX_PICTURES], read[:MAX_PICTURES]


# ---- fences of an answer ------------------------------------------------------------------------------------

def _kpi_items(text: str) -> list[dict] | None:
    """The tiles of a ```kpi fence: one {"label","value",...} or a list of them (the faithful-export form)."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if isinstance(data, dict):
        data = data.get("items") if isinstance(data.get("items"), list) else [data]
    if not isinstance(data, list):
        return None
    out = []
    for item in data[:MAX_KPI]:
        if not isinstance(item, dict) or "label" not in item:
            return None
        value = item.get("value")
        out.append({"label": _cut(strip_marks(str(item.get("label") or "")), 60),
                    "value": value if isinstance(value, (int, float)) and not isinstance(value, bool) else _cut(str(value if value is not None else "–"), 40),
                    "unit": _cut(str(item.get("unit") or ""), 12), "delta": _cut(str(item.get("delta") or ""), 24)})
    return out or None


def _chart_of_fence(text: str) -> dict | None:
    """A ```chart fence: a drawable spec ({type, title, x, series}) or None."""
    try:
        spec = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(spec, dict) or not isinstance(spec.get("x"), list) or not isinstance(spec.get("series"), list):
        return None
    series = [s for s in spec["series"] if isinstance(s, dict) and isinstance(s.get("values"), list)]
    if not series or not spec["x"]:
        return None
    out = {"type": spec.get("type") if spec.get("type") in (*chart_spec_layer.KINDS, "pie", "hbar") else "bar",
           "title": _cut(str(spec.get("title") or ""), 120), "x": [_cut(str(v), 80) for v in spec["x"][:500]],
           "series": [{"name": _cut(str(s.get("name") or ""), 80), "values": list(s["values"][:500])} for s in series[:8]]}
    for key in ("xname", "x_title"):
        if spec.get(key):
            out["xname"] = _cut(str(spec[key]), 40)
    if isinstance(spec.get("xv"), list):
        out["xv"] = spec["xv"][:500]
    return out


def _app_card(page: str) -> dict:
    """A web app as a card: its <title> and the first words a reader sees, never its HTML."""
    found = re.search(r"<title[^>]*>([^<]{1,200})</title", page, re.IGNORECASE)
    title = " ".join(found[1].split()) if found else "AI가 만든 앱"
    meta = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']{1,300})', page, re.IGNORECASE)
    if meta:
        text = meta[1]
    else:
        body = re.sub(r"(?is)<(script|style|head)\b.*?</\1\s*>", " ", page)
        text = " ".join(re.sub(r"<[^>]+>", " ", body).split())
    out = {"type": "app", "title": _cut(title, 80), "text": _cut(" ".join(text.split()), 220)}
    from . import htmlapp

    if len(page.encode("utf-8", "replace")) <= htmlapp.MAX_APP:   # for a picture of its first screen (app_pages)
        out["page"] = page
    return out


def app_pages(deck: dict) -> list[str]:
    """The pages of the web apps of a deck, for appshot.shots (a picture of each first screen, as a PDF has)."""
    return list(dict.fromkeys(b["page"] for s in deck.get("slides") or [] for b in s.get("blocks") or []
                              if b.get("type") == "app" and isinstance(b.get("page"), str)))


def _svg_title(text: str) -> str:
    found = re.search(r"<title[^>]*>([^<]{1,200})</title", text, re.IGNORECASE)
    if found:
        return " ".join(found[1].split())
    words = re.findall(r"<text[^>]*>([^<]{1,80})</text", text, re.IGNORECASE)
    return " · ".join(" ".join(w.split()) for w in words[:4])


# ---- Markdown to blocks ---------------------------------------------------------------------------------------

def _paragraph(text: str, limit: int, bulleted: bool, known: dict) -> list[dict]:
    """A paragraph as deck blocks; a picture in it is an image block when it is one of the entry's own
    pictures, and a note otherwise (nothing is fetched from an address)."""
    if "![" not in text:
        if bulleted:
            return [{"type": "bullets", "items": [{"text": _cut(text, limit), "level": 0}]}]
        return [{"type": "para", "text": _cut(text, limit)}]
    out, words = [], []
    for run in md.inline(text, images=True):
        image = run.get("image")
        if not image:
            words.append(run["text"])
            continue
        alt = _cut(" ".join(str(image.get("alt") or "").split()) or "그림", 120)
        found = _CHAT_PICTURE.search(str(image.get("src") or "").split("?")[0])
        if found and found[1] in known:
            out.append({"type": "image", "ref": {"chat": found[1]}, "alt": alt, "width": known[found[1]][0],
                        "height": known[found[1]][1]})
        else:
            out.append({"type": "note", "text": f"그림 '{alt}'은 바깥 주소에 있어 넣지 않았습니다."})
    rest = " ".join("".join(words).split())
    if rest:
        out.insert(0, {"type": "bullets", "items": [{"text": _cut(rest, limit), "level": 0}]} if bulleted
                   else {"type": "para", "text": _cut(rest, limit)})
    return out


def _callout(block: dict) -> dict | None:
    """`> [!warn] 제목` + text (the wiki's callout) as a callout block."""
    inner = block.get("blocks") or []
    if not inner or inner[0]["type"] != "paragraph":
        return None
    found = _CALLOUT.match(inner[0]["text"])
    if not found:
        return None
    kind = {"warning": "warn", "caution": "warn", "important": "warn", "info": "note"}.get(found[1].lower(), found[1].lower())
    title, _, first = found[2].partition("\n")
    rest = [first] if first.strip() else []
    for b in inner[1:]:
        if b["type"] == "paragraph":
            rest.append(b["text"])
        elif b["type"] == "list":
            rest += [f"• {i['text']}" for i in b["items"]]
    return {"type": "callout", "kind": kind, "title": _cut(title.strip(), 80), "text": _cut("\n".join(rest).strip(), 500)}


def _convert(block: dict, limit: int, bulleted: bool, known: dict | None = None) -> list[dict]:
    """A Markdown block as deck blocks. `bulleted`: paragraphs become level-0 bullets (auto deck).
    `known`: the entry's own pictures, name -> (width, height)."""
    kind = block["type"]
    if kind in ("paragraph", "heading"):
        if not block["text"]:
            return []
        if kind == "heading":
            text = f"**{block['text']}**"
            if bulleted:
                return [{"type": "bullets", "items": [{"text": _cut(text, limit), "level": 0}]}]
            return [{"type": "para", "text": _cut(text, limit)}]
        return _paragraph(block["text"], limit, bulleted, known or {})
    if kind == "list":
        items = []
        for number, item in enumerate(block["items"], 1):
            box = "" if item["checked"] is None else "☑ " if item["checked"] else "☐ "
            lead = f"{number}. " if item.get("ordered") and item["level"] == 0 and not box else ""
            items.append({"text": _cut(lead + box + md.plain(item["text"]) if "![" in item["text"] else lead + box + item["text"],
                                       limit), "level": min(item["level"], 2)})
        return [{"type": "bullets", "items": items, **({"ordered": True} if block.get("ordered") else {})}]
    if kind == "code":
        lang = (block.get("lang") or "").lower()
        if lang in diagram_svg.LANGS:
            return [{"type": "diagram_source", "lang": lang, "text": block["text"]}]
        if lang == "kpi":
            items = _kpi_items(block["text"])
            return [{"type": "kpi", "items": items}] if items else [
                {"type": "note", "text": "KPI 블록을 읽지 못했습니다(원본은 노트에).", "notes": f"KPI 원본:\n{_cut(block['text'], 4000)}"}]
        if lang == "chart":
            spec = _chart_of_fence(block["text"])
            return [{"type": "chart", "spec": spec}] if spec else [
                {"type": "note", "text": "차트 블록을 읽지 못했습니다(원본은 노트에).", "notes": f"차트 원본:\n{_cut(block['text'], 4000)}"}]
        if lang == "svg":   # the same allow-list as every other outlet (faithful.clean_svg), then a picture
            from . import faithful

            drawn, _ = faithful.clean_svg(block["text"], "d1-")
            if drawn is None or re.fullmatch(r"<svg[^>]*>\s*</svg>", drawn):   # refused, or nothing left to draw
                return [{"type": "note", "text": "SVG 그림을 그리지 못했습니다(원본은 노트에).",
                         "notes": f"SVG 원본:\n{_cut(block['text'], 4000)}"}]
            return [{"type": "image", "svg": drawn, "alt": _cut(f"SVG 그림: {_svg_title(block['text'])}".rstrip(": "), 200)}]
        if lang in ("html", "htm") or block["text"].lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
            return [_app_card(block["text"])]
        if lang in ("slides", "show"):
            return []
        return [{"type": "code", "lang": lang, "text": block["text"]}]
    if kind == "table":
        return [{"type": "table", "columns": [md.plain(strip_marks(c)) for c in block["head"]],
                 "rows": [[md.plain(strip_marks(c)) for c in row] for row in block["rows"]], "note": ""}]
    if kind == "quote":
        found = _callout(block)
        if found:
            return [found]
        inner = [b for b in block["blocks"] if b["type"] == "paragraph"]
        if len(inner) == len(block["blocks"]) == 1 and len(inner[0]["text"]) <= 200:
            return [{"type": "quote", "text": _cut(inner[0]["text"], 200)}]
        return [b for inner_block in block["blocks"] for b in _convert(inner_block, limit, bulleted, known)]
    return []


def _known(entry: dict) -> dict:
    return {item["name"]: (item.get("width"), item.get("height")) for item in entry.get("images") or []
            if isinstance(item, dict) and isinstance(item.get("name"), str)}


# ---- fitting blocks onto slides ---------------------------------------------------------------------------------

class _Budget:
    """What one deck may still spend: table cells on slides, pictures."""

    def __init__(self):
        self.cells, self.pictures = MAX_CELLS, MAX_PICTURES


TEXT_KINDS = {"bullets", "para", "note", "callout", "code"}
VISUAL_KIND = {"table": "table", "chart": "chart", "diagram": "diagram", "kpi": "kpi", "image": "image",
               "app": "content", "quote": "quote"}


def text_height(block: dict, size: float = slide_theme.SIZE["body"], width: float = slide_theme.CONTENT_W) -> float:
    """Inches a text block takes on a content slide at body `size` (bullets: level 1+ two points smaller)."""
    kind = block["type"]
    if kind == "bullets":
        total = 0.0
        for item in block["items"]:
            level = item.get("level", 0)
            s = size if level == 0 else max(size - 2, slide_theme.SIZE["body_min"] - 2)
            indent = 0.3 + 0.35 * level
            n = slide_measure.lines_of(md.plain(strip_marks(item["text"])), width - indent, s)
            total += slide_measure.height_in(n, s, after_pt=6)
        return total
    if kind == "para":
        n = slide_measure.lines_of(md.plain(strip_marks(block["text"])), width, size)
        return slide_measure.height_in(n, size, after_pt=8)
    if kind == "note":
        s = slide_theme.SIZE["small"]
        n = slide_measure.lines_of(md.plain(strip_marks(block["text"])), width, s)
        return slide_measure.height_in(n, s, after_pt=6)
    if kind == "callout":
        s = slide_theme.SIZE["sub"]
        n = slide_measure.lines_of(md.plain(strip_marks(block.get("text", ""))), width - 0.55, s)
        head = slide_measure.height_in(1, s) if block.get("title") else 0
        return head + slide_measure.height_in(n, s) + 0.3
    if kind == "code":
        lines = block["text"].count("\n") + 1
        return slide_measure.height_in(lines, slide_theme.SIZE["code_min"], 1.15) + 0.3
    return 0.6


def _code_block(block: dict, keep: int = MAX_CODE_LINES) -> dict:
    lines = str(block.get("text", "")).expandtabs(4).rstrip("\n").split("\n")
    more = max(0, len(lines) - keep)
    if more:
        lines = lines[:keep]
    return {"type": "code", "lang": block.get("lang", ""), "text": "\n".join(_cut_width(l, 110) for l in lines),
            "more": more}


class _Fitter:
    """Turns a section's blocks into slides: text flows onto content slides (two columns for a long list of
    short items), every drawing gets its own slide of the right layout, a note right after a drawing is its
    caption. Speaker notes gather each block's own and the section's full text."""

    def __init__(self, title: str, opts: dict, budget: _Budget, appendix: list):
        self.title, self.opts, self.budget, self.appendix = _cut(title, 80), opts, budget, appendix
        self.slides: list[dict] = []
        self.blocks: list[dict] = []
        self.used = 0.0
        self.bullets = 0

    def _flush(self):
        if not self.blocks:
            return
        notes = [b.pop("notes") for b in self.blocks if "notes" in b]
        kind = "content"
        items = [i for b in self.blocks if b["type"] == "bullets" for i in b["items"]]
        if (len(self.blocks) == 1 and self.blocks[0]["type"] == "bullets" and len(items) > MAX_BULLETS
                and all(slide_measure.width(md.plain(i["text"]), 16) < 5.4 * 72 for i in items)):
            kind = "two_column"
        slide = {"title": self._title(), "kind": kind, "blocks": self.blocks}
        if notes:
            slide["notes"] = "\n\n".join(n for n in notes if n)
        self.slides.append(slide)
        self.blocks, self.used, self.bullets = [], 0.0, 0

    def _title(self) -> str:
        return self.title + (MORE if any(s["title"].startswith(self.title) for s in self.slides) else "")

    def _alone(self, kind: str, blocks: list[dict], title: str | None = None):
        lead = None
        if (self.blocks and kind in ("diagram", "chart", "table", "kpi", "image") and len(self.blocks) <= 2
                and all(b["type"] in ("para", "bullets") and not b.get("notes") for b in self.blocks)
                and self.used <= 0.75):   # a sentence or two that introduces the drawing: said above it
            lead = " ".join(md.plain(strip_marks(b["text"])) if b["type"] == "para" else
                            " ".join(md.plain(strip_marks(i["text"])) for i in b["items"]) for b in self.blocks)
            self.blocks, self.used, self.bullets = [], 0.0, 0
        self._flush()
        notes = [b.pop("notes") for b in blocks if "notes" in b]
        slide = {"title": title or self._title(), "kind": kind, "blocks": blocks}
        if lead:
            slide["lead"] = _cut(lead, 220)
        if notes:
            slide["notes"] = "\n\n".join(n for n in notes if n)
        self.slides.append(slide)

    def add(self, block: dict):
        kind = block["type"]
        if kind == "diagram_source":
            made = diagram_blocks(block["lang"], block["text"], self.title)
            if self.opts["density"] == "brief" and len(made) > 2:   # 간단: the overview only
                made = made[:1]
                made[0]["caption"] = (made[0].get("caption") or "") + " 자세한 부분 그림은 '자세히'로 내려받으세요."
            for found in made:
                if found["type"] == "note":
                    self.add(found)
                elif found["type"] == "image":   # a waveform: the picture of its own renderer
                    self._alone("image", [found])
                else:
                    self._alone("diagram", [found], f"{self.title} ({found['caption'].split(' ')[0]})"
                                if found.get("piece") and self.slides and self.slides[-1]["kind"] == "diagram" else None)
            return
        if kind == "note" and not block.get("failed") and self.slides and not self.blocks and self.slides[-1]["kind"] in ("table", "chart", "image", "diagram") \
                and not any(b.get("note") or b.get("caption") for b in self.slides[-1]["blocks"][-1:]):
            last = self.slides[-1]["blocks"][-1]
            last["note" if last["type"] in ("table", "chart") else "caption"] = _cut(block["text"], 200)
            if block.get("notes"):
                self.slides[-1]["notes"] = "\n\n".join(x for x in (self.slides[-1].get("notes"), block["notes"]) if x)
            return
        if kind == "table":
            pages = table_pages(block["columns"], block["rows"], block.get("note", ""), self.opts["rows"], self.budget)
            if self.opts["density"] == "brief" and len(pages) > 1 and pages[0]["type"] == "table":   # 간단: one page
                rest = sum(len(p.get("rows", [])) for p in pages[1:])
                pages = pages[:1]
                pages[0]["note"] = " · ".join(x for x in (pages[0]["note"], f"나머지 {rest:,}행은 노트와 askdb에") if x)
            for page in pages:
                if page["type"] == "note":
                    self.add(page)
                else:
                    self._alone("table", [page])
            return
        if kind == "chart":
            spec = block.get("spec") or {}
            categories, series = spec.get("x") or [], spec.get("series") or []
            if not categories or not series:
                self.add({"type": "note", "text": "넣을 차트가 없습니다."})
                return
            values = [s.get("values") or [] for s in series]
            columns = [spec.get("xname") or "항목", *(str(s.get("name", "")) for s in series)]
            rows = [[label, *(v[i] if i < len(v) else None for v in values)] for i, label in enumerate(categories)]
            if len(categories) > MAX_CATEGORIES:   # too many to read as a chart: its numbers as a table
                self.add({"type": "table", "columns": columns, "rows": rows,
                          "note": f"항목이 {len(categories)}개라 차트 대신 표로 넣었습니다."})
                return
            self._alone("chart", [{"type": "chart", "spec": spec, "note": block.get("note", ""),
                                   "notes": "차트의 값(탭으로 나눔):\n" + _tsv(columns, rows)}],
                        _cut(strip_marks(spec.get("title") or ""), 80) or None)
            return
        if kind == "kpi":
            self._alone("kpi", [block])
            return
        if kind == "image":
            if self.budget.pictures <= 0:
                self.add({"type": "note", "text": f"사진이 {MAX_PICTURES}장을 넘어 '{_cut(block.get('alt', ''), 60)}'은 넣지 않았습니다."})
                return
            self.budget.pictures -= 1
            last = self.slides[-1] if self.slides and not self.blocks else None
            if last and last["kind"] == "image" and len(last["blocks"]) < 4 and "svg" not in block \
                    and all("svg" not in b for b in last["blocks"]):
                last["blocks"].append(block)   # a gallery: up to four pictures on one slide
                return
            self._alone("image", [block])
            return
        if kind == "quote":
            self._alone("quote", [block])
            return
        if kind == "app":
            self._alone("content", [block])
            return
        if kind == "code":
            if not self.opts["code"]:
                note = {"type": "note", "text": f"코드 {block['text'].count(chr(10)) + 1}줄은 넣지 않았습니다(코드 포함 꺼짐, 원본은 노트에).",
                        "notes": f"코드({block.get('lang') or '텍스트'}):\n{_cut(block['text'], MAX_NOTES - 40)}"}
                self.add(note)
                return
            full = block["text"]
            block = _code_block(block, MAX_CODE_LINES if self.opts["density"] != "brief" else 12)
            if block["more"]:
                block["notes"] = f"코드 전체:\n{_cut(full, MAX_NOTES - 10)}"
                self.appendix.append({"type": "code", "lang": block["lang"], "text": full, "title": self.title})
        height = text_height(block)
        room = slide_theme.BODY_H - self.used - (0.12 if self.blocks else 0)
        too_many = kind == "bullets" and self.bullets + len(block["items"]) > MAX_BULLETS * 2
        if kind == "bullets" and len(block["items"]) > 1 and (height > room or too_many
                                                              or len(block["items"]) > MAX_BULLETS * 2):
            for item in block["items"]:   # a list that does not fit: item by item
                self.add({"type": "bullets", "items": [item]})
            return
        if self.blocks and (height > room or too_many):
            if kind == "bullets" and height > room and len(block["items"]) > 1:   # split a list item by item
                for item in block["items"]:
                    self.add({"type": "bullets", "items": [item]})
                return
            self._flush()
        if self.blocks and self.blocks[-1]["type"] == "bullets" and kind == "bullets" and not block.get("notes"):
            self.blocks[-1]["items"] += block["items"]
        else:
            self.blocks.append(block)
        self.used += height + (0.12 if len(self.blocks) > 1 else 0)
        if kind == "bullets":
            self.bullets += len(block["items"])

    def done(self) -> list[dict]:
        self._flush()
        return self.slides


def _fit(title: str, found: list[dict], budget: _Budget | None = None, opts: dict | None = None,
         appendix: list | None = None) -> list[dict]:
    fitter = _Fitter(title, opts or options(), budget or _Budget(), appendix if appendix is not None else [])
    for block in found:
        fitter.add(block)
        if len(fitter.slides) > MAX_SLIDES:
            break
    return fitter.done()


def _capped(slides: list[dict]) -> list[dict]:
    if len(slides) <= MAX_SLIDES:
        return slides
    note = {"type": "note", "text": f"슬라이드가 {MAX_SLIDES}장을 넘어 뒤를 생략했습니다."}
    return [*slides[:MAX_SLIDES - 1], {"title": "이하 생략", "kind": "content", "blocks": [note]}]


# ---- summary, notes, appendix ---------------------------------------------------------------------------------

def _source_rows(entry: dict) -> list[list[str]]:
    rows = []
    for item in (entry.get("evidence") or [])[:60]:
        if not isinstance(item, dict):
            continue
        n = f"[S{item.get('n')}]" if item.get("n") is not None else ""
        if item.get("kind") == "sql":
            rows.append([n, "조회 결과", "데이터베이스(SQL)", ""])
        else:
            kind = {"image": "그림", "doc": "문서"}.get(item.get("kind"), "문서")
            place = " ".join(str(item.get("path") or "").split())
            at = str(item.get("lines") or "")
            rows.append([n, kind, _cut(" ".join(str(item.get("source") or "").split()), 60),
                         _cut(place + (f":{at}" if at and at != "0-0" else ""), 80)])
    return rows


def _sources_note(entry: dict, with_sql: bool = True) -> str:
    """Where the answer came from: the question, its evidence, the assumptions and the SQL."""
    parts = [f"질문: {_cut(' '.join(str(entry.get('question') or '').split()), 2000)}"]
    lines = []
    for item in (entry.get("evidence") or [])[:60]:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "sql":
            lines.append(f"[{item.get('n')}] 조회 결과")
        else:
            place = "/".join(" ".join(str(item.get(k) or "").split()) for k in ("source", "path") if item.get(k))
            at = str(item.get("lines") or "")
            lines.append(f"[{item.get('n')}] {place}{':' + at if at and at != '0-0' else ''}")
    if lines:
        parts.append("근거:\n" + "\n".join(lines))
    if entry.get("assumptions"):
        parts.append("가정:\n" + "\n".join(f"- {_cut(strip_marks(str(a)), 500)}" for a in entry["assumptions"][:30]))
    if with_sql and entry.get("sql"):
        parts.append("근거 SQL:\n" + _cut(str(entry["sql"]).strip(), 8000))
    return _cut("\n\n".join(parts), MAX_NOTES)


def _generated(date: str) -> str:
    return (f"이 슬라이드는 askdb가 {date or '오늘'} 답변에서 자동으로 만들었습니다. 숫자와 인용은 원본 답변과 근거를 "
            "확인한 뒤 발표하세요.")


def _data_line(entry: dict) -> str:
    rows = _source_rows(entry)
    docs = [r[2] for r in rows if r[1] == "문서" and r[2]]
    parts = []
    if entry.get("sql") or any(r[1] == "조회 결과" for r in rows):
        parts.append("데이터: 데이터베이스 조회(SQL은 부록)")
    if docs:
        parts.append("문서: " + ", ".join(dict.fromkeys(docs[:4])))
    return " · ".join(parts)


def _finish_notes(slides: list[dict], entry: dict, date: str, opts: dict) -> None:
    """Every slide's speaker notes end with where the data came from and how the slides were made; off when the
    노트 포함 option is off."""
    if not opts["notes"]:
        for slide in slides:
            slide.pop("notes", None)
        return
    tail = "\n\n".join(x for x in (_data_line(entry), _generated(date)) if x)
    for slide in slides:
        body = slide.get("notes") or ""
        slide["notes"] = _clean(_cut(strip_marks("\n\n".join(x for x in (body, tail) if x)), MAX_NOTES))


def _appendix(entry: dict, code: list[dict], opts: dict, with_sql: bool = True) -> list[dict]:
    """부록: the sources ([S#]) as a table, the SQL and the long code as monospace panels (20 lines a slide)."""
    out = []
    rows = _source_rows(entry)
    if rows:
        out.append({"title": "부록: 출처", "kind": "appendix",
                    "blocks": [{"type": "table", "columns": ["번호", "종류", "출처", "위치"], "rows": rows[:24],
                                "note": f"근거 {len(rows)}개" + (" · 나머지는 노트에" if len(rows) > 24 else ""),
                                "numeric": [False] * 4}],
                    "notes": "근거 전체:\n" + "\n".join(" ".join(c for c in r if c) for r in rows)})
    texts = []
    if with_sql and entry.get("sql") and opts["code"]:
        texts.append(("부록: 근거 SQL", "sql", str(entry["sql"]).strip()))
    if opts["code"]:
        for item in code:
            texts.append((f"부록: 코드 · {item['title']}", item["lang"], item["text"]))
    for title, lang, text in texts:
        lines = text.expandtabs(4).split("\n")
        chunks = [lines[i:i + MAX_CODE_LINES] for i in range(0, len(lines), MAX_CODE_LINES)][:MAX_APPENDIX_CODE_SLIDES]
        for i, chunk in enumerate(chunks):
            block = {"type": "code", "lang": lang, "text": "\n".join(_cut_width(l, 110) for l in chunk), "more": 0}
            slide = {"title": _cut(title, 70) + (MORE if i else ""), "kind": "appendix", "blocks": [block]}
            if i == 0:
                slide["notes"] = f"{title} 전체:\n{_cut(text, MAX_NOTES - 40)}"
            out.append(slide)
        if len(lines) > MAX_CODE_LINES * MAX_APPENDIX_CODE_SLIDES:
            out[-1]["blocks"].append({"type": "note", "text": "나머지 줄은 슬라이드 노트에 있습니다."})
    return out


# ---- builders -------------------------------------------------------------------------------------------------

def _prose_blocks(found):
    """Budget whole statements before the fitter calculates page heights. Keep compact formatting."""
    for block in found:
        if block["type"] == "para":
            for text in slide_focus.paginate(block["text"], 400):
                yield {**block, "text": text}
        elif block["type"] == "bullets":
            yield {**block, "items": [{**item, "text": text} for item in block["items"]
                                      for text in slide_focus.paginate(item["text"], 260)]}
        else:
            yield block


def _sections(text: str, known: dict, *, paged=False, technical=False):
    """Read prose before budgeting it. A short standalone H1 is the cover, not a lost empty section."""
    sections: list[tuple[str, list[dict]]] = [("요약", [])]
    cover = ""
    blocks = md.blocks(cite.strip(text))
    primary = min((b["level"] for b in blocks if b["type"] == "heading" and b["level"] > 1), default=2)
    for index, block in enumerate(blocks):
        if block["type"] == "heading" and block["level"] <= primary and block["text"]:
            title = " ".join(strip_marks(md.plain(block["text"])).split())
            if not index and block["level"] == 1 and len(title) <= 80:
                cover = title
            else:
                sections.append((title, []))
        elif block["type"] == "rule":
            if paged and sections[-1][1]:
                sections.append(("요약", []))
        else:
            content = _convert(block, MAX_NOTES, False, known)
            if technical and block["type"] == "heading":
                for part in content:
                    part["subheading"] = True
            sections[-1][1].extend(content)
    return cover, [(t, b) for t, b in sections if b]


def _task_pages(title, tasks, budget, opts, code):
    """Paginate actions before table fitting so even a brief deck keeps each owner and due date."""
    lines, rows, lead = tasks
    step = 2 if opts["density"] == "brief" else 3
    name = "실행 항목" if rows and title in ("", "요약") else title
    pages = []
    start = 0
    while start < len(lines) and len(pages) <= MAX_SLIDES:
        # Balance four assignments as two pairs instead of leaving a single row behind.
        end = start + (2 if len(lines) - start == 4 else step)
        if rows:
            block = {"type": "table", "columns": list(slide_focus.TASK_COLUMNS), "rows": rows[start:end]}
        else:
            block = {"type": "bullets", "items": [{"text": line, "level": 0} for line in lines[start:end]]}
        made = _fit(name + (MORE if start else ""), [block], budget, opts, code)
        for page in made:
            if rows and page["kind"] == "table":
                page["blocks"][0]["assignments"] = True
            if lead:
                page["lead"] = lead
            if opts["notes"]:
                page["notes"] = "\n".join(filter(None, [lead, *lines[start:end]]))
        pages.extend(made)
        start = end
    return pages


def _exhibits(title, exhibit, diagram, budget, opts, code):
    """A native table stays editable. Each illustration is introduced independently instead of repeating a title."""
    visuals, leads, notes = exhibit
    pages = []
    for visual, lead in zip(visuals, leads):
        caption = title
        if len(visuals) == 2:
            named = diagram in title or (diagram == "시퀀스도" and "시퀀스" in title)
            if visual["type"] == "diagram_source" and not named:
                caption = title + " · " + diagram
            elif visual["type"] == "table" and named:
                caption = title + (" · 메시지 목록" if diagram == "시퀀스도" else " · 전달 항목")
        made = _fit(caption, [visual], budget, opts, code)
        if made:
            made[0]["lead"] = lead
            for page in made:
                if page["kind"] == "table":
                    page["blocks"][0]["technical"] = True
        pages.extend(made)
    if pages and notes and opts["notes"]:
        pages[0]["notes"] = "\n\n".join(filter(None, [_cut(notes, MAX_NOTES - 2000), pages[0].get("notes")]))
    return pages


def _focused(title, found, budget, opts, code, seen, *, intro=False):
    """Fit the selected claims independently of the native exhibits (which have their own notes)."""
    if tasks := slide_focus.assignments(title, found):
        return _task_pages(title, tasks, budget, opts, code)
    # Instructions must stay in order. A list of raw identifiers is data, not prose.
    if len(found) == 1 and found[0]["type"] == "bullets":
        items = found[0]["items"]
        if all(i["text"].isdigit() for i in items):
            return _fit(title, found, budget, opts, code)
        if found[0].get("ordered") or any(i["text"].startswith(("☐ ", "☑ ")) for i in items):
            pages = []
            step = 2 if opts["density"] == "brief" else 3
            for i in range(0, min(len(items), step * (MAX_SLIDES + 1)), step):
                part = list(_prose_blocks([{**found[0], "items": items[i:i + step]}]))
                pages += _fit(title + (MORE if i else ""), part, budget, opts, code)
            return pages
    heading, content, notes, lead, summary = slide_focus.compose(
        title, found, seen, brief=opts["density"] == "brief", intro=intro)
    if not content:
        return []
    made = []
    if content[0]["type"] in ("bullets", "para"):
        prose = content.pop(0)
        made = _fit(heading, list(_prose_blocks([prose])), budget, opts, code)
        for slide in made:
            slide["focus"] = True
            if heading != title and not summary:
                slide["topic"] = slide_focus.topic(title)
            if summary:
                slide["kind"] = "summary"
    if content:
        visuals = _fit(title if made else heading, content, budget, opts, code)
        if visuals and not made and visuals[0]["kind"] == "chart" and heading != title:
            # The native chart has its own caption. Keep the finding as the slide title.
            visuals[0]["title"] = heading
        if visuals and lead:
            visuals[0]["lead"] = lead
        made += visuals
    for slide in made:
        slide_focus.emphasize(slide)
    if made and notes and opts["notes"]:
        own = made[0].get("notes", "")
        made[0]["notes"] = "\n\n".join(n for n in (_cut(notes, MAX_NOTES - 2000), own) if n)
    return made


def from_entry(entry: dict, project_id: str, opts: dict | None = None, with_sql: bool = True) -> dict:
    """A compact presentation of an answer, with full pagination available under 자세히."""
    opts = options(opts)
    text = str(entry.get("text") or "")
    style = entry.get("writing_style") or {}
    if style and not entry.get("edited_at"):
        from . import report_layout
        text, _ = report_layout.restore_headings(text, style)
    paged = style.get("id") == "slides" or style.get("export") == "pptx"
    if "```slides" in text or "~~~slides" in text:
        blocks = md.blocks(text)
        authored = [b for b in blocks if b.get("lang") == "slides" and b["text"].strip()]
        surrounding = [b for b in blocks if b.get("lang") != "slides"]
        preface = (all(b["type"] in ("paragraph", "heading", "rule") for b in surrounding)
                   and sum(len(b.get("text", "")) for b in surrounding) <= 260)
        if len(authored) == 1 and (paged or preface):
            deck = from_block(cite.strip(authored[0]["text"]), entry, opts, with_sql)
            return {**deck, "project": str(project_id), "source": "auto"}
    date = str(entry.get("at") or "")[:10]
    budget, known, code = _Budget(), _known(entry), []
    detailed, brief = opts["density"] == "detailed", opts["density"] == "brief"
    from . import feature_chapters as feature, writing_templates as forms
    technical = not detailed and not paged and forms.layout(style) in forms.COLUMNS
    spec = technical and forms.layout(style) == feature.KEY
    cover, sections = _sections(text, known, paged=paged, technical=technical)
    question = " ".join(strip_marks(str(entry.get("question") or "")).split())
    if not cover and len(question) > 48 and sections and sections[0][0] != "요약" and len(sections[0][0]) <= 48:
        cover = sections[0][0]
    question = cover or _cut(question, 120)
    slides: list[dict] = []
    if opts["cover"]:
        slides.append({"title": question or "askdb 답변", "kind": "title",
                       "subtitle": " · ".join(p for p in (f"답변 {date}" if date else "", str(project_id)) if p),
                       "blocks": [], "notes": _sources_note(entry, with_sql and opts["code"])})
    sent, read = _entry_pictures(entry)
    front = len(slides)
    seen = set()
    for index, (title, found) in enumerate(sections):
        chapter = feature.BY_TITLE.get(title) if spec else None
        if chapter and (exhibit := slide_focus.exhibit_lines(found, seen)):
            slides += _exhibits(title, exhibit, chapter.diagram or "도식", budget, opts, code)
        elif not detailed:
            slides += _focused(title, found, budget, opts, code, seen, intro=index == 0 and title == "요약")
        else:
            made = _fit(title, list(_prose_blocks(found)), budget, opts, code)
            section_text = _cut("\n".join(md.plain(strip_marks(b.get("text", ""))) if b["type"] != "bullets" else
                                          "\n".join("• " + md.plain(strip_marks(i["text"])) for i in b["items"])
                                          for b in found if b["type"] in TEXT_KINDS | {"quote"}), MAX_NOTES - 2000)
            for slide in made:
                if slide["kind"] in ("content", "two_column") and section_text:
                    slide["notes"] = "\n\n".join(x for x in (section_text, slide.get("notes")) if x)
            if len(made) >= 2:
                slides.append({"title": title, "kind": "section", "subtitle": f"{len(made)}장", "blocks": []})
            slides += made
        if len(slides) > MAX_SLIDES:
            break
    if sent:
        if front < len(slides) and slides[front]["kind"] == "summary":
            front += 1
        slides[front:front] = _fit("질문과 함께 보낸 사진", sent, budget, opts, code)
    if entry.get("chart"):
        slides += _fit("차트", [{"type": "chart", "spec": entry["chart"]}], budget, opts, code)
    for caption, found in visual_plan.slide_blocks(entry):   # the figures the app drew for this answer
        if found["type"] == "diagram":   # through the same reader as a fence of the answer: gate, flip, parts
            slides += _fit(caption, diagram_blocks(found["lang"], found["text"], caption), budget, opts, code)
        else:
            slides += _fit(caption, [found], budget, opts, code)
    result = entry.get("result") or {}
    if result.get("columns") and not _shows_result(sections, result):
        note = "행이 많아 일부만 조회한 결과입니다." if result.get("truncated") else ""
        slides += _fit("조회 결과", [{"type": "table", "columns": result["columns"], "rows": result.get("rows") or [],
                                   "note": note}], budget, opts, code)
    if read:
        slides += _fit("관련 그림", read, budget, opts, code)
    if entry.get("assumptions") and not brief:
        items = [{"text": _cut(strip_marks(str(a)), 300), "level": 0} for a in entry["assumptions"]]
        slides += _fit("가정과 한계", [{"type": "bullets", "items": items}], budget, opts, code)
    slides += _appendix(entry, code if not brief else [], opts, with_sql)
    _finish_notes(slides, entry, date, opts)
    return {"title": md.plain(question) or "askdb 답변", "source": "auto", "date": date, "project": str(project_id),
            "template": opts["template"], "slides": _capped(slides)}


def _parts(text: str) -> list[list[tuple[str, str]]]:
    """Split a slides block at "---" lines into [("md", text) | ("chart"|"table"|"pictures", "")] per slide."""
    lines = md._lines(text)
    inside = set()
    for _lang, _body, start in md.fences(text):
        inside.update(range(start, md._fence_at(lines, start)[2]))
    parts, part, plain_lines = [], [], []

    def close_markdown():
        if any(l.strip() for l in plain_lines):
            part.append(("md", "\n".join(plain_lines)))
        plain_lines.clear()

    for i, line in enumerate(lines):
        mark = None if i in inside else line.rstrip()
        if mark == "---":
            close_markdown()
            if part:
                parts.append(part)
            part = []
        elif mark is not None and mark.strip() in ("{{chart}}", "{{table}}", "{{pictures}}"):
            close_markdown()
            part.append((mark.strip()[2:-2], ""))
        else:
            plain_lines.append(line)
    close_markdown()
    if part:
        parts.append(part)
    return parts


def _take_title(items: list[tuple]) -> tuple[str, bool]:
    """Remove and return the slide's title: the first heading, else the first line of text."""
    for i, (kind, block) in enumerate(items):
        if kind == "md" and block["type"] == "heading" and block["text"]:
            del items[i]
            return block["text"], True
    if not items:
        return "", False
    kind, block = items[0]
    if kind != "md":
        return "", False
    if block["type"] == "paragraph":
        first, _, rest = block["text"].partition("\n")
        if len(first) > 60:
            return "요약", False
        if rest:
            items[0] = ("md", {**block, "text": rest})
        else:
            del items[0]
        return first, False
    if block["type"] == "list" and block["items"]:
        first, rest = block["items"][0], block["items"][1:]
        if rest:
            items[0] = ("md", {**block, "items": rest})
        else:
            del items[0]
        return first["text"].replace("\n", " "), False
    return "", False


def _entry_visual(name: str, entry: dict) -> list[dict]:
    if name == "chart" and entry.get("chart"):
        return [{"type": "chart", "spec": entry["chart"]}]
    if name == "table" and entry.get("result") and entry["result"].get("columns"):
        result = entry["result"]
        note = "행이 많아 일부만 조회한 결과입니다." if result.get("truncated") else ""
        return [{"type": "table", "columns": result["columns"], "rows": result.get("rows") or [], "note": note}]
    if name == "pictures":
        sent, read = _entry_pictures(entry)
        return [*sent, *read] or [{"type": "note", "text": "넣을 사진이 없습니다."}]
    return [{"type": "note", "text": "넣을 차트가 없습니다." if name == "chart" else "넣을 표가 없습니다."}]


def from_block(text: str, entry: dict, opts: dict | None = None, with_sql: bool = True) -> dict:
    """The deck written in a ```slides block; {{chart}}, {{table}} and {{pictures}} come from the entry."""
    opts = options(opts)
    slides: list[dict] = []
    budget, known, code = _Budget(), _known(entry), []
    date = str(entry.get("at") or "")[:10]
    seen = set()
    parts = _parts(text)
    for index, part in enumerate(parts):
        items = []
        for kind, body in part:
            items += [("md", b) for b in md.blocks(body) if b["type"] != "rule"] if kind == "md" else [(kind, None)]
        if not items:
            continue
        title_page = index == 0 and len(parts) > 1 and items[0][0] == "md" and items[0][1].get("level") == 1
        title, headed = _take_title(items)
        title = strip_marks(title)
        if title_page and headed and len(items) <= 1 and all(
                k == "md" and b["type"] == "paragraph" and len(b["text"]) <= 100 for k, b in items):
            if opts["cover"]:
                slide = {"title": _cut(title, 120), "kind": "title", "blocks": []}
                if items:
                    slide["subtitle"] = _cut(strip_marks(items[0][1]["text"]), 200)
                slides.append(slide)
            continue
        found = []
        for kind, block in items:
            found += _convert(block, MAX_NOTES, False, known) if kind == "md" else _entry_visual(kind, entry)
        if not title:
            first = found[0] if found else {}
            title = {"chart": "차트", "table": "표", "code": "코드", "image": "사진", "kpi": "핵심 지표",
                     "diagram_source": "다이어그램"}.get(first.get("type"), "")
        # Respect the author's explicit slide order, short lines and nesting. Edit dense prose only.
        brief = opts["density"] == "brief"
        if opts["density"] != "detailed" and slide_focus.dense(found, brief):
            slides += _focused(title, found, budget, opts, code, seen)
        else:
            body = list(_prose_blocks(found))
            slides += _fit(title, body, budget, opts, code) or [{"title": _cut(title, 60), "kind": "content", "blocks": []}]
        if len(slides) > MAX_SLIDES:
            break
    question = _cut(strip_marks(str(entry.get("question") or "")), 120)
    if not slides:
        slides = [{"title": question, "kind": "title", "blocks": []}]
    if entry and slides[0]["kind"] == "title":
        sources = _sources_note(entry, with_sql and opts["code"])
        slides[0]["notes"] = _cut("\n\n".join(n for n in (sources, slides[0].get("notes")) if n), MAX_NOTES)
    slides += _appendix(entry, code, opts, with_sql) if entry.get("evidence") or code else []
    _finish_notes(slides, entry, date, opts)
    return {"title": md.plain(slides[0]["title"] or question), "source": "block", "date": date,
            "project": "", "template": opts["template"], "slides": _capped(slides)}


def deck(entry: dict, project_id: str, block: str | int = "auto", options: dict | None = None) -> dict:  # noqa: A002
    """"auto", or the n-th (0-based) ```slides fence of the answer. LookupError when there is none.
    `options`: the export dialog's choices (see `options()`); an entry without SQL (sql=0) has none on slides."""
    opts = globals()["options"](options)
    with_sql = bool(entry.get("sql"))
    if block == "auto":
        return from_entry(entry, project_id, opts, with_sql)
    if isinstance(block, str) and block.isascii() and block.isdigit() and len(block) <= 6:
        block = int(block)
    found = [body for lang, body, _ in md.fences(str(entry.get("text") or "")) if lang == "slides"]
    if type(block) is not int or not 0 <= block < len(found):
        raise LookupError(f"슬라이드 블록이 없습니다: {block}")
    made = from_block(cite.strip(found[block]), entry, opts, with_sql)
    made["project"] = str(project_id)
    return made


# ---- .pptx ----------------------------------------------------------------------------------------------------

def to_pptx(deck: dict, project_id: str, pictures=None, options: dict | None = None,  # noqa: A002
            shots: dict | None = None) -> bytes:
    """The deck as a 13.333 x 7.5 in presentation: a master with real layouts, native tables, charts, KPI tiles,
    diagram shapes with glued connectors, pictures, speaker notes. `pictures(ref) -> bytes | None` reads a
    picture an image block names; without it, or when it gives nothing readable, the slide says so. `shots`:
    page -> PNG of a web app's first screen (appshot.shots of app_pages), as faithful's PDF uses them."""
    from . import pptx_deck, slide_plan   # heavy: only when a file is asked for

    opts = globals()["options"](options or {"template": deck.get("template")})
    plan = slide_plan.plan(deck, str(project_id), opts, pictures, shots)
    return pptx_deck.write(plan)


def plan_of(deck: dict, project_id: str, pictures=None, options: dict | None = None) -> dict:  # noqa: A002
    """The layout model of a deck (slide_plan): what the preview and the checks read."""
    from . import slide_plan

    opts = globals()["options"](options or {"template": deck.get("template")})
    return slide_plan.plan(deck, str(project_id), opts, pictures)
