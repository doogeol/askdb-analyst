"""One deck model for the web viewer and the .pptx file, so the preview is what downloads.

Deck  = {"title": str, "source": "block"|"auto", "slides": [Slide]}            at most MAX_SLIDES
Slide = {"title": str, "kind": "title"|"content", "subtitle"?: str, "blocks": [Block]}
Block = bullets{items:[{text, level 0-2}]} | para{text} | code{lang, text}
      | table{columns, rows, note} | chart{spec} | note{text}
      | diagram{lang, text, svg, width, height, h}   a ```diagram / ```mermaid fence, drawn (diagram_svg):
        the viewer shows `svg` (light), the .pptx draws the same scene as native shapes, `h` in inches

Titles, bullets and paragraphs keep inline Markdown; code and table cells are literal.
"""
from __future__ import annotations

import datetime as dt
import io
import math
import re
import unicodedata

from . import chart as chart_spec_layer, cite, diagram_svg, keywords, look, md

MAX_SLIDES = 40
MAX_BULLETS = 7
MAX_TABLE_ROWS = 12
MAX_TABLE_COLUMNS = 8
MAX_TABLE_SLIDES = 3
MAX_CODE_LINES = 18
MAX_CATEGORIES = 50

# Inches. The body box of a content slide, and what the height estimates are made of.
BODY_X, BODY_Y, BODY_W, BODY_H = .6, 1.7, 12.13, 5.1
GAP, ROW_H, NOTE_H, CHART_MIN_H, CHART_MAX_H = .15, .3, .35, 2.4, 5.0
MORE = " (계속)"

FONT, MONO = "맑은 고딕", "Consolas"
INK, INK2, MUTED, ACCENT, PAPER2, LINE = "14171C", "4A5160", "667085", "1D4ED8", "F5F6F8", "E2E5EA"
# A chart takes the light look (look.json), as the viewer's paper does: series slots, grid, text inks.
_LIGHT = look.colours("light")
SERIES = tuple(c.lstrip("#").upper() for c in look.series("light"))
CHART_INK, CHART_MUTED, CHART_GRID, CHART_OTHER = (_LIGHT[k].lstrip("#").upper() for k in ("ink", "muted", "grid", "gray"))
CHART_LINE_PT = look.get("chart", "line")  # 2 pt lines, as the 2 px of the screen
PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

_BAD_XML = re.compile("[\x00-\x08\x0b-\x1f\ud800-\udfff￾￿]")
_NUMERIC = re.compile(r"[+-]?[0-9][0-9,]*(\.[0-9]+)?%?")


def _clean(value) -> str:
    return _BAD_XML.sub(" ", str(value))


def _cut(text: str, limit: int) -> str:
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


def _line_count(text: str, size: float, width: float) -> int:
    per_line = max(width * 72, size)  # points; half an em per width unit, a little generous
    return sum(max(1, math.ceil(_width(line) * size * .52 / per_line)) for line in text.split("\n"))


def _text_height(text: str, size: float, width: float = BODY_W, after: float = 6) -> float:
    return (_line_count(md.plain(text), size, width) * size * 1.2 + after) / 72


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:,}"
    return str(value)


def _numeric_columns(columns: list, rows: list) -> list[bool]:
    flags = []
    for i in range(len(columns)):
        values = [r[i] for r in rows if i < len(r) and r[i] not in (None, "")]
        flags.append(bool(values) and all(
            (isinstance(v, (int, float)) and not isinstance(v, bool))
            or (isinstance(v, str) and _NUMERIC.fullmatch(v.strip())) for v in values))
    return flags


def _column_widths(columns: list, rows: list) -> list[float]:
    weights = []
    for i, name in enumerate(columns):
        longest = max([_width(str(name)[:80])] + [_width(_cell(r[i])[:80]) for r in rows[:36] if i < len(r)])
        weights.append(min(max(longest, 6), 40) + 2)
    total = sum(weights) or 1
    return [BODY_W * w / total for w in weights]


def _row_height(cells: list, widths: list[float]) -> float:
    lines = max([_line_count(_cell(v), 12, w - .16) for v, w in zip(cells, widths)] or [1])
    return max(ROW_H, lines * .2 + .1)


def _table_height(block: dict, widths: list[float]) -> float:
    height = _row_height(block["columns"], widths) + sum(_row_height(r, widths) for r in block["rows"])
    return height + (NOTE_H if block.get("note") else 0)


def _code_height(text: str) -> float:
    return (text.count("\n") + 1) * .2 + .2


# ---- fitting ---------------------------------------------------------------------------------

