"""Real tables (and the data series of charts) out of untrusted documents, as plain dicts.

A later step stores them as rows (docs.tables / docs.table_rows) and as markdown search chunks; nothing
here touches the database. Runs inside the isolated worker for untrusted files, so every read is bounded:
members are unpacked with extract.zip_member against a running total (MAX_UNPACKED), `deadline` is
checked between members, tables and every few thousand tags, an XML part with a DTD (<!DOCTYPE or
<!ENTITY) is refused before it is looked at, and the XML is scanned by a linear tokenizer (str.find, no
regular expression with backtracking over attacker text). Entities are never expanded beyond the five
XML ones and numeric references. Charts are read from the values cached in their XML; nothing is ever
evaluated, and links (TargetMode="External") are never followed.

Each table:
    {"origin": 'docx'|'pptx'|'hwpx'|'html'|'chart', "kind": 'table'|'chart', "locator": '표 3' ...,
     "page": slide number (pptx) or None, "caption": str, "heading": str, "header": [str] * n_cols,
     "rows": [[str] * n_cols] (data rows, at most MAX_ROWS), "n_rows": data rows before the cap,
     "n_cols": int, "truncated": bool}
"""
from __future__ import annotations

import html as htmllib
import re
import time
import zipfile
import zlib
from pathlib import Path

from askdb import extract

MAX_TABLES = 300  # per document
MAX_ROWS = 500  # data rows kept per table (n_rows still counts all)
MAX_COLS = 100
MAX_CELL = 500  # chars per cell
MAX_UNPACKED = 200_000_000  # XML bytes unpacked from one package
MAX_RELS = 2_000_000  # bytes of one .rels part
MAX_NEST = 50  # tables inside tables (deeper ones are read as plain cell text)
MAX_SPAN_ROWS = 100_000
MAX_POINTS = 1_000_000  # a chart point index above this is ignored
CHECK_EVERY = 4096  # tags between deadline checks

PARTIAL = "표 목록 일부만"
NOTE_SIZE = f"{PARTIAL}: 풀어 낸 크기 한도"
NOTE_TIME = f"{PARTIAL}: 시간 초과"
NOTE_COUNT = f"{PARTIAL}: 표 개수 한도"
SUFFIXES = {".docx", ".pptx", ".hwpx", ".xlsx"}
CAPTION_TEXT = re.compile(r"(?:표|Table)\s*[0-9]", re.I)
FIGURE_TEXT = re.compile(r"(?:그림|Figure|Fig\.)\s*[0-9]", re.I)
DTD = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.I)
SPACE = re.compile(r"\s+")


class _Stop(Exception):
    """A limit was reached: str() is the note; what was found so far is kept."""


# --- the tokenizer ------------------------------------------------------------------------------------

START, END, TEXT = 0, 1, 2


def _events(text: str, check=None):
    """(START, local_name, raw_tag) / (END, local_name, '') / (TEXT, raw_text, ''). Linear: every
    character is looked at a bounded number of times; a self-closing tag yields START then END."""
    pos, n, count = 0, len(text), 0
    find = text.find
    gt = -1  # the next '>' at or after pos (reused: many stray '<' before one '>' stay linear)
    while pos < n:
        i = find("<", pos)
        if i < 0:
            yield TEXT, text[pos:], ""
            return
        if i > pos:
            yield TEXT, text[pos:i], ""
        if text.startswith("<!--", i):
            j = find("-->", i + 4)
            pos = n if j < 0 else j + 3
            continue
        if text.startswith("<![CDATA[", i):
            j = find("]]>", i + 9)
            end = n if j < 0 else j
            yield TEXT, htmllib.escape(text[i + 9:end], quote=False), ""
            pos = end + 3
            continue
        if gt <= i:
            gt = find(">", i + 1)
            if gt < 0:
                return  # an unterminated tag: stop
        j = gt
        k = find("<", i + 1, j)
        if k >= 0:  # a stray '<': the text up to the next one
            yield TEXT, text[i:k], ""
            pos = k
            continue
        pos = j + 1
        tag = text[i + 1:j]
        if not tag or tag[0] in "?!":
            continue
        count += 1
        if check is not None and count % CHECK_EVERY == 0:
            check()
        if tag[0] == "/":
            yield END, tag[1:].strip().rsplit(":", 1)[-1], ""
            continue
        empty = tag.endswith("/")
        name = tag.split(None, 1)[0].rstrip("/").rsplit(":", 1)[-1]
        yield START, name, tag
        if empty:
            yield END, name, ""


_ATTRS: dict[str, re.Pattern] = {}


def _attr(tag: str, name: str) -> str | None:
    """The value of attribute `name` (any namespace prefix) of a raw tag, or None."""
    pattern = _ATTRS.get(name)
    if pattern is None:
        pattern = _ATTRS[name] = re.compile(rf"""(?<![\w.:-])(?:[\w.-]+:)?{re.escape(name)}\s*=\s*(?:"([^"]*)"|'([^']*)')""")
    m = pattern.search(tag)
    if m is None:
        return None
    return htmllib.unescape(m[1] if m[1] is not None else m[2])


