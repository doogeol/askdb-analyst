"""대화 세션 유지 (docs/design-keep-session.md §4, §5, §9): which unit a model call belongs to, the registry of
kept CLI sessions, the decision to resume, start or run one-shot, and their deletion.

Pure: it runs no program and imports no `backends` (`keepsession_run` does that). Everything lives under
`account.folder()/sessions/<project>/`, outside every project tree, so backup, export and git never see it.
The transcripts Claude Code and Codex write in the person's home are deleted one by one, by the exact path
that was recorded, and only when the file name is the session id.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from pathlib import Path

from . import account, longctx, visuals

# --- the setting (§9) -----------------------------------------------------------------------------

DEFAULTS = {"on": True, "days": 7, "sessions": 50, "servers": 8, "idle_min": 30, "memory_mb": 4096}
RANGES = {"days": (1, 90), "sessions": (1, 500), "servers": (1, 20), "memory_mb": (512, 65536)}
IDLE_CHOICES = (10, 30, 60, 180, 0)  # minutes; 0 = 안 함


def check(value) -> dict:
    """The whole setting as it will be kept (missing keys take the default); ValueError (Korean) otherwise."""
    if value is None:
        return dict(DEFAULTS)
    if not isinstance(value, dict):
        raise ValueError("대화 세션 유지 설정은 JSON 객체여야 합니다.")
    unknown = [key for key in value if key not in DEFAULTS]
    if unknown:
        raise ValueError(f"알 수 없는 세션 설정입니다: {', '.join(map(str, unknown))[:200]}")
    out = {**DEFAULTS, **value}
    if not isinstance(out["on"], bool):
        raise ValueError("대화 세션 유지(on)는 켜짐 또는 꺼짐이어야 합니다.")
    for name, (low, high) in RANGES.items():
        if type(out[name]) is not int or not low <= out[name] <= high:
            raise ValueError(f"{name} 값은 {low}~{high} 사이의 정수여야 합니다.")
    if type(out["idle_min"]) is not int or out["idle_min"] not in IDLE_CHOICES:
        raise ValueError("idle_min 값은 10, 30, 60, 180, 0(안 함) 중 하나여야 합니다.")
    return out


# --- the unit a call belongs to (§7) ----------------------------------------------------------------

KINDS = ("chat", "wiki", "research")
ROLES = ("main", "sub-1", "sub-2", "sub-3")
KEY = re.compile(r"[0-9a-f]{20}(#sub-[1-3])?")


def unit_key(kind: str, unit_id: str, role: str = "main") -> str:
    if role not in ROLES:
        raise ValueError(f"unknown session role: {role!r}")
    base = hashlib.sha256(f"{kind}\0{unit_id}".encode("utf-8", "surrogatepass")).hexdigest()[:20]
    return base if role == "main" else f"{base}#{role}"


@dataclass(frozen=True)
class Unit:
    project_root: str
    kind: str
    unit_id: str
    role: str = "main"

    @property
    def key(self) -> str:
        return unit_key(self.kind, self.unit_id, self.role)


UNIT: contextvars.ContextVar[Unit | None] = contextvars.ContextVar("askdb_keep_unit", default=None)


def _root(project) -> str:
    root = project if isinstance(project, (str, os.PathLike)) else project.root  # a Path has its own `.root`
    return str(Path(root).expanduser().resolve())


@contextlib.contextmanager
def _set(value: Unit | None):
    token = UNIT.set(value)
    try:
        yield value
    finally:
        UNIT.reset(token)


def unit(project, kind: str, unit_id: str | None, role: str = "main"):
    """The calls inside belong to this unit; with no id they belong to none."""
    if kind not in KINDS:
        raise ValueError(f"unknown unit kind: {kind!r}")
    return _set(Unit(_root(project), kind, str(unit_id), role) if unit_id else None)


def unit_of(project, kind: str, unit_id: str | None, role: str = "main") -> Unit | None:
    """The `Unit` `unit(...)` would set (None: no id)."""
    if kind not in KINDS:
        raise ValueError(f"unknown unit kind: {kind!r}")
    return Unit(_root(project), kind, str(unit_id), role) if unit_id else None


def without():
    return _set(None)


def current() -> Unit | None:
    return UNIT.get()


# --- where it is kept (§4) --------------------------------------------------------------------------

REGISTRY = "registry.json"
MAX_SENT = 2000
SUB_AGE = timedelta(hours=1)
ORPHAN_AGE = timedelta(hours=1)  # a first turn has its folder before it has an entry

_lock = threading.RLock()
_held: dict[tuple[str, str], int] = {}  # (area, key) of runs going on: the sweep leaves them
on_drop: list = []  # callbacks (project_root, key, reason): the server pool closes what it holds


def base() -> Path:
    return account.folder() / "sessions"


def area(project) -> Path:
    return base() / hashlib.sha256(_root(project).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _key(key) -> str:
    text = key.key if isinstance(key, Unit) else key
    if not isinstance(text, str) or not KEY.fullmatch(text):
        raise ValueError(f"not a session key: {text!r}")
    return text


def _private(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    return path


def _read(where: Path) -> dict:
    """The registry of one area; an unreadable or foreign one counts as empty."""
    try:
        data = json.loads((where / REGISTRY).read_text(encoding="utf-8"))
        units = {key: entry for key, entry in data["units"].items()
                 if KEY.fullmatch(key) and isinstance(entry, dict)}
        return {"version": 1, "project": str(data.get("project") or ""), "units": units}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {"version": 1, "project": "", "units": {}}


def _write(where: Path, data: dict) -> None:
    _private(where.parent)
    _private(where)
    account.write_private(where / REGISTRY, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def load(project) -> dict:
    """{key: entry}."""
    with _lock:
        return _read(area(project))["units"]


def get(project, key) -> dict | None:
    return load(project).get(_key(key))


def put(project, key, entry: dict) -> None:
    key = _key(key)
    with _lock:
        where = area(project)
        data = _read(where)
        data["project"] = _root(project)
        data["units"][key] = entry
        _write(where, data)


def _dir_name(key: str, entry: dict | None) -> str:
    """The unit's folder: the key, or the one it had before a rekey (the CLI finds a session by cwd)."""
    name = (entry or {}).get("dir")
    return name if isinstance(name, str) and KEY.fullmatch(name) else key


