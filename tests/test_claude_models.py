"""0.8.10.4: the model of Claude Code is chosen from a list (fable, opus, sonnet, haiku and any other alias the
program names), or typed in as a full ID; it goes to the program as `--model`, is kept as the default and per
conversation, and never needs a connection test first. Nothing here asks a real model: tests/fakes stand in."""
import json
import shutil

import pytest
from starlette.testclient import TestClient

from askdb import apps, backends, cli_claude, web
from test_apps import HEADERS, PORT, TOKEN, claude, send, shop, until  # noqa: F401  (fixtures)

FOUR = ["fable", "opus", "sonnet", "haiku"]
CLAUDE = "claude_code"


def entry_of(fresh=True):
    return backends.app_entry(backends.load_settings()[0], CLAUDE, fresh)


@pytest.fixture
def browser(claude, shop, tmp_path):
    shutil.copytree(shop.root, tmp_path / "ws" / "shop")
    claude.consent()
    backends.update_settings({"backend": CLAUDE})
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=f"http://127.0.0.1:{PORT}") as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


# --- how the list is built ---------------------------------------------------------------------------

@pytest.mark.parametrize("named,expected", [
    ("fable,opus", FOUR), ("fable,opus,sonnet,haiku", FOUR), ("", FOUR), ("haiku,sonnet", FOUR),
    ("opus,sonnet,spark", [*FOUR, "spark"]), ("fable,opus,sonnet,haiku,spark,spark", [*FOUR, "spark"])])
def test_the_list_always_has_the_four_in_order_then_extras(claude, monkeypatch, named, expected):
    monkeypatch.setenv("FAKE_ALIASES", named)
    backends.forget()
    assert entry_of()["models"] == expected


def test_the_list_without_the_program_is_the_four(monkeypatch, tmp_path):
    monkeypatch.setenv(backends.variable_of(cli_claude), str(tmp_path / "missing"))
    backends.forget()
    assert entry_of()["models"] == FOUR
    assert cli_claude.aliases("") == FOUR and cli_claude.aliases("no model line") == FOUR


def test_the_default_help_of_2_1_345_still_gives_four(claude):
    assert entry_of()["models"] == FOUR


# --- the model reaches the program as --model ----------------------------------------------------------

@pytest.mark.parametrize("model", ["haiku", "fable", "claude-sonnet-4-5-20250929", "claude-opus-5-5"])
def test_the_chosen_alias_or_id_is_passed_as_model(claude, shop, model):
    claude.consent()
    backends.update_settings({"backend": CLAUDE, CLAUDE: {"model": model}})
    assert claude.ask(shop, model=model).text
    argv = claude.runs()[-1]["argv"]
    assert argv[argv.index("--model") + 1] == model


def test_no_choice_passes_no_model(claude, shop):
    claude.consent()
    assert claude.ask(shop).text
    assert "--model" not in claude.runs()[-1]["argv"]


# --- a model ID typed in ------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["claude-opus-5-5", "claude-sonnet-4-5-20250929", "ab", "gpt.4-x", "a" * 80])
def test_a_full_id_of_the_right_spelling_is_kept(value):
    assert apps.check_model(value, cli_claude) == value
    assert backends.check_model(value, CLAUDE) == value


@pytest.mark.parametrize("value", ["-opus", "a", "a" * 81, "claude opus", "opus;rm", "opus$(x)", "Opus", "claude_opus",
                                   "a|b", "a&b", "a`b`", "a b", "opus\n", "claude/opus", "x:y", "한글", "--help"])
def test_a_bad_id_is_refused_with_the_rule(value):
    with pytest.raises(ValueError, match="영문 소문자"):
        apps.check_model(value, cli_claude)
    with pytest.raises(ValueError):
        backends.check_model(value, CLAUDE)
    with pytest.raises(ValueError):
        backends.validate({"backend": CLAUDE, CLAUDE: {"model": value}})


def test_the_entry_gives_the_rule_to_the_screen(claude):
    entry = entry_of()
    assert entry["model_pattern"] == cli_claude.MODEL_FORMAT.pattern and "영문 소문자" in entry["model_format"]


def test_settings_refuse_a_bad_id_over_http(browser):
    said = send(browser, "/api/settings", {CLAUDE: {"model": "bad model"}}, "PUT")
    assert said.status_code == 400 and "영문 소문자" in said.text
    assert send(browser, "/api/settings", {CLAUDE: {"model": "claude-opus-5-5"}}, "PUT").status_code == 200


# --- kept: as the default and in a conversation ----------------------------------------------------------

def test_the_default_survives_a_restart_of_the_settings(claude):
    backends.update_settings({"backend": CLAUDE, CLAUDE: {"model": "haiku"}})
    backends.forget()
    assert backends.load_settings()[0][CLAUDE]["model"] == "haiku"
    assert backends.choose(backends.load_settings()[0]).model == "haiku"
    backends.update_settings({CLAUDE: {"model": "claude-sonnet-4-5-20250929"}})
    backends.forget()
    assert backends.choose(backends.load_settings()[0]).model == "claude-sonnet-4-5-20250929"


def test_the_question_screens_catalog_is_the_same_list(browser):
    cat = browser.get("/api/models").json()
    assert cat["supported"] and cat["app"] and [m["id"] for m in cat["models"]] == FOUR
    assert cat["default"]["id"] is None and all(m["failed"] is None for m in cat["models"])
    assert browser.get("/api/status").json()["ai"]["model_list"] is True


