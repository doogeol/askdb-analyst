"""Tables found inside documents, as rows the model can query and as chunks search finds (0.8.5).

`docs.tables` — one row a table: where it is (source, path, locator, page), what it is (caption, the heading
it stands under, header, size, whether it was cut) and the pictures near it. `docs.table_rows` — its data
rows (at most `tablex.MAX_ROWS`), cells as text. Each table is also one or more `docs.chunks` rows at
`<path>#tables` (markdown, the header repeated in every part), `docs.chunk_meta.kind='table'`, so that BM25
and 의미 검색 find it; the last line of such a chunk is `(표 id: N)` and tells an answer's evidence which.

Where tables come from:
- docx, pptx, hwpx (and the charts of docx/pptx/xlsx): `tablex.tables_of`, run by the isolate worker;
- an ordinary local HTML page: `tablex.html_tables`;
- xlsx sheets: the sheet tables the loader makes anyway (`raw.*`), registered here with their header;
- PDFs: what the spec-PDF pipeline found (`docs.spec_tables` / `docs.spec_rows`), mirrored by `mirror_spec`.

A file a sync does not read again (reuse.py) keeps its tables from the ledger `<project>/specs/tables.json.gz`,
written at the end of every full sync. No model is called.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import time
from pathlib import Path

from . import extract, imgtools, osdep

TABLES = {
    "docs.tables": ("source VARCHAR, path VARCHAR, table_id INTEGER, origin VARCHAR, kind VARCHAR, locator VARCHAR, "
                    "page INTEGER, caption VARCHAR, heading VARCHAR, header VARCHAR[], n_rows INTEGER, "
                    "n_cols INTEGER, truncated BOOLEAN, raw_table VARCHAR, images VARCHAR[], chunk_id BIGINT"),
    "docs.table_rows": "source VARCHAR, path VARCHAR, table_id INTEGER, row_no INTEGER, cells VARCHAR[]",
}
KINDS = {name: tuple(" ".join(part.split()[1:]) for part in body.split(", ")) for name, body in TABLES.items()}
LEDGER = "tables.json.gz"
SUFFIX = "#tables"  # the path of a table's chunks: never one of the document's own lines
MARK = "(표 id: {n})"
MARK_RE = re.compile(r"\n?\(표 id: (\d{1,6})\)\s*$")
CHUNK_CHARS = 2500  # of one chunk of a table
CHUNK_ROWS = 200  # rows of a table that go into its chunks (all stored rows stay in docs.table_rows)
MAX_PARTS = 8  # chunks of one table
MAX_PER_DOC = 300
MAX_IMAGES = 10  # pictures linked to one table
ORIGIN_WORD = {"docx": "Word", "pptx": "PowerPoint", "hwpx": "한글", "html": "HTML", "chart": "차트",
               "sheet": "Excel 시트", "pdf": "PDF"}


HOW_TO = ("문서 속 표: docs.tables (source, path, table_id, locator, page, caption, heading, header, n_rows, truncated) 와 "
          "docs.table_rows (source, path, table_id, row_no, cells VARCHAR[]) 에 있다. 예: SELECT row_no, cells FROM "
          "docs.table_rows WHERE source='…' AND path='…' AND table_id=1 ORDER BY row_no. cells[1] 이 첫 칸이다. "
          "truncated 가 참이면 행이 잘렸다(n_rows 가 전체 수). 엑셀 시트는 raw_table 의 테이블에 전체가 있다.")


def create(con) -> None:
    for name, body in TABLES.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {name} ({body})")


def _redact(text: str) -> str:
    from .ingest import redact

    return redact(text)[0] if text else text


def _clean(value) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.replace("\0", " ").split())[:500]


def normal(table: dict) -> dict | None:
    """A table dict (tablex's keys) checked and cut to the caps, cells redacted; None when it is not one."""
    try:
        header = [_redact(_clean(c)) for c in table["header"]][:100]
        rows = [[_redact(_clean(c)) for c in list(row)[:len(header)]] for row in table["rows"][:500]]
    except (KeyError, TypeError):
        return None
    if len(header) < 1 or not isinstance(table.get("origin"), str):
        return None
    rows = [row + [""] * (len(header) - len(row)) for row in rows]
    n_rows = table.get("n_rows")
    return {"origin": table["origin"][:20], "kind": "chart" if table.get("kind") == "chart" else "table",
            "locator": _clean(table.get("locator"))[:120], "page": table["page"] if isinstance(table.get("page"), int) else None,
            "caption": _redact(_clean(table.get("caption"))), "heading": _redact(_clean(table.get("heading"))),
            "header": header, "rows": rows, "n_rows": n_rows if isinstance(n_rows, int) and n_rows >= len(rows) else len(rows),
            "n_cols": len(header), "truncated": bool(table.get("truncated")) or len(rows) < (n_rows or 0),
            "raw_table": table.get("raw_table") if isinstance(table.get("raw_table"), str) else None}


def _cell(text: str) -> str:
    return text.replace("|", "\\|") or " "


def render(table: dict, name: str) -> list[tuple[str, str]]:
    """[(head, content)] of a table's chunks: markdown rows, the header line repeated in every part."""
    where = " · ".join(p for p in (name, table["locator"], f"p.{table['page']}" if table["page"] else "", table["caption"]) if p)
    head = f"[표 · {where}]" if table["kind"] == "table" else f"[차트 · {where}]"
    top = "| " + " | ".join(_cell(c) for c in table["header"]) + " |\n|" + "---|" * len(table["header"])
    intro = "\n".join(p for p in (head, f"제목: {table['heading']}" if table["heading"] else "") if p)
    parts, current = [], []
    size = len(intro) + len(top)
    for row in table["rows"][:CHUNK_ROWS]:
        line = "| " + " | ".join(_cell(c) for c in row) + " |"
        if current and size + len(line) > CHUNK_CHARS:
            parts.append(current)
            current, size = [], len(intro) + len(top)
            if len(parts) >= MAX_PARTS:
                break
        current.append(line[:CHUNK_CHARS])
        size += len(line) + 1
    if current and len(parts) < MAX_PARTS:
        parts.append(current)
    if not parts:
        parts = [[]]
    left = table["n_rows"] - sum(len(p) for p in parts)
    out = []
    for k, lines in enumerate(parts):
        tail = f"\n(행 {left:,}개 더 있음: docs.table_rows 에서 조회)" if k == len(parts) - 1 and left > 0 else ""
        out.append((head, "\n".join([intro, top, *lines]) + tail))
    return out


class Store:
    def __init__(self, ledger: Path | None):
        self.ledger = Path(ledger) if ledger else None
        self.found: dict[tuple[str, str], list[dict]] = {}
        self.seen: set[tuple[str, str]] = set()

    def add(self, source: str, path: str, tables) -> int:
        """Tables of one document (tablex dicts). Returns how many were kept."""
        place = (source, path)
        self.seen.add(place)
        kept = self.found.setdefault(place, [])
        for table in tables or []:
            if len(kept) >= MAX_PER_DOC:
                break
            checked = normal(table) if isinstance(table, dict) else None
            if checked:
                kept.append(checked)
        return len(kept)

    def restore(self, reused) -> None:
        """The tables of files this build did not read again, from the ledger of the last."""
        if self.ledger is None:
            return
        try:
            data = json.loads(gzip.decompress(self.ledger.read_bytes()))
        except (OSError, ValueError, EOFError):
            return
        if not isinstance(data, dict):
            return
        for place in reused:
            if place in self.seen:
                continue
            tables = data.get("\0".join(place))
            if isinstance(tables, list):
                self.add(place[0], place[1], tables)

    def save_ledger(self, merge: bool = False) -> None:
        """`merge` (a quick sync): the documents of this sync are added to what the ledger holds."""
        if self.ledger is None:
            return
        data = {}
        if merge:
            try:
                old = json.loads(gzip.decompress(self.ledger.read_bytes()))
            except (OSError, ValueError, EOFError):
                old = {}
            if isinstance(old, dict):
                data = {k: v for k, v in old.items() if tuple(k.split("\0", 1)) not in self.seen}
        data.update({"\0".join(place): tables for place, tables in self.found.items() if tables})
        try:
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            temp = self.ledger.with_name(self.ledger.name + ".tmp")
            temp.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), 6))
            osdep.replace(temp, self.ledger)
        except OSError:
            pass

    def rows(self, first_id: int, uses: list | None = None) -> tuple[dict, list, list]:
        """({table: rows}, docs.chunks rows, docs.chunk_meta rows); chunk ids from first_id + 1. `uses`: the
        rows of docs.image_uses (source, path, sha, use_id, page, ..., caption at 9) to link pictures by."""
        near: dict[tuple, list] = {}
        for use in uses or []:
            near.setdefault((use[0], use[1]), []).append((use[2], use[4], use[9] or ""))
        out = {"docs.tables": [], "docs.table_rows": []}
        chunks, meta, next_id = [], [], first_id
        for (source, path), tables in sorted(self.found.items()):
            name = os.path.basename(path)
            for number, table in enumerate(tables, 1):
                pictures = []
                for sha, page, caption in near.get((source, path), []):
                    same_page = table["page"] is not None and page == table["page"]
                    same_head = len(table["heading"]) >= 2 and caption.split(" — ", 1)[0] == table["heading"]
                    if (same_page or same_head) and sha not in pictures:
                        pictures.append(sha)
                first = next_id + 1
                parts = render(table, name)
                for k, (head, content) in enumerate(parts, 1):
                    next_id += 1
                    chunks.append((next_id, source, path + SUFFIX, 0, 0, f"{content}\n{MARK.format(n=number)}"))
                    meta.append((source, path + SUFFIX, next_id, None, table["page"], None, "table", k, len(parts), head))
                out["docs.tables"].append((source, path, number, table["origin"], table["kind"], table["locator"],
                                           table["page"], table["caption"], table["heading"], table["header"],
                                           table["n_rows"], table["n_cols"], table["truncated"], table["raw_table"],
                                           pictures[:MAX_IMAGES], first))
                out["docs.table_rows"] += [(source, path, number, k, row) for k, row in enumerate(table["rows"], 1)]
        return out, chunks, meta

    def stats(self) -> dict:
        every = [t for tables in self.found.values() for t in tables]
        return {"tables": sum(t["kind"] == "table" for t in every), "charts": sum(t["kind"] == "chart" for t in every)}


