"""How much a model can read at once (its context window), per connection and model, and where that number
came from. Nothing here is invented: a window is known only from, in this order,

1. 직접 입력: what the person typed for this connection and model (settings `context_windows`), always first;
2. 연결이 알려준 값: what the connection's own model listing says (OpenCode's catalog `limit.context`, a
   direct connection's `/models` fields, Anthropic's Models API `max_input_tokens`);
3. 학습한 값: what an earlier "prompt too long" error said (its number when it gave one, else about how
   much askdb had sent when it came);
4. 내장 힌트 (추정): askdb/data/model_windows.json, published numbers matched by model-id patterns, each row
   with its source page and the date it was checked; a self-hosted server may run a smaller window;
5. 알 수 없음: then the gauge shows only what is used.

The token count itself is an estimate from characters (`longctx.estimate_tokens`), corrected per model by
the real input tokens a backend reports (`calibrate`): then it is labelled 측정, else 추정.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from pathlib import Path

from . import longctx

SOURCES = {"override": "직접 입력", "reported": "연결이 알려준 값", "learned": "학습한 값", "hint": "내장 힌트",
           "unknown": "알 수 없음"}
SMALLER = "서버 설정에 따라 더 작을 수 있음"
HINTS = Path(__file__).with_name("data") / "model_windows.json"
UNKNOWN = "알 수 없음 — 직접 입력할 수 있습니다"
MAX_WINDOW = longctx.MAX_WINDOW
MAX_KEYS = 2000
KEY = re.compile(r"[A-Za-z0-9_-]{1,40}\|[A-Za-z0-9._:/@-]{0,200}")
WARN, HIGH = 0.60, 0.85  # gauge steps: under 60% ok, 60-85% warn, over 85% high (shares, for any window size)
SLOW = 200_000  # tokens past which answers grow slow: the footer offers a new conversation or a summary
METHOD = ("글자 수로 어림했습니다: 영문·숫자 약 2.5자에 1토큰, 한글 등 그 밖의 글자는 1자에 1토큰으로 셉니다. "
          "이 모델의 실제 사용량을 받은 적이 있으면 그 비율로 고칩니다(측정).")
TOOLS_GUESS = 1500  # tokens of the askdb tools besides `report` (run_sql, read_web): a rough share, labelled 추정
_lock = threading.Lock()


def key(backend: str | None, model: str | None) -> str:
    return f"{backend or ''}|{model or ''}"


# --- the person's own numbers (settings `context_windows`) --------------------------------------

def check(value) -> dict:
    """{"<connection>|<model>": tokens}; 0 is not stored."""
    if not isinstance(value, dict) or len(value) > MAX_KEYS:
        raise ValueError("context_windows: 형식이 잘못됐습니다.")
    out = {}
    for name, tokens in value.items():
        if not (isinstance(name, str) and KEY.fullmatch(name)):
            raise ValueError("context_windows: 연결과 모델 이름이 잘못됐습니다.")
        if isinstance(tokens, bool) or not isinstance(tokens, int) or not 0 <= tokens <= MAX_WINDOW:
            raise ValueError(f"모델 한도: 0부터 {MAX_WINDOW:,}까지의 정수여야 합니다 (0은 지우기).")
        if tokens:
            out[name] = tokens
    return out


def load(value) -> dict:
    try:
        return check(value if value is not None else {})
    except ValueError:
        return {}


def update(old: dict, given) -> dict:
    """Merge a change from the settings page; 0 forgets a number."""
    if not isinstance(given, dict):
        raise ValueError("context_windows: JSON 객체여야 합니다.")
    return check({**load(old), **given})


# --- what askdb learned (a file of its own next to the settings) --------------------------------

def state_path() -> Path:
    from .backends import settings_path

    return settings_path().with_name("context_windows.json")


def read_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {part: data[part] if isinstance(data.get(part), dict) else {} for part in ("reported", "learned", "calibration")}


def write_state(data: dict) -> None:
    from . import osdep

    path = state_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            osdep.make_private(file.fileno())
            json.dump({part: dict(list(items.items())[-MAX_KEYS:]) for part, items in data.items()}, file,
                      ensure_ascii=False, indent=2)
        osdep.replace(temp, path)
    except OSError:
        pass  # a number not remembered is asked or learned again; it never stops a question


def _change(part: str, name: str, value: dict | None) -> None:
    if not KEY.fullmatch(name):
        return
    with _lock:
        data = read_state()
        data[part].pop(name, None)
        if value is not None:
            data[part][name] = value
        write_state(data)


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _tokens(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"\d{1,12}", value.strip()):
        value = int(value.strip())
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_WINDOW else None


def record_reported(backend: str | None, model: str | None, tokens, output=None) -> bool:
    """Remember what a connection's model listing said; False when it said nothing usable."""
    window = _tokens(tokens)
    if window is None:
        return False
    _change("reported", key(backend, model), {"tokens": window, "output": _tokens(output), "at": _now()})
    return True


