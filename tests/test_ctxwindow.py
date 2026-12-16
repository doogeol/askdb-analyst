"""How much a model can read at once, and where the number comes from (ctxwindow): 직접 입력 > 연결이 알려준 값 >
학습한 값 > 내장 힌트 (추정) > 알 수 없음, never invented."""
import asyncio
import json
import re
from types import SimpleNamespace as NS

import pytest

from askdb import backends, cli_opencode, ctxwindow, direct

EMPTY = {"reported": {}, "learned": {}, "calibration": {}}


def history(n: int, size: int) -> list[dict]:
    return [m for i in range(n) for m in ({"role": "user", "content": f"q{i}"},
                                          {"role": "assistant", "content": "가" * size})]


# --- precedence -------------------------------------------------------------------------------

def test_the_sources_rank_typed_then_reported_then_learned_then_hint_then_unknown():
    model = "anthropic/claude-sonnet-4-5"
    assert ctxwindow.resolve({}, EMPTY, "opencode", "corp/mystery")["source"] == "unknown"
    unknown = ctxwindow.resolve({}, EMPTY, "opencode", "corp/mystery")
    assert unknown["tokens"] is None and unknown["note"] == "알 수 없음 — 직접 입력할 수 있습니다"
    hint = ctxwindow.resolve({}, EMPTY, "opencode", model)
    assert (hint["tokens"], hint["output"], hint["source"], hint["label"], hint["confidence"]) == (
        200_000, 64_000, "hint", "내장 힌트", "추정")
    learned = {**EMPTY, "learned": {f"opencode|{model}": {"tokens": 150_000, "exact": False}}}
    found = ctxwindow.resolve({}, learned, "opencode", model)
    assert (found["tokens"], found["source"], found["note"]) == (150_000, "learned", "약 150,000토큰에서 한도 오류")
    reported = {**learned, "reported": {f"opencode|{model}": {"tokens": 180_000, "output": 32_000}}}
    found = ctxwindow.resolve({}, reported, "opencode", model)
    assert (found["tokens"], found["output"], found["label"]) == (180_000, 32_000, "연결이 알려준 값")
    found = ctxwindow.resolve({f"opencode|{model}": 90_000}, reported, "opencode", model)
    assert (found["tokens"], found["label"]) == (90_000, "직접 입력")
    assert ctxwindow.resolve({f"direct|{model}": 1}, reported, "opencode", model)["tokens"] == 180_000  # per connection


def test_the_persons_number_is_kept_per_connection_and_model_in_the_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path))
    backends.update_settings({"context_windows": {"opencode|corp/qwen3.8": 500_000, "direct|m": 32_000}})
    assert backends.load_settings()[0]["context_windows"] == {"opencode|corp/qwen3.8": 500_000, "direct|m": 32_000}
    backends.update_settings({"context_windows": {"direct|m": 0}})  # 0 forgets it
    saved = backends.load_settings()[0]
    assert saved["context_windows"] == {"opencode|corp/qwen3.8": 500_000}
    assert ctxwindow.window_of(saved, "opencode", "corp/qwen3.8")["source"] == "override"
    for bad in ({"no-bar": 5}, {"a|b": -1}, {"a|b": True}, {"a|b": 10**9}):
        with pytest.raises(ValueError):
            backends.update_settings({"context_windows": bad})


# --- the built-in hints -----------------------------------------------------------------------

def test_every_hint_row_has_a_source_a_date_and_a_window_not_below_its_output():
    rows = json.loads(ctxwindow.HINTS.read_text(encoding="utf-8"))["models"]
    assert rows and len(ctxwindow.hints()) == len(rows)
    for row in rows:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["verified"])
        assert (row["source_url"] or "").startswith("https://") or row.get("confirmed_by") == "user"
        assert isinstance(row["window"], int) and row["window"] >= (row.get("output") or 0)
        re.compile(row["pattern"])