class _Pages:
    """Fills one titled section into as many slides as it needs."""

    def __init__(self, title: str):
        self.title, self.slides = title, []
        self._reset()

    def _reset(self):
        self.blocks, self.used, self.bullets, self.visuals, self.group = [], 0.0, 0, 0, None

    def flush(self):
        if self.blocks:
            self.slides.append({"title": self.title + (MORE if self.slides else ""),
                                "kind": "content", "blocks": self.blocks})
            self._reset()

    def room(self) -> float:
        return BODY_H - self.used - (GAP if self.blocks else 0)

    def put(self, block: dict, height: float):
        self.used += height + (GAP if self.blocks else 0)
        self.blocks.append(block)
        self.group = None

    def add(self, block: dict):
        kind = block["type"]
        if kind == "bullets":
            self.add_bullets(block["items"])
        elif kind == "table":
            self.add_table(block["columns"], block["rows"], block.get("note", ""))
        elif kind == "chart":
            self.add_chart(block["spec"])
        elif kind == "diagram":
            self.add_diagram(block)
        else:
            if kind == "code":
                block = _code_block(block)
                height = _code_height(block["text"])
            else:
                block = {**block, "text": _cut(block["text"], 600)}
                size = 14 if kind == "note" else 18
                height = _text_height(block["text"], size, after=8)
            if height > self.room():
                self.flush()
            self.put(block, height)

    def add_bullets(self, items: list[dict]):
        group = object()
        for item in items:
            height = _text_height(item["text"], 20)
            if self.bullets >= MAX_BULLETS or (height > self.room() and self.blocks):
                self.flush()
            if self.group is group:
                self.blocks[-1]["items"].append(item)
                self.used += height
            else:
                self.put({"type": "bullets", "items": [item]}, height)
                self.group = group
            self.bullets += 1

    def add_table(self, columns: list, rows: list, note: str = ""):
        notes = [note] if note else []
        if len(columns) > MAX_TABLE_COLUMNS:
            notes.append(f"열 {len(columns)}개 중 {MAX_TABLE_COLUMNS}개만 표시")
        columns = [_cut(str(c), 80) for c in columns[:MAX_TABLE_COLUMNS]]
        if not columns:
            self.add({"type": "note", "text": "넣을 표가 없습니다."})
            return
        total = len(rows)
        rows = [[v if v is None or isinstance(v, (int, float)) else _cut(str(v), 80) for v in list(r)[:len(columns)]]
                for r in rows[:MAX_TABLE_ROWS * MAX_TABLE_SLIDES]]
        widths = _column_widths(columns, rows)
        head = _row_height(columns, widths)
        shown, parts = 0, 0
        while parts < MAX_TABLE_SLIDES:
            if self.visuals >= 2:
                self.flush()
            # A table is never started in the space left over unless a whole slide's share of it fits.
            share = rows[shown:shown + MAX_TABLE_ROWS]
            height = head + sum(_row_height(r, widths) for r in share)
            reserve = NOTE_H if notes or shown + len(share) < total else 0
            if height + reserve > self.room() and self.blocks:
                self.flush()
            count = len(share)
            if height + reserve > self.room():  # tall rows: fewer of them, with room for the note
                height, count = head, 0
                for row in share:
                    step = _row_height(row, widths)
                    if count and height + step > self.room() - NOTE_H:
                        break
                    height, count = height + step, count + 1
            chunk = rows[shown:shown + count]
            shown, parts = shown + count, parts + 1
            last = shown >= len(rows) or parts == MAX_TABLE_SLIDES
            if last and shown < total:
                notes.append(f"전체 {total:,}행 중 {shown}행")
            text = " · ".join(notes) if last else ""
            self.put({"type": "table", "columns": columns, "rows": chunk, "note": text},
                     height + (NOTE_H if text else 0))
            self.visuals += 1
            if last:
                break
            self.flush()

    def add_chart(self, spec: dict):
        categories = spec.get("x") or []
        series = spec.get("series") or []
        if not categories or not series:
            self.add({"type": "note", "text": "넣을 차트가 없습니다."})
            return
        if len(categories) > MAX_CATEGORIES:
            values = [s.get("values") or [] for s in series]
            rows = [[label, *(v[i] if i < len(v) else None for v in values)]
                    for i, label in enumerate(categories)]
            self.add_table(["항목", *(str(s.get("name", "")) for s in series)], rows)
            return
        if self.visuals >= 2 or CHART_MIN_H > self.room():
            self.flush()
        self.put({"type": "chart", "spec": spec}, CHART_MIN_H)
        self.visuals += 1


    def add_diagram(self, block: dict):
        """A drawing, as large as fits a slide's body (never more than 1.25 times its own size)."""
        drawn = _diagram_block(block)
        if self.visuals >= 2 or (drawn["h"] > self.room() and self.blocks):
            self.flush()
        self.put(drawn, drawn["h"])
        self.visuals += 1


def _scene(block: dict):
    try:
        return diagram_svg.scene_of(block.get("lang", "diagram"), block.get("text", ""))
    except diagram_svg.DiagramError as exc:
        return diagram_svg.fail_scene(exc)


def _diagram_block(block: dict) -> dict:
    scene = _scene(block)
    svg, width, height = diagram_svg.to_svg(scene, "light")
    scale = min(BODY_W * 96 / width, BODY_H * 96 / height, 1.25)
    return {"type": "diagram", "lang": block.get("lang", "diagram"), "text": block.get("text", ""), "svg": svg,
            "width": width, "height": height, "h": round(height * scale / 96, 3)}


