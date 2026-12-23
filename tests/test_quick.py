"""A quick sync reads only the files new to the bundles; `model.patch` changes a copy of the
warehouse and swaps it in."""
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import duckdb
import openpyxl
import pytest

from askdb import ingest, model, osdep, sources, uploads
from askdb.config import Project
from askdb.db import run_query
from askdb.model import patch, sync

SEARCHES = ["환불 규정", "refund window", "출장비 정산", "OrderService"]


def rows(project, sql):
    return run_query(project.warehouse, sql, max_rows=10_000)["rows"]


def hwpx(*lines: str) -> bytes:
    body = "".join(f"<hp:p><hp:run><hp:t>{line}</hp:t></hp:run></hp:p>" for line in lines)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Contents/section0.xml", f'<?xml version="1.0" encoding="UTF-8"?><hs:sec>{body}</hs:sec>')
    return out.getvalue()


def xlsx() -> bytes:
    book = openpyxl.Workbook()
    book.active.title = "january"
    book.active.append(["item_id", "amount"])
    book.active.append([1, 100])
    book.create_sheet("february").append(["item_id", "amount"])
    book["february"].append([2, 200])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def put(project, rel: str, data: bytes, bundle: int = 0) -> Path:
    source = [s for s in project.load()["sources"] if s["type"] == "files"][bundle]
    uploads.store(project, source, rel, io.BytesIO(data), len(data))
    return uploads.bundle_dir(project, source) / rel


ATTACHED = {
    "more/orders.csv": "order_id,customer_id,status\n1,10,paid\n2,11,\n".encode(),
    "month.xlsx": xlsx(),
    "규정.hwpx": hwpx("환불 규정 안내", "refund window is 14 days"),
    "travel.md": "출장비 정산은 5일 안에 한다.\n".encode(),
    "OrderService.java": b'class OrderService {\n    String password = "hunter22";\n}\n',
    "accounts.csv": b"id,password\n1,hunter22\n",
    "broken.parquet": b"PAR1 not really",
}


