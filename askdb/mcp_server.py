"""MCP server with exactly one tool: read-only SQL against the warehouse."""
from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .config import Project
from .db import QueryError, run_query

MAX_TOOL_ROWS = 1000
MAX_TOOL_BYTES = 60_000


def build_server(project: Project) -> MCPServer:
    server = MCPServer("askdb", log_level="WARNING")

    @server.tool()
    def run_sql(sql: str, max_rows: int = 200) -> str:
        """Run one read-only DuckDB SELECT on the warehouse and return JSON.

        Start with `SELECT * FROM agents.root ORDER BY ord` to learn the data.
        max_rows is at most 1000, and a result larger than about 60KB is cut short.
        """
        try:
            result = run_query(project.warehouse, sql, min(max_rows, MAX_TOOL_ROWS),
                               max_bytes=MAX_TOOL_BYTES)
            return json.dumps(result, ensure_ascii=False)
        except QueryError as exc:
            raise ToolError(str(exc)) from None

    return server


def serve(project: Project) -> None:
    build_server(project).run("stdio")
