"""The name of the file being read, shown under the sync progress bar."""

import builtins
import threading
import time

import pytest

from askdb import ingest, model
from askdb.config import Project
from askdb.db import run_query

from test_web import client, new_project, post, wait_idle


def test_names_are_throttled_masked_and_cut(monkeypatch):
    clock, seen = [100.0], []
    monkeypatch.setattr(ingest.time, "monotonic", lambda: clock[0])
    show = ingest.item_reporter(seen.append)
    show("a.csv")
    show("b.csv")  # too soon
    clock[0] += 1
    show("password=hunter2222.txt")
    clock[0] += 1
    show("x" * 300)
    assert [event["stage"] for event in seen] == ["item"] * 3 and seen[0]["name"] == "a.csv"
    assert "hunter2222" not in seen[1]["name"]
    assert len(seen[2]["name"]) == ingest.ITEM_CHARS and seen[2]["name"].endswith("…")
    ingest.item_reporter(None)("nobody listens")


def test_loading_names_files_without_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "ITEM_EVERY", 0)
    seen = []
    with client(tmp_path / "ws") as c:
        (tmp_path / "data" / "deep").mkdir(parents=True)
        (tmp_path / "data" / "deep" / "note.md").write_text("hello\n")
        new_project(c, tmp_path / "data")
        from askdb import model
        from askdb.config import Project
        model.sync(Project(tmp_path / "ws" / "shop"), progress=seen.append)
        assert [e["name"] for e in seen if e["stage"] == "item"] == ["note.md"]
        # Through the server: it is neither an event nor left over once the sync ended.
        assert post(c, "/api/projects/shop/sync").status_code == 202
        sync = wait_idle(c)["sync"]
        assert sync["error"] is None and "item" not in sync
        assert "item" not in {e["stage"] for e in sync["events"]}


# --- a file that is slow, or never comes (a security program holding the read) ---------------------

def folder_project(tmp_path, files):
    (tmp_path / "data").mkdir()
    for name, body in files.items():
        (tmp_path / "data" / name).write_text(body, encoding="utf-8")
    project = Project(tmp_path / "p")
    project.init()
    project.save({"sources": [{"name": "s", "type": "folder", "path": str(tmp_path / "data")}]})
    return project


def skipped(project):
    return dict(run_query(project.warehouse, "SELECT path, reason FROM agents.skipped")["rows"])


def quickly(monkeypatch, **more):
    for name, value in {"WATCH_EVERY": 0.02, "REPORT_EVERY": 0.05, "SLOW_NAMED": 0.1, "SLOW_LOGGED": 0.3, **more}.items():
        monkeypatch.setattr(ingest, name, value)


class Held:
    """A file whose read gives `pieces`, `pause` apart, and then, with `stuck`, never returns."""

    def __init__(self, release, pieces=(), pause=0.0, stuck=True):
        self.release, self.pieces, self.pause, self.stuck = release, list(pieces), pause, stuck

    def read(self, size=-1):
        if self.pieces:
            time.sleep(self.pause)
            return self.pieces.pop(0)
        if self.stuck:
            self.release.wait(30)
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


@pytest.fixture
def held(monkeypatch):
    """`held(name, **how)`: reads of the file `name` behave as `Held` says."""
    release, ways = threading.Event(), {}

    def opened(path, *args, **kwargs):
        name = getattr(path, "name", "")
        return Held(release, **ways[name]()) if name in ways else builtins.open(path, *args, **kwargs)
    monkeypatch.setattr(ingest, "open", opened, raising=False)
    yield lambda name, **how: ways.__setitem__(name, lambda: {**how, "pieces": list(how.get("pieces", []))})
    release.set()


def test_a_slow_file_is_counted_named_with_its_time_and_written_down(tmp_path, monkeypatch, capsys):
    quickly(monkeypatch)
    monkeypatch.setattr(ingest, "ITEM_EVERY", 60)  # the name shown so far is that of an earlier file
    project = folder_project(tmp_path, {"a.md": "a\n", "b.md": "b\n", "c.md": "c\n"})
    real, seen = ingest.Loader.file, []

    def slow(self, source, path, rel, *args):
        if rel == "b.md":
            time.sleep(0.8)
        return real(self, source, path, rel, *args)
    monkeypatch.setattr(ingest.Loader, "file", slow)
    model.sync(project, progress=seen.append)
    named = [e["name"] for e in seen if e["stage"] == "item" and e["name"].startswith("b.md (")]
    assert named and named[0].endswith("초)")
    counts = [e["done"] for e in seen if e["stage"] == "load"]
    assert counts[0] == 0 and 1 in counts and counts[-1] == 3  # "1 of 3" is told while b.md is read
    logged = [e["message"] for e in seen if e["stage"] == "log" and e.get("slow")]
    assert len(logged) == 2 and all("b.md" in line for line in logged) and "걸렸습니다" in logged[1]
    assert "b.md" in capsys.readouterr().err


def test_a_read_that_never_returns_is_skipped_and_listed(tmp_path, monkeypatch, held):
    quickly(monkeypatch, READ_STALL=0.3)
    project = folder_project(tmp_path, {"a.md": "a\n", "stuck.md": "s\n", "z.md": "z\n"})
    held("stuck.md")
    model.sync(project)
    assert skipped(project)["stuck.md"].startswith("읽는 중 응답 없음")
    assert run_query(project.warehouse, "SELECT path FROM docs.files ORDER BY 1")["rows"] == [["a.md"], ["z.md"]]


def test_a_read_that_is_slow_but_moving_is_not_given_up(tmp_path, monkeypatch, held):
    quickly(monkeypatch, READ_STALL=0.5)
    project = folder_project(tmp_path, {"slow.md": "x\n"})
    held("slow.md", pieces=[b"one\n"] * 6, pause=0.15, stuck=False)
    model.sync(project)
    assert run_query(project.warehouse, "SELECT lines FROM docs.files")["rows"] == [[6]]


def test_reads_that_keep_stalling_end_the_sync_and_keep_the_old_data(tmp_path, monkeypatch, held):
    quickly(monkeypatch, READ_STALL=0.2, MAX_STALLS=2)
    project = folder_project(tmp_path, {"a.md": "a\n", "b.md": "b\n"})
    model.sync(project)
    before = project.warehouse.read_bytes()
    held("a.md")
    held("b.md")
    with pytest.raises(SystemExit, match="동기화를 중지했습니다"):
        model.sync(project)
    assert project.warehouse.read_bytes() == before
    assert not project.warehouse.with_name("warehouse.duckdb.building").exists()
