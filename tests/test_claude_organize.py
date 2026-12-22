"""A manual organizing run can borrow a Claude effort without altering the saved connection."""
import pytest

from askdb import backends, cli_claude
from test_web_autoorg import AO, app, chat, connection, folder, overview, run, send, wiki_project  # noqa: F401


@pytest.fixture
def claude(monkeypatch):
    choice = backends.Choice("claude_code", "sonnet", "saved", "medium")
    connection(monkeypatch, choice)
    calls = []

    async def complete(picked, *args, **kwargs):
        calls.append((picked.backend, picked.model, picked.variant))
        return '{"items": []}'

    monkeypatch.setattr(backends, "complete", complete)
    return choice, calls


def test_manual_organize_effort_is_used_once(wiki_project, claude):
    choice, calls = claude
    with app(wiki_project) as c:
        folder(c, "매출")
        folder(c, "식사")
        chat(c, "점심 메뉴 고민")
        run(c, effort="xhigh")
        assert calls == [("claude_code", "sonnet", "xhigh")]
        assert choice.variant == "medium"
        chat(c, "회의 안건")
        run(c)
        assert calls[-1] == ("claude_code", "sonnet", "medium")
        assert overview(c)["ai"]["effort"] == "medium"


def test_organize_levels_require_ready_app_and_ai_permission(wiki_project, claude, monkeypatch):
    choice, calls = claude
    with app(wiki_project) as c:
        ai = overview(c)["ai"]
        assert ai["app_efforts"] == list(cli_claude.EFFORTS) and ai["effort"] == "medium"
        for tree in ("sources", "chats", "wiki"):
            for wrong in ("turbo", [], 1, False, ""):
                assert send(c, "POST", f"{AO}/{tree}/run", {"effort": wrong}).status_code == 400
        assert send(c, "PATCH", AO + "/settings", {"rules_only": True}).status_code == 200
        assert "app_efforts" not in overview(c)["ai"]
        assert send(c, "POST", AO + "/sources/run", {"effort": "low"}).status_code == 400
        assert send(c, "PATCH", AO + "/settings", {"rules_only": False}).status_code == 200
        connection(monkeypatch, choice, {"ready": False})
        assert "app_efforts" not in overview(c)["ai"]
        assert send(c, "POST", AO + "/wiki/run", {"effort": "low"}).status_code == 400
        connection(monkeypatch)
        assert "app_efforts" not in overview(c)["ai"]
        assert send(c, "POST", AO + "/chats/run", {"effort": "low"}).status_code == 400
        assert not calls