def _code_block(block: dict) -> dict:
    lines = str(block.get("text", "")).expandtabs(4).split("\n")
    if len(lines) > MAX_CODE_LINES:
        lines = [*lines[:MAX_CODE_LINES], "…"]
    return {"type": "code", "lang": block.get("lang", ""), "text": "\n".join(_cut_width(l, 120) for l in lines)}


def _fit(title: str, found: list[dict]) -> list[dict]:
    pages = _Pages(_cut(title, 60))
    for block in found:
        pages.add(block)
        if len(pages.slides) > MAX_SLIDES:
            break
    pages.flush()
    return pages.slides


def _capped(slides: list[dict]) -> list[dict]:
    if len(slides) <= MAX_SLIDES:
        return slides
    note = {"type": "note", "text": f"슬라이드가 {MAX_SLIDES}장을 넘어 뒤를 생략했습니다."}
    return [*slides[:MAX_SLIDES - 1], {"title": "이하 생략", "kind": "content", "blocks": [note]}]


# ---- builders --------------------------------------------------------------------------------

def _convert(block: dict, limit: int, bulleted: bool) -> list[dict]:
    """A Markdown block as deck blocks. `bulleted`: paragraphs become level-0 bullets (auto deck)."""
    kind = block["type"]
    if kind in ("paragraph", "heading"):
        text = block["text"] if kind == "paragraph" else f"**{block['text']}**"
        if not block["text"]:
            return []
        if bulleted:
            return [{"type": "bullets", "items": [{"text": _cut(text, limit), "level": 0}]}]
        return [{"type": "para", "text": _cut(text, limit)}]
    if kind == "list":
        items = []
        for item in block["items"]:
            box = "" if item["checked"] is None else "☑ " if item["checked"] else "☐ "
            items.append({"text": _cut(box + item["text"], limit), "level": min(item["level"], 2)})
        return [{"type": "bullets", "items": items}]
    if kind == "code" and block["lang"] in diagram_svg.LANGS:
        return [{"type": "diagram", "lang": block["lang"], "text": block["text"]}]
    if kind == "code":
        return [{"type": "code", "lang": block["lang"], "text": block["text"]}]
    if kind == "table":
        return [{"type": "table", "columns": [md.plain(c) for c in block["head"]],
                 "rows": [[md.plain(c) for c in row] for row in block["rows"]], "note": ""}]
    if kind == "quote":
        return [b for inner in block["blocks"] for b in _convert(inner, limit, bulleted)]
    return []


def _entry_visual(name: str, entry: dict) -> dict:
    if name == "chart" and entry.get("chart"):
        return {"type": "chart", "spec": entry["chart"]}
    if name == "table" and entry.get("result") and entry["result"].get("columns"):
        result = entry["result"]
        note = "행이 많아 일부만 조회한 결과입니다." if result.get("truncated") else ""
        return {"type": "table", "columns": result["columns"], "rows": result.get("rows") or [], "note": note}
    return {"type": "note", "text": "넣을 차트가 없습니다." if name == "chart" else "넣을 표가 없습니다."}


def _parts(text: str) -> list[list[tuple[str, str]]]:
    """Split a slides block at "---" lines into [("md", text) | ("chart"|"table", "")] per slide."""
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
        elif mark is not None and mark.strip() in ("{{chart}}", "{{table}}"):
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


def from_block(text: str, entry: dict) -> dict:
    """The deck written in a ```slides block; {{chart}} and {{table}} come from the entry."""
    slides: list[dict] = []
    for index, part in enumerate(_parts(text)):
        items = []
        for kind, body in part:
            items += [("md", b) for b in md.blocks(body) if b["type"] != "rule"] if kind == "md" else [(kind, None)]
        if not items:
            continue
        title, headed = _take_title(items)
        if index == 0 and headed and len(items) <= 1 and all(
                k == "md" and b["type"] == "paragraph" for k, b in items):
            slide = {"title": _cut(title, 120), "kind": "title", "blocks": []}
            if items:
                slide["subtitle"] = _cut(items[0][1]["text"], 200)
            slides.append(slide)
            continue
        found = []
        for kind, block in items:
            found += _convert(block, 600, False) if kind == "md" else [_entry_visual(kind, entry)]
        if not title:
            first = found[0] if found else {}
            title = {"chart": "차트", "table": "표", "code": "코드"}.get(first.get("type"), "")
        slides += _fit(title, found) or [{"title": _cut(title, 60), "kind": "content", "blocks": []}]
        if len(slides) > MAX_SLIDES:
            break
    question = _cut(str(entry.get("question") or ""), 120)
    if not slides:
        slides = [{"title": question, "kind": "title", "blocks": []}]
    return {"title": md.plain(slides[0]["title"] or question), "source": "block", "slides": _capped(slides)}


