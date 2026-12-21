import datetime as dt
import json
import os
import time

import pytest

from askdb import chats, statlog, timing, wiki, wiki_fs
from askdb.config import Project


@pytest.fixture
def project(tmp_path):
    made = Project(tmp_path / "p")
    made.init()
    return made


def events(project):
    return [item for file in statlog.files(project) for line in file.read_bytes().splitlines(True)
            if (item := statlog.parse(line))]


def test_fresh_paths_vs_failed_inspection(project, monkeypatch):
    from askdb import osdep

    original = osdep.is_link
    # On Windows is_link returns True when lstat cannot find an entry.
    monkeypatch.setattr(osdep, "is_link", lambda path: not os.path.lexists(path) or original(path))
    assert statlog.settings(project)["enabled"]
    statlog.emit(project, "wiki.new", name="새 노트")
    assert [row["k"] for row in events(project)] == ["wiki.new"]
    assert len(statlog.salt(project)) == 32
    with monkeypatch.context() as patch:
        def denied(path):
            raise PermissionError
        patch.setattr(os, "lstat", denied)
        assert osdep.unsafe_destination(project.local)


def test_private_allowlist_and_corrupt_tail(project):
    secret = "email-private-marker@invalid.local"
    store = chats.ChatStore(project)
    folder = store.create("folder", None, secret)["id"]
    cid = store.create("chat", folder, secret)["id"]
    store.append(cid, {"id": "abc", "question": secret, "backend": secret, "model": secret, "error": secret,
                       "text": secret, "sources": [{"source": secret}], "tokens": {"in": 12}})
    store.update(cid, title="changed", parent=None)
    path = wiki_fs.new_note(project, "", secret)
    wiki.act(project, path, None, "check", None)
    statlog.emit(project, "ask.done", a=secret, o=secret, w=secret, n={"turns": secret, secret: 3}, ph={"lang": secret})
    statlog.emit(project, secret, raw=secret)
    found = events(project)
    assert [e["k"] for e in found] == ["chat.new", "chat.new", "ask.done", "use.src", "chat.move", "wiki.new",
                                        "wiki.check", "ask.done"]
    assert found[2]["n"]["tin"] == 12 and found[2]["p"] == [folder]
    for path in statlog.folder(project).iterdir():
        assert secret.encode() not in path.read_bytes()
        if os.name != "nt":
            assert not path.stat().st_mode & 0o077
    with statlog.files(project)[0].open("ab") as out:
        out.write(b'{"k":"ask.done"')
    assert events(project) == found


def test_disabled_purge_and_no_backfill_after_clear(project):
    now = dt.datetime.now().isoformat()
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.append(cid, {"id": "test", "question": "x", "timing": {"model_ms": 30}, "at": now})
    for file in statlog.files(project):
        file.unlink()
    statlog.backfill(project)
    statlog.backfill(project)
    assert [e["bf"] for e in events(project)] == [True]
    statlog.configure(project, enabled=False)
    statlog.emit(project, "job.done")
    assert len(events(project)) == 1
    statlog.configure(project, clear=True, enabled=True)
    statlog.backfill(project)
    assert events(project) == []
    with pytest.raises(ValueError):
        statlog.configure(project, days=-1)


def test_prune_and_rotate(project, monkeypatch):
    statlog.emit(project, "job.done", t=int(time.time()) - 130 * 86400)
    statlog.emit(project, "job.done")
    assert len(statlog.files(project)) == 2
    statlog.configure(project, days=90)
    assert len(events(project)) == 1
    monkeypatch.setattr(statlog, "CAP", 220)
    for _ in range(30):
        statlog.emit(project, "job.done")
    assert 0 < sum(p.stat().st_size for p in statlog.files(project)) <= 220


def test_no_traversal_through_stats_symlink(project, tmp_path):
    project.local.mkdir(exist_ok=True)
    try:
        (project.local / "stats").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    statlog.emit(project, "chat.new")
    assert not list(tmp_path.glob("events*"))


def test_phase_time_does_not_double_count():
    labels = timing.phases({"total_ms": 100, "model_ms": 50, "post_ms": 40, "tool_ms": 10, "tool_calls": 1,
                            "steps": [{"kind": "hook", "name": "koguard", "ms": 20},
                                      {"kind": "model", "name": "first", "ms": 10}]})
    assert set(labels) == set(statlog.PHASES)
    assert labels["model"] == 40 and labels["cite"] == 20 and sum(labels.values()) == 100


def test_local_settings_api_and_portable_export(project):
    from askdb import backup
    from test_web import client, post

    path = "/api/projects/p/stats/settings"
    with client(project.root.parent) as c:
        assert c.get(path).json() == statlog.DEFAULTS
        assert post(c, path, {"days": 1}).status_code == 400
        assert post(c, path, {"enabled": "false"}).status_code == 400
        assert post(c, path, {"days": 90}).json()["days"] == 90
        statlog.emit(project, "chat.new")
        assert any(rel.startswith("local/stats/") for rel, *_ in backup._members(project, False))
        assert not any(rel.startswith("local/stats/") for rel, *_ in backup._members(project, True, set(backup.EXPORT_OPTIONS)))
        assert post(c, path, {"clear": True}).json()["backfilled"]
        assert not events(project)
