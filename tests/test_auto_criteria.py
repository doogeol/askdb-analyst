"""Analysis criteria are derived at sync. Existing definitions remain authoritative and untouched."""
from pathlib import Path

import duckdb

from askdb import cli, model, sources, textmode
from askdb.config import Project
from askdb.db import run_query


def test_profiles_need_identifier_evidence_and_compatible_keys():
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA model")
        con.execute("CREATE TABLE model.customers AS SELECT i AS id FROM range(1, 4) r(i)")
        con.execute("CREATE TABLE model.orders AS SELECT i AS amount, i + 10 AS order_id, "
                    "1 + i % 3 AS customer_id FROM range(10) r(i)")
        con.execute("CREATE TABLE model.amounts AS SELECT i AS price FROM range(3) r(i)")
        con.execute("CREATE TABLE model.singleton AS SELECT 1 AS customer_id, 100 AS amount")
        con.execute("CREATE TABLE model.missing AS SELECT * FROM (VALUES (1), (NULL), (1)) t(customer_id)")
        con.execute("CREATE TABLE model.other AS SELECT i::VARCHAR AS customer_id FROM range(1, 4) r(i)")
        con.execute("CREATE TABLE model.extras AS SELECT i AS customer_id FROM range(1, 7) r(i)")
        con.execute("CREATE TABLE model.korean AS SELECT i AS 고객번호 FROM range(3) r(i)")
        con.execute("CREATE TABLE model.events AS SELECT i%3 AS 고객번호 FROM range(7) r(i)")
        profiles, problems = model.profile(con)
        assert not problems
        for table in ("singleton", "amounts", "missing"):
            assert model.unique_keys(profiles["model." + table]) == []
        assert model.unique_keys(profiles["model.orders"]) == ["order_id"]
        assert model.grain("model.lines", ["buyer_id", "item_id"]) == "미확인"
        joins = model.infer_joins(con, profiles)
        assert {(x["left_table"], x["right_table"], x["status"], x["match_ratio"]) for x in joins} == {
            ("model.orders", "model.customers", "inferred", 1.0),
            ("model.events", "model.korean", "inferred", 1.0),
        }


def test_rejections_win_in_either_direction_and_missing_status_is_not_approval():
    pair = {"left": "model.a.x_id", "right": "model.b.x_id"}
    approved = {**pair, "status": "reviewed"}
    refused = {"right": pair["left"], "left": pair["right"], "status": "rejected"}
    assert model.merge_joins([], [pair])[0]["status"] == "draft"
    assert model.merge_joins([], [pair, approved])[0]["status"] == "reviewed"
    assert not model.merge_joins([], [refused, approved])
    assert not model.merge_joins([], [approved, refused])


def test_catalog_prefers_checked_formulas_and_preserves_handwritten_rules(tmp_path: Path, capsys):
    project = Project(tmp_path / "p")
    project.init()
    data = tmp_path / "example"
    data.mkdir()
    (data / "customers.csv").write_text("customer_id\n1\n2\n3\n", encoding="utf-8")
    (data / "orders.csv").write_text("order_id,customer_id\n1,1\n2,2\n3,2\n", encoding="utf-8")
    sources.add(project, str(data), "shop")
    project.overrides.write_text("""# 직접 입력한 내용과 주석은 동기화 후에도 유지
tables:
  model.shop__orders: {grain: 주문 한 건, status: reviewed}
columns:
  model.shop__orders.customer_id: {description: 회원 번호, status: reviewed}
joins:
  - {left: model.shop__customers.customer_id, right: model.shop__orders.customer_id, status: rejected}
metrics:
  - {name: a_trial, sql: SELECT 1 AS trial, status: draft}
  - {name: z_verified, sql: SELECT count(*) FROM model.shop__orders, status: reviewed}
  - {name: wrong, sql: SELECT missing_column FROM model.shop__orders, status: reviewed}
  - {name: denied, sql: SELECT 123 AS forbidden, status: rejected}
rules:
  - 결과는 한국어로 설명한다.
""", encoding="utf-8", newline="\n")
    raw = project.overrides.read_bytes()
    stats = model.sync(project, pull=False)
    assert stats["joins"] == 0 and stats["broken_metrics"] == 1
    assert run_query(project.warehouse, "SELECT name, status FROM agents.metrics ORDER BY 1")["rows"] == [
        ["a_trial", "draft"], ["wrong", "broken"], ["z_verified", "reviewed"]]
    catalog = textmode.catalog(project)
    assert catalog.index("z_verified") < catalog.index("a_trial")
    assert all(value in catalog for value in ("회원 번호", "주문 한 건", "한국어로 설명", model.CRITERIA, model.ESTIMATES))
    assert all(value not in catalog for value in ("missing_column", "forbidden", '"wrong"', '"denied"'))
    cli.review(project)
    summary = capsys.readouterr().out
    assert "자동" in summary and "검수" not in summary and "overrides.yml" not in summary
    assert project.overrides.read_bytes() == raw


def test_a_duplicate_definition_cannot_restore_a_rejected_metric():
    for entries in ((0, 1), (1, 0)):
        definitions = [{"name": "n", "status": "rejected"},
                       {"name": "n", "status": "reviewed", "sql": "SELECT 1"}]
        overrides = {"rules": [], "tables": {}, "columns": {}, "joins": [],
                     "metrics": [definitions[n] for n in entries]}
        assert model.check_overrides(overrides, {})
        assert overrides["metrics"] == []