def from_entry(entry: dict, project_id: str) -> dict:
    """The automatic deck of any answer: title, the text by heading, chart, table, assumptions, SQL."""
    question = _cut(" ".join(str(entry.get("question") or "").split()), 120)
    date = str(entry.get("at") or "")[:10]
    slides = [{"title": question, "kind": "title",
               "subtitle": " · ".join(p for p in (date, str(project_id)) if p), "blocks": []}]
    sections: list[tuple[str, list]] = [("요약", [])]
    for block in md.blocks(cite.strip(str(entry.get("text") or ""))):  # no [n] on a slide
        if block["type"] == "heading" and block["level"] <= 2 and block["text"]:
            sections.append((block["text"], []))
        elif not (block["type"] == "code" and block["lang"] in ("html", "slides", "show")):
            sections[-1][1].extend(_convert(block, 300, True))
    for title, found in sections:
        slides += _fit(title, found)
        if len(slides) > MAX_SLIDES:
            break
    if entry.get("chart"):
        slides += _fit("차트", [_entry_visual("chart", entry)])
    if (entry.get("result") or {}).get("columns"):
        slides += _fit("표", [_entry_visual("table", entry)])
    if entry.get("assumptions"):
        items = [{"text": _cut(str(a), 300), "level": 0} for a in entry["assumptions"]]
        slides += _fit("가정", [{"type": "bullets", "items": items}])
    if entry.get("sql"):
        slides += _fit("근거 SQL", [{"type": "code", "lang": "sql", "text": str(entry["sql"]).strip()}])
    return {"title": md.plain(question), "source": "auto", "slides": _capped(slides)}


def deck(entry: dict, project_id: str, block: str | int = "auto") -> dict:
    """"auto", or the n-th (0-based) ```slides fence of the answer. LookupError when there is none."""
    if block == "auto":
        return from_entry(entry, project_id)
    if isinstance(block, str) and block.isascii() and block.isdigit() and len(block) <= 6:
        block = int(block)
    found = [body for lang, body, _ in md.fences(str(entry.get("text") or "")) if lang == "slides"]
    if type(block) is not int or not 0 <= block < len(found):
        raise LookupError(f"슬라이드 블록이 없습니다: {block}")
    return from_block(cite.strip(found[block]), entry)


# ---- .pptx -----------------------------------------------------------------------------------

def to_pptx(deck: dict, project_id: str) -> bytes:
    """The deck as a 13.333 x 7.5 in presentation with native tables and charts."""
    from pptx import Presentation  # heavy: only when a file is asked for
    from pptx.util import Emu

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
    blank = prs.slide_layouts[6]
    for number, model in enumerate(deck["slides"][:MAX_SLIDES], 1):
        shapes = prs.slides.add_slide(blank).shapes
        if model.get("kind") == "title":
            _title_slide(shapes, model)
        else:
            _content_slide(shapes, model, str(project_id), number)
    props = prs.core_properties
    props.title = _clean(deck.get("title", ""))[:255]
    props.author = props.last_modified_by = "askdb"
    props.created = props.modified = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _font(font, size=None, color=None, bold=None, italic=None, name=FONT):
    """Latin and East Asian typeface both: without a:ea each machine picks its own Korean font."""
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    if size is not None:
        font.size = Pt(size)
    if color is not None:
        font.color.rgb = RGBColor.from_string(color)
    if bold is not None:
        font.bold = bold
    if italic is not None:
        font.italic = italic
    font.name = name
    latin = font._rPr.find(qn("a:latin"))
    ea = font._rPr.find(qn("a:ea"))
    if ea is None:
        ea = latin.makeelement(qn("a:ea"), {})
        latin.addnext(ea)
    ea.set("typeface", FONT)


def _runs(paragraph, text: str, size: float, color: str = INK, bold: bool = False, markdown: bool = True,
          marks: bool = True):
    """`marks`: a model mark `{{k:…}}` is a run in its kind's colour (keywords.COLOURS), bold; titles pass
    False and keep the words in their own colour, as headings do on the screen."""
    runs = md.inline(text) if markdown else [{"text": text, "bold": False, "italic": False,
                                              "code": False, "strike": False}]
    for item in runs:
        kind = item.get("kw") if marks else None
        for i, piece in enumerate(_clean(item["text"]).split("\n")):
            if i:
                paragraph.add_line_break()
            if not piece:
                continue
            run = paragraph.add_run()
            run.text = piece
            _font(run.font, size, keywords.COLOURS[kind] if kind else color, bold or item["bold"] or bool(kind),
                  item["italic"], MONO if item["code"] else FONT)
            if item["strike"]:
                run.font._rPr.set("strike", "sngStrike")


def _frame(shape, margins: float = 0):
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
    from pptx.util import Inches

    frame = shape.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = MSO_ANCHOR.TOP
    frame.margin_left = frame.margin_right = Inches(margins)
    frame.margin_top = frame.margin_bottom = Inches(margins)
    return frame


def _textbox(shapes, x, y, w, h):
    from pptx.util import Inches

    return _frame(shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)))


def _rectangle(shapes, x, y, w, h, color: str):
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    shape = shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(color)
    shape.line.fill.background()
    shape.shadow.inherit = False
    return shape


