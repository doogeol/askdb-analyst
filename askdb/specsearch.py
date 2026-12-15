"""What a question brings along from a spec (docs/design-spec-docs.md §2.5, the part of piece 3
asked for now): a hit chunk of a spec stands for its whole section.

`agent.find_snippets` hands its hits here. A hit whose chunk has a row in `docs.chunk_meta` brings
the whole (deepest) section it is in, its chunks in order, at most SECTION_CHARS, centred on the hit
when the section is longer; at most EXPANDED sections a question; a second hit in a section already
brought is folded into it. With any spec hit the question may carry SPEC_TOTAL characters instead
of agent.SNIPPET_TOTAL. A warehouse without the spec tables gives {} and nothing changes.
"""
from __future__ import annotations

from pathlib import Path

from .db import run_query
from .ingest import lit

SPEC_TOTAL, SECTION_CHARS, EXPANDED = 16_000, 12_000, 2


def lookup(warehouse: Path, hits: list[tuple]) -> dict:
    """(source, path, start_line) -> {"sid", "number", "title", "page", "kind", "head"} of the
    hits (source, path, start_line, end_line) that are spec chunks."""
    if not hits:
        return {}
    keys = " OR ".join(f"(c.source = {lit(s)} AND c.path = {lit(p)} AND c.start_line = {int(a)} "
                       f"AND c.end_line = {int(b)})" for s, p, a, b in hits)
    try:
        rows = run_query(warehouse, (
            "SELECT c.source, c.path, c.start_line, m.section_id, s.number, s.title, m.page, m.kind, m.head "
            "FROM docs.chunks c JOIN docs.chunk_meta m USING (chunk_id) "
            "LEFT JOIN docs.sections s ON s.source = m.source AND s.path = m.path AND s.section_id = m.section_id "
            f"WHERE {keys}"), max_rows=50)["rows"]
    except Exception:  # built before the spec tables
        return {}
    return {(s, p, a): {"sid": sid, "number": number, "title": title, "page": page, "kind": kind, "head": head}
            for s, p, a, sid, number, title, page, kind, head in rows}


def section_text(warehouse: Path, source: str, path: str, sid, start: int, limit: int) -> tuple[str, int, int]:
    """(text of the section's chunks in order, first line, last line), at most `limit` characters:
    when the section is longer, the chunks nearest the hit (`start`) are kept."""
    where = (f"m.section_id = {int(sid)}" if sid is not None
             else f"m.section_id IS NULL AND c.start_line = {int(start)}")
    rows = run_query(warehouse, (
        "SELECT c.start_line, c.end_line, c.content FROM docs.chunk_meta m JOIN docs.chunks c USING (chunk_id) "
        f"WHERE m.source = {lit(source)} AND m.path = {lit(path)} AND {where} ORDER BY c.chunk_id"),
        max_rows=200)["rows"]
    if not rows:
        return "", start, start
    at = next((k for k, row in enumerate(rows) if row[0] == start), 0)
    chosen, size = {at}, len(rows[at][2])
    low, high = at - 1, at + 1
    while low >= 0 or high < len(rows):  # grow around the hit, the next chunk first
        for k in (high, low):
            if 0 <= k < len(rows) and k not in chosen and size + len(rows[k][2]) + 1 <= limit:
                chosen.add(k)
                size += len(rows[k][2]) + 1
        low, high = low - 1, high + 1
    kept = [rows[k] for k in sorted(chosen)]
    text = "\n".join(row[2] for row in kept)[:limit]
    return text, kept[0][0], kept[-1][1]


def label(info: dict) -> str:
    """'§3.5.1.2 · 212쪽' (no number: the page alone)."""
    number = info.get("number")
    page = info.get("page")
    parts = [f"§{number}" if number else "", f"{page}쪽" if page else ""]
    return " · ".join(p for p in parts if p)
