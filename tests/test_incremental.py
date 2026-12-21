"""A build that reuses the last one equals a build from nothing (docs/design-incremental-sync.md)."""
import random

import duckdb
import openpyxl
import pytest

from askdb import ingest, model, reuse, sources
from askdb.config import Project
from askdb.db import run_query

from test_sync_item import held, quickly, skipped  # noqa: F401  (`held` is a fixture)

WORDS = ["매출", "환불", "주문", "고객", "alpha", "beta", "report"]


def words(rng, n):
    return " ".join(rng.choice(WORDS) + str(rng.randrange(20)) for _ in range(n))


def write(rng, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".csv":
        rows = ["order_id,customer_id,amount,token_note,password"]
        rows += [f"{i},{rng.randrange(5)},{rng.randrange(100)},{words(rng, 2)},x" for i in range(rng.randrange(1, 9))]
        path.write_text("\n".join(rows), encoding="utf-8")
    elif path.suffix == ".xlsx":
        book = openpyxl.Workbook()
        book.active.append(["id", "name"])
        for i in range(rng.randrange(0, 5)):
            book.active.append([i, words(rng, 1)])
        book.save(path)
    elif path.suffix == ".json":
        path.write_text('[{"id": %d, "name": "%s"}]' % (rng.randrange(9), words(rng, 1)), encoding="utf-8")
    else:
        body = "\n".join(words(rng, 6) for _ in range(rng.randrange(1, 120)))
        path.write_text(body + ("\nkey sk-" + "a1" * 15 if rng.random() < .2 else ""), encoding="utf-8")


def contents(project) -> dict:
    """Everything a question can read, without the numbering of chunks and the order of rows."""
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        out = {}
        names = con.execute("SELECT table_schema, table_name FROM information_schema.tables").fetchall()
        for schema, table in names:
            if table in ("ingest_cache", "join_cache", "chunks", "terms"):
                continue
            out[f"{schema}.{table}"] = sorted(map(repr, con.execute(f'SELECT * FROM {schema}."{table}"').fetchall()))
        out["chunks"] = sorted(con.execute("SELECT source, path, start_line, end_line, content FROM docs.chunks"
                                           ).fetchall())
        out["terms"] = sorted(con.execute(
            "SELECT term, source, path, start_line, tf FROM docs.terms JOIN docs.chunks USING (chunk_id)").fetchall())
        assert con.execute("SELECT count(*) = count(DISTINCT chunk_id) FROM docs.chunks").fetchone()[0]
        return out
    finally:
        con.close()


def same_as_full(project):
    incremental = model.sync(project)
    held = contents(project)
    full = model.sync(project, full=True)
    assert full.pop("reused_files") == 0
    reused = incremental.pop("reused_files")
    assert incremental.pop("reading")["listed"] == full.pop("reading")["listed"]
    if incremental.pop("unchanged", False):
        incremental.pop("note")
    assert incremental == full
    assert held == contents(project)
    return reused


@pytest.fixture
def shop(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    project = Project(tmp_path / "shop")
    project.root.mkdir()
    project.config_path.write_text("name: shop\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name="data")
    return project, data


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_changes_equal_a_full_build(shop, seed):
    project, data = shop
    rng = random.Random(seed)
    names = ["a.csv", "a.json", "b.csv", "sub/a.csv", "sub/c.xlsx", "n.md", "sub/n.txt", "o.md", "d.json", "x y.csv"]
    for name in names[:6]:
        write(rng, data / name)
    model.sync(project)
    reused = 0
    for _ in range(8):
        for _ in range(rng.randrange(1, 4)):
            have = [p for p in data.rglob("*") if p.is_file()]
            what = rng.choice(["add", "change", "delete", "rename"]) if have else "add"
            if what == "add":
                write(rng, data / rng.choice(names))
            elif what == "change":
                write(rng, rng.choice(have))
            elif what == "delete":
                rng.choice(have).unlink()
            else:
                old = rng.choice(have)
                old.rename(old.with_name(f"r{rng.randrange(5)}{old.suffix}"))
        if not any(p.is_file() for p in data.rglob("*")):
            write(rng, data / "n.md")
        reused += same_as_full(project)
    assert reused > 0


def test_settings_and_models_are_read_again(shop):
    project, data = shop
    rng = random.Random(0)
    for name in ("a.csv", "b.csv", "n.md"):
        write(rng, data / name)
    model.sync(project)
    assert same_as_full(project) == 3

    config = project.load()
    config["sources"][0]["drop_columns"] = ["amount"]
    project.save(config)
    assert model.sync(project)["reused_files"] == 0
    assert same_as_full(project) == 3

    project.overrides.write_text("rules: [환불 제외]\n", encoding="utf-8")
    assert same_as_full(project) == 3

    # A model that writes into what was loaded: that table and text are read again, not doubled.
    (project.models / "x.sql").write_text(
        "INSERT INTO raw.data__a SELECT * FROM raw.data__a; UPDATE docs.chunks SET content = content || ' z';",
        encoding="utf-8")
    model.sync(project)
    assert same_as_full(project) == 1  # only b.csv is as it was read


def test_a_damaged_or_older_warehouse_is_not_used(shop, monkeypatch):
    project, data = shop
    write(random.Random(0), data / "a.csv")
    model.sync(project)
    from askdb import readers

    monkeypatch.setattr(readers, "version", lambda name: "newer")  # a new reader for every kind (CORE)
    assert model.sync(project)["reused_files"] == 0
    project.warehouse.write_bytes(b"not a database")
    assert model.sync(project)["reused_files"] == 0


def test_a_reuse_that_goes_wrong_builds_everything(shop, monkeypatch):
    project, data = shop
    write(random.Random(0), data / "a.csv")
    model.sync(project)

    def broken(*args):
        raise reuse.Failed("half way")

    monkeypatch.setattr(reuse.Cache, "_replay", broken)
    assert model.sync(project)["reused_files"] == 0
    assert not project.warehouse.with_name("warehouse.duckdb.building").exists()


def test_an_interrupted_build_leaves_the_last_one(shop, monkeypatch):
    project, data = shop
    write(random.Random(0), data / "a.csv")
    model.sync(project)
    held = contents(project)
    write(random.Random(1), data / "a.csv")

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(model, "write_agents", stop)
        with pytest.raises(KeyboardInterrupt):
            model.sync(project)
    assert contents(project) == held
    same_as_full(project)


def test_sheet_names_that_look_like_numbered_names(shop):
    project, data = shop
    book = openpyxl.Workbook()
    book.active.title = "a"
    for i, title in enumerate(["a", "A ", "a_2"]):
        sheet = book.active if not i else book.create_sheet(title)
        sheet.append(["v"])
        sheet.append([i])
    book.save(data / "s.xlsx")
    model.sync(project)
    assert same_as_full(project) == 1


def test_a_table_whose_name_moved_is_read_again(shop):
    """drop_columns may name the table: a file whose table gets another name is not taken over."""
    project, data = shop
    write(random.Random(0), data / "s__t.csv")
    config = project.load()
    config["sources"][0]["drop_columns"] = ["data__s__t.amount"]
    project.save(config)
    model.sync(project)
    book = openpyxl.Workbook()  # walked first: its sheet takes the name data__s__t
    book.active.title = "t"
    book.active.append(["v"])
    book.active.append([1])
    book.save(data / "s.xlsx")
    same_as_full(project)
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        assert "amount" in [r[0] for r in con.execute("DESCRIBE raw.data__s__t_2").fetchall()]
    finally:
        con.close()


def test_files_that_are_not_read_are_not_hashed(shop, monkeypatch):
    """Pictures, videos and unsupported or oversized files were never opened; reuse must not open them."""
    project, data = shop
    write(random.Random(0), data / "a.csv")
    (data / "p.png").write_bytes(b"\x89PNG")
    (data / "big.zip").write_bytes(b"PK")
    opened = []
    real = ingest.read_within
    monkeypatch.setattr(ingest, "read_within", lambda path, *a: opened.append(path.name) or real(path, *a))
    model.sync(project)
    model.sync(project)
    assert set(opened) == {"a.csv"}
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        assert con.execute("SELECT path FROM docs.media").fetchall() == [("p.png",)]
    finally:
        con.close()


def test_a_read_that_ran_out_of_time_is_tried_again(shop, monkeypatch, inline):
    from askdb import extract

    project, data = shop
    (data / "r.pdf").write_bytes(b"%PDF-1.4 whatever")
    with monkeypatch.context() as patch:
        patch.setattr(extract, "text_of", lambda path, step=None: (_ for _ in ()).throw(extract.Unreadable("시간 초과(60초)")))
        model.sync(project)
    monkeypatch.setattr(extract, "text_of", lambda path, step=None: ("보고서 본문", []))
    assert model.sync(project)["reused_files"] == 0
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        assert con.execute("SELECT content FROM docs.chunks WHERE path = 'r.pdf'").fetchall() == [("보고서 본문",)]
    finally:
        con.close()


def test_a_file_whose_columns_changed_is_loaded_as_it_is_now(shop):
    """The old warehouse is attached while files are read: its table of the same name must not
    lend its columns to the new one."""
    project, data = shop
    write(random.Random(0), data / "a.csv")
    model.sync(project)
    (data / "a.csv").write_text("id,name\n1,kim\n", encoding="utf-8")
    stats = model.sync(project)
    assert stats["skipped"] == 0, stats["skipped_by_reason"]
    same_as_full(project)


def test_a_read_that_hangs_is_skipped_and_nothing_is_taken_over_for_it(shop, monkeypatch, held):
    """A file read and cached before, whose read now never returns: the sync goes on, the file is
    listed, and what was read from it last time is not brought back."""
    project, data = shop
    (data / "a.md").write_text("stays\n", encoding="utf-8")
    (data / "stuck.md").write_text("read once\n", encoding="utf-8")
    model.sync(project)
    quickly(monkeypatch, READ_STALL=0.3)
    held("stuck.md")
    stats = model.sync(project)
    assert stats["reused_files"] == 1
    assert skipped(project)["stuck.md"].startswith("읽는 중 응답 없음")
    assert run_query(project.warehouse, "SELECT DISTINCT path FROM docs.chunks")["rows"] == [["a.md"]]


def test_a_workbook_is_closed_after_it_was_read(shop, monkeypatch, inline):
    """Read-only mode keeps the file open until closed; on Windows it then cannot be changed."""
    project, data = shop
    write(random.Random(0), data / "a.xlsx")
    books, real = [], openpyxl.load_workbook

    def watched(*args, **kwargs):
        books.append(real(*args, **kwargs))
        return books[-1]

    monkeypatch.setattr(openpyxl, "load_workbook", watched)
    model.sync(project)
    assert books and all(book._archive.fp is None for book in books)


@pytest.fixture
def eager(monkeypatch):
    """A file written a moment ago has its stat remembered too."""
    monkeypatch.setattr(reuse, "RACY_NS", -10**12)


def opened_by(monkeypatch):
    """Names of the files read: text by `read_within`, documents by the reader's check."""
    from askdb import isolate

    opened, real, check = [], ingest.read_within, isolate.Reader.check
    monkeypatch.setattr(ingest, "read_within", lambda path, *a: opened.append(path.name) or real(path, *a))
    monkeypatch.setattr(isolate.Reader, "check", lambda self, path, *a: opened.append(path.name) or check(self, path, *a))
    return opened


def test_nothing_changed_keeps_the_warehouse_and_reads_nothing(shop, monkeypatch, eager):
    project, data = shop
    rng = random.Random(0)
    for name in ("a.csv", "n.md", "sub/c.xlsx"):
        write(rng, data / name)
    (data / "p.png").write_bytes(b"\x89PNG")
    first = model.sync(project)
    before = project.warehouse.stat()
    was = contents(project)
    opened = opened_by(monkeypatch)
    again = model.sync(project)
    assert again["unchanged"] and again["reused_files"] == 4 and not opened  # the picture too
    assert project.warehouse.stat().st_ino == before.st_ino
    assert {k: again[k] for k in ("tables", "docs", "joins", "skipped")} == {
        k: first[k] for k in ("tables", "docs", "joins", "skipped")}
    assert contents(project) == was
    assert "unchanged" not in model.sync(project, full=True) and len(opened) == 3
    same_as_full(project)


@pytest.mark.parametrize("what", ["change", "same size and time", "delete", "add", "picture", "rules", "model",
                                  "wiki", "patched"])
def test_anything_that_changed_is_built(shop, what, eager):
    import os

    project, data = shop
    (data / "a.md").write_text("alpha one\n", encoding="utf-8")
    (data / "b.csv").write_text("id,v\n1,2\n", encoding="utf-8")
    model.sync(project)
    if what == "change":
        (data / "a.md").write_text("alpha two, longer\n", encoding="utf-8")
    elif what == "same size and time":  # a tool that puts the old time back
        old = (data / "a.md").stat()
        (data / "a.md").write_text("alpha two\n", encoding="utf-8")
        os.utime(data / "a.md", ns=(old.st_atime_ns, old.st_mtime_ns))
    elif what == "delete":
        (data / "a.md").unlink()
    elif what == "add":
        (data / "c.md").write_text("new\n", encoding="utf-8")
    elif what == "picture":
        (data / "p.png").write_bytes(b"\x89PNG")
    elif what == "rules":
        project.overrides.write_text("rules: [환불 제외]\n", encoding="utf-8")
    elif what == "model":
        (project.models / "x.sql").write_text("CREATE TABLE model.x AS SELECT 1 AS v;", encoding="utf-8")
    elif what == "wiki":
        (project.wiki / "index.md").parent.mkdir(parents=True, exist_ok=True)
        (project.wiki / "index.md").write_text("# 목차\n\n본문\n", encoding="utf-8")
    else:
        model.patch(project, lambda con: con.execute("DELETE FROM docs.chunks"))
    stats = model.sync(project)
    assert "unchanged" not in stats
    same_as_full(project)


def test_a_repository_is_read_only_where_it_changed(tmp_path, monkeypatch, eager):
    from gitfix import Remote

    origin = Remote(tmp_path)
    origin.commit({"a.md": "alpha\n", "b.csv": "id,v\n1,2\n", "c.md": "gamma\n"})
    origin.push()
    project = Project(tmp_path / "shop")
    project.root.mkdir()
    project.config_path.write_text(
        f"name: shop\nsources:\n- {{name: repo, type: github, url: '{origin.url}', dir: repo}}\n",
        encoding="utf-8")
    project.load_overrides()
    model.sync(project)
    opened = opened_by(monkeypatch)
    assert model.sync(project)["unchanged"] and not opened
    origin.commit({"a.md": "alpha changed\n", "d.md": "delta\n", "c.md": None})
    origin.push()
    stats = model.sync(project)
    assert sorted(opened) == ["a.md", "d.md"] and stats["reused_files"] == 1
    same_as_full(project)
    del opened[:]
    assert model.sync(project)["unchanged"] and not opened
    # a work tree edited behind git's back is what is read, as a full build reads it
    (project.repos / "repo" / "a.md").write_text("edited here\n", encoding="utf-8")
    assert "unchanged" not in model.sync(project, pull=False)
    assert opened == ["a.md"]


def test_the_day_of_the_last_sync_moves_when_the_warehouse_is_kept(shop, monkeypatch, eager):
    import datetime
    import types

    project, data = shop
    (data / "a.md").write_text("alpha\n", encoding="utf-8")
    model.sync(project)

    class Later(datetime.date):
        @classmethod
        def today(cls):
            return datetime.date(2031, 1, 2)

    monkeypatch.setattr(model, "dt", types.SimpleNamespace(date=Later, datetime=datetime.datetime))
    assert model.sync(project)["unchanged"]
    assert "마지막 sync 2031-01-02." in contents(project)["agents.root"][0]
    same_as_full(project)
    assert model.sync(project)["unchanged"]  # still known after the day was written


def test_mails_and_encrypted_files_are_kept_and_built_again(shop, eager):
    from test_mail import eml_file

    project, data = shop
    eml_file(data / "a.eml")
    eml_file(data / "b.eml", html=True)
    (data / "locked.xlsx").write_bytes(bytes(range(256)) * 20)
    first = model.sync(project)
    was = contents(project)
    assert len(was["raw.data__mails"]) == 2
    assert any("locked.xlsx" in s for s in was["agents.skipped"])
    again = model.sync(project)
    assert again["unchanged"] and again["skipped"] == first["skipped"]
    assert contents(project) == was
    (data / "n.md").write_text("alpha\n", encoding="utf-8")  # built again, the mails taken over
    assert same_as_full(project) >= 2
    eml_file(data / "b.eml", attachment=b"a,b\n3,4\n5,6\n")
    model.sync(project, full=False)
    assert len(contents(project)["raw.data__mails"]) == 2
    same_as_full(project)
    (data / "a.eml").unlink()
    assert "unchanged" not in model.sync(project)
    assert len(contents(project)["raw.data__mails"]) == 1


def test_a_narrowed_copy_follows_the_warehouse(tmp_path, eager):
    from askdb import scoped

    for name in ("sales", "staff"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.md").write_text(f"{name} old\n", encoding="utf-8")
    project = Project(tmp_path / "p")
    project.root.mkdir()
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    for name in ("sales", "staff"):
        sources.add(project, str(tmp_path / name), name=name)

    def seen():
        where = scoped.narrowed(project, ["sales"]).warehouse
        return run_query(where, "SELECT content FROM docs.chunks ORDER BY 1", max_rows=10)["rows"]

    model.sync(project)
    assert seen() == [["sales old"]]
    assert model.sync(project)["unchanged"] and seen() == [["sales old"]]
    (tmp_path / "sales" / "sales.md").write_text("sales new, longer\n", encoding="utf-8")
    assert "unchanged" not in model.sync(project)
    assert seen() == [["sales new, longer"]]