def test_a_malformed_hint_row_is_skipped_with_a_warning(tmp_path, monkeypatch, capsys):
    path = tmp_path / "model_windows.json"
    path.write_text(json.dumps({"models": [
        {"pattern": "good-1", "window": 1000, "output": 500, "source_url": "https://x.test/a", "verified": "2026-12-16"},
        {"pattern": "bad-output", "window": 1000, "output": 5000, "source_url": "https://x.test/b", "verified": "2026-12-16"},
        {"pattern": "no-source", "window": 1000, "source_url": None, "verified": "2026-12-16"},
        {"pattern": "(", "window": 1000, "source_url": "https://x.test/c", "verified": "2026-12-16"},
        "not a row"]}), encoding="utf-8")
    monkeypatch.setattr(ctxwindow, "HINTS", path)
    monkeypatch.setattr(ctxwindow, "_hints", {})
    assert [row["pattern"] for row in ctxwindow.hints()] == ["good-1"]
    assert capsys.readouterr().err.count("건너뜁니다") == 4
    path.write_text("{broken", encoding="utf-8")
    assert ctxwindow.hints() == [] and ctxwindow.resolve({}, EMPTY, "x", "good-1")["source"] == "unknown"


@pytest.mark.parametrize("model", ["qwen3.8", "qwen3.8-instruct", "corp/Qwen3.8", "qwen/qwen4", "qwen-4-max", "Qwen 4"])
def test_the_default_qwen_models_are_one_million_as_the_person_said(model):
    found = ctxwindow.resolve({}, EMPTY, "opencode", model)
    assert (found["tokens"], found["label"], found["confidence"]) == (1_000_000, "사용자 확인", "높음 (사용자 확인)")


@pytest.mark.parametrize("model", ["qwen3-8b", "qwen3-14b", "qwen2.5-72b", "qwen4b", "qwen-4b", "qwen40"])
def test_sizes_are_not_taken_for_versions(model):
    found = ctxwindow.resolve({}, EMPTY, "opencode", model)
    assert found["tokens"] != 1_000_000


def test_a_self_hosted_or_unverified_hint_says_so():
    assert "서버 설정에 따라 더 작을 수 있음" in ctxwindow.resolve({}, EMPTY, "opencode", "qwen3-32b")["note"]
    assert "서버 설정에 따라 더 작을 수 있음" in ctxwindow.resolve({}, EMPTY, "direct", "gpt-5")["note"]
    assert "미확인" in ctxwindow.resolve({}, EMPTY, "opencode", "deepseek-v3.2")["note"]
    assert ctxwindow.resolve({}, EMPTY, "opencode", "gpt-5")["tokens"] == 272_000  # the input it takes, not 400K


# --- what connections say ---------------------------------------------------------------------

def test_anthropic_models_api_numbers_are_remembered_as_reported():
    class Models:
        async def retrieve(self, model):
            sizes = {"claude-opus-5-5": (1_000_000, 128_000), "claude-sonnet-4-5": (200_000, 64_000)}[model]
            return NS(model_dump=lambda: {"id": model, "max_input_tokens": sizes[0], "max_tokens": sizes[1],
                                          "capabilities": {}})

    client = NS(models=Models())
    assert asyncio.run(ctxwindow.ask_anthropic(client, "claude-opus-5-5")) == {"tokens": 1_000_000, "output": 128_000}
    asyncio.run(ctxwindow.ask_anthropic(client, "claude-sonnet-4-5"))
    found = ctxwindow.resolve({}, ctxwindow.read_state(), "claude_api", "claude-sonnet-4-5")
    assert (found["tokens"], found["output"], found["source"]) == (200_000, 64_000, "reported")

    class Broken:
        async def retrieve(self, model):
            raise RuntimeError("no network")

    assert asyncio.run(ctxwindow.ask_anthropic(NS(models=Broken()), "x")) is None


def test_listing_fields_are_read_defensively():
    assert ctxwindow.from_listing({"id": "a", "context_length": 131072}) == (131072, None)
    assert ctxwindow.from_listing({"id": "a", "max_model_len": "32768"}) == (32768, None)
    assert ctxwindow.from_listing({"id": "a", "top_provider": {"context_length": 64000, "max_completion_tokens": 8000}}) \
        == (64000, 8000)
    assert ctxwindow.from_listing({"id": "a", "limit": {"context": 400000, "output": 128000}}) == (400000, 128000)
    assert ctxwindow.from_listing({"id": "a", "context_length": True}) == (None, None)
    assert ctxwindow.from_listing("x") == (None, None)
    reply = NS(body=json.dumps({"data": [{"id": "m1", "context_window": 8192}, {"id": "m2"}]}))
    assert direct.model_windows(reply) == {"m1": (8192, None)}


