"""Exercise the local command line through the web app. No model credentials or network."""

from askdb import backends, cli_claude, connections
from test_claude_models import CLAUDE, browser, claude, send, shop, until  # noqa: F401

BASE = "/api/projects/shop"
LEVELS = ["low", "medium", "high", "xhigh", "max"]


def test_cli_levels_and_inheritance(browser, claude):
    assert browser.get("/api/models").json()["app_efforts"] == LEVELS
    assert browser.get("/api/models?purpose=wiki").json()["app_efforts"] == LEVELS
    backends.update_settings({CLAUDE: {"effort": "medium"}})
    chat = BASE + "/chats/" + send(browser, BASE + "/chats", {"type": "chat"}).json()["node"]["id"]
    for level in LEVELS:
        assert send(browser, chat, {"effort": level}, "PATCH").json()["node"]["effort"] == level
    for level, expected in [("max", "max"), (None, "medium")]:
        assert send(browser, chat, {"model": "claude-opus-5-5", "effort": level}, "PATCH").status_code == 200
        assert send(browser, chat + "/ask", {"question": "합계는?"}).status_code == 202
        until(lambda: browser.get(chat).json()["running"] is None)
        argv = claude.runs()[-1]["argv"]
        assert argv[argv.index("--effort") + 1] == expected
    assert backends.load_settings()[0][CLAUDE]["effort"] == "medium"


def test_claude_wiki_selects_own_effort(browser, claude):
    endpoint = BASE + "/wiki/ai"
    data = {"mode": "new", "ask": "요약해 줘", "evidence": False, "effort": "xhigh"}
    assert send(browser, endpoint, {**data, "effort": "other"}).status_code == 400
    result = send(browser, endpoint, data)
    assert result.status_code == 202, result.text
    until(lambda: claude.runs())
    argv = claude.runs()[-1]["argv"]
    assert argv[argv.index("--effort") + 1] == "xhigh"


def test_secondary_connection_and_unrecognised_effort(browser):
    settings = backends.load_settings()[0]
    for level in LEVELS:
        assert connections.choice_for(settings, cli_claude.NAME, effort=level).variant == level
    chat = BASE + "/chats/" + send(browser, BASE + "/chats", {"type": "chat"}).json()["node"]["id"]
    for level in ["minimal", "invalid", "--other", ["max"]]:
        assert send(browser, chat, {"effort": level}, "PATCH").status_code == 400
    assert send(browser, chat + "/ask", {"question": "합계", "effort": "invalid"}).status_code == 400
    assert not browser.get(chat).json()["node"].get("effort")


def test_levels_reach_command_on_every_platform(tmp_path):
    settings = backends.defaults()
    settings[CLAUDE].update(model="sonnet", effort="medium")
    for level in LEVELS:
        choice = connections.choice_for(settings, CLAUDE, "opus", level)
        argv, _, _ = cli_claude.plan(tmp_path, ["askdb", "mcp"], choice.model, choice.variant)
        assert argv[argv.index("--model") + 1] == "opus"
        assert argv.count("--effort") == 1 and argv[argv.index("--effort") + 1] == level
    assert connections.choice_for(settings, CLAUDE).variant == "medium"


def test_old_level_does_not_block_a_chat_after_migration(browser, claude):
    chat = BASE + "/chats"
    cid = send(browser, chat, {"type": "chat"}).json()["node"]["id"]
    browser.app.state.hubs["shop"].store.update(cid, effort="minimal")
    result = send(browser, f"{chat}/{cid}/ask", {"question": "합계는?"})
    assert result.status_code == 202, result.text
    until(lambda: browser.get(f"{chat}/{cid}").json()["running"] is None)
    assert "--effort" not in claude.runs()[-1]["argv"]