def _title_slide(shapes, model: dict):
    title = model.get("title", "")
    height = max(.8, _line_count(md.plain(title), 40, BODY_W) * 40 * 1.2 / 72 + .1)
    _rectangle(shapes, BODY_X, 2.35, 1.2, .05, ACCENT)
    _runs(_textbox(shapes, BODY_X, 2.6, BODY_W, height).paragraphs[0], title, 40, bold=True, marks=False)
    if model.get("subtitle"):
        top = min(2.6 + height + .2, 6.3)
        _runs(_textbox(shapes, BODY_X, top, BODY_W, 7.2 - top).paragraphs[0], model["subtitle"], 18, MUTED)


def _content_slide(shapes, model: dict, project_id: str, number: int):
    from pptx.enum.text import PP_ALIGN

    _runs(_textbox(shapes, BODY_X, .45, BODY_W, .9).paragraphs[0], model.get("title", ""), 28, bold=True,
          marks=False)
    _rectangle(shapes, BODY_X, 1.42, 1.2, .05, ACCENT)
    _body(shapes, model.get("blocks") or [])
    _runs(_textbox(shapes, BODY_X, 7.0, 8, .3).paragraphs[0], f"askdb · {_cut(project_id, 60)}", 10, MUTED,
          markdown=False)
    page = _textbox(shapes, BODY_X + BODY_W - 1, 7.0, 1, .3).paragraphs[0]
    page.alignment = PP_ALIGN.RIGHT
    _runs(page, str(number), 10, MUTED)


def _height(block: dict, bullet_size: int) -> float:
    kind = block["type"]
    if kind == "bullets":
        return sum(_text_height(i["text"], bullet_size) for i in block["items"])
    if kind == "code":
        return _code_height(block["text"])
    if kind == "table":
        return _table_height(block, _column_widths(block["columns"], block["rows"]))
    if kind == "diagram":
        return block["h"]
    return _text_height(block["text"], 14 if kind == "note" else 18, after=8)


def _body(shapes, found: list[dict]):
    count = sum(len(b["items"]) for b in found if b["type"] == "bullets")
    size = 20 if count <= 6 else 18
    charts = sum(b["type"] == "chart" for b in found)
    fixed = sum(_height(b, size) for b in found if b["type"] != "chart") + GAP * max(len(found) - 1, 0)
    chart_h = min(CHART_MAX_H, max(2.0, (BODY_H - fixed) / charts)) if charts else 0
    half = (BODY_H - GAP) / 2
    halves = (len(found) == 2 and all(b["type"] in ("chart", "table") for b in found)
              and all(b["type"] == "chart" or _height(b, size) <= half + .01 for b in found))
    y = BODY_Y
    for i, block in enumerate(found):
        kind = block["type"]
        height = chart_h if kind == "chart" else _height(block, size)
        if halves:
            y, height = BODY_Y + i * (half + GAP), half
        if kind == "bullets":
            _bullets(_textbox(shapes, BODY_X, y, BODY_W, height), block["items"], size)
        elif kind in ("para", "note"):
            frame = _textbox(shapes, BODY_X, y, BODY_W, height)
            _runs(frame.paragraphs[0], block["text"], 14 if kind == "note" else 18,
                  MUTED if kind == "note" else INK)
        elif kind == "code":
            _code(shapes, y, height, block["text"])
        elif kind == "table":
            _table(shapes, y, block)
        elif kind == "diagram":
            _diagram(shapes, y, height, block)
        else:
            _chart(shapes, y, height, block["spec"])
        y += height + GAP


def _bullets(frame, items: list[dict], size: int):
    from pptx.oxml.ns import qn
    from pptx.util import Inches, Pt

    for i, item in enumerate(items):
        paragraph = frame.add_paragraph() if i else frame.paragraphs[0]
        level = item.get("level", 0)
        paragraph.level = level
        paragraph.space_after = Pt(6)
        properties = paragraph._p.get_or_add_pPr()
        properties.set("marL", str(int(Inches(.25 + .35 * level))))
        properties.set("indent", str(-int(Inches(.25))))
        bullet = properties.makeelement(qn("a:buChar"), {"char": "•" if level == 0 else "–"})
        properties.append(bullet)
        _runs(paragraph, item["text"], size if level == 0 else 16, INK if level == 0 else INK2)


def _code(shapes, y: float, height: float, text: str):
    frame = _frame(_rectangle(shapes, BODY_X, y, BODY_W, height, PAPER2), .1)
    for i, line in enumerate(text.split("\n")):
        paragraph = frame.add_paragraph() if i else frame.paragraphs[0]
        paragraph.alignment = 1  # left: shapes centre their text by default
        run = paragraph.add_run()
        run.text = _clean(line) or " "
        _font(run.font, 12, INK, name=MONO)


def _border(cell_properties, sides: tuple):
    """Hairlines. They go before the fill: the schema fixes the order inside a:tcPr."""
    from pptx.oxml.ns import qn

    for position, side in enumerate(("a:lnL", "a:lnR", "a:lnT", "a:lnB")):
        line = cell_properties.makeelement(qn(side), {"w": "9525"})
        if side[4:] in sides:
            fill = line.makeelement(qn("a:solidFill"), {})
            fill.append(fill.makeelement(qn("a:srgbClr"), {"val": LINE}))
        else:
            fill = line.makeelement(qn("a:noFill"), {})
        line.append(fill)
        cell_properties.insert(position, line)