def test_opencodes_catalog_limit_is_kept_and_remembered():
    text = json.dumps({"data": [{"providerID": "corp", "id": "qwen3.8", "name": "Qwen", "capabilities": {"tools": True},
                                 "limit": {"context": 1_000_000, "output": 64_000}},
                                {"providerID": "corp", "id": "other", "limit": {"context": "big"}}]})
    models = cli_opencode.parse_catalog(text)
    assert (models[0]["context"], models[0]["output"]) == (1_000_000, 64_000) and "context" not in models[1]


# --- overflow errors --------------------------------------------------------------------------

@pytest.mark.parametrize("said, tokens", [
    ("prompt is too long: 250000 tokens > 200000 maximum", 200_000),
    ("This model's maximum context length is 128000 tokens. However, your messages resulted in 130000 tokens.", 128_000),
    ("Error: input length exceeds the context window of 32,768 tokens", 32_768),
    ("context length is 8K", 8_000),
    ("입력이 모델 최대 컨텍스트 길이 8,192 토큰을 초과했습니다", 8_192),
    ("요청이 262144 토큰을 넘었습니다", 262_144),
    ("prompt is too long", None),
    ("context_length_exceeded", None),
])
def test_the_limit_an_overflow_error_states_is_read(said, tokens):
    assert ctxwindow.parse_overflow(said) == tokens


def test_an_overflow_is_learned_with_its_number_or_about_what_was_sent():
    assert ctxwindow.learn("opencode", "m", "maximum context length is 131072 tokens", 150_000)["tokens"] == 131_072
    found = ctxwindow.resolve({}, ctxwindow.read_state(), "opencode", "m")
    assert (found["tokens"], found["source"], found["note"]) == (131_072, "learned", "")
    ctxwindow.learn("opencode", "n", "prompt is too long", 90_000)
    assert ctxwindow.resolve({}, ctxwindow.read_state(), "opencode", "n")["note"] == "약 90,000토큰에서 한도 오류"


# --- the gauge --------------------------------------------------------------------------------

def test_gauge_steps_are_shares_of_any_window(monkeypatch):
    settings = {"context_windows": {"opencode|m": 1_000_000}}
    monkeypatch.setattr(ctxwindow, "overhead", lambda backend: {"system": 0, "tools": 0})
    low = ctxwindow.gauge(settings, "opencode", "m", history(1, 100_000))
    assert (low["step"], low["compacting"], low["slow"], low["source_label"]) == ("ok", False, False, "직접 입력")
    mid = ctxwindow.gauge(settings, "opencode", "m", history(1, 700_000))
    assert (mid["step"], mid["percent"], mid["slow"], mid["compacting"]) == ("warn", 70, True, False)
    near = ctxwindow.gauge(settings, "opencode", "m", history(1, 800_000))
    assert (near["step"], near["compacting"]) == ("warn", True)  # 800K used + 64K reserve is past 85%
    high = ctxwindow.gauge(settings, "opencode", "m", history(1, 900_000))
    assert high["step"] == "high" and high["breakdown"]["reserve"] == high["reserve"] > 0
    unknown = ctxwindow.gauge({}, "opencode", "corp/mystery", history(1, 1000))
    assert (unknown["window"], unknown["percent"], unknown["step"]) == (None, None, None) and unknown["tokens"] > 1000


def test_the_estimate_becomes_measured_with_real_usage():
    seen = ctxwindow.gauge({}, "claude_api", "claude-x", history(1, 10_000))
    assert seen["basis"] == "estimate"
    ctxwindow.calibrate("claude_api", "claude-x", 10_000, 7_000)
    measured = ctxwindow.gauge({}, "claude_api", "claude-x", history(1, 10_000))
    assert measured["basis"] == "measured" and measured["tokens"] < seen["tokens"]
    ctxwindow.calibrate("claude_api", "claude-y", 10, 10_000)  # an absurd ratio is ignored
    assert ctxwindow.gauge({}, "claude_api", "claude-y", [])["basis"] == "estimate"


def test_the_room_for_a_question_is_the_window_less_the_answers_reserve():
    settings = {"context_windows": {"claude_api|claude-sonnet-4-5": 200_000}}
    assert ctxwindow.fits(settings, "claude_api", "claude-sonnet-4-5", [], "") == 200_000 - 64_000
    assert ctxwindow.fits({}, "opencode", "corp/mystery", [], "") is None
