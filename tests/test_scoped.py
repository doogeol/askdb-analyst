"""A narrowed question reads a warehouse that holds only what was chosen."""
import pytest

from askdb import scoped
from askdb.db import QueryError, run_query
from askdb.model import build_warehouse
from askdb.config import Project


@pytest.fixture
def project(tmp_path):
    for name, body in (("sales", "region,amount\nkr,10\n"), ("staff", "name,pay\nkim,99\n")):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.csv").write_text(body, encoding="utf-8")
        (tmp_path / name / f"{name}.md").write_text(f"# {name} 정책 secretword_{name}\n", encoding="utf-8")
    (tmp_path / "project.yaml").write_text(
        "name: t\nsources:\n- {name: sales, type: folder, path: " + str(tmp_path / "sales") + "}\n"
        "- {name: staff, type: folder, path: " + str(tmp_path / "staff") + "}\n", encoding="utf-8")
    found = Project(tmp_path)
    build_warehouse(found, pull=False, strict=False, progress=lambda *a: None)
    return found


def rows(where, sql):
    return run_query(where.warehouse, sql, max_rows=100)["rows"]


def test_only_the_chosen_source_is_in_the_copy(project):
    names = dict(rows(project, "SELECT table_name, source FROM agents.tables"))
    staff = next(t for t, s in names.items() if s == "staff")
    sales = next(t for t, s in names.items() if s == "sales")
    narrow = scoped.narrowed(project, ["sales"])
    assert narrow.warehouse != project.warehouse
    assert rows(narrow, f"SELECT count(*) FROM {sales}") == [[1]]
    for sql in (f"SELECT * FROM {staff}", f"SELECT * FROM raw.{staff.split('.')[1]}"):
        with pytest.raises(QueryError):
            rows(narrow, sql)
    assert rows(narrow, "SELECT DISTINCT source FROM docs.chunks") == [["sales"]]
    assert rows(narrow, "SELECT * FROM docs.search('secretword_staff') WHERE source = 'staff'") == []
    for row in rows(narrow, "SELECT * FROM agents.tables") + rows(narrow, "SELECT * FROM agents.root"):
        assert "staff" not in str(row), row
    assert rows(project, f"SELECT count(*) FROM {staff}") == [[1]]  # the warehouse itself is untouched
    assert scoped.narrowed(project, ["sales"]).warehouse == narrow.warehouse  # kept and used again


def test_the_tool_server_is_told_the_file(project):
    assert scoped.mcp_args() == []
    token = scoped.FILE.set(project.warehouse)
    try:
        assert scoped.mcp_args() == ["--warehouse", str(project.warehouse)]
    finally:
        scoped.FILE.reset(token)


def test_nothing_of_another_source_is_left_in_any_table(project):
    """askdb's own bookkeeping (the reuse cache: paths, notes, mail lists) is data of the sources too."""
    narrow = scoped.narrowed(project, ["sales"])
    tables = rows(narrow, "SELECT table_schema, table_name FROM information_schema.tables "
                          "WHERE table_type = 'BASE TABLE'")
    for schema, name in tables:
        for row in rows(narrow, f'SELECT * FROM "{schema}"."{name}"'):
            assert "staff.md" not in str(row) and "secretword_staff" not in str(row), (schema, name, row)
