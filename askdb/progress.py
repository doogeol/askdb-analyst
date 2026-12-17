"""Expected time of what runs now (0.8.10): one estimate per run, corrected as the run's events come in.

Before a run starts its time is estimated from this PC's history of the same kind (chat, research, pictures, wiki)
on the same connection, model and mode. Without history it is a wide range marked `처음이라 정확하지 않음`. While it
runs, the events it already has (queued, model turns, tool calls, sections n/m, sub-questions n/m, continuations,
a rate-limit pause) re-project the end; a change of more than 25 % and 15 seconds is shown with a short reason taken
from what actually happened, and the last changes are kept for the tooltip. Nothing ends a run here: a run that
says nothing for `SILENT` seconds is shown as `응답 없음 N분째` with 중지 / 건너뛰기 / 계속 기다리기.

History keeps durations and counts only (`progress-history.json` beside the settings, capped): never a question,
an answer, a title or a path.

Other code adds what it knows with `note(run_id, reason, detail)` (e.g. a sub-worker: `note(rid, "extra", 3)`)."""
from __future__ import annotations

import contextvars
import datetime as dt
import json
import os
import statistics
import threading
import time
import uuid
from pathlib import Path

clock = time.monotonic  # tests set a fake one
HISTORY_FILE = "progress-history.json"
MAX_KEYS, MAX_SAMPLES = 120, 30
CHANGE_SHARE, CHANGE_SECONDS = 0.25, 15  # a new estimate is shown only past both
SILENT = 60  # seconds without any event before a run is shown as 응답 없음
KEEP_CHANGES = 8
KINDS = ("chat", "research", "pictures", "wiki")
# Cold start: a range for the whole run (chat by mode), or per unit (pictures, research sub-questions, sections).
COLD = {"chat": {"fast": (10, 45), "light": (10, 45), "normal": (20, 120), "detailed": (45, 300), "deep": (45, 300)},
        "research": {"unit": (90, 360), "base": (60, 240)},
        "pictures": {"unit": (8, 60), "base": (5, 20)},
        "wiki": {"unit": (30, 150), "base": (20, 90)}}
COLD_TURNS, COLD_TOOLS = 3, 3
REASONS = {
    "queued": "대기열에서 기다림",
    "tools": "도구 호출이 예상보다 많음 ({n}회)",
    "slow": "모델 응답이 느림",
    "queries": "자료가 많아 조회가 길어짐",
    "extra": "보조 작업 {n}개 추가",
    "continuing": "답이 길어 이어 쓰는 중",
    "backoff": "한도 초과로 잠시 대기 (약 {n}초)",
    "silent": "응답 없음",
    "faster": "예상보다 빨리 진행됨",
    "units": "남은 단계에 맞춰 다시 계산 ({n})",
}
COLD_LABEL = "처음이라 정확하지 않음"

CURRENT: contextvars.ContextVar = contextvars.ContextVar("askdb_progress", default=None)  # the run of this task
LOOP_TEXT = "같은 조회가 반복됩니다"
_lock = threading.RLock()
_runs: dict[str, "Run"] = {}
_path_override: Path | None = None  # tests


# --- history ------------------------------------------------------------------------------------

def history_path() -> Path:
    if _path_override is not None:
        return _path_override
    from . import backends

    return backends.settings_path().parent / HISTORY_FILE


def _read() -> dict:
    try:
        data = json.loads(history_path().read_text(encoding="utf-8"))
        return data["keys"] if isinstance(data.get("keys"), dict) else {}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {}


def _number(value, low: float = 0, high: float = 30 * 24 * 3600) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high else None


