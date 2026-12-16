"""The 근거 of an answer (design-ask-dashboard §A1): which tables its final SQL read, and how old
the data was.

The table names come from DuckDB's own parse of the SQL, never from the model's words, and only
a name that the warehouse holds is kept. `hook` is an answer hook of `web.run_ask`; it blocks
(reads the warehouse): call it off the event loop.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile

import duckdb

from . import osdep
from .config import Project
from .db import LOCKED, run_query

MAX_TABLES, MAX_NAME = 50, 200
DATA_TIME = "data-time.json"
CATALOG = ("SELECT schema_name, table_name, estimated_size FROM duckdb_tables() WHERE NOT internal "
           "UNION ALL SELECT schema_name, view_name, NULL FROM duckdb_views() WHERE NOT internal")
DESCRIBED = "SELECT table_name, description, row_count, source FROM agents.tables"


# --- the time of the data -----------------------------------------------------------------------

def mark_data_time(project: Project) -> None:
    """A full build has just read every source into the warehouse. A quick sync (new uploads only) and
    a publish (repository snapshots only) do not move it: the time is one that all the data is at
    least as new as. The time of the file itself will not do: a wiki save writes the file too."""
    try:
        project.local.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=project.local, prefix=".data-time-", suffix=".tmp")
        try:
            osdep.make_private(handle)
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                json.dump({"at": dt.datetime.now().isoformat(timespec="milliseconds")}, file)
            osdep.replace(temp, project.local / DATA_TIME)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    except OSError:  # a note about the data must never fail a sync
        pass


def data_time(project: Project) -> str | None:
    """When the data of the warehouse was read. None without a warehouse, and for a warehouse built
    before this was written down: the file's own time is not that time (a wiki save or a 정정 writes
    the file again), and no time is better than a wrong one. The next sync writes it."""
    at = _read_time(project)
    return at and at.isoformat(timespec="seconds")


def _read_time(project: Project) -> dt.datetime | None:
    if not project.warehouse.is_file():
        return None
    try:
        at = dt.datetime.fromisoformat(json.loads((project.local / DATA_TIME).read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return at if at.tzinfo is None else None


# --- the tables of a statement ------------------------------------------------------------------

def table_refs(sql: str) -> list[tuple[str, str]]:
    """(schema, table) of every table a SELECT names, in order, as DuckDB parses it; "" for a name
    without a schema. A bare name that is a CTE of the statement is not one of them. Nothing of the
    statement is run."""
    con = duckdb.connect(config=LOCKED)
    try:
        tree = json.loads(con.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchone()[0])
    except (duckdb.Error, ValueError, RecursionError):
        return []
    finally:
        con.close()
    found, ctes, todo = [], set(), [tree]
    while todo:
        node = todo.pop()
        if isinstance(node, dict):
            if node.get("type") == "BASE_TABLE" and node.get("table_name"):
                found.append((str(node.get("schema_name") or ""), str(node["table_name"]),
                              str(node.get("catalog_name") or "")))
            cte_map = node.get("cte_map")
            if isinstance(cte_map, dict):
                ctes.update(str(item.get("key")).casefold() for item in cte_map.get("map") or []
                            if isinstance(item, dict) and item.get("key"))
            todo.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            todo.extend(reversed(node))
    # A bare name that a WITH of the statement defines is that CTE, even when a table of the same name
    # exists (`WITH orders AS (...) SELECT ... FROM orders` does not read main.orders): left out, as is
    # a name of another catalog. Leaving out a table is a smaller error than naming one it did not read.
    return [(schema, table) for schema, table, catalog in found
            if not catalog and not (not schema and table.casefold() in ctes)]


def tables_of(project: Project, sql: str) -> list[dict]:
    """[{"schema", "table", "name", "source", "rows"}] of the warehouse tables `sql` reads."""
    refs = table_refs(sql)
    if not refs:
        return []
    held = {(s.casefold(), t.casefold()): (s, t, size)
            for s, t, size in run_query(project.warehouse, CATALOG, max_rows=5000)["rows"]}
    try:
        described = {str(row[0]).casefold(): row[1:] for row in run_query(project.warehouse, DESCRIBED,
                                                                          max_rows=5000)["rows"]}
    except Exception:  # a warehouse of an earlier version
        described = {}
    sources = {s["name"] for s in project.load().get("sources", []) if isinstance(s, dict) and "name" in s}
    out, seen = [], set()
    for schema, table in refs:
        key = ((schema or "main").casefold(), table.casefold())
        if key not in held or key in seen:
            continue
        seen.add(key)
        schema, table, size = held[key]
        name, rows, source = described.get(f"{schema}.{table}".casefold(), (None, None, None))
        if source is None:  # raw.<source>__<table>
            head = table.split("__", 1)[0]
            source = head if "__" in table and head in sources else None
        out.append({"schema": schema, "table": table, "name": str(name)[:MAX_NAME] if name else None,
                    "source": source, "rows": rows if rows is not None else size})
        if len(out) == MAX_TABLES:
            break
    return out


def hook(project: Project, hub, ask, answer) -> dict:
    """Answer hook: `basis` of the entry, {"synced_at", "tables"} and, when live pages were read, "live"
    (design-live-web §9: address, time, title, state, reason; never a text); `synced_at` is None when the
    time of the data is not known (see `data_time`)."""
    from .backends import web_lines, web_summary

    events = getattr(answer, "web", None) or []
    lines = web_lines(events)
    summary = web_summary(events) if lines else None  # "N쪽 읽음 · 검색 M번 · 웹 글 K자" (design-live-web §14.4)
    if not project.warehouse.is_file():
        return {"basis": {"synced_at": None, "tables": [], "live": lines, "live_summary": summary}} if lines else {}
    at, started = _read_time(project), getattr(ask, "started_at", None)
    try:  # a sync that ended while the answer was made: which data its numbers came from is not known
        if at and started and at > dt.datetime.fromisoformat(started):
            at = None
    except (TypeError, ValueError):
        at = None
    found = {"synced_at": at and at.isoformat(timespec="seconds"),
             "tables": tables_of(project, answer.sql) if answer.sql else []}
    if lines:
        found["live"], found["live_summary"] = lines, summary
    return {"basis": found}
