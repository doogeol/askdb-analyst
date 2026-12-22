"""Publication of selective sync, bulk uploads and mail in the same DB as document search."""
import io
from pathlib import Path

import pytest

from askdb import ingest, model, sources, uploads
from askdb.config import Project
from askdb.db import run_query


def eml(number):
    return (f"From: team@example.org\r\nSubject: Letter {number}\r\nContent-Type: text/plain; charset=utf-8"
            f"\r\n\r\n회의록 {number}").encode()


@pytest.mark.parametrize("initial", [0, 1])
def test_quick_mail_append_updates_mail_list(tmp_path, initial):
    project = Project(tmp_path / "project")
    project.init()
    other = tmp_path / "other"
    other.mkdir()
    (other / "memo.md").write_text("기존", encoding="utf-8")
    sources.add(project, str(other), name="offline")
    bundle = sources.add(project, "", "letters", kind="files")

    def add(i):
        data = eml(i)
        uploads.store(project, bundle, f"{i}.eml", io.BytesIO(data), len(data))

    if initial:
        add(0)
    model.sync(project, pull=False)
    other.rename(tmp_path / "disconnected")
    add(1)
    stats = model.sync(project, pull=False, quick=True)
    assert stats["retained_sources"] == ["offline"]
    assert run_query(project.warehouse, "SELECT content FROM docs.chunks WHERE source='offline'")["rows"] == [["기존"]]
    assert run_query(project.warehouse, "SELECT count(*) FROM docs.files WHERE source='letters'")["rows"] == [[initial + 1]]
    assert run_query(project.warehouse, "SELECT path, subject FROM model.letters__mails ORDER BY path")["rows"] == [
        [f"{i}.eml", f"Letter {i}"] for i in range(1 - initial, 2)
    ]


def test_ledger_and_skips_are_batched(tmp_path, monkeypatch):
    project = Project(tmp_path / "project")
    project.init()
    bundle = sources.add(project, "", "incoming", kind="files", exclude=["skip*.md"])
    directory = uploads.bundle_dir(project, bundle)
    for i in range(1100):
        (directory / f"skip{i:04d}.md").write_text("excluded", encoding="utf-8")
    (directory / "input.md").write_text("문서", encoding="utf-8")
    calls = []
    original = ingest.insert_rows

    def record(con, table, kinds, rows):
        if table in ("agents.uploads", "agents.skipped"):
            calls.append((table, len(rows)))
        return original(con, table, kinds, rows)

    monkeypatch.setattr(ingest, "insert_rows", record)
    model.sync(project, pull=False)
    assert run_query(project.warehouse, "SELECT count(*),count(DISTINCT path) FROM agents.uploads")["rows"] == [[1101, 1101]]
    assert run_query(project.warehouse, "SELECT count(*) FROM agents.skipped WHERE reason = 'excluded'")["rows"] == [[1100]]
    assert 2 <= len(calls) <= 4 and sum(count for _, count in calls) == 2201
    (directory / "skip-new.md").write_text("excluded", encoding="utf-8")
    (directory / "added.md").write_text("추가", encoding="utf-8")
    assert model.sync(project, pull=False, quick=True)["quick"]
    assert run_query(project.warehouse, "SELECT count(*) FROM agents.uploads")["rows"] == [[1103]]
    assert run_query(project.warehouse, "SELECT count(*) FROM agents.skipped WHERE reason = 'excluded'")["rows"] == [[1101]]


def test_mail_picture_folder_only_created_for_attachments(tmp_path, inline, monkeypatch):
    from test_mail_pictures import eml_with_pictures

    project = Project(tmp_path / "project")
    project.init()
    folder = tmp_path / "input"
    folder.mkdir()
    for i in range(10):
        (folder / f"{i}.eml").write_bytes(eml(i))
    eml_with_pictures(folder / "pictures.eml")
    sources.add(project, str(folder), name="letters")
    created = []
    original = Path.mkdir

    def record(path, *args, **kwargs):
        if path.name == "mailpics" and not path.exists():
            created.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", record)
    model.sync(project, pull=False)
    assert run_query(project.warehouse, "SELECT count(*) FROM model.letters__mails")["rows"] == [[11]]
    assert run_query(project.warehouse, "SELECT DISTINCT path FROM docs.image_uses")["rows"] == [["pictures.eml"]]
    assert len(created) == 1