def _table(shapes, y: float, block: dict):
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.oxml.ns import qn
    from pptx.util import Inches

    columns, rows = block["columns"], block["rows"]
    widths = _column_widths(columns, rows)
    grid = [columns, *rows]
    heights = [_row_height(r, widths) for r in grid]
    frame = shapes.add_table(len(grid), len(columns), Inches(BODY_X), Inches(y), Inches(BODY_W),
                             Inches(sum(heights)))
    table = frame.table
    table.first_row, table.horz_banding = True, False
    table._tbl.tblPr.find(qn("a:tableStyleId")).text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"  # no style
    for column, width in zip(table.columns, widths):
        column.width = Inches(width)
    right = _numeric_columns(columns, rows)
    for r, values in enumerate(grid):
        table.rows[r].height = Inches(heights[r])
        for c in range(len(columns)):
            cell = table.cell(r, c)
            cell.margin_left = cell.margin_right = Inches(.08)
            cell.margin_top = cell.margin_bottom = Inches(.04)
            paragraph = cell.text_frame.paragraphs[0]
            if right[c]:
                paragraph.alignment = PP_ALIGN.RIGHT
            value = values[c] if c < len(values) else None
            _runs(paragraph, _cell(value), 12, bold=r == 0, markdown=False)
            if r == 0:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor.from_string(PAPER2)
            else:
                cell.fill.background()
            _border(cell._tc.get_or_add_tcPr(), ("T", "B"))
    if block.get("note"):
        note = _textbox(shapes, BODY_X, y + sum(heights) + .08, BODY_W, NOTE_H - .08)
        _runs(note.paragraphs[0], block["note"], 11, MUTED, markdown=False)


def _workbook_text(value) -> str:
    """The chart's embedded workbook would turn "=…" into a formula and an address into a link."""
    text = _clean(value)
    if text.startswith(("=", "{=", "http://", "https://", "ftp://", "mailto:", "internal:", "external:")):
        return "​" + text
    return text


