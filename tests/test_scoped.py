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


def test_spec_and_picture_side_tables_keep_only_the_chosen_source(project):
    """Every docs table with a source column is narrowed (0.8.2 spec, trust and picture tables too); a
    picture with no source of its own stays only while a kept source uses it."""
    import duckdb

    con = duckdb.connect(str(project.warehouse))
    try:
        tables = con.execute("SELECT table_name FROM information_schema.columns WHERE table_schema = 'docs' "
                             "AND column_name = 'source' AND table_name IN (SELECT table_name FROM "
                             "information_schema.tables WHERE table_type = 'BASE TABLE')").fetchall()
        for (name,) in tables:
            columns = [c for c, in con.execute("SELECT column_name FROM information_schema.columns WHERE "
                                               "table_schema = 'docs' AND table_name = ?", [name]).fetchall()]
            for owner in ("sales", "staff"):
                values = ", ".join(f"'{owner}'" if c == "source" else ("'sha_" + owner + "'" if c == "image_sha"
                                                                       else "NULL") for c in columns)
                con.execute(f"INSERT INTO docs.{name} ({', '.join(columns)}) VALUES ({values})")
        for owner in ("sales", "staff"):
            con.execute("INSERT INTO docs.images (image_sha) VALUES (?)", [f"sha_{owner}"])
            con.execute("INSERT INTO docs.image_facts (image_sha) VALUES (?)", [f"sha_{owner}"])
        con.execute("CHECKPOINT")
    finally:
        con.close()
    assert {"sections", "regs", "trust_rows", "spec_terms", "conflicts", "image_uses"} <= {n for n, in tables}
    narrow = scoped.narrowed(project, ["sales"])
    for (name,) in tables:
        assert rows(narrow, f"SELECT count(*) FROM docs.{name} WHERE source = 'staff'") == [[0]], name
    for name in ("images", "image_facts"):
        assert rows(narrow, f"SELECT image_sha FROM docs.{name}") == [["sha_sales"]], name


def test_repeated_questions_keep_the_schema_digest_for_each_scope(project, monkeypatch):
    from askdb import schema_digest

    reads = []
    real = schema_digest.build

    def counted(narrow):
        reads.append(narrow.warehouse)
        return real(narrow)

    monkeypatch.setattr(schema_digest, "build", counted)
    first = scoped.narrowed(project, ["sales"])
    version = schema_digest.version(first)
    note = schema_digest.note(first)
    assert note and "staff" not in note
    for _ in range(4):
        same = scoped.narrowed(project, ["sales", "sales"])
        assert schema_digest.version(same) == version
        assert schema_digest.note(same) == note
    other = scoped.narrowed(project, ["staff"])
    assert other.warehouse != first.warehouse and schema_digest.note(other) != note
    assert reads == [first.warehouse, other.warehouse]


def test_scope_survives_recent_use_without_changing_the_data_version(project):
    import os
    import time

    first = scoped.narrowed(project, ["sales"])
    old = time.time() - scoped.KEPT_FOR - 3600
    os.utime(first.warehouse, (old, old))
    stamp = first.warehouse.stat().st_mtime_ns
    assert scoped.narrowed(project, ["sales"]).warehouse == first.warehouse
    assert first.warehouse.stat().st_mtime_ns == stamp
    scoped.narrowed(project, ["staff"])
    assert first.warehouse.is_file()
    os.utime(first.warehouse, (old, old))
    scoped.narrowed(project, ["staff"])
    assert not first.warehouse.exists()


def test_a_replaced_warehouse_with_the_same_size_and_mtime_rebuilds_the_scope(project):
    import shutil

    first = scoped.narrowed(project, ["sales"])
    old = project.warehouse.stat()
    replacement = project.warehouse.with_suffix(".next")
    shutil.copy2(project.warehouse, replacement)
    replacement.replace(project.warehouse)
    new = project.warehouse.stat()
    assert (old.st_size, old.st_mtime_ns) == (new.st_size, new.st_mtime_ns)
    second = scoped.narrowed(project, ["sales"])
    assert first.warehouse != second.warehouse
    assert rows(second, "SELECT DISTINCT source FROM docs.chunks") == [["sales"]]