def record(key: str, sample: dict) -> None:
    """Add one finished run's numbers. Only these keys are kept, all numbers: content can never get in."""
    clean = {name: round(v, 1) for name in ("s", "wait", "units", "tools", "per")
             if (v := _number(sample.get(name))) is not None}
    if "s" not in clean:
        return
    clean["at"] = dt.date.today().isoformat()
    with _lock:
        keys = _read()
        keys[key] = [*keys.get(key, []), clean][-MAX_SAMPLES:]
        if len(keys) > MAX_KEYS:  # the least recently used go first
            for old in sorted(keys, key=lambda k: keys[k][-1].get("at", ""))[:len(keys) - MAX_KEYS]:
                keys.pop(old, None)
        path = history_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + f".{os.getpid()}.tmp")
            temp.write_text(json.dumps({"version": 1, "keys": keys}, ensure_ascii=False), encoding="utf-8", newline="\n")
            os.replace(temp, path)
        except OSError:
            pass  # an estimate is not worth an error


def key_of(kind: str, connection: str | None, model: str | None, mode: str | None = None) -> str:
    return "|".join([kind, str(connection or "-")[:60], str(model or "default")[:120], str(mode or "-")[:20]])


def estimate(kind: str, key: str, units: int | None = None, mode: str | None = None) -> dict:
    """{"mid", "low", "high", "n", "cold", "basis", "turns", "tools", "per"} in seconds."""
    samples = _read().get(key, [])
    totals = [s["s"] for s in samples if isinstance(s.get("s"), (int, float))]
    pers = [s["per"] for s in samples if isinstance(s.get("per"), (int, float))]
    turns = [s["units"] for s in samples if isinstance(s.get("units"), (int, float))]
    tools = [s["tools"] for s in samples if isinstance(s.get("tools"), (int, float))]
    out = {"n": len(totals), "cold": not totals,
           "turns": statistics.median(turns) if turns else COLD_TURNS,
           "tools": statistics.median(tools) if tools else COLD_TOOLS}
    unit_kind = kind != "chat" and units
    if unit_kind and pers:
        per = statistics.median(pers)
        spread = (min(pers), max(pers)) if len(pers) >= 3 else (per * 0.6, per * 1.6)
        mid, low, high = per * units, spread[0] * units, spread[1] * units
        out["per"] = per
    elif totals and not unit_kind:
        ranked = sorted(totals)
        mid = statistics.median(ranked)
        if len(ranked) >= 3:
            low, high = ranked[max(0, round(0.2 * (len(ranked) - 1)))], ranked[round(0.8 * (len(ranked) - 1))]
        else:
            low, high = mid * 0.6, mid * 1.6
    else:
        out["cold"] = True
        cold = COLD.get(kind, COLD["chat"])
        if kind == "chat":
            low, high = cold.get(mode or "normal", cold["normal"])
        else:
            (ul, uh), (bl, bh) = cold["unit"], cold["base"]
            n = max(int(units or 1), 1)
            low, high = bl + ul * n, bh + uh * n
            out["per"] = (ul + uh) / 2
        mid = (low * high) ** 0.5  # a range this wide is skewed: its geometric middle
    out.update(mid=round(mid, 1), low=round(min(low, mid), 1), high=round(max(high, mid), 1))
    out["basis"] = COLD_LABEL if out["cold"] else f"최근 {out['n']}건 기준"
    return out


# --- runs -----------------------------------------------------------------------------------------

