"""0.8.3: no test in front of questions; the connection check runs in the background (when switched on), its
result is kept across restarts with keys that are the same on every start; a passing test becomes the default
only when there is no usable one; every "AI connection needed" says what is missing. Fakes only."""
import json
import os
import time

import pytest

from askdb import apps, backends, cli_claude, cli_codex

from test_apps import claude, codex, settings_text, shop  # noqa: F401  (fixtures)
from test_backends import chosen, prove
from test_direct import connect, llm, pick  # noqa: F401
from test_direct import prove as prove_direct
from test_scope import client, send


def wait(c, limit=90):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        state = c.get("/api/settings/test").json()
        if not state["running"]:
            return state
        time.sleep(0.1)
    raise AssertionError(state)


def restart():
    """What a new process knows: the settings file only."""
    backends.forget()
    backends._found.clear()
    return backends.current()


def until_checked(limit=60):
    end = time.monotonic() + limit
    while backends._proving.get("running") and time.monotonic() < end:
        time.sleep(0.1)
    assert not backends._proving.get("running")


def touch_later(path):
    """A launcher rewritten with the same content: another size/time, the same program."""
    stat = os.stat(path)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


# --- (c) no gate ---------------------------------------------------------------------------------------

def test_opencode_is_usable_at_once_without_a_test(fake_cli):
    ai = restart()[2]
    assert ai["ready"] and ai["proof"] == "skipped" and ai["need"] is None
    assert fake_cli.runs() == []  # the switch is on by default: nothing was sent to check


def test_an_app_is_usable_at_once_after_consent(claude, shop):  # noqa: F811
    backends.update_settings({"backend": claude.name})
    assert restart()[2]["need"] == "consent"
    assert claude.runs() == []  # nothing before the consent
    claude.consent()
    ai = restart()[2]
    assert ai["ready"] and ai["proof"] == "skipped"
    assert claude.ask(shop).text
    assert len(claude.runs()) == 1  # the question only, no test run first


def test_switch_off_runs_the_check_in_the_background_and_keeps_it(fake_cli):
    backends.update_settings({"proof_skip": False})
    ai = restart()[2]
    assert ai["ready"] and ai["proof"] == "checking"
    until_checked()
    _, _, ai = restart()
    assert ai["ready"] and ai["proof"] == "ok"
    kept = json.loads(settings_text())["proofs"]
    assert len(kept) == 1 and kept[0]["ok"] and kept[0]["backend"] == "opencode" and kept[0]["version"]


def test_no_background_check_before_consent(claude):  # noqa: F811
    backends.update_settings({"backend": claude.name, "proof_skip": False})
    ai = restart()[2]
    assert ai["need"] == "consent" and ai["proof"] == "none"
    assert not backends._proving.get("running") and claude.runs() == []


def test_a_failing_app_check_stops_use_until_overridden(claude, tmp_path):  # noqa: F811
    backends.update_settings({"backend": claude.name, "proof_skip": False})
    claude.consent()
    claude.mode("extra-tool")
    restart()
    until_checked()
    ai = restart()[2]
    assert not ai["ready"] and ai["need"] == "proof_failed" and ai["proof"] == "failed"
    assert ai["reason"].startswith("연결 확인에 실패했습니다: P") and "사용을 멈췄습니다" in ai["reason"]
    with client(tmp_path) as c:
        shown = send(c, "/api/settings/override", {"backend": claude.name, "on": True}).json()
        assert shown["settings"]["proof_override"].keys() == {claude.name}
        ai = c.get("/api/status").json()["ai"]
        assert ai["ready"] and ai["overridden"] and ai["warning"]
        send(c, "/api/settings/override", {"backend": claude.name, "on": False})
        assert c.get("/api/status").json()["ai"]["need"] == "proof_failed"


def test_a_failing_opencode_check_only_warns(fake_cli):
    fake_cli.mode("leaky-mcp")
    assert not prove()["ok"]
    ai = restart()[2]
    assert ai["ready"] and ai["proof"] == "failed" and ai["warning"].startswith("연결 확인에 실패했습니다")


def test_the_consent_text_says_the_check_uses_a_request():
    text = json.dumps(apps.consent_text(cli_claude, "plan"), ensure_ascii=False)
    assert "연결 확인에 짧은 요청 한 번이 쓰입니다" in text


