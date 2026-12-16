"""A sync reads only what changed: every kind of file, failures included (docs/design-incremental-sync.md)."""
import builtins
import collections
import io
import os
import sqlite3
import unicodedata
import zipfile
from pathlib import Path

import openpyxl
import pytest

from askdb import ingest, isolate, model, readers, reuse, sources
from askdb.config import Project

# Every kind of file includes a real PDF; pypdf is the optional `docs` extra (not in the test job's install).
pytest.importorskip("pypdf")

import imgsynth  # noqa: E402
import specpdf  # noqa: E402
from test_mail import eml_file, msg_file  # noqa: E402

NFD = unicodedata.normalize("NFD", "회의록.md")
NFC = unicodedata.normalize("NFC", "보고서.md")


def docx(path, text):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.'
                   'openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                   f'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')


def fill(data: Path) -> None:
    """One file of every kind a folder may hold, the unreadable ones too."""
    (data / "a.csv").write_text("id,v\n1,2\n3,4\n", encoding="utf-8")
    book = openpyxl.Workbook()
    book.active.append(["id", "name"])
    book.active.append([1, "kim"])
    book.save(data / "b.xlsx")
    docx(data / "c.docx", "문서 본문 hello")
    imgsynth.pptx(data / "d.pptx", [[("p.png", b"\x89PNG\r\n\x1a\n")]])
    specpdf.build(data / "spec.pdf")
    (data / "f.html").write_text("<html><body><h1>제목</h1><p>본문</p></body></html>", encoding="utf-8")
    eml_file(data / "g.eml")
    msg_file(data / "h.msg")
    (data / "i.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    (data / "j.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>WORD</text></svg>', encoding="utf-8")
    (data / "empty.txt").write_bytes(b"")
    (data / "empty.pdf").write_bytes(b"")
    (data / "broken.pdf").write_bytes(b"%PDF-1.4 garbage garbage")
    (data / "locked.xlsx").write_bytes(bytes(range(256)) * 20)
    (data / "big.md").write_text("x" * (ingest.MAX_TEXT + 10), encoding="utf-8")
    with zipfile.ZipFile(data / "arc.zip", "w") as z:
        z.writestr("in.md", "inside")
    (data / "excl").mkdir()
    (data / "excl" / "e.md").write_text("excluded", encoding="utf-8")
    (data / NFD).write_text("한글 이름 NFD", encoding="utf-8")
    (data / NFC).write_text("한글 이름 NFC", encoding="utf-8")
    (data / "Case.MD").write_text("upper case extension", encoding="utf-8")
    (data / "touched.md").write_text("same content", encoding="utf-8")
    (data / "n.json").write_text('{"k": 1}', encoding="utf-8")
    (data / "rows.json").write_text('[{"a": 1}]', encoding="utf-8")
    con = sqlite3.connect(data / "s.db")
    con.execute("CREATE TABLE t (a)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()


@pytest.fixture
def world(tmp_path, monkeypatch, inline):
    monkeypatch.setattr(reuse, "RACY_NS", -10**12)  # a file written a moment ago has its stat remembered too
    data = tmp_path / "data"
    data.mkdir()
    fill(data)
    project = Project(tmp_path / "p")
    project.root.mkdir()
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name="data")
    text = project.config_path.read_text(encoding="utf-8")
    project.config_path.write_text(text.replace("name: data", "name: data\n  exclude: ['excl/*']", 1),
                                   encoding="utf-8")
    return project, data


class Spy:
    """What a sync opened under the data folder and what it handed to a reader."""

    def __init__(self, monkeypatch, data: Path):
        self.root = os.path.realpath(data)
        self.parsed, self.opened, self.hashed = collections.Counter(), collections.Counter(), collections.Counter()
        real_open, real_file, real_within, real_check = (builtins.open, ingest.Loader.file, ingest.read_within,
                                                         isolate.Reader.check)
        spy = self

        def opening(file, *args, **kwargs):
            try:
                where = os.path.realpath(os.fspath(file))
                if isinstance(where, str) and where.startswith(spy.root + os.sep):
                    spy.opened[unicodedata.normalize("NFC", os.path.relpath(where, spy.root))] += 1
            except TypeError:
                pass
            return real_open(file, *args, **kwargs)

        def parsing(self, source, path, rel, *args, **kwargs):
            spy.parsed[unicodedata.normalize("NFC", rel)] += 1
            return real_file(self, source, path, rel, *args, **kwargs)

        def within(path, *args, **kwargs):
            spy.hashed[unicodedata.normalize("NFC", path.name)] += 1
            return real_within(path, *args, **kwargs)

        def check(self, path, *args, **kwargs):
            spy.hashed[unicodedata.normalize("NFC", path.name)] += 1
            return real_check(self, path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", opening)
        monkeypatch.setattr(io, "open", opening)
        monkeypatch.setattr(ingest.Loader, "file", parsing)
        monkeypatch.setattr(ingest, "read_within", within)
        monkeypatch.setattr(isolate.Reader, "check", check)

    def clear(self):
        for found in (self.parsed, self.opened, self.hashed):
            found.clear()


def test_a_second_sync_of_nothing_changed_opens_no_file_of_any_kind(world, monkeypatch):
    project, data = world
    first = model.sync(project)
    spy = Spy(monkeypatch, data)
    again = model.sync(project)
    assert not spy.parsed and not spy.hashed and not spy.opened, (spy.parsed, spy.hashed, spy.opened)
    assert again["unchanged"] and again["skipped"] == first["skipped"]
    counted = again["reading"]
    assert counted["read"] == counted["same_content"] == counted["bytes_read"] == counted["failed_retried"] == 0
    assert counted["listed"] == first["reading"]["listed"] == 24 and counted["excluded"] == 1
    # broken.pdf, empty.pdf and locked.xlsx: known to be unreadable, not opened, still told
    assert counted["unreadable"] == counted["unreadable_known"] == 3
    assert counted["unchanged"] == 24 - 1 - 3
    assert first["reading"]["read"] == 24 - 1 - 2  # empty.pdf and locked.xlsx are judged by their header
    assert model.sync(project)["unchanged"] and not spy.opened


def test_a_touched_file_with_the_same_bytes_is_hashed_but_not_parsed(world, monkeypatch):
    project, data = world
    model.sync(project)
    os.utime(data / "touched.md", ns=(1, 1_700_000_000_000_000_000))
    os.utime(data / "c.docx")
    spy = Spy(monkeypatch, data)
    stats = model.sync(project)
    assert sorted(spy.hashed) == ["c.docx", "touched.md"] and not spy.parsed
    assert stats["reading"]["same_content"] == 2 and stats["reading"]["read"] == 0
    assert stats["unchanged"]  # the same bytes make the same warehouse
    spy.clear()
    model.sync(project)  # the new stat is remembered
    assert not spy.opened


def test_a_changed_file_alone_is_read_again(world, monkeypatch):
    project, data = world
    model.sync(project)
    (data / "a.csv").write_text("id,v\n1,2\n3,5\n9,9\n", encoding="utf-8")
    (data / "i.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 300)
    spy = Spy(monkeypatch, data)
    stats = model.sync(project)
    assert sorted(spy.parsed) == ["a.csv", "i.png"]
    assert stats["reading"]["read"] == 2 and "unchanged" not in stats


def test_a_file_that_failed_is_not_tried_again_until_it_changes(world, monkeypatch):
    project, data = world
    model.sync(project)
    spy = Spy(monkeypatch, data)
    model.sync(project)
    assert not spy.opened
    (data / "broken.pdf").write_bytes(b"%PDF-1.4 still garbage, longer")
    stats = model.sync(project)
    assert set(spy.parsed) == {"broken.pdf"} and stats["reading"]["unreadable_known"] == 2
    spy.clear()
    model.sync(project)
    assert not spy.opened
    # 다시 시도: the person asks for it
    isolate.Memory(project.local / isolate.MEMORY_FILE).forget("data", "broken.pdf")
    model.sync(project)
    assert set(spy.parsed) == {"broken.pdf"}


def test_a_failure_that_may_pass_is_tried_again(world, monkeypatch):
    """Held open by another program: tried on the next sync, and counted so."""
    project, data = world
    model.sync(project)
    (data / "a.csv").write_text("id,v\n7,7\n", encoding="utf-8")
    real = ingest.Loader.csv

    def held(self, table, source, path, rel):
        self.skipped.append({"source": source, "path": rel, "reason": isolate.LOCKED_BY_OTHER})

    monkeypatch.setattr(ingest.Loader, "csv", held)
    assert model.sync(project)["reading"]["failed_retried"] == 1
    monkeypatch.setattr(ingest.Loader, "csv", real)
    spy = Spy(monkeypatch, data)
    model.sync(project)
    assert set(spy.parsed) == {"a.csv"}


def test_a_new_reader_reads_only_its_own_kind_again(world, monkeypatch):
    project, data = world
    model.sync(project)
    spy = Spy(monkeypatch, data)
    monkeypatch.setitem(readers.VERSIONS, "pdf", readers.VERSIONS["pdf"] + 1)
    stats = model.sync(project)
    # spec.pdf is read again; broken.pdf and empty.pdf, unreadable to the old reader, are tried again
    assert set(spy.hashed) == {"spec.pdf", "broken.pdf", "empty.pdf"}
    assert set(spy.parsed) <= {"spec.pdf", "broken.pdf"} and "spec.pdf" in spy.parsed
    assert stats["reading"]["unreadable_known"] == 1  # locked.xlsx: its reader did not change
    spy.clear()
    model.sync(project)
    assert not spy.opened
    monkeypatch.setitem(readers.VERSIONS, "picture", readers.VERSIONS["picture"] + 1)
    model.sync(project)
    assert set(spy.parsed) == {"i.png", "j.svg"}


def test_korean_names_in_either_normal_form_are_taken_over(world, monkeypatch):
    project, data = world
    model.sync(project)
    names = {unicodedata.normalize("NFC", p.name) for p in data.iterdir()}
    assert {unicodedata.normalize("NFC", NFD), NFC} <= names
    spy = Spy(monkeypatch, data)
    model.sync(project)
    assert not spy.opened


def test_sqlite_is_read_again_only_when_it_or_its_journal_changed(world, monkeypatch):
    project, data = world
    model.sync(project)
    spy = Spy(monkeypatch, data)
    model.sync(project)
    assert "s.db" not in spy.parsed
    (data / "s.db-wal").write_bytes(b"\0" * 32)  # rows not yet in the file itself
    model.sync(project)
    assert set(spy.parsed) == {"s.db", "s.db-wal"}  # the journal is a file of the folder too (listed)
    spy.clear()
    model.sync(project)  # SQLite may have left its shared-memory file (-shm), which is listed once
    assert "s.db" not in spy.parsed and set(spy.parsed) <= {"s.db-shm"}
    spy.clear()
    model.sync(project)
    assert not spy.parsed


def test_the_stat_leaves_out_what_a_network_drive_changes_on_its_own(tmp_path):
    """The file ID and the device move when a share is mounted again: they are not compared."""
    path = tmp_path / "a.md"
    path.write_text("x", encoding="utf-8")
    info = path.stat()
    stamp = reuse._stamp(path, info)
    assert stamp[:2] == [info.st_size, info.st_mtime_ns] and len(stamp) == 3
    assert info.st_ino not in stamp[2:] or info.st_ino == stamp[2]


def test_reader_kinds():
    assert {readers.kind(n) for n in ("a.md", "Makefile", "x")} == {"text"}
    assert readers.kind("A.PDF") == "pdf" and readers.kind("b.hwpx") == "hwp" and readers.kind("c.eml") == "mail"
    assert readers.kind("d.png") == readers.kind("e.svg") == "picture" and readers.kind("f.zip") == "other"
    assert readers.kind("dir.v2/g.HTML") == "html" and readers.kind("s.sqlite3") == "sqlite"
    assert readers.version("a.pdf") != readers.version("a.docx")
