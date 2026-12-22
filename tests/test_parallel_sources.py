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
        reads = list(prepare(*args, **kwargs))
        assert "same.md" in reads[0].text_reads
        (tmp_path / "first" / "same.md").write_text("new content", encoding="utf-8")
        return reads

    monkeypatch.setattr(ingest, "read_group", update)
    model.sync(p)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks ORDER BY chunk_id")["rows"] == [["new content"], ["second"]]


def test_new_source_can_start_before_the_other_reader_finishes(tmp_path, monkeypatch):
    p = two_folders(tmp_path)
    folder = tmp_path / "third"
    folder.mkdir()
    (folder / "same.md").write_text("third")
    sources.add(p, str(folder), name="third")
    third = threading.Event()
    original = ingest.SourceRead.prepare

    def delayed(work, *args):
        if work.source["name"] == "first":
            assert third.wait(3)
        if work.source["name"] == "third":
            third.set()
        return original(work, *args)

    monkeypatch.setattr(ingest.SourceRead, "prepare", delayed)
    model.sync(p)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks ORDER BY chunk_id")["rows"] == [
        ["first"], ["second"], ["third"]]


def test_failed_mail_is_not_a_success_in_jobs_or_statistics(tmp_path):
    from askdb import web_jobs, statlog
    p = project_at(tmp_path)
    path = tmp_path / "bad.pst"
    path.write_bytes(b"test invalid header")
    sources.add(p, str(path), name="bad")
    result = model.sync(p)
    state = {"result": result}
    assert result["mailbox_failures"]
    assert web_jobs.sync_outcome(state)["result"] == "failed"
    statlog.sync(p, state)
    events = [statlog.parse(line) for f in statlog.files(p) for line in f.read_bytes().splitlines(True)]
    assert [(e["k"], e["r"], e["a"]) for e in events if e and e["k"].startswith("sync.")] == [
        ("sync.src", "error", "me"), ("sync.done", "error", "me")]


def test_manual_sync_keeps_index_if_a_folder_disappears(tmp_path):
    p = two_folders(tmp_path)
    model.sync(p)
    before = p.warehouse.read_bytes()
    (tmp_path / "first").rename(tmp_path / "offline")
    with pytest.raises(SystemExit, match="first"):
        model.sync(p)
    assert p.warehouse.read_bytes() == before
    (tmp_path / "offline").rename(tmp_path / "first")
    model.sync(p)
    assert run_query(p.warehouse, "SELECT count(*) FROM docs.files")["rows"] == [[2]]


def test_an_unlistable_root_is_not_an_empty_folder(tmp_path, monkeypatch):
    import os
    p = two_folders(tmp_path)
    model.sync(p)
    root = tmp_path / "first"
    before = p.warehouse.read_bytes()
    scan = os.scandir

    def inaccessible(path="."):
        if str(path) == str(root):
            raise PermissionError(13, "Permission denied", str(root))
        return scan(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", inaccessible)
        with pytest.raises(SystemExit, match="first"):
            model.sync(p)
        assert p.warehouse.read_bytes() == before
    (root / "same.md").unlink()
    model.sync(p)
    assert run_query(p.warehouse, "SELECT source FROM docs.files")["rows"] == [["second"]]


@pytest.mark.parametrize("stage", ["read", "load"])
def test_exception_while_reading_registered_pst_spares_store_and_warehouse(tmp_path, monkeypatch, stage):
    p = two_folders(tmp_path)
    model.sync(p)
    before = p.warehouse.read_bytes()
    path = tmp_path / "report.pst"
    path.touch()
    sources.add(p, str(path), name="archive")
    store = mailbox.store_paths(p.root / "mailstore", "archive", path.name)[0]
    store.parent.mkdir(exist_ok=True)
    store.write_bytes(b"previous mailbox")

    def fail(*args, **kwargs):
        raise OSError("archive temporarily unavailable")

    if stage == "read":
        monkeypatch.setattr(mailbox, "sync", fail)
    else:
        monkeypatch.setattr(mailbox, "sync", lambda *a, **kw: {
            "load": True, "notes": [], "summary": {"state": "synced"}, "token": "example"})
        monkeypatch.setattr(mailbox, "load", fail)
    with pytest.raises(SystemExit, match="archive"):
        model.sync(p)
    assert p.warehouse.read_bytes() == before
    assert store.read_bytes() == b"previous mailbox"


def test_excluded_file_is_not_prefetched_or_mixed_with_its_namesake(tmp_path, monkeypatch):
    from askdb import sync_detail

    p = two_folders(tmp_path)
    model.sync(p)
    sync_detail.change(p, "first", "same.md", True)
    skip = tmp_path / "first" / "same.md"
    skip.write_text("changed", encoding="utf-8")
    read = ingest.read_within
    seen = []

    def observe(path, *args, **kwargs):
        seen.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(ingest, "read_within", observe)
    model.sync(p)
    assert skip not in seen
    assert run_query(p.warehouse, "SELECT source,content FROM docs.chunks")["rows"] == [["second", "second"]]
    assert sync_detail.page(p, "first", "excluded")["rows"][0]["path"] == "same.md"
    sync_detail.change(p, "first", "same.md", False)
    model.sync(p)
    assert run_query(p.warehouse, "SELECT source,content FROM docs.chunks ORDER BY chunk_id")["rows"] == [
        ["first", "changed"], ["second", "second"]]
