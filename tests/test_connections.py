"""The connection registry (askdb/connections.py): settings v2, status, resolve. No real CLI is run."""
import asyncio
import json
import shutil
from pathlib import Path

import pytest

from askdb import agent, apps, backends, cli, sources
from askdb.config import Project
from askdb.model import sync

SHOP = Path(__file__).parent.parent / "examples" / "shop"
ARGV = ["run", "--server", "http://127.0.0.1:1", "--format", "json"]  # what a run of the base program sends


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    base = tmp_path_factory.mktemp("connections")
    shutil.copytree(SHOP / "data", base / "data")
    p = Project(base / "shop")
    p.init()
    sources.add(p, str(base / "data"), "shop")
    sync(p)
    return p


def base_run(fake_cli, shop):
    """What the program did before connections existed: choose(), the proof key, the argv of a run."""
    asyncio.run(backends.prove(backends.Choice("opencode", None, "saved")))
    settings, _ = backends.load_settings()
    choice = backends.choose(settings)
    key = backends.key_of(choice, settings)
    asyncio.run(backends.ask_cli(shop, "금액은?", [], choice))
    return settings, choice, key, fake_cli.runs()[-1]["argv"]


def test_golden_base_behaviour(fake_cli, shop):  # written against the unmodified program
    settings, choice, key, argv = base_run(fake_cli, shop)
    assert choice == backends.Choice("opencode", None, "auto") and argv == ARGV
    assert backends.run_model(choice) is None
    assert key and backends.latest_proof(settings, key)["ok"]


from askdb import connections  # noqa: E402


def test_one_connection_nothing_chosen_is_identical_to_before(fake_cli, shop):
    settings, choice, key, argv = base_run(fake_cli, shop)
    result = connections.resolve(settings, shop)
    assert result.ok and result.level == "user" and result.choice == choice and result.choice.source == "auto"
    assert backends.run_model(result.choice) is None and backends.key_of(result.choice, settings) == key
    assert connections.timing_key(result.choice) == "opencode|default"
    asyncio.run(backends.ask_cli(shop, "금액은?", [], result.choice))
    assert fake_cli.runs()[-1]["argv"] == argv == ARGV
    assert result.status["ready"] and result.status["chip"] == "사용 가능" and result.status["connection"] == "opencode"
    saved = {**settings, "backend": "opencode"}  # the same with the connection saved as the default
    assert connections.resolve(saved, shop).choice == backends.Choice("opencode", None, "saved")
    assert connections.timing_key(backends.Choice("opencode", "m", "saved", "high")) == "opencode|m#high"


def write(text):
    path = backends.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_migration_of_a_v1_file(fake_cli):
    assert asyncio.run(backends.prove(backends.Choice("opencode", None, "saved")))["ok"]
    proofs = backends.load_settings()[0]["proofs"]
    v1 = {"version": 1, "backend": "claude_api", "claude_api": {"model": "m"},
          "proofs": proofs, "wiki": {"me": "x"}}
    path = write(json.dumps(v1))
    settings, error = backends.load_settings()
    assert error is None and settings["version"] == 2 and settings["backend"] == "claude_api"
    assert settings["legacy_connection"] == "claude_api" and settings["claude_api"]["consent"]["text"] == 1
    assert connections.entry(settings, "claude_api")["enabled"] and connections.entry(settings, "opencode") == {
        "enabled": False, "name": "", "limit": None}  # None: as many as '동시에 실행할 수' allows
    assert "opencode" in settings["connections"]  # complete (a passing proof) but off: nothing is enabled silently
    assert settings["proofs"] == proofs and settings["claude_api"]["model"] == "m" and settings["wiki"] == {"me": "x"}
    backends.save_settings(settings)
    assert json.loads(path.with_name("settings.v1.json").read_text(encoding="utf-8"))["version"] == 1
    again, _ = backends.load_settings()
    assert again == settings and json.loads(path.read_text(encoding="utf-8"))["version"] == 2


