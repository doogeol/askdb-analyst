"""C0 seams: what evaluations, the wiki and quick sync find ready in the server (design v07 §12.2)."""
import asyncio
import os
import shutil
import sys

import pytest

from askdb import backup, cli, web
from askdb.config import Project
from test_backup import join_threads, settle
from test_web import SHOP, client, new_project, post, wait_idle

PROJECT = "/api/projects/shop"


@pytest.fixture
def server(tmp_path):
    shutil.copytree(SHOP / "data", tmp_path / "data")
    with client(tmp_path / "ws") as c:
        new_project(c, tmp_path / "data")
        c.workspace = tmp_path / "ws"
        yield c


def hub(c):
    assert c.get(PROJECT).status_code == 200
    return c.app.state.hubs["shop"]


@pytest.mark.parametrize("job, message", [("eval", "평가가 끝나면 동기화할 수 있습니다. 지금 하려면 평가를 중지하세요."),
                                          ("wiki", "위키 만들기가 끝나면 동기화할 수 있습니다. 지금 하려면 중지하세요.")])
def test_sync_is_refused_while_an_evaluation_or_a_wiki_build_runs(server, job, message):
    getattr(hub(server), job)["running"] = True
    for data in ({}, {"quick": True}):
        reply = post(server, PROJECT + "/sync", data)
        assert (reply.status_code, reply.json()) == (409, {"error": message, "code": "busy"})
    assert not hub(server).sync["running"]


def test_quick_reaches_the_command_and_the_state(server, monkeypatch):
    real, commands = web.sync_command, []

    def command(root, pull, **kind):
        commands.append(real(root, pull, **kind))
        return [sys.executable, "-c", "print('{\"stage\": \"done\", \"stats\": {}}')"]

    monkeypatch.setattr(web, "sync_command", command)
    assert post(server, PROJECT + "/sync", {"quick": "yes"}).status_code == 400
    assert post(server, PROJECT + "/sync", {"quick": True}).status_code == 202  # `pull` is left out
    assert wait_idle(server)["sync"]["quick"] is True
    assert post(server, PROJECT + "/sync", {}).status_code == 202
    assert "quick" not in wait_idle(server)["sync"]
    quick, full = commands
    assert "--quick" in quick and "--no-pull" in quick
    assert "--quick" not in full and "--no-pull" not in full


@pytest.mark.parametrize("flags, pull, extra", [([], True, {}), (["--quick"], False, {"quick": True})])
def test_the_cli_passes_quick_only_when_given(tmp_path, monkeypatch, capsys, flags, pull, extra):
    from askdb import model

    seen = {}
    monkeypatch.setattr(model, "sync", lambda project, **options: seen.update(options) or {})
    cli.main(["sync", str(tmp_path), *flags])
    assert seen == {"pull": pull, "strict": False, "progress": None, "keep_if_source_fails": False, **extra}


@pytest.mark.parametrize("job, message", [("eval", "평가 중에는 바꿀 수 없습니다."),
                                          ("wiki", "위키를 만드는 중에는 바꿀 수 없습니다.")])
def test_settings_and_the_connection_test_are_refused(server, job, message):
    getattr(hub(server), job)["running"] = True
    for reply in (post(server, "/api/settings", {"backend": "opencode"}, "PUT"), post(server, "/api/settings/test")):
        assert (reply.status_code, reply.json()) == (409, {"error": message, "code": "busy"})
    getattr(hub(server), job)["running"] = False
    assert post(server, "/api/settings", {"backend": "opencode"}, "PUT").status_code == 200


def test_shutdown_cancels_an_evaluation_and_a_wiki_build(tmp_path):
    ended = []

    async def job(name):
        try:
            await asyncio.sleep(60)
        finally:
            ended.append(name)

    async def begin(state):
        for name in ("eval", "wiki"):
            getattr(state, name).update(running=True, task=asyncio.create_task(job(name)))
        await asyncio.sleep(0)

    Project(tmp_path / "shop").init()
    with client(tmp_path) as c:
        c.portal.call(begin, hub(c))
        join_threads()
        assert ended == []
    assert sorted(ended) == ["eval", "wiki"]


@pytest.mark.parametrize("page", ["index.md", "terms/순매출.md"])
def test_a_newer_wiki_page_makes_the_warehouse_stale(tmp_path, page):
    project = Project(tmp_path / "shop")
    project.init()
    project.warehouse.write_bytes(b"")
    later = project.warehouse.stat().st_mtime + 10
    for path in (project.config_path, project.overrides):
        if path.exists():
            os.utime(path, (later - 20, later - 20))
    assert web.warehouse_state(project)["stale"] is False  # no wiki folder
    written = project.wiki / page
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("# 문서\n", encoding="utf-8")
    os.utime(written, (later - 20, later - 20))
    assert web.warehouse_state(project)["stale"] is False
    os.utime(written, (later, later))
    assert web.warehouse_state(project)["stale"] is True


def test_what_later_tasks_are_given(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(web.web_evals, "routes", lambda ctx: seen.update(ctx=ctx) or [])
    web.create_app(tmp_path, 8765, "token")
    ctx = seen["ctx"]
    assert ctx.answer is web.answer and ctx.sync_command is web.sync_command
    assert ctx.warehouse_state is web.warehouse_state and ctx.testing() is False


def test_a_backup_is_restored_where_there_is_no_project(tmp_path):
    made = Project(tmp_path / "old" / "shop")
    made.init()
    name = backup.create(made, "manual").name
    workspace = tmp_path / "ws"
    with client(workspace) as c:  # the workspace itself does not exist yet
        assert c.get("/api/status").json()["projects"] == []
        empty = c.get("/api/backups").json()
        assert empty["backups"] == [] and empty["folder"] == str(workspace / backup.FOLDER)
        (workspace / backup.FOLDER).mkdir(parents=True)  # as a person moving to a new version does
        shutil.copy(tmp_path / "old" / backup.FOLDER / name, workspace / backup.FOLDER / name)
        [item] = c.get("/api/backups").json()["backups"]
        assert item["project"] == "shop" and item["file"] == name
        assert post(c, "/api/backups/restore", {"file": name, "name": "shop"}).status_code == 202
        assert settle(c, "/api/backups", "restore")["restore"]["error"] is None
        assert [p["id"] for p in c.get("/api/status").json()["projects"]] == ["shop"]
