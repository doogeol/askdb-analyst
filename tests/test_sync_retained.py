"""A local warehouse patch does not refresh disconnected sources or turn them into a fresh build."""
import io

import pytest

from askdb import basis, model, reuse, sources, uploads, web
from askdb.config import Project
from askdb.db import run_query


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path / "settings"))
    project = Project(tmp_path / "project")
    project.init()
    offline = tmp_path / "share"
    offline.mkdir()
    (offline / "memo.md").write_text("before", encoding="utf-8")
    sources.add(project, str(offline), name="other")
    uploads_bundle = sources.add(project, "", "letters", kind="files")
    model.sync(project, pull=False)
    offline.rename(tmp_path / "disconnected")
    return project, uploads_bundle


def add(project, bundle, name, raw):
    uploads.store(project, bundle, name, io.BytesIO(raw), len(raw))


def test_quick_upload_after_selected_mail_keeps_offline_status_and_content(project, tmp_path):
    p, bundle = project
    old = (p.local / basis.DATA_TIME).read_bytes()
    add(p, bundle, "first.eml", b"From: team@example.org\r\nSubject: Test\r\n\r\nHello")
    model.sync(p, pull=False, quick=True)
    assert web.warehouse_state(p)["retained_sources"] == ["other"]
    for name in ("extra.md", "third.md"):
        add(p, bundle, name, name.encode())
        result = model.sync(p, pull=False, quick=True)
        assert result["quick"]
        assert web.warehouse_state(p).get("retained_sources") == ["other"]
        assert run_query(p.warehouse, "SELECT content FROM docs.chunks WHERE source = 'other'")["rows"] == [["before"]]
        assert (p.local / basis.DATA_TIME).read_bytes() == old
    assert run_query(p.warehouse, "SELECT count(*) FROM docs.files WHERE source = 'letters'")["rows"] == [[3]]
    share = tmp_path / "disconnected"
    (share / "memo.md").write_text("updated", encoding="utf-8")
    share.rename(tmp_path / "share")
    model.sync(p, pull=False)
    assert "retained_sources" not in web.warehouse_state(p)
    assert run_query(p.warehouse, "SELECT content FROM docs.chunks WHERE source = 'other'")["rows"] == [["updated"]]


def test_local_patch_retains_only_for_the_correct_warehouse(project):
    p, _ = project
    model.sync(p, pull=False, only=["letters"])
    stamp = reuse.warehouse_stamp(p.warehouse)
    model.patch(p, lambda con: con.execute("CREATE TABLE local_change AS SELECT 1"))
    assert web.warehouse_state(p).get("retained_sources") == ["other"]
    assert reuse.retained_after_sync(p, stamp) == []
    assert reuse._read_json(p.local / reuse.STATE).get("fingerprint") is None


def test_failed_patch_does_not_rebind_retention(project):
    p, _ = project
    model.sync(p, pull=False, only=["letters"])
    state = (p.local / reuse.STATE).read_bytes()

    def fail(con):
        raise RuntimeError("aborted")

    with pytest.raises(RuntimeError, match="aborted"):
        model.patch(p, fail)
    assert (p.local / reuse.STATE).read_bytes() == state
    assert web.warehouse_state(p)["retained_sources"] == ["other"]


def test_only_the_updated_bundle_loses_its_retained_label(project, tmp_path):
    p, first = project
    second = sources.add(p, "", "reports", kind="files")
    (tmp_path / "disconnected").rename(tmp_path / "share")
    model.sync(p, pull=False, only=["other"])
    assert web.warehouse_state(p)["retained_sources"] == ["letters", "reports"]
    (tmp_path / "share").rename(tmp_path / "disconnected")
    add(p, first, "one.md", b"one")
    result = model.sync(p, pull=False, quick=True)
    assert result.get("retained_sources") == ["other", "reports"]
    assert web.warehouse_state(p)["retained_sources"] == ["other", "reports"]
    # A repeated quick sync with no new files cannot make the offline copy any newer.
    model.sync(p, pull=False, quick=True)
    assert web.warehouse_state(p)["retained_sources"] == ["other", "reports"]
    add(p, second, "two.md", b"two")
    model.sync(p, pull=False, quick=True)
    assert web.warehouse_state(p)["retained_sources"] == ["letters", "other"]
