"""Excel files of a result table or of a whole conversation, made in memory with XlsxWriter.

XlsxWriter is already bundled (python-pptx needs it for the charts of a deck), so nothing is added;
`available()` says whether it can be imported, and the web server and the page ask that first.

What a cell may hold is decided here, not by the library's guessing: every text goes in with
`write_string`, so a text that starts with `=`, `+`, `-` or `@` is a text and never a formula, and
nothing becomes a link or a number on its own. The sizes are held well under Excel's limits
(1,048,576 rows, 16,384 columns, 32,767 characters a cell); whatever is cut off is said in a note
in the sheet itself.
"""
from __future__ import annotations

import io
import math
import re

MAX_ROWS = 50_000  # of one table (Excel: 1,048,576)
MAX_COLS = 200  # (Excel: 16,384)
MAX_CELL = 10_000  # characters of one cell (Excel: 32,767)
MAX_CELLS = 1_000_000  # of the whole file
MAX_SHEET = 31
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
UNAVAILABLE = "엑셀 파일을 만들 수 없습니다. 이 설치에는 엑셀 파일 도구(XlsxWriter)가 없습니다."
SAFE_INT = 10 ** 15  # beyond it a float cannot hold every digit: such an integer stays a text

_BAD_NAME = re.compile(r"[\[\]:*?/\\\x00-\x1f]+")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_FORMULA_LIKE = ("=", "+", "-", "@", "\t", "\r")


def available() -> bool:
    try:
        import xlsxwriter  # noqa: F401
    except ImportError:
        return False
    return True


def sheet_name(wanted: str, taken: set[str]) -> str:
    """A name Excel accepts: no `[]:*?/\\`, not starting or ending with `'`, 31 characters at most, not
    `History`, and different (ignoring case) from every name in `taken`, which it joins."""
    base = _BAD_NAME.sub(" ", str(wanted or "")).strip().strip("'").strip() or "시트"
    name, number = base[:MAX_SHEET].strip().strip("'").strip() or "시트", 1
    while name.casefold() in taken or name.casefold() == "history":
        number += 1
        tail = f" ({number})"
        name = base[:MAX_SHEET - len(tail)].strip().strip("'").strip() + tail
    taken.add(name.casefold())
    return name


def clean(value) -> str:
    return _CONTROL.sub("", str(value))