def finish(store: Store, con, first_chunk_id: int, reused=(), uses=None) -> int:
    """End of a full sync: tables of reused files, then rows and chunks. Returns chunks made."""
    from .ingest import insert_rows
    from . import specstore

    store.restore(reused)
    create(con)
    found, chunks, meta = store.rows(first_chunk_id, uses)
    if chunks:
        insert_rows(con, "docs.chunks", ("BIGINT", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"), chunks)
        specstore.insert(con, {"docs.chunk_meta": meta})
    for name, rows in found.items():
        insert_rows(con, name, KINDS[name], rows)
    store.save_ledger()
    return len(chunks)


def finish_append(store: Store, con, first_chunk_id: int, uses=None) -> int:
    """A quick sync: the tables of the new files join those the last full build made."""
    from .ingest import insert_rows
    from . import specstore

    create(con)
    found, chunks, meta = store.rows(first_chunk_id, uses)
    if chunks:
        insert_rows(con, "docs.chunks", ("BIGINT", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"), chunks)
        specstore.insert(con, {"docs.chunk_meta": meta})
    for name, rows in found.items():
        insert_rows(con, name, KINDS[name], rows)
    store.save_ledger(merge=True)
    return len(chunks)


def mirror_spec(con) -> None:
    """The tables the spec-PDF pipeline found (docs.spec_tables/spec_rows) also in docs.tables/table_rows,
    numbered per document after the ones already there. Their chunks are the spec chunks (kind 'table')."""
    create(con)
    try:
        con.execute("DELETE FROM docs.table_rows WHERE (source, path, table_id) IN "
                    "(SELECT source, path, table_id FROM docs.tables WHERE origin = 'pdf')")
        con.execute("DELETE FROM docs.tables WHERE origin = 'pdf'")
        con.execute("""
            CREATE TEMP TABLE spec_map AS
            SELECT s.source, s.path, s.table_id AS spec_id,
                   (coalesce((SELECT max(t.table_id) FROM docs.tables t WHERE t.source = s.source AND t.path = s.path), 0)
                    + row_number() OVER (PARTITION BY s.source, s.path ORDER BY s.page_from, s.table_id))::INTEGER AS table_id,
                   s.label, s.caption, s.page_from, s.columns, s.n_rows
            FROM docs.spec_tables s""")
        con.execute("""
            INSERT INTO docs.tables
            SELECT m.source, m.path, m.table_id, 'pdf', 'table',
                   CASE WHEN coalesce(m.label, '') <> '' THEN '표 ' || m.label ELSE '표' END, m.page_from,
                   coalesce(m.caption, ''), coalesce(sec.title, ''), m.columns, m.n_rows, len(m.columns),
                   false, NULL, NULL, NULL
            FROM spec_map m
            LEFT JOIN docs.spec_tables st ON st.source = m.source AND st.path = m.path AND st.table_id = m.spec_id
            LEFT JOIN docs.sections sec ON sec.source = st.source AND sec.path = st.path AND sec.section_id = st.section_id""")
        con.execute("""
            INSERT INTO docs.table_rows
            SELECT m.source, m.path, m.table_id, r.row_no, r.cells
            FROM spec_map m JOIN docs.spec_rows r ON r.source = m.source AND r.path = m.path AND r.table_id = m.spec_id
            WHERE r.row_no <= 500""")
        con.execute("DROP TABLE spec_map")
    except Exception as exc:  # an addition: the sync stands without it
        import sys

        print(f"PDF 표 목록 만들기 실패: {type(exc).__name__}: {exc}"[:300], file=sys.stderr, flush=True)
        con.execute("DROP TABLE IF EXISTS spec_map")


# --- in the worker (isolate.parse kind "embedded") ---------------------------------------------------------

def embedded(path: Path, folder: Path) -> dict:
    """The pictures and tables inside one PDF / Office / ODF / HWPX file, read where the worker runs. Pictures
    are written to files in `folder` (generated names); only their paths cross the pipe. Never raises for an
    odd file: what is found before a limit is kept and the reason goes to "notes"."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(path).suffix.lower()
    pictures, tables, notes = [], [], []
    deadline = time.monotonic() + extract.TIMEOUT
    try:
        if suffix == ".pdf":
            total = 0
            for page, ext, data, _ in imgtools.pdf_bitmaps(Path(path), deadline):
                if data is None:
                    continue
                total += len(data)
                if total > imgtools.LIST_BYTES:
                    notes.append("그림 목록 일부만: 풀어 낸 크기 한도")
                    break
                target = folder / f"p{len(pictures)}{ext if ext and ext.startswith('.') else '.bin'}"
                target.write_bytes(data)
                pictures.append({"file": str(target), "page": page, "origin": "pdf_bitmap", "label": None,
                                 "caption": None})
        elif suffix in imgtools.OFFICE_PICTURES:
            origin = "slide" if suffix in (".pptx", ".odp") else "office"
            found: list[str] = []
            for item in imgtools.office_pictures(Path(path), deadline=deadline, notes=found):
                target = folder / f"p{len(pictures)}.bin"
                target.write_bytes(item["data"])
                pictures.append({"file": str(target), "page": item["page"], "origin": origin,
                                 "label": item["label"] or item["name"], "caption": item["caption"]})
            notes += [f"그림 목록 일부만: {n}" for n in found[:1]]
    except extract.Unreadable:
        raise
    except Exception as exc:
        notes.append(f"그림 목록 실패: {type(exc).__name__}")
    if suffix in (".docx", ".pptx", ".xlsx", ".hwpx"):
        from . import tablex

        try:
            tables = tablex.tables_of(Path(path), time.monotonic() + extract.TIMEOUT, notes)
        except extract.Unreadable:
            pass  # a locked package: its text step already said so
        except Exception as exc:
            notes.append(f"표 목록 실패: {type(exc).__name__}")
    return {"pictures": pictures, "tables": tables, "notes": notes}
