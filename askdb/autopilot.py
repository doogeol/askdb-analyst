"""알아서 다하기 (전체 위임): a run that never stops to ask the person anything.

What it covers: 딥리서치, a question of a 자료 질문 conversation, and 'AI에게 시키기' wiki jobs. A run in this
mode decides by itself where it would otherwise wait (a clarifying question, the plan check, a choice), writes
each such decision down ('위임으로 자동 결정: …'), tells the model to decide ambiguities itself and to state
its assumptions, asks once more when the model asks a question anyway, and then ends with what it has and
lists the open questions. It is off unless the person turns it on.

What it never decides by itself (`GUARDED`): those stay exactly as guarded as without the mode. `decide`
is deny-by-default: only the kinds in `SAFE` are decided, anything else is refused.

This module is the only place the mode's words, settings and checks live, so that other branches meet it
at a few marked lines (research.py, web.py, web_wiki_ai.py, web_research.py)."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

NAME = "알아서 다하기"
HELP = "전체 위임: 질문과 계획 확인 없이 끝까지 진행합니다. 가정은 보고서에 적힙니다"
PREFIX = "위임으로 자동 결정: "
SETTINGS_FILE = "autopilot.json"
DEFAULTS = {"research": False, "wiki": False}
MAX_LINES = 40  # decisions, assumptions or open questions kept for one run
MAX_LINE = 300

# What the model is told (a note next to the question; the system prompt and the formats are not changed).
NOTE = ("[알아서 다하기 모드] 사람에게 되묻거나 확인을 구하지 마세요. 범위·기간·기준이 모호하면 가장 넓고 흔한 해석을 "
        "스스로 골라 끝까지 진행하고, 고른 해석은 답의 '가정한 것'(assumptions)에 적으세요. 진행 상황은 평소처럼 알립니다.")
RETRY = ("[알아서 다하기 모드] 방금 답은 사람에게 되물었습니다. 사람은 답할 수 없습니다. 스스로 정하고, 정한 것을 "
         "'가정한 것'으로 적은 뒤 끝까지 답하세요.")

# The pauses a run in this mode resolves by itself, with the decision it records.
SAFE = {
    "clarify": "되묻지 않고 질문을 가장 넓고 흔한 뜻으로 해석해 진행합니다",
    "plan": "세운 계획을 확인 없이 승인했습니다",
    "plan_fallback": "모델이 계획을 내지 않아 원래 질문 하나로 조사합니다",
    "continue": "확인 없이 다음 단계로 넘어갑니다",
    "scope": "대화에 정해 둔 범위를 그대로 씁니다",
    "sources": "쓸 수 있는 자료를 모두 찾아봅니다",
    "retry": "모델이 되물어 스스로 정하라고 한 번 더 요청했습니다",
    "open": "모델이 다시 되물어 지금까지 얻은 것으로 마치고 열린 질문으로 남깁니다",
    "new_note": "새 문서를 확인 없이 바로 만들었습니다",
    "new_title": "같은 제목의 문서가 있어 이름 뒤에 번호를 붙였습니다",
}
# Never decided by the mode: each stays behind the check it has without it.
GUARDED = {
    "write_outside": "프로젝트 밖에 쓰기",
    "network": "설정한 실시간 웹·외부 도구 허용 목록 밖의 네트워크 접근",
    "add_tool": "외부 도구·스킬 추가",
    "delete": "자료 삭제",
    "over_limit": "설정한 한도(모델 호출, 웹 쪽수·요청)를 넘는 사용",
    "write_sql": "읽기 전용 SELECT 밖의 데이터베이스 조작",
    "edit_page": "검토 없이 기존 위키 문서 고치기",
    "consent": "외부 연결·실시간 웹 사용 동의",
}


class Refused(Exception):
    """A kind the mode never decides by itself. The message is Korean."""

    def __init__(self, kind: str):
        what = GUARDED.get(kind, kind)
        super().__init__(f"알아서 다하기 모드에서도 자동으로 허락하지 않습니다: {what}")
        self.kind = kind


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def short(text, most: int = MAX_LINE) -> str:
    return " ".join(str(text or "").split())[:most]


def decide(kind: str, detail: str = "") -> dict:
    """The recorded decision of one pause: {"at", "kind", "text"}. Refused for a guarded or unknown kind."""
    if kind not in SAFE:
        raise Refused(kind)
    text = PREFIX + SAFE[kind] + (f" ({short(detail, 200)})" if detail else "")
    return {"at": now(), "kind": kind, "text": text}


def add_line(lines: list, text, most: int = MAX_LINES) -> None:
    text = short(text)
    if text and text not in lines and len(lines) < most:
        lines.append(text)


# --- does the model ask the person? -----------------------------------------------------------------

_ASKS = re.compile(
    r"(알려\s?주(세요|시겠|실\s?수)|말씀해\s?주|골라\s?주|선택해\s?주|정해\s?주|확인해\s?주(세요|시겠)|"
    r"원하시(나요|는지|면)|어느\s?(쪽|것)을?\s?원|할까요\s*\?|드릴까요\s*\?|진행할까요|괜찮을까요|좋을까요\s*\?|"
    r"주시겠어요|주시겠습니까|어떤\s?\S+(을|를)\s?원하)")
_ASKS_EN = re.compile(r"\b(could you|can you|please (clarify|confirm|specify|let me know)|would you like|"
                      r"do you want|which (one|option) (do|would) you)\b", re.I)


def asks_person(text) -> bool:
    """Whether a reply ends by asking the person something (its last few lines)."""
    lines = [line.strip() for line in str(text or "").strip().splitlines() if line.strip()]
    tail = "\n".join(lines[-4:])
    return bool(tail) and bool(_ASKS.search(tail) or _ASKS_EN.search(tail))


def question_of(text) -> str:
    """The question a reply asks, for the open questions: its last line with a question in it."""
    lines = [line.strip(" -*>#\t") for line in str(text or "").strip().splitlines() if line.strip()]
    for line in reversed(lines[-4:]):
        if "?" in line or _ASKS.search(line) or _ASKS_EN.search(line):
            return short(line)
    return short(lines[-1]) if lines else ""


# --- the person's setting ---------------------------------------------------------------------------

def settings_path() -> Path:
    from . import backends

    return backends.settings_path().parent / SETTINGS_FILE


def load() -> dict:
    try:
        given = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        given = {}
    out = dict(DEFAULTS)
    if isinstance(given, dict):
        out.update({k: given[k] for k in DEFAULTS if type(given.get(k)) is bool})
    return out


def save(changes: dict) -> dict:
    """ValueError (Korean) for a value that is not true or false."""
    out = load()
    for key, value in (changes or {}).items():
        if key not in DEFAULTS:
            continue
        if type(value) is not bool:
            raise ValueError(f"{key}: true 또는 false 여야 합니다.")
        out[key] = value
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from .research import _write

    _write(path, json.dumps(out, ensure_ascii=False, indent=1))
    return out


# --- 'keep on' of a conversation -------------------------------------------------------------------

def chats_path(project) -> Path:
    return project.root / "autopilot" / "chats.json"


def chats_on(project) -> dict:
    from . import chats

    try:
        found = json.loads(chats_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: True for k, v in found.items() if v is True and chats.ID.fullmatch(str(k))} if isinstance(found, dict) else {}


def chat_on(project, cid: str) -> bool:
    return bool(chats_on(project).get(cid))


def set_chat(project, cid: str, on: bool) -> bool:
    from .research import _write

    found = chats_on(project)
    if on:
        found[cid] = True
    else:
        found.pop(cid, None)
    path = chats_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, json.dumps(found))
    return on


# --- a question of a conversation --------------------------------------------------------------------

def with_note(extra, note: str = NOTE):
    """The chat's `agent.Extra` with the mode's note last."""
    from .agent import Extra

    return Extra(only=getattr(extra, "only", None), notes=[*(getattr(extra, "notes", None) or []), note])


def asked_back(found) -> bool:
    return found is not None and bool(getattr(found, "clarification", None) or asks_person(getattr(found, "text", "")))


DIRECT = ("사람에게 다시 묻지 마세요. 현재 질문과 자료로 판단할 수 있는 범위에서 가장 타당한 기준을 고르세요. "
          "그 기준을 assumptions에 기록하고, 판단할 수 없는 부분은 이유와 함께 설명하세요.")


async def direct_answer(once, extra):
    """Retry a legacy clarification once. This does not approve a plan, change scope or enable autopilot."""
    first, error = await once(extra)
    if error or not first or not first.clarification:
        return first, error
    second, error = await once(with_note(extra, DIRECT))
    if error or not second:
        return second, error
    if second.clarification:
        for candidate in (second, first):
            body = (candidate.text or "").strip()
            if body and body != candidate.clarification and not asks_person(body):
                second = candidate
                break
        else:
            second.text = "현재 자료에서 답을 뒷받침할 근거를 찾지 못했습니다. 자료 범위와 마지막 동기화 시각을 확인하세요."
        second.clarification = None
    if not second.assumptions:
        second.assumptions = ["추가 조건 없이 현재 질문과 선택한 자료 범위를 기준으로 해석했습니다."]
    second.input_tokens += first.input_tokens if second is not first else 0
    second.output_tokens += first.output_tokens if second is not first else 0
    return second, error


async def chat_answer(once, extra, log: dict):
    """(answer, error) of one question in the mode. `once(extra)` asks the model; a reply that asks the person
    is asked once more with `RETRY`, and a second one is ended with what it has and its question kept open."""
    found, error = await once(with_note(extra))
    if not asked_back(found):
        return found, error
    log["retried"] = True
    add_line(log["decisions"], decide("retry")["text"])
    first = found
    found, error = await once(with_note(with_note(extra), RETRY))
    if found is None:
        found, error = first, None
    if asked_back(found):
        add_line(log["open"], found.clarification or question_of(found.text))
        add_line(log["decisions"], decide("open")["text"])
        found.clarification = None
        if not (found.text or "").strip():
            found.text = "자료만으로는 끝까지 답하지 못했습니다. 아래 '확인할 것'을 보세요."
    return found, error


def new_log() -> dict:
    return {"on": True, "steps": [], "decisions": [], "assumptions": [], "open": [], "retried": False}


def summary(done: list, assumed: list, open_: list, head: str = "## 알아서 다하기 요약") -> str:
    """The closing block: 한 일 / 가정한 것 / 확인할 것."""
    def part(title, lines, empty):
        return [f"### {title}", *(f"- {line}" for line in lines)] if lines else [f"### {title}", f"- {empty}"]
    return "\n".join([head, "", *part("한 일", done, "-"), "", *part("가정한 것", assumed, "따로 가정한 것이 없습니다."),
                      "", *part("확인할 것", open_, "없습니다.")])


def chat_finish(found, queries: list, read: list, log: dict) -> dict:
    """The log of a finished question, and its closing block added to the answer's words."""
    steps = log["steps"]
    if queries:
        add_line(steps, f"읽기 전용 조회 {len(queries)}번")
    if read:
        add_line(steps, f"실시간 웹 {len(read)}건 읽음")
    if getattr(found, "evidence", None):
        add_line(steps, f"자료 근거 {len(found.evidence)}개 찾음")
    if getattr(found, "sql", None):
        add_line(steps, "조회 결과로 표를 만듦")
    add_line(steps, "답을 썼습니다")
    for line in getattr(found, "assumptions", None) or []:
        add_line(log["assumptions"], line)
    found.text = (found.text or "").rstrip() + "\n\n" + summary(steps, log["assumptions"], log["open"])
    return log