def _finite(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _alpha(series, value: float) -> None:
    """A wash: the solid fill of `series` at `value` opacity (python-pptx has no word for it)."""
    from pptx.oxml.ns import qn

    solid = series._element.spPr.find(qn("a:solidFill"))
    colour = solid.find(qn("a:srgbClr")) if solid is not None else None
    if colour is not None:
        colour.append(colour.makeelement(qn("a:alpha"), {"val": str(int(value * 100000))}))


def _chart(shapes, y: float, height: float, spec: dict):
    """A native chart of the spec, in the look of the screen: the same kinds (bar, line, area, stacked,
    scatter, donut), series slots, grid and text inks; 2 pt lines; a legend from two series on."""
    from pptx.chart.data import CategoryChartData, XyChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_MARKER_STYLE
    from pptx.oxml.ns import qn
    from pptx.util import Inches, Pt

    kind = spec.get("type") if spec.get("type") in chart_spec_layer.KINDS else "bar"
    if kind == "stacked" and len(spec["series"]) < 2:
        kind = "bar"
    if kind == "donut" and len(spec["series"]) != 1:
        kind = "bar"
    labels = [_workbook_text(v) for v in spec["x"]]
    values = []
    for series in spec["series"][:len(SERIES)]:
        got = [_finite(v) for v in series.get("values", [])[:len(labels)]]
        values.append(got + [None] * (len(labels) - len(got)))
    other = False
    if kind == "donut":
        labels, folded, count = chart_spec_layer.fold(labels, [max(0, v or 0) for v in values[0]])
        values = [folded]
        other = bool(count or spec.get("folded"))
    whole = all(v is None or float(v).is_integer() for got in values for v in got)
    # "#,##0.##" prints whole numbers as "5."
    number_format = "#,##0" if whole else "#,##0.##"
    stacked_area = kind == "area" and len(values) > 1 and all(v is None or v >= 0 for got in values for v in got)
    if kind == "scatter":
        xs = spec.get("xv") or [_finite(_number_of(v)) for v in spec["x"]]
        data = XyChartData(number_format=number_format)
        for series, got in zip(spec["series"], values):
            xy = data.add_series(_workbook_text(series.get("name", "")))
            for xv, yv in zip(xs, got):
                if _finite(xv) is not None and yv is not None:
                    xy.add_data_point(xv, yv)
        chart_type = XL_CHART_TYPE.XY_SCATTER
    else:
        data = CategoryChartData(number_format=number_format)
        data.categories = labels
        for series, got in zip(spec["series"], values):
            data.add_series(_workbook_text(series.get("name", "")), got)
        chart_type = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS,
                      "area": XL_CHART_TYPE.AREA_STACKED if stacked_area else XL_CHART_TYPE.AREA,
                      "stacked": XL_CHART_TYPE.COLUMN_STACKED, "donut": XL_CHART_TYPE.DOUGHNUT}[kind]
    chart = shapes.add_chart(chart_type, Inches(BODY_X), Inches(y), Inches(BODY_W), Inches(height), data).chart
    _font(chart.font, 12, CHART_MUTED)
    plot = chart.plots[0]
    plot.vary_by_categories = kind == "donut"
    if kind == "donut":
        series = plot.series[0]
        for i in range(len(labels)):
            point = series.points[i]
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = RGBColor.from_string(
                CHART_OTHER if other and i == len(labels) - 1 else SERIES[i % len(SERIES)])
            point.format.line.color.rgb = RGBColor.from_string("FFFFFF")  # the 2 px surface gap
            point.format.line.width = Pt(1.5)
        hole = plot._element.find(qn("c:holeSize"))
        if hole is None:
            hole = plot._element.makeelement(qn("c:holeSize"), {})
            plot._element.append(hole)
        hole.set("val", "60")
        plot.has_data_labels = True
        labels_ = plot.data_labels
        labels_.show_percentage, labels_.show_value, labels_.show_category_name = True, False, False
        labels_.number_format, labels_.number_format_is_linked = "0%", False
        chart.has_legend = True
        chart.legend.position = XL_LEGEND_POSITION.RIGHT
        chart.legend.include_in_layout = False
    else:
        for i, series in enumerate(plot.series):
            color = RGBColor.from_string(SERIES[i])
            if kind in ("line", "scatter"):
                if kind == "line":
                    series.smooth = False
                    series.format.line.color.rgb = color
                    series.format.line.width = Pt(CHART_LINE_PT)
                else:
                    series.format.line.fill.background()  # points only
                series.marker.style = XL_MARKER_STYLE.CIRCLE
                series.marker.size = 7
                series.marker.format.fill.solid()
                series.marker.format.fill.fore_color.rgb = color
                series.marker.format.line.color.rgb = RGBColor.from_string("FFFFFF")
            elif kind == "area":
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = color
                _alpha(series, .35)
                series.format.line.color.rgb = color
                series.format.line.width = Pt(CHART_LINE_PT)
            else:
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = color
                if kind == "stacked":  # the surface gap between segments
                    series.format.line.color.rgb = RGBColor.from_string("FFFFFF")
                    series.format.line.width = Pt(1.5)
        if kind in ("bar", "stacked"):
            plot.gap_width = 80
            if kind == "stacked":
                plot.overlap = 100
        axis = chart.value_axis
        axis.tick_labels.number_format, axis.tick_labels.number_format_is_linked = number_format, False
        axis.major_gridlines.format.line.color.rgb = RGBColor.from_string(CHART_GRID)
        axis.format.line.fill.background()  # one baseline, no axis rule beside the ticks
        if len(values) > 1:
            chart.has_legend = True
            chart.legend.position = XL_LEGEND_POSITION.BOTTOM
            chart.legend.include_in_layout = False
        else:
            chart.has_legend = False
            if kind in ("bar", "line") and len(labels) <= 12:
                plot.has_data_labels = True
                plot.data_labels.number_format = number_format
                plot.data_labels.number_format_is_linked = False
    title = _clean(spec.get("title", ""))
    chart.has_title = bool(title)  # False also stops a lone series' name becoming the title
    if title:
        paragraph = chart.chart_title.text_frame.paragraphs[0]
        _runs(paragraph, _cut(title, 80), 14, CHART_INK, bold=True, markdown=False)


def _number_of(text):
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