# The limit an overflow error states, most specific first: "250000 tokens > 200000 maximum" (Anthropic),
# "maximum context length is 128000 tokens" (OpenAI-compatible), "context window of 32768", Korean wording.
_N = r"(\d{1,3}(?:[,_]\d{3})+|\d{1,12})\s*([kK]\b)?"
LIMIT_SAID = [re.compile(p, re.IGNORECASE) for p in (
    r">\s*" + _N + r"\s*(?:tokens?\s*)?maximum",
    r"maximum (?:context )?(?:length|window|input(?: tokens)?)\s*(?:is|of|:)?\s*" + _N,
    r"context (?:length|window|limit|size)\s*(?:is|of|:|=)?\s*\(?" + _N,
    r"(?:limit|max(?:imum)?)\s*(?:is|of|:|=)?\s*" + _N + r"\s*tokens",
    r"(?:최대|모델)?\s*(?:컨텍스트|문맥|입력)?\s*(?:길이|한도|창)(?:는|은|이|가)?\s*\(?\s*" + _N + r"\s*토큰",
    r"" + _N + r"\s*토큰(?:을|를)?\s*(?:넘|초과)",
)]


def parse_overflow(text) -> int | None:
    """The window an overflow error states, or None when it gives no number."""
    said = str(text or "")
    for pattern in LIMIT_SAID:
        found = pattern.search(said)
        if found:
            tokens = _tokens(int(re.sub(r"[,_]", "", found[1])) * (1000 if found[2] else 1))
            if tokens and tokens >= 1000:  # a window of a few tokens is a misreading
                return tokens
    return None


def learn(backend: str | None, model: str | None, error, sent: int) -> dict:
    """After a "prompt too long" error: the number it stated, else about what was sent (an upper bound)."""
    stated = parse_overflow(error)
    found = {"tokens": stated, "exact": True, "at": _now()} if stated else \
        {"tokens": max(1, int(sent)), "exact": False, "at": _now()}
    _change("learned", key(backend, model), found)
    return found


def calibrate(backend: str | None, model: str | None, estimated: int, measured: int) -> None:
    """Correct the character estimate by real input tokens a backend reported (a running average)."""
    if not (estimated > 0 and measured > 0) or not 0.05 < measured / estimated < 20:
        return
    name = key(backend, model)
    with _lock:
        data = read_state()
        old = data["calibration"].get(name) if isinstance(data["calibration"].get(name), dict) else {}
        n = min(int(old.get("n") or 0), 9)
        ratio = float(old.get("ratio") or 0)
        new = measured / estimated if not n or ratio <= 0 else (ratio * n + measured / estimated) / (n + 1)
        data["calibration"][name] = {"ratio": round(new, 4), "n": n + 1, "at": _now()}
        write_state(data)


def ratio(state: dict, backend: str | None, model: str | None) -> float | None:
    item = state["calibration"].get(key(backend, model))
    value = item.get("ratio") if isinstance(item, dict) else None
    return float(value) if isinstance(value, (int, float)) and 0.05 < value < 20 else None


# --- the answer -------------------------------------------------------------------------------

_hints: dict = {}