# --- 'AI에게 시키기' -----------------------------------------------------------------------------------

def note_job(result: dict) -> None:
    """'AI에게 시키기' in the mode: what the mode decided about a finished job, written into its result's log. A new note was
    saved the moment it was written (`aijobs.save_note`: the journal first, then the page: one way for every job), and
    stays a 초안 where the new-note flow puts it; here only its `made` (path, title) and the decisions are noted. A
    change to an existing page stays a proposal that waits for the person (GUARDED 'edit_page')."""
    log = result.setdefault("log", [])
    log.append("자료를 찾고 모델에게 글을 받았습니다" if (result.get("sent") or {}).get("snippets") else "모델에게 글을 받았습니다")
    if result.get("mode") != "new":
        log.append("기존 문서 고치기는 검토가 필요해 제안으로 남겼습니다")
        return
    saved = result.get("saved")
    if not isinstance(saved, dict) or not saved.get("path"):
        log.append("새 문서를 만들지 못해 제안으로 남겼습니다")
        return
    asked, title = short(result.get("title") or "새 문서"), saved.get("title") or result.get("title") or "새 문서"
    if re.fullmatch(re.escape(asked) + r" \(\d+\)", title):
        log.append(decide("new_title", title)["text"])  # the title was taken: the job numbered it
    log.append(decide("new_note", title)["text"])
    result["made"] = {"path": saved["path"], "title": title}
    result["notices"] = [x for x in result.get("notices") or [] if x.get("code") != "exists"]