class Run:
    def __init__(self, kind: str, key: str, label: str, units: int | None, mode: str | None, stop=None, skip=None):
        self.id = uuid.uuid4().hex[:10]
        self.kind, self.key, self.label, self.mode = kind, key, label[:60], mode
        self.t0 = self.last = clock()
        self.first = estimate(kind, key, units, mode)
        self.now = dict(self.first)
        self.changes: list[dict] = []
        self.units, self.done = units, 0
        self.turns = self.tools = self.continuations = self.extra = 0
        self.phase, self.queued_s, self.queued_at = "queued", 0.0, None
        self.tool_s = 0.0
        self.wait_until: float | None = None
        self.pending: str | None = None  # a reason given by `note`, used by the next change
        self.notes: list[str] = []
        self.ack: float = 0  # 계속 기다리기: silence is not shown again before this much of it
        self.looping: dict | None = None  # loopguard saw the same call again: {"tool", "n"} until 계속
        self.stop, self.skip = stop, skip

    # what happened
    def active(self, now: float) -> float:
        return max(now - self.t0 - self.queued_s - (now - self.queued_at if self.queued_at else 0), 0.0)

    def project(self, now: float) -> float:
        elapsed = now - self.t0
        first = self.first
        if self.phase == "queued":
            waited = now - self.queued_at if self.queued_at else 0
            return elapsed + max(first["mid"] - 0, 5) if waited else first["mid"]
        active = self.active(now)
        if self.units:  # a run of parts: what is left at the pace so far
            left = max(self.units - self.done, 0)
            per = active / self.done if self.done else first.get("per") or first["mid"] / max(self.units, 1)
            guess = elapsed + per * left if self.done else max(first["mid"] + self.queued_s, elapsed + per * left)
        else:  # an answer: the turns it usually takes, at the pace of its own turns
            usual = max(first["turns"], 1)
            per_turn = active / self.turns if self.turns else first["mid"] / usual
            left = max(usual - self.turns, 1) + self.continuations
            guess = elapsed + per_turn * left if self.turns else max(first["mid"] + self.queued_s, elapsed + per_turn)
        if self.wait_until is not None and self.wait_until > now:
            guess += self.wait_until - now
        return max(guess, elapsed + 3)

    def reason(self, now: float, new: float, old: float) -> str:
        if self.pending:
            return self.pending
        usual_per = self.first["mid"] / max(self.first["turns"], 1)
        if now - self.last >= SILENT:
            return REASONS["silent"]
        if self.wait_until is not None and self.wait_until > now:
            return REASONS["backoff"].format(n=round(self.wait_until - now))
        if self.queued_s + (now - self.queued_at if self.queued_at else 0) >= 15 and new > old:
            return REASONS["queued"]
        if self.continuations and new > old:
            return REASONS["continuing"]
        if self.extra and new > old:
            return REASONS["extra"].format(n=self.extra)
        if self.tools > max(self.first["tools"] * 1.25, self.first["tools"] + 1) and new > old:
            return REASONS["tools"].format(n=self.tools)
        active = self.active(now)
        if self.tool_s > 0.4 * active and new > old:
            return REASONS["queries"]
        if self.turns and active / self.turns > 1.5 * usual_per and new > old:
            return REASONS["slow"]
        if self.units and self.done:
            return REASONS["units"].format(n=f"{self.done}/{self.units}")
        return REASONS["faster"] if new < old else REASONS["slow"]

    def again(self, now: float) -> None:
        new = self.project(now)
        old = self.now["mid"]
        if abs(new - old) > CHANGE_SHARE * old and abs(new - old) > CHANGE_SECONDS:
            why = self.reason(now, new, old)
            self.pending = None
            self.changes = [*self.changes, {"at": round(now - self.t0), "from": round(old), "to": round(new),
                                            "reason": why}][-KEEP_CHANGES:]
            wide = 0.25 if not self.first["cold"] else 0.5
            self.now = {**self.now, "mid": round(new, 1), "low": round(max(new * (1 - wide), now - self.t0), 1),
                        "high": round(new * (1 + wide), 1)}

    def view(self, now: float) -> dict:
        elapsed = now - self.t0
        silent = now - self.last
        shown_silent = silent >= SILENT and silent >= self.ack
        return {"id": self.id, "kind": self.kind, "label": self.label, "elapsed": round(elapsed),
                "estimate": {k: self.now[k] for k in ("mid", "low", "high")}, "first": {k: self.first[k] for k in ("mid", "low", "high")},
                "cold": self.first["cold"], "basis": self.first["basis"], "phase": self.phase,
                "units": [self.done, self.units] if self.units else None, "turns": self.turns, "tools": self.tools,
                "changes": self.changes, "reason": self.changes[-1]["reason"] if self.changes else None,
                "silent": round(silent) if shown_silent else None,
                "silent_text": f"응답 없음 {int(silent // 60)}분째" if shown_silent and silent >= 60 else
                (f"응답 없음 {int(silent)}초째" if shown_silent else None),
                "loop_text": f"{LOOP_TEXT} ({self.looping['tool']}, {self.looping['n']}번)" if self.looping else None,
                "actions": [a for a, ok in (("stop", self.stop), ("skip", self.skip), ("wait", shown_silent),
                                            ("continue", self.looping)) if ok],
                "text": text(self, now)}