def _diagram(shapes, y: float, height: float, block: dict):
    """The drawing as native shapes (boxes, lines, words that stay editable), in the light colours, centred
    in the body box. The same scene as the SVG the viewer shows."""
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_LINE
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.oxml.ns import qn
    from pptx.util import Emu, Pt

    scene = _scene(block)
    left, top, right, bottom = diagram_svg.bounds(scene)
    pad = diagram_svg.PAD
    head = 40 if scene.title else 0
    left, top = left - pad, top - pad - head
    width, tall = right + pad - left, bottom + pad - top
    scale = min(BODY_W * 96 / width, height * 96 / tall, 1.25) / 96   # inches per px
    emu = 914400 * scale
    x0 = BODY_X + (BODY_W - width * scale) / 2
    colours = diagram_svg.TOKENS["light"]

    def at(x, y_):
        return Emu(int((x0 + (x - left) * scale) * 914400)), Emu(int((y + (y_ - top) * scale) * 914400))

    def colour(role):
        return RGBColor.from_string(colours[role].lstrip("#"))

    def dash(look: dict):
        return MSO_LINE.ROUND_DOT if look["dash"] == diagram_svg.LOOKS["ln-dot"]["dash"] else MSO_LINE.DASH

    def paint(shape, look: dict, closed: bool = True):
        shape.shadow.inherit = False
        if closed and look.get("fill") not in (None, "none"):
            shape.fill.solid()
            shape.fill.fore_color.rgb = colour(look["fill"])
        else:
            shape.fill.background()
        if look.get("stroke"):
            shape.line.color.rgb = colour(look["stroke"])
            shape.line.width = Pt(max(.5, look["sw"] * .75 * scale * 96))
            if look.get("dash"):
                shape.line.dash_style = dash(look)
        else:
            shape.line.fill.background()

    def segment(x1, y1, x2, y2, look, start_head=False, end_head=False):
        line = shapes.add_connector(MSO_CONNECTOR.STRAIGHT, *at(x1, y1), *at(x2, y2))
        line.line.color.rgb = colour(look["stroke"])
        line.line.width = Pt(max(.5, look["sw"] * .75 * scale * 96))
        if look.get("dash"):
            line.line.dash_style = dash(look)
        ln = line.line._get_or_add_ln()   # the ends go last: the schema fixes the order inside a:ln
        for wanted, tag in ((start_head, "a:headEnd"), (end_head, "a:tailEnd")):
            if wanted:
                ln.append(ln.makeelement(qn(tag), {"type": "triangle", "w": "lg", "len": "lg"}))

    if scene.title:
        _diagram_text(shapes, scene.title, left + pad, top + pad + 18, "title", "start", at, scale)
    items = scene.items
    used = set()
    for index, item in enumerate(items):
        kind = item[0]
        if index in used:
            continue
        if kind == "rect":
            _, x, y_, w, h, rx, name = item
            shape = shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rx else MSO_SHAPE.RECTANGLE, *at(x, y_),
                                     Emu(int(w * emu)), Emu(int(h * emu)))
            if rx:
                shape.adjustments[0] = min(.5, rx / max(min(w, h), 1))
            paint(shape, diagram_svg.LOOKS[name])
        elif kind == "shape":   # a cylinder (data) or a note with a folded corner: the preset shapes
            _, form, x, y_, w, h, name = item
            shape = shapes.add_shape(MSO_SHAPE.CAN if form == "can" else MSO_SHAPE.FOLDED_CORNER, *at(x, y_),
                                     Emu(int(w * emu)), Emu(int(h * emu)))
            paint(shape, diagram_svg.LOOKS[name])
        elif kind == "circle":
            _, cx, cy, r, name = item
            shape = shapes.add_shape(MSO_SHAPE.OVAL, *at(cx - r, cy - r), Emu(int(2 * r * emu)), Emu(int(2 * r * emu)))
            paint(shape, diagram_svg.LOOKS[name])
        elif kind == "poly" and not item[2].startswith("hd"):   # a decision: the preset diamond
            xs, ys = [p_[0] for p_ in item[1]], [p_[1] for p_ in item[1]]
            shape = shapes.add_shape(MSO_SHAPE.DIAMOND, *at(min(xs), min(ys)), Emu(int((max(xs) - min(xs)) * emu)),
                                     Emu(int((max(ys) - min(ys)) * emu)))
            paint(shape, diagram_svg.LOOKS[item[2]])
        elif kind == "path":
            points = list(item[1])
            ends = {"start": False, "end": False}
            for later in range(index + 1, min(index + 3, len(items))):   # its heads, drawn just after it
                follow = items[later]
                if follow[0] != "poly" or not follow[2].startswith("hd"):
                    break
                tip = follow[1][0]
                near_end = math.dist(tip, points[-1]) <= math.dist(tip, points[0])
                if near_end:
                    points[-1] = tip
                else:
                    points[0] = tip
                ends["end" if near_end else "start"] = True
                used.add(later)
            look = diagram_svg.LOOKS[item[2]]
            pairs = list(zip(points, points[1:]))
            for n, ((x1, y1), (x2, y2)) in enumerate(pairs):
                segment(x1, y1, x2, y2, look, ends["start"] and n == 0, ends["end"] and n == len(pairs) - 1)
        elif kind == "line":
            _, x1, y1, x2, y2, name = item
            segment(x1, y1, x2, y2, diagram_svg.LOOKS[name])
        elif kind == "text":
            _, x, y_, words, name, anchor = item
            _diagram_text(shapes, words, x, y_, name, anchor, at, scale)


def _diagram_text(shapes, words: str, x: float, y: float, name: str, anchor: str, at, scale: float):
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Emu

    look = diagram_svg.LOOKS[name]
    size = look["size"]
    wide = diagram_svg.measure(words, size, look["font"] == "mono", look.get("weight", 400), look.get("track", 0)) + 8
    left = x - wide / 2 if anchor == "middle" else x - wide + 4 if anchor == "end" else x - 4
    (ex, ey), (ew, eh) = at(left, y - size * 1.05), (int(wide * 914400 * scale), int(size * 1.5 * 914400 * scale))
    box = shapes.add_textbox(ex, ey, Emu(ew), Emu(eh))
    frame = box.text_frame
    frame.word_wrap = False
    frame.vertical_anchor = MSO_ANCHOR.TOP
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    paragraph = frame.paragraphs[0]
    paragraph.alignment = {"middle": PP_ALIGN.CENTER, "end": PP_ALIGN.RIGHT}.get(anchor, PP_ALIGN.LEFT)
    run = paragraph.add_run()
    run.text = _clean(words)
    colour = diagram_svg.TOKENS["light"][look["fill"]].lstrip("#")
    _font(run.font, max(5.0, size * .75 * scale * 96), colour, look.get("weight", 400) >= 600,
          name=MONO if look["font"] == "mono" else FONT)
    run.font.color.rgb = RGBColor.from_string(colour)
