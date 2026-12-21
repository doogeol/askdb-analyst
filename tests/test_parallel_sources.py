"""Independent source work can overlap, but warehouse rows stay in registration order."""
import threading

import pytest

from askdb import ingest, mailbox, model, outlook_live, sources
from askdb.config import Project
from askdb.db import run_query
from test_outlook_live import INBOX, Outlook


@pytest.fixture(autouse=True)
def worker_settings(monkeypatch):
    from askdb import keepsession_run

    monkeypatch.delenv("ASKDB_SYNC_WORKERS", raising=False)
    monkeypatch.setattr(keepsession_run, "low_memory", lambda: False)


def project_at(tmp_path):
    p = Project(tmp_path / "project")
    p.init()
    return p


def two_folders(tmp_path):
    p = project_at(tmp_path)
    for name in ("first", "second"):
        path = tmp_path / name
        path.mkdir()
        (path / "same.md").write_text(name, encoding="utf-8")
        sources.add(p, str(path), name=name)
    return p


def test_folder_scans_overlap_but_document_ids_stay_ordered(tmp_path, monkeypatch):
    p = two_folders(tmp_path)
    both = threading.Barrier(2, timeout=3)
    walk = ingest.walk

    def together(*args):
        both.wait()
        yield from walk(*args)

    monkeypatch.setattr(ingest, "walk", together)
    events = []
    model.sync(p, progress=events.append)
    assert run_query(p.warehouse, "SELECT source,content FROM docs.chunks ORDER BY chunk_id")["rows"] == [
        ["first", "first"], ["second", "second"]]
    assert any(set(e.get("parallel", [])) == {"first", "second"} for e in events)


def test_live_sources_overlap_without_sharing_mail_or_readers(tmp_path, monkeypatch):
    p = project_at(tmp_path)
    monkeypatch.setattr(outlook_live, "on_windows", lambda: True)
    for name in ("first", "second"):
        path = tmp_path / (name + ".pst")
        path.touch()
        sources.add_outlook_live(p, consent=True, name=name, file_path=str(path), options={"all_dates": True})

    both = threading.Barrier(2, timeout=3)
    original = outlook_live.sync

    def together(folder, name, entry, *args, **kwargs):
        service = Outlook()
        service.add(INBOX, 0x200024, name, 1)
        both.wait()
        return original(folder, name, entry, *args, run=service, **kwargs)

    monkeypatch.setattr(outlook_live, "sync", together)
    model.sync(p, only=["first", "second"])
    rows = run_query(p.warehouse, "SELECT source,path FROM docs.files ORDER BY source")["rows"]
    assert len(rows) == 2 and all(name + ".pst/" in path and name + " #" in path for name, path in rows)


def test_registered_pst_files_overlap_and_a_failed_read_is_not_retried(tmp_path, monkeypatch):
    p = project_at(tmp_path)
    for name in ("first", "second"):
        path = tmp_path / (name + ".pst")
        path.touch()
        sources.add(p, str(path), name=name)
    both = threading.Barrier(2, timeout=3)
    calls = []

    def read(folder, name, rel, path, *args, **kwargs):
        calls.append(name)
        both.wait()
        return {"load": False, "notes": [name + " locked"], "summary": {"state": "locked", "reason": name}, "token": None}

    monkeypatch.setattr(mailbox, "sync", read)
    result = model.sync(p)
    assert sorted(calls) == ["first", "second"]
    assert result["mailbox_failures"] == {"first": "first", "second": "second"}


def test_failing_selected_source_does_not_replace_warehouse(tmp_path):
    p = two_folders(tmp_path)
    model.sync(p)
    original = p.warehouse.read_bytes()
    (tmp_path / "first" / "same.md").write_text("new contents")
    (tmp_path / "second").rename(tmp_path / "gone")
    with pytest.raises(SystemExit, match="second"):
        model.sync(p, only=["first", "second"])
    assert original == p.warehouse.read_bytes()


