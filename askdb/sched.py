"""Scheduled jobs (예약 작업, design-agent §4): the definitions, their checks, and what a project keeps of them
under `local/sched/`. The clock and the runs are `sched_run`, the encyclopedia kind `sched_wiki`, the model
calls `sched_model`, the routes `web_sched`.

Every read and write happens on the event loop with no await between them, so the server cannot overwrite
its own changes. A request's id is checked against its pattern and looked up in a listing; it is never
joined into a path as it came.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import account, backends, chats, sched_when, wiki, wiki_fs
from . import statlog
from .config import Project

VERSION = 1
MAX_JOBS = 100
NAME_MOST, INSTRUCTION_MOST = 60, 4000
TARGET_WIKI, TARGET_CHAT = "백과", "예약 작업"
BUDGET = {"calls_run": 40, "calls_day": 120, "pages_run": 20, "out_tokens_run": 200_000}
BUDGET_RANGE = {"calls_run": (1, 500), "calls_day": (1, 5000), "pages_run": (1, 100),
                "out_tokens_run": (1000, 2_000_000)}
KEEP, KEEP_MOST = 30, 365
CALLS_ALL, CALLS_ALL_MOST = 400, 5000
RUNS_KEPT = 50
PROPOSALS_PER_JOB, PROPOSALS_BYTES, PROPOSAL_DAYS = 200, 50_000_000, 30
PAGE = 200  # listings are read at most this many at a time
JOB_ID, RUN_ID, PROPOSAL_ID = re.compile(r"j[0-9a-f]{10}"), re.compile(r"r[0-9a-f]{12}"), re.compile(r"p[0-9a-f]{12}")
EDITABLE = ("name", "kind", "enabled", "instruction", "inputs", "target", "when", "mode", "connection", "model",
            "same_chat", "keep", "budget")


class SchedError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message, self.status, self.code = message, status, code


def missing(what: str = "예약 작업") -> SchedError:
    return SchedError(f"{what}을(를) 찾을 수 없습니다.", 404, "not_found")


# --- the kinds --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Kind:
    """What a kind of job does. `plan(run)` returns the steps of one run (async), `step(run, item)` does one,
    `undo(project, job, journal_lines)` takes a run back. A later branch registers its own with `register`."""
    label: str
    plan: Callable
    step: Callable
    undo: Callable
    parallel: bool = False  # steps run at once by sub-workers (subwork.Crew); applying a change stays one at a time


KINDS: dict[str, Kind] = {}
NOT_YET: dict[str, str] = {}  # listed as not ready until a later phase


def register(name: str, kind: Kind) -> None:
    KINDS[name] = kind


# --- places ------------------------------------------------------------------------------------------

def folder(project: Project) -> Path:
    return project.local / "sched"


def ensure(project: Project) -> Path:
    where = folder(project)
    where.mkdir(parents=True, exist_ok=True)
    ignore = project.local / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    return where


def _write(project: Project, path: Path, data: dict) -> None:
    ensure(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    wiki.write_json(path, data)


def new_id(prefix: str, size: int, taken) -> str:
    while (found := prefix + secrets.token_hex(size // 2)) in taken:
        pass
    return found


# --- definitions --------------------------------------------------------------------------------------

def jobs(project: Project) -> list[dict]:
    data = wiki.read_json(folder(project) / "jobs.json")
    found = data.get("jobs") if data.get("version") == VERSION else None
    return [j for j in found if isinstance(j, dict) and isinstance(j.get("id"), str) and JOB_ID.fullmatch(j["id"])
            ] if isinstance(found, list) else []


def save_jobs(project: Project, found: list[dict]) -> None:
    _write(project, folder(project) / "jobs.json", {"version": VERSION, "jobs": found})


def get(project: Project, jid: str) -> dict:
    if isinstance(jid, str) and JOB_ID.fullmatch(jid):
        for job in jobs(project):
            if job["id"] == jid:
                return job
    raise missing()


def _text(value, what: str, most: int, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > most or not (empty or value.strip()):
        raise SchedError(f"{what}: 1~{most}자의 글이어야 합니다.")
    return value.strip()


def _int(value, what: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise SchedError(f"{what}: {low}~{high} 사이의 정수여야 합니다.")
    return value


def wiki_folder(typed) -> str:
    """A wiki folder a job may own or read, spelled the way askdb names folders."""
    if not isinstance(typed, str) or not typed.strip():
        raise SchedError("위키 폴더 이름을 적으세요.")
    parts = [p for p in wiki.nfc(typed).strip().strip("/").split("/")]
    if len(parts) > wiki.MAX_DEPTH:
        raise SchedError(f"위키 폴더는 {wiki.MAX_DEPTH}단계까지입니다.")
    try:
        return "/".join(wiki_fs.segment_name(part, top=not number) for number, part in enumerate(parts))
    except wiki.WikiError as exc:
        raise SchedError(f"위키 폴더 이름: {exc}") from None


def subs_of(project: Project, subs: list) -> list[str]:
    """The subscriptions a 구독 요약 may read: there, with a copy (level 2+) and 내 AI로 보내기 on (§8.3)."""
    from . import peer_copy

    if not subs:
        raise SchedError("읽을 구독을 하나 이상 고르세요.")
    for sid in subs:
        sub = peer_copy.find(project, sid)
        if sub is None:
            raise SchedError("없는 구독입니다.")
        if sub.get("level_seen", 0) < 2 or not peer_copy.ai_ok(sub):
            raise SchedError(f"'{peer_copy.title(sub)}' 구독은 '내 AI로 보내기'를 켠 뒤에 읽을 수 있습니다.")
    return list(dict.fromkeys(subs))


def inputs_of(value, project: Project, kind: str = "", held: dict | None = None) -> dict:
    """`held`: the job's inputs when the change does not name them (a lost consent must not block turning a
    job off)."""
    value = value if value is not None else {}
    if not isinstance(value, dict) or set(value) - {"sources", "wiki", "subs"}:
        raise SchedError("inputs: 읽을 자료 형식이 잘못되었습니다.")
    sources, folders, subs = value.get("sources") or [], value.get("wiki") or [], value.get("subs") or []
    if not all(isinstance(x, list) and len(x) <= 100 and all(isinstance(v, str) and len(v) <= 300 for v in x)
               for x in (sources, folders, subs)):
        raise SchedError("inputs: 목록은 100개까지의 글입니다.")
    if kind == "digest":  # §9.4: what reads a subscription reads nothing else
        if sources or folders:
            raise SchedError("구독 요약은 구독만 읽습니다. 자료와 위키 폴더는 비워 두세요.")
        return {"sources": [], "wiki": [], "subs": held["subs"] if held else subs_of(project, subs)}
    if subs:
        raise SchedError("구독은 '구독 요약' 작업만 읽을 수 있습니다.")
    have = {s.get("name") for s in project.load().get("sources", []) if isinstance(s, dict)}
    if not held and (unknown := [s for s in sources if s not in have or s == wiki.SOURCE]):
        raise SchedError(f"없는 자료입니다: {unknown[0]}")
    return {"sources": list(dict.fromkeys(sources)), "wiki": list(dict.fromkeys(wiki_folder(f) for f in folders)),
            "subs": []}


def check(project: Project, data: dict, old: dict | None = None) -> dict:
    """The job `data` makes (a full definition for a new one, the changed fields over `old`), complete and
    checked; without `id`, `created` and `text_version`."""
    if not isinstance(data, dict):
        raise SchedError("예약 작업의 형식이 잘못되었습니다.")
    if unknown := set(data) - set(EDITABLE):
        raise SchedError(f"알 수 없는 항목입니다: {sorted(unknown)[0]}")
    given = {**({key: old.get(key) for key in EDITABLE} if old else {}), **data}
    name = _text(given.get("name"), "이름", NAME_MOST)
    kind = given.get("kind")
    if not isinstance(kind, str):
        raise SchedError("작업 종류를 확인하세요.")
    if kind not in KINDS:
        raise SchedError(f"{NOT_YET[kind]}은(는) 다음 버전에서 쓸 수 있습니다." if kind in NOT_YET
                         else "kind: 알 수 없는 작업 종류입니다.")
    enabled, same_chat = given.get("enabled", True), given.get("same_chat", False)
    if not isinstance(enabled, bool) or not isinstance(same_chat, bool):
        raise SchedError("enabled, same_chat: true 또는 false 여야 합니다.")
    instruction = _text(given.get("instruction"), "지시", INSTRUCTION_MOST)
    held = old["inputs"] if old and "inputs" not in data and old.get("kind") == kind else None
    inputs = inputs_of(given.get("inputs"), project, kind, held)
    target = given.get("target") or {}
    if not isinstance(target, dict) or set(target) - {"wiki_folder", "chat_folder", "chat_folder_id"}:
        raise SchedError("target: 쓸 곳의 형식이 잘못되었습니다.")
    folder_id = target.get("chat_folder_id")
    if folder_id is not None and not (isinstance(folder_id, str) and folder_id.startswith("f")
                                      and chats.ID.fullmatch(folder_id)):
        raise SchedError("저장할 대화 폴더를 다시 선택하세요.")
    chat_target = target.get("chat_folder") or folder_id
    if chat_target and (target.get("wiki_folder") or kind not in ("ask", "digest")):
        raise SchedError("결과를 저장할 곳을 한 곳만 선택하세요.")
    if (kind == "ask" and not target.get("wiki_folder")) or (kind == "digest" and chat_target):
        chat = target.get("chat_folder")
        chat = TARGET_CHAT if chat in (None, "") else _text(chat, "대화 폴더", chats.MAX_TITLE)
        target = {"wiki_folder": None, "chat_folder": chat}
        if folder_id:
            target["chat_folder_id"] = folder_id
    else:
        given_folder = target.get("wiki_folder") or f"{TARGET_WIKI}/{wiki.file_name(name)}"
        target = {"wiki_folder": wiki_folder(given_folder), "chat_folder": None}
        if kind not in ("ask", "digest") and not inputs["sources"] and not inputs["wiki"]:
            raise SchedError("읽을 자료나 위키 폴더를 하나 이상 고르세요.")
    try:
        when = sched_when.check(given.get("when") or {"every": "off"})
    except ValueError as exc:
        raise SchedError(str(exc)) from None
    mode = given.get("mode") or "suggest"
    if mode not in ("suggest", "auto"):
        raise SchedError("mode: suggest(제안만) 또는 auto(자동 적용)입니다.")
    if kind == "ask" and target["wiki_folder"]:
        # A scheduled answer always creates a separate note, never edits an existing page.
        mode, same_chat = "auto", False
    connection, model = given.get("connection"), given.get("model") or None
    if connection is not None and (not isinstance(connection, str) or connection not in backends.BACKENDS):
        raise SchedError("없는 AI 연결입니다.")
    try:
        model = backends.check_model(model, connection)
    except ValueError as exc:
        raise SchedError(str(exc)) from None
    budget = given.get("budget") or {}
    if not isinstance(budget, dict) or set(budget) - set(BUDGET):
        raise SchedError("budget: 한도의 형식이 잘못되었습니다.")
    budget = {key: _int(budget.get(key, default), f"budget.{key}", *BUDGET_RANGE[key]) for key, default in BUDGET.items()}
    return {"name": name, "kind": kind, "enabled": enabled, "instruction": instruction, "inputs": inputs,
            "target": target, "when": when, "mode": mode, "connection": connection, "model": model,
            "same_chat": same_chat, "keep": _int(given.get("keep", KEEP), "keep", 1, KEEP_MOST), "budget": budget}


def add(project: Project, data: dict) -> dict:
    found = jobs(project)
    if len(found) >= MAX_JOBS:
        raise SchedError(f"예약 작업은 {MAX_JOBS}개까지 만들 수 있습니다.", 409, "full")
    job = {"id": new_id("j", 10, {j["id"] for j in found}), **check(project, data),
           "created": sched_when.stamp(sched_when.now()), "text_version": 1}
    save_jobs(project, [*found, job])
    return job


def change(project: Project, jid: str, data: dict) -> tuple[dict, dict]:
    """(the job as it was, as it is now)."""
    old = get(project, jid)
    new = {**old, **check(project, data, old)}
    if any(new[key] != old[key] for key in ("kind", "instruction", "inputs", "target")):
        new["text_version"] = old.get("text_version", 1) + 1
    save_jobs(project, [new if j["id"] == jid else j for j in jobs(project)])
    return old, new


def remove(project: Project, jid: str) -> None:
    """The definition, its state, runs, journals and proposals. The pages it wrote stay."""
    get(project, jid)
    for run in runs(project, jid):
        journal_path(project, run["id"]).unlink(missing_ok=True)
    for where in (folder(project) / "runs" / jid, folder(project) / "proposals" / jid):
        shutil.rmtree(where, ignore_errors=True)
    state = states(project)
    state.pop(jid, None)
    save_states(project, state)
    save_jobs(project, [j for j in jobs(project) if j["id"] != jid])


# --- state --------------------------------------------------------------------------------------------

def blank_state() -> dict:
    return {"next_due": None, "catching": False, "fails": 0, "paused": None, "blocked": None, "running": None,
            "cursor": {}, "text_version": 0, "day": None, "calls_day": 0, "pages": {}, "taken": [], "chats": [],
            "last_run": None}


def states(project: Project) -> dict:
    data = wiki.read_json(folder(project) / "state.json")
    found = data.get("jobs") if data.get("version") == VERSION else None
    return found if isinstance(found, dict) else {}


def state_of(project: Project, jid: str) -> dict:
    kept = states(project).get(jid)
    return {**blank_state(), **(kept if isinstance(kept, dict) else {})}


def save_states(project: Project, found: dict) -> None:
    _write(project, folder(project) / "state.json", {"version": VERSION, "jobs": found})


def update_state(project: Project, jid: str, **changes) -> dict:
    found = states(project)
    state = {**blank_state(), **(found.get(jid) or {}), **changes}
    found[jid] = state
    save_states(project, found)
    return state


# --- runs ---------------------------------------------------------------------------------------------

def _folder_of(project: Project, kind: str, jid: str) -> Path:
    if not JOB_ID.fullmatch(jid):
        raise missing()
    return folder(project) / kind / jid


def _records(where: Path, pattern: re.Pattern) -> list[dict]:
    if not where.is_dir():
        return []
    found = []
    for path in where.iterdir():
        if path.suffix == ".json" and pattern.fullmatch(path.stem):
            data = wiki.read_json(path)
            if data.get("id") == path.stem:
                found.append(data)
    return found


def runs(project: Project, jid: str) -> list[dict]:
    """Newest first."""
    return sorted(_records(_folder_of(project, "runs", jid), RUN_ID),
                  key=lambda r: (str(r.get("started")), r.get("sequence", 0), r["id"]), reverse=True)


def run_of(project: Project, jid: str, rid: str) -> dict:
    if isinstance(rid, str) and RUN_ID.fullmatch(rid):
        for run in runs(project, jid):
            if run["id"] == rid:
                return run
    raise missing("실행 기록")


def save_run(project: Project, record: dict) -> None:
    where = _folder_of(project, "runs", record["job"])
    # A rejected attempt and a retry can start in the very same second. Undo keeps this original order.
    record.setdefault("sequence", time.time_ns() // 1000)
    path = where / f"{record['id']}.json"
    new = not path.exists()
    _write(project, path, record)
    if new:
        statlog.scheduled(project, record)
    for old in runs(project, record["job"])[RUNS_KEPT:]:
        (where / f"{old['id']}.json").unlink(missing_ok=True)
        journal_path(project, old["id"]).unlink(missing_ok=True)


# --- journal ------------------------------------------------------------------------------------------

def journal_path(project: Project, rid: str) -> Path:
    if not RUN_ID.fullmatch(rid):
        raise missing("실행 기록")
    return folder(project) / "journal" / f"{rid}.jsonl"


def journal_write(project: Project, rid: str, line: dict) -> None:
    ensure(project)
    path = journal_path(project, rid)
    path.parent.mkdir(exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
        handle.flush()


def journal_read(project: Project, rid: str) -> list[dict]:
    """One dict per change ("begun" lines, each with `done` when the after-line followed), in order."""
    try:
        text = journal_path(project, rid).read_text(encoding="utf-8")
    except OSError:
        return []
    found: dict[int, dict] = {}
    for raw in text.splitlines():
        try:
            line = json.loads(raw)
            number = line["n"]
        except (ValueError, KeyError, TypeError):
            continue  # a line cut off by a crash
        if line.get("state") == "begun":
            found[number] = {**line, "done": False}
        elif number in found:
            found[number]["done"] = True
    return [found[n] for n in sorted(found)]


# --- proposals ----------------------------------------------------------------------------------------

def proposals(project: Project, jid: str) -> list[dict]:
    """Newest first."""
    return sorted(_records(_folder_of(project, "proposals", jid), PROPOSAL_ID),
                  key=lambda p: (str(p.get("created")), p["id"]), reverse=True)


def proposal(project: Project, jid: str, pid: str) -> dict:
    if isinstance(pid, str) and PROPOSAL_ID.fullmatch(pid):
        for item in proposals(project, jid):
            if item["id"] == pid:
                return item
    raise missing("제안")


def put_proposal(project: Project, item: dict) -> None:
    _write(project, _folder_of(project, "proposals", item["job"]) / f"{item['id']}.json", item)


def drop_proposal(project: Project, jid: str, pid: str) -> None:
    proposal(project, jid, pid)  # it is there
    (_folder_of(project, "proposals", jid) / f"{pid}.json").unlink(missing_ok=True)


def add_proposal(project: Project, item: dict) -> str:
    """Store a proposal: it replaces the waiting one of the same page; old ones and those past the caps go."""
    jid = item["job"]
    for old in proposals(project, jid):
        if old.get("page") == item["page"]:
            drop_proposal(project, jid, old["id"])
    pid = new_id("p", 12, {p["id"] for p in proposals(project, jid)})
    put_proposal(project, {**item, "id": pid, "created": sched_when.stamp(sched_when.now())})
    prune_proposals(project, jid)
    return pid


def prune_proposals(project: Project, jid: str) -> int:
    """How many went: older than PROPOSAL_DAYS, past PROPOSALS_PER_JOB, or past PROPOSALS_BYTES."""
    horizon = sched_when.now() - dt.timedelta(days=PROPOSAL_DAYS)
    gone, size = 0, 0
    for number, item in enumerate(proposals(project, jid)):
        where = _folder_of(project, "proposals", jid) / f"{item['id']}.json"
        with contextlib.suppress(OSError):
            size += where.stat().st_size
        made = sched_when.parse(item.get("created"))
        if number >= PROPOSALS_PER_JOB or size > PROPOSALS_BYTES or made is None or made < horizon:
            where.unlink(missing_ok=True)
            gone += 1
    return gone


# --- the PC-wide cap (account folder) ------------------------------------------------------------------

SETTINGS, USAGE = "sched.json", "sched-usage.json"


def settings() -> dict:
    value = wiki.read_json(account.folder() / SETTINGS).get("calls_day_all")
    return {"calls_day_all": value if type(value) is int and 1 <= value <= CALLS_ALL_MOST else CALLS_ALL}


def save_settings(data: dict) -> dict:
    value = data.get("calls_day_all")
    _int(value, "하루 모델 호출 한도", 1, CALLS_ALL_MOST)
    account.write_private(account.folder() / SETTINGS, json.dumps({"calls_day_all": value}).encode("utf-8"))
    return settings()


def calls_today_all(today: str) -> int:
    data = wiki.read_json(account.folder() / USAGE)
    return data["calls"] if data.get("day") == today and type(data.get("calls")) is int else 0


def count_call_all(today: str) -> None:
    account.write_private(account.folder() / USAGE,
                          json.dumps({"day": today, "calls": calls_today_all(today) + 1}).encode("utf-8"))
