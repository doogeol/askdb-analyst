"""The only way to the data: one read-only, sandboxed SQL execution."""
from __future__ import annotations

import datetime as dt
import decimal
import json
import math
import threading
import time
from pathlib import Path

import duckdb

MAX_ROWS = 5000
MAX_CELL = 2000
TIMEOUT_SECONDS = 30

# Defence in depth: the file is opened read-only AND the engine may not touch
# the filesystem or network, so read_csv('/etc/passwd'), COPY, ATTACH,
# extension installs and re-enabling any of these all fail.
LOCKED = {
    "enable_external_access": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
    "memory_limit": "1GB",
    "max_temp_directory_size": "2GB",
    "threads": "4",
}


class QueryError(Exception):
    pass


def clean(value):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) < 2**53 else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, decimal.Decimal):
        # The UI shows up to 10 decimal places and Excel keeps 15 significant digits.
        approx, parts = float(value), value.as_tuple()
        if (math.isfinite(approx) and abs(approx) < 2**53 and len(parts.digits) <= 15
                and parts.exponent >= -10 and decimal.Decimal(str(approx)) == value):
            return approx
        return format(value, "f")
    if isinstance(value, (dt.date, dt.time, dt.datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    text = str(value)
    return text if len(text) <= MAX_CELL else text[:MAX_CELL] + "…(잘림)"


_STUCK = [0.0]  # monotonic time until which a configuration conflict is not waited for


def run_query(warehouse: Path, sql: str, max_rows: int = 200,
              timeout: float | None = TIMEOUT_SECONDS, max_bytes: int | None = None, late: str | None = None) -> dict:
    """`timeout` None: no limit (설정 '도구 호출' 제한 없음); a 중지 still ends the run that asked."""
    if not Path(warehouse).exists():
        raise QueryError("웨어하우스가 없습니다. 먼저 `askdb sync` 를 실행하세요.")
    max_rows = max(1, min(int(max_rows), MAX_ROWS))
    try:
        statements = duckdb.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise QueryError("읽기 전용입니다: SELECT 문 하나만 실행할 수 있습니다.")
        con = None
        # a conflict that outlived the waits a moment ago is not waited for again for a while (a connection held
        # open for long would otherwise slow every query down)
        waits = (0.0,) if time.monotonic() < _STUCK[0] else (0.0, 0.1, 0.2, 0.4, 0.8, 1.5)
        for wait in waits:
            time.sleep(wait)
            try:
                con = duckdb.connect(str(warehouse), read_only=True, config=LOCKED)
                break
            except duckdb.IOException:  # on Windows: a sync is swapping the file right now
                last = "io"
            except duckdb.ConnectionException as exc:
                # another connection of this process to the same file, opened with another configuration (an
                # index job, a writer), is open for a moment: asked again (seen on the Linux build, 0.8.10.5)
                if "different configuration" not in str(exc):
                    raise
                last = "config"
        if con is None:
            _STUCK[0] = time.monotonic() + 10.0
            con = duckdb.connect(str(warehouse), read_only=True, config=LOCKED)  # the last try says why
        timer = threading.Timer(timeout, con.interrupt) if timeout else None
        try:
            try:
                con.execute("SET lock_configuration=true")
            except duckdb.InvalidInputException:
                pass  # another connection to the same file already locked the shared instance
            locked, external = con.execute("SELECT current_setting('lock_configuration'), "
                                           "current_setting('enable_external_access')").fetchone()
            if not locked or external:
                raise QueryError("SQL 샌드박스를 잠글 수 없습니다.")
            if timer is not None:
                timer.start()
            cursor = con.execute(statements[0])
            columns = [d[0] for d in cursor.description]
            types = [str(d[1]) for d in cursor.description]
            rows = cursor.fetchmany(max_rows + 1)
        finally:
            if timer is not None:
                timer.cancel()
            con.close()
    except duckdb.InterruptException:
        raise QueryError(late or f"{timeout}초 제한을 넘었습니다. 범위를 좁혀 다시 시도하세요.") from None
    except duckdb.Error as exc:
        raise QueryError(str(exc)[:1500]) from None
    result = {"columns": columns,
              "rows": [[clean(v) for v in row] for row in rows[:max_rows]],
              "truncated": len(rows) > max_rows}
    if max_bytes is not None:
        total = 0
        for n, row in enumerate(result["rows"]):
            total += len(json.dumps(row, ensure_ascii=False))
            if total > max_bytes:
                del result["rows"][n:]
                result["truncated"] = True
                result["note"] = (f"결과가 {max_bytes // 1000}KB를 넘어 {n}행만 반환했습니다. "
                                  "집계하거나 컬럼·행을 줄이세요.")
                break
    # Positions are stable even when two columns share a name. Keep ordinary JSON types unchanged.
    exact = {str(i): kind for i, kind in enumerate(types)
             if (kind.endswith("INT") or kind.startswith("DECIMAL("))
             and any(isinstance(row[i], str) for row in result["rows"])}
    if exact:
        result["exact_numbers"] = exact
    return result