class _Book:
    """One workbook being written: the formats, the cell budget and the notes of cut-off data."""

    def __init__(self):
        import xlsxwriter

        self.out = io.BytesIO()
        self.book = xlsxwriter.Workbook(self.out, {
            "in_memory": True, "strings_to_urls": False, "strings_to_formulas": False,
            "strings_to_numbers": False, "remove_timezone": True})
        # Nothing about this computer: no author, no company, no path.
        self.book.set_properties({"title": "", "subject": "", "author": "", "manager": "", "company": "",
                                  "category": "", "keywords": "", "comments": "", "status": ""})
        self.names: set[str] = set()
        self.budget = MAX_CELLS
        self.head = self.book.add_format({"bold": True, "bg_color": "#EEF1F4", "bottom": 1, "valign": "top",
                                          "text_wrap": True})
        self.text = self.book.add_format({"valign": "top", "text_wrap": True})
        self.quoted = self.book.add_format({"valign": "top", "text_wrap": True, "quote_prefix": True})
        self.note = self.book.add_format({"italic": True, "font_color": "#7A5A00"})

    def sheet(self, wanted: str):
        return self.book.add_worksheet(sheet_name(wanted, self.names))

    def cell(self, sheet, row: int, col: int, value, cuts: list, bold: bool = False) -> None:
        """One value. Text is always a text; a number stays a number; nothing is a formula."""
        if value is None:
            return
        if isinstance(value, bool):
            sheet.write_boolean(row, col, value, self.text)
        elif isinstance(value, (int, float)) and math.isfinite(value) and abs(value) < SAFE_INT:
            sheet.write_number(row, col, value, self.text)
        else:
            text = clean(value)
            if len(text) > MAX_CELL:
                text = text[:MAX_CELL]
                cuts.append(1)
            style = self.head if bold else self.quoted if text.startswith(_FORMULA_LIKE) else self.text
            sheet.write_string(row, col, text, style)

    def table(self, sheet, columns, rows, truncated: bool = False, counted: bool = True) -> int:
        """The header and the rows from the top of `sheet`; gives the next free row. Only a `counted` table
        (a result, not the summary or the evidence) uses the cell budget of the file."""
        columns, rows = list(columns or []), list(rows or [])
        notes, cuts = [], []
        if len(columns) > MAX_COLS:
            notes.append(f"열이 {len(columns):,}개라 처음 {MAX_COLS:,}개까지만 담았습니다.")
            columns = columns[:MAX_COLS]
        room = max(0, min(MAX_ROWS, self.budget // max(1, len(columns)) if counted else MAX_ROWS))
        if len(rows) > room:
            notes.append(f"행이 {len(rows):,}개라 처음 {room:,}행까지만 담았습니다.")
            rows = rows[:room]
        elif truncated:
            notes.append(f"조회 결과가 한도에서 잘려 있어 {len(rows):,}행까지만 담았습니다.")
        for col, name in enumerate(columns):
            self.cell(sheet, 0, col, name, cuts, bold=True)
        widths = [min(60, max(8, _width(name))) for name in columns]
        for r, row in enumerate(rows, 1):
            if not isinstance(row, (list, tuple)):
                continue
            for col in range(min(len(columns), len(row))):
                self.cell(sheet, r, col, row[col], cuts)
                if r <= 200 and row[col] is not None:
                    widths[col] = min(60, max(widths[col], _width(row[col])))
        if counted:
            self.budget -= len(rows) * len(columns)
        for col, width in enumerate(widths):
            sheet.set_column(col, col, width)
        if columns:
            sheet.freeze_panes(1, 0)
        if cuts:
            notes.append(f"{MAX_CELL:,}자를 넘는 칸 {len(cuts):,}개는 그 길이에서 잘랐습니다.")
        at = len(rows) + 2
        for note in notes:
            sheet.write_string(at, 0, note, self.note)
            at += 1
        return at

    def close(self) -> bytes:
        self.book.close()
        return self.out.getvalue()


def _width(value) -> int:
    text = str(value).splitlines()[0] if str(value) else ""
    return sum(2 if ord(c) > 0x2E7F else 1 for c in text[:80]) + 2


def table_file(result: dict) -> bytes:
    """A workbook of one result table: one sheet, `결과`."""
    book = _Book()
    book.table(book.sheet("결과"), result.get("columns"), result.get("rows"), bool(result.get("truncated")))
    return book.close()


def _answer(entry: dict) -> str:
    if entry.get("text"):
        return str(entry["text"])
    if entry.get("clarification"):
        return f"확인 요청: {entry['clarification']}"
    if entry.get("error"):
        return f"오류: {entry['error']}"
    return ""


def _evidence(item: dict, with_sql: bool = True) -> str:
    if item.get("kind") == "sql":
        return f"[{item.get('n')}] 조회 결과{' (SQL)' if with_sql else ''}"
    place = f"{item.get('source') or ''}/{item.get('path') or ''}"
    return f"[{item.get('n')}] {place}{':' + str(item['lines']) if item.get('lines') else ''}"


def _basis(basis) -> list[list[str]]:
    """The time of the data and the tables an answer read (design-ask-dashboard §A1), as 근거 rows."""
    if not isinstance(basis, dict):
        return []
    at = basis.get("synced_at")
    rows = [["자료 기준", at.replace("T", " ")[:16]]] if isinstance(at, str) and at else []
    for table in basis.get("tables") or []:
        if not isinstance(table, dict):
            continue
        more = [f"자료 {table['source']}" if table.get("source") else "",
                f"{table['rows']:,}행" if isinstance(table.get("rows"), int) else ""]
        more = ", ".join(part for part in more if part)
        rows.append(["표", f"{table.get('schema')}.{table.get('table')}" + (f" ({more})" if more else "")])
    summary = basis.get("live_summary")
    if isinstance(summary, dict) and basis.get("live"):
        rows.append(["실시간", live_summary_text(summary)])
    for page in basis.get("live") or []:
        if not isinstance(page, dict):
            continue
        at = str(page.get("at") or "").replace("T", " ")
        kind = {"search": "사이트 검색", "sitemap": "사이트맵", "find": "모아 둔 페이지에서 찾기"}.get(page.get("kind"))
        what = f"{kind} '{page.get('query') or ''}' {page.get('count') or 0}건" if kind else ""
        detail = page.get("title") if page.get("state") == "ok" else f"읽지 못함: {page.get('reason') or ''}"
        rows.append(["실시간", " · ".join(part for part in (at, what, str(page.get("url") or ""), str(detail or ""))
                                        if part)])
    return rows


def live_summary_text(summary: dict) -> str:
    """"12쪽 읽음 · 검색 3번 · 사이트맵 1번 · 웹 글 34,000자" (the same words as basis.js)."""
    def n(key: str) -> int:
        value = summary.get(key)
        return value if type(value) is int else 0

    parts = [f"{n('pages')}쪽 읽음", n("searches") and f"검색 {n('searches')}번",
             n("sitemaps") and f"사이트맵 {n('sitemaps')}번", n("finds") and f"모아 둔 페이지 찾기 {n('finds')}번",
             n("chars") and f"웹 글 {n('chars'):,}자"]
    text = " · ".join(str(part) for part in parts if part)
    return text if summary.get("found") else text + " · 찾는 페이지를 읽지 못함"


def chat_file(entries: list[dict], sql: bool = True) -> bytes:
    """A workbook of a conversation: `요약` (a line per turn), a sheet for each result table, `근거`."""
    book = _Book()
    summary, proof = book.sheet("요약"), None
    turns, tables, proofs = [], [], []
    for number, entry in enumerate(entries, 1):
        result = entry.get("result")
        sheet = None
        if isinstance(result, dict) and result.get("columns"):
            sheet = book.sheet(f"{number}. {' '.join(str(entry.get('question') or '').split())[:20]}")
            tables.append((sheet, result))
        turns.append([number, entry.get("question"), _answer(entry), entry.get("at"), entry.get("model"),
                      sheet.get_name() if sheet else None])
        if sql and entry.get("sql"):
            proofs.append([number, "SQL", str(entry["sql"]).strip()])
        proofs += [[number, *row] for row in _basis(entry.get("basis"))]
        proofs += [[number, "근거", _evidence(e, sql)] for e in entry.get("evidence") or [] if isinstance(e, dict)]
        proofs += [[number, "참고한 파일", f"{s.get('source') or ''}/{s.get('path') or ''}"
                    + (f" ({s['lines']}줄)" if s.get("lines") else "")]
                   for s in entry.get("sources") or [] if isinstance(s, dict)]
    book.table(summary, ["번호", "질문", "답", "시간", "모델", "결과 시트"], turns, counted=False)
    summary.set_column(1, 2, 50)
    for sheet, result in tables:
        book.table(sheet, result.get("columns"), result.get("rows"), bool(result.get("truncated")))
    proof = book.sheet("근거")
    book.table(proof, ["번호", "구분", "내용"], proofs, counted=False)
    proof.set_column(2, 2, 80)
    return book.close()