def test_migration_without_a_saved_backend_and_a_complete_direct():
    direct_section = {"base_url": "https://llm.corp.example/v1", "models": ["m"],
                      "consent": {"host": "llm.corp.example", "at": "2026-12-01T00:00:00"}}
    write(json.dumps({"direct": direct_section}))
    settings, _ = backends.load_settings()
    assert settings["backend"] is None and settings["legacy_connection"] is None
    assert settings["connections"]["direct"]["enabled"] is False  # listed, off
    assert connections.status(settings, "direct")["state"] == "off"
    assert not any(v["enabled"] for v in settings["connections"].values())


def test_a_new_install_and_updates():
    settings, _ = backends.load_settings()
    assert settings["version"] == 2 and settings["connections"] == {} and settings["features"]["judge"] == {
        "connections": [], "votes": 1}
    backends.update_settings({"backend": "opencode"})
    backends.update_settings({"connections": {"direct": {"enabled": True, "limit": 5}}, "opencode": {"model": "x/y"}})
    settings, _ = backends.load_settings()
    assert connections.entry(settings, "direct")["limit"] == 5 and connections.entry(settings, "opencode")["enabled"]
    with pytest.raises(ValueError, match="기본 연결은 끌 수 없습니다"):
        backends.update_settings({"connections": {"opencode": {"enabled": False}}})
    with pytest.raises(ValueError):
        backends.update_settings({"connections": {"direct": {"limit": 99}}})
    with pytest.raises(ValueError, match="앱 연결"):
        backends.update_settings({"features": {"evals": {"connection": next(iter(apps.ADAPTERS))}}})
    connections.grant_consent("claude_api")
    assert backends.load_settings()[0]["claude_api"]["consent"]["text"] == 1
    backends.update_settings({"claude_api": {"model": "z"}})  # a model change keeps the consent
    assert backends.load_settings()[0]["claude_api"]["consent"]


def test_status_words(fake_cli, shop):
    backends.update_settings({"backend": "opencode", "connections": {"claude_api": {"enabled": True}}})
    settings, _ = backends.load_settings()
    # no test before the first use (0.8.4 'usable without test', every kind): found and configured is usable
    assert connections.status(settings, "opencode")["state"] == "ready"
    assert connections.card(settings, "opencode")["checked"] is False
    assert connections.status(settings, "direct")["state"] == "off"
    assert connections.status(settings, "claude_api")["state"] == "consent"
    assert set(connections.CHIPS) == set(connections.STATES)
    asyncio.run(backends.prove(backends.Choice("opencode", None, "saved")))
    settings, _ = backends.load_settings()
    assert connections.status(settings, "opencode")["state"] == "ready"
    connections._times.clear()  # answers of earlier tests in this process were timed too
    connections.health.clear()
    connections.record_time("opencode", None, 300)
    assert connections.status(settings, "opencode")["slow_chip"] == "오래 걸림"
    connections._times.clear()


def test_allow_list_blocks_and_never_repairs(fake_cli, shop, monkeypatch):
    asyncio.run(backends.prove(backends.Choice("opencode", None, "saved")))
    shop.save({**shop.load(), "ai": {"allowed": ["claude_api"]}})
    settings, _ = backends.load_settings()
    result = connections.resolve(settings, shop)
    assert not result.ok and result.refusal["state"] == "blocked" and result.refusal["error"] == "connection_unavailable"
    assert result.refusal["others"] == [] and result.refusal["choices"] == ["test", "settings", "send_elsewhere"]
    shop.save({**shop.load(), "ai": {"allowed": "opencode"}})  # a wrong type fails closed
    assert connections.resolve(settings, shop).refusal["state"] == "blocked"
    shop.save({**shop.load(), "ai": None})
    monkeypatch.setenv("ASKDB_CONNECTIONS", "direct")
    assert connections.resolve(settings, shop).refusal["state"] == "blocked"
    monkeypatch.delenv("ASKDB_CONNECTIONS")
    assert connections.resolve(settings, shop).ok