# --- (d) kept across restarts ------------------------------------------------------------------------

def test_opencode_proof_survives_a_restart_and_a_rewritten_launcher(fake_cli):
    assert prove()["ok"]
    backends.update_settings({"backend": "opencode", "proof_skip": False})
    touch_later(fake_cli.path)
    _, choice, ai = restart()
    assert ai["ready"] and ai["proof"] == "ok" and choice.backend == "opencode"
    assert not backends._proving.get("running")  # nothing to check again


@pytest.mark.parametrize("which", ["claude", "codex"])
def test_app_proof_and_consent_survive_a_restart(which, request):
    app = request.getfixturevalue(which)
    if app.adapter is cli_codex and cli_codex.UNPROVEN:
        pytest.skip("Codex runs nothing but --version")
    backends.update_settings({"backend": app.name, "proof_skip": False})
    app.consent()
    assert app.prove()["ok"]
    touch_later(app.path)
    ai = restart()[2]
    assert ai["ready"] and ai["proof"] == "ok"
    assert not backends._proving.get("running")
    stored = json.loads(settings_text())[app.name]["consent"]
    assert stored["version"] == apps.TEXT_VERSION and set(stored) == {"backend", "login", "at", "version"}


def test_direct_proof_survives_a_restart(llm, fake_cli):  # noqa: F811
    connect(llm)
    backends.update_settings({"proof_skip": False})
    assert prove_direct()["ok"]
    touch_later(fake_cli.path)
    ai = restart()[2]
    assert ai["ready"] and ai["proof"] == "ok" and ai["backend"] == "direct"


def test_claude_api_choice_survives_a_restart(monkeypatch):
    monkeypatch.setattr(backends.agent, "credentials_ready", lambda: True)
    backends.update_settings({"backend": "claude_api"})
    _, choice, ai = restart()
    assert choice.backend == "claude_api" and ai["ready"]


def test_the_card_says_where_it_is_kept_and_why_it_asks_again(claude, monkeypatch):  # noqa: F811
    backends.update_settings({"backend": claude.name})
    claude.consent()
    assert claude.prove()["ok"]
    monkeypatch.setenv("FAKE_VERSION", "2.1.350")
    restart()
    memo = backends.memo_of(backends.load_settings()[0], claude.name, "2.1.350", None)
    assert memo["why"] == "CLI 버전이 바뀌었습니다 2.1.345 → 2.1.350" and memo["at"] and memo["path"].endswith("settings.json")
    monkeypatch.setattr(apps, "TEXT_VERSION", apps.TEXT_VERSION + 1)
    assert backends.memo_of(backends.load_settings()[0], claude.name, "2.1.350", None)["why"] == "동의 문구가 바뀌었습니다"