def test_a_conversation_keeps_its_choice_and_new_ones_follow_the_default(browser, claude):
    base = "/api/projects/shop/chats"
    first = send(browser, base, {"type": "chat"}).json()["node"]["id"]
    assert send(browser, f"{base}/{first}", {"model": "haiku"}, "PATCH").status_code == 200
    assert send(browser, f"{base}/{first}", {"model": "claude-opus-5-5"}, "PATCH").json()["node"]["model"] == "claude-opus-5-5"
    refused = send(browser, f"{base}/{first}", {"model": "no good"}, "PATCH")
    assert refused.status_code == 400 and "영문 소문자" in refused.text
    assert send(browser, f"{base}/{first}", {"model": "haiku"}, "PATCH").status_code == 200
    assert send(browser, f"{base}/{first}/ask", {"question": "금액은?"}).status_code == 202
    until(lambda: browser.get(f"{base}/{first}").json()["running"] is None)
    argv = claude.runs()[-1]["argv"]
    assert argv[argv.index("--model") + 1] == "haiku"  # the conversation's own, never tested
    # a new conversation follows the saved default
    assert send(browser, "/api/settings", {CLAUDE: {"model": "fable"}}, "PUT").status_code == 200
    second = send(browser, base, {"type": "chat"}).json()["node"]["id"]
    assert send(browser, f"{base}/{second}/ask", {"question": "금액은?"}).status_code == 202
    until(lambda: browser.get(f"{base}/{second}").json()["running"] is None)
    argv = claude.runs()[-1]["argv"]
    assert argv[argv.index("--model") + 1] == "fable"


# --- never a test first -------------------------------------------------------------------------------

def test_a_model_whose_test_never_ran_still_answers(claude, shop):
    claude.ready("sonnet")  # tested with sonnet only
    backends.update_settings({CLAUDE: {"model": "haiku"}})
    state = backends.status_of(backends.load_settings()[0], backends.choose(backends.load_settings()[0]))
    assert state["ready"] and state["need"] is None
    assert claude.ask(shop, model="haiku").text
    argv = claude.runs()[-1]["argv"]
    assert argv[argv.index("--model") + 1] == "haiku"


def test_a_failed_test_of_a_model_does_not_stop_a_question(claude, shop):
    claude.consent()
    backends.update_settings({"backend": CLAUDE, CLAUDE: {"model": "opus"}})
    claude.mode("model-not-found")
    assert not claude.prove("opus")["ok"]
    claude.mode("ok")
    state = backends.status_of(backends.load_settings()[0], backends.choose(backends.load_settings()[0]))
    assert state["ready"]
    assert claude.ask(shop, model="opus").text
    cat = backends.cached_catalog(backends.load_settings()[0])
    assert next(m for m in cat["models"] if m["id"] == "opus")["failed"] is None  # still chosen in the list


def test_use_tested_takes_a_model_never_tested(claude):
    claude.consent()
    backends.use_tested(CLAUDE, "haiku")
    assert backends.load_settings()[0][CLAUDE]["model"] == "haiku"
    with pytest.raises(ValueError, match="영문 소문자"):
        backends.use_tested(CLAUDE, "bad id")


def test_the_connection_test_runs_with_the_chosen_model(claude):
    claude.ready("haiku")
    argv = claude.runs()[-1]["argv"]
    assert argv[argv.index("--model") + 1] == "haiku"
    assert entry_of(False)["model_proofs"] == {"haiku": True}


# --- a model the account does not have --------------------------------------------------------------------

def test_a_refused_model_is_named_and_the_others_suggested(claude, shop):
    claude.consent()
    claude.mode("model-not-found")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop, model="fable")
    said = str(caught.value)
    assert cli_claude.MODEL_SAID in said and "fable" in said and "다른 모델(sonnet 등)을 골라 보세요" in said
    assert "Claude" not in said.split("원문")[0]  # no vendor's name beside the question


def test_the_connection_test_says_which_model_failed(claude):
    claude.consent()
    claude.mode("model-not-found")
    result = claude.prove("haiku")
    text = json.dumps(result["steps"], ensure_ascii=False)
    assert not result["ok"] and "haiku" in text and "다른 모델(sonnet 등)을 골라 보세요" in text


def test_other_errors_do_not_get_the_suggestion(claude, shop):
    claude.consent()
    claude.mode("signed-out-real")
    with pytest.raises(backends.BackendError) as caught:
        claude.ask(shop, model="haiku")
    assert "다른 모델" not in str(caught.value)


# --- the screens -------------------------------------------------------------------------------------

def test_the_picker_script_offers_the_list_and_a_typed_id():
    from pathlib import Path
    text = (Path(web.__file__).parent / "static" / "models.js").read_text(encoding="utf-8")
    for needed in ("appList", "model_list", "ownId", "모델 ID 직접 입력", "model-own"):
        assert needed in text, needed
    assert not any(name in text for name in ("Claude Code", "Anthropic", "fable", "haiku"))  # no names baked in



def test_a_model_from_another_route_is_checked_before_the_arguments():
    """0.8.10.4 review: a request or a chat node naming the app connection with a model goes through choice_for."""
    from askdb import connections
    settings = backends.load_settings()[0]
    good = connections.choice_for(settings, cli_claude.NAME, "opus")
    assert good.model == "opus"
    for bad in ("--dangerously-skip-permissions", "-p", "OPUS", "a" * 120):
        assert connections.choice_for(settings, cli_claude.NAME, bad).model != bad
    assert not backends.MODEL_ID.fullmatch("-x")