def _int(value: str | None, default: int = 1) -> int:
    try:
        return int((value or "").strip())
    except ValueError:
        return default


def _clean(text: str) -> tuple[str, bool]:
    text = SPACE.sub(" ", text).strip()
    return (text[:MAX_CELL], True) if len(text) > MAX_CELL else (text, False)


class _Buf:
    """Text pieces, kept up to a little over MAX_CELL characters (the rest is only counted as cut)."""
    __slots__ = ("parts", "size", "cut")

    def __init__(self):
        self.parts, self.size, self.cut = [], 0, False

    def add(self, piece: str) -> None:
        if self.size > 4 * MAX_CELL:
            self.cut = True
            return
        self.parts.append(piece)
        self.size += len(piece)

    def text(self) -> str:
        return "".join(self.parts)


# --- one table ----------------------------------------------------------------------------------------

def _unique(names: list[str]) -> list[str]:
    out, seen = [], set()
    for i, name in enumerate(names):
        name = name or f"열 {i + 1}"
        if name in seen:
            k = 2
            while f"{name}_{k}" in seen:
                k += 1
            name = f"{name}_{k}"
        seen.add(name)
        out.append(name)
    return out


class _Table:
    """Rows already flattened (merged cells repeated) go in; the dict comes out of finish()."""

    def __init__(self):
        self.head: list[list[str]] = []
        self.rows: list[list[str]] = []
        self.n_rows, self.width, self.cut, self.any, self.data = 0, 0, False, False, False

    def add(self, row: list[str], explicit: bool = False) -> None:
        if len(row) > MAX_COLS:
            row, self.cut = row[:MAX_COLS], True
        cells = []
        for cell in row:
            text, cut = _clean(cell)
            self.cut |= cut
            cells.append(text)
        filled = any(cells)
        self.any |= filled
        if not self.data and (explicit or not self.head):
            self.head.append(cells)
            self.data = not explicit
            self.width = max(self.width, len(cells))
            return
        self.data = True
        if not filled:
            return  # an empty row is no data
        self.width = max(self.width, len(cells))
        self.n_rows += 1
        if len(self.rows) < MAX_ROWS:
            self.rows.append(cells)
        else:
            self.cut = True

    def finish(self, **meta) -> dict | None:
        n_cols = min(self.width, MAX_COLS)
        if n_cols < 2 or self.n_rows < 1 or not self.any:
            return None
        names = []
        for c in range(n_cols):
            parts: list[str] = []
            for row in self.head:
                if c < len(row) and row[c] and row[c] not in parts:
                    parts.append(row[c])
            names.append(_clean(" / ".join(parts))[0])
        rows = [(r + [""] * n_cols)[:n_cols] for r in self.rows]
        return {**meta, "header": _unique(names), "rows": rows, "n_rows": self.n_rows, "n_cols": n_cols,
                "truncated": self.cut}


def _meta(origin, kind, locator, page=None, caption="", heading="") -> dict:
    return {"origin": origin, "kind": kind, "locator": locator, "page": page,
            "caption": _clean(caption)[0], "heading": _clean(heading)[0]}


def _emit(out: list, table: _Table, meta: dict) -> None:
    got = table.finish(**meta)
    if got is None:
        return
    if len(out) >= MAX_TABLES:
        raise _Stop(NOTE_COUNT)
    out.append(got)


class _Spans:
    """Row/column spans written as one cell (hwpx): carries a cell down for its rowSpan."""

    def __init__(self):
        self.down: dict[int, tuple[int, str]] = {}

    def row(self, cells: list[tuple[str, int | None, int, int]]) -> list[str]:
        """cells: (text, column or None, colSpan, rowSpan)."""
        taken: dict[int, str] = {}
        for c, (left, text) in list(self.down.items()):
            taken[c] = text
            if left <= 1:
                del self.down[c]
            else:
                self.down[c] = (left - 1, text)
        cursor = 0
        for text, col, cs, rs in cells:
            if col is None:
                col = cursor
                while col in taken:
                    col += 1
            if col > MAX_COLS:
                continue
            cs = max(1, min(cs, MAX_COLS + 1 - col))
            rs = max(1, min(rs, MAX_SPAN_ROWS))
            for k in range(cs):
                taken[col + k] = text
                if rs > 1:
                    self.down[col + k] = (rs - 1, text)
            cursor = col + cs
        width = max(taken, default=-1) + 1
        return [taken.get(c, "") for c in range(min(width, MAX_COLS + 1))]


# --- the package ----------------------------------------------------------------------------------------

