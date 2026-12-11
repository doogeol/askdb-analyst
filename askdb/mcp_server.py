"""MCP server for the warehouse: read-only SQL.

Without a trace file it has exactly one tool (`run_sql`). With one (a CLI backend's
run) it also has `report`, and both calls are recorded for askdb to read.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from typing_extensions import TypedDict

from .agent import check_report
from .config import Project
from .db import QueryError, run_query

MAX_TOOL_ROWS = 1000
MAX_TOOL_BYTES = 60_000


class Chart(TypedDict):
    type: Literal["bar", "line"]
    title: str
    x: str
    y: list[str]


def record(trace: Path, event: dict) -> None:
    """One line of the run's trace. It holds SQL and the report, never result rows."""
    with open(trace, "a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(event, ensure_ascii=False) + "\n")


def build_server(project: Project, trace: Path | None = None) -> MCPServer:
    server = MCPServer("askdb", log_level="WARNING")

    @server.tool()
    def run_sql(sql: str, max_rows: int = 200) -> str:
        """Run one read-only DuckDB SELECT on the warehouse and return JSON.

        Start with `SELECT * FROM agents.root ORDER BY ord` to learn the data.
        max_rows is at most 1000, and a result larger than about 60KB is cut short.
        """
        if trace is not None:
            record(trace, {"t": "query", "sql": sql})
        try:
            result = run_query(project.warehouse, sql, min(max_rows, MAX_TOOL_ROWS),
                               max_bytes=MAX_TOOL_BYTES)
            return json.dumps(result, ensure_ascii=False)
        except QueryError as exc:
            raise ToolError(str(exc)) from None

    if trace is None:
        return server

    @server.tool()
    def report(answer: str, sql: str = "", assumptions: list[str] | None = None,
               clarification: str | None = None, chart: Chart | None = None) -> str:
        """최종 답변을 제출한다. answer 는 사용자에게 보여 줄 한국어 답 (Markdown). sql 은 답의 숫자를 재현하는 SELECT 하나.
        되물어야 하면 clarification 에 질문을 넣고 sql 은 비운다."""
        args = {key: value for key, value in (
            ("answer", answer), ("sql", sql), ("assumptions", assumptions),
            ("clarification", clarification), ("chart", chart)) if value is not None}
        try:
            check_report(project, args)
        except (QueryError, ValueError, KeyError, TypeError) as exc:
            raise ToolError(f"report 실패: {exc}") from None
        record(trace, {"t": "report", "args": args})
        return "전달했습니다. 더 호출하지 마세요."

    return server


def serve(project: Project, trace: Path | None = None) -> None:
    build_server(project, trace).run("stdio")
