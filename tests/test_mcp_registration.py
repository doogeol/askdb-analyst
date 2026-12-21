"""Every response comes from the test, never from an installed CLI or its user settings."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from askdb import mcp_registration as registration


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    home = tmp_path / "my demo"
    home.mkdir()
    (home / "project.yaml").write_text("sources: []")
    current = [str(tmp_path / "current" / "askdb"), "mcp", str(home)]
    app = SimpleNamespace(root=home)
    state = SimpleNamespace(target=current, project=app, calls=[], old=None, fail=False, health="connected")
    monkeypatch.setattr(registration.osdep, "self_command", lambda: current[:1])
    monkeypatch.setattr(registration.backends, "settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(registration, "_executable", lambda *a: tmp_path / "fake")

    async def capture(argv, *a, **kw):
        action = argv[2]
        assert argv[1] == "mcp"
        state.calls.append(argv[1:])
        if action == "get":
            if not state.old:
                return 1, "", "No MCP server found with name: askdb"
            return 0, json.dumps({"name": "askdb", "scope": "user", "command": state.old, "status": state.health}), ""
        if action == "remove":
            state.old = None
        elif action == "add":
            new = argv[argv.index("--") + 1:]
            if state.fail and new == current:
                return 1, "", "failed"
            state.old = new
        else:
            raise AssertionError(action)
        return 0, "", ""

    monkeypatch.setattr(registration.backends, "capture", capture)
    return state


@pytest.mark.parametrize("backend", ["claude_code", "opencode"])
def test_repair_only_with_consent_recheck_and_undo(fake, backend):
    async def run():
        shown = await registration.check(fake.project, backend)
        assert shown["state"] == "missing"
        data = {"revision": shown["revision"], "action": "repair"}
        with pytest.raises(ValueError):
            await registration.apply(fake.project, backend, data)
        assert all(cmd[1] == "get" for cmd in fake.calls)
        fake.old = ["unrelated-command", "--token", "secret"]
        data["agree"] = True
        with pytest.raises(ValueError):
            await registration.apply(fake.project, backend, data)
        assert "secret" not in str(await registration.check(fake.project, backend))
        assert all(cmd[1] == "get" for cmd in fake.calls)
        fake.old = None
        done = await registration.apply(fake.project, backend, data)
        assert fake.old == fake.target and done["can_undo"] and done["state"] == "current"
        if backend == "claude_code":
            assert any("--scope" in cmd and "user" in cmd for cmd in fake.calls)
        undone = await registration.apply(fake.project, backend, dict(data, action="undo", revision=done["revision"]))
        assert fake.old is None and undone["state"] == "missing"
    asyncio.run(run())


def test_old_directory_failure_rollback_and_unavailable(fake):
    async def run():
        fake.old = [str(fake.project.root / "old" / "askdb.exe"), "mcp", str(fake.project.root)]
        old = fake.old
        shown = await registration.check(fake.project, "claude_code")
        assert shown["state"] == "moved"
        fake.fail = True
        with pytest.raises(ValueError):
            await registration.apply(fake.project, "claude_code",
                                     {"action": "repair", "revision": shown["revision"], "agree": True})
        assert fake.old == old
        fake.old = [*fake.target[:-1], str(fake.project.root / "nowhere")]
        assert (await registration.check(fake.project, "claude_code"))["state"] == "gone"
        fake.old = fake.target
        fake.health = "failed"
        assert (await registration.check(fake.project, "claude_code"))["state"] == "failed"
    asyncio.run(run())


def test_only_a_plain_user_stdio_entry_is_replaceable(tmp_path):
    command = f"{tmp_path}/askdb.exe"
    text = f"askdb:\n  Scope: User config (available in all your projects)\n  Type: stdio\n  Status: ✓ Connected\n  Command: {command}\n  Args: mcp {tmp_path}/my project"
    assert registration.parse(text)[0] == [command, "mcp", f"{tmp_path}/my project"]
    for bad in [text.replace("User config", "Managed config"), text + "\n  Environment:\n    KEY=secret",
                text.replace("askdb.exe", "unknown"), text.replace("stdio", "http")]:
        assert registration.parse(bad) is None


def test_route_checks_local_origin_and_uses_the_current_project(fake, tmp_path, monkeypatch):
    from askdb.config import Project
    from test_web import client, post

    workspace = tmp_path / "ws"
    project = Project(workspace / "shop")
    project.init()
    path = "/api/projects/shop/mcp-registration/claude_code"
    with client(workspace) as c:
        shown = c.get(path)
        assert shown.status_code == 200, shown.text
        body = {"revision": shown.json()["revision"], "action": "repair"}
        assert post(c, path, body).status_code == 400
        body["agree"] = True
        assert post(c, path, body).status_code == 200
        assert fake.old[-1] == str(project.root)
        monkeypatch.setattr(registration.lanaccess, "arrived_locally", lambda scope: False)
        assert post(c, path, body).status_code == 403
