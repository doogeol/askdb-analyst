"""병렬 일꾼 (sub-workers): askdb's own way of splitting heavy work. Nothing here gives a model a tool.

A planner (the caller) splits a task into independent work items; a `Crew` runs them, a few at a time, each in
its own task with its own scope and context (a worker shares no mutable state with another: what it needs is in
its item, what it makes is its result). The results are merged by the caller's reducer in the ORDER OF THE PLAN,
never in the order they finished, so the same results always make the same merge.

Bounds, all at once:
- `workers`: items running at the same time in this crew (설정 › 에이전트 '병렬 일꾼 수', or a window's cap).
- the server's run queue (`runq.RunQueue`): every model call of a worker takes a ticket there at BACKGROUND
  priority, so the global '동시에 실행할 수' and each connection's limit hold, and a person's question goes first.
- `Budget`: one ceiling of model calls shared by every worker of the task. The call that would pass it raises
  `BudgetReached`; the items not started stay not started (partial results are kept).
- depth one level: a worker never makes a crew (`NestedCrew`). Follow-ups are bounded by the caller (one more
  investigation round at most, see `staged`).

One item failing is recorded on it and the others go on. A stop (`Crew.stop`, or the caller's task being
cancelled) cancels every worker and waits for them, so no task (and no model program a task started) is left.
Resume after a restart is the caller's: it passes the results it kept (`done=`) and only the rest run;
`Progress` is a small file for callers with nothing of their own.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import math
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

BACKGROUND = 1  # run-queue priority of a worker's call; a person's question is 0 and goes first
SETTINGS_FILE = "subwork.json"
WORKERS_RANGE = (1, 8)
CALLS_RANGE = (10, 1000)
DEPTHS = ("normal", "deep")
DEPTH_WORDS = {"normal": "보통", "deep": "깊게"}
WINDOW_RANGE = (1, 3)  # helpers of one chat or note window at once (a hard cap)
DEFAULTS = {"workers": 4, "depth": "normal", "max_calls": 80, "window_helpers": 3}
ROLE_WORDS = {"plan": "계획", "investigate": "조사", "write": "작성", "review": "점검", "merge": "합치기"}
STATE_WORDS = {"waiting": "대기", "running": "진행 중", "done": "끝", "failed": "실패", "stopped": "중지",
               "skipped": "하지 않음"}
LIMIT = "모델 호출 한도에 닿아 남은 일을 하지 않았습니다. 끝난 결과는 남겨 두었습니다."
NESTED = "일꾼은 다른 일꾼을 만들지 않습니다(한 단계만)."
COST_NOTE = "여러 번을 동시에 부르므로 사용량이 늘고, 조직의 요청 한도(게이트웨이)에 더 빨리 닿을 수 있습니다."
ERROR_MOST = 300


class BudgetReached(Exception):
    """The shared ceiling of model calls is used up."""


class NestedCrew(RuntimeError):
    """A worker tried to make a crew of its own."""


_INSIDE: contextvars.ContextVar["Status | None"] = contextvars.ContextVar("askdb_subwork_worker", default=None)


# --- settings (설정 › 에이전트) ---------------------------------------------------------------------

def settings_path() -> Path:
    from . import backends

    return backends.settings_path().parent / SETTINGS_FILE


def _checked(given) -> dict:
    out = dict(DEFAULTS)
    if isinstance(given, dict):
        if type(given.get("workers")) is int and WORKERS_RANGE[0] <= given["workers"] <= WORKERS_RANGE[1]:
            out["workers"] = given["workers"]
        if given.get("depth") in DEPTHS:
            out["depth"] = given["depth"]
        if type(given.get("window_helpers")) is int and WINDOW_RANGE[0] <= given["window_helpers"] <= WINDOW_RANGE[1]:
            out["window_helpers"] = given["window_helpers"]
        if type(given.get("max_calls")) is int and CALLS_RANGE[0] <= given["max_calls"] <= CALLS_RANGE[1]:
            out["max_calls"] = given["max_calls"]
    return out


def load_settings() -> dict:
    try:
        given = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        given = {}
    return _checked(given)


def save_settings(changes) -> dict:
    """Checked, merged and written; ValueError (Korean) for a value that is not allowed."""
    if not isinstance(changes, dict):
        raise ValueError("설정의 형식이 잘못되었습니다.")
    out = load_settings()
    for key, value in changes.items():
        if key == "workers":
            low, high = WORKERS_RANGE
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"병렬 일꾼 수는 {low}~{high} 사이의 정수여야 합니다.")
        elif key == "window_helpers":
            low, high = WINDOW_RANGE
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"창 하나의 보조 일꾼 수는 {low}~{high} 사이의 정수여야 합니다.")
        elif key == "max_calls":
            low, high = CALLS_RANGE
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"모델 호출 한도는 {low}~{high} 사이의 정수여야 합니다.")
        elif key == "depth":
            if value not in DEPTHS:
                raise ValueError("깊이는 보통(normal) 또는 깊게(deep)입니다.")
        else:
            raise ValueError(f"{key}: 알 수 없는 설정입니다.")
        out[key] = value
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return out


def settings_view() -> dict:
    s = load_settings()
    return {**s, "depth_word": DEPTH_WORDS[s["depth"]], "workers_range": list(WORKERS_RANGE),
            "calls_range": list(CALLS_RANGE), "window_range": list(WINDOW_RANGE), "note": COST_NOTE}


def window_most(settings: dict | None = None) -> int:
    """Helpers of one chat or note window at once: the setting, never above WINDOW_RANGE[1]."""
    return max(1, min((settings or load_settings())["window_helpers"], WINDOW_RANGE[1]))


# --- sessions: a seam for the keep-session work of another branch --------------------------------

_session_hook: Callable[[str, str], Any] | None = None


def session_for(unit_id: str, role: str):
    """The model session a window's main run (`role` "main") or one of its helpers ("helper:<key>") goes on
    with; None: a fresh run, as today. The keep-session branch sets the hook; nothing here keeps sessions."""
    return _session_hook(unit_id, role) if _session_hook is not None else None


def set_session_hook(hook: Callable[[str, str], Any] | None) -> None:
    global _session_hook
    _session_hook = hook


# --- the hard cap of one window ------------------------------------------------------------------

class Windows:
    """At most `most` helpers of one window (a chat or a note) at once, over every crew of that window."""

    def __init__(self):
        self.held: dict[str, int] = {}
        self.waiters: dict[str, list[asyncio.Future]] = {}

    def count(self, unit: str) -> int:
        return self.held.get(unit, 0)

    @contextlib.asynccontextmanager
    async def place(self, unit: str, most: int):
        most = max(1, int(most))
        while self.held.get(unit, 0) >= most:
            future = asyncio.get_running_loop().create_future()
            self.waiters.setdefault(unit, []).append(future)
            try:
                await future
            finally:
                with contextlib.suppress(ValueError):
                    self.waiters.get(unit, []).remove(future)
        self.held[unit] = self.held.get(unit, 0) + 1
        try:
            yield
        finally:
            left = self.held.get(unit, 1) - 1
            if left > 0:
                self.held[unit] = left
            else:
                self.held.pop(unit, None)
            for future in self.waiters.get(unit, []):
                if not future.done():
                    future.set_result(None)
                    break
            if not self.waiters.get(unit):
                self.waiters.pop(unit, None)


WINDOWS = Windows()


def workers(settings: dict | None = None, ceiling: int | None = None) -> int:
    """Workers at once: the setting, never above `ceiling` (the server's runs at once) when given."""
    n = (settings or load_settings())["workers"]
    return max(1, min(n, ceiling)) if ceiling else max(1, n)


def deep(settings: dict | None = None) -> bool:
    return (settings or load_settings())["depth"] == "deep"


# --- budget and estimate -------------------------------------------------------------------------

class Budget:
    """One ceiling of model calls for a whole task, shared by every worker of it. `take` is synchronous (no await
    between the check and the count), so workers on the event loop never pass it together."""

    def __init__(self, most: int, used: int = 0, on_use: Callable[[int], None] | None = None):
        self.most, self.used, self.on_use = max(0, int(most)), max(0, int(used)), on_use

    @property
    def left(self) -> int:
        return max(0, self.most - self.used)

    def take(self, n: int = 1) -> None:
        if self.used + n > self.most:
            raise BudgetReached(LIMIT)
        self.used += n
        if self.on_use:
            self.on_use(self.used)


def estimate(items: int, per_item: float, workers_: int, fixed: int = 0, minutes_per_call: float = 1.0) -> dict:
    """What the person sees before it starts: calls, workers and a rough time."""
    items, workers_ = max(0, int(items)), max(1, int(workers_))
    calls = int(math.ceil(fixed + items * per_item))
    waves = math.ceil(items / workers_) if items else 0
    minutes = max(1, math.ceil((fixed + waves * per_item) * minutes_per_call)) if calls else 0
    return {"items": items, "workers": min(workers_, items) if items else 0, "calls": calls, "minutes": minutes,
            "text": f"할 일 {items}개 · 일꾼 {min(workers_, items) if items else 0}명 · 모델 호출 약 {calls}회 · "
                    f"약 {minutes}분. {COST_NOTE}"}


# --- the crew --------------------------------------------------------------------------------------

@dataclass
class Item:
    key: str  # stable: the plan's id of the item (resume and the merge go by it)
    label: str = ""
    data: Any = None


@dataclass
class Status:
    key: str
    label: str
    role: str = ""
    state: str = "waiting"
    error: str | None = None
    calls: int = 0

    def view(self) -> dict:
        return {"key": self.key, "label": self.label, "role": self.role, "role_word": ROLE_WORDS.get(self.role, ""),
                "state": self.state, "state_word": STATE_WORDS[self.state], "error": self.error, "calls": self.calls}


@dataclass
class Outcome:
    results: list = field(default_factory=list)  # [(key, result)] of the items that finished, in plan order
    failed: dict = field(default_factory=dict)  # key -> reason
    skipped: list = field(default_factory=list)  # keys not done because of the budget or a stop
    limit: bool = False
    stopped: bool = False

    def values(self) -> list:
        return [value for _, value in self.results]

    def merged(self, reducer: Callable[[list], Any]):
        """The reducer over the results in plan order: the same results always make the same merge."""
        return reducer(self.values())


def short(exc) -> str:
    text = " ".join(str(exc or type(exc).__name__).split())
    return text[:ERROR_MOST] or type(exc).__name__


def inside() -> bool:
    """True inside a worker of a crew."""
    return _INSIDE.get() is not None


class Crew:
    """Runs work items in parallel, `workers` at a time. `work(item, crew)` does one item; its model calls go
    through `crew.call` (budget, then the slot, then the call). `slot(role)` is an async context manager each call
    holds (the run-queue ticket); None when the caller's own call already takes one. `on_change()` is told of
    every change of a worker's status (the screen polls `view`)."""

    def __init__(self, *, workers: "int | Callable[[], int]", budget: Budget | None = None,
                 slot: Callable[[str], Any] | None = None, on_change: Callable[[], None] | None = None,
                 window: str | None = None, window_cap: int | None = None):
        """`window`: the chat or note this crew works for; its helpers count against `window_cap` (default the
        setting, at most 3) together with every other crew of the same window."""
        if inside():
            raise NestedCrew(NESTED)
        # A number, or a function read at each start: a running crew follows a changed setting ('지금부터 N개씩').
        self._workers = workers
        self.budget, self.slot, self.on_change = budget, slot, on_change
        self.statuses: list[Status] = []
        self.tasks: list[asyncio.Task] = []
        self.stopping = False
        self.limit_hit = False
        self.window = window
        self.window_cap = window_cap

    @property
    def workers(self) -> int:
        try:
            return max(1, int(self._workers() if callable(self._workers) else self._workers))
        except Exception:  # a setting that cannot be read: one at a time rather than none
            return 1

    # -- inside a worker

    def role(self, role: str) -> None:
        """The current worker's role, as the screen says it (조사 / 작성 / 점검)."""
        status = _INSIDE.get()
        if status is not None and status.role != role:
            status.role = role
            self._changed()

    @contextlib.asynccontextmanager
    async def paused(self):
        """Leave a crew place for fresh work while waiting. The outer place handles cancellation."""
        status = _INSIDE.get()
        if status is None:
            raise RuntimeError("Only an active worker can pause")
        self._places.release(status.key)
        status.state = "waiting"
        self._changed()
        yield
        await self.resume()

    async def resume(self):
        """A multi-stage item can continue after a cancelled pause, e.g. a skipped section check."""
        status = _INSIDE.get()
        if status is not None and status.state == "waiting":
            await self._places.acquire(status.key)
            status.state = "running"
            self._changed()
            if self.limit_hit:
                raise BudgetReached(LIMIT)

    async def call(self, role: str, fn: Callable[..., Awaitable], *args, **kwargs):
        """One model call of the current worker."""
        if self.stopping:
            raise asyncio.CancelledError()
        if self.limit_hit:
            raise BudgetReached(LIMIT)
        if self.budget is not None:
            try:
                self.budget.take()
            except BudgetReached:
                self.limit_hit = True
                raise
        status = _INSIDE.get()
        if status is not None:
            status.role, status.calls = role, status.calls + 1
        self._changed()
        holder = self.slot(role) if self.slot is not None else contextlib.nullcontext()
        # the model session of this helper (`session_for`): never the main run's kept session
        session = session_for(self.window or "", f"helper:{status.key if status is not None else role}")
        async with _as_async(holder):
            with session if session is not None else contextlib.nullcontext():
                return await fn(*args, **kwargs)

    # -- the run

    async def run(self, items: list[Item], work: Callable[[Item, "Crew"], Awaitable],
                  *, done: dict | None = None, on_result: Callable[[str, Any], None] | None = None) -> Outcome:
        """Every item not in `done` is worked on; returns the `Outcome` (results in the order of `items`)."""
        if inside():
            raise NestedCrew(NESTED)
        keys = [item.key for item in items]
        if len(set(keys)) != len(keys):
            raise ValueError("work items need distinct keys")
        results: dict[str, Any] = dict(done or {})
        failed: dict[str, str] = {}
        self.statuses = [Status(item.key, item.label, state="done" if item.key in results else "waiting")
                         for item in items]
        by_key = {s.key: s for s in self.statuses}
        self._places = _Places(lambda: self.workers)

        async def one(item: Item) -> None:
            status = by_key[item.key]
            async with self._places.place(item.key), self._window_place():
                if self.stopping or self.limit_hit:
                    status.state = "skipped"
                    self._changed()
                    return
                token = _INSIDE.set(status)
                status.state = "running"
                self._changed()
                try:
                    value = await work(item, self)
                except BudgetReached as exc:
                    self.limit_hit = True
                    status.state, status.error = "skipped", short(exc) if str(exc) else LIMIT
                except asyncio.CancelledError:
                    status.state = "stopped"
                    raise
                except Exception as exc:  # one item's failure is its own; the others go on
                    status.state, status.error = "failed", short(exc)
                    failed[item.key] = status.error
                except BaseException:  # SystemExit, KeyboardInterrupt: the program ends, so does every worker
                    status.state = "stopped"
                    self.stopping = True  # nothing starts any more; what is about to finish may (as a TaskGroup)
                    asyncio.get_running_loop().call_soon(self.stop)
                    raise
                else:
                    results[item.key] = value
                    status.state = "done"
                    if on_result is not None:
                        on_result(item.key, value)
                finally:
                    _INSIDE.reset(token)
                    self._changed()

        self.tasks = [asyncio.create_task(one(item)) for item in items if item.key not in results]
        try:
            if self.tasks:
                outcomes = await asyncio.gather(*self.tasks, return_exceptions=True)
                for found in outcomes:  # SystemExit, KeyboardInterrupt: not one item's failure
                    if isinstance(found, BaseException) and not isinstance(found, (Exception, asyncio.CancelledError)):
                        raise found
        except asyncio.CancelledError:
            await self._cancel_all()
            raise
        finally:
            self.tasks = []
        for status in self.statuses:
            if status.state == "waiting":
                status.state = "skipped"
        stopped = self.stopping or any(s.state == "stopped" for s in self.statuses)
        return Outcome(results=[(k, results[k]) for k in keys if k in results], failed=failed,
                       skipped=[s.key for s in self.statuses if s.state in ("skipped", "stopped")],
                       limit=self.limit_hit, stopped=stopped)

    def _window_place(self):
        if self.window is None:
            return contextlib.nullcontext()
        most = self.window_cap if self.window_cap is not None else window_most()
        return WINDOWS.place(self.window, min(max(1, most), WINDOW_RANGE[1]))

    async def _cancel_all(self) -> None:
        self.stopping = True
        for task in self.tasks:
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        for status in self.statuses:
            if status.state in ("waiting", "running"):
                status.state = "stopped"
        self._changed()

    def stop(self) -> None:
        """중지: no item starts any more and the running ones are cancelled."""
        self.stopping = True
        for task in self.tasks:
            task.cancel()

    # -- what the screen is told

    def _changed(self) -> None:
        if self.on_change is not None:
            with contextlib.suppress(Exception):
                self.on_change()

    def view(self) -> dict:
        running = [s for s in self.statuses if s.state == "running"]
        done = sum(1 for s in self.statuses if s.state == "done")
        failed = sum(1 for s in self.statuses if s.state == "failed")
        total = len(self.statuses)
        roles = [ROLE_WORDS.get(s.role, "") for s in running if s.role]
        doing = max(set(roles), key=roles.count) if roles else ("" if running else "")
        line = f"일꾼 {len(running)}/{self.workers}" + (f" · {doing} 중" if doing else "") + f" · 끝 {done}/{total}"
        if failed:
            line += f" · 실패 {failed}"
        if self.limit_hit:
            line += " · 한도 도달"
        return {"workers": self.workers, "running": len(running), "done": done, "failed": failed, "total": total,
                "limit": self.limit_hit, "calls": self.budget.used if self.budget else sum(s.calls for s in self.statuses),
                "line": line, "items": [s.view() for s in self.statuses]}


class _Places:
    """At most `most()` holders at once, `most` read at every start and at least once a second while someone
    waits, so that a raised setting lets more start at the next tick and a lowered one lets none start until
    enough have ended (a running item is never stopped for it)."""

    TICK = 1.0

    def __init__(self, most: Callable[[], int]):
        self.most, self.held = most, set()
        self.changed = asyncio.Event()

    async def acquire(self, key: str):
        while len(self.held) >= max(1, self.most()):
            self.changed.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), self.TICK)
        self.held.add(key)

    def release(self, key: str):
        self.held.discard(key)
        self.changed.set()

    @contextlib.asynccontextmanager
    async def place(self, key: str):
        await self.acquire(key)
        try:
            yield
        finally:
            self.release(key)


