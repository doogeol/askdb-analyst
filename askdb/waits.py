"""설정 › 답변 › 시간 제한: one limit per wait, each enforced exactly where that wait happens (0.8.10).

A wait for a model or a tool has no limit unless the person sets one (`None`: 제한 없음). A few waits keep a
value by default because nothing else would ever end them and a stop there costs only that one step: a query
(`tool_call`, the query engine's own guard) and one web page (`web_page`, skipped with a note). Items askdb cannot
change are listed read-only with the reason.

Values are seconds in `settings.json` (`time_limits`, so a settings backup carries them). The old single
`answer_limit` (minutes) is read as `time_limits.answer`. A tool server (`askdb mcp`) is a process of its own: the
values it needs come in its command (`mcp_args` / `use_args`), never from a file it would read later."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars

WHERE = "설정 › 답변 › 시간 제한과 한도"
MOST = 7 * 24 * 3600  # one week: anything longer is 제한 없음
COUNT_MOST = 100_000  # a count limit (turns, tool calls) may be set up to this
CODEX_MOST = 365 * 24 * 3600  # Codex takes a number of seconds; 제한 없음 is sent as this (one year)

# id, label, what happens when it is reached, default seconds (None: 제한 없음), lowest seconds
ITEMS: list[dict] = [
    {"id": "answer", "label": "전체 답변", "default": None, "least": 60,
     "reached": "그 답변을 중지합니다. 그때까지 받은 것은 쓰지 않습니다"},
    {"id": "first_reply", "label": "첫 응답까지", "default": None, "least": 5,
     "reached": "모델이 처음 답하기 전에 이만큼 지나면 그 답변을 중지합니다"},
    {"id": "model_reply", "label": "모델 한 번의 응답", "default": None, "least": 5,
     "reached": "모델의 한 차례(다음 도구 호출이나 답까지)가 이보다 길면 그 답변을 중지합니다"},
    {"id": "silence", "label": "응답 사이 침묵", "default": None, "least": 5,
     "reached": "모델·프로그램에서 아무 출력도 없는 시간이 이만큼이면 그 답변을 중지합니다"},
    {"id": "tool_call", "label": "도구 호출 (SQL/문서 조회)", "default": 30, "least": 1,
     "reached": "그 조회만 멈추고 모델에게 범위를 좁히라고 알립니다. 답변은 계속됩니다"},
    {"id": "tool_server_start", "label": "askdb 도구 연결 (OpenCode·Codex)", "default": None, "least": 5,
     "reached": "AI 프로그램이 askdb의 도구를 이만큼 기다려도 붙지 않으면 그 실행을 실패로 끝냅니다"},
    {"id": "ext_start", "label": "외부 도구(MCP) 시작", "default": None, "least": 5,
     "reached": "외부 도구 서버가 시작·도구 목록에 이만큼 답하지 않으면 그 도구 없이 답합니다"},
    {"id": "ext_call", "label": "외부 도구(MCP) 호출", "default": None, "least": 5,
     "reached": "그 호출만 중단하고 모델에게 그 도구 없이 답하라고 알립니다"},
    {"id": "web_page", "label": "웹 페이지 하나 읽기", "default": 40, "least": 5,
     "reached": "그 쪽을 건너뛰고, 읽지 못했다고 근거에 적습니다"},
    {"id": "picture", "label": "그림 한 장 읽기", "default": None, "least": 10,
     "reached": "그 그림을 '시간 초과'로 남기고 다음 그림으로 넘어갑니다"},
    {"id": "research_sub", "label": "딥리서치 하위 질문 하나", "default": None, "least": 30,
     "reached": "그 하위 질문을 실패로 표시하고 나머지로 조사를 이어 갑니다"},
    {"id": "wiki_gen", "label": "위키 AI 작업 (AI에게 시키기·AI 노트)", "default": None, "least": 30,
     "reached": "그 작업을 중지합니다. 위키에는 아무것도 넣지 않습니다"},
    {"id": "direct_first", "label": "직접 연결: 첫 응답까지 (OpenCode)", "default": None, "least": 5,
     "reached": "OpenCode가 그 요청을 끊고 답변이 실패합니다"},
    {"id": "direct_chunk", "label": "직접 연결: 응답 조각 사이 (OpenCode)", "default": None, "least": 5,
     "reached": "OpenCode가 그 요청을 끊고 답변이 실패합니다"},
    {"id": "codex_tool", "label": "Codex 도구 호출", "default": None, "least": 10, "most": CODEX_MOST,
     "reached": "Codex가 그 도구 호출을 실패로 돌려줍니다. 제한 없음은 Codex에 1년(최대로 보내는 값)으로 전합니다"},
    # counts, not seconds (0.8.10: none by default in every answer mode)
    {"id": "turns", "label": "질문 하나의 모델 차례 수", "default": None, "least": 1, "most": COUNT_MOST, "unit": "count",
     "reached": "그때까지 조회한 결과로 답하라고 모델에게 알리고, 그래도 계속하면 그 답변을 멈춥니다"},
    {"id": "tools", "label": "질문 하나의 도구 호출 수", "default": None, "least": 1, "most": COUNT_MOST, "unit": "count",
     "reached": "더 조회하지 말고 지금까지의 결과로 답하라고 모델에게 알립니다"},
]
FIXED: list[dict] = [  # shown read-only: 변경 불가, with why
    {"id": "opencode_own", "label": "직접 설정한 OpenCode 제공자: 첫 응답·조각 사이",
     "value": "OpenCode 기본(5분·15분)",
     "why": "askdb가 덧씌우는 설정이 내 제공자 설정을 덮어쓰거나 지울 수 있는지 확인할 수 없어 바꾸지 않습니다. "
            "OpenCode 설정의 provider settings 에서 headerTimeout·chunkTimeout 을 직접 바꿉니다"},
    {"id": "connection_test", "label": "연결 테스트", "value": "30분",
     "why": "시험이 끝나도록 정한 값입니다. 느린 모델도 통과합니다"},
]
# Rows whose numbers live in the sub-workers' own settings (설정 › 에이전트, `subwork.json`): edited here and there,
# saved through `PUT /api/subwork/settings`. `fields`: the setting's key, its words and whether it is a count or a choice.
LINKED: list[dict] = [
    {"id": "sub_worker", "label": "보조 일꾼",
     "reached": "남은 일은 하지 않고 끝난 결과는 남깁니다. 한도보다 많은 일은 차례를 기다립니다",
     "fields": [{"key": "window_helpers", "label": "창 하나의 보조 일꾼 수", "unit": "명", "range": "window_range"},
                {"key": "max_calls", "label": "노트 AI 한 번의 모델 호출 한도", "unit": "회", "range": "calls_range"}]},
    {"id": "encyclopedia", "label": "백과사전 예약 작업 실행",
     "reached": "일꾼 수만큼 동시에 하고 나머지는 차례를 기다립니다. 한 번 실행의 모델 호출 한도는 작업마다 정합니다",
     "fields": [{"key": "workers", "label": "병렬 일꾼 수", "unit": "명", "range": "workers_range"},
                {"key": "depth", "label": "깊이", "choices": [["normal", "보통"], ["deep", "깊게"]]}]},
]
BY_ID = {item["id"]: item for item in ITEMS}
DEFAULTS = {item["id"]: item["default"] for item in ITEMS}
# The ones a tool server process needs (`askdb mcp --limits ...`).
TOOL_SERVER = ("tool_call", "ext_start", "ext_call", "web_page")

OVERRIDE: dict | None = None  # in a tool server: what its command said (`use_args`)
TESTING: contextvars.ContextVar = contextvars.ContextVar("askdb_waits", default=None)  # tests: values to use


def human(seconds: float | int | None, key: str | None = None) -> str:
    if seconds is None:
        return "제한 없음"
    if key and BY_ID.get(key, {}).get("unit") == "count":
        return f"{int(seconds):,}회"
    seconds = int(round(seconds))
    for size, unit in ((86400, "일"), (3600, "시간"), (60, "분")):
        if seconds >= size and seconds % size == 0:
            return f"{seconds // size}{unit}"
    if seconds >= 60:
        return f"{seconds // 60}분 {seconds % 60}초"
    return f"{seconds}초"


def check_one(key: str, value) -> int | None:
    item = BY_ID.get(key)
    if item is None:
        raise ValueError(f"시간 제한: '{key}'는 정할 수 있는 항목이 아닙니다.")
    if value is None:
        return None
    most = item.get("most", MOST)
    if isinstance(value, bool) or not isinstance(value, int) or not item["least"] <= value <= most:
        unit = "횟수" if item.get("unit") == "count" else "초"
        raise ValueError(f"제한 '{item['label']}': 제한 없음(null) 또는 {human(item['least'], key)}~{human(most, key)} "
                         f"사이의 {unit}(정수)여야 합니다.")
    return value


def check(data) -> dict:
    """Strict: every key known, every value in range. Missing keys take their default."""
    if not isinstance(data, dict):
        raise ValueError("time_limits: JSON 객체여야 합니다.")
    out = dict(DEFAULTS)
    for key, value in data.items():
        out[key] = check_one(key, value)
    return out


def load(data, answer_minutes=None) -> dict:
    """Lenient: a damaged value takes its default. `answer_minutes`: the old 설정 (before 0.8.10)."""
    out = dict(DEFAULTS)
    if isinstance(data, dict):
        for key, value in data.items():
            with contextlib.suppress(ValueError):
                out[key] = check_one(key, value)
        if "answer" in data:
            return out
    if isinstance(answer_minutes, int) and not isinstance(answer_minutes, bool) and 1 <= answer_minutes <= 1440:
        out["answer"] = answer_minutes * 60
    return out


def update(current: dict, changes) -> dict:
    """`changes`: {id: seconds|None, ...}; `"defaults"` / `"none"` for the two buttons."""
    if changes == "defaults":
        return dict(DEFAULTS)
    if changes == "none":
        return {key: None for key in DEFAULTS}
    if not isinstance(changes, dict):
        raise ValueError("time_limits: JSON 객체, \"defaults\" 또는 \"none\" 이어야 합니다.")
    out = {**DEFAULTS, **(current or {})}
    for key, value in changes.items():
        out[key] = check_one(key, value)
    return out


def all_now() -> dict:
    """The values in force in this process."""
    given = TESTING.get()
    if given is not None:
        return {**DEFAULTS, **given}
    if OVERRIDE is not None:
        return {**DEFAULTS, **OVERRIDE}
    try:
        from . import backends

        return backends.load_settings()[0]["time_limits"]
    except Exception:  # no settings: the defaults
        return dict(DEFAULTS)


def get(key: str) -> float | None:
    value = all_now().get(key, DEFAULTS.get(key))
    return float(value) if value else None


def count(key: str) -> int | None:
    """A count limit (turns, tools): None for 제한 없음."""
    value = all_now().get(key, DEFAULTS.get(key))
    return int(value) if value else None


def message(key: str, seconds: float | None = None) -> str:
    """'<항목> 시간 제한(3분)에 닿았습니다: <what happens>. 설정 › 답변 › 시간 제한에서 바꿉니다.'"""
    item = BY_ID[key]
    seconds = get(key) if seconds is None else seconds
    return (f"'{item['label']}' {'한도' if item.get('unit') == 'count' else '시간 제한'}({human(seconds, key)})에 닿았습니다: {item['reached']}. "
            f"{WHERE}에서 바꾸거나 '제한 없음'으로 둘 수 있습니다.")


class Reached(Exception):
    def __init__(self, key: str, seconds: float):
        super().__init__(message(key, seconds))
        self.key, self.seconds = key, seconds


async def guard(key: str, awaitable):
    """`awaitable` under the limit of `key` (none: as it is). `Reached` names the item when it runs out."""
    limit = get(key)
    if not limit:
        return await awaitable
    try:
        return await asyncio.wait_for(awaitable, limit)
    except asyncio.TimeoutError:
        raise Reached(key, limit) from None


def view() -> dict:
    """What the settings table shows."""
    now = all_now()
    return {"items": [{"id": i["id"], "label": i["label"], "reached": i["reached"], "default": i["default"],
                       "unit": i.get("unit", "seconds"),
                       "least": i["least"], "most": i.get("most", MOST), "value": now.get(i["id"], i["default"])}
                      for i in ITEMS],
            "fixed": FIXED, "linked": linked_view()}


def linked_view() -> list[dict]:
    """The rows of the sub-workers' settings, with the values in force (`subwork.settings_view`)."""
    from . import subwork

    now = subwork.settings_view()
    return [{"id": row["id"], "label": row["label"], "reached": row["reached"],
             "fields": [{**{k: v for k, v in field.items() if k != "range"}, "value": now[field["key"]],
                         **({"least": now[field["range"]][0], "most": now[field["range"]][1]} if "range" in field else {})}
                        for field in row["fields"]]}
            for row in LINKED]


# --- a tool server's command --------------------------------------------------------------------

def mcp_args() -> list[str]:
    """`--limits tool_call=30,ext_call=0,...` (0: 제한 없음) for a tool server started now."""
    now = all_now()
    if all(now.get(key) == DEFAULTS[key] for key in TOOL_SERVER):
        return []  # the defaults: the tool server has them itself
    return ["--limits", ",".join(f"{key}={int(now.get(key) or 0)}" for key in TOOL_SERVER)]


def use_args(text: str | None) -> None:
    """In the tool server: what `--limits` said is what this process uses."""
    global OVERRIDE
    if not text:
        return
    given = {}
    for part in str(text).split(","):
        key, _, value = part.partition("=")
        if key in TOOL_SERVER and value.isdigit():
            with contextlib.suppress(ValueError):
                given[key] = check_one(key, int(value) or None)
    OVERRIDE = given
