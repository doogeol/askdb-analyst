"""The seams phase B builds on: the scheduler, the independent question path, the first opening of
a project and the sync that keeps the old warehouse."""
import time

from askdb import autosync, backup, cli, model, web
from askdb.config import Project
from test_web import ask, client, new_chat, post


def test_only_an_automatic_sync_asks_to_keep_the_warehouse(tmp_path):
    assert "--keep-if-source-fails" not in web.sync_command(tmp_path, pull=True)
    assert web.sync_command(tmp_path, pull=True, auto=True)[-2:] == ["--keep-if-source-fails", "--swap-gate"]


def test_the_command_line_hands_the_flag_to_sync(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(model, "sync", lambda project, **options: seen.append(options) or {})
    cli.main(["sync", str(tmp_path)])
    cli.main(["sync", str(tmp_path), "--keep-if-source-fails"])
    assert [options["keep_if_source_fails"] for options in seen] == [False, True]


def test_the_scheduler_runs_while_the_server_does_and_survives_a_failing_pass(tmp_path, monkeypatch):
    passes = []

    async def tick(ctx):
        passes.append(ctx.project_names())
        raise SystemExit("broken project")

    monkeypatch.setattr(autosync, "tick", tick)
    monkeypatch.setattr(web, "AUTO_FIRST", 0)
    monkeypatch.setattr(web, "AUTO_EVERY", 0.01)
    with client(tmp_path) as c:
        assert post(c, "/api/projects", {"name": "shop"}).status_code == 201
        end = time.monotonic() + 10
        while not (len(passes) > 1 and passes[-1] == ["shop"]) and time.monotonic() < end:
            time.sleep(0.01)
    assert len(passes) > 1 and passes[-1] == ["shop"]
    stopped = len(passes)
    time.sleep(0.05)
    assert len(passes) == stopped


def test_a_project_is_opened_once_and_a_question_is_recorded_without_interrupting_sync(tmp_path, monkeypatch):
    opened, interrupted = [], []

    def on_open(project):
        opened.append(project.root.name)
        return {"newer_format": {"folder": "backups"}}

    async def yield_to_person(hub):
        interrupted.append(hub)

    monkeypatch.setattr(backup, "on_open", on_open)
    monkeypatch.setattr(autosync, "yield_to_person", yield_to_person)
    Project(tmp_path / "shop").init()
    with client(tmp_path) as c:
        for _ in range(2):
            assert c.get("/api/projects/shop").json()["newer_format"] == {"folder": "backups"}
        assert opened == ["shop"]
        # a project without sources starts new chats in 일반 대화; a chat of 자료 질문 still needs a sync
        before = time.monotonic()
        assert ask(c, new_chat(c, mode="data")).json()["code"] == "no_warehouse"
        # A rejected question still counts for backup quiet time but must not stop a sync.
        assert before <= c.app.state.hubs["shop"].last_ask <= time.monotonic()
        assert interrupted == []