@contextlib.asynccontextmanager
async def _as_async(holder):
    if hasattr(holder, "__aenter__"):
        async with holder as value:
            yield value
    else:
        with holder as value:
            yield value


# --- roles for a heavy item: 조사 → 작성 → 점검 ------------------------------------------------------

@dataclass
class Review:
    """What a reviewer said: `problems` (citations that do not hold, contradictions, gaps) for the writer, and
    `more`: what to look for in ONE more investigation round (empty: none)."""
    problems: list = field(default_factory=list)
    more: list = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.problems and not self.more


async def staged(crew: Crew, item: Item, *, investigate, write, review=None):
    """One heavy item: `investigate(item, asks, evidence)` -> evidence (asks None the first time), `write(item,
    evidence, problems)` -> draft, `review(item, draft, evidence)` -> `Review`. The reviewer may ask for ONE more
    investigation round; the draft is written once more and not reviewed again (bounded). Returns
    (draft, evidence, review or None)."""
    crew.role("investigate")
    evidence = await investigate(item, None, None)
    crew.role("write")
    draft = await write(item, evidence, None)
    if review is None:
        return draft, evidence, None
    crew.role("review")
    verdict = await review(item, draft, evidence)
    if verdict.clean:
        return draft, evidence, verdict
    if verdict.more:
        crew.role("investigate")
        evidence = await investigate(item, list(verdict.more), evidence)
    crew.role("write")
    draft = await write(item, evidence, list(verdict.problems))
    return draft, evidence, verdict


def parse_review(reply: str, most: int = 3) -> Review:
    """A reviewer's JSON reply {"problems": [...], "more": [...]} as a `Review`; anything else is a clean one."""
    text = str(reply or "")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return Review()
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return Review()
    if not isinstance(data, dict):
        return Review()

    def lines(value) -> list:
        if not isinstance(value, list):
            return []
        return [" ".join(str(x).split())[:300] for x in value if isinstance(x, str) and x.strip()]

    return Review(problems=lines(data.get("problems"))[:10], more=lines(data.get("more"))[:most])


# --- resume for callers with nothing of their own -------------------------------------------------

class Progress:
    """The results of finished items in one JSON file, written whole after each (a crash loses at most the
    item that was running). `done()` is what `Crew.run(done=...)` takes after a restart."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def done(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def keep(self, key: str, value) -> None:
        data = self.done()
        data[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")
        os.replace(tmp, self.path)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