def run_dir(project, key) -> Path:
    """The stable run folder of a unit, made 0700."""
    key = _key(key)
    with _lock:
        where = area(project)
        folder = where / _dir_name(key, _read(where)["units"].get(key))
        for path in (where.parent, where, folder, folder / "run"):
            _private(path)
        return folder / "run"


@contextlib.contextmanager
def hold(project, key):
    """While a turn runs: the sweep removes neither the entry nor the folder."""
    mark = (str(area(project)), _key(key))
    with _lock:
        _held[mark] = _held.get(mark, 0) + 1
    try:
        yield
    finally:
        with _lock:
            _held[mark] -= 1
            if not _held[mark]:
                del _held[mark]


# --- deletion ---------------------------------------------------------------------------------------

def _is_transcript(path: Path, session: str) -> bool:
    """`<id>.ext` or `…-<id>.ext`: the recorded file is this session's own."""
    stem = path.name.partition(".")[0]  # `.jsonl`, and the `.jsonl.zst` Codex makes of an old rollout
    return len(session) >= 8 and path.is_absolute() and (stem == session or stem.endswith(f"-{session}"))


def _delete_files(entry: dict) -> int:
    """Delete the recorded transcript files (exact paths only); a folder left empty goes too."""
    session, count = str(entry.get("session") or ""), 0
    for name in entry.get("files") or []:
        path = Path(str(name))
        if not _is_transcript(path, session):
            continue
        try:
            path.unlink()
        except OSError:
            continue
        count += 1
        with contextlib.suppress(OSError):
            path.parent.rmdir()  # only an empty one
    return count


