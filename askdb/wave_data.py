"""The one place a ```wave fence reaches project data: the *resolver* of `from: result` and `from: table`.

`resolver(project, result)` -> `fn(ref, columns) -> list[Series] | str` (a Korean reason). A table is never
read whole: `wave_analog.envelope_sql` folds it into at most 1 040 pixel-bucket rows inside DuckDB, run through
`db.run_query` (read-only, locked, timed), so a 200 000-row table costs one aggregate and one small answer.
Identifiers are validated before any SQL exists; nothing of a fence is ever SQL. Design: docs/design-wave.md 6.6.
"""
from __future__ import annotations

from . import db, wave_analog as wa

COLUMNS_MAX = 1040


def resolver(project=None, result: dict | None = None, tables: bool = True):
    """What the door passes to `wave_svg.scene(source, data)`.
    `result`: the answer's own table ({"columns", "rows"}), for `from: result`. `tables`: False where project data
    must not be read (a plain conversation)."""

    def resolve(ref: wa.DataRef, columns: int = COLUMNS_MAX):
        try:
            if ref.kind == "result":
                if not result or not result.get("rows"):
                    return "이 답에는 조회 결과가 없어 from: result 를 그릴 수 없습니다"
                return wa.from_table(result, ref.t, list(ref.v) or None)
            if ref.kind != "table":
                return f"알 수 없는 자료 종류입니다: {ref.kind[:20]}"
            if not tables or project is None:
                return "프로젝트 자료를 읽을 수 없는 곳입니다"
            sql = wa.envelope_sql(ref, min(int(columns), COLUMNS_MAX))  # validates every name first
            try:
                got = db.run_query(project.warehouse, sql, max_rows=db.MAX_ROWS)
            except db.QueryError as exc:
                text = str(exc)
                if "does not exist" in text or "Catalog Error" in text:
                    return f"표 또는 열을 찾지 못했습니다: {ref.name}"
                return f"조회하지 못했습니다: {text[:120]}"
            return wa.series_of_envelope(got["rows"], ref, min(int(columns), COLUMNS_MAX))
        except ValueError as exc:
            return str(exc)

    return resolve