@pytest.fixture
def project(tmp_path):
    """A folder source and a bundle with a table and a document in it, synced."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "customers.csv").write_text("customer_id,name\n10,a\n11,b\n", encoding="utf-8")
    (data / "policy.md").write_text("환불 규정: 14일.\n", encoding="utf-8")
    project = Project(tmp_path / "project")
    project.init()
    project.save({"sources": [{"name": "base", "type": "folder", "path": str(data)}]})
    sources.add(project, "", "docs", kind="files")
    put(project, "sales.csv", b"sale_id,amount\n1,5\n2,7\n")
    put(project, "intro.md", "환불 안내 문서\n".encode())
    sync(project)
    return project


def snapshot(project) -> dict:
    """Everything the two builds must agree on, without chunk ids and the order of rows."""
    def unordered(sql):
        return sorted(rows(project, sql), key=repr)

    return {
        "tables": unordered("SELECT * FROM agents.tables"),
        "columns": unordered("SELECT * FROM agents.columns"),
        "chunks": unordered("SELECT source, path, start_line, end_line, content FROM docs.chunks"),
        "files": unordered("SELECT * FROM docs.files"),
        "skipped": unordered("SELECT * FROM agents.skipped"),
        "ledger": unordered("SELECT * FROM agents.uploads"),
        "root": unordered("SELECT section, content FROM agents.root"),
        "joins": unordered("SELECT * FROM agents.joins"),
        "search": {query: unordered(f"SELECT source, path, start_line, end_line, score, content "
                                    f"FROM docs.search('{query}')") for query in SEARCHES},
        "model": {name: unordered(f"SELECT * FROM model.\"{name}\"") for name, in rows(
            project, "SELECT table_name FROM information_schema.tables WHERE table_schema='model'")},
    }


def read_files(monkeypatch) -> list:
    """The files a sync opens from here on."""
    seen, original = [], ingest.Loader.file

    def file(self, source, path, rel, *args):
        seen.append((source, rel))
        original(self, source, path, rel, *args)

    monkeypatch.setattr(ingest.Loader, "file", file)
    return seen


def no_leftovers(project):
    assert not list(project.root.glob("warehouse.duckdb.building*"))


def test_quick_sync_equals_a_full_build(project, monkeypatch):
    for rel, data in ATTACHED.items():
        put(project, rel, data)
    opened, events = read_files(monkeypatch), []
    stats = sync(project, quick=True, progress=events.append)

    assert stats["quick"] is True
    assert sorted(opened) == sorted(("docs", rel) for rel in ATTACHED)  # nothing else is re-read
    assert [e["stage"] for e in events if e["stage"] not in ("load", "item")] == ["pinned", "model", "swap"]
    assert {(e["source"], e["total"]) for e in events if e["stage"] == "load"} == {("docs", len(ATTACHED))}
    files = {f["path"]: f for f in stats["files"]}
    assert set(files) == set(ATTACHED) and all(f["source"] == "docs" for f in files.values())
    assert {rel for rel, f in files.items() if f["state"] == "failed"} == {"broken.parquet"}
    assert files["broken.parquet"]["notes"][0].startswith("읽다가 오류")
    assert any("비밀값" in note for note in files["OrderService.java"]["notes"])
    assert rows(project, "SELECT path FROM docs.search('출장비 정산') LIMIT 1") == [["travel.md"]]
    assert "hunter22" not in repr(rows(project, "SELECT content FROM docs.chunks"))
    assert "password" not in {c for c, in rows(project, "SELECT column_name FROM agents.columns")}
    assert rows(project, "SELECT left_column, right_column, match_ratio, status FROM agents.joins") == [
        ["customer_id", "customer_id", 1.0, "inferred"]]
    no_leftovers(project)

    quick, joins = snapshot(project), rows(project, "SELECT count(*) FROM agents.joins")[0][0]
    full = sync(project)
    assert "quick" not in full and "files" not in full
    assert quick == snapshot(project)
    for key in ("tables", "docs", "metrics", "broken_metrics", "problems", "skipped", "model_errors",
                "skipped_by_reason"):
        assert stats[key] == full[key], key
    assert stats["joins"] == joins


def test_quick_sync_again_adds_nothing(project, monkeypatch):
    put(project, "travel.md", ATTACHED["travel.md"])
    sync(project, quick=True)
    before, opened = snapshot(project), read_files(monkeypatch)
    stats = sync(project, quick=True)
    assert stats["quick"] is True and stats["files"] == [] and opened == []
    assert snapshot(project) == before


def test_a_new_bundle_file_in_a_second_bundle_and_the_table_limit(project):
    config = project.load()
    config["sources"][1]["max_tables"] = 2
    project.save(config)
    sources.add(project, "", "other", kind="files")
    sync(project)
    put(project, "a.csv", b"x\n1\n")
    put(project, "b.csv", b"x\n1\n")  # the third table of `docs`
    put(project, "c.csv", b"x\n1\n", bundle=1)
    stats = sync(project, quick=True)
    assert stats["quick"] is True
    assert {(f["source"], f["path"], f["state"]) for f in stats["files"]} == {
        ("docs", "a.csv", "ready"), ("docs", "b.csv", "failed"), ("other", "c.csv", "ready")}
    assert rows(project, "SELECT reason FROM agents.skipped WHERE path = 'b.csv'") == [
        ["테이블 수 제한 초과(max_tables=2)"]]


def test_include_and_exclude_of_a_bundle_hold(project):
    config = project.load()
    config["sources"][1].update(include=["*.csv", "*.md"], exclude=["no*"])
    project.save(config)
    sync(project)
    put(project, "x.txt", b"x\n")
    sync(project, quick=True)
    put(project, "y.txt", b"y\n")
    put(project, "no.md", b"no\n")
    stats = sync(project, quick=True)
    assert stats["quick"] is True
    assert stats["files"] == [{"source": "docs", "path": "no.md", "state": "failed", "notes": ["excluded"]}]
    assert rows(project, "SELECT reason FROM agents.skipped WHERE path = '(include)'") == [
        ["include 에 맞지 않아 제외: 2개"]]


def newer(path: Path) -> None:
    later = time.time() + 5
    os.utime(path, (later, later))


def touch_project(project):
    newer(project.config_path)


def touch_overrides(project):
    newer(project.overrides)


def delete_file(project):
    (project.uploads / "docs" / "intro.md").unlink()


def change_size(project):
    (project.uploads / "docs" / "intro.md").write_text("바뀐 내용입니다\n", encoding="utf-8")


def change_time(project):
    newer(project.uploads / "docs" / "intro.md")


def delete_warehouse(project):
    project.warehouse.unlink()


def no_ledger(project):
    patch(project, lambda con: con.execute("DROP TABLE agents.uploads"))


def second_file_of_a_data_name(project):
    put(project, "sales.json", b'[{"sale_id": 3}]')  # sales.csv must be renamed


@pytest.mark.parametrize("change", [touch_project, touch_overrides, delete_file, change_size, change_time,
                                    delete_warehouse, no_ledger, second_file_of_a_data_name])
def test_quick_falls_back_to_a_full_build(project, monkeypatch, change):
    change(project)
    put(project, "travel.md", ATTACHED["travel.md"])
    opened, events = read_files(monkeypatch), []
    stats = sync(project, quick=True, progress=events.append)
    assert stats["quick"] is False
    assert "reused_files" in stats  # the full build, which takes over what did not change
    assert ("docs", "travel.md") in opened
    assert {e["source"] for e in events if e["stage"] == "pull"} == {"base", "docs"}
    assert {"source": "docs", "path": "travel.md", "state": "ready", "notes": []} in stats["files"]
    no_leftovers(project)


def test_a_new_pair_of_data_files_needs_no_full_build(project):
    put(project, "p.csv", b"x\n1\n")
    put(project, "p.json", b'[{"x": 1}]')
    assert sync(project, quick=True)["quick"] is True
    assert {origin for origin, in rows(project, "SELECT origin FROM agents.tables WHERE source = 'docs'")} == {
        "sales.csv", "p.csv", "p.json"}


def test_failure_after_the_copy_keeps_the_old_warehouse(project, monkeypatch):
    put(project, "travel.md", ATTACHED["travel.md"])
    before = project.warehouse.read_bytes()

    def broken(con, only=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(model, "profile", broken)
    with pytest.raises(RuntimeError, match="boom"):
        sync(project, quick=True)
    assert project.warehouse.read_bytes() == before
    no_leftovers(project)


def test_strict_quick_sync_keeps_the_old_warehouse(project):
    config = project.load()
    config["sources"].append({"name": "gone", "type": "folder", "path": str(project.root / "none")})
    project.save(config)
    # Only a first sync can publish partial data. A later disconnection protects the old index.
    project.warehouse.unlink()
    assert sync(project)["failed_sources"] == ["gone"]
    put(project, "travel.md", ATTACHED["travel.md"])
    before = project.warehouse.read_bytes()
    with pytest.raises(SystemExit, match="--strict"):
        sync(project, quick=True, strict=True)
    assert project.warehouse.read_bytes() == before
    no_leftovers(project)


def test_patch_swaps_in_what_change_did(project):
    stale = project.root / "warehouse.duckdb.building.wal"  # of an interrupted sync
    stale.write_bytes(b"not a log")

    def change(con):
        con.execute("CREATE TABLE agents.extra AS SELECT 1 AS x")
        return "done"

    assert patch(project, change) == "done"
    assert rows(project, "SELECT x FROM agents.extra") == [[1]]
    no_leftovers(project)


@pytest.mark.parametrize("error", [RuntimeError, SystemExit, KeyboardInterrupt, duckdb.Error])
def test_a_failed_patch_leaves_the_old_warehouse(project, error):
    before = project.warehouse.read_bytes()

    def change(con):
        con.execute("DELETE FROM docs.chunks")
        raise error("no")

    with pytest.raises(error):
        patch(project, change)
    assert project.warehouse.read_bytes() == before
    no_leftovers(project)


def test_patch_and_sync_refuse_while_the_other_holds_the_lock(project):
    with open(project.root / "warehouse.duckdb.lock", "a+") as held:
        osdep.lock(held)
        try:
            with pytest.raises(model.Busy, match="다른 sync"):
                patch(project, lambda con: pytest.fail("not run"))
            for quick in (False, True):
                with pytest.raises(SystemExit, match="다른 sync"):
                    sync(project, quick=quick)
        finally:
            osdep.unlock(held)


def test_patch_says_when_the_warehouse_cannot_be_replaced(project, monkeypatch):
    def held(*args, **kwargs):
        raise PermissionError("held")

    monkeypatch.setattr(osdep, "replace", held)
    with pytest.raises(model.Busy, match="다른 프로그램"):
        patch(project, lambda con: None)
    no_leftovers(project)
    with pytest.raises(SystemExit, match="다른 프로그램"):
        sync(project, quick=True)
    no_leftovers(project)


def test_index_chunks_can_add_to_a_built_index(project):
    def change(con):
        last = con.execute("SELECT max(chunk_id) FROM docs.chunks").fetchone()[0]
        con.execute("INSERT INTO docs.chunks VALUES (?, 'wiki', '용어.md', 1, 1, '순매출 정의')", [last + 1])
        model.index_chunks(con, last)

    patch(project, change)
    assert rows(project, "SELECT path FROM docs.search('순매출') LIMIT 1") == [["용어.md"]]
    assert rows(project, "SELECT count(*) FROM (SELECT term, chunk_id FROM docs.terms GROUP BY ALL "
                         "HAVING count(*) > 1)") == [[0]]


def test_cli_quick_sync_end_to_end(project):
    put(project, "travel.md", ATTACHED["travel.md"])
    done = subprocess.run([sys.executable, "-m", "askdb", "sync", str(project.root), "--quick", "--progress"],
                          capture_output=True, text=True, encoding="utf-8", timeout=120,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert done.returncode == 0, done.stderr
    events = [json.loads(line) for line in done.stdout.splitlines()]
    events = [e for e in events if e["stage"] != "item"]  # names: test_sync_item.py
    assert [e["stage"] for e in events] == ["pinned", "load", "load", "model", "swap", "done"]
    assert events[1] == {"stage": "load", "source": "docs", "done": 0, "total": 1}
    stats = events[-1]["stats"]
    assert stats["quick"] is True
    assert stats["files"] == [{"source": "docs", "path": "travel.md", "state": "ready", "notes": []}]
    assert rows(project, "SELECT path FROM docs.search('출장비 정산') LIMIT 1") == [["travel.md"]]


def first_attachment(tmp_path):
    """A synced project with a folder source and no bundle yet."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "policy.md").write_text("환불 규정: 14일.\n", encoding="utf-8")
    project = Project(tmp_path / "project")
    project.init()
    project.save({"sources": [{"name": "base", "type": "folder", "path": str(data)}]})
    sync(project)
    return project