class _Package:
    def __init__(self, archive: zipfile.ZipFile, deadline: float | None, notes: list):
        self.archive, self.deadline, self.notes = archive, deadline, notes
        self.names = {info.filename: info for info in archive.infolist()}
        self.used = 0

    def check(self, *_) -> None:
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise _Stop(NOTE_TIME)

    def raw(self, name: str, limit: int | None = None) -> bytes | None:
        self.check()
        info = self.names.get(name)
        if info is None:
            return None
        left = MAX_UNPACKED - self.used
        if left <= 0:
            raise _Stop(NOTE_SIZE)
        cap = left if limit is None else min(left, limit)
        try:
            data = extract.zip_member(self.archive, info, cap)
        except extract.Unreadable as error:
            if str(error) == extract.LOCKED:
                raise
            self.notes.append(f"표를 읽지 못한 부분: {name} ({error})")
            return None
        except (zipfile.BadZipFile, OSError, ValueError, EOFError, RuntimeError, zlib.error):
            self.notes.append(f"표를 읽지 못한 부분: {name} (손상됨)")
            return None
        self.used += len(data)
        if len(data) > cap:
            if cap == left:
                raise _Stop(NOTE_SIZE)
            self.notes.append(f"표를 읽지 못한 부분: {name} (너무 큼)")
            return None
        return data

    def xml(self, name: str, limit: int | None = None) -> str | None:
        data = self.raw(name, limit)
        if data is None:
            return None
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16", "replace")
        else:
            text = data.decode("utf-8", "replace")
        if DTD.search(text):
            self.notes.append(f"표를 읽지 않은 부분: {name} (DTD/ENTITY 선언이 있는 XML)")
            return None
        return text

    def rels(self, part: str) -> dict[str, str]:
        """rId -> target (normalised, relative to the part's folder); external targets are left out."""
        folder, _, base = part.rpartition("/")
        text = self.xml(f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels", MAX_RELS)
        out: dict[str, str] = {}
        if not text:
            return out
        for kind, name, tag in _events(text, self.check):
            if kind != START or name != "Relationship":
                continue
            target, rid = _attr(tag, "Target"), _attr(tag, "Id")
            if not target or not rid or (_attr(tag, "TargetMode") or "").lower() == "external":
                continue
            parts = (target.lstrip("/") if target.startswith("/") else f"{folder}/{target}").split("/")
            norm: list[str] = []
            for p in parts:
                if p == "..":
                    if norm:
                        norm.pop()
                elif p not in ("", "."):
                    norm.append(p)
            out[rid] = "/".join(norm)
        return out


# --- charts ---------------------------------------------------------------------------------------------

EXCLUDED = {"dLbls", "dLbl", "trendline", "trendlineLbl", "errBars"}


def _chart(text: str, check) -> tuple[str, _Table]:
    """The chart's title and a table: header ['항목', *series], one row per category."""
    title = _Buf()
    series: list[dict] = []
    plot = in_title = excluded = tx = 0
    ser: dict | None = None
    sect: str | None = None
    idx: int | None = None
    buf: _Buf | None = None
    for kind, name, tag in _events(text, check):
        if kind == TEXT:
            if buf is not None:
                buf.add(htmllib.unescape(name))
            continue
        if kind == START:
            if name == "plotArea":
                plot += 1
            elif name == "title":
                in_title += 1
            elif name == "ser":
                ser = {"name": _Buf(), "cat": {}, "val": {}}
                if len(series) < MAX_COLS:
                    series.append(ser)
                sect, excluded, tx = None, 0, 0
            elif ser is not None and name in EXCLUDED:
                excluded += 1
            elif ser is not None and name == "tx" and not excluded:
                tx += 1
            elif ser is not None and name in ("cat", "xVal"):
                sect, idx = "cat", None
            elif ser is not None and name in ("val", "yVal"):
                sect, idx = "val", None
            elif name == "pt":
                got = _int(_attr(tag, "idx"), -1)
                idx = got if 0 <= got <= MAX_POINTS else None
            elif name in ("v", "t"):
                buf = _Buf()
            elif name == "p" and in_title and not plot and ser is None:
                title.add(" ")
            continue
        # END
        if name in ("v", "t") and buf is not None:
            value = buf.text()
            buf = None
            if ser is not None:
                if excluded:
                    pass
                elif tx:
                    ser["name"].add(value)
                elif sect and idx is not None:
                    ser[sect].setdefault(idx, value)  # several category levels: the first (innermost) wins
            elif in_title and not plot:
                title.add(value)
        elif name == "plotArea":
            plot = max(plot - 1, 0)
        elif name == "title":
            in_title = max(in_title - 1, 0)
        elif name == "ser":
            ser, sect = None, None
        elif ser is not None and name in EXCLUDED:
            excluded = max(excluded - 1, 0)
        elif ser is not None and name == "tx" and not excluded:
            tx = max(tx - 1, 0)
        elif ser is not None and name in ("cat", "xVal", "val", "yVal"):
            sect, idx = None, None
        elif name == "pt":
            idx = None
    table = _Table()
    if not series:
        return title.text(), table
    names = [SPACE.sub(" ", s["name"].text()).strip() or f"계열 {i + 1}" for i, s in enumerate(series)]
    table.add(["항목", *names], explicit=True)
    points = sorted(set().union(*(s["cat"].keys() | s["val"].keys() for s in series)))
    for point in points:
        label = next((s["cat"][point] for s in series if point in s["cat"]), str(point + 1))
        table.add([label, *(s["val"].get(point, "") for s in series)])
    return title.text(), table


def _charts(pkg: _Package, out: list, refs: list[tuple[str, int | None, str, str]]) -> None:
    """refs: (chart part, page, locator, heading)."""
    for part, page, locator, heading in refs:
        pkg.check()
        text = pkg.xml(part)
        if text is None:
            continue
        title, table = _chart(text, pkg.check)
        _emit(out, table, _meta("chart", "chart", locator, page, caption=SPACE.sub(" ", title).strip(), heading=heading))


# --- docx -----------------------------------------------------------------------------------------------

def _heading_style(style: str) -> bool:
    s = style.replace(" ", "").lower()
    return bool(re.fullmatch(r"(?:heading|제목)[1-9]", s))


def _caption_like(text: str, style: str) -> bool:
    if FIGURE_TEXT.match(text):
        return False  # a figure's caption
    s = style.replace(" ", "").lower()
    return "caption" in s or "캡션" in s or bool(CAPTION_TEXT.match(text))


def _fold(rows: list[str]) -> str:
    return " / ".join(r for r in rows if r)


class _Frame:
    """A table being read: the row's cells, the cell's paragraphs."""

    def __init__(self, nested: bool, heading: str = "", caption: str = ""):
        self.nested, self.heading, self.caption = nested, heading, caption
        self.table = _Table()
        self.fold: list[str] = []  # a nested table: its rows as text
        self.fold_size = 0
        self.cells: list = []
        self.cell: list[str] | None = None
        self.cut = False
        self.explicit = False
        self.before = 0
        self.span, self.merge = 1, ""
        self.col: int | None = None
        self.rowspan = 1
        self.prev: list[str] = []
        self.spans = _Spans()
        self.in_caption = 0
        self.caption_parts: list[str] = []

    def put_row(self, row: list[str]) -> None:
        if self.nested:
            line = " | ".join(c for c in row if c)
            if self.fold_size < 4 * MAX_CELL:
                self.fold.append(line)
                self.fold_size += len(line)
        else:
            self.table.add(row, self.explicit)

    def end_cell(self) -> str:
        text, cut = _clean(" / ".join(p for p in (self.cell or []) if p))
        self.table.cut |= cut or self.cut
        self.cell, self.cut = None, False
        return text


def _docx(pkg: _Package, out: list) -> None:
    text = pkg.xml("word/document.xml")
    if text is None:
        return
    frames: list[_Frame] = []
    paras: list[list] = []  # [Buf, style, outline]
    heading = ""
    numbered = 0
    pending, pending_after = "", None  # a caption-like paragraph; the table just before it
    after: dict | None = None  # the meta of the table that just ended (top level)
    charts: list[tuple[str, str]] = []
    in_t = fallback = 0
    deep = 0  # tables nested deeper than MAX_NEST

    def top_paragraph(text: str, style: str, outline: bool) -> None:
        nonlocal heading, pending, pending_after, after
        if not text:
            return
        if _heading_style(style) or outline:
            heading = text
        if _caption_like(text, style):
            if pending and pending_after is not None and not pending_after["caption"]:
                pending_after["caption"] = pending
            pending, pending_after = _clean(text)[0], after
        else:
            if pending and pending_after is not None and not pending_after["caption"]:
                pending_after["caption"] = pending
            pending, pending_after = "", None
        after = None

    for kind, name, tag in _events(text, pkg.check):
        if fallback:
            if kind == START and name == "Fallback":
                fallback += 1
            elif kind == END and name == "Fallback":
                fallback -= 1
            continue
        if kind == TEXT:
            if in_t and paras:
                paras[-1][0].add(htmllib.unescape(name))
            continue
        f = frames[-1] if frames else None
        if kind == START:
            if name == "Fallback":
                fallback = 1
            elif name == "t":
                in_t += 1
            elif name in ("tab", "br", "cr") and paras:
                paras[-1][0].add(" ")
            elif name == "p":
                paras.append([_Buf(), "", False])
            elif name == "pStyle" and paras:
                paras[-1][1] = _attr(tag, "val") or ""
            elif name == "outlineLvl" and paras:
                paras[-1][2] = _int(_attr(tag, "val"), 9) < 9
            elif name == "tbl":
                if len(frames) >= MAX_NEST:
                    deep += 1
                elif not frames:
                    numbered += 1
                    cap = pending
                    pending, pending_after, after = "", None, None
                    frames.append(_Frame(False, heading, cap))
                    frames[-1].number = numbered
                else:
                    frames.append(_Frame(True))
            elif f is None or deep:
                pass
            elif name == "tblCaption" and not f.caption:
                f.caption = _attr(tag, "val") or ""
            elif name == "tr":
                f.cells, f.explicit, f.before = [], False, 0
            elif name == "tblHeader":
                f.explicit = (_attr(tag, "val") or "true").lower() not in ("0", "false", "off")
            elif name == "gridBefore":
                f.before = max(0, min(_int(_attr(tag, "val"), 0), MAX_COLS))
            elif name == "tc":
                f.cell, f.span, f.merge = [], 1, ""
            elif name == "gridSpan":
                f.span = _int(_attr(tag, "val"), 1)
            elif name == "vMerge":
                f.merge = (_attr(tag, "val") or "continue").lower()
            if kind == START and name == "chart":
                rid = _attr(tag, "id")
                if rid:
                    charts.append((rid, heading))
            continue
        # END
        if name == "t":
            in_t = max(in_t - 1, 0)
        elif name == "p" and paras:
            buf, style, outline = paras.pop()
            value = SPACE.sub(" ", buf.text()).strip()
            if f is not None and f.cell is not None and not deep:
                if value:
                    f.cell.append(value)
                    f.cut |= buf.cut
            elif not frames:
                top_paragraph(value, style, outline)
            elif deep and frames[-1].cell is not None and value:
                frames[-1].cell.append(value)
        elif name == "tbl":
            if deep:
                deep -= 1
                continue
            if f is None:
                continue
            if f.cell is not None:  # cut off inside a cell
                f.cells.append((f.end_cell(), f.span, f.merge))
            frames.pop()
            if f.nested:
                parent = frames[-1]
                if parent.cell is not None:
                    parent.cell.append(_fold(f.fold))
            else:
                meta = _meta("docx", "table", f"표 {f.number}", None, f.caption, f.heading)
                before = len(out)
                _emit(out, f.table, meta)
                after = out[-1] if len(out) > before else None
                pkg.check()
        elif f is None or deep:
            pass
        elif name == "tc" and f.cell is not None:
            f.cells.append((f.end_cell(), f.span, f.merge))
        elif name == "tr":
            row = [""] * f.before
            for value, span, merge in f.cells:
                c = len(row)
                for k in range(max(1, min(span, MAX_COLS + 1))):
                    if merge == "continue":
                        row.append(f.prev[c + k] if c + k < len(f.prev) else "")
                    else:
                        row.append(value)
                if len(row) > MAX_COLS:
                    break
            f.prev = row
            f.cells = []
            f.put_row(row)
    if pending and pending_after is not None and not pending_after["caption"]:
        pending_after["caption"] = pending
    if charts:
        rels = pkg.rels("word/document.xml")
        refs = [(rels[rid], None, f"차트 {n}", h) for n, (rid, h) in enumerate((c for c in charts if c[0] in rels), 1)]
        _charts(pkg, out, refs)


# --- pptx -----------------------------------------------------------------------------------------------

def _slides(pkg: _Package) -> list[tuple[int, str]]:
    """(slide number, part) in presentation order; by file name when presentation.xml says nothing."""
    order: list[str] = []
    text = pkg.xml("ppt/presentation.xml")
    if text:
        rels = pkg.rels("ppt/presentation.xml")
        for kind, name, tag in _events(text, pkg.check):
            if kind == START and name == "sldId":
                part = rels.get(_attr(tag, "id") or "")
                if part and part in pkg.names and part not in order:
                    order.append(part)
    if not order:
        found = [(int(m[1]), n) for n in pkg.names if (m := re.fullmatch(r"ppt/slides/slide(\d{1,6})\.xml", n))]
        order = [n for _, n in sorted(found)]
    return list(enumerate(order, 1))


def _pptx(pkg: _Package, out: list) -> None:
    for number, part in _slides(pkg):
        text = pkg.xml(part)
        if text is None:
            continue
        title = ""
        shapes: list[list] = []  # [is title, Buf]
        tables: list[tuple[_Table, int]] = []
        charts: list[str] = []
        table: _Table | None = None
        row: list[str] = []
        cell: list[str] | None = None
        para: _Buf | None = None
        hmerge = vmerge = False
        prev: list[str] = []
        in_t = 0
        for kind, name, tag in _events(text, pkg.check):
            if kind == TEXT:
                if in_t:
                    if para is not None:
                        para.add(htmllib.unescape(name))
                    elif shapes:
                        shapes[-1][1].add(htmllib.unescape(name))
                continue
            if kind == START:
                if name == "sp":
                    shapes.append([False, _Buf()])
                elif name == "ph" and shapes:
                    shapes[-1][0] = (_attr(tag, "type") or "") in ("title", "ctrTitle")
                elif name == "t":
                    in_t += 1
                elif name == "br":
                    (para or (shapes[-1][1] if shapes else _Buf())).add(" ")
                elif name == "p" and shapes and table is None:
                    shapes[-1][1].add(" ")
                elif name == "tbl":
                    table, prev = _Table(), []
                elif table is None:
                    if name == "chart":
                        rid = _attr(tag, "id")
                        if rid:
                            charts.append(rid)
                elif name == "tr":
                    row = []
                elif name == "tc":
                    cell = []
                    hmerge = (_attr(tag, "hMerge") or "") in ("1", "true")
                    vmerge = (_attr(tag, "vMerge") or "") in ("1", "true")
                elif name == "p" and cell is not None:
                    para = _Buf()
                continue
            if name == "t":
                in_t = max(in_t - 1, 0)
            elif name == "sp" and shapes:
                is_title, buf = shapes.pop()
                if is_title and not title:
                    title = SPACE.sub(" ", buf.text()).strip()
            elif table is None:
                continue
            elif name == "p" and para is not None and cell is not None:
                value = SPACE.sub(" ", para.text()).strip()
                table.cut |= para.cut
                if value:
                    cell.append(value)
                para = None
            elif name == "tc" and cell is not None:
                value = " / ".join(cell)
                c = len(row)
                if hmerge and row:
                    value = row[-1]
                elif vmerge:
                    value = prev[c] if c < len(prev) else ""
                if c <= MAX_COLS:
                    row.append(value)
                cell = None
            elif name == "tr":
                prev = row
                table.add(row)
            elif name == "tbl":
                tables.append((table, len(tables) + 1))
                table = None
        for t, k in tables:
            _emit(out, t, _meta("pptx", "table", f"슬라이드 {number} · 표 {k}", number, heading=title))
        if charts:
            rels = pkg.rels(part)
            refs = [(rels[rid], number, f"슬라이드 {number} · 차트 {k}", title)
                    for k, rid in enumerate((r for r in charts if r in rels), 1)]
            _charts(pkg, out, refs)
        pkg.check()


# --- xlsx (charts only: the sheets themselves are loaded elsewhere) -------------------------------------

def _xlsx(pkg: _Package, out: list) -> None:
    book = pkg.xml("xl/workbook.xml")
    if not book:
        return
    book_rels = pkg.rels("xl/workbook.xml")
    sheets = [(_attr(tag, "name") or "", _attr(tag, "id") or "")
              for kind, name, tag in _events(book, pkg.check) if kind == START and name == "sheet"]
    for sheet, rid in sheets:
        part = book_rels.get(rid)
        if not part:
            continue
        refs = []
        for drawing in dict.fromkeys(pkg.rels(part).values()):
            if "/drawings/" not in drawing or not drawing.endswith(".xml"):
                continue
            text = pkg.xml(drawing)
            if not text:
                continue
            rels = pkg.rels(drawing)
            for kind, name, tag in _events(text, pkg.check):
                if kind == START and name == "chart" and (target := rels.get(_attr(tag, "id") or "")):
                    refs.append(target)
        _charts(pkg, out, [(t, None, f"{sheet} · 차트 {k}", sheet) for k, t in enumerate(refs, 1)])


# --- hwpx -----------------------------------------------------------------------------------------------

def _hwpx_headings(pkg: _Package) -> set[str]:
    """Ids of paragraph styles named like an outline level (개요 1, Outline 1, 제목, Heading)."""
    text = pkg.xml("Contents/header.xml")
    ids: set[str] = set()
    if not text:
        return ids
    for kind, name, tag in _events(text, pkg.check):
        if kind == START and name == "style":
            label = f"{_attr(tag, 'name') or ''} {_attr(tag, 'engName') or ''}".replace(" ", "").lower()
            if re.search(r"개요\d|outline\d|제목\d|heading\d", label):
                ids.add(_attr(tag, "id") or "")
    return ids


def _hwpx(pkg: _Package, out: list) -> None:
    sections = sorted((int(m[1]), n) for n in pkg.names
                      if (m := re.fullmatch(r"Contents/section(\d{1,6})\.xml", n)))
    styles = _hwpx_headings(pkg) if sections else set()
    numbered = 0
    heading = ""
    for _, part in sections:
        text = pkg.xml(part)
        if text is None:
            continue
        frames: list[_Frame] = []
        paras: list[list] = []  # [Buf, style id]
        in_t = deep = 0
        for kind, name, tag in _events(text, pkg.check):
            if kind == TEXT:
                if in_t and paras:
                    paras[-1][0].add(htmllib.unescape(name))
                continue
            f = frames[-1] if frames else None
            if kind == START:
                if name == "t":
                    in_t += 1
                elif name in ("tab", "lineBreak", "fwSpace", "nbSpace") and paras:
                    paras[-1][0].add(" ")
                elif name == "p":
                    paras.append([_Buf(), _attr(tag, "styleIDRef") or ""])
                elif name == "tbl":
                    if len(frames) >= MAX_NEST:
                        deep += 1
                    elif not frames:
                        numbered += 1
                        frames.append(_Frame(False, heading))
                        frames[-1].number = numbered
                    else:
                        frames.append(_Frame(True))
                elif f is None or deep:
                    pass
                elif name == "caption" and f.cell is None:
                    f.in_caption += 1
                elif name == "tr":
                    f.cells = []
                elif name == "tc":
                    f.cell, f.col, f.span, f.rowspan = [], None, 1, 1
                elif name == "cellAddr" and f.cell is not None:
                    col = _int(_attr(tag, "colAddr"), -1)
                    f.col = col if col >= 0 else None
                elif name == "cellSpan" and f.cell is not None:
                    f.span, f.rowspan = _int(_attr(tag, "colSpan"), 1), _int(_attr(tag, "rowSpan"), 1)
                continue
            if name == "t":
                in_t = max(in_t - 1, 0)
            elif name == "p" and paras:
                buf, style = paras.pop()
                value = SPACE.sub(" ", buf.text()).strip()
                if not value:
                    continue
                target = frames[-1] if frames else None
                if target is None:
                    if style in styles:
                        heading = value
                elif target.cell is not None:
                    target.cell.append(value)
                    target.cut |= buf.cut
                elif target.in_caption:
                    target.caption_parts.append(value)
            elif name == "tbl":
                if deep:
                    deep -= 1
                    continue
                if f is None:
                    continue
                if f.cell is not None:
                    f.cells.append((f.end_cell(), f.col, f.span, f.rowspan))
                if f.cells:
                    f.put_row(f.spans.row(f.cells))
                frames.pop()
                if f.nested:
                    if frames[-1].cell is not None:
                        frames[-1].cell.append(_fold(f.fold))
                else:
                    caption = " ".join(f.caption_parts)
                    _emit(out, f.table, _meta("hwpx", "table", f"표 {f.number}", None, caption, f.heading))
                    pkg.check()
            elif f is None or deep:
                pass
            elif name == "caption" and f.in_caption:
                f.in_caption -= 1
            elif name == "tc" and f.cell is not None:
                f.cells.append((f.end_cell(), f.col, f.span, f.rowspan))
            elif name == "tr":
                f.put_row(f.spans.row(f.cells))
                f.cells = []
        pkg.check()


# --- entry points ---------------------------------------------------------------------------------------

READERS = {".docx": _docx, ".pptx": _pptx, ".hwpx": _hwpx, ".xlsx": _xlsx}


def tables_of(path: Path, deadline: float | None = None, notes: list | None = None) -> list[dict]:
    """The tables of a .docx, .pptx or .hwpx file and the charts of a .docx, .pptx or .xlsx file (the cells
    of an .xlsx are loaded elsewhere and never read here). Other suffixes give [].

    Never raises for a bad or odd file: the short Korean reason goes to `notes` and what was found so far
    is returned (a file that is no zip at all gives [] and a note). Raises extract.Unreadable only for an
    encrypted or locked package (DRM, a password, an encrypted zip member), like the other readers.
    `deadline` is a time.monotonic() value."""
    notes = notes if notes is not None else []
    suffix = path.suffix.lower()
    reader = READERS.get(suffix)
    if reader is None:
        return []
    try:
        if extract.locked(path, suffix) == extract.ENCRYPTED:
            raise extract.Unreadable(extract.ENCRYPTED)
        archive = extract.open_zip(path)
    except extract.Unreadable as error:
        if str(error) == extract.ENCRYPTED:
            raise
        notes.append(f"표 목록 없음: {error}")
        return []
    except (zipfile.BadZipFile, OSError, ValueError, EOFError, RuntimeError):
        notes.append("표 목록 없음: 압축(zip) 형식이 아니거나 손상된 파일")
        return []
    out: list[dict] = []
    with archive:
        pkg = _Package(archive, deadline, notes)
        try:
            pkg.check()
            reader(pkg, out)
        except _Stop as stop:
            notes.append(str(stop))
        except RecursionError:
            notes.append(f"{PARTIAL}: 구조가 너무 깊음")
    return out


def _html_text(cell, limit: int = 4 * MAX_CELL) -> tuple[str, bool]:
    """A cell's words: paragraphs and nested rows joined with ' / ', nested cells with ' | '."""
    from askdb import htmlpdf

    out: list[str] = []
    size, pending = 0, ""
    stack: list = [cell]
    while stack:
        n = stack.pop()
        if isinstance(n, tuple):  # a separator: kept only between words, ' / ' wins over ' | '
            if out:
                pending = "/" if "/" in (n[0], pending) else "|"
            continue
        if isinstance(n, str):
            if not n.strip():
                if out:
                    out.append(" ")
                continue
            if pending:
                out.append(f" {pending} ")
                pending = ""
            out.append(n)
            size += len(n)
            if size > limit:
                return SPACE.sub(" ", "".join(out)).strip(), True
            continue
        if n.tag in ("script", "style"):
            continue
        if n.tag == "br":
            stack.append(("/",))
            continue
        sep = "/" if n.tag in HTML_BLOCKS else ("|" if n.tag in ("td", "th") else "")
        if n is not cell and sep:
            stack.append((sep,))
        stack.extend(reversed([k.replace("\xa0", " ") if isinstance(k, str) else k for k in n.kids
                               if isinstance(k, (str, htmlpdf.N))]))
        if n is not cell and sep:
            stack.append((sep,))
    return SPACE.sub(" ", "".join(out)).strip(), False


HTML_BLOCKS = {"p", "div", "li", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "pre", "caption",
               "blockquote", "section", "article"}


def html_tables(html: str, notes: list | None = None) -> list[dict]:
    """Every outer <table> of a page; a nested table folds into its cell's text. A first row of all <th>
    (or the rows of a <thead>) is the header, else the first row. Caption: <caption>, or the <figcaption>
    of the enclosing <figure>. Heading: the last h1-h6 before the table."""
    from askdb import htmlpdf

    notes = notes if notes is not None else []
    try:
        tree = htmlpdf.parse_tree(html)
    except htmlpdf.Capped as error:
        notes.append(f"표 목록 없음: {error}")
        return []
    out: list[dict] = []
    heading = ""
    numbered = 0
    stack = [tree.root]
    try:
        while stack:
            n = stack.pop()
            if n.tag in htmlpdf.HEADING_SIZE:
                text = SPACE.sub(" ", htmlpdf.text_of(n)[0]).strip()
                heading = text or heading
                continue
            if n.tag == "table":
                numbered += 1
                _html_table(n, numbered, heading, out)
                continue
            stack.extend(k for k in reversed(n.kids) if isinstance(k, htmlpdf.N))
    except _Stop as stop:
        notes.append(str(stop))
    return out


def _html_rows(table) -> list[tuple[object, bool]]:
    """(tr, in thead) of the table itself (not of a nested one)."""
    from askdb import htmlpdf

    rows = []
    for k in table.kids:
        if not isinstance(k, htmlpdf.N):
            continue
        if k.tag == "tr":
            rows.append((k, False))
        elif k.tag in ("thead", "tbody", "tfoot"):
            rows.extend((r, k.tag == "thead") for r in k.kids if isinstance(r, htmlpdf.N) and r.tag == "tr")
    return rows


def _html_table(node, number: int, heading: str, out: list) -> None:
    from askdb import htmlpdf

    rows = [(tr, head) for tr, head in _html_rows(node)
            if any(isinstance(c, htmlpdf.N) and c.tag in ("td", "th") for c in tr.kids)]
    keep = rows[:MAX_ROWS + 50]
    cut = False
    proxy = htmlpdf.N("table", {}, None)
    for tr, _ in keep:
        ptr = htmlpdf.N("tr", {}, proxy)
        proxy.kids.append(ptr)
        for cell in (c for c in tr.kids if isinstance(c, htmlpdf.N) and c.tag in ("td", "th")):
            text, over = _html_text(cell)
            cut |= over
            attrs = {a: cell.attrs[a] for a in ("colspan", "rowspan") if a in cell.attrs}
            pc = htmlpdf.N(cell.tag, attrs, ptr)
            pc.kids.append(text)
            ptr.kids.append(pc)
    grid = htmlpdf._expand(proxy)
    table = _Table()
    table.cut = cut
    heads = [head for _, head in keep]
    explicit_count = 0
    if heads and heads[0]:
        explicit_count = next((i for i, h in enumerate(heads) if not h), len(heads))
    elif grid and all(th for _, th in grid[0]):
        explicit_count = 1
    for i, row in enumerate(grid):
        table.add([text for text, _ in row], explicit=i < explicit_count)
    extra = len(rows) - len(keep)
    if extra > 0:
        table.n_rows += extra
        table.cut = True
    caption = ""
    cap = next((k for k in node.kids if isinstance(k, htmlpdf.N) and k.tag == "caption"), None)
    if cap is not None:
        caption = htmlpdf.text_of(cap)[0]
    else:
        up, steps = node.parent, 0
        while up is not None and steps < 50 and up.tag != "figure":
            up, steps = up.parent, steps + 1
        if up is not None and up.tag == "figure":
            fig = next((k for k in up.kids if isinstance(k, htmlpdf.N) and k.tag == "figcaption"), None)
            if fig is not None:
                caption = htmlpdf.text_of(fig)[0]
    _emit(out, table, _meta("html", "table", f"표 {number}", None, caption, heading))