def _remove(where: Path, data: dict, key: str) -> tuple[int, int]:
    """Take one entry out of `data` with its files and folder: (entries, files) removed."""
    entry = data["units"].pop(key, None)
    files = _delete_files(entry) if entry else 0
    folder = _dir_name(key, entry)
    if not any(_dir_name(other, kept) == folder for other, kept in data["units"].items()):
        shutil.rmtree(where / folder, ignore_errors=True)
    return (1 if entry else 0), files


def _tell(root: str, keys: list[str], reason: str) -> None:
    for key in keys:
        for callback in list(on_drop):
            with contextlib.suppress(Exception):  # a failing hook must not stop a deletion
                callback(root, key, reason)


def drop(project, key, reason: str = "") -> int:
    """Forget a session: its transcript files, unit folder and (by the hook) server. Files deleted."""
    key = _key(key)
    with _lock:
        where = area(project)
        data = _read(where)
        had = key in data["units"]
        files = _remove(where, data, key)[1]
        if had:
            _write(where, data)
    _tell(_root(project), [key], reason)
    return files


def drop_unit(project, kind: str, unit_id: str, reason: str = "삭제") -> int:
    """A chat, note or research is deleted: its session and those of its sub-agents."""
    keys = [unit_key(kind, str(unit_id), role) for role in ROLES]
    return sum(drop(project, key, reason) for key in keys)


def rekey(project, old: Unit, new: Unit) -> None:
    """A note got its page id: the entry moves to the new key and keeps its folder."""
    if old.key == new.key:
        return
    with _lock:
        entry = get(project, old.key)
        if entry is None:
            return
        drop(project, new.key, "이름이 바뀜")
        where = area(project)
        data = _read(where)
        entry = data["units"].pop(old.key)
        data["units"][new.key] = {**entry, "kind": new.kind, "unit_id": new.unit_id,
                                  "dir": _dir_name(old.key, entry)}
        _write(where, data)
    _tell(_root(project), [old.key], "이름이 바뀜")


def _time(text) -> datetime:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return datetime.min


def sweep(project, setting: dict | None = None, now: datetime | None = None) -> dict:
    """Expired entries, those beyond the cap (least recently used first), old sub-agent entries and
    folders nothing refers to. Returns {"sessions": n, "files": n}."""
    setting, now = check(setting), now or datetime.now()
    removed, files, gone = 0, 0, []
    with _lock:
        where = area(project)
        if not where.is_dir():
            return {"sessions": 0, "files": 0}
        data = _read(where)
        held = {key for place, key in _held if place == str(where)}
        used = {key: _time(entry.get("last_used")) for key, entry in data["units"].items()}
        old = {key for key, at in used.items()
               if now - at > (SUB_AGE if "#" in key else timedelta(days=setting["days"]))} - held
        mains = sorted((key for key in used if "#" not in key and key not in old), key=used.get, reverse=True)
        old |= set(mains[setting["sessions"]:]) - held
        for key in old:
            n, f = _remove(where, data, key)
            removed, files = removed + n, files + f
            gone.append(key)
        if gone:
            _write(where, data)
        kept = {_dir_name(key, entry) for key, entry in data["units"].items()} | held
        for folder in where.iterdir():
            if folder.name in kept or not KEY.fullmatch(folder.name) or not folder.is_dir():
                continue
            stamps = [p.stat().st_mtime for p in (folder, folder / "run") if p.exists()]
            if now - datetime.fromtimestamp(max(stamps)) > ORPHAN_AGE:
                shutil.rmtree(folder, ignore_errors=True)
                gone.append(folder.name)
        root = data["project"] or _root(project)
    _tell(root, gone, "기간이 지남")
    return {"sessions": removed, "files": files}


def _areas(project=None) -> list[Path]:
    if project is not None:
        return [area(project)]
    with contextlib.suppress(OSError):
        return [path for path in base().iterdir() if path.is_dir() and not path.is_symlink()]
    return []