def test_resolution_order_and_no_silent_switch(fake_cli, shop):
    asyncio.run(backends.prove(backends.Choice("opencode", None, "saved")))
    backends.update_settings({"backend": "opencode", "connections": {"direct": {"enabled": True}},
                              "features": {"wiki_ai": {"connection": "direct", "model": "m", "effort": None}}})
    settings, _ = backends.load_settings()
    starts = len(fake_cli.calls())
    # a chat pinned to direct (not set up) is refused; the ready default is only listed
    refused = connections.resolve(settings, shop, node={"connection": "direct", "model": "m"})
    assert not refused.ok and refused.level == "chat" and refused.refusal["connection"] == "direct"
    assert [o["connection"] for o in refused.refusal["others"]] == ["opencode"]
    assert connections.resolve(settings, shop, feature="wiki_ai").refusal["level"] == "feature"
    assert connections.resolve(settings, shop, request={"connection": "direct"}, node={"connection": "opencode"}).level == "request"
    assert connections.resolve(settings, shop, feature="wiki_build").level == "user"  # no override there
    with pytest.raises(connections.ConnectionUnavailable):
        connections.require(settings, shop, feature="wiki_ai")
    assert connections.resolve(settings, shop, request={"connection": "nope"}).refusal["state"] == "missing"
    # an old node with a model and no connection means the connection the file had
    legacy = connections.resolve({**settings, "legacy_connection": "opencode"}, shop, node={"effort": "high"})
    assert legacy.ok and legacy.level == "chat" and legacy.choice.model is None and legacy.choice.variant == "high"
    assert connections.resolve(settings, shop, node={"model": "corp/a"}).ok  # no test needed before a model is used
    shop.save({**shop.load(), "ai": {"default": {"connection": "opencode", "model": "p/q"}}})
    assert connections.resolve(settings, shop).level == "project" and connections.resolve(settings, shop).choice.model == "p/q"
    assert len(fake_cli.calls()) == starts  # nothing was started by deciding


def test_apps_are_never_unattended():
    name = next(iter(apps.ADAPTERS))
    settings, _ = backends.load_settings()
    for feature in ("wiki_build", "evals"):
        result = connections.resolve(settings, None, feature=feature, request={"connection": name})
        assert not result.ok and result.refusal["state"] == "unattended" and result.refusal["reason"] == apps.UNATTENDED


def test_slots_hold_both_caps(monkeypatch):
    settings, _ = backends.load_settings()
    monkeypatch.setenv("ASKDB_MAX_ASKS", "3")
    app = next(iter(apps.ADAPTERS))
    connections._running.clear()
    assert connections.try_acquire(settings, app) and not connections.try_acquire(settings, app)  # app limit 1
    assert connections.try_acquire(settings, "opencode") and connections.try_acquire(settings, "opencode")
    assert not connections.try_acquire(settings, "opencode")  # MAX_ASKS 3 over all connections
    connections.release(app)
    assert connections.try_acquire(settings, "opencode")
    connections.set_waiting("opencode", 2)
    assert connections.slots(settings)["opencode"] == {"limit": 3, "running": 3, "waiting": 2}  # min(own, global 3)
    connections._running.clear()


def test_cli_connections_and_refusal(fake_cli, shop, capsys):
    cli.main(["connections"])
    assert "opencode\t사용 가능" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli.main(["ask", str(shop.root), "?", "--connection", "없는 연결"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        asyncio.run(agent.analyst(shop, ["?"], lambda *_: None, request={"connection": "direct"}))
    assert exc.value.code == 2 and "꺼져 있습니다" in str(exc.value)
    assert connections.find(backends.load_settings()[0], "OpenCode") == "opencode"
    assert not fake_cli.runs()
