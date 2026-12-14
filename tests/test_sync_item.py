"""The name of the file being read, shown under the sync progress bar."""

from askdb import ingest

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