def hints() -> list[dict]:
    """The rows of the hint file that are well formed (a malformed row is skipped with a warning)."""
    import sys

    try:
        info = HINTS.stat()  # the size too: a file written twice within the clock's step keeps its time (Windows)
        stamp = (info.st_mtime_ns, info.st_size)
    except OSError:
        return []
    if _hints.get("stamp") == stamp:
        return _hints["rows"]
    try:
        rows = json.loads(HINTS.read_text(encoding="utf-8")).get("models")
    except (OSError, ValueError, RecursionError, AttributeError):
        rows = None
    good = []
    for n, row in enumerate(rows if isinstance(rows, list) else []):
        try:
            window, output = _tokens(row["window"]), row.get("output")
            assert window and (output is None or (_tokens(output) and output <= window))
            by_user = row.get("confirmed_by") == "user"  # told by the person: no public page
            assert (row["source_url"] is None and by_user) or (
                isinstance(row["source_url"], str) and row["source_url"].startswith("https://"))
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["verified"])
            assert row.get("input") is None or (_tokens(row["input"]) and row["input"] <= window)
            good.append({**row, "re": re.compile(row["pattern"], re.IGNORECASE)})
        except (AssertionError, KeyError, TypeError, re.error):
            print(f"askdb: model_windows.json {n + 1}번째 줄은 형식이 맞지 않아 건너뜁니다.", file=sys.stderr)
    _hints.update(stamp=stamp, rows=good)
    return good


def hint_for(backend: str | None, model: str | None) -> dict | None:
    for row in hints() if model else []:
        if row["re"].search(model):
            notes = [row.get("note") or "", "미확인" if row.get("unverified") else "",
                     SMALLER if row.get("self_hosted") or backend == "direct" else ""]
            return {"tokens": _tokens(row.get("input")) or row["window"], "output": _tokens(row.get("output")),
                    "advertised": row["window"], "note": " · ".join(n for n in notes if n),
                    "source_url": row["source_url"], "verified": row["verified"],
                    "unverified": bool(row.get("unverified")), "by_user": row.get("confirmed_by") == "user"}
    return None


def resolve(overrides: dict, state: dict, backend: str | None, model: str | None) -> dict:
    """{"tokens", "output", "source", "label", "note"} of one connection and model."""
    name = key(backend, model)
    typed = (overrides or {}).get(name)
    reported = state["reported"].get(name) if isinstance(state["reported"].get(name), dict) else {}
    learned = state["learned"].get(name) if isinstance(state["learned"].get(name), dict) else {}
    hint = hint_for(backend, model)
    output = _tokens(reported.get("output")) or (hint or {}).get("output")  # the answer's reserve
    if _tokens(typed):
        return {"tokens": typed, "output": output, "source": "override", "label": SOURCES["override"], "note": ""}
    if _tokens(reported.get("tokens")):
        return {"tokens": reported["tokens"], "output": output, "source": "reported", "label": SOURCES["reported"],
                "note": ""}
    if _tokens(learned.get("tokens")):
        note = "" if learned.get("exact") else f"약 {learned['tokens']:,}토큰에서 한도 오류"
        return {"tokens": learned["tokens"], "output": output,
                "source": "learned", "label": SOURCES["learned"], "note": note}
    if hint:
        return {"tokens": hint["tokens"], "output": output, "source": "hint",
                "label": "사용자 확인" if hint["by_user"] else SOURCES["hint"], "note": hint["note"],
                "confidence": "높음 (사용자 확인)" if hint["by_user"] else "추정", "estimated": True,
                "source_url": hint["source_url"], "verified": hint["verified"], "unverified": hint["unverified"]}
    return {"tokens": None, "output": output, "source": "unknown", "label": SOURCES["unknown"], "note": UNKNOWN}


def window_of(settings: dict, backend: str | None, model: str | None) -> dict:
    return resolve(load(settings.get("context_windows")), read_state(), backend, model)


def reserve_of(window: dict) -> int:
    """Tokens kept for the answer: the model's own output limit when known, else what askdb asks for."""
    from .agent import MAX_OUTPUT

    return window.get("output") or MAX_OUTPUT


