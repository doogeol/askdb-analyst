"""The 근거 of an answer (design-ask-dashboard §A1): the tables of the final SQL, the time of the data."""
import json
import os
import time

import pytest

from askdb import agent, backends, basis, web
from askdb.config import Project
from test_web import client, question
from test_scope import project  # noqa: F401


def names(found):
    return [f"{t['schema']}.{t['table']}" for t in found]


@pytest.mark.parametrize("sql, expected", [
    ("SELECT * FROM model.shop__orders", ["model.shop__orders"]),
    ('SELECT * FROM "model"."Shop__Orders"', ["model.shop__orders"]),
    ("SELECT * FROM model.shop__orders a JOIN raw.shop__orders b USING (order_id)",
     ["model.shop__orders", "raw.shop__orders"]),
    ("WITH x AS (SELECT * FROM model.shop__orders) SELECT * FROM x, x AS y", ["model.shop__orders"]),
    ("SELECT (SELECT max(amount) FROM raw.shop__orders) AS m", ["raw.shop__orders"]),
    ("SELECT * FROM model.shop__orders UNION ALL SELECT * FROM model.shop__orders", ["model.shop__orders"]),
    # a name in a string, a table that is not there, a CTE that shadows nothing, broken SQL
    ("SELECT 'from model.shop__orders' AS s", []),
    ("SELECT * FROM model.nope", []),
    ("WITH shop__orders AS (SELECT 1) SELECT * FROM shop__orders", []),
    ("SELECT FROM WHERE", []),
    ("", []),
])
def test_tables_of_a_statement(project, sql, expected):
    assert names(basis.tables_of(project, sql)) == expected


def test_a_table_says_its_source_and_rows(project):
    [model, raw] = basis.tables_of(project, "SELECT * FROM model.shop__orders, raw.shop__orders")
    assert (model["source"], model["rows"]) == ("shop", 2) == (raw["source"], raw["rows"])
    assert model["name"]  # the description of agents.tables


def test_the_time_of_the_data_does_not_move_with_the_file(project):
    at = basis.data_time(project)
    assert at and json.loads((project.local / "data-time.json").read_text(encoding="utf-8"))["at"][:19] == at
    os.utime(project.warehouse, (time.time() + 3600,) * 2)  # a wiki save writes the file again
    assert basis.data_time(project) == at


def test_a_warehouse_without_the_note_has_no_time_and_none_without_a_warehouse(project, tmp_path):
    """The file's own time is not the time of the data (a wiki save writes it): no time rather than a wrong one."""
    note = project.local / "data-time.json"
    kept = note.read_text(encoding="utf-8")
    note.write_text("{}", encoding="utf-8")
    assert basis.data_time(project) is None
    found = basis.hook(project, None, None, agent.Answer(sql="SELECT * FROM model.shop__orders"))["basis"]
    assert found["synced_at"] is None and names(found["tables"]) == ["model.shop__orders"]
    note.write_text(kept, encoding="utf-8")
    empty = Project(tmp_path / "empty")
    empty.init()
    assert basis.data_time(empty) is None and basis.hook(empty, None, None, None) == {}


def test_a_cte_named_as_a_table_is_not_that_table():
    """`WITH orders AS (...) ... FROM orders` reads the CTE, not main.orders: naming main.orders would be a wrong claim."""
    assert basis.table_refs("WITH orders AS (SELECT * FROM raw.x) SELECT * FROM orders") == [("raw", "x")]
    assert basis.table_refs("WITH Orders AS (SELECT 1) SELECT * FROM orders, main.orders") == [("main", "orders")]
    assert basis.table_refs("SELECT * FROM other.main.orders") == []  # another catalog


def test_a_sync_that_ended_during_the_answer_leaves_the_time_unknown(project):
    class Ask:
        started_at = "2000-01-01T00:00:00.000"
    sql = agent.Answer(sql="SELECT * FROM model.shop__orders")
    assert basis.hook(project, None, Ask, sql)["basis"]["synced_at"] is None
    Ask.started_at = "2999-01-01T00:00:00.000"
    assert basis.hook(project, None, Ask, sql)["basis"]["synced_at"] == basis.data_time(project)


def test_only_a_full_read_of_every_source_moves_the_time(project, monkeypatch):
    from askdb import model

    class Loader:
        skipped = []
    assert model.fresh_read(project, False, Loader)  # files only: nothing to pull
    Loader.skipped = [{"source": "s", "path": "(소스 전체)", "reason": "갱신 실패, 이전 사본 사용: down"}]
    assert not model.fresh_read(project, True, Loader)
    config = project.load()
    monkeypatch.setattr(Project, "load", lambda self: {**config, "sources": [{"name": "r", "type": "github"}]})
    Loader.skipped = []
    assert model.fresh_read(project, True, Loader) and not model.fresh_read(project, False, Loader)


def test_the_entry_of_an_answer_carries_its_basis(project, monkeypatch):
    """Through the server: the hook runs for a chat question and only warehouse names are kept."""
    async def answer(*args, **more):
        sql = "SELECT sum(amount) AS total FROM model.shop__orders, (SELECT 1) AS nope_table"
        return agent.Answer(text="합계", sql=sql, result={"columns": ["total"], "rows": [[350]], "truncated": False})

    monkeypatch.setattr(backends, "ask_cli", answer)
    monkeypatch.setattr(backends, "current", lambda: (
        {}, backends.Choice("opencode", "corp/llm-a", "settings"), {"ready": True, "reason": None}))
    with client(project.root.parent) as c:
        entry = question(c, "주문 금액 합계")
    assert names(entry["basis"]["tables"]) == ["model.shop__orders"]
    assert entry["basis"]["synced_at"] == basis.data_time(project)


def test_the_panel_is_in_its_own_module():
    ask = (web.STATIC / "ask.js").read_text(encoding="utf-8")
    panel = (web.STATIC / "basis.js").read_text(encoding="utf-8")
    assert '"근거"' in ask and '"계산 방법"' not in ask and 'from "./basis.js"' in ask
    for text in ("자료 기준", "중간 조회", "SQL 화면에서 열기", "이 답은 표 정보를 기록하기 전에 만든 답입니다."):
        assert text in panel
    assert 'sql: app.advanced()' in ask  # off: no SQL reaches the panel
