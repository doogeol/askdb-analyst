"""Where the time of one answer went: model turns, tool calls, start-up and the work after the answer.

A `Timeline` is made per question and set in `CURRENT` (a context variable, so the threads and tasks of that
question see it and no other question does). Code that knows a step adds it; `summary()` is what the stored
entry keeps (`entry["timing"]`) and `line()` the one line the 근거 panel shows."""
from __future__ import annotations

import contextlib
import contextvars
import threading
import time

CURRENT: contextvars.ContextVar = contextvars.ContextVar("askdb_timeline", default=None)
MAX_STEPS = 80  # what one entry keeps; the totals count every step
KINDS = ("start", "docs", "model", "tool", "post", "persist", "wait")


class ChatClock:
    """Exclusive wall time since enqueue, independent of the overlapping diagnostic spans.

    One lane per active answer or helper. During overlap a DB query takes precedence over
    waiting for a model, then everything else. Charge once at each transition, using
    millisecond boundaries so the displayed buckets add to the total even on long runs.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.start = clock()
        self._lock = threading.Lock()
        self._active = {}
        self._elapsed = {"model": 0, "db": 0, "other": 0}
        self._at = 0

    def _kind(self):
        return "db" if "db" in self._active.values() else "model" if self._active else "other"

    def _now(self, ago=0):
        return max(self._at, round((self.clock() - self.start - ago) * 1000))

    def phase(self, name, *, lane=None, ago=0):
        kind = {"model": "model", "continuing": "model", "query": "db", "db": "db"}.get(name)
        with self._lock:
            if self._active.get(lane) == kind:
                return
            at = self._now(ago)
            self._elapsed[self._kind()] += at - self._at
            self._at = at
            if kind:
                self._active[lane] = kind
            else:
                self._active.pop(lane, None)

    def summary(self, finished=False):
        with self._lock:
            now, kind = self._now(), self._kind()
            elapsed = self._elapsed.copy()
            elapsed[kind] += now - self._at
        return {**{k: ms / 1000 for k, ms in elapsed.items()}, "total": now / 1000,
                "current": None if finished else kind}

    @contextlib.contextmanager
    def worker(self):
        """A parallel helper shares the wall clock but keeps its own diagnostic steps."""
        timeline = Timeline(wall=self, lane=object())
        token = CURRENT.set(timeline)
        try:
            yield timeline.phase
        finally:
            timeline.phase("other")
            CURRENT.reset(token)


class Timeline:
    def __init__(self, wall=None, lane=None) -> None:
        self.wall, self.lane = wall, lane
        self.on_phase = None  # optional live phase callback for research, on the owning task's thread
        self.owner = threading.get_ident()
        self.t0 = time.monotonic()
        self.steps: list[dict] = []
        self.totals = {kind: 0 for kind in KINDS}
        self.counts = {"model": 0, "tool": 0}
        self._lock = threading.Lock()
        self.session: dict | None = None  # 대화 세션 유지: {"state", "reason", "turn", "saved"}
        self.listener = None  # (kind, name, ms, more) of every step, as it is added (perf.py's meter)

    def phase(self, name, turn=0, *, ago=0):
        if self.wall is not None:
            self.wall.phase(name, lane=self.lane, ago=ago)
        if self.on_phase is not None and threading.get_ident() == self.owner:
            with contextlib.suppress(Exception):
                self.on_phase("query" if name == "db" else name)

    def add(self, kind: str, name: str, ms: float, **more) -> None:
        ms = max(0, int(round(ms)))
        if self.listener is not None:
            try:
                self.listener(kind, str(name), ms, more)
            except Exception:  # a meter never breaks the answer
                pass
        with self._lock:
            self.totals[kind] = self.totals.get(kind, 0) + ms
            if kind in self.counts and name != "closing":  # the closing message is cut off, not waited for
                self.counts[kind] += 1
            if len(self.steps) < MAX_STEPS:
                self.steps.append({"kind": kind, "name": str(name)[:60], "ms": ms,
                                   **{k: v for k, v in more.items() if v is not None}})

    def model_turn(self, ms: float, tokens_in: int | None = None, tokens_out: int | None = None) -> None:
        tokens = {"in": tokens_in, "out": tokens_out} if tokens_in is not None or tokens_out is not None else None
        self.add("model", f"model_turn_{self.counts['model'] + 1}", ms, tokens=tokens)

    @contextlib.contextmanager
    def span(self, kind: str, name: str, **more):
        start = time.monotonic()
        try:
            yield
        finally:
            self.add(kind, name, (time.monotonic() - start) * 1000, **more)

    def summary(self) -> dict:
        total = int((time.monotonic() - self.t0) * 1000)
        with self._lock:
            totals, steps, counts = dict(self.totals), list(self.steps), dict(self.counts)
        post = totals["post"] + totals["persist"]
        out = {"total_ms": total, "model_ms": totals["model"], "tool_ms": totals["tool"], "post_ms": post,
               "start_ms": totals["start"] + totals["docs"], "wait_ms": totals["wait"],
               "model_turns": counts["model"], "tool_calls": counts["tool"], "steps": steps}
        if self.session:
            out["session"] = dict(self.session)
        out["phases"] = phases(out)
        out["line"] = line(out)
        return out


def seconds(ms: int) -> str:
    value = ms / 1000
    return f"{value:.1f}" if value < 10 else f"{round(value)}"


def line(summary: dict) -> str:
    """시간 내역: 모델 5회 · 도구 6회 · 총 41초 (모델 대기 33, 도구 5, 후처리 3)"""
    parts = [f"모델 대기 {seconds(summary['model_ms'])}", f"도구 {seconds(summary['tool_ms'])}"]
    if summary.get("start_ms"):
        parts.append(f"준비 {seconds(summary['start_ms'])}")
    parts.append(f"후처리 {seconds(summary['post_ms'])}")
    said = ""
    if session := summary.get("session"):
        from .keepsession import session_words

        words = session_words(**session)
        said = f" · {words}" if words else ""
    return (f"시간 내역: 모델 {summary['model_turns']}회 · 도구 {summary['tool_calls']}회 · "
            f"총 {seconds(summary['total_ms'])}초 ({', '.join(parts)}){said}")


def current() -> Timeline | None:
    return CURRENT.get()


def phase(name):
    if (timeline := current()) is not None:
        timeline.phase(name)


def trace(event):
    """MCP tool records may arrive in one poll. Use their wall timestamps to recover
    the duration inside that poll. Never charge the same event again in from_trace()."""
    if (timeline := current()) is None or (timeline.wall is None and timeline.on_phase is None):
        return
    if event.get("t") not in ("query", "tool_start", "took"):
        return
    try:
        ago = max(0, time.time() - float(event["w"]))
        duration = max(0, float(event.get("ms", 0)) / 1000)
        if not (ago < 1e10 and duration < 1e10):
            return
    except (KeyError, TypeError, ValueError, OverflowError):
        return
    if event["t"] == "query":
        timeline.phase("db", ago=ago)
    elif event["t"] == "tool_start":
        timeline.phase("other", ago=ago)
    else:
        tool = event.get("tool")
        if timeline.wall is not None:  # reconstruct the start if a short tool finished between polls
            timeline.phase("db" if tool == "run_sql" else "other", ago=ago)
        done = tool == "report" and not event.get("error")
        timeline.phase("other" if done else "model", ago=max(0, ago - duration))


def mark_session(state: str, reason: str | None = None, turn: int | None = None, saved: int | None = None) -> None:
    """What the question's run did with its kept session ("resume" or "start" with its reason)."""
    timeline = CURRENT.get()
    if timeline is not None:
        timeline.session = {"state": state, "reason": reason, "turn": turn, "saved": saved}