def test_a_failed_save_is_said(fake_cli, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(backends.osdep, "replace", broken)
    with pytest.raises(backends.BackendError, match="저장하지 못했습니다"):
        backends.update_settings({"backend": "opencode"})
    memo = backends.memo_of(backends.load_settings()[0], "opencode", None, None)
    assert memo["why"].startswith("설정 파일을 쓰지 못했습니다")
    monkeypatch.undo()
    backends.update_settings({"backend": "opencode"})
    assert backends.memo_of(backends.load_settings()[0], "opencode", None, None)["why"] is None


# --- what the tests keep, and the default -------------------------------------------------------------

def test_all_models_keeps_every_result_and_failed_ones_are_not_selectable(fake_cli, tmp_path):
    with client(tmp_path) as c:
        listed = [m["id"] for m in c.get("/api/models").json()["models"]]
        fake_cli.monkeypatch.setenv("FAKE_BROKEN", listed[0])
        assert send(c, "/api/settings/test/all", {}).status_code == 202
        done = wait(c)
        assert done["saved"] is None  # OpenCode was usable already: the default is not replaced
        models = {m["id"]: m for m in c.get("/api/models").json()["models"]}
        assert all(models[i]["proven"] and models[i]["tested_version"] for i in listed[1:])
        assert models[listed[0]]["failed"] and not models[listed[0]]["proven"]
        cat = c.get("/api/models").json()
        assert backends.check_choice(listed[0], None, cat).startswith("이 모델은 연결 테스트를")
        assert backends.check_choice(listed[0], None, cat, to_test=True) is None
    kept = {p["model"]: p for p in json.loads(settings_text())["proofs"]}
    assert not kept[listed[0]]["ok"] and kept[listed[0]]["reason"].startswith("P")
    assert all(kept[i]["ok"] and kept[i]["version"] for i in listed[1:])


def test_a_pass_becomes_the_default_only_when_nothing_is_usable(fake_cli, claude):  # noqa: F811
    backends.update_settings({"backend": claude.name})  # chosen but never consented: not usable
    assert not restart()[2]["ready"]
    assert prove("corp/llm-b")["ok"]
    saved = backends.adopt_passing("opencode", "corp/llm-b")
    assert saved == {"backend": "opencode", "model": "corp/llm-b", "label": "OpenCode", "model_label": "corp/llm-b"}
    _, choice, ai = restart()
    assert ai["ready"] and (choice.backend, choice.model) == ("opencode", "corp/llm-b")
    assert backends.adopt_passing("opencode", "corp/llm-a") is None  # usable now: kept as it is


# --- what exactly is missing --------------------------------------------------------------------------

def test_no_connection_at_all_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("ASKDB_OPENCODE_BIN", str(tmp_path / "none"))
    monkeypatch.setenv("PATH", str(tmp_path))
    ai = restart()[2]
    assert ai["need"] == "choose" and "고른 AI 연결도 없습니다" in ai["reason"] and ai["alternative"] is None


def test_a_connection_that_passed_and_is_gone_is_lost_and_another_is_offered(fake_cli, claude, tmp_path):  # noqa: F811
    claude.consent()
    assert claude.prove()["ok"]
    assert prove()["ok"]
    backends.update_settings({"backend": "opencode"})
    fake_cli.path.unlink()
    ai = restart()[2]
    assert ai["need"] == "lost" and ai["reason"].startswith(backends.LOST)
    assert ai["alternative"] == {"backend": claude.name, "model": None, "label": apps.LABEL,
                                 "model_label": backends.DEFAULT_MODEL_LABEL}
    with client(tmp_path) as c:
        assert send(c, "/api/settings/use", {"backend": claude.name, "model": None}).status_code == 200
        assert c.get("/api/status").json()["ai"]["ready"]
        refused = send(c, "/api/settings/use", {"backend": "opencode", "model": "corp/llm-x"})
        assert refused.status_code == 400 and "통과한 기록이 없습니다" in refused.json()["error"]


def test_app_login_and_found_are_told_apart(claude, monkeypatch):  # noqa: F811
    backends.update_settings({"backend": claude.name})
    claude.consent()
    assert claude.prove()["ok"]
    monkeypatch.setenv("FAKE_LOGIN", "none")
    ai = restart()[2]
    assert ai["need"] == "login" and ai["reason"] == apps.LOGGED_OUT
    monkeypatch.delenv("FAKE_LOGIN")
    claude.path.unlink()
    ai = restart()[2]
    assert ai["need"] == "lost" and ai["reason"] == backends.APP_LOST
    assert not any(name in ai["reason"] for name in ("Claude", "Anthropic"))  # no vendor outside the settings


def test_app_env_refusal_is_said_as_the_rules_say_it(claude, monkeypatch):  # noqa: F811
    backends.update_settings({"backend": claude.name})
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example")
    ai = restart()[2]
    assert ai["need"] == "env" and ai["reason"] == apps.refusal(apps.ADAPTERS[claude.name])


def test_old_settings_files_still_load(fake_cli):
    """Proofs of 0.8.2 and before name no backend for OpenCode; a file has no switch: it is on."""
    backends.save_settings({**backends.defaults(), "proofs": [{"key": "k", "ok": True, "at": "2026-01-01T00:00:00",
                                                                "failed": []}]})
    text = json.loads(settings_text())
    text.pop("proof_skip")
    text.pop("proof_override")
    backends.settings_path().write_text(json.dumps(text), encoding="utf-8")
    settings = backends.load_settings()[0]
    assert settings["proofs"] == [{"key": "k", "ok": True, "at": "2026-01-01T00:00:00", "failed": []}]
    assert settings["proof_skip"] is True and settings["proof_override"] == {}
    assert backends.last_test(settings, "opencode", None) is None
    assert chosen().backend == "opencode"