def test_the_bundle_of_a_first_attachment_needs_no_full_build(tmp_path):
    project = first_attachment(tmp_path)
    sources.add_bundle_in_step(project, "docs")
    put(project, "intro.md", "환불 안내 문서\n".encode())
    stats = sync(project, quick=True)
    assert stats["quick"] is True and [f["path"] for f in stats["files"]] == ["intro.md"]
    appended = snapshot(project)
    sync(project)
    assert snapshot(project) == appended


def test_a_warehouse_already_behind_the_config_stays_so(tmp_path):
    project = first_attachment(tmp_path)
    later = project.warehouse.stat().st_mtime_ns + 10**9
    os.utime(project.config_path, ns=(later, later))  # a source changed since the build
    sources.add_bundle_in_step(project, "docs")
    put(project, "intro.md", "환불 안내 문서\n".encode())
    assert sync(project, quick=True)["quick"] is False


def test_sync_detail_distinguishes_read_reused_excluded_and_untouched(project):
    from askdb import sync_detail

    report = sync_detail.page(project)
    import gzip
    assert b"\r" not in gzip.decompress((project.local / sync_detail.FILE).read_bytes())
    assert report["counts"] == {"ready": 4}
    assert sync_detail.page(project, source="docs")["matched"] == 2
    assert "환불 규정" not in json.dumps(report, ensure_ascii=False)
    sync(project)
    assert sync_detail.page(project, state="reused")["matched"] == 4
    put(project, "추가.md", "본문을 목록에 저장하지 마세요".encode())
    assert sync(project, quick=True)["quick"]
    latest = sync_detail.page(project)
    assert latest["mode"] == "quick" and latest["matched"] == 1 and latest["rows"][0]["path"] == "추가.md"
    assert "본문을" not in str(latest)
    sync(project, only=["base"])
    latest = sync_detail.page(project)
    assert latest["retained"] == ["docs"] and latest["matched"] == 2
    assert sync_detail.page(project, source="docs")["matched"] == 0