def test_parallel_folder_reads_open_each_new_text_once_and_never_open_exclusions(tmp_path, monkeypatch):
    p = two_folders(tmp_path)
    for name in ("first", "second"):
        (tmp_path / name / "secrets.txt").write_text("excluded", encoding="utf-8")
    original = ingest.read_within
    barrier = threading.Barrier(2, timeout=3)
    calls = []

    def read(path, *args, **kwargs):
        calls.append((path.parent.name, path.name))
        barrier.wait()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(ingest, "read_within", read)
    model.sync(p)
    assert sorted(calls) == [("first", "same.md"), ("second", "same.md")]
    assert run_query(p.warehouse, "SELECT source,content FROM docs.chunks ORDER BY chunk_id")["rows"] == [
        ["first", "first"], ["second", "second"]]


def test_context_is_preserved_during_simultaneous_remote_fetches(tmp_path, monkeypatch):
    import contextvars

    setting = contextvars.ContextVar("connection", default=None)
    p = project_at(tmp_path)
    p.save({"sources": [{"type": "site", "dir": name, "name": name, "url": f"https://{name}.example.org/"}
                        for name in ["first", "second"]]})
    both = threading.Barrier(2, timeout=3)

    def resolve(project, source, pull, progress, report):
        both.wait()
        root = tmp_path / source["name"]
        root.mkdir()
        (root / "message.md").write_text(str(setting.get()), encoding="utf-8")
        report("check", source["name"])
        return root

    monkeypatch.setattr(sources, "resolve", resolve)
    token = setting.set("profile")
    try:
        model.sync(p)
    finally:
        setting.reset(token)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks ORDER BY chunk_id")["rows"] == [["profile"], ["profile"]]
    assert run_query(p.warehouse, "SELECT source,reason FROM agents.skipped ORDER BY source")["rows"] == [
        ["first", "first"], ["second", "second"]]


@pytest.mark.parametrize("reason", ["low-memory", "override", "shared-cache"])
def test_serial_fallback(reason, tmp_path, monkeypatch):
    from askdb import keepsession_run

    monkeypatch.setattr(keepsession_run, "low_memory", lambda: reason == "low-memory")
    if reason == "override":
        monkeypatch.setenv("ASKDB_SYNC_WORKERS", "1")
    p = two_folders(tmp_path)
    if reason == "shared-cache":
        p.save({"sources": [{"type": "site", "name": name, "dir": "shared", "url": "https://example.org/"}
                            for name in ["first", "second"]]})
        monkeypatch.setattr(sources, "resolve", lambda project, source, *_: tmp_path / source["name"])
    events = []
    model.sync(p, progress=events.append)
    assert not any(e.get("parallel") for e in events)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks ORDER BY chunk_id")["rows"] == [["first"], ["second"]]


def test_a_failed_prefetch_only_skips_the_broken_file(tmp_path, monkeypatch):
    p = two_folders(tmp_path)
    (tmp_path / "first" / "other.md").write_text("kept", encoding="utf-8")
    original = ingest.read_within

    def read(path, *args, **kwargs):
        if path.parent.name == "first" and path.name == "same.md":
            raise RuntimeError("read failed")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(ingest, "read_within", read)
    model.sync(p)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks ORDER BY chunk_id")["rows"] == [["kept"], ["second"]]


def test_a_file_changed_after_prefetch_is_read_again(tmp_path, monkeypatch):
    p = two_folders(tmp_path)
    prepare = ingest.read_group

    def update(*args, **kwargs):
        reads = prepare(*args, **kwargs)
        assert "same.md" in reads[0].text_reads
        (tmp_path / "first" / "same.md").write_text("new content", encoding="utf-8")
        return reads

    monkeypatch.setattr(ingest, "read_group", update)
    model.sync(p)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks ORDER BY chunk_id")["rows"] == [["new content"], ["second"]]
