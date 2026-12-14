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

from . import wiki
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


class Note(TypedDict, total=False):
    folder: str
    title: str
    body: str


def record(trace: Path, event: dict) -> None:
    """One line of the run's trace. It holds SQL and the report, never result rows."""
    with open(trace, "a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(event, ensure_ascii=False) + "\n")


class Heard(MCPServer):
    """Notes in the trace that a client asked for the tools: askdb's own proof that they were connected."""

    def __init__(self, trace: Path, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.trace = trace

    async def list_tools(self):
        record(self.trace, {"t": "listed"})
        return await super().list_tools()


def build_server(project: Project, trace: Path | None = None, hello: bool = False) -> MCPServer:
    server = (Heard(trace, "askdb", log_level="WARNING") if hello and trace is not None
              else MCPServer("askdb", log_level="WARNING"))

    seen: dict = {}

    @server.tool()
    def run_sql(sql: str, max_rows: int = 200) -> str:
        """Run one read-only DuckDB SELECT on the warehouse and return JSON.

        Start with `SELECT * FROM agents.root ORDER BY ord` to learn the data.
        max_rows is at most 1000, and a result larger than about 60KB is cut short.
        """
        if trace is not None:
            record(trace, {"t": "query", "sql": sql})
        else:  # asked from another tool: the app is not there to bring hand edits in
            wiki.catch_up_quietly(project, seen)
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
               clarification: str | None = None, chart: Chart | None = None,
               followups: list[str] | None = None, wiki_notes: list[Note] | None = None) -> str:
        """최종 답변을 제출한다. answer 는 사용자에게 보여 줄 한국어 답 (Markdown). sql 은 답의 숫자를 재현하는 SELECT 하나.
        되물어야 하면 clarification 에 질문을 넣고 sql 은 비운다. followups 에는 이어서 물어볼 만한 짧은 질문을 3개까지 넣는다.
        wiki_notes 는 사용자가 이번 질문에서 위키 문서를 만들어 달라고 했을 때만: [{folder, title, body}] 5개까지. 프로그램은
        제안으로만 보여 주고 사람이 확인해야 만들어진다."""
        args = {key: value for key, value in (
            ("answer", answer), ("sql", sql), ("assumptions", assumptions),
            ("clarification", clarification), ("chart", chart), ("followups", followups),
            ("wiki_notes", wiki_notes)) if value is not None}
        try:
            check_report(project, args)
        except (QueryError, ValueError, KeyError, TypeError) as exc:
            raise ToolError(f"report 실패: {exc}") from None
        record(trace, {"t": "report", "args": args})
        return "전달했습니다. 더 호출하지 마세요."

    return server


def serve(project: Project, trace: Path | None = None, hello: bool = False) -> None:
    build_server(project, trace, hello).run("stdio")
