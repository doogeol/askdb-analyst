"""run_sql with `more`, the trace's timing, the tool budget and the lighter start of `askdb mcp`."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from askdb import cli, mcp_args, mcp_server, sources
from askdb.config import Project
from askdb.mcp_server import BUDGET_TEXT, MAX_TOOL_BYTES, MAX_TOOL_CALLS, build_server
from askdb.model import sync


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    base = tmp_path_factory.mktemp("batch")
    (base / "data").mkdir()
    (base / "data" / "orders.csv").write_text("order_id,amount\n1,100\n2,250\n3,75\n", encoding="utf-8")
    p = Project(base / "ws" / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


@pytest.fixture
def trace(tmp_path):
    file = tmp_path / "trace.jsonl"
    file.touch()
    return file


def call(server, name, args):
    return asyncio.run(server.call_tool(name, args))


def text(result) -> str:
    return result.content[0].text if hasattr(result, "content") else result


def lines(trace):
    return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]


def test_single_statement_is_unchanged(project):
    server = build_server(project)
    one = json.loads(text(call(server, "run_sql", {"sql": "SELECT order_id FROM model.shop__orders ORDER BY 1"})))
    assert set(one) == {"columns", "rows", "truncated"} and one["rows"] == [[1], [2], [3]]
    same = json.loads(text(call(server, "run_sql", {"sql": "SELECT order_id FROM model.shop__orders ORDER BY 1", "more": []})))
    assert same == one


def test_batch_returns_one_result_per_statement(project):
    server = build_server(project)
    out = json.loads(text(call(server, "run_sql", {
        "sql": "SELECT 1 AS a", "more": ["SELECT nope", "SELECT SUM(amount) AS s FROM model.shop__orders"]})))
    first, bad, last = out["results"]
    assert first["sql"] == "SELECT 1 AS a" and first["rows"] == [[1]]
    assert bad["sql"] == "SELECT nope" and "error" in bad and "rows" not in bad
    assert last["rows"] == [[425]]


@pytest.mark.parametrize("sql", [
    "INSERT INTO model.shop__orders VALUES (9, 9)", "UPDATE model.shop__orders SET amount = 0", "DELETE FROM model.shop__orders",
    "CREATE TABLE x AS SELECT 1", "DROP TABLE model.shop__orders", "ATTACH 'other.db'", "COPY model.shop__orders TO 'out.csv'",
    "SELECT 1; SELECT 2", "PRAGMA version", "INSTALL httpfs"])
def test_writes_in_more_are_refused_per_statement(project, sql):
    server = build_server(project)
    out = json.loads(text(call(server, "run_sql", {"sql": "SELECT 1 AS ok", "more": [sql, "SELECT 2 AS ok"]})))
    ok, refused, after = out["results"]
    assert ok["rows"] == [[1]] and after["rows"] == [[2]]
    assert "error" in refused and "rows" not in refused
    # the data is as it was
    assert json.loads(text(call(server, "run_sql", {"sql": "SELECT COUNT(*) FROM model.shop__orders"})))["rows"] == [[3]]


def test_more_than_five_statements_is_refused(project, trace):
    server = build_server(project, trace)
    five = ["SELECT 1"] * 4
    assert len(json.loads(text(call(server, "run_sql", {"sql": "SELECT 1", "more": five})))["results"]) == 5
    with pytest.raises(ToolError, match="5개"):
        call(server, "run_sql", {"sql": "SELECT 1", "more": [*five, "SELECT 2"]})
    assert sum(e["t"] == "query" for e in lines(trace)) == 5  # the refused call ran and recorded nothing


def test_the_byte_cap_is_shared_by_the_statements(project):
    server = build_server(project)
    big = "SELECT i, repeat('가', 500) AS pad FROM range(2000) t(i)"
    raw = text(call(server, "run_sql", {"sql": big, "more": [big, big], "max_rows": 5000}))
    assert len(raw.encode("utf-8")) <= MAX_TOOL_BYTES
    results = json.loads(raw)["results"]
    assert len(results) == 3 and all(r["truncated"] and r["rows"] for r in results)
    assert all(len(r["rows"]) <= 1000 for r in results)


def test_the_trace_has_every_query_and_the_time_of_each_call(project, trace):
    server = build_server(project, trace)
    call(server, "run_sql", {"sql": "SELECT 1"})
    call(server, "run_sql", {"sql": "SELECT 2", "more": ["SELECT 3"]})
    with pytest.raises(ToolError):
        call(server, "run_sql", {"sql": "SELECT nope"})
    call(server, "report", {"answer": "답", "sql": "SELECT 1 AS v"})
    events = lines(trace)
    queries = [e for e in events if e["t"] == "query"]
    assert [q["sql"] for q in queries] == ["SELECT 1", "SELECT 2", "SELECT 3", "SELECT nope"]
    assert all(isinstance(q["w"], float) for q in queries)
    took = [e for e in events if e["t"] == "took"]
    assert [(e["tool"], e["n"], e["error"]) for e in took] == [
        ("run_sql", 1, False), ("run_sql", 2, False), ("run_sql", 1, True), ("report", 1, False)]
    assert all(isinstance(e["ms"], int) and e["ms"] >= 0 and isinstance(e["w"], float) for e in took)
    assert events[-2]["t"] == "report" and events[-1]["t"] == "took"


def test_no_trace_means_no_budget_and_no_file(project):
    server = build_server(project, budget=1)
    for _ in range(3):
        call(server, "run_sql", {"sql": "SELECT 1"})


def test_the_budget_refuses_after_n_calls_but_report_still_works(project, trace):
    server = build_server(project, trace, budget=2)
    call(server, "run_sql", {"sql": "SELECT 1"})
    call(server, "run_sql", {"sql": "SELECT 2", "more": ["SELECT 3"]})  # a batch is one call
    for _ in range(2):
        with pytest.raises(ToolError) as refused:
            call(server, "run_sql", {"sql": "SELECT 4"})
        assert BUDGET_TEXT in str(refused.value) and "report" in BUDGET_TEXT
    call(server, "report", {"answer": "답", "sql": "SELECT 1 AS v"})
    events = lines(trace)
    assert [e for e in events if e["t"] == "budget"] == [{"t": "budget", "n": 2}]
    assert "SELECT 4" not in [e.get("sql") for e in events]
    assert any(e["t"] == "report" for e in events)


def test_the_default_limit_and_the_web_tool_counts(project, trace):
    assert MAX_TOOL_CALLS is None  # 0.8.10: none unless --budget
    server = build_server(project, trace, live=[], budget=1)
    assert "read_web" in {t.name for t in asyncio.run(server.list_tools())}
    call(server, "run_sql", {"sql": "SELECT 1"})
    with pytest.raises(ToolError, match="한도"):
        call(server, "read_web", {"url": "https://example.com/"})


def test_hello_is_timed(project, trace):
    asyncio.run(build_server(project, trace, hello=True).list_tools())
    (event,) = lines(trace)
    assert event["t"] == "listed" and isinstance(event["w"], float)


def test_budget_words():
    parser = cli_parser()
    assert parser.parse_args(["p"]).budget is None
    assert parser.parse_args(["p", "--budget", "7"]).budget == 7
    assert mcp_args.budget("100") == 100
    for bad in ("0", "101", "x", "-1"):
        with pytest.raises(SystemExit):
            parser.parse_args(["p", "--budget", bad])


def cli_parser():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    mcp_args.add_arguments(parser)
    return parser


def test_the_command_line_of_mcp_is_unchanged_without_budget(project, tmp_path):
    with pytest.raises(SystemExit, match="trace 파일이 없습니다"):
        cli.main(["mcp", str(project.root), "--trace", str(tmp_path / "nope")])
    with pytest.raises(SystemExit, match="trace 파일이 없습니다"):
        mcp_server.main([str(project.root), "--trace", str(tmp_path / "nope"), "--budget", "3"])


def test_the_start_does_not_load_the_heavy_modules(project):
    code = ("import sys; sys.argv = ['askdb', 'mcp', %r, '--bogus']\n"
            "try:\n    import runpy; runpy.run_module('askdb', run_name='__main__')\n"
            "except SystemExit: pass\n"
            "bad = [m for m in ('anthropic', 'askdb.backends', 'askdb.agent', 'askdb.wiki', 'askdb.vectors',"
            " 'askdb.live', 'askdb.cli') if m in sys.modules]\nprint(bad)" % str(project.root))
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.stdout.strip() == "[]", done.stdout + done.stderr


def test_a_real_server_answers_a_batch_over_stdio(project, trace):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=[
            "-m", "askdb", "mcp", str(project.root), "--trace", str(trace), "--hello", "--budget", "3"])
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]
                done = await session.call_tool("run_sql", {"sql": "SELECT 1 AS a", "more": ["SELECT 2 AS b"]})
                return tools, done.content[0].text

    tools, out = asyncio.run(go())
    assert tools == ["run_sql", "report"]
    assert [r["rows"] for r in json.loads(out)["results"]] == [[[1]], [[2]]]
    assert [e["t"] for e in lines(trace)] == ["listed", "query", "query", "took"]