def test_sync_detail_matches_paths_failures_and_paging(tmp_path):
    from askdb import sync_detail

    data = tmp_path / "files"
    data.mkdir()
    for i in range(55):
        (data / f"doc{i:02}.txt").write_text("sensitive text never included")
    (data / "manual.md").write_text("out of scope")
    (data / "skip.txt").write_text("excluded file")
    (data / "bad.xlsx").write_bytes(b"not a spreadsheet")
    p = Project(tmp_path / "p")
    p.init()
    p.save({"sources": [{"name": "sample", "type": "folder", "path": str(data),
                         "include": ["*.xlsx", "*.txt"], "exclude": ["skip.txt"]}]})
    assert not sync_detail.page(p)["available"]
    sync(p)
    report = sync_detail.page(p)
    assert report["counts"] == {"ready": 55, "excluded": 2, "failed": 1}
    assert len(report["rows"]) == 50 and len(sync_detail.page(p, offset=50)["rows"]) == 8
    assert sync_detail.page(p, query="MANUAL")["rows"][0]["state"] == "excluded"
    assert sync_detail.page(p, state="failed")["rows"][0]["reason"]
    assert "sensitive text" not in str(report)
    (p.local / sync_detail.FILE).write_bytes(b"broken")
    assert not sync_detail.page(p)["available"]


