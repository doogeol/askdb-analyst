"""Storing what `specparse` found (docs/design-spec-docs.md §2.3–2.4, §3.3, §7, piece 2).

`docs.chunks` keeps its six columns and its meaning: a chunk's content is exactly the stored lines
`start_line … end_line` (the file viewer and the wiki build rebuild documents from it). What a spec
adds lives in side tables that all start with (source, path), so a narrowed copy strips them by
source. The section path a chunk is found by (`[eDP > 3 Link Layer > 3.5 > 3.5.1.2 … | 212쪽]`),
and a table chunk's caption and header row, are `docs.chunk_meta.head`: the index reads it with the
content (model.TERMS_SQL), the snippets of a question show it first. Deviation from the design,
which put that line into the content: it would shift every line of the file viewer by one.

The parse of a PDF is kept in `<project>/specs/parsed/<sha256>-<PARSER>.json.gz`: a sync parses
only PDFs whose bytes changed. Not in backups (the folder is not on backup's allow-list).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
from bisect import bisect_right
from pathlib import Path

from . import extract, imgstore, osdep, specparse
from .specparse import Parsed

TABLES = {
    "docs.sections": ("source VARCHAR, path VARCHAR, section_id BIGINT, number VARCHAR, title VARCHAR, "
                      "level INTEGER, parent_id BIGINT, path_text VARCHAR, page_from INTEGER, page_to INTEGER, "
                      "line_from BIGINT, line_to BIGINT, origin VARCHAR, sha VARCHAR"),
    "docs.chunk_meta": ("source VARCHAR, path VARCHAR, chunk_id BIGINT, section_id BIGINT, page INTEGER, "
                        "page_label VARCHAR, kind VARCHAR, part INTEGER, parts INTEGER, head VARCHAR"),
    "docs.xrefs": "source VARCHAR, path VARCHAR, chunk_id BIGINT, target_kind VARCHAR, target VARCHAR",
    "docs.spec_tables": ("source VARCHAR, path VARCHAR, table_id BIGINT, section_id BIGINT, label VARCHAR, "
                         "caption VARCHAR, page_from INTEGER, page_to INTEGER, columns VARCHAR[], n_rows INTEGER, "
                         "method VARCHAR, confidence DOUBLE"),
    "docs.spec_rows": ("source VARCHAR, path VARCHAR, table_id BIGINT, row_no INTEGER, page INTEGER, line BIGINT, "
                       "cells VARCHAR[], addr_lo BIGINT, addr_hi BIGINT, name VARCHAR, bits VARCHAR"),
    "docs.figures": ("source VARCHAR, path VARCHAR, figure_id BIGINT, section_id BIGINT, label VARCHAR, "
                     "caption VARCHAR, page INTEGER, bbox DOUBLE[], labels VARCHAR, form VARCHAR, image_sha VARCHAR, "
                     "description VARCHAR, described_by VARCHAR, described_at TIMESTAMP"),
}
# Tables whose rows carry a chunk id (renumbered when a build reuses an old one).
BY_CHUNK = ("docs.chunk_meta", "docs.xrefs")
KINDS = {name: tuple(" ".join(part.split()[1:]) for part in body.split(", ")) for name, body in TABLES.items()}
TABLE_CHARS = 2500  # rows of a table chunk
SHORT = 300  # a text piece shorter than this joins the block next to it
XREFS = [("section", re.compile(r"(?:\bSection|\bclause|§|절)\s*(\d+(?:\.\d+)*|[A-Z](?:\.\d+)+)")),
         ("table", re.compile(r"\bTable\s+([A-Z]?\d+(?:[-.]\d+)*)")),
         ("figure", re.compile(r"\b(?:Figure|Fig\.|그림)\s+([A-Z]?\d+(?:[-.]\d+)*)"))]
MISSING = object()
deadline = extract.deadline  # of the structure read (a test makes it run out)


def create(con) -> None:
    for name, body in TABLES.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {name} ({body})")
    imgstore.create(con)  # the picture tables (piece 1 of spec images); not in TABLES: reuse.py copies by file


def insert(con, side: dict) -> None:
    from .ingest import insert_rows

    for name, rows in side.items():
        insert_rows(con, name, KINDS[name], rows)


# --- the parse cache ------------------------------------------------------------------------------

def _cache_file(folder: Path, sha: str) -> Path:
    return folder / f"{sha}-{specparse.PARSER}.json.gz"


def load(folder: Path | None, sha: str):
    if folder is None:
        return MISSING
    try:
        data = json.loads(gzip.decompress(_cache_file(folder, sha).read_bytes()))
        return None if data["parsed"] is None else Parsed.from_json(data["parsed"])
    except (OSError, ValueError, KeyError, TypeError, EOFError):
        return MISSING


def save(folder: Path | None, sha: str, parsed: Parsed | None) -> None:
    if folder is None:
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = _cache_file(folder, sha)
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(gzip.compress(json.dumps(
            {"parsed": parsed.to_json() if parsed else None}, ensure_ascii=False).encode(), 6))
        osdep.replace(temp, target)
    except OSError:  # without it the next sync parses again, nothing else
        pass


def structure(folder: Path | None, raw: bytes, path: Path, step=None) -> tuple[Parsed | None, list[str]]:
    """(the structure of a PDF or None, notes). Never raises: anything that goes wrong means the
    file is read the way it always was."""
    sha = hashlib.sha256(raw).hexdigest()
    found = load(folder, sha)
    if found is not MISSING:
        return found, []
    try:
        parsed = specparse.parse_pdf(path, deadline(), step) if step else specparse.parse_pdf(path, deadline())
    except extract.Unreadable as exc:
        if str(exc).startswith("시간 초과"):
            return None, [f"구조 분석 {exc}: 길이로 나눔"]
        return None, []  # locked, no pages: the plain read says so
    except Exception as exc:
        parsed = None
        save(folder, sha, None)
        return None, [f"구조 분석 실패({type(exc).__name__}): 길이로 나눔"]
    save(folder, sha, parsed)
    return parsed, []


# --- chunks and side rows ---------------------------------------------------------------------------

def _clean(value: str) -> str:
    from .ingest import redact

    return redact(value)[0] if value else value


def section_sha(lines: list[str], section) -> str:
    """sha256 of a section's stored text: a person's decision about it goes stale when it changes."""
    return hashlib.sha256("\n".join(lines[section.line_from - 1:section.line_to]).encode()).hexdigest()


def path_texts(parsed: Parsed, document: str) -> dict[int, str]:
    by_id = {s.id: s for s in parsed.sections}
    out = {}
    for section in parsed.sections:
        chain, at = [], section
        while at:
            chain.append(at)
            at = by_id.get(at.parent) if at.parent else None
        chain.reverse()
        parts = [document]
        for k, item in enumerate(chain):
            whole = f"{item.number} {_clean(item.title)}".strip()
            parts.append(whole if k == 0 or k == len(chain) - 1 or not item.number else item.number)
        out[section.id] = " > ".join(parts)
    return out


def build(parsed: Parsed, lines: list[str], source: str, rel: str, first_id: int,
          chunk_chars: int, chunk_lines: int) -> tuple[list[tuple], dict]:
    """(docs.chunks rows numbered from first_id + 1, {side table: rows}). `lines`: the stored text,
    redacted, as many lines as `parsed.lines`."""
    document = Path(rel).stem
    paths = path_texts(parsed, document)
    marks = parsed.pages  # (page, label, line)
    labels = {page: label for page, label, _ in marks}
    page_lines = [line for _, _, line in marks]

    def page_at(no: int) -> int:
        at = bisect_right(page_lines, no) - 1
        return marks[max(at, 0)][0] if marks else 1

    def chars(a: int, b: int) -> int:
        return sum(len(lines[i - 1]) + 1 for i in range(a, b + 1) if not specparse.PAGE_MARK.match(lines[i - 1]))

    starts = sorted((s.line_from, s.id) for s in parsed.sections)
    segments = [(1, starts[0][0] - 1 if starts else len(lines), None)]
    for k, (line, sid) in enumerate(starts):
        end = starts[k + 1][0] - 1 if k + 1 < len(starts) else len(lines)
        segments.append((line, max(end, line), sid))
    tables = {t.line_from: (k + 1, t) for k, t in enumerate(parsed.tables)}
    chunks: list[tuple] = []
    meta: list[tuple] = []
    xrefs: list[tuple] = []
    next_id = first_id

    def emit(a: int, b: int, sid, kind: str, part: int, parts: int, extra: str = "") -> None:
        nonlocal next_id
        content = "\n".join(lines[a - 1:b])[:chunk_chars * 2]
        if not content.strip():
            return
        next_id += 1
        first = next((i for i in range(a, b + 1) if not specparse.PAGE_MARK.match(lines[i - 1])), a)
        page = page_at(first)
        head = f"[{paths.get(sid, document)} | {page}쪽]" + (f"\n{extra}" if extra else "")
        chunks.append((next_id, source, rel, a, b, content))
        meta.append((source, rel, next_id, sid, page, labels.get(page), kind, part, parts, head))
        seen = set()
        for target_kind, pattern in XREFS:
            for found in pattern.finditer(content):
                key = (target_kind, found[1].rstrip("."))
                if key not in seen:
                    seen.add(key)
                    xrefs.append((source, rel, next_id, *key))

    for a, b, sid in segments:
        if a > b:
            continue
        inside = [blk for blk in parsed.blocks if a <= blk.line_from and blk.line_to <= b]
        units: list[list] = []  # [kind, a, b, block]
        at = a
        for blk in inside:
            if at < blk.line_from:
                units.append(["text", at, blk.line_from - 1, None])
            units.append([blk.kind, blk.line_from, blk.line_to, blk])
            at = blk.line_to + 1
        if at <= b:
            units.append(["text", at, b, None])
        if sid is not None and not any(u[0] == "table" for u in units) and chars(a, b) <= chunk_chars:
            kinds = [u[0] for u in units if u[0] != "text"]
            emit(a, b, sid, kinds[0] if kinds else "text", 1, 1)
            continue
        # short text joins the block after it (an intro line, the heading) or before it
        merged: list[list] = []
        for k, unit in enumerate(units):
            if unit[0] == "text" and chars(unit[1], unit[2]) < SHORT:
                after = units[k + 1] if k + 1 < len(units) else None
                if after and after[0] in ("steps", "figure"):
                    after[1] = unit[1]
                    continue
                if merged and merged[-1][0] in ("steps", "figure", "text"):
                    merged[-1][2] = unit[2]
                    continue
            merged.append(unit)
        for kind, ua, ub, blk in merged:
            if kind == "text":
                start = ua
                while start <= ub:
                    end, size = start, 0
                    while end <= ub and end - start < chunk_lines and size < chunk_chars:
                        size += len(lines[end - 1]) + 1
                        end += 1
                    emit(start, end - 1, sid, "text", 1, 1)
                    start = end
            elif kind == "steps":
                if chars(ua, ub) <= chunk_chars * 2:
                    emit(ua, ub, sid, "steps", 1, 1)
                    continue
                steps = blk.marks
                groups, begin, count = [], ua, 0
                for k, mark in enumerate(steps):
                    stop = steps[k + 1] - 1 if k + 1 < len(steps) else ub
                    if count and chars(begin, stop) > chunk_chars * 2:
                        groups.append((begin, mark - 1, k - count + 1, k))
                        begin, count = mark, 0
                    count += 1
                groups.append((begin, ub, len(steps) - count + 1, len(steps)))
                for part, (ga, gb, s1, s2) in enumerate(groups, 1):
                    emit(ga, gb, sid, "steps", part, len(groups), f"(단계 {s1}–{s2} / 전체 {len(steps)})")
            elif kind == "table":
                _, table = tables[blk.line_from]
                caption = f"Table {table.label}: {_clean(table.caption)}" if table.label else ""
                header = "| " + " | ".join(_clean(c) for c in table.columns) + " |"
                extra = "\n".join(filter(None, [caption, header]))
                groups, current, size = [], [], 0
                for row in table.rows:
                    width = sum(len(c) + 3 for c in row["cells"])
                    if current and size + width > TABLE_CHARS:
                        groups.append(current)
                        current, size = [], 0
                    current.append(row)
                    size += width
                if current:
                    groups.append(current)
                for part, group in enumerate(groups, 1):
                    ga = ua if part == 1 else group[0]["line"]
                    gb = ub if part == len(groups) else groups[part][0]["line"] - 1
                    emit(ga, gb, sid, "table", part, len(groups), extra)
            else:
                emit(ua, ub, sid, kind, 1, 1)

    side = {name: [] for name in TABLES}
    side["docs.chunk_meta"] = meta
    side["docs.xrefs"] = xrefs
    for s in parsed.sections:
        side["docs.sections"].append((source, rel, s.id, s.number, _clean(s.title), s.level, s.parent,
                                      paths[s.id], s.page_from, s.page_to, s.line_from, s.line_to, s.origin,
                                      section_sha(lines, s)))
    for table_id, table in enumerate(parsed.tables, 1):
        columns = [_clean(c) for c in table.columns]
        side["docs.spec_tables"].append((source, rel, table_id, table.section, table.label, _clean(table.caption),
                                         table.page_from, table.page_to, columns, len(table.rows), table.method,
                                         table.confidence))
        for row_no, row in enumerate(table.rows, 1):
            cells = [_clean(c) for c in row["cells"]]
            side["docs.spec_rows"].append((source, rel, table_id, row_no, row["page"], row["line"], cells,
                                           *specparse.row_keys(columns, cells)))
    for figure_id, figure in enumerate(parsed.figures, 1):
        side["docs.figures"].append((source, rel, figure_id, figure.section, figure.label, _clean(figure.caption),
                                     figure.page, figure.bbox or None, _clean(figure.labels), figure.form,
                                     figure.image_sha, None, None, None))
    return chunks, side