def clock_text(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def amount(seconds: float) -> str:
    """'약 1분 20초': rounded so that it never reads more precise than it is."""
    seconds = max(float(seconds), 1)
    if seconds < 60:
        return f"{int(round(seconds / 5) * 5) or 5}초"
    if seconds < 600:
        minutes, rest = divmod(int(round(seconds / 10) * 10), 60)
        return f"{minutes}분" + (f" {rest}초" if rest else "")
    if seconds < 3600:
        return f"{int(round(seconds / 60))}분"
    hours, minutes = divmod(int(round(seconds / 600) * 10), 60)
    return f"{hours}시간" + (f" {minutes}분" if minutes else "")


def text(run: Run, now: float) -> str:
    """'예상 약 1분 20초 · 경과 0:35'; a range when it is uncertain."""
    est = run.now
    uncertain = run.first["cold"] or run.first["n"] < 3 or est["high"] > 1.8 * max(est["low"], 1)
    told = f"약 {amount(est['low'])}–{amount(est['high'])}" if uncertain else f"약 {amount(est['mid'])}"
    tail = f" ({COLD_LABEL})" if run.first["cold"] and not run.changes else ""
    counts = ""  # the live count of model turns and tool calls (no limit on them by default)
    if run.kind == "chat" and (run.turns or run.tools):
        counts = f" · 모델 {run.turns}회 · 도구 {run.tools}회"
    elif run.kind == "research" and run.turns:
        counts = f" · 모델 호출 {run.turns}회"
    return f"예상 {told} · 경과 {clock_text(now - run.t0)}{counts}{tail}"


def start(kind: str, key: str, label: str = "", *, units: int | None = None, mode: str | None = None,
          stop=None, skip=None) -> str:
    """A run starts (queued until `event(phase=...)` says otherwise). `stop`/`skip`: what 중지 and 건너뛰기 do."""
    run = Run(kind, key, label, units, mode, stop, skip)
    run.queued_at = run.t0
    with _lock:
        _runs[run.id] = run
    return run.id


def _get(run_id: str | None) -> Run | None:
    return _runs.get(run_id) if run_id else None


def event(run_id: str | None, phase: str | None = None, *, turn: int | None = None, tools: int | None = None,
          done: int | None = None, units: int | None = None, tool_seconds: float | None = None) -> None:
    """What the run just did. Counts are totals so far (never deltas): a repeated event changes nothing."""
    with _lock:
        run = _get(run_id)
        if run is None:
            return
        now = clock()
        run.last = now
        if phase is not None and phase != run.phase:
            if run.phase == "queued" and run.queued_at is not None:
                run.queued_s += now - run.queued_at
                run.queued_at = None
            if phase == "queued":
                run.queued_at = now
            if phase == "continuing":
                run.continuations += 1
            run.phase = phase
        if turn:
            run.turns = max(run.turns, int(turn))
        if tools is not None:
            run.tools = max(run.tools, int(tools))
        if units is not None:
            run.units = int(units) or None
        if done is not None:
            run.done = max(run.done, int(done))
        if tool_seconds is not None:
            run.tool_s = float(tool_seconds)
        run.again(now)


def beat(run_id: str | None) -> None:
    """A sign of life with nothing else to say (an output line)."""
    with _lock:
        run = _get(run_id)
        if run is not None:
            run.last = clock()


def note(run_id: str | None, reason: str, detail=None) -> None:
    """Something other code knows that changes the time: `reason` is a key of REASONS ("extra" with the number
    of added jobs, "backoff" with seconds, "continuing", "silent") or a short Korean sentence of its own."""
    with _lock:
        run = _get(run_id)
        if run is None:
            return
        now = clock()
        if reason == "extra":
            run.extra += int(detail or 1)
            words = REASONS["extra"].format(n=run.extra)
        elif reason == "backoff":
            seconds = float(detail or 0)
            run.wait_until = now + seconds
            words = REASONS["backoff"].format(n=round(seconds))
        elif reason == "continuing":
            run.continuations += 1
            words = REASONS["continuing"]
        elif reason in REASONS:
            words = REASONS[reason].format(n=detail if detail is not None else "")
        else:
            words = " ".join(str(reason).split())[:60] + (f" ({detail})" if detail is not None else "")
        run.pending = words
        run.notes = [*run.notes, words][-KEEP_CHANGES:]
        run.last = now
        run.again(now)


def waiting(run_id: str | None, seconds: float) -> None:
    """A rate-limit pause seen again and again (polled): noted once per pause."""
    with _lock:
        run = _get(run_id)
        if run is None or seconds <= 0:
            return
        if run.wait_until is not None and abs(run.wait_until - (clock() + seconds)) < 5:
            return
    note(run_id, "backoff", seconds)


def loop(run_id: str | None, tool: str | None, n: int | None = None) -> None:
    """The run calls the same tool with the same result again and again (loopguard): shown with 계속 / 중지."""
    with _lock:
        run = _get(run_id)
        if run is None:
            return
        run.looping = {"tool": str(tool or "도구")[:40], "n": int(n or (run.looping or {}).get("n", 0) + 1)}
        run.last = clock()


def act(run_id: str, action: str) -> bool:
    """중지 / 건너뛰기 / 계속 기다리기 / 계속 (a repeat seen) from the status bar."""
    with _lock:
        run = _get(run_id)
        if run is None:
            return False
        if action == "continue":
            run.looping = None
            return True
        if action == "wait":
            run.ack = 2 * max(clock() - run.last, SILENT)  # asked again only after twice this silence
            return True
        fn = run.stop if action == "stop" else run.skip if action == "skip" else None
    if fn is None:
        return False
    fn()
    return True


def finish(run_id: str | None, ok: bool = True, keep: bool = True) -> dict | None:
    """The run ended. With `ok` (a whole answer) its numbers join the history. Returns 예상 vs 실제 for the 근거."""
    with _lock:
        run = _runs.pop(run_id, None) if run_id else None
        if run is None:
            return None
        now = clock()
        if run.phase == "queued" and run.queued_at is not None:
            run.queued_s += now - run.queued_at
        total = now - run.t0
    active = max(total - run.queued_s, 0)
    if ok and keep:
        record(run.key, {"s": active, "wait": run.queued_s, "tools": run.tools,
                         "units": run.turns if run.kind == "chat" else run.done,
                         **({"per": active / run.done} if run.kind != "chat" and run.done else {})})
    return {"expected": {k: run.first[k] for k in ("mid", "low", "high")}, "cold": run.first["cold"],
            "actual": round(total, 1), "changes": run.changes,
            "line": f"예상 {('약 ' + amount(run.first['low']) + '–' + amount(run.first['high'])) if run.first['cold'] or run.first['n'] < 3 else '약 ' + amount(run.first['mid'])}"
                    f" · 실제 {clock_text(total)}" + (f" · 예상 변경 {len(run.changes)}번" if run.changes else "")}


def snapshot() -> dict:
    with _lock:
        now = clock()
        runs = [run.view(now) for run in _runs.values()]
    return {"runs": sorted(runs, key=lambda r: -r["elapsed"])}


def clear() -> None:
    with _lock:
        _runs.clear()