def clear_all(project=None) -> dict:
    """지우기: every kept session (of one project). "missing" counts those of Claude Code and Codex whose
    transcript file askdb never found, so could not delete."""
    out = {"sessions": 0, "files": 0, "missing": 0}
    told: list[tuple[str, list[str]]] = []
    with _lock:
        for where in _areas(project):
            data = _read(where)
            keys = list(data["units"])
            for key in keys:
                entry = data["units"][key]
                if entry.get("cli") in ("claude_code", "codex") and entry.get("session") and not entry.get("files"):
                    out["missing"] += 1
                sessions, files = _remove(where, data, key)
                out["sessions"] += sessions
                out["files"] += files
            told.append((data["project"], keys))
            shutil.rmtree(where, ignore_errors=True)
    for root, keys in told:
        _tell(root, keys, "지우기")
    return out


def _size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def listing() -> dict:
    """{"count", "bytes", "oldest"} over every project: the folders and the transcript files."""
    count, size, oldest = 0, 0, None
    with _lock:
        for where in _areas():
            for folder, _, names in os.walk(where):
                size += sum(_size(Path(folder) / name) for name in names)
            for entry in _read(where)["units"].values():
                count += 1
                size += sum(_size(Path(str(name))) for name in entry.get("files") or [])
                made = entry.get("created")
                if isinstance(made, str) and (oldest is None or made < oldest):
                    oldest = made
    return {"count": count, "bytes": size, "oldest": oldest}


# --- the decision (§5) --------------------------------------------------------------------------------

def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


@dataclass
class Facts:
    """What a kept session was made under: any difference starts a new one."""
    app: object = None
    cli: object = None
    model: object = None
    consent: object = None
    data: object = None
    scope: object = None
    tools: object = None
    mode: object = None

    def parts(self) -> dict:
        return {f.name: _hash(_canonical(getattr(self, f.name))) for f in fields(self)}

    def fingerprint(self) -> str:
        return _hash(_canonical({f.name: getattr(self, f.name) for f in fields(self)}))


CHANGED = {"app": "askdb 업데이트", "cli": "프로그램 업데이트", "model": "연결·모델이 바뀜", "consent": "동의가 바뀜",
           "data": "자료가 바뀜", "scope": "범위가 바뀜", "tools": "도구가 바뀜", "mode": "답 방식이 바뀜"}
TEXT_MODE = "SQL 답변 방식"
NOT_CAPABLE = "이 버전은 이어가기 미지원"
FIRST = "첫 질문"
UNFINISHED, CUT, SHRUNK = "앞 질문이 끝나지 않음", "답이 끊김", "프로그램이 대화를 줄임"
EARLIER_CHANGED, SUMMARISED = "앞 대화가 바뀜", "앞부분을 요약함"
TOO_LONG = "대화가 길어짐"
NO_FILE = "세션 파일 없음"
MAX_TURNS_UNKNOWN_WINDOW = 20


def diff_field(old_parts: dict | None, new_parts: dict) -> str | None:
    """The first field (in `Facts` order) that differs."""
    old_parts = old_parts if isinstance(old_parts, dict) else {}
    return next((f.name for f in fields(Facts) if old_parts.get(f.name) != new_parts.get(f.name)), None)


def chain(history: list) -> str:
    """A hash over the (question, digest) pairs of `history`, the flat list of messages `ask_cli` gets."""
    out = ""
    for asked, told in zip(history[::2], history[1::2]):
        out = _hash(out + _hash(longctx.text_of(asked.get("content"))) + _hash(longctx.text_of(told.get("content"))))
    return out


@dataclass
class Plan:
    kind: str  # "resume" | "start" | "oneshot"
    reason: str | None = None
    entry: dict | None = None