def test_future_exclusion_is_one_exact_path_across_builds_and_can_be_undone(project):
    from askdb import sync_detail
    name = "문서[2].md"
    # Put a literal bracket in a local filename. The upload dialog normally sanitizes it.
    folder = put(project, "문서2.md", b"nearby file").parent
    original = folder / name
    original.write_bytes(b"original file")
    (folder / "other").mkdir()
    (folder / "other" / name).write_bytes(b"same name")
    sync(project)
    sync_detail.change(project, "docs", name, True)
    sync_detail.change(project, "docs", name, True)
    assert sync_detail.page(project, state="future")["matched"] == 1
    for options in ({"quick": True}, {}, {"only": ["docs"]}, {"full": True}):
        sync(project, **options)
        got = {r[0] for r in rows(project, "select path from docs.files where source='docs'")}
        assert name not in got and {"문서2.md", "other/" + name} <= got
        assert original.read_bytes() == b"original file"
    assert sync_detail.page(project, state="excluded")["rows"][0]["path"] == name
    sync(project, quick=True)
    assert sync_detail.page(project, state="future")["rows"][0]["path"] == name
    sync_detail.change(project, "docs", name, False)
    sync(project)
    assert [name] in rows(project, "select path from docs.files where source='docs'")
    assert not sync_detail.page(project, state="future")["rows"]


def test_exclusion_rejects_unknown_files_and_preserves_existing_rules(project):
    from askdb import sync_detail
    for source, rel in [("base", "intro.md"), ("docs", "../outside"), ("docs", "*.md")]:
        with pytest.raises(ValueError):
            sync_detail.change(project, source, rel, True)
    sync_detail.change(project, "docs", "intro.md", True)
    sync_detail.change(project, "docs", "intro.md", False)
    assert "sync_excluded" not in project.load()["sources"][1]


def test_an_ambiguous_new_parent_withdraws_a_previously_inferred_join(project):
    put(project, "orders.csv", b"order_id,customer_id\n1,10\n2,11\n3,11\n")
    match = ("SELECT left_column, right_table, status FROM agents.joins "
             "WHERE left_table='model.docs__orders'")
    assert sync(project, quick=True)["quick"]
    assert rows(project, match) == [["customer_id", "model.base__customers", "inferred"]]
    put(project, "customers.csv", b"customer_id,account\n10,a\n11,b\n12,c\n")
    assert sync(project, quick=True)["quick"]
    assert rows(project, match) == []
    quick = snapshot(project)
    sync(project, full=True)
    assert quick == snapshot(project)
