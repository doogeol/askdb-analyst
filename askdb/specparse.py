"""The structure of a long technical PDF (docs/design-spec-docs.md §2–§4.1, piece 1), with pypdf only.

`parse_pdf` reads every page once with a text visitor: each piece of text comes with its matrix,
font and size. From those: lines with positions; headers, footers and watermarks taken out; the
contents page; sections from the bookmarks, else the contents page, else numbered larger or bold
headings; numbered procedures kept whole; tables from the positions of their cells (kept as text
below a confidence floor: a wrong table is worse than none); table and figure captions.

None means "no structure found": the caller reads the file the way it always has (principle 1).
Line numbers are 1-based and count the lines of `Parsed.lines`, `## N쪽` marks included, exactly as
they are stored.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import extract

PARSER = 1  # bump when what a file becomes changes: the parse cache is keyed by it
MIN_PAGES = 10  # without bookmarks a shorter file is not tried
MIN_SECTIONS = 20  # without bookmarks fewer found headings mean "no structure"
BAND = 0.08  # top and bottom of a page where headers and footers live
REPEATED, WATERMARKED = 0.4, 0.6  # share of pages a header / a same-place text is on
COLUMN_SLACK = 6.0  # points between x starts of one column
MIN_CONFIDENCE = 0.7
MAX_HEADING = 120
PAGE_MARK = re.compile(r"^## (\d+)쪽$")
NUMBER = r"(\d+(?:\.\d+){0,5}|Appendix [A-Z](?:\.\d+){0,4})"
HEADING = re.compile(rf"^{NUMBER}(\.?)\s+(\S.*)$")
TITLE_NUMBER = re.compile(rf"^{NUMBER}\.?\s+(.*)$")
TOC_LINE = re.compile(r"^(.*?\S)\s*(?:\.\s*){3,}\s*([0-9ivxlcdmA-Z][\w.-]*)$")
STEP = re.compile(r"^(?:Step\s+(\d{1,2})\b[:.)]?|(\d{1,2})[.)]|([a-z])\)|([①-⑳]))\s*\S")
TABLE_CAPTION = re.compile(r"^Table\s+([A-Z]?\d+(?:[-.]\d+)*)[:.]?\s+(.+)$")
FIGURE_CAPTION = re.compile(r"^(?:Figure|Fig\.|그림)\s+([A-Z]?\d+(?:[-.]\d+)*)[:.]?\s+(.+)$")
BREAKS = re.compile(r"[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")  # line breaks to `splitlines`
GLOSSARY = re.compile(r"(?i)acronym|abbreviation|glossary|용어")


@dataclass
class Section:
    id: int
    number: str
    title: str
    level: int
    parent: int | None
    page_from: int
    page_to: int
    line_from: int
    line_to: int  # the last line of the section with its subsections
    origin: str  # outline | toc | heuristic


@dataclass
class Block:
    kind: str  # steps | table | figure
    section: int | None
    line_from: int
    line_to: int
    page: int
    marks: list[int] = field(default_factory=list)  # steps: the line each step starts on


@dataclass
class Table:
    label: str
    caption: str
    section: int | None
    page_from: int
    page_to: int
    columns: list[str]
    rows: list[dict]  # {"cells": [...], "page": n, "line": n, "last": n}
    method: str
    confidence: float
    line_from: int
    line_to: int


@dataclass
class Figure:
    label: str
    caption: str
    section: int | None
    page: int
    bbox: list[float]
    labels: str
    form: str | None
    image_sha: str | None
    line_from: int
    line_to: int


@dataclass
class Parsed:
    lines: list[str]
    pages: list[tuple[int, str, int]]  # (physical page, printed label, line of its `## N쪽` mark)
    sections: list[Section]
    blocks: list[Block]
    tables: list[Table]
    figures: list[Figure]
    abbr: list[tuple[str, str]]
    notes: list[str]
    origin: str = ""

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> Parsed:
        return cls(lines=data["lines"], pages=[tuple(p) for p in data["pages"]],
                   sections=[Section(**s) for s in data["sections"]],
                   blocks=[Block(**b) for b in data["blocks"]],
                   tables=[Table(**t) for t in data["tables"]],
                   figures=[Figure(**f) for f in data["figures"]],
                   abbr=[tuple(a) for a in data["abbr"]], notes=data["notes"], origin=data.get("origin", ""))


@dataclass
class Line:
    page: int
    y: float
    spans: list[list]  # [x, text, size, bold]
    no: int = 0  # line number in the stored text

    @property
    def text(self) -> str:
        return " ".join(s[1] for s in self.spans)

    @property
    def x(self) -> float:
        return self.spans[0][0]

    @property
    def size(self) -> float:
        return max(s[2] for s in self.spans)

    @property
    def bold(self) -> bool:
        return all(s[3] for s in self.spans)


# --- reading -------------------------------------------------------------------------------------

def _page_lines(page, number: int, check) -> tuple[list[Line], str, float]:
    """(lines top to bottom without rotated text, the plain text pypdf makes, page height)."""
    pieces: list[tuple[float, float, str, float, bool]] = []

    def visit(text, cm, tm, font, size):
        if not text or not text.strip():
            return
        a = tm[0] * cm[0] + tm[1] * cm[2]
        b = tm[0] * cm[1] + tm[1] * cm[3]
        c = tm[2] * cm[0] + tm[3] * cm[2]
        d = tm[2] * cm[1] + tm[3] * cm[3]
        if a <= 0 or abs(b) > 0.1 * abs(a) or abs(c) > 0.1 * abs(d):
            return  # rotated or mirrored: a watermark or a margin note
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        scaled = float(size or 0) * (a * a + b * b) ** 0.5 or 10.0
        name = str((font or {}).get("/BaseFont", "")) if hasattr(font, "get") else ""
        bold = "bold" in name.lower() or "black" in name.lower() or "heavy" in name.lower()
        text = BREAKS.sub(" ", text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace"))
        for k, part in enumerate(text.replace("\0", "").split("\n")):
            if part.strip():
                pieces.append((x, y - k * scaled * 1.2, part.strip(), scaled, bold))

    plain = page.extract_text(visitor_text=visit, visitor_operand_before=check) or ""
    try:
        height = float(page.mediabox.height)
    except Exception:
        height = 792.0
    pieces.sort(key=lambda p: (-p[1], p[0]))
    rows: list[list] = []
    for piece in pieces:
        if rows and abs(rows[-1][0] - piece[1]) <= max(2.0, 0.3 * piece[3]):
            rows[-1][1].append(piece)
        else:
            rows.append([piece[1], [piece]])
    lines = []
    for y, row in rows:
        row.sort(key=lambda p: p[0])
        spans: list[list] = []
        for x, _, text, size, bold in row:
            if spans:
                last = spans[-1]
                end = last[0] + last[4] * 0.5 * last[2]
                if x - end < last[2] * 1.0:
                    last[1] = f"{last[1]} {text}"
                    last[4] += len(text) + 1
                    last[3] = last[3] and bold
                    continue
            spans.append([x, text, size, bold, len(text)])
        lines.append(Line(number, y, [s[:4] for s in spans]))
    return lines, plain, height


def _outline(reader) -> list[tuple[str, int, int]]:
    """(title, 0-based page, depth) of every bookmark, in order."""
    found: list[tuple[str, int, int]] = []

    def walk(items, depth: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, depth + 1)
                continue
            try:
                page = reader.get_destination_page_number(item)
            except Exception:
                continue
            title = " ".join(str(getattr(item, "title", "") or "").split())
            if title and page is not None and page >= 0:
                found.append((title, page, depth))
            if len(found) > 20000:
                return

    try:
        walk(reader.outline, 0)
    except Exception:
        return []
    return found


def _labels(reader, total: int) -> list[str]:
    try:
        labels = list(reader.page_labels)
        if len(labels) >= total:
            return [str(x) for x in labels[:total]]
    except Exception:
        pass
    return [str(n) for n in range(1, total + 1)]


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


# --- the parse -----------------------------------------------------------------------------------

def parse_pdf(path: Path, check, step=None) -> Parsed | None:
    """The structure of a PDF, or None when none is found. Raises Unreadable like `extract` does
    (a locked file, the deadline of `check`)."""
    with extract.pdf_reader(path) as reader:
        total = len(reader.pages)
        if not total:
            return None
        outline = _outline(reader)
        if not outline and total < MIN_PAGES:
            return None
        labels = _labels(reader, total)
        pages: list[list[Line]] = []
        heights: list[float] = []
        failed = empty = letters = unmapped = 0
        read = min(total, extract.MAX_PAGES)
        for index in range(read):
            check()
            if step:
                step(f"구조 분석 {index + 1}/{total}쪽")
            try:
                lines, plain, height = _page_lines(reader.pages[index], index + 1, check)
            except extract.Unreadable:
                raise
            except Exception:
                failed += 1
                lines, plain, height = [], "", 792.0
            solid = len("".join(plain.split()))
            empty += solid < 10
            letters += solid
            unmapped += len(extract.UNMAPPED.findall(plain))
            pages.append(lines)
            heights.append(height)
    if empty + failed == read or unmapped > letters * 0.3 or letters > extract.MAX_CHARS:
        return None  # the plain reader says why, or cuts as it always has
    notes = []
    if empty:
        notes.append(f"{read}쪽 중 {empty}쪽은 글자가 없습니다(이미지)")
    if failed:
        notes.append(f"{read}쪽 중 {failed}쪽은 읽지 못했습니다")
    if total > extract.MAX_PAGES:
        notes.append(f"{extract.MAX_PAGES}쪽까지만 읽었습니다")
    return structure(pages, heights, outline, labels, notes)


def structure(pages: list[list[Line]], heights: list[float], outline, labels: list[str], notes=None,
              paged: bool = True) -> Parsed | None:
    """Per-page lines -> Parsed (headers out, contents page, sections, figures, tables, steps).
    The part of `parse_pdf` after the reading, shared with the converted-HTML reader (htmlpdf).
    `outline` is [(title, 0-based page, depth)]; `paged=False` is a document without pages (flow
    HTML): no `## N쪽` marks, every line is page 0. None when no sections are found."""
    notes = list(notes or [])
    _clean(pages, heights)
    toc_pages = {i for i, lines in enumerate(pages) if _is_toc(lines)}
    text, flat, page_marks = _number(pages, labels, toc_pages, paged)
    body = [line for line in flat if line.page - 1 not in toc_pages]
    sections, origin = _sections(outline, pages, labels, toc_pages, body)
    if not sections:
        return None
    sections = _finish_sections(sections, flat, len(text))
    for section in sections:
        section.origin = origin
    heads = {s.line_from for s in sections}
    owner = _owner(sections, len(text))
    taken: set[int] = set(heads)
    figures = _figures(body, heads, owner, taken, paged)
    tables = _tables(body, heads, owner, taken, sections)
    blocks = _steps(body, heads, owner, taken, sections)
    blocks += [Block("table", t.section, t.line_from, t.line_to, t.page_from) for t in tables]
    blocks += [Block("figure", f.section, f.line_from, f.line_to, f.page) for f in figures]
    blocks.sort(key=lambda b: b.line_from)
    abbr = _abbr(body, sections)
    return Parsed(text, page_marks, sections, blocks, tables, figures, abbr, notes, origin)


def _clean(pages: list[list[Line]], heights: list[float]) -> None:
    """Take out lines repeated in the top or bottom band of many pages (numbers ignored), and text
    at one place on most pages."""
    n = len(pages)
    if n < 3:
        return
    bands, places = Counter(), Counter()

    def band_key(line: Line, height: float) -> str | None:
        if line.y > height * (1 - BAND) or line.y < height * BAND:
            return re.sub(r"\d+", "#", _norm(line.text))
        return None

    for lines, height in zip(pages, heights):
        bands.update({k for k in (band_key(line, height) for line in lines) if k})
        places.update({(_norm(line.text), round(line.x), round(line.y)) for line in lines})
    for i, (lines, height) in enumerate(zip(pages, heights)):
        pages[i] = [line for line in lines
                    if bands.get(band_key(line, height) or "", 0) < REPEATED * n
                    and places[(_norm(line.text), round(line.x), round(line.y))] < WATERMARKED * n]


def _is_toc(lines: list[Line]) -> bool:
    hits = sum(bool(TOC_LINE.match(line.text)) for line in lines)
    return hits >= 3 and hits * 2 >= len(lines)


def _number(pages, labels, toc_pages, paged=True) -> tuple[list[str], list[Line], list[tuple[int, str, int]]]:
    text: list[str] = []
    flat: list[Line] = []
    marks = []
    for index, lines in enumerate(pages):
        if not lines:
            continue
        if paged:
            text.append(f"## {index + 1}쪽")
            marks.append((index + 1, labels[index], len(text)))
        if index in toc_pages:  # its lines are what the sections already are
            text.append("(목차)")
            continue
        for line in lines:
            text.append(line.text)
            line.no = len(text)
            flat.append(line)
    return text, flat, marks


def _split_number(title: str) -> tuple[str, str]:
    found = TITLE_NUMBER.match(title)
    return (found[1], found[2].strip()) if found else ("", title)


def _level(number: str) -> int:
    return number.count(".") + 1 if number else 1


def _locate(entries, pages, labels) -> list[list]:
    """[number, title, level, line no] of (number, title, level, 0-based page) entries: the line of
    that page that starts with the title, else the first line of the page."""
    found, after = [], 0
    for number, title, level, page in entries:
        if not 0 <= page < len(pages) or not pages[page]:
            continue
        lines = [line for line in pages[page] if line.no > after] or pages[page]
        whole, short = _norm(f"{number} {title}".strip()), _norm(title)
        line = next((ln for ln in lines if (t := _norm(ln.text)) and (
            t.startswith(whole) or t.startswith(short) or whole.startswith(t) and len(t) > 3)), lines[0])
        after = line.no
        found.append([number, title, level, line.no])
    return found


def _sections(outline, pages, labels, toc_pages, body) -> tuple[list[list], str]:
    if outline:
        entries = []
        for title, page, depth in outline:
            number, rest = _split_number(title)
            entries.append((number, rest, depth + 1, page))
        return _locate(entries, pages, labels), "outline"
    physical = {}
    for i, label in enumerate(labels):
        if i not in toc_pages:
            physical.setdefault(label, i)
    entries = []
    for i in sorted(toc_pages):
        for line in pages[i]:
            found = TOC_LINE.match(line.text)
            if not found:
                continue
            number, title = _split_number(found[1])
            page = physical.get(found[2])
            if page is None and found[2].isdigit() and int(found[2]) <= len(pages):
                page = int(found[2]) - 1
            if page is not None:
                entries.append((number, title, _level(number), page))
    if len(entries) >= MIN_SECTIONS:
        return _locate(entries, pages, labels), "toc"
    found = _heuristic(body)
    return (found, "heuristic") if len(found) >= MIN_SECTIONS else ([], "")


def _key(number: str) -> tuple:
    if number.startswith("Appendix"):
        letter, _, rest = number[9:].partition(".")
        return (1000 + ord(letter) - 64, *(int(p) for p in rest.split(".") if p))
    return tuple(int(p) for p in number.split("."))


def _follows(last: tuple, key: tuple) -> bool:
    if not last:
        return len(key) == 1
    if key[0] >= 1000 and len(key) == 1:  # Appendix A after the chapters, B after A
        return key[0] == 1001 or key[0] == last[0] + 1
    k = len(key)
    if k > len(last) + 1 or key[:k - 1] != last[:k - 1]:
        return False
    return key[k - 1] == (last[k - 1] + 1 if k <= len(last) else 1)


def _heuristic(body: list[Line]) -> list[list]:
    sizes = Counter()
    for line in body:
        sizes[round(line.size * 2) / 2] += len(line.text)
    common = sizes.most_common(1)[0][0] if sizes else 10.0
    found, last = [], ()
    for line in body:
        text = line.text
        match = HEADING.match(text)
        if not match or len(text) > MAX_HEADING:
            continue
        larger = line.size > common + 0.5
        if not (larger or line.bold) or (match[2] and not larger):
            continue
        if not re.match(r"[A-Z가-힣]", match[3]):
            continue
        key = _key(match[1])
        if not _follows(last, key):
            continue
        last = key
        found.append([match[1], match[3].strip(), len(key) if key[0] < 1000 else len(key), line.no])
    return found


def _finish_sections(found: list[list], flat: list[Line], count: int) -> list[Section]:
    found = sorted(found, key=lambda f: f[3])
    page_of = {}
    page = 1
    for line in flat:
        page_of[line.no] = line.page
    marks = sorted(page_of)

    def page_at(no: int) -> int:
        nonlocal page
        best = None
        lo, hi = 0, len(marks) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if marks[mid] <= no:
                best, lo = marks[mid], mid + 1
            else:
                hi = mid - 1
        return page_of[best] if best is not None else (page_of[marks[0]] if marks else 1)

    sections: list[Section] = []
    stack: list[Section] = []
    for i, (number, title, level, line_no) in enumerate(found):
        while stack and stack[-1].level >= level:
            stack.pop()
        section = Section(i + 1, number, title, level, stack[-1].id if stack else None,
                          page_at(line_no), page_at(line_no), line_no, count, "")
        sections.append(section)
        stack.append(section)
    for i, section in enumerate(sections):
        end = count
        for later in sections[i + 1:]:
            if later.level <= section.level:
                end = later.line_from - 1
                break
        section.line_to = max(end, section.line_from)
        section.page_to = page_at(section.line_to)
    return sections


def _owner(sections: list[Section], count: int):
    """line number -> id of the deepest section it is in (None before the first)."""
    starts = [s.line_from for s in sections]
    ids = [s.id for s in sections]

    def owner(no: int) -> int | None:
        at = bisect_right(starts, no) - 1
        return ids[at] if at >= 0 else None

    return owner


def _segments(body: list[Line], heads: set[int]) -> list[list[Line]]:
    """The body cut at every heading line (the heading itself left out)."""
    out, current = [], []
    for line in body:
        if line.no in heads:
            if current:
                out.append(current)
            current = []
        else:
            current.append(line)
    if current:
        out.append(current)
    return out


def _figures(body, heads, owner, taken, regions: bool = True) -> list[Figure]:
    figures = []
    by_page = defaultdict(list)
    for line in body:
        by_page[line.page].append(line)
    for line in body:
        found = FIGURE_CAPTION.match(line.text)
        if not found or line.no in taken:
            continue
        above = [ln for ln in by_page[line.page] if ln.no < line.no] if regions else []  # flow: no geometry
        region = []
        for ln in reversed(above):
            if ln.no in heads or ln.no in taken or len(ln.text) > 40:
                break
            region.append(ln)
        region.reverse()
        first = region[0].no if region else line.no
        if region:
            xs = [s[0] for ln in region for s in ln.spans]
            ends = [s[0] + len(s[1]) * s[2] * 0.5 for ln in region for s in ln.spans]
            bbox = [min(xs), min(ln.y for ln in region), max(ends), max(ln.y + ln.size for ln in region)]
        else:
            bbox = []
        labels = " ".join(s[1] for ln in region for s in ln.spans)
        figures.append(Figure(found[1], found[2].strip(), owner(line.no), line.page, bbox, labels,
                              "vector" if region else None, None, first, line.no))
        taken.update(range(first, line.no + 1))
    return figures


def _tables(body, heads, owner, taken, sections) -> list[Table]:
    tables = []
    for segment in _segments(body, heads):
        i = 0
        while i < len(segment):
            line = segment[i]
            caption = TABLE_CAPTION.match(line.text) if line.no not in taken else None
            start = i + 1 if caption else i
            if not caption and (len(line.spans) < 2 or line.no in taken):
                i += 1
                continue
            j, left = start, None
            region = []
            while j < len(segment):
                ln = segment[j]
                if ln.no in taken or (region and (TABLE_CAPTION.match(ln.text) or FIGURE_CAPTION.match(ln.text))):
                    break
                if len(ln.spans) >= 2:
                    left = ln.x if left is None else min(left, ln.x)
                elif left is None or ln.x <= left + COLUMN_SLACK:
                    break  # prose at the left margin ends the table
                region.append(ln)
                j += 1
            table = _table(region, caption, owner)
            multi = sum(len(ln.spans) >= 2 for ln in region)
            if table and (caption or multi >= 4):
                if caption:
                    table.line_from = line.no
                tables.append(table)
                taken.update(range(table.line_from, table.line_to + 1))
                i = j
            else:
                i += 1
    return tables


def _table(region: list[Line], caption, owner) -> Table | None:
    multi = [ln for ln in region if len(ln.spans) >= 2]
    if len(multi) < 2:
        return None
    xs = sorted(s[0] for ln in multi for s in ln.spans)
    clusters: list[list[float]] = []
    for x in xs:
        if clusters and x - clusters[-1][-1] <= COLUMN_SLACK:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    columns = [min(c) for c in clusters if len({id(ln) for ln in multi for s in ln.spans
                                                 if min(c) - 0.01 <= s[0] <= max(c) + 0.01}) >= 0.6 * len(multi)]
    if len(columns) < 2:
        return None

    def column(x: float) -> tuple[int, bool]:
        k = max((i for i, c in enumerate(columns) if c - COLUMN_SLACK <= x), default=0)
        return k, abs(x - columns[k]) <= COLUMN_SLACK

    rows: list[dict] = []
    good = starts = 0
    for ln in region:
        placed = [column(s[0]) + (s[1],) for s in ln.spans]
        if placed[0][0] == 0 and ln.x <= columns[0] + COLUMN_SLACK:
            starts += 1
            cells = [""] * len(columns)
            for k, _, text in placed:
                cells[k] = f"{cells[k]} {text}".strip()
            exact = all(ok for _, ok, _ in placed)
            good += exact and sum(bool(c) for c in cells) >= len(columns) - 1
            rows.append({"cells": cells, "page": ln.page, "line": ln.no, "last": ln.no})
        elif rows:
            for k, _, text in placed:
                rows[-1]["cells"][k] = f"{rows[-1]['cells'][k]} {text}".strip()
            rows[-1]["last"] = ln.no
        else:
            return None
    if not rows or not starts:
        return None
    confidence = good / starts
    if confidence < MIN_CONFIDENCE:
        return None
    first = next(ln for ln in region if ln.no == rows[0]["line"])
    if caption or first.bold:
        header = rows.pop(0)["cells"]
    else:
        header = [f"열{k + 1}" for k in range(len(columns))]
    rows = [r for r in rows if r["cells"] != header]  # the header row again after a page break
    if len(rows) < 2:
        return None
    label, title = (caption[1], caption[2].strip()) if caption else ("", "")
    return Table(label, title, owner(region[0].no), region[0].page, region[-1].page, header, rows,
                 "position", round(confidence, 3), region[0].no, region[-1].no)


def _ordinal(found: re.Match) -> tuple[str, int]:
    if found[1]:
        return "step", int(found[1])
    if found[2]:
        return "num", int(found[2])
    if found[3]:
        return "alpha", ord(found[3]) - 96
    return "circled", ord(found[4]) - 0x2460 + 1


def _steps(body, heads, owner, taken, sections) -> list[Block]:
    blocks = []
    for segment in _segments(body, heads):
        candidates = []
        for k, line in enumerate(segment):
            found = STEP.match(line.text) if line.no not in taken else None
            if found:
                candidates.append((k, *_ordinal(found), line.x))
        runs, current = [], []
        for cand in candidates:
            if current and cand[1] == current[-1][1] and cand[2] == current[-1][2] + 1:
                current.append(cand)
            elif cand[2] == 1:
                if len(current) >= 3:
                    runs.append(current)
                current = [cand]
        if len(current) >= 3:
            runs.append(current)
        for run in runs:
            first, last = run[0][0], run[-1][0]
            x = run[0][3]
            end = last
            while end + 1 < len(segment) and segment[end + 1].x > x + 3 and segment[end + 1].no not in taken:
                end += 1
            begin = first - 1 if first > 0 and segment[first - 1].no not in taken and not STEP.match(
                segment[first - 1].text) else first
            lines = segment[begin:end + 1]
            block = Block("steps", owner(segment[first].no), lines[0].no, lines[-1].no, lines[0].page,
                          [segment[c[0]].no for c in run])
            blocks.append(block)
            taken.update(range(block.line_from, block.line_to + 1))
    return blocks


def _abbr(body, sections) -> list[tuple[str, str]]:
    wanted = [s for s in sections if GLOSSARY.search(s.title)]
    found = []
    for section in wanted:
        for line in body:
            if section.line_from < line.no <= section.line_to and len(line.spans) >= 2:
                short = line.spans[0][1]
                if len(short) <= 16 and re.match(r"^[A-Z][A-Za-z0-9/_-]*$", short):
                    found.append((short, " ".join(s[1] for s in line.spans[1:])))
    return found


# --- what storage needs of a row -----------------------------------------------------------------

HEX = re.compile(r"(?i)(?<![0-9a-z_])(?:0x([0-9a-f]{1,8})|([0-9][0-9a-f]{0,7})h)(?![0-9a-z_])")
NAME = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
BITS = re.compile(r"^\s*(\d{1,2}(?::\d{1,2})?)\b")


def hex_value(text: str) -> int | None:
    found = HEX.search(text or "")
    return int(found[1] or found[2], 16) if found else None


def row_keys(columns: list[str], cells: list[str]) -> tuple[int | None, int | None, str | None, str | None]:
    """(lowest address, highest address, NAME_LIKE_THIS, bits) of one table row; None when not there.
    A range `00700h–0070Fh` gives both ends."""
    first = cells[0] if cells else ""
    found = [int(m[1] or m[2], 16) for m in HEX.finditer(first)]
    low = high = None
    if found:
        low, high = found[0], found[1] if len(found) > 1 and re.search(r"[–—~-]|\bto\b", first) else found[0]
        if high < low:
            high = low
    name = None
    for cell in cells[1:] + cells[:1]:
        hit = NAME.search(cell or "")
        if hit:
            name = hit[0]
            break
    bits = None
    for head, cell in zip(columns, cells):
        if "bit" in head.lower():
            hit = BITS.match(cell or "")
            bits = hit[1] if hit else None
            break
    return low, high, name, bits


def page_pdf(path: Path, page: int) -> bytes:
    """A one-page PDF of physical page `page` (1-based)."""
    import io

    from pypdf import PdfWriter

    with extract.pdf_reader(path) as reader:
        writer = PdfWriter()
        writer.add_page(reader.pages[page - 1])
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