def decide(project, key, facts: Facts, history: list | None, *, setting: dict | None = None, capable: bool = True,
           text_mode: bool = False, window_chars: int | None = None, now: datetime | None = None) -> Plan:
    """Resume, start or one-shot; the first rule that applies wins. `history` is None for `complete`
    calls (wiki, research), which have no chain. It changes nothing: before a "start" the caller drops
    the old entry. `window_chars`: the characters that fit the model's window, None when unknown."""
    setting = check(setting)
    if not setting["on"]:
        return Plan("oneshot")
    if key is None:
        return Plan("oneshot")
    if text_mode:
        return Plan("oneshot", TEXT_MODE)
    if not capable:
        return Plan("oneshot", NOT_CAPABLE)
    entry = get(project, key)
    if entry is None:
        return Plan("start", FIRST)

    def start(reason: str) -> Plan:
        return Plan("start", reason, entry)

    if (now or datetime.now()) - _time(entry.get("last_used")) > timedelta(days=setting["days"]):
        return start(FIRST)  # expired but not swept yet
    if entry.get("dirty"):
        return start(str(entry["dirty"]))
    if entry.get("fingerprint") != facts.fingerprint():
        name = diff_field(entry.get("parts"), facts.parts())
        backend = facts.cli.get("backend") if isinstance(facts.cli, dict) else None
        if name == "cli" and backend and backend != entry.get("cli"):
            name = "model"  # another connection, not an update of the same program
        return start(CHANGED.get(name, CHANGED["app"]))
    if history is not None and (entry.get("history") != len(history) // 2 or entry.get("chain") != chain(history)):
        return start(SUMMARISED if longctx.summarised_already(history) else EARLIER_CHANGED)
    if window_chars is not None:
        if entry.get("chars", 0) > 0.6 * window_chars:
            return start(TOO_LONG)
    elif entry.get("turns", 0) >= MAX_TURNS_UNKNOWN_WINDOW:
        return start(TOO_LONG)
    if any(not os.path.isfile(str(name)) for name in entry.get("files") or []):
        return start(NO_FILE)
    return Plan("resume", None, entry)


# --- after a turn -------------------------------------------------------------------------------------

def _stamp(now: datetime | None) -> str:
    return (now or datetime.now()).isoformat(timespec="seconds")


def _private_files(files) -> list[str]:
    out = [str(name) for name in files]
    for name in out:
        with contextlib.suppress(OSError):
            os.chmod(name, 0o600)
    return out


def record_turn(project, key: Unit, *, cli: str, session: str, facts: Facts, history: list | None = None,
                sent=(), chars: int = 0, files=(), now: datetime | None = None) -> dict:
    """An answered turn. `history` already holds this turn's pair; `chars` is this turn's sent plus
    received; `sent` the hashes of what went in; `files` the transcript paths found for `session`."""
    with _lock:
        old = get(project, key.key)
        if old and old.get("session") != session:
            _delete_files(old)
            old = {"dir": old.get("dir")}
        old = old or {}
        # This marker describes just the preceding turn. Drop it unless that turn sets it again.
        previous = [h for h in old.get("sent", []) if h != _REQUIRED_MARK]
        hashes = list(dict.fromkeys([*previous, *sent]))[-MAX_SENT:]
        entry = {
            "kind": key.kind, "unit_id": key.unit_id, "cli": cli, "session": session,
            "fingerprint": facts.fingerprint(), "parts": facts.parts(),
            "chain": chain(history) if history is not None else None,
            "history": len(history) // 2 if history is not None else None,
            "turns": old.get("turns", 0) + 1, "sent": hashes, "chars": old.get("chars", 0) + chars,
            "dirty": None, "created": old.get("created") or _stamp(now), "last_used": _stamp(now),
            "files": list(dict.fromkeys([*old.get("files", []), *_private_files(files)])),
            "dir": _dir_name(key.key, old),
        }
        put(project, key.key, entry)
    return entry


def mark_dirty(project, key, reason: str, *, cli: str | None = None, session: str | None = None,
               files=(), now: datetime | None = None) -> None:
    """A turn that did not end well: the next one starts fresh. With `session` given, a session that
    has no entry yet (its first turn failed) is noted too, so its transcript can be deleted."""
    with _lock:
        entry = get(project, key)
        if entry is None:
            if session is None:
                return
            entry = {"cli": cli, "session": session, "turns": 0, "sent": [], "chars": 0, "files": [],
                     "created": _stamp(now), "dir": _dir_name(_key(key), None)}
            if isinstance(key, Unit):
                entry.update(kind=key.kind, unit_id=key.unit_id)
        if session is None or session == entry.get("session"):
            entry["files"] = list(dict.fromkeys([*entry.get("files", []), *_private_files(files)]))
        entry.update(dirty=reason, last_used=_stamp(now))
        put(project, key, entry)


# --- what a resumed turn sends (§5) --------------------------------------------------------------------

_REQUIRED_MARK = _hash(visuals.REQUIRED_HEAD)
RESUME_HEAD = "같은 대화의 다음 질문입니다.\n처음에 받은 규칙과 답 제출 방식을 그대로 따르세요."
BIG = 2000
FENCED = re.compile(r"(<<<([0-9a-f]{12})\n)(.*?)(\n\2>>>)", re.S)  # wiki_ai's sections; the mark is random
HEADING = re.compile(r"(?m)^(?=#{1,6} |\[[^\]\n]{1,30}\])")


def notes_unsent(notes: list, sent) -> tuple[list, list[str]]:
    """(the notes not yet in the session, their hashes)."""
    known = set(sent)
    # The selected formats belong to one turn. A resumed CLI also receives the current selection
    # if it is identical to an earlier one, and an explicit reset once the user clears it.
    required = any(n.startswith(visuals.REQUIRED_HEAD) for n in notes)
    out, marks = [], []
    if _REQUIRED_MARK in known and not required:
        out.append("이전 질문의 필수 시각화 선택은 해제되었습니다. 이 질문에는 이전 선택을 적용하지 마세요.")
    for note in notes:
        if note.startswith(visuals.REQUIRED_HEAD):
            out.append(note)
            marks.append(_REQUIRED_MARK)
            continue
        mark = _hash(note)
        if mark not in known or (_REQUIRED_MARK in known and note.startswith("[시각화:")):
            out.append(note)
            marks.append(mark)
    return out, marks


def dedupe(prompt: str, sent) -> tuple[str, list[str]]:
    """(the prompt with the long blocks the session already has replaced by one line, the hashes of its
    long blocks). The first block and the last line are never replaced. A fenced section is one block,
    and its fence lines stay; the rest is cut before each heading that follows a blank line."""
    known, marks = set(sent), []
    body = prompt.rstrip("\n")
    end = prompt[len(body):]
    body, newline, last = body.rpartition("\n")
    if not newline:
        return prompt, []

    def block(text: str, first: bool) -> str:
        if first or len(text) < BIG:
            return text
        core = text.strip("\n")
        mark = _hash(core)
        marks.append(mark)
        if mark not in known:
            return text
        head = " ".join(core[:40].split())
        note = f'(이 자리의 자료는 이 대화에서 이미 보낸 것과 같습니다: "{head}…" 로 시작하는 {len(core):,}자)'
        return text.replace(core, note, 1)

    def plain(text: str, at_start: bool) -> str:
        cuts = [0, *(m.start() for m in HEADING.finditer(text)
                     if m.start() and text[:m.start()].endswith("\n\n")), len(text)]
        return "".join(block(text[a:b], at_start and a == 0) for a, b in zip(cuts, cuts[1:]))

    out, at = [], 0
    for found in FENCED.finditer(body):
        out.append(plain(body[at:found.start()], at == 0))
        out.append(found[1] + block(found[3], False) + found[4])
        at = found.end()
    out.append(plain(body[at:], at == 0))
    return "".join(out) + newline + last + end, marks


# --- words for the 근거 line (§8) -----------------------------------------------------------------------

def session_words(state: str | None, reason: str | None = None, turn: int | None = None,
                  saved: int | None = None) -> str:
    """세션 이어서 (N번째, 보낸 글 −K자) / 새 세션 (이유); "" for a one-shot run."""
    if state == "resume":
        inside = [f"{turn}번째"] if turn else []
        if saved and saved > 0:
            inside.append(f"보낸 글 −{saved:,}자")
        return "세션 이어서" + (f" ({', '.join(inside)})" if inside else "")
    if state == "start":
        return "새 세션" + (f" ({reason})" if reason else "")
    return ""