def overhead(backend: str | None) -> dict:
    """Tokens of what every question carries besides the conversation: the instructions and the tools."""
    from . import agent

    system = agent.SYSTEM if backend == "claude_api" else agent.SYSTEM_CLI
    return {"system": longctx.estimate_tokens(system),
            "tools": longctx.estimate_tokens(json.dumps(agent.REPORT_TOOL, ensure_ascii=False)) + TOOLS_GUESS}


def gauge(settings: dict, backend: str | None, model: str | None, history: list, attachments: str = "") -> dict:
    """What the chat footer shows of the conversation as the next question would send it."""
    state = read_state()
    window = resolve(load(settings.get("context_windows")), state, backend, model)
    factor = ratio(state, backend, model)
    text = longctx.history_text(history)
    parts = {**overhead(backend), "history": longctx.estimate_tokens(text) if text else 0,
             "attachments": longctx.estimate_tokens(attachments) if attachments else 0}
    if factor:
        parts = {name: round(value * factor) for name, value in parts.items()}
    used = sum(parts.values())
    reserve = reserve_of(window)
    tokens = window["tokens"]
    percent = min(999, round(used * 100 / tokens)) if tokens else None
    step = None if tokens is None else "ok" if used < tokens * WARN else "warn" if used <= tokens * HIGH else "high"
    return {"chars": len(text), "tokens": used, "basis": "measured" if factor else "estimate",
            "window": tokens, "source": window["source"], "source_label": window["label"], "note": window["note"],
            "output": window["output"], "reserve": reserve, "percent": percent, "step": step,
            "compacting": bool(tokens) and used + reserve > tokens * HIGH, "slow": used > SLOW,
            "breakdown": {**parts, "reserve": reserve}, "method": METHOD,
            "turns": sum(1 for m in history if m.get("role") == "user"), "key": key(backend, model)}


def fits(settings: dict, backend: str | None, model: str | None, history: list, question: str) -> int | None:
    """The window (tokens) a question must fit in, with the answer's reserve taken off; None when unknown."""
    window = window_of(settings, backend, model)
    if not window["tokens"]:
        return None
    return max(1, window["tokens"] - reserve_of(window))


# --- what connections report ------------------------------------------------------------------

REPORTED_FIELDS = ("max_input_tokens", "context_length", "context_window", "max_context_length", "max_model_len",
                   "inputTokenLimit", "input_token_limit", "contextWindow", "context")
OUTPUT_FIELDS = ("max_tokens", "max_output_tokens", "outputTokenLimit", "max_completion_tokens", "output")


def from_listing(item) -> tuple[int | None, int | None]:
    """(window, output) a model listing's item states, read defensively: top-level fields, then `limit`,
    `limits`, `top_provider` and `capabilities` objects. (None, None) when it states nothing."""
    if not isinstance(item, dict):
        return None, None
    places = [item, *(item.get(name) for name in ("limit", "limits", "top_provider", "capabilities"))]
    window = output = None
    for place in (p for p in places if isinstance(p, dict)):
        window = window or next((t for t in (_tokens(place.get(f)) for f in REPORTED_FIELDS) if t), None)
        output = output or next((t for t in (_tokens(place.get(f)) for f in OUTPUT_FIELDS) if t), None)
    return window, output


async def ask_anthropic(client, model: str) -> dict | None:
    """Anthropic's Models API for one model: `max_input_tokens` and `max_tokens`, remembered as 연결이 알려준 값.
    None (and nothing remembered) when it cannot be read; it never stops a question."""
    try:
        info = await client.models.retrieve(model)
    except Exception:  # noqa: BLE001 - an older SDK, no permission, no network: the window stays unknown
        return None
    seen = info.model_dump() if hasattr(info, "model_dump") else dict(getattr(info, "__dict__", {}) or {})
    window, output = from_listing(seen)
    if window and record_reported("claude_api", model, window, output):
        return {"tokens": window, "output": output}
    return None