def add(kind: str, name: str, ms: float, **more) -> None:
    """Add a step to the question's timeline, if it has one."""
    timeline = CURRENT.get()
    if timeline is not None:
        timeline.add(kind, name, ms, **more)


@contextlib.contextmanager
def span(kind: str, name: str, **more):
    timeline = CURRENT.get()
    if timeline is None:
        yield
        return
    with timeline.span(kind, name, **more):
        yield


def from_trace(timeline: Timeline, events: list[dict], started: float, ended: float, turns: list[dict] | None = None,
               reported_at: float | None = None) -> None:
    """The model turns and tool calls of one CLI run, from its trace (`took` lines carry the wall time a call
    started and how long it took; `listed` when the program asked for the tools). `started`/`ended` are wall
    times of the process. A model turn is the time between the end of one call and the start of the next;
    the turn after the report (the program's closing message) is counted until the run was stopped.
    `turns`: token counts per model step as the program printed them, in order, when it does."""
    calls = sorted((e for e in events if e.get("t") == "took" and isinstance(e.get("w"), (int, float))),
                   key=lambda e: e["w"])
    listed = next((e["w"] for e in events if e.get("t") == "listed" and isinstance(e.get("w"), (int, float))), None)
    at = started
    if listed is not None and listed >= started:
        timeline.add("start", "mcp_ready", (listed - started) * 1000)
        at = listed
    tokens = list(turns or [])
    for call in calls:
        gap = max(0.0, call["w"] - at)
        used = tokens.pop(0) if tokens else {}
        timeline.model_turn(gap * 1000, used.get("in"), used.get("out"))
        timeline.add("tool", str(call.get("tool") or "tool"), call.get("ms") or 0,
                     **({"n": call["n"]} if (call.get("n") or 1) > 1 else {}),
                     **({"error": True} if call.get("error") else {}))
        at = call["w"] + (call.get("ms") or 0) / 1000
    if ended > at + 0.05:
        used = tokens.pop(0) if tokens else {}
        if calls and calls[-1].get("tool") == "report":
            timeline.add("model", "closing", (ended - at) * 1000)  # not a turn askdb needed
        else:
            timeline.model_turn((ended - at) * 1000, used.get("in"), used.get("out"))


def phases(summary: dict) -> dict[str, int]:
    """Non-overlapping wall time. First model turn is a proxy up to the first tool, never an extra turn."""
    steps = summary.get("steps") or []

    def elapsed(kind, contains=""):
        return sum(step.get("ms", 0) for step in steps
                   if step.get("kind") == kind and contains in step.get("name", ""))

    setup, post = summary.get("start_ms", 0), summary.get("post_ms", 0)
    find = min(setup, elapsed("docs"))
    save = min(post, elapsed("persist"))
    lang = min(post - save, elapsed("hook", "koguard"))
    model = max(0, summary.get("model_ms", 0) - elapsed("model", "closing"))
    first = min(model, next((step["ms"] for step in steps if step.get("kind") == "model"
                             and step.get("name") != "closing"), 0)) if summary.get("tool_calls") else 0
    chosen = {"queue": summary.get("wait_ms", 0), "find": find, "connect": setup - find, "first": first,
              "model": model - first, "tool": summary.get("tool_ms", 0), "lang": lang,
              "cite": post - save - lang, "save": save}
    # Nested or parallel work can exceed elapsed time. Scale it down instead of counting it twice.
    scale = min(1, summary.get("total_ms", 0) / max(1, sum(chosen.values())))
    return {k: max(0, int(v * scale)) for k, v in chosen.items()}
