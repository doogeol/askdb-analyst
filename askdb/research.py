"""딥리서치: a broad question answered with a long, sourced report instead of one quick answer.

Steps (each written to disk as it ends, so a stopped or crashed research goes on where it was):
clarify → plan → research (each sub-question its own read-only answering run, a few at a time) →
review rounds (contradictions, gaps, a few follow-up sub-questions) → write (outline, sections,
summary) → check (every [S#] and every quote against the evidence ledger) → done.

Storage, under the project (and so in its backups): research/<rid>/
  state.json   phase, status, heartbeat, counts, settings of this run
  plan.json    the sub-questions with their scopes, expected evidence and status
  ledger.jsonl the evidence: one line per new source (stable id S1, S2 …) or per further reference
  findings/<qid>.json  what one sub-question found
  rounds.json  the review rounds
  sections/    outline.json, NN.md, summary.md
  report.md, check.json

The model for each stage uses the connection selected for this report. `concurrency()` is where the number of
sub-questions at once is read, `research_report.window_chars()` the size of one prompt.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime as dt
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path

from . import autopilot as ap
from . import keepsession
from . import live as livemod
from . import perf
from . import timing
from . import research_live as weblive
from . import research_plan as rp
from . import progress, document_language, waits, writing_styles, feature_spec
from . import research_report as rr
from . import subwork
from .config import Project

ID = re.compile(r"r[0-9a-f]{10}")
QID = re.compile(r"q[0-9]{1,3}")
FOLDER = "research"
STALE = 60  # seconds without a heartbeat after which a run that is not this process's is interrupted
HEARTBEAT = 5
MAX_TOKENS = 32_000
CONTINUES = 6  # continuations of a reply cut off by the output limit
RESERVE = 2_500  # characters of a prompt kept free for a continuation's tail
MAX_RESEARCHES = 200  # per project
MAX_SNIPPETS, SNIPPET_CHARS, SQL_ROWS = 5, 1200, 8
MAX_RESULT_ROWS = 200
DEEP_ROUNDS = 3  # follow-up review rounds of a '깊게' research (never fewer; 0 in the setting stays 0)
SECTION_MORE = 2  # sub-questions the check of one section may add, once
DIGEST_CHARS = 4000
SETTINGS_FILE = "research.json"
# 0.8.10: no ceiling on model calls and web reads unless the person sets one (None: 제한 없음); the running count
# of calls is shown, with a warning on cost.
NULLABLE = ("max_calls", "web_pages", "web_requests")
CONCURRENCY_MOST = 16
OLD_CONCURRENCY_DEFAULTS = (3, 8)  # old versions also wrote these when saving unrelated settings
OLD_CONCURRENCY_MOST = 20
DEFAULTS = {"numbered": True, "confirm_plan": None, "concurrency": CONCURRENCY_MOST, "max_calls": None, "max_rounds": 2,
            "web_pages": weblive.PAGES, "web_requests": weblive.REQUESTS, "used": False,
            "concurrency_set": False,  # True once a person saved the number of workers of a research
            "watch_seconds": 120}  # a running sub-question with no sign of life for this long is shown as '응답 없음'
RANGES = {"concurrency": (1, CONCURRENCY_MOST), "max_calls": (10, 4000), "max_rounds": (0, 5),
          "web_pages": (0, 2000), "web_requests": (0, 4000), "watch_seconds": (30, 3600)}
# 0.8.10 doubled the defaults. A settings file written before then holds every value, the defaults too (saving
# writes them all), so a value equal to an old default is read as "not chosen" and takes the new one.
LIMITS_VERSION, OLD_DEFAULTS = 2, {"max_calls": 150, "web_pages": 200, "web_requests": 400}
CANCEL = "askdb:research-control"  # the message of a cancel that skips or retries one sub-question (not a stop)
WRITE_NOW_GRACE = 90  # seconds the running sub-questions get to answer with what they read, after '바로 쓰기'
WRITE_NOW_FILE = "write-now"  # in the research folder: the tool servers of its sub-questions read no more pages
SAVE_EVERY = 1.0  # seconds between two saves for the screen while sub-questions tell what they do
SUB_PAGES = (10, 16)  # pages one sub-question may read (보통, 깊게); the research-wide ceiling stays as set
SLOW_WORDS = "느린 사이트"  # the reason a live read gives when it skips a slow host (live.SLOW)
SUB_RETRIES = 3
RETRY_INTERVAL = 30  # seconds after failure or the previous retry's completion, whichever comes later
# The desktop server runs its reports on one loop. A lock lives as long as anyone is using or waiting for it.
_RETRY_LOCKS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
PER_SUB, PER_TEXT = 3.0, 1.0  # minutes a sub-question and a writing call take, for the estimate

STATUS_WORDS = {"clarifying": "범위 확인", "planning": "계획 세우는 중", "waiting_plan": "계획 확인",
                "running": "진행 중", "stopped": "중지됨", "interrupted": "멈춤", "limit": "한도 도달",
                "failed": "실패", "done": "완료", "elsewhere": "다른 곳에서 진행 중"}
PHASE_WORDS = {"clarify": "범위 확인", "plan": "계획", "research": "조사", "review": "점검", "write": "작성",
               "check": "확인", "done": "완료"}
CEILING = "모델 호출 한도({n}회)에 닿아 멈췄습니다. 설정에서 한도를 올린 뒤 '이어서 하기'를 누르세요."
NOT_READY = "AI 연결이 준비되지 않았습니다: {reason}"


class ResearchError(Exception):
    def __init__(self, message: str, status: int = 409, code: str = "research"):
        super().__init__(message)
        self.message, self.status, self.code = message, status, code


class CeilingReached(Exception):
    pass


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _seconds_since(stamp: str | None) -> float | None:
    try:
        return (dt.datetime.now() - dt.datetime.fromisoformat(stamp)).total_seconds() if stamp else None
    except ValueError:
        return None


# --- settings ---------------------------------------------------------------------------------

def settings_path() -> Path:
    from . import backends

    return backends.settings_path().parent / SETTINGS_FILE


def load_settings() -> dict:
    try:
        given = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        given = {}
    out = dict(DEFAULTS)
    if isinstance(given, dict):
        older = given.get("limits") != LIMITS_VERSION
        for key, (low, high) in RANGES.items():
            if type(given.get(key)) is int and low <= given[key] <= high \
                    and not (older and OLD_DEFAULTS.get(key) == given[key]):
                out[key] = given[key]
            elif key in NULLABLE and key in given and given[key] is None:
                out[key] = None
        if given.get("confirm_plan") in (True, False, None):
            out["confirm_plan"] = given.get("confirm_plan")
        out["numbered"] = given.get("numbered") is not False
        out["used"] = given.get("used") is True
        workers = given.get("concurrency")
        if type(workers) is int and 1 <= workers <= OLD_CONCURRENCY_MOST:
            chosen = given.get("concurrency_set") is True
            if not chosen and workers in OLD_CONCURRENCY_DEFAULTS:
                workers = DEFAULTS["concurrency"]
            out["concurrency_set"] = chosen or workers != DEFAULTS["concurrency"]
            out["concurrency"] = min(workers, CONCURRENCY_MOST)
    return out


def save_settings(changes: dict) -> dict:
    """Checked, merged and written; ValueError (Korean) for a value out of range."""
    out = load_settings()
    for key, value in (changes or {}).items():
        if key in RANGES:
            low, high = RANGES[key]
            if value is None and key in NULLABLE:  # 제한 없음
                out[key] = None
                continue
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key}: {low}~{high} 사이의 정수여야 합니다.")
            out[key] = value
            if key == "concurrency":
                out["concurrency_set"] = True
        elif key == "numbered":
            if not isinstance(value, bool):
                raise ValueError("제목 번호를 켜거나 끄세요.")
            out[key] = value
        elif key == "confirm_plan":
            if value not in (True, False, None):
                raise ValueError("confirm_plan: true, false 또는 null 이어야 합니다.")
            out[key] = value
        elif key == "used":
            out[key] = value is True
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, json.dumps({**out, "limits": LIMITS_VERSION}, ensure_ascii=False, indent=1))
    return out


def confirm_first(settings: dict) -> bool:
    """'계획 확인 후 시작': on for the first research, then as set (auto-approve once used)."""
    return settings["confirm_plan"] if settings["confirm_plan"] is not None else not settings["used"]


def global_limit() -> int:
    """The most model runs the app takes at once: 설정 › 대화 '동시에 실행할 수' (the run queue's own total), never
    above `ASKDB_MAX_ASKS`."""
    from .web import max_asks

    try:
        from . import web_connections

        return max(1, min(web_connections.total(), max_asks()))
    except Exception:
        return max_asks()


LINKS = {"research": "딥리서치 설정 › 동시에 조사할 수", "chat": "설정 › 대화 › 동시에 실행할 수",
         "connection": "설정 › 연결 › 동시에 처리할 수"}


def explain(wanted: int, running: int, inflight: int, waiting_items: int, total: int,
            connection: int | None = None, others: int = 0, free: int | None = None, queued: int | None = None) -> dict:
    """Why fewer sub-questions run than the person set, in words: '8개로 설정 · 지금 3개 진행 (연결 한도 3)'.
    `running`: workers started, `inflight`: those holding a run-queue place (asking the model), `waiting_items`:
    items not started yet, `total`: places of the app, `connection`: places of the research's connection,
    `others`: places held by other runs, `free`: places free now, `queued`: workers known to wait for a place (None:
    those started and not asking). `link` names the setting that limits it."""
    reasons, link = [], None
    if total < wanted:
        reasons.append(f"전체 한도 {total}")
        link = "chat"
    if connection is not None and connection < wanted:
        reasons.append(f"연결 한도 {connection}")
        link = link or "connection"
    if (queued if queued is not None else running - inflight) > 0:
        if free == 1 and total > 1:
            reasons.append("마지막 한 자리는 사람 질문용")
        reasons.append(f"대기열: 다른 실행 {others}개" if others else "대기열")
    if inflight < wanted and running < wanted and not waiting_items and not reasons:
        reasons.append(f"남은 일 {running}개")
    line = f"{wanted}개로 설정 · 지금 {inflight}개 진행"
    if inflight < wanted and reasons:
        line += f" ({' / '.join(reasons)})"
    return {"wanted": wanted, "running": running, "inflight": inflight, "reasons": reasons, "line": line,
            "link": link, "link_text": LINKS.get(link or "")}


def wanted_workers(settings: dict) -> int:
    """Prefer an explicit research setting, then an agent preference, then the research default."""
    if settings.get("concurrency_set"):
        return min(settings["concurrency"], CONCURRENCY_MOST)
    # Read the preference once. The agent UI has its own range and would otherwise
    # turn an inherited value from an older release into its own default.
    try:
        given = json.loads(subwork.settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        given = {}
    workers = given.get("workers") if isinstance(given, dict) else None
    if type(workers) is int and 1 <= workers <= OLD_CONCURRENCY_MOST and workers != subwork.DEFAULTS["workers"]:
        return min(workers, CONCURRENCY_MOST)
    return DEFAULTS["concurrency"]


def settings_stamp() -> tuple:
    """When the research and agent settings files last changed: a running research that sees another stamp takes
    the number of workers they say from then on ('지금부터 N개씩')."""
    out = []
    for path in (settings_path(), subwork.settings_path()):
        try:
            out.append(path.stat().st_mtime_ns)
        except OSError:
            out.append(0)
    return tuple(out)


def concurrency(settings: dict | None = None) -> int:
    """Sub-questions answered at once: never above the global limit."""
    return max(1, min(wanted_workers(settings or load_settings()), global_limit()))


def settings_view() -> dict:
    s = load_settings()
    return {**{k: s[k] for k in ("max_calls", "max_rounds", "web_pages", "web_requests", "watch_seconds")},
            "numbered": s["numbered"], "concurrency": wanted_workers(s), "confirm_plan": confirm_first(s),
            "max_concurrency": min(CONCURRENCY_MOST, global_limit()),
            "max_web_pages": RANGES["web_pages"][1], "max_web_requests": RANGES["web_requests"][1]}


# --- the model seam ---------------------------------------------------------------------------

@dataclass
class Reply:
    text: str = ""
    cut: bool = False  # the output limit cut the reply
    evidence: list = field(default_factory=list)  # numbered snippets the run was given
    web: list = field(default_factory=list)  # live pages read: source, url, at, title, state
    sql: str | None = None
    result: dict | None = None
    chart: dict | None = None
    queries: list = field(default_factory=list)
    error: str | None = None
    tokens: tuple = (0, 0)
    backend: str = ""
    model: str = ""
    clarification: str | None = None  # the run asked the person instead of answering (알아서 다하기 asks again)
    assumptions: list = field(default_factory=list)


# asyncio tasks inherit the research's selected connection, never another concurrent report's.
_SELECTED = contextvars.ContextVar("askdb_research_connection", default=None)


def select_choice(project, node=None, request=None, saved=None):
    """Resolve once for the whole report. Resume the exact choice, rechecking current permissions."""
    from . import apps, backends, connections

    # current() also starts a proof of the default when enabled. Resolve the requested
    # connection first so only that connection is tested or receives a prompt.
    settings, file_error = backends.load_settings()
    if saved is not None:
        if not isinstance(saved, dict) or not saved.get("connection"):
            raise ResearchError("저장된 조사 연결을 확인할 수 없습니다.", code="bad_choice")
        request = saved
    elif request and not request.get("connection") and (request.get("model") or request.get("effort")):
        # An effort-only override belongs to the conversation's selected model.
        node = {**(node or {}), "model": request.get("model", (node or {}).get("model")),
                "effort": request.get("effort")}
    level = connections.named_level(settings, project, "chat", node, request)
    if level:
        _, name, model, effort = level
        if not isinstance(name, str) or name not in backends.BACKENDS:
            raise ResearchError("사용할 수 없는 AI 연결입니다.", code="connection_unavailable")
        try:
            model = backends.check_model(model, name)
            if name in apps.ADAPTERS:
                effort = apps.check_effort(apps.ADAPTERS[name], effort)
            elif effort is not None and (not isinstance(effort, str) or not backends.EFFORT_ID.fullmatch(effort)):
                raise ValueError("추론 강도를 확인하세요.")
        except ValueError as exc:
            raise ResearchError(str(exc), 400, "bad_choice") from None
        if saved is not None:
            choice = backends.Choice(name, model, "saved", effort)
        else:
            choice = connections.choice_for(settings, name, model, effort)
            # The app adapter normally uses the settings' effort. Accept an explicit level too.
            if name in apps.ADAPTERS and effort:
                choice.variant = effort
        status = connections.status(settings, choice.backend, project=project, choice=choice, file_error=file_error)
    else:
        settings, choice, status = backends.current()
        if choice.backend is not None:
            ok, reason = connections.allowed(settings, project, choice.backend)
            if not ok:
                raise ResearchError(reason, code="connection_unavailable")
    if not status["ready"]:
        raise ResearchError(NOT_READY.format(reason=status["reason"]), code="ai_not_ready")
    return choice


def save_choice(store, choice):
    """Persist identifiers only. A model's display label is not necessarily its command-line ID."""
    from . import backends, connections

    settings, _ = backends.load_settings()
    picked = {"connection": choice.backend, "model": choice.model, "effort": choice.variant}
    label, model = backends.labels(choice, settings)
    store.save_state({**store.state(), "picked": picked, "connection": connections.entry_connection(settings, choice),
                      "backend": label, "model": model, "effort": choice.variant})


def connection(purpose: str):
    """All phases and queue tickets of the same investigation use the same connection."""
    picked = _SELECTED.get()
    if picked is not None:
        return picked
    from . import backends

    _, choice, status = backends.current()
    if not status["ready"]:
        raise ResearchError(NOT_READY.format(reason=status["reason"]), code="ai_not_ready")
    return choice


# What one sub-question's run tells its research while it runs: `(kind, info)` with kind "step" (a timeline step:
# kind, name, ms, more), "web" (a 근거 line), "sql", "phase", "alive". Durations and addresses only, never text.
EVENTS: contextvars.ContextVar = contextvars.ContextVar("askdb_research_events", default=None)


def _tell(what: str, /, **info) -> None:
    listener = EVENTS.get()
    if listener is not None:
        try:
            listener(what, info)
        except Exception:  # what the screen is told never breaks the run
            pass


class Models:
    """How a research asks a model. Tests give their own object with the same `run`."""

    async def run(self, purpose: str, *, project: Project, prompt: str, tools: bool = False,
                  scopes: list | None = None, live: bool = False, extra=None, gate=None,
                  max_tokens: int = MAX_TOKENS) -> Reply:
        choice = connection(purpose)
        from . import backends, connections

        def check_access():
            # A project may be restricted while this task waits for a queue slot.
            if _SELECTED.get() is not None:
                settings, _ = backends.load_settings()
                ok, reason = connections.allowed(settings, project, choice.backend)
                if not ok:
                    raise ResearchError(reason, code="connection_unavailable")

        label, model_label = backends.labels(choice)
        if not tools:
            from . import wiki_ai, wiki_build

            check_access()
            cut = False
            with wiki_build.empty_project() as root:
                try:
                    text = await backends.complete(choice, prompt, root, max_tokens=max_tokens, loose=True)
                except backends.Cut as exc:
                    text, cut = exc.partial or "", True
            return Reply(text=wiki_ai.unwrapped(text), cut=cut, backend=label, model=model_label)
        from . import web

        queries: list = []
        holder = gate if gate is not None else _nothing()
        timeline = timing.Timeline()  # this sub-question's 시간 내역, told step by step to the research's meter
        timeline.on_phase = lambda phase: _tell("phase", phase=phase)
        timeline.listener = lambda kind, name, ms, more: _tell("step", kind=kind, name=name, ms=ms, more=more)
        token = timing.CURRENT.set(timeline)

        def queried(sql: str) -> None:
            queries.append(sql)
            _tell("sql")

        try:
            async with holder:
                check_access()
                with keepsession.without():  # each sub-question is a one-shot session of its own
                    found, error = await web.answer(project, prompt, [], choice, queried,
                                                    lambda phase, *a, **k: _tell("phase", phase=phase),
                                                    extra=extra, cite=True, live_ok=live,
                                                    on_web=lambda item: _tell("web", item=item),
                                                    on_activity=lambda: _tell("alive"))
        finally:
            timing.CURRENT.reset(token)
        if found is None:
            if not error:
                raise backends.IncompleteResearchReply("답을 받지 못했습니다.", [])
            return Reply(error=error, queries=queries, backend=label, model=model_label)
        if not found.text and getattr(found, "budget", None):
            error = error or "모델의 도구 호출 한도에 도달했습니다."
        return Reply(text=found.text or "", evidence=list(found.evidence or []), web=list(found.web or []),
                     sql=found.sql, result=found.result, chart=found.chart, queries=queries, error=error,
                     tokens=(found.input_tokens, found.output_tokens), backend=found.backend or label,
                     model=found.model or model_label, clarification=getattr(found, "clarification", None),
                     assumptions=list(getattr(found, "assumptions", None) or []))


class _nothing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Counted:
    """The gate or slot a worker holds, counted ('지금 N개 진행') and timed: the wait for it is 대기열 time."""

    def __init__(self, engine, holder, sub: str | None = None):
        self.engine, self.holder, self.sub = engine, holder, sub
        self.held = None

    async def __aenter__(self):
        meter = self.engine.meter
        waited = None if isinstance(self.holder, _nothing) else meter.begin("queue", sub=self.sub)
        try:
            await self.holder.__aenter__()
        finally:
            if waited is not None:
                meter.end(waited)
        self.engine.inflight += 1
        info = self.engine.subs.get(self.sub) if self.sub else None
        if info is not None:
            info.update(queued=False, last=time.monotonic(), what="모델 응답 기다리는 중")
            self.held = info["hold"] = meter.hold("model", sub=self.sub)
        return self

    async def __aexit__(self, *exc):
        self.engine.inflight -= 1
        if self.held is not None:
            self.engine.meter.end(self.held)
            info = self.engine.subs.get(self.sub)
            if info is not None:
                info["hold"] = None
        return await self.holder.__aexit__(*exc)


MODELS = Models()


async def run_model(purpose: str = "research", **kwargs) -> Reply:
    """The one way a research asks a model (see `Models.run`)."""
    return await MODELS.run(purpose, **kwargs)


# --- storage ----------------------------------------------------------------------------------

def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def folder(project: Project) -> Path:
    return project.root / FOLDER


def size_of(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


class Store:
    """The files of one research. The engine is the only writer while it runs."""

    def __init__(self, project: Project, rid: str):
        if not ID.fullmatch(str(rid)):
            raise ResearchError("조사를 찾을 수 없습니다.", 404, "not_found")
        self.project, self.id = project, rid
        self.dir = folder(project) / rid
        self.findings = self.dir / "findings"
        self.sections = self.dir / "sections"

    def exists(self) -> bool:
        return (self.dir / "state.json").is_file()

    def must_exist(self) -> "Store":
        if not self.exists():
            raise ResearchError("조사를 찾을 수 없습니다.", 404, "not_found")
        return self

    def state(self) -> dict:
        return _read_json(self.dir / "state.json", {})

    def save_state(self, state: dict) -> None:
        state["updated_at"] = now()
        _write(self.dir / "state.json", json.dumps(state, ensure_ascii=False, indent=1))

    def plan(self) -> dict:
        return _read_json(self.dir / "plan.json", {"approved": False, "questions": []})

    def save_plan(self, plan: dict) -> None:
        _write(self.dir / "plan.json", json.dumps(plan, ensure_ascii=False, indent=1))

    def rounds(self) -> list:
        return _read_json(self.dir / "rounds.json", [])

    def save_rounds(self, rounds: list) -> None:
        _write(self.dir / "rounds.json", json.dumps(rounds, ensure_ascii=False, indent=1))

    def finding(self, qid: str) -> dict | None:
        return _read_json(self.findings / f"{qid}.json", None)

    def save_finding(self, qid: str, data: dict) -> None:
        self.findings.mkdir(parents=True, exist_ok=True)
        _write(self.findings / f"{qid}.json", json.dumps(data, ensure_ascii=False, indent=1))

    def drop_finding(self, qid: str) -> None:
        (self.findings / f"{qid}.json").unlink(missing_ok=True)

    def ledger(self) -> "Ledger":
        return Ledger(self.dir / "ledger.jsonl")

    def report(self) -> str | None:
        try:
            return (self.dir / "report.md").read_text(encoding="utf-8")
        except OSError:
            return None

    def drop_writing(self) -> None:
        """What the write and check steps made: they are made again from the findings."""
        shutil.rmtree(self.sections, ignore_errors=True)
        for name in ("report.md", "check.json"):
            (self.dir / name).unlink(missing_ok=True)


def new_store(project: Project, chat: str | None, question: str, settings: dict | None = None,
              scope: list | None = None, autopilot: bool = False) -> Store:
    settings = settings or load_settings()
    base = folder(project)
    base.mkdir(parents=True, exist_ok=True)
    if sum(1 for p in base.iterdir() if ID.fullmatch(p.name)) >= MAX_RESEARCHES:
        raise ResearchError(f"조사는 프로젝트마다 {MAX_RESEARCHES}개까지입니다. 지난 조사를 지운 뒤 다시 하세요.", code="too_many")
    while True:
        store = Store(project, "r" + secrets.token_hex(5))
        if not store.dir.exists():
            break
    store.dir.mkdir()
    deep = subwork.deep()
    rounds = settings["max_rounds"]
    store.save_state({
        "id": store.id, "chat": chat, "question": question, "scope": list(scope or []),
        "numbered": settings.get("numbered", True),
        "created_at": now(), "started_at": None, "phase": "clarify", "status": "planning",
        "heartbeat": None, "owner": None, "last_activity": "시작을 기다리는 중", "calls": 0,
        "max_calls": settings["max_calls"], "max_rounds": max(rounds, DEEP_ROUNDS) if deep and rounds else rounds,
        "depth": "deep" if deep else "normal", "concurrency": wanted_workers(settings), "confirm": confirm_first(settings),
        "clarify": {"questions": [], "answers": None, "skipped": False, "done": False},
        "round": 0, "review_done": False, "entry": None, "error": None, "stop_reason": None,
        "web": {"pages": 0, "requests": 0, "max_pages": settings["web_pages"],
                "max_requests": settings["web_requests"], "skipped": False},
        "tokens": [0, 0], "backend": "", "model": "", "check": None, "seconds": 0.0,
        # 알아서 다하기: no wait for the person; what was decided instead, the model's assumptions, open questions
        "autopilot": autopilot is True, "decisions": [], "assumptions": [], "open_questions": []})
    return store


def list_ids(project: Project, chat: str | None = None) -> list[str]:
    base = folder(project)
    if not base.is_dir():
        return []
    found = []
    for p in base.iterdir():
        if ID.fullmatch(p.name) and (p / "state.json").is_file():
            state = Store(project, p.name).state()
            if isinstance(state, dict) and (chat is None or state.get("chat") == chat):
                found.append((state.get("created_at") or "", p.name))
    return [rid for _, rid in sorted(found)]


def delete(project: Project, rid: str) -> None:
    store = Store(project, rid).must_exist()
    shutil.rmtree(store.dir)
    with contextlib.suppress(OSError, ValueError):
        keepsession.drop_unit(project, "research", rid)  # 대화 세션 유지: its transcript goes too


# --- the evidence ledger ----------------------------------------------------------------------

def clean_snippet(text) -> str:
    """A snippet as the ledger keeps it: secret-looking values replaced (as stored chunks already are), short."""
    from .ingest import redact

    return redact(str(text or "")[:SNIPPET_CHARS * 2])[0][:SNIPPET_CHARS]


def key_of(item: dict) -> str:
    """What makes two evidence items the same source."""
    kind = item["kind"]
    if kind == "web":
        return "web:" + re.sub(r"#.*$", "", str(item.get("url") or "")).rstrip("/").lower()
    if kind == "sql":
        return "sql:" + hashlib.sha256(" ".join(str(item.get("locator") or "").split()).lower().encode()).hexdigest()[:16]
    return f"{kind}:{item.get('path') or item.get('locator')}"


class Ledger:
    """Append-only JSON lines. A source keeps the id it got first; later references add snippets and
    sub-questions to it."""

    def __init__(self, path: Path):
        self.path = path
        self.sources: dict[str, dict] = {}  # id -> source
        self.keys: dict[str, str] = {}  # key -> id
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue  # a line cut by a crash
            self._fold(item)

    def _fold(self, item: dict) -> None:
        if item.get("t") == "source" and item.get("id") and item.get("key") not in self.keys:
            source = {k: v for k, v in item.items() if k != "t"}
            source.setdefault("snippets", [])
            source.setdefault("questions", [])
            self.sources[source["id"]] = source
            self.keys[source["key"]] = source["id"]
        elif item.get("t") == "ref" and item.get("id") in self.sources:
            source = self.sources[item["id"]]
            if item.get("q") and item["q"] not in source["questions"]:
                source["questions"].append(item["q"])
            snippet = item.get("snippet")
            if snippet and snippet not in source["snippets"] and len(source["snippets"]) < MAX_SNIPPETS:
                source["snippets"].append(snippet)

    def _append(self, item: dict) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        self._fold(item)

    def add(self, item: dict, qid: str) -> str:
        """The id of the item's source, made when it is new."""
        key = key_of(item)
        snippet = clean_snippet(item.get("snippet"))
        if key in self.keys:
            sid = self.keys[key]
            source = self.sources[sid]
            if qid not in source["questions"] or (snippet and snippet not in source["snippets"]):
                self._append({"t": "ref", "id": sid, "q": qid, "snippet": snippet})
            return sid
        sid = f"S{len(self.sources) + 1}"
        while sid in self.sources:
            sid = f"S{int(sid[1:]) + 1}"
        self._append({"t": "source", "id": sid, "key": key, "kind": item["kind"],
                      "title": rp.one_line(item.get("title"), 200), "locator": rp.one_line(item.get("locator"), 500),
                      "url": item.get("url") or "", "path": item.get("path") or "", "at": item.get("at") or now(),
                      "snippets": [snippet] if snippet else [], "questions": [qid]})
        return sid

    def add_snippet(self, sid: str, snippet: str) -> None:
        snippet = clean_snippet(snippet)
        if sid in self.sources and snippet and snippet not in self.sources[sid]["snippets"]:
            self._append({"t": "ref", "id": sid, "snippet": snippet})

    def listed(self) -> list[dict]:
        return sorted(self.sources.values(), key=lambda s: int(s["id"][1:]))


def rows_text(result: dict | None) -> str:
    if not result or not result.get("columns"):
        return ""
    lines = [" | ".join(map(str, result["columns"]))]
    lines += [" | ".join("" if v is None else str(v) for v in row) for row in (result.get("rows") or [])[:SQL_ROWS]]
    return "\n".join(lines)


def evidence_of(reply: Reply) -> tuple[list[dict], dict]:
    """(evidence items of one sub-question's run, {ref: index into the items}) — refs as the model may
    write them: the snippet number, the page address, "sql"."""
    items, refs = [], {}
    for snip in reply.evidence:
        source, path = str(snip.get("source") or ""), str(snip.get("path") or "")
        kind = "wiki" if source == "wiki" else "doc"
        title = snip.get("section") or snip.get("spec") or path
        refs[str(snip.get("n"))] = len(items)
        items.append({"kind": kind, "title": title, "path": f"{source}/{path}",
                      "locator": f"{source}/{path}:{snip.get('lines') or ''}".rstrip(":"),
                      "snippet": str(snip.get("content") or "")[:SNIPPET_CHARS]})
    for event in reply.web:
        if event.get("state") != "ok" or not event.get("url"):
            continue
        refs[str(event["url"]).rstrip("/")] = len(items)
        items.append({"kind": "web", "title": event.get("title") or event["url"], "url": event["url"],
                      "locator": event["url"], "at": event.get("at") or now(), "snippet": ""})
    if reply.sql:
        refs["sql"] = len(items)
        items.append({"kind": "sql", "title": "조회: " + rp.one_line(reply.sql, 80), "locator": rp.one_line(reply.sql, 500),
                      "snippet": rows_text(reply.result)})
    return items, refs


def ref_index(ref: str, refs: dict) -> int | None:
    ref = str(ref).strip().strip("[]")
    for form in (ref, ref.rstrip("/"), ref.lower(), re.sub(r"^n\s*=?\s*", "", ref)):
        if form in refs:
            return refs[form]
    return None


# --- the estimate -----------------------------------------------------------------------------

def estimate(n: int, rounds: int, limit: int, deep: bool = False) -> dict:
    sections = min(max(n, rr.MIN_SECTIONS), rr.MAX_SECTIONS)
    calls = 2 + n + rounds * (1 + rp.MAX_FOLLOWUPS) + 1 + sections + 1
    minutes = math.ceil(math.ceil(n / max(limit, 1)) * PER_SUB
                        + rounds * (PER_TEXT + math.ceil(rp.MAX_FOLLOWUPS / max(limit, 1)) * PER_SUB)
                        + (sections + 2) * PER_TEXT)
    workers = min(max(limit, 1), max(n, 1))
    extra = ""
    if deep:  # each section is checked once; a check that finds something asks up to two more things and rewrites
        calls += sections
        minutes += math.ceil(sections / max(limit, 1)) * math.ceil(PER_TEXT)
        extra = f" 깊게: 절마다 점검을 하며, 점검에서 문제가 나오면 최대 {sections * (SECTION_MORE + 1)}회 더 부릅니다."
    return {"calls": calls, "minutes": minutes, "workers": workers,
            "text": f"모델 호출 약 {calls}회, 예상 시간 약 {minutes}분 (연결된 모델과 자료 양에 따라 크게 달라집니다). "
                    f"일꾼 {workers}명이 나눠 합니다.{extra} {subwork.COST_NOTE}"}


def plan_rows(state: dict) -> int:
    """The most sub-questions a plan may hold when a person edits it."""
    if state.get("depth") != "deep":
        return rp.MAX_QUESTIONS + 2 * rp.MAX_FOLLOWUPS
    return rp.DEEP_QUESTIONS + state.get("max_rounds", DEEP_ROUNDS) * rp.MAX_FOLLOWUPS + SECTION_MORE * rr.MAX_SECTIONS


# --- the engine -------------------------------------------------------------------------------

def joined(text: str, more: str) -> str:
    """A cut reply and its continuation, without the words the continuation repeats."""
    for size in range(min(len(text), len(more), 400), 9, -1):
        if text.endswith(more[:size]):
            return text + more[size:]
    return text + more


def before_last(prompt: str, extra: str) -> str:
    head, _, last = prompt.rstrip("\n").rpartition("\n")
    return f"{head}{extra}\n{last}"


class Engine:
    """Runs one research from where it stands to the next point that waits for the person, or to the end.

    `models`: an object with `run(purpose, **kw) -> Reply` (default `MODELS`). `gate`: an async context
    manager each sub-question holds while it runs (the app's own answer slots). `extra`: the chat's
    `agent.Extra` (scope narrowing and notes), handed to every sub-question. `on_done(store, state,
    report) -> entry id | None` posts the report to the chat. `owner` marks the process that runs it. `slot()`
    is the run-queue place a worker's writing or checking call holds (the sub-questions hold `gate`)."""

    spec = False  # Only a research initialized with the detailed feature template uses grouped chapters.
    autopilot = False  # 알아서 다하기: set from the stored research when it is made
    slot = None  # the sub-workers' place in the run queue, when the caller gives one

    def __init__(self, project: Project, rid: str, *, models=None, settings: dict | None = None, gate=None,
                 extra=None, on_done=None, on_change=None, live_names: list[str] | None = None, reader=None,
                 owner: str = "", skip_clarify: bool = False, approve: bool = False, scopes: list | None = None,
                 slot=None, capacity=None, choice=None):
        self.project, self.store = project, Store(project, rid).must_exist()
        self.models = models or MODELS
        self.choice = choice
        self.settings = settings or load_settings()
        self.gate, self.extra, self.on_done, self.on_change = gate, extra, on_done, on_change
        self.live_names = live_names
        self.reader, self.owner = reader, owner or f"pid{os.getpid()}"
        self.slot = slot
        self.capacity = capacity  # () -> {"total", "connection", "others", "free"} of the run queue (the app's)
        self.inflight = 0  # workers holding their place (gate or slot): asking a model now
        self.skip_clarify, self.approve = skip_clarify, approve
        self.scopes = scopes or self.store.state().get("scope_limit") or None  # `askdb research --scope`
        self.state = self.store.state()
        # Old plans awaiting approval can carry a worker count above today's maximum.
        self.state["concurrency"] = max(1, min(int(self.state.get("concurrency") or 1), CONCURRENCY_MOST))
        self.language = document_language.Guard(self.state.get("question"), project=project, chat=self.state.get("chat"))
        self.spec = feature_spec.selected(self.state.get("writing_style"))
        self.writing = (feature_spec.outline_note() if self.spec else
                        writing_styles.instruction(self.state.get("writing_style")))
        self.autopilot = self.state.get("autopilot") is True
        self.prompts: list[tuple[str, int]] = []  # (purpose, characters) of every prompt sent, for tests
        self.held = [0, 0]  # pages and requests reserved by the sub-questions that are running
        self.clock = time.monotonic()
        self.progress: str | None = None  # its run in `progress` (예상 시간 in the status bar)
        self.stamp = settings_stamp()  # a later change of the settings is taken by `wanted`
        self.meter = perf.Meter(slots=self.state.get("concurrency") or 1)  # 성능: durations and counts only
        self.subs: dict[str, dict] = {}  # running sub-questions: started, last sign of life, what, hold
        self.tasks: dict[str, asyncio.Task] = {}  # the task of each running sub-question (skip, retry)
        self.control: dict[str, str] = {}  # qid -> "skip" | "retry", asked by the person
        self.retry_waiting: set[str] = set()  # no worker or connection occupied during the delay
        self.write_now = bool(self.state.get("write_now"))  # '지금까지 모은 것으로 바로 쓰기'
        self.cut_timer = None
        self.sub_times: list[float] = []  # seconds of the sub-questions that finished in this run
        self.text_times: list[float] = []  # seconds of the writing calls
        self.saved_at = 0.0
        self.previous = None  # the last finished research's 성능, for '지난 실행 대비'
        live = self.state.get("live") or {}
        self.live = {"pages": live.get("pages", 0), "tried": live.get("tried", 0), "slow": live.get("slow", 0),
                     "last": live.get("last")}

    # -- bookkeeping

    def save(self, **changes) -> None:
        self.state.update(changes)
        self.state["heartbeat"] = now()
        self.state["live"] = dict(self.live)
        if time.monotonic() - self.saved_at >= SAVE_EVERY or "status" in changes or "phase" in changes:
            self.state["perf"] = self.perf_summary(running=True)
            self.state["eta"] = self.eta()
        self.saved_at = time.monotonic()
        self.store.save_state(self.state)
        progress.beat(self.progress)
        if self.on_change:
            self.on_change(self.store.id)

    def perf_summary(self, running: bool) -> dict:
        self.meter.slots = self.limit()
        cap = {}
        with contextlib.suppress(Exception):
            cap = (self.capacity() if self.capacity else None) or {}
        hints = {}
        parallel = (self.state.get("workers") or {}).get("parallel") or {}
        if parallel.get("reasons"):
            hints = {"queue_reason": " / ".join(parallel["reasons"]), "queue_link": parallel.get("link")}
        elif cap.get("connection"):
            hints = {"queue_reason": f"연결 한도 {cap['connection']}", "queue_link": "connection"}
        slow = self.state.get("slow_hosts") or []
        if slow:
            hints["slow_host"] = ", ".join(slow[:3])
        return self.meter.summary(running=running, previous=self.previous, hints=hints)

    def eta(self) -> dict | None:
        """Seconds left, from what this run measured: the sub-questions' median time over the free places, the
        rounds and the writing at the writing calls' median. None before the first sub-question ended."""
        if not self.sub_times:
            return None
        median = sorted(self.sub_times)[len(self.sub_times) // 2]
        text = sorted(self.text_times)[len(self.text_times) // 2] if self.text_times else PER_TEXT * 60
        plan = self.store.plan()["questions"]
        pending = sum(1 for q in plan if q["status"] == "pending")
        running = [time.monotonic() - info["started"] for info in self.subs.values()]
        workers = self.limit()
        left = len(self.retry_waiting) * (RETRY_INTERVAL + median)
        if self.state["phase"] in ("research", "review"):
            left += math.ceil(pending / workers) * median if pending else 0
            if running:
                left += max(0.0, median - sum(running) / len(running))
            rounds = 0 if self.write_now else max(0, self.state.get("max_rounds", 0) - self.state.get("round", 0))
            left += rounds * (text + median)
        if self.state["phase"] in ("research", "review", "write"):
            total = (self.state.get("writing") or [0, min(max(len(plan), rr.MIN_SECTIONS), rr.MAX_SECTIONS)])[1]
            done = (self.state.get("writing") or [0, 0])[0]
            left += (math.ceil(max(0, total - done) / workers) + 2) * text
        return {"seconds": round(left), "at": now()}

    def activity(self, text: str) -> None:
        self.save(last_activity=text)

    def decided(self, kind: str, detail: str = "") -> None:
        """알아서 다하기: one pause resolved by itself, written down (`autopilot.decide` refuses a guarded kind)."""
        made = ap.decide(kind, detail)
        decisions = self.state.setdefault("decisions", [])
        if len(decisions) < ap.MAX_LINES * 2:
            decisions.append({"at": made["at"], "text": made["text"]})
        self.save(last_activity=made["text"])

    def noted(self, key: str, text) -> None:
        ap.add_line(self.state.setdefault(key, []), text)

    def _at_ceiling(self) -> bool:
        return self.state["max_calls"] is not None and self.state["calls"] >= self.state["max_calls"]

    def call(self) -> None:
        if self._at_ceiling():
            raise CeilingReached()
        self.save(calls=self.state["calls"] + 1)
        progress.event(self.progress, turn=self.state["calls"])  # the live count in the status bar

    def window(self) -> int:
        return rr.window_chars() - RESERVE - len(self.language.rule) - len(self.writing) - (96 if self.writing else 4)

    def note_reply(self, reply: Reply) -> None:
        tokens = self.state.get("tokens") or [0, 0]
        self.state["tokens"] = [tokens[0] + reply.tokens[0], tokens[1] + reply.tokens[1]]
        if reply.backend:
            self.state["backend"], self.state["model"] = reply.backend, reply.model

    async def _write_run(self, purpose: str, prompt: str) -> Reply:
        """A call without tools: a turn of this research's kept session (대화 세션 유지); a sub-worker's call is a
        one-shot session of its own (the kept session is the main run's)."""
        if subwork.inside():
            with keepsession.without():
                return await self.models.run(purpose, project=self.project, prompt=prompt, tools=False)
        with keepsession.unit(self.project, "research", self.store.id):
            return await self.models.run(purpose, project=self.project, prompt=prompt, tools=False)

    async def text(self, purpose: str, prompt: str) -> str:
        """One writing call, continued while the output limit cuts it. 알아서 다하기: the mode's note goes with it,
        and a reply that asks the person is asked once more, then kept with its question open."""
        if not self.autopilot:
            return await self._text(purpose, prompt)
        told = self._with(prompt, ap.NOTE)
        text = await self._text(purpose, told)
        if not ap.asks_person(text):
            return text
        self.decided("retry", purpose)
        again = await self._text(purpose, self._with(told, ap.RETRY))
        if ap.asks_person(again):
            self.noted("open_questions", ap.question_of(again))
            self.decided("open", purpose)
        return again

    def _with(self, prompt: str, note: str) -> str:
        more = before_last(prompt, "\n" + note)
        return more if len(more) <= rr.window_chars() else prompt

    async def _text(self, purpose: str, prompt: str) -> str:
        prompt = document_language.told(prompt, self.language.rule)
        attach = purpose == "research-outline" or (not self.spec and purpose in ("research-summary", "research-section"))
        if self.writing and attach and "Rewrite the following" not in prompt:
            note = self.writing + "\n이는 완성본의 구성입니다. 이 호출에서는 지정된 부분과 응답 형식만 지키세요."
            prompt = document_language.told(prompt, note)
        if len(prompt) > rr.window_chars():
            raise ResearchError("내부 오류: 프롬프트가 창 크기를 넘었습니다.")
        self.call()
        self.prompts.append((purpose, len(prompt)))
        reply = await self._written(purpose, prompt)
        self.note_reply(reply)
        if reply.error and not reply.text:
            raise ResearchError(reply.error, code="model")
        text = reply.text
        for _ in range(CONTINUES):
            if not reply.cut:
                break
            self.activity("끊긴 답을 이어 받는 중")
            more = before_last(prompt, rr.CONTINUE.format(tail=rp.guard(text[-1500:])))
            self.call()
            self.prompts.append((purpose, len(more)))
            reply = await self._written(purpose, more)
            self.note_reply(reply)
            text = joined(text, reply.text)
        return text

    async def _checked(self, text: str, evidence=()) -> str:
        """Check generated prose only. The ledger, citations, quotes and machine-readable protocol stay intact."""
        language = self.language
        if evidence:
            language = document_language.Guard(self.state["question"], evidence, project=self.project, chat=self.state.get("chat"))

        async def rewrite(request):
            if self.state.get("max_calls") is not None and self.state["calls"] >= self.state["max_calls"]:
                return None
            try:
                return await self._text("research-section", request + "\n" + rp.TOOL_LINE)
            except ResearchError as exc:
                if exc.code != "model":
                    raise
                return None

        return await language.checked(text, rewrite)

    async def _written(self, purpose: str, prompt: str) -> Reply:
        slot = getattr(self, "slot", None)
        holder = slot() if slot is not None else _nothing()
        async with self.counted(holder) if subwork.inside() else holder:
            began = time.monotonic()
            token = self.meter.begin("model", purpose)
            reply = None
            try:
                reply = await self._write_run(purpose, prompt)
                return reply
            finally:
                tokens = getattr(reply, "tokens", None) or (0, 0)
                self.meter.end(token, tokens_in=tokens[0] or None, tokens_out=tokens[1] or None)
                self.text_times.append(time.monotonic() - began)

    def available(self) -> list[str]:
        """Scopes this research can use: the documents, wiki and tables always; the live web only with a site
        the person turned live and agreed to."""
        names = self.live_names if self.live_names is not None else weblive.allowed(
            self.project, getattr(self.extra, "only", None))
        self.live_names = names
        return [s for s in rp.SCOPES if (s != "web" or names) and (not self.scopes or s in self.scopes)] or ["docs"]

    # -- the run

    async def run(self) -> dict:
        """Drive to the next wait or the end. Never raises but for cancellation; the state says what happened."""
        choice = self.choice
        if choice is None and "picked" in self.state:  # A web research resumed at the command line.
            try:
                choice = select_choice(self.project, saved=self.state["picked"])
            except ResearchError as exc:
                self.save(status="failed", error=exc.message, owner=None)
                return self.state
        token = _SELECTED.set(choice)
        try:
            return await self._run()
        finally:
            _SELECTED.reset(token)

    async def _run(self) -> dict:
        self.save(status="planning" if self.state["phase"] in ("clarify", "plan") else "running",
                  owner=self.owner, error=None, stop_reason=None,
                  started_at=self.state.get("started_at") or now())
        self.previous = previous_perf(self.project, self.store.id)
        beat = asyncio.create_task(self._beat())
        questions = self.store.plan()["questions"]
        self.progress = progress.start(
            "research", progress.key_of("research", self.state.get("backend"), self.state.get("model")), "딥리서치",
            units=len(questions) or rp.MAX_QUESTIONS // 2, stop=asyncio.current_task().cancel)
        progress.event(self.progress, "running", done=sum(q["status"] in ("done", "failed") for q in questions))
        progress.CURRENT.set(self.progress)
        try:
            await self._drive()
        except asyncio.CancelledError:
            self._stopped("stopped", "중지했습니다.")
            raise
        except CeilingReached:
            self._stopped("limit", CEILING.format(n=self.state["max_calls"]))
        except ResearchError as exc:
            self._stopped("failed", None, exc.message)
        except Exception as exc:  # a research never leaves a running state behind
            self._stopped("failed", None, f"{type(exc).__name__}: {exc}")
        finally:
            beat.cancel()
            if self.cut_timer is not None:
                self.cut_timer.cancel()
            self.meter.finish()
            self.state["perf"] = self.perf_summary(running=False)
            self.state.pop("workers", None)
            # only a research that ran from its plan to the end is a sample of how long one takes
            progress.finish(self.progress, ok=self.state.get("status") == "done" and not self.state.get("seconds"))
            self.state.pop("watch", None)
            self.state["seconds"] = round(self.state.get("seconds", 0.0) + time.monotonic() - self.clock, 1)
            self.clock = time.monotonic()
            self.save(owner=None)
        return self.state

    def _stopped(self, status: str, reason: str | None, error: str | None = None) -> None:
        plan = self.store.plan()
        for q in plan["questions"]:
            if q["status"] == "running":
                q["status"] = "stopped"
        self.store.save_plan(plan)
        self.state.update(status=status, stop_reason=reason, error=error,
                          last_activity=reason or error or STATUS_WORDS[status])

    async def _beat(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT)
            self.state["watch"] = self.watch()
            self.save()

    def watch(self) -> list[dict]:
        """The running sub-questions with no sign of life (a model turn, a tool, a page, a query, a line of the
        program's output) for `watch_seconds`, with what probably holds them. Nothing is stopped for it."""
        limit = self.settings.get("watch_seconds") or DEFAULTS["watch_seconds"]
        texts = {q["id"]: q["text"] for q in self.store.plan()["questions"]}
        out = []
        for qid, info in list(self.subs.items()):
            idle = time.monotonic() - info["last"]
            if idle < limit:
                continue
            if info["queued"]:
                parallel = (self.state.get("workers") or {}).get("parallel") or {}
                reason = "대기열 자리를 기다림" + (f" ({' / '.join(parallel['reasons'])})" if parallel.get("reasons") else "")
            elif info.get("cat") == "db":
                reason = "DB 조회가 끝나지 않음"
            elif info.get("cat") == "web_read":
                reason = f"사이트가 답하지 않음 ({info.get('host') or '웹'})"
            else:
                reason = "모델 연결이 답하지 않음 (요청 한도에 걸렸거나 연결이 끊겼을 수 있음)"
            minutes = int(idle // 60)
            out.append({"qid": qid, "label": texts.get(qid, "")[:60], "idle_seconds": int(idle), "reason": reason,
                        "last": info.get("what") or "",
                        "line": f"응답 없음 {minutes}분째 · 원인 추정: {reason}" if minutes else
                                f"응답 없음 {int(idle)}초째 · 원인 추정: {reason}"})
        return out

    # -- what the person may do while it runs

    def skip(self, qid: str) -> bool:
        """이 하위 질문 건너뛰기: its run is cancelled and it is marked skipped (the others go on)."""
        return self._control(qid, "skip")

    def retry(self, qid: str) -> bool:
        """A repeated click must not bypass the cooldown or move the item to the back."""
        return qid in self.retry_waiting or self._control(qid, "retry")

    def _control(self, qid: str, why: str) -> bool:
        task = self.tasks.get(qid)
        if task is None or task.done():
            return False
        self.control[qid] = why
        task.cancel(CANCEL)
        return True

    def write_now_please(self) -> None:
        """지금까지 모은 것으로 바로 쓰기: no sub-question or review round starts any more; the running ones are told
        (through their tool servers) to answer with what they read, and after WRITE_NOW_GRACE seconds the ones still
        running are skipped. Nothing found so far is dropped; the report is written from it."""
        if self.write_now:
            return
        self.write_now = True
        for qid in tuple(self.retry_waiting):
            self.skip(qid)
        with contextlib.suppress(OSError):
            (self.store.dir / WRITE_NOW_FILE).write_text(now(), encoding="utf-8", newline="\n")
        self.save(write_now=True, last_activity="지금까지 모은 근거로 보고서를 쓰러 갑니다")
        with contextlib.suppress(RuntimeError):
            self.cut_timer = asyncio.get_running_loop().call_later(WRITE_NOW_GRACE, self._cut_running)

    def _cut_running(self) -> None:
        for qid in list(self.tasks):
            if self.store.plan() and self.state["phase"] in ("research", "review"):
                self.skip(qid)

    def diagnostic(self) -> dict:
        """'지금 상태 보내기': states, ages, places and errors, without any question, page or answer text."""
        plan = self.store.plan()["questions"]
        mono = time.monotonic()
        return {"askdb": "research-diagnostic", "at": now(), "phase": self.state.get("phase"),
                "status": self.state.get("status"), "depth": self.state.get("depth"),
                "calls": self.state.get("calls"), "max_calls": self.state.get("max_calls"),
                "wanted": self.wanted(), "limit": self.limit(), "inflight": self.inflight,
                "parallel": ((self.state.get("workers") or {}).get("parallel") or {}).get("line"),
                "questions": [{"id": q["id"], "status": q["status"], "origin": q.get("origin"), "round": q.get("round"),
                               "sources": q.get("sources"), "error": (q.get("error") or "")[:120]} for q in plan],
                "running": [{"id": qid, "age_s": round(mono - info["started"]), "idle_s": round(mono - info["last"]),
                             "queued": info["queued"], "doing": info.get("cat")} for qid, info in self.subs.items()],
                "watch": [{k: w[k] for k in ("qid", "idle_seconds", "reason")} for w in self.watch()],
                "web": {k: self.state["web"].get(k) for k in ("pages", "requests", "max_pages", "max_requests")},
                "live": dict(self.live), "write_now": self.write_now,
                "perf": {k: v for k, v in self.perf_summary(running=True).items() if k in ("wall_ms", "busy_ms", "line")}}

    async def _drive(self) -> None:
        while True:
            phase = self.state["phase"]
            if phase == "clarify":
                if not await self._clarify():
                    return
            elif phase == "plan":
                if not await self._plan():
                    return
            elif phase == "research":
                self.save(status="running")
                await self._research()
                self.save(phase="review")
            elif phase == "review":
                await self._review()
                self.save(phase="write")
            elif phase == "write":
                await self._write()
                self.save(phase="check")
            elif phase == "check":
                await self._check()
                return
            else:
                return

    async def _clarify(self) -> bool:
        clarify = self.state["clarify"]
        if self.autopilot and not clarify["done"]:  # nothing is asked: the widest common reading is taken
            clarify.update(done=True, skipped=True)
            self.decided("clarify")
            self.noted("assumptions", ap.SAFE["clarify"])
            self.save(phase="plan")
            return True
        if clarify["done"] or self.skip_clarify:
            clarify["done"] = True
            self.save(phase="plan")
            return True
        if clarify["questions"]:  # asked earlier: waits for the answers
            self.save(status="clarifying")
            return False
        self.activity("되물을 점을 찾는 중")
        most = rp.DEEP_QUESTIONS if self.deep() else rp.MAX_QUESTIONS
        available = self.available()
        reply = await self.text("research-clarify", rp.CLARIFY.format(
            question=self.state["question"], most=rp.MAX_CLARIFY, least=rp.MIN_QUESTIONS,
            plan_max=most, scopes=rp.scope_words(available)))
        clarify["questions"] = rp.parse_clarify(reply)
        if clarify["questions"]:
            self.save(status="clarifying", last_activity="범위·기간·기준을 정해 주세요")
            return False
        # Reuse a full plan only with an explicit empty clarification list. Older models,
        # short replies and answers needing clarification still go through the normal planner.
        parsed = rp.extract_json(reply)
        if (isinstance(parsed, dict) and parsed.get("questions") == [] and isinstance(parsed.get("plan"), list)
                and not self.store.plan()["questions"]):
            with contextlib.suppress(rp.PlanError):
                questions = rp.parse_plan(json.dumps(parsed["plan"], ensure_ascii=False), available, most)
                if len(questions) >= rp.MIN_QUESTIONS:
                    self._store_plan(questions)
        clarify["done"] = True
        self.save(phase="plan")
        return True

    def _store_plan(self, questions: list[dict]) -> dict:
        plan = {"approved": False, "questions": [
            {"id": f"q{n}", **q, "origin": "plan", "round": 0, "status": "pending", "sources": 0, "error": None}
            for n, q in enumerate(questions, 1)]}
        self.store.save_plan(plan)
        return plan

    async def _plan(self) -> bool:
        plan = self.store.plan()
        if not plan["questions"]:
            self.activity("계획을 세우는 중")
            available = self.available()
            clarify = self.state["clarify"]
            most = rp.DEEP_QUESTIONS if self.deep() else rp.MAX_QUESTIONS
            reply = await self.text("research-plan", rp.PLAN.format(
                question=self.state["question"], least=rp.MIN_QUESTIONS, most=most,
                scopes=rp.scope_words(available), clarified=rp.clarified(clarify["questions"], clarify["answers"])))
            try:
                questions = rp.parse_plan(reply, available, most)
            except rp.PlanError:
                if not self.autopilot:
                    raise
                questions = [{"text": rp.one_line(self.state["question"], 500), "scopes": available, "expect": ""}]
                self.decided("plan_fallback")
            plan = self._store_plan(questions)
        self.state["estimate"] = estimate(len(plan["questions"]), self.state["max_rounds"], self.limit(), self.deep())
        if not plan["approved"]:
            if self.autopilot:
                self.decided("plan", f"하위 질문 {len(plan['questions'])}개")
            elif self.state["confirm"] and not self.approve:
                self.save(status="waiting_plan", last_activity="계획을 확인해 주세요")
                return False
            plan["approved"] = True
            self.store.save_plan(plan)
        self.save(phase="research", status="running")
        return True

    def deep(self) -> bool:
        return self.state.get("depth") == "deep"

    def wanted(self) -> int:
        """The run's number of sub-questions at once; a setting saved while it runs counts from the next start."""
        stamp = settings_stamp()
        if stamp != self.stamp:
            self.stamp = stamp
            with contextlib.suppress(Exception):
                number = wanted_workers(load_settings())
                if number != self.state.get("concurrency"):
                    self.state["concurrency"] = number
        return max(1, int(self.state["concurrency"]))

    def limit(self) -> int:
        wanted = self.wanted()
        try:
            return max(1, min(wanted, global_limit()))
        except Exception:
            return max(1, wanted)

    async def _research(self) -> None:
        self.available()  # which live sites may be read, worked out once per run
        plan = self.store.plan()
        for q in plan["questions"]:
            if q["status"] in ("running", "stopped"):  # left by a stop or a crash: asked again
                q["status"] = "pending"
                if q.get("retries"):  # an interrupted retry already used a model call
                    q["retry_waiting"] = True
        self.store.save_plan(plan)
        pending = [q["id"] for q in plan["questions"] if q["status"] == "pending"]
        if not pending:
            return
        texts = {q["id"]: q["text"] for q in plan["questions"]}

        async def one(item: subwork.Item, crew: subwork.Crew) -> None:
            if self.write_now:  # '바로 쓰기': what has not started is not investigated (the report says so)
                self._set_question(item.key, status="skipped")
                return
            crew.role("investigate")
            await self._sub(item.key, crew)

        errors = await self._crew([subwork.Item(qid, texts[qid][:40]) for qid in pending], one)
        for qid, exc in errors.items():  # one sub-question's failure is its own; the others went on
            self._set_question(qid, status="failed", error=f"{type(exc).__name__}: {exc}"[:300])

    async def _crew(self, items: list[subwork.Item], work) -> dict:
        """The items through a crew of sub-workers. Returns {key: exception} of the items that failed. A call
        ceiling leaves the rest unstarted (what finished is kept) and raises CeilingReached."""
        errors: dict = {}

        async def one(item: subwork.Item, crew: subwork.Crew):
            try:
                return await work(item, crew)
            except CeilingReached:
                raise subwork.BudgetReached(subwork.LIMIT) from None
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                errors[item.key] = exc
                if not isinstance(exc, Exception):
                    crew.stopping = True  # a dying process: nothing new starts
                raise

        crew = subwork.Crew(workers=self.limit, on_change=lambda: self.save(workers=self._crew_view(crew)))
        try:
            outcome = await crew.run(items, one)
        finally:
            self.state.pop("workers", None)
        for exc in errors.values():
            if not isinstance(exc, Exception):
                raise exc
        if outcome.limit:
            raise CeilingReached()
        return {item.key: errors[item.key] for item in items if item.key in errors}

    def _crew_view(self, crew: subwork.Crew) -> dict:
        return self.with_parallel(crew.view())

    def with_parallel(self, shown: dict) -> dict:
        """Refresh slots when polled. Starting a worker precedes acquiring its queue ticket."""
        shown = dict(shown)
        try:
            cap = (self.capacity() if self.capacity else None) or {}
        except Exception:
            cap = {}
        waiting = sum(1 for item in shown["items"] if item["state"] == "waiting")
        shown["parallel"] = explain(self.wanted(), shown["running"], min(self.inflight, shown["running"]), waiting,
                                    cap.get("total") or global_limit(), cap.get("connection"), cap.get("others", 0),
                                    cap.get("free"), sum(1 for info in self.subs.values() if info["queued"])
                                    if self.subs else None)
        return shown

    def counted(self, holder, sub: str | None = None):
        """`holder` (the gate or a slot) that counts the workers inside it, for '지금 N개 진행', and times the wait."""
        return _Counted(self, holder if holder is not None else _nothing(), sub)

    def _set_question(self, qid: str, **changes) -> dict:
        plan = self.store.plan()
        for q in plan["questions"]:
            if q["id"] == qid:
                q.update(changes)
                self.store.save_plan(plan)
                progress.event(self.progress, done=sum(x["status"] in ("done", "failed") for x in plan["questions"]),
                               units=len(plan["questions"]))
                return q
        raise ResearchError("하위 질문을 찾을 수 없습니다.", 404, "not_found")

    async def _sub(self, qid: str, crew: subwork.Crew) -> None:
        """One time limit covers the initial request, its clarification and all automatic retries."""
        task = asyncio.current_task()
        manual = False
        while True:
            self.tasks[qid] = task
            try:
                await waits.guard("research_sub", self._sub_attempts(qid, crew, manual))
            except waits.Reached as exc:
                self._set_question(qid, status="failed", error=str(exc)[:300], retry_waiting=False)
            except asyncio.CancelledError:
                why = self.control.pop(qid, None)
                if why is None or task is None or task.cancelling() > 1:
                    raise
                task.uncancel()
                if why == "skip" or self.write_now:
                    self._set_question(qid, status="skipped", error=None, retry_waiting=False)
                    self.save(last_activity="하위 질문 하나를 건너뛰었습니다")
                    return
                manual = True
                continue
            finally:
                self.tasks.pop(qid, None)
            return

    def _event(self, qid: str, kind: str, info: dict) -> None:
        """A sign of life of a running sub-question (see EVENTS): the watchdog's clock, the '지금:' line, the meter."""
        sub = self.subs.get(qid)
        if sub is None:
            return
        sub["last"] = time.monotonic()
        hold = sub.get("hold")
        if kind == "step":
            perf.from_timeline_step(self.meter, info.get("kind", ""), info.get("name", ""), info.get("ms", 0), qid,
                                    info.get("more") or {})
            if info.get("kind") == "model":
                sub.update(cat="tool", what="도구 실행 중")
            else:
                sub.update(cat="model", what="모델 응답 기다리는 중")
                if hold is not None:
                    self.meter.doing(hold, "model")
        elif kind == "web":
            item = info.get("item") or {}
            host = perf.host_of(item.get("url") or "")
            if item.get("kind", "page") == "page" and not item.get("cached"):
                self.live["tried"] += 1
                if item.get("state") == "ok":
                    self.live["pages"] += 1
                elif SLOW_WORDS in str(item.get("reason") or ""):
                    self.live["slow"] += 1
            sub.update(cat="model", host=host, what=f"페이지 읽음 ({host})" if host else "웹 검색")
            self.live["last"] = [now(), sub["what"]]
        elif kind == "sql":
            sub.update(cat="db", what="DB 조회")
            self.live["last"] = [now(), "DB 조회"]
            if hold is not None:
                self.meter.doing(hold, "db")
        elif kind == "phase":
            phase = info.get("phase")
            cat = {"model": "model", "query": "db", "other": "app"}.get(phase)
            if cat and cat != sub.get("cat"):
                sub.update(cat=cat, what=perf.DOING[cat])
                if hold is not None:
                    self.meter.doing(hold, cat)
        if time.monotonic() - self.saved_at >= SAVE_EVERY:
            self.save()

    async def _sub_once(self, qid: str) -> None:
        started = time.monotonic()
        self.subs[qid] = {"started": started, "last": started, "what": "대기열 자리 기다림", "cat": "queue",
                          "queued": True, "hold": None}
        self.meter.sub_started()
        listening = EVENTS.set(lambda kind, info: self._event(qid, kind, info))
        try:
            await self._sub_body(qid)
        finally:
            EVENTS.reset(listening)
            self.meter.sub_ended()
            self.subs.pop(qid, None)
        q = next((x for x in self.store.plan()["questions"] if x["id"] == qid), None)
        if q is not None and q["status"] == "done":
            self.sub_times.append(time.monotonic() - started)

    @contextlib.asynccontextmanager
    async def _retry_slot(self, qid: str, crew: subwork.Crew, number: int, maximum: int):
        """FIFO across reports. Hold the lock through the model call, but no worker while waiting."""
        from . import retry

        def check_budget():
            if self._at_ceiling():
                self._set_question(qid, status="pending", retry_waiting=True)
                raise CeilingReached()

        check_budget()
        lock = _RETRY_LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        async with contextlib.AsyncExitStack() as held:
            self.retry_waiting.add(qid)
            try:
                q = self._set_question(qid, status="running", error=None, retry_waiting=True, retry_max=maximum)
                count = f" {number}/{maximum}" if maximum else ""
                self.activity(f"재시도 대기{count} · {q['text'][:40]}")
                async with crew.paused():
                    await held.enter_async_context(lock)
                    check_budget()
                    await retry.sleep(RETRY_INTERVAL)
                check_budget()
            finally:
                self.retry_waiting.discard(qid)
            yield

    async def _sub_attempts(self, qid: str, crew: subwork.Crew, manual: bool) -> None:
        """A single per-item budget for missing results, transport errors and temporary throttling."""
        from . import backends, retry

        q = next(q for q in self.store.plan()["questions"] if q["id"] == qid)
        retries = q.get("retries") or 0
        maximum = min(SUB_RETRIES, retry.configured())
        queued = manual or bool(q.get("retry_waiting"))
        if queued and not manual and retries >= maximum:  # the setting may have changed while stopped
            self._set_question(qid, status="failed", retry_waiting=False, error="설정된 자동 재시도 횟수에 도달했습니다.")
            return
        while True:
            try:
                if not queued:
                    await self._sub_once(qid)
                else:
                    async with self._retry_slot(qid, crew, retries + 1, 0 if manual else maximum):
                        if self.write_now:
                            self._set_question(qid, status="skipped", retry_waiting=False)
                            return
                        if not manual:
                            retries += 1
                        manual = False
                        self._set_question(qid, retry_waiting=False, retries=retries)
                        await self._sub_once(qid)
                return
            except backends.IncompleteResearchReply as exc:
                weblive.charge(self.state["web"], exc.web)
                if retries >= maximum or self.write_now or retry.wrote():
                    self._set_question(qid, status="failed", error=str(exc)[:300], retry_waiting=False)
                    return
                queued = True

    async def _sub_body(self, qid: str) -> None:
        from . import backends, retry

        q = self._set_question(qid, status="running", error=None)
        self.meter.sub_label(qid, q["text"][:40])
        done = sum(1 for x in self.store.plan()["questions"] if x["status"] == "done")
        self.activity(f"조사 중: {q['text'][:60]}")
        web = self.state["web"]
        live = "web" in q["scopes"] and bool(self.live_names) and weblive.left(web, self.held)
        if "web" in q["scopes"] and self.live_names and not live:
            web["skipped"] = True
        try:
            self.call()
        except CeilingReached:
            self._set_question(qid, status="pending")
            raise
        prompt = q["text"]  # the question of the run, and what the documents are searched for
        self.prompts.append(("research", len(prompt)))
        share = self._share(web) if live else (0, 0)  # reserved until this sub-question's reads are counted
        self.held = [held + more for held, more in zip(self.held, share)]
        token = livemod.RESEARCH.set((self.store.id, *share))
        try:
            # 설정 › 답변 › 시간 제한 '딥리서치 하위 질문 하나' (default none): this one fails, the others go on
            reply = await self.models.run(
                "research", project=self.project, prompt=prompt, tools=True,
                scopes=q["scopes"], live=live, extra=self.sub_extra(q), gate=self.counted(self.gate, qid))
            if reply.clarification or (self.autopilot and self._asked(reply)):  # asked once more, inside the same reservation
                reply = await self._again(q, prompt, live, web, reply)
                if not self.autopilot and reply.clarification:
                    reply.clarification = None
                    if ap.asks_person(reply.text) or not reply.text.strip():
                        reply.text = "선택한 자료 범위에서 이 항목을 확인하지 못했습니다."
                elif self.autopilot and self._asked(reply):
                    self.noted("open_questions", reply.clarification or ap.question_of(reply.text))
                    self.decided("open", q["text"][:60])
                    if not reply.text.strip():
                        reply.error = reply.error or "모델이 되묻기만 하고 답하지 않았습니다."
        except asyncio.CancelledError:
            self._set_question(qid, status="stopped")
            raise
        except waits.Reached as exc:
            self._set_question(qid, status="failed", error=str(exc)[:300])
            return
        except ResearchError as exc:
            self._set_question(qid, status="failed", error=exc.message)
            return
        except backends.IncompleteResearchReply:
            raise
        except backends.BackendError as exc:
            if type(exc) is backends.BackendError and retry.research_transient(str(exc)):
                raise backends.IncompleteResearchReply(str(exc), []) from exc
            self._set_question(qid, status="failed", error=str(exc)[:300])
            return
        except Exception as exc:  # one sub-question's failure is recorded; the others go on
            if ((isinstance(exc, (ConnectionError, TimeoutError)) or type(exc) in (OSError, RuntimeError))
                    and not retry.research_blocked(str(exc))):
                raise backends.IncompleteResearchReply(f"{type(exc).__name__}: {exc}", []) from exc
            self._set_question(qid, status="failed", error=f"{type(exc).__name__}: {exc}"[:300])
            return
        finally:
            livemod.RESEARCH.reset(token)
            self.held = [held - more for held, more in zip(self.held, share)]  # no await before the charge
        self.note_reply(reply)
        weblive.charge(web, reply.web)
        for line in reply.assumptions if self.autopilot else []:
            self.noted("assumptions", line)
        for event in reply.web:  # the drawing inside a page read is 브라우저 그리기, not 웹 읽기
            drawn = event.get("render_ms")
            if type(drawn) is int and drawn > 0:
                self.meter.move("web_read", "render", drawn, event.get("url") or "", qid,
                                host=perf.host_of(event.get("url") or ""))
            if SLOW_WORDS in str(event.get("reason") or ""):
                host = perf.host_of(event.get("url") or "")
                slow = self.state.setdefault("slow_hosts", [])
                if host and host not in slow and len(slow) < 20:
                    slow.append(host)
        if not reply.text.strip() and not reply.result and not reply.cut and (
                not reply.error or retry.research_transient(reply.error)):
            # Pages of a returned reply are already charged above.
            raise backends.IncompleteResearchReply(reply.error or "조사 결과를 받지 못했습니다.", [])
        if reply.error and not reply.text.strip():
            self._set_question(qid, status="failed", error=rp.one_line(reply.error, 300))
            return
        text, claims = rp.parse_findings(reply.text)
        items, refs = evidence_of(reply)
        titles = tuple(item.get("title") for item in items if isinstance(item, dict))
        text = await self._checked(text, titles)
        for claim in claims:
            claim["claim"] = await self._checked(claim["claim"], titles)
        ledger = self.store.ledger()
        ids = [ledger.add(item, qid) for item in items]
        findings = []
        wanted = []  # (url, quote) of web claims whose page text was not kept
        for claim in claims:
            picked = [i for i in (ref_index(r, refs) for r in claim["refs"]) if i is not None]
            sources = list(dict.fromkeys(ids[i] for i in picked))
            verified = None
            if claim["quote"] and sources:
                texts = [s for sid in sources for s in ledger.sources[sid]["snippets"]]
                verified = any(rr.squash(claim["quote"]) in rr.squash(t) for t in texts) or None
                if verified is None:
                    wanted += [(ledger.sources[sid]["url"], claim["quote"]) for sid in sources
                               if ledger.sources[sid]["kind"] == "web"]
                    if not any(ledger.sources[sid]["kind"] == "web" for sid in sources):
                        verified = False
            findings.append({**claim, "sources": sources, "verified": verified})
        if wanted and self.live_names:
            seen = await weblive.look_again(self.project, self.live_names, wanted, web, self.reader, self.held)
            for item in findings:
                for sid in item["sources"]:
                    url = ledger.sources[sid]["url"]
                    if url in seen:
                        ledger.add_snippet(sid, seen[url])
                if item["verified"] is None and item["quote"] and item["sources"]:
                    texts = [s for sid in item["sources"] for s in ledger.sources[sid]["snippets"]]
                    item["verified"] = any(rr.squash(item["quote"]) in rr.squash(t) for t in texts)
        for item in findings:
            if item["verified"] is None and item["quote"]:
                item["verified"] = False
        result = reply.result
        if result and len(result.get("rows") or []) > MAX_RESULT_ROWS:
            result = {**result, "rows": result["rows"][:MAX_RESULT_ROWS], "truncated": True}
        self.store.save_finding(qid, {"qid": qid, "text": text, "findings": findings, "queries": reply.queries,
                                      "web": reply.web, "sql": reply.sql, "result": result, "chart": reply.chart,
                                      "error": reply.error, "at": now()})
        self._set_question(qid, status="done", sources=len(set(ids)), error=reply.error)
        self.save(web=web, last_activity=f"조사 {done + 1}개 끝: {q['text'][:60]}")

    def _share(self, web: dict) -> tuple[int, int]:
        """One sub-question's part of what is left of the web budget: an equal part for each that has
        not had one yet, rounded up."""
        waiting = sum(1 for x in self.store.plan()["questions"] if x["status"] == "pending" and "web" in x["scopes"])
        pages, requests = (-(-n // (waiting + 1)) for n in weblive.free(web, self.held))
        most = SUB_PAGES[1] if self.deep() else SUB_PAGES[0]  # one question's evidence budget: it answers, not wanders
        return min(pages, most), min(requests, most * 2)

    def sub_extra(self, q: dict, more: str | None = None):
        """The chat's scope and notes for one sub-question, and the research note last; a wiki-only
        question reads only the wiki. 알아서 다하기 adds its note (and `more`, the second asking)."""
        from .agent import Extra

        only = getattr(self.extra, "only", None)
        notes = list(getattr(self.extra, "notes", None) or [])
        if self.language.rule and self.language.rule not in notes:
            notes.append(self.language.rule)
        if q["scopes"] == ["wiki"]:
            only = ["wiki"] if only is None or "wiki" in only else only
        mode = [ap.NOTE, *([more] if more else [])] if self.autopilot else ([ap.DIRECT] if more else [])
        if q.get("retries"):
            mode.append("이전 실행에서 결과가 제출되지 않았습니다. 조사 후 반드시 report 도구를 한 번 호출해 answer에 결과를 제출하세요.")
        return Extra(only=only, notes=[*notes, *mode, rp.sub_note(self.state["question"], q)])  # the research note stays last

    async def _again(self, q: dict, prompt: str, live: bool, web: dict, reply: Reply) -> Reply:
        """알아서 다하기: a sub-question whose run asked the person, asked once more with `autopilot.RETRY`.
        Never past the call ceiling: at the ceiling the first reply is kept."""
        try:
            self.call()
        except CeilingReached:
            return reply
        if self.autopilot:
            self.decided("retry", q["text"][:60])
        try:
            again = await self.models.run("research", project=self.project, prompt=prompt, tools=True,
                                          scopes=q["scopes"], live=live, extra=self.sub_extra(q, ap.RETRY),
                                          gate=self.counted(self.gate, q["id"]))
        except (Exception, asyncio.CancelledError):
            # No reply will reach _sub_body. Its retry handler only knows about the second call.
            self.note_reply(reply)
            weblive.charge(web, reply.web)
            raise
        kept, dropped = (again, reply) if (again.text or again.clarification) else (reply, again)
        self.note_reply(dropped)  # the kept one is counted with the rest of the sub-question
        weblive.charge(web, dropped.web)
        return kept

    @staticmethod
    def _asked(reply: Reply) -> bool:
        return bool(reply.clarification) or ap.asks_person(reply.text)

    def findings(self) -> dict[str, dict]:
        out = {}
        for q in self.store.plan()["questions"]:
            found = self.store.finding(q["id"]) if q["status"] == "done" else None
            if found:
                out[q["id"]] = found
        return out

    async def _review(self) -> None:
        if self.write_now:  # '바로 쓰기': no review round, no follow-up
            await self._research()  # (marks what did not start as skipped)
            self.save(review_done=True)
            return
        if self.state["review_done"]:
            await self._research()  # a sub-question asked again after the review
            return
        rounds = self.store.rounds()
        while True:
            await self._research()  # the follow-ups of the last round, also after a stop
            if len(rounds) >= self.state["max_rounds"] or (rounds and not rounds[-1]["added"]) or self.write_now:
                break
            number = len(rounds) + 1
            self.activity(f"점검 {number}/{self.state['max_rounds']}: 모순과 빈 곳을 찾는 중")
            plan = self.store.plan()
            available = self.available()
            base = dict(round=number, rounds=self.state["max_rounds"], most=rp.MAX_FOLLOWUPS,
                        scopes=rp.scope_words(available), question=self.state["question"],
                        plan="\n".join(f"- [{q['id']}] {q['text']}" for q in plan["questions"]))
            budget = self.window()
            findings_now = self.findings()
            lines = [rp.guard(line) for line in rr.finding_lines(findings_now)]
            sources = rr.ledger_lines(self.store.ledger().listed())
            # A combined outline may save one model round trip. Never shorten the review
            # to make room, skip follow-ups, or bypass a selected writing style.
            combine = number < self.state["max_rounds"] and not self.writing and not self.store.report()
            base.update(rp.outline_fields(combine, rr.MIN_SECTIONS, rr.MAX_SECTIONS))
            fixed = len(rr.fill(rp.REVIEW, findings="", ledger="", **base))
            if combine and fixed + len("\n".join(lines)) + len("\n".join(sources)) > budget:
                combine = False
                base.update(rp.outline_fields(False, rr.MIN_SECTIONS, rr.MAX_SECTIONS))
                fixed = len(rr.fill(rp.REVIEW, findings="", ledger="", **base))
            findings = "\n".join(lines) if combine else rr.fit(lines, max(0, (budget - fixed) // 2))
            ledger = rr.fit(sources, budget - fixed - len(findings))
            ahead = None
            if number == self.state["max_rounds"] and not self.store.report():
                # The last round: the outline is asked at the same time (from the same findings). Kept when the review
                # adds no follow-up (the findings stay as they were); dropped, unused, when it adds some.
                ahead = asyncio.create_task(self._outline(findings_now))
            try:
                reply = await self.text("research-review", rr.fill(rp.REVIEW, findings=findings, ledger=ledger, **base))
            except BaseException:
                if ahead is not None:
                    ahead.cancel()
                    await asyncio.gather(ahead, return_exceptions=True)
                raise
            found = rp.parse_review(reply, available, [q["text"] for q in plan["questions"]])
            if combine and not found["followups"]:
                parsed = rp.extract_json(reply)
                if (isinstance(parsed, dict) and parsed.get("followups") == []
                        and isinstance(parsed.get("outline"), dict)):
                    outline = rr.parse_outline(json.dumps(parsed["outline"], ensure_ascii=False), list(findings_now))
                    parts = outline["sections"]
                    covered = {qid for part in parts for qid in part["questions"]}
                    if (outline["title"] and len(parts) >= rr.MIN_SECTIONS and all(p["questions"] for p in parts)
                            and covered == set(findings_now) and not (self.store.sections / "outline.json").exists()):
                        self.store.sections.mkdir(parents=True, exist_ok=True)
                        _write(self.store.sections / "outline.json",
                               json.dumps(self._clean_outline(outline), ensure_ascii=False, indent=1))
            if ahead is not None:
                if found["followups"]:
                    ahead.cancel()
                    await asyncio.gather(ahead, return_exceptions=True)
                else:
                    outline_ahead = await asyncio.gather(ahead, return_exceptions=True)
                    if isinstance(outline_ahead[0], dict):
                        self.store.sections.mkdir(parents=True, exist_ok=True)
                        _write(self.store.sections / "outline.json",
                               json.dumps(outline_ahead[0], ensure_ascii=False, indent=1))
                        plan_now = self.store.plan()
                        for q in plan_now["questions"]:
                            q.pop("section", None)
                        self.store.save_plan(plan_now)
                    elif isinstance(outline_ahead[0], CeilingReached):
                        raise outline_ahead[0]
            plan = self.store.plan()
            most = rp.DEEP_QUESTIONS if self.deep() else rp.MAX_QUESTIONS
            room = most + self.state["max_rounds"] * rp.MAX_FOLLOWUPS - len(plan["questions"])
            added = []
            for item in found["followups"][:max(0, room)]:
                qid = f"q{max([int(q['id'][1:]) for q in plan['questions']] + [0]) + 1}"
                plan["questions"].append({"id": qid, **item, "origin": "review", "round": number,
                                          "status": "pending", "sources": 0, "error": None})
                added.append(qid)
            self.store.save_plan(plan)
            rounds.append({"n": number, "contradictions": found["contradictions"], "gaps": found["gaps"],
                           "added": added})
            self.store.save_rounds(rounds)
            self.save(round=number)
        self.save(review_done=True)

    async def _outline(self, findings: dict) -> dict:
        """The report's outline from the findings (condensed by the model while they do not fit one prompt)."""
        question = self.state["question"]
        lines = [rp.guard(line) for line in rr.finding_lines(findings)]
        lines = await self._condense(lines, rr.room(rr.OUTLINE, self.window(), findings="", question=question,
                                                    least=rr.MIN_SECTIONS, most=rr.MAX_SECTIONS))
        self.activity("목차를 정하는 중")
        reply = await self.text("research-outline", rr.fill(rr.OUTLINE, findings="\n".join(lines), question=question,
                                                            least=rr.MIN_SECTIONS, most=rr.MAX_SECTIONS))
        outline = rr.parse_outline(reply, list(findings))
        if self.spec:
            # Six existing writing slots hold four chapters each. Unassigned groups can draw on all findings.
            planned = {s["title"]: s["questions"] for s in outline["sections"]}
            outline["sections"] = [{"title": group, "questions": planned.get(group, []), "focus": feature_spec.group_note(group)}
                                   for group in feature_spec.GROUPS]
        if len(outline["sections"]) < 1:
            plan = {q["id"]: q for q in self.store.plan()["questions"]}
            outline["sections"] = [{"title": plan[qid]["text"][:80], "questions": [qid], "focus": plan[qid]["text"]}
                                   for qid in findings][:rr.MAX_SECTIONS] or [
                {"title": "조사 결과", "questions": [], "focus": question}]
        return self._clean_outline(outline)

    def _clean_outline(self, outline: dict) -> dict:
        outline["title"] = self.language.clean(outline.get("title", ""))
        for section in outline["sections"]:
            section["title"] = self.language.clean(section["title"])
        return outline

    async def _write(self) -> None:
        sections_dir = self.store.sections
        sections_dir.mkdir(parents=True, exist_ok=True)
        findings = self.findings()
        question = self.state["question"]
        outline = _read_json(sections_dir / "outline.json", None)
        if outline is None:
            outline = await self._outline(findings)
            _write(sections_dir / "outline.json", json.dumps(outline, ensure_ascii=False, indent=1))
            plan = self.store.plan()  # a new outline numbers its sections anew
            for q in plan["questions"]:
                q.pop("section", None)
            self.store.save_plan(plan)
        total = len(outline["sections"])
        self.save(writing=[sum(1 for n in range(total) if (sections_dir / f"{n + 1:02d}.md").is_file()), total])
        await self._sections(outline["sections"])
        summary_path = sections_dir / "summary.md"
        if not summary_path.is_file():
            self.activity("한눈에 보기를 쓰는 중")
            bodies = [f"## {s['title']}\n" + (sections_dir / f"{n:02d}.md").read_text(encoding="utf-8")
                      for n, s in enumerate(outline["sections"], 1)]
            budget = rr.room(rr.SUMMARY, self.window(), body="", question=question)
            per = max(400, budget // max(1, len(bodies)) - 1)
            body = "\n".join(text[:per] for text in bodies)[:budget]
            summary = await self.text("research-summary", rr.fill(rr.SUMMARY, body=rp.guard(body), question=question))
            summary = await self._checked(summary)
            _write(summary_path, summary.strip() + "\n")

    async def _sections(self, sections: list[dict]) -> None:
        """The sections not written yet, each by its own worker (their files are numbered by the outline, so the
        report is the same whichever ends first). '깊게' checks each against the evidence: at most one more
        investigation and one rewrite, not checked again."""
        directory, total = self.store.sections, len(sections)
        todo = [(n, s) for n, s in enumerate(sections, 1) if not (directory / f"{n:02d}.md").is_file()]
        if not todo:
            return
        if not self.write_now:
            await self._research()  # what a section's check added and a stop left unasked
        question, done = self.state["question"], total - len(todo)

        async def one(item: subwork.Item, crew: subwork.Crew) -> None:
            nonlocal done
            n, section = item.data
            self.activity(f"작성 {n}/{total}: {section['title']}")
            added = [q["id"] for q in self.store.plan()["questions"] if q.get("section") == n]

            async def investigate(_item, asks, evidence):
                if asks is not None:
                    if added or self.write_now:  # asked once already, or '바로 쓰기'
                        return evidence
                    added.extend(self._add_questions(n, section, asks))
                    for qid in list(added):
                        await self._sub(qid, crew)
                        await crew.resume()  # a skipped or timed-out follow-up can leave its place free
                findings = self.findings()
                mine = section["questions"] or list(findings)
                return {**section, "questions": [*mine, *added]}, findings, self.store.ledger().sources

            async def write(_item, evidence, problems):
                part, findings, sources = evidence
                block = rr.revise_block(problems) if problems else ""
                prompt = rr.section_prompt(question, part, findings, sources, self.window() - len(block))
                draft = await self.text("research-section", before_last(prompt, block) if block else prompt)
                return await self._checked(draft, tuple(source.get("title") for source in sources.values()))

            async def review(_item, draft, evidence):
                part, findings, sources = evidence
                reply = await self.text("research-section-check",
                                        rr.review_prompt(part, draft, findings, sources, self.window()))
                return subwork.parse_review(reply, most=SECTION_MORE)

            body, _, _ = await subwork.staged(crew, item, investigate=investigate, write=write,
                                              review=review if self.deep() else None)
            _write(directory / f"{n:02d}.md", body.strip() + "\n")
            done += 1
            self.save(writing=[done, total])

        errors = await self._crew([subwork.Item(f"s{n}", s["title"][:40], (n, s)) for n, s in todo], one)
        if errors:  # a report never goes out with a section missing; '이어서 하기' writes only what is left
            raise next(iter(errors.values()))

    def _add_questions(self, section: int, part: dict, asks: list[str]) -> list[str]:
        """The things a section's check asked for, as sub-questions of the plan; they look only where the
        section's own sub-questions looked."""
        plan = self.store.plan()
        mine = [q for q in plan["questions"] if q["id"] in part["questions"]] or plan["questions"]
        where = list(dict.fromkeys(s for q in mine for s in q["scopes"]))
        known = {q["text"].lower() for q in plan["questions"]}
        number = max([int(q["id"][1:]) for q in plan["questions"]] + [0])
        added = []
        for text in asks[:SECTION_MORE]:
            item = rp.question_of(text, where)
            if item is None or item["text"].lower() in known:
                continue
            known.add(item["text"].lower())
            number += 1
            plan["questions"].append({"id": f"q{number}", **item, "origin": "review", "round": self.state.get("round", 0),
                                      "section": section, "status": "pending", "sources": 0, "error": None})
            added.append(f"q{number}")
        self.store.save_plan(plan)
        return added

    async def _condense(self, lines: list[str], budget: int) -> list[str]:
        """Findings that fit `budget`: condensed in chunks by the model while they do not (three passes at most)."""
        for _ in range(3):
            if len("\n".join(lines)) <= budget:
                return lines
            self.activity("발견을 줄이는 중")
            most = max(1000, budget // 2)
            chunk_room = rr.room(rr.CONDENSE, self.window(), findings="", most=most)
            chunks = rr.pack(lines, chunk_room)
            replies = [""] * len(chunks)

            async def condense(item, crew):
                i = item.data
                replies[i] = await self.text("research-condense",
                                             rr.fill(rr.CONDENSE, findings="\n".join(chunks[i]), most=most))

            items = [subwork.Item(f"c{i}", f"발견 요약 {i+1}/{len(chunks)}", i) for i in range(len(chunks))]
            if len(items) == 1 or self.limit() == 1:
                for item in items:
                    await condense(item, None)
            else:
                errors = await self._crew(items, condense)
                if errors:
                    raise next(iter(errors.values()))
            out = [rp.guard(line.strip()) for reply in replies for line in reply.splitlines()
                   if line.strip().startswith("-")]
            if not out or len("\n".join(out)) >= len("\n".join(lines)):
                break
            lines = out
        return rr.pack(lines, budget)[0] if lines else []

    async def _check(self) -> None:
        self.activity("근거를 맞춰 보는 중")
        store, sections_dir = self.store, self.store.sections
        outline = _read_json(sections_dir / "outline.json", {"title": "", "sections": []})
        plan = store.plan()
        ledger = store.ledger()
        # The report numbers its sources in plan order (S1..Sn the same on every rerun of the same findings), not in
        # the order the sub-questions happened to finish; the ledger keeps its own ids (see `display_ids`).
        mapping = display_ids(ledger.sources, plan["questions"])
        shown = lambda text: renumbered(text, mapping)
        sources = {mapping[k]: {**v, "id": mapping[k]} for k, v in ledger.sources.items()}
        findings = {qid: {**f, "findings": [{**i, "sources": [mapping.get(x, x) for x in i.get("sources") or []]}
                                            for i in f.get("findings") or []]}
                    for qid, f in self.findings().items()}
        rounds = [{**r, "contradictions": [shown(c) for c in r.get("contradictions") or []]} for r in store.rounds()]
        contradictions = [line for r in rounds for line in r.get("contradictions") or []]
        key = rr.key_findings(findings, sources, contradictions)
        bodies = [(s["title"], shown((sections_dir / f"{n:02d}.md").read_text(encoding="utf-8")))
                  for n, s in enumerate(outline["sections"], 1) if (sections_dir / f"{n:02d}.md").is_file()]
        summary = shown((sections_dir / "summary.md").read_text(encoding="utf-8")) if (sections_dir / "summary.md").is_file() else ""
        used = set()
        draft_text = summary + "".join(body for _, body in bodies)
        used |= {sid for m in rr.CITATION.finditer(draft_text) for sid in re.findall(r"S\d+", m[1])}
        used |= {sid for item in key for sid in item.get("sources") or []}
        used |= {sid for f in findings.values() for item in f.get("findings") or [] for sid in item.get("sources") or []}
        listed = [s for s in sorted(sources.values(), key=lambda s: int(s["id"][1:])) if s["id"] in used]
        kinds: dict[str, int] = {}
        for s in listed:
            kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
        gaps = list(dict.fromkeys(line for r in rounds for line in r.get("gaps") or []))
        failed = [q["text"][:80] for q in plan["questions"] if q["status"] == "failed"]
        skipped = [q["text"][:80] for q in plan["questions"] if q["status"] == "skipped"]
        (store.dir / WRITE_NOW_FILE).unlink(missing_ok=True)
        shutil.rmtree(store.dir / "pages", ignore_errors=True)  # the pages its sub-questions shared: not kept
        (store.dir / "slow.json").unlink(missing_ok=True)
        if self.spec:
            bodies = await asyncio.to_thread(feature_spec.research_sections, bodies)
        from . import research_visuals
        figures = await asyncio.to_thread(research_visuals.section, self.state["question"], summary, bodies,
                                          plan["questions"], findings, listed, self.state.get("visual_required"))
        if figures:
            bodies.append(("조사 결과 시각화", figures))
        self.state["embedded_visuals"] = True
        draft = rr.assemble(outline.get("title") or "", self.state["question"], summary, rr.findings_table(key), bodies,
                            rounds, "{methods}", gaps + [f"(답을 얻지 못함) {t}" for t in failed]
                            + [f"(조사하지 않음) {t}" for t in skipped],
                            rr.sources_table(listed), rr.stamp_now(), source_count=len(listed),
                            scope=[rp.SCOPES[k] for k in self.available()])
        checked, counts = rr.verify(draft, sources)
        method = rr.methods({"questions": len(plan["questions"]), "rounds": len(rounds), "sources": len(listed),
                             "kinds": kinds, "calls": self.state["calls"], "failed": failed,
                             "skipped_web": self.state["web"].get("skipped"), "unverified": counts["unverified"],
                             "unknown_ids": counts["unknown_ids"], "available": self.available()})
        report = checked.replace("{methods}", method, 1)
        if self.autopilot:
            report = report.rstrip("\n") + "\n\n" + self.closing(plan, listed, rounds, failed) + "\n"
        # A resumed run may include prose from an older version. Preserve the ledger's own spelling.
        guard = document_language.Guard(self.state["question"], tuple(s.get("title") for s in listed),
                                        project=self.project, chat=self.state.get("chat"))
        report = await asyncio.to_thread(guard.marked, report)
        _write(store.dir / "report.md", report)
        _write(store.dir / "check.json", json.dumps(counts, ensure_ascii=False, indent=1))
        self.state["check"] = counts
        entry = None
        self.state["seconds"] = round(self.state.get("seconds", 0.0) + time.monotonic() - self.clock, 1)
        self.clock = time.monotonic()  # the time the report took, as its entry says it
        self.meter.finish()
        self.state["perf"] = self.perf_summary(running=False)  # the entry's 시간 내역
        if self.on_done is not None and not self.state.get("entry"):
            entry = self.on_done(store, self.state, report)
        self.save(phase="done", status="done", entry=self.state.get("entry") or entry, last_activity="보고서를 마쳤습니다")


    def closing(self, plan: dict, listed: list, rounds: list, failed: list) -> str:
        """알아서 다하기: 한 일 / 가정한 것 / 확인할 것, and every decision made instead of asking."""
        done = [f"하위 질문 {len(plan['questions'])}개를 조사했습니다" + (f" (답을 얻지 못한 것 {len(failed)}개)" if failed else ""),
                f"점검 {len(rounds)}회, 근거 {len(listed)}개, 모델 호출 {self.state['calls']}회"]
        open_ = list(self.state.get("open_questions") or [])
        for text in failed:
            ap.add_line(open_, f"답을 얻지 못함: {text}")
        decisions = [d["text"] for d in self.state.get("decisions") or []]
        return (ap.summary(done, list(self.state.get("assumptions") or []), open_)
                + ("\n\n### 자동으로 정한 것\n" + "\n".join(f"- {line}" for line in decisions) if decisions else ""))


def display_ids(sources: dict[str, dict], questions: list[dict]) -> dict[str, str]:
    """{ledger id: report id}: sources numbered by the first sub-question (in plan order) that found them, then by
    kind and address, so that the same findings always give the same S1..Sn whichever sub-question ended first."""
    order = {q["id"]: n for n, q in enumerate(questions)}
    ranked = sorted(sources.values(), key=lambda s: (min((order.get(q, 10 ** 6) for q in s.get("questions") or []),
                                                         default=10 ** 6), str(s.get("key") or ""), int(s["id"][1:])))
    return {s["id"]: f"S{n}" for n, s in enumerate(ranked, 1)}


def renumbered(text: str, mapping: dict[str, str]) -> str:
    """Every [S#] of `text` with the report's ids (an id the mapping does not know stays, and is marked by verify)."""
    return rr.CITATION.sub(lambda m: "[" + re.sub(r"S\d+", lambda x: mapping.get(x[0], x[0]), m[1]) + "]", str(text))


def previous_perf(project: Project, rid: str) -> dict | None:
    """The 성능 of the last research of the project that finished (not `rid`): '지난 실행 대비 -35%'."""
    best = None
    for other in reversed(list_ids(project)):
        if other == rid:
            continue
        state = Store(project, other).state()
        if state.get("status") == "done" and isinstance(state.get("perf"), dict):
            best = {"wall_ms": state["perf"].get("wall_ms")}
            break
    return best


def live_line(state: dict, plan: list, view_running: bool) -> dict | None:
    """'하위 질문 3/8 · 페이지 읽는 중 7/18 · 느린 사이트 건너뜀 2', the ETA and the last activity, while it runs."""
    if not view_running:
        return None
    live = state.get("live") or {}
    done = sum(1 for q in plan if q["status"] in ("done", "failed", "skipped"))
    parts = [f"하위 질문 {done}/{len(plan)}"] if state.get("phase") in ("research", "review") else []
    waiting = sum(1 for q in plan if q.get("retry_waiting"))
    if waiting:
        parts.append(f"재시도 대기 {waiting}개")
    if live.get("tried"):
        parts.append(f"페이지 {live.get('pages', 0)}/{live['tried']} 읽음")
    if live.get("slow"):
        parts.append(f"느린 사이트 건너뜀 {live['slow']}")
    if state.get("write_now") and state.get("phase") in ("research", "review"):
        parts.append("지금까지 모은 것으로 쓰러 가는 중")
    eta, text = state.get("eta"), ""
    if isinstance(eta, dict) and isinstance(eta.get("seconds"), int):
        left = eta["seconds"] - (_seconds_since(eta.get("at")) or 0)
        text = f"약 {max(1, math.ceil(left / 60))}분 남음" if left > 0 else "곧 끝남"
    last = ""
    if live.get("last"):
        ago = _seconds_since(live["last"][0])
        if ago is not None:
            last = (f"{int(ago // 60)}분 전: " if ago >= 60 else f"{int(ago)}초 전: ") + str(live["last"][1])
    return {"line": " · ".join(parts), "doing": state.get("last_activity") or "",
            "eta_seconds": int(left) if text and left > 0 else None, "eta_text": text, "last": last}


def first_chart(project: Project, rid: str) -> dict:
    """The table and chart of the first sub-question that drew a chart, for the report's entry."""
    store = Store(project, rid)
    for q in store.plan()["questions"]:
        found = store.finding(q["id"]) or {}
        if found.get("result") and found.get("sql") and found.get("chart"):
            return {"sql": found["sql"], "result": found["result"], "chart": found.get("chart")}
    return {}


def digest(report: str) -> str:
    """What later questions of the chat are told of the report: its summary and key findings."""
    keep = []
    for part in re.split(r"(?m)^## ", report):
        head = part.split("\n", 1)[0].strip()
        if head in ("한눈에 보기", "주요 발견", "열린 질문") or part.startswith("# "):
            keep.append(("## " if not part.startswith("# ") else "") + part.strip())
    return ("[딥리서치 보고서]\n" + "\n\n".join(keep))[:DIGEST_CHARS]


# --- what the person does between runs --------------------------------------------------------

def answer_clarify(project: Project, rid: str, answers: list | None, skip: bool) -> dict:
    store = Store(project, rid).must_exist()
    state = store.state()
    clarify = state["clarify"]
    if state["phase"] != "clarify" or not clarify["questions"]:
        raise ResearchError("지금은 되묻는 단계가 아닙니다.", code="stale")
    if not skip:
        if not isinstance(answers, list) or not all(isinstance(a, str) for a in answers):
            raise ResearchError("answers: 글 목록이어야 합니다.", 400, "bad_request")
        clarify["answers"] = [rp.one_line(a, rp.MAX_ANSWER) for a in answers[:len(clarify["questions"])]]
    clarify.update(skipped=bool(skip), done=True)
    state.update(phase="plan", status="planning")
    store.save_state(state)
    return state


def edit_plan(project: Project, rid: str, given) -> dict:
    """The person's own plan: kept ids keep their findings while their words stay; new rows get new ids."""
    store = Store(project, rid).must_exist()
    state = store.state()
    if not isinstance(given, list) or not 1 <= len(given) <= plan_rows(state):
        raise ResearchError(f"하위 질문은 1~{plan_rows(state)}개여야 합니다.", 400, "bad_request")
    if state["phase"] in ("clarify",):
        raise ResearchError("계획이 아직 없습니다.", code="stale")
    plan = store.plan()
    old = {q["id"]: q for q in plan["questions"]}
    available = [s for s in rp.SCOPES]
    out, next_id = [], max([int(q[1:]) for q in old] + [0]) + 1
    for item in given:
        question = rp.question_of(item, available) if isinstance(item, dict) else None
        if not question:
            raise ResearchError("하위 질문마다 4자 이상의 글이 있어야 합니다.", 400, "bad_request")
        qid = item.get("id")
        if isinstance(qid, str) and qid in old and qid not in (q["id"] for q in out):
            kept = old[qid]
            same = kept["text"] == question["text"] and kept["scopes"] == question["scopes"]
            out.append({**kept, **question, **({} if same else {"status": "pending", "sources": 0, "error": None})})
            if not same:
                store.drop_finding(qid)
        else:
            out.append({"id": f"q{next_id}", **question, "origin": "person", "round": state.get("round", 0),
                        "status": "pending", "sources": 0, "error": None})
            next_id += 1
    for qid in set(old) - {q["id"] for q in out}:
        store.drop_finding(qid)
    changed = [q["id"] for q in out] != list(old) or any(q["status"] == "pending" for q in out)
    plan["questions"] = out
    store.save_plan(plan)
    if changed and state["phase"] in ("research", "review", "write", "check", "done"):
        store.drop_writing()
        state.update(phase="research", entry=None)
    limit = min(state["concurrency"], CONCURRENCY_MOST, global_limit())
    state["estimate"] = estimate(len(out), state["max_rounds"], limit, state.get("depth") == "deep")
    store.save_state(state)
    return state


def approve(project: Project, rid: str) -> dict:
    store = Store(project, rid).must_exist()
    state = store.state()
    plan = store.plan()
    if not plan["questions"]:
        raise ResearchError("계획이 아직 없습니다.", code="stale")
    plan["approved"] = True
    store.save_plan(plan)
    if state["phase"] == "plan":
        state["phase"] = "research"
    state["status"] = "running"
    store.save_state(state)
    try:
        save_settings({"used": True})
    except OSError:
        pass
    return state


def redo(project: Project, rid: str, qid: str) -> dict:
    """One sub-question asked again; the report is then written again from the findings."""
    store = Store(project, rid).must_exist()
    if not QID.fullmatch(str(qid)):
        raise ResearchError("하위 질문을 찾을 수 없습니다.", 404, "not_found")
    plan = store.plan()
    target = next((q for q in plan["questions"] if q["id"] == qid), None)
    if target is None:
        raise ResearchError("하위 질문을 찾을 수 없습니다.", 404, "not_found")
    target.update(status="pending", sources=0, error=None)
    for key in ("retries", "retry_waiting", "retry_max"):
        target.pop(key, None)
    store.save_plan(plan)
    store.drop_finding(qid)
    store.drop_writing()
    state = store.state()
    if state["phase"] in ("research", "review", "write", "check", "done"):
        state.update(phase="research", entry=None)
    store.save_state(state)
    return state


def prepare_continue(project: Project, rid: str, settings: dict | None = None) -> dict:
    """A stopped, interrupted, limited or failed research made ready to run again with today's ceilings."""
    store = Store(project, rid).must_exist()
    state = store.state()
    settings = settings or load_settings()
    wider = lambda was, now: None if was is None or now is None else max(was, now)  # None: 제한 없음
    state["max_calls"] = wider(state["max_calls"], settings["max_calls"])
    state["web"]["max_pages"] = wider(state["web"]["max_pages"], settings["web_pages"])
    state["web"]["max_requests"] = wider(state["web"]["max_requests"], settings["web_requests"])
    state["concurrency"] = wanted_workers(settings)
    store.save_state(state)
    return state


# --- the view the page and the command line show ----------------------------------------------

def status_of(state: dict, running: bool) -> str:
    """The status as shown: a run this process does not own is someone else's while its heartbeat is fresh,
    and interrupted once it is stale."""
    status = state.get("status") or "stopped"
    if status in ("running", "planning") and not running:
        age = _seconds_since(state.get("heartbeat"))
        if state.get("owner") and age is not None and age < STALE:
            return "elsewhere"
        return "interrupted"
    return status


def view(project: Project, rid: str, running: bool = False) -> dict:
    store = Store(project, rid).must_exist()
    state, plan, rounds = store.state(), store.plan(), store.rounds()
    status = status_of(state, running)
    questions = plan["questions"]
    for q in questions:
        if status not in ("running", "elsewhere") or q["status"] != "running":
            q.pop("retry_waiting", None)
    done = sum(1 for q in questions if q["status"] in ("done", "failed"))
    writing = state.get("writing") or [0, 0]
    if state["phase"] in ("check", "done"):
        writing = [writing[1], writing[1]]
    return {"id": rid, "chat": state.get("chat"), "question": state.get("question"), "status": status,
            "connection": (state.get("connection") or {}).get("id"),
            "connection_name": (state.get("connection") or {}).get("label"),
            "backend": state.get("backend"), "model": state.get("model"), "effort": state.get("effort"),
            "status_label": STATUS_WORDS.get(status, status), "phase": state["phase"],
            "phase_label": PHASE_WORDS.get(state["phase"], state["phase"]),
            "created_at": state.get("created_at"), "started_at": state.get("started_at"),
            "updated_at": state.get("updated_at"), "heartbeat": state.get("heartbeat"),
            "last_activity": state.get("last_activity") or "", "calls": state.get("calls", 0),
            "max_calls": state.get("max_calls"), "estimate": state.get("estimate"),
            "depth": state.get("depth", "normal"), "max_rows": plan_rows(state),
            "workers": state.get("workers") if status == "running" else None,
            "parallel": (state.get("workers") or {}).get("parallel") if status == "running" else None,
            "live": live_line(state, questions, status == "running"),
            "watch": state.get("watch") or [] if status == "running" else [],
            "perf": state.get("perf"), "write_now": bool(state.get("write_now")),
            "clarify": {k: state["clarify"].get(k) for k in ("questions", "answers", "skipped")},
            "plan": {"approved": plan["approved"],
                     "questions": [{k: q.get(k) for k in ("id", "text", "scopes", "expect", "origin", "round", "status",
                                                          "sources", "error", "retries", "retry_waiting", "retry_max")} for q in questions]},
            "progress": {"research": [done, len(questions)], "write": writing, "round": state.get("round", 0),
                         "rounds": state.get("max_rounds", 0)},
            "rounds": rounds, "sources_count": len(store.ledger().sources), "size_bytes": size_of(store.dir),
            "entry": state.get("entry"), "error": state.get("error"), "stop_reason": state.get("stop_reason"),
            "check": state.get("check"), "seconds": state.get("seconds", 0.0),
            "autopilot": state.get("autopilot") is True, "decisions": list(state.get("decisions") or []),
            "open_questions": list(state.get("open_questions") or []),
            "web": {k: state["web"].get(k) for k in ("pages", "requests", "max_pages", "max_requests")}}


def ledger_view(project: Project, rid: str) -> list[dict]:
    """The sources with the ids the report uses (`display_ids`), in that order."""
    store = Store(project, rid).must_exist()
    ledger = store.ledger()
    mapping = display_ids(ledger.sources, store.plan()["questions"])
    out = [{k: s.get(k) for k in ("title", "kind", "locator", "url", "path", "at", "questions")}
           | {"id": mapping[s["id"]], "snippet": rp.one_line((s.get("snippets") or [""])[0], 300)}
           for s in ledger.sources.values()]
    return sorted(out, key=lambda s: int(s["id"][1:]))
