"""성능: where the time of a run went, while it runs and after: durations and counts only, never content.

One `Meter` per run (a 딥리서치, a chat answer, a note job). Code that knows a step tells it, either as a span
that starts and ends (`begin` ... `end`, so the meter knows what is in flight NOW) or as a finished step (`add`,
e.g. the steps of a CLI run read from its trace after it ended). `summary()` is the small JSON the screen draws
(perfline.js) and the run keeps: per category the count, total, average, p95, max and what the slowest step was
(a host, a tool name, a token count: never a page's or a prompt's text), the share of each category, what is in
flight now, how busy the parallel places were, tokens, the slowest steps, and diagnosis lines in plain Korean.

Two times are kept apart on purpose: `wall_ms`, the time the run took, and `busy_ms`, the SUM of the steps'
times, which is larger when steps ran in parallel (eight sub-questions asking a model at once count eight
times). Shares are of the sum (plus the idle time), so they add up to 100 and nothing is counted twice: a step
belongs to exactly one category. Idle ('사이 공백') is wall time with nothing in flight and no app work.
"""
from __future__ import annotations

import math
import threading
import time
from urllib.parse import urlsplit

CATS = ("model", "db", "rag", "web_search", "web_read", "render", "queue", "app", "idle")
LABELS = {"model": "모델(LLM)", "db": "DB 조회(SQL)", "rag": "위키/의미 검색", "web_search": "웹 검색",
          "web_read": "웹 읽기", "render": "브라우저 그리기", "queue": "대기열/한도 대기", "app": "앱 내부 처리",
          "idle": "사이 공백"}
SHORT = {"model": "모델", "db": "DB", "rag": "검색", "web_search": "웹 검색", "web_read": "웹", "render": "그리기",
         "queue": "대기", "app": "앱", "idle": "공백"}
DOING = {"model": "모델 응답 기다리는 중", "db": "DB 조회 중", "rag": "위키 검색 중", "web_search": "웹 검색 중",
         "web_read": "웹 페이지 읽는 중", "render": "브라우저로 페이지 그리는 중", "queue": "대기열 자리 기다림",
         "app": "앱 안에서 정리하는 중", "idle": "다음 단계를 기다리는 중"}
NOW_ORDER = ("render", "web_read", "db", "web_search", "rag", "model", "queue", "app")
WEB_READ_TOOLS = {"read_web", "read_many"}
WEB_SEARCH_TOOLS = {"site_search", "find_pages", "sitemap"}
DB_TOOLS = {"run_sql"}
# A closed set only. External tool names can contain user-defined names and addresses.
APP_STEPS = ("mcp_ready", "cli_start", "report_check", "report", "hooks", "persist", "external", "other")
KEEP = 400  # durations kept per category for the p95 (a sample: enough for a percentile)
TOP = 5
NOTE = "합계는 단계마다 걸린 시간의 합입니다. 여러 일을 동시에 하므로 실제로 걸린 시간보다 클 수 있습니다."
SETTINGS = {"research": "딥리서치 설정 › 동시에 조사할 수", "chat": "설정 › 대화 › 동시에 실행할 수",
            "connection": "설정 › 연결 › 동시에 처리할 수", "model": "설정 › 연결 › 모델"}


def _tool(name: str) -> str:
    for prefix in ("mcp__askdb__", "mcp__askdb.", "askdb_"):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def category_of(kind: str, name: str = "") -> str:
    """The category of a timing step or of a meter's own kind."""
    if kind in CATS:
        return kind
    if kind == "tool":
        name = _tool(name)
        if name in DB_TOOLS:
            return "db"
        if name in WEB_READ_TOOLS:
            return "web_read"
        if name in WEB_SEARCH_TOOLS:
            return "web_search"
    if kind == "docs":
        return "rag"
    if kind == "wait":
        return "queue"
    return "app"


def host_of(url: str) -> str:
    try:
        return (urlsplit(str(url)).hostname or "")[:80]
    except ValueError:
        return ""


def seconds_text(ms: float) -> str:
    s = max(0.0, ms / 1000)
    if s < 10:
        return f"{s:.1f}초"
    if s < 60:
        return f"{round(s)}초"
    m, rest = divmod(round(s), 60)
    return f"{m}분 {rest}초" if rest else f"{m}분"


def tokens_text(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 10_000 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class _Span:
    __slots__ = ("cat", "label", "sub", "start", "more")

    def __init__(self, cat, label, sub, start, more):
        self.cat, self.label, self.sub, self.start, self.more = cat, label, sub, start, more


class Meter:
    """Thread-safe. `clock` is injectable (tests use a fake one)."""

    def __init__(self, clock=time.monotonic, slots: int = 1, kind: str = "research"):
        self.clock = clock
        self.kind = kind  # "research" (parallel sub-questions) or "chat" (one answer): what the diagnosis may suggest
        self.subs_seen = False
        self.t0 = clock()
        self.ended: float | None = None
        self.slots = max(1, int(slots))
        self.lock = threading.Lock()
        self.total = {c: 0.0 for c in CATS}
        self.count = {c: 0 for c in CATS}
        self.app_steps = {key: [0, 0.0] for key in APP_STEPS}
        self.durations: dict[str, list[float]] = {c: [] for c in CATS}
        self.slowest: dict[str, tuple[float, str]] = {}
        self.top: list[tuple[float, str, str]] = []  # (ms, cat, why)
        self.subs: dict[str, dict] = {}  # sub -> {"label", "split": {cat: ms}}
        self.open: dict[int, _Span] = {}
        self._next = 0
        self.tokens = [0, 0]
        self.out_ms = 0.0  # model time of the calls whose output tokens are known (tokens/s)
        self.ttft: list[float] = []
        # idle: time with nothing in flight (open spans) since the last change
        self.active = 0
        self.quiet_since: float | None = self.t0
        self.busy_slots_ms = 0.0  # sum over time of sub slots busy (utilisation)
        self.sub_open = 0
        self.sub_since = self.t0

    # -- telling it

    def begin(self, cat: str, label: str = "", sub: str | None = None, **more) -> int:
        now = self.clock()
        with self.lock:
            self._next += 1
            token = self._next
            self.open[token] = _Span(cat, label, sub, now, more)
            self._activity(now, +1)
        return token

    def hold(self, doing: str = "model", sub: str | None = None, **more) -> int:
        """A run that is in flight but whose steps are told separately (a sub-question's model turns and tools come
        from its timeline): it keeps the time from counting as idle and says what it is doing (`doing`), and
        records nothing itself when it ends."""
        return self.begin(doing, "", sub, _hold=True, **more)

    def doing(self, token: int, cat: str, **more) -> None:
        """What a held run is doing now (the last sign of it), for the '지금:' line."""
        now = self.clock()
        with self.lock:
            span = self.open.get(token)
            if span is not None:
                span.cat, span.start = cat, now
                span.more.update(more)

    def end(self, token: int, **more) -> float:
        now = self.clock()
        with self.lock:
            span = self.open.pop(token, None)
            if span is None:
                return 0.0
            self._activity(now, -1)
            ms = (now - span.start) * 1000
            if not span.more.get("_hold"):
                self._record(span.cat, ms, span.label, span.sub, {**span.more, **more})
        return ms

    def move(self, source: str, target: str, ms: float, label: str = "", sub: str | None = None, **more) -> None:
        """Part of a recorded step that belongs to another category (the drawing inside a page read): taken from
        `source` (never below 0) and recorded under `target`, so it is not counted twice."""
        with self.lock:
            ms = max(0.0, min(float(ms), self.total[source]))
            self.total[source] -= ms
            if sub and sub in self.subs:
                split = self.subs[sub]["split"]
                split[source] = max(0.0, split.get(source, 0.0) - ms)
            self._record(target, ms, label, sub, more)

    def add(self, cat: str, ms: float, label: str = "", sub: str | None = None, **more) -> None:
        """A finished step whose time is known (it is not 'in flight'; idle time is not changed by it)."""
        with self.lock:
            self._record(cat, max(0.0, float(ms)), label, sub, more)

    def sub_label(self, sub: str, label: str) -> None:
        with self.lock:
            self.subs.setdefault(sub, {"label": "", "split": {}})["label"] = str(label)[:60]

    def sub_started(self) -> None:
        now = self.clock()
        with self.lock:
            self._slots(now)
            self.sub_open += 1
            self.subs_seen = True

    def sub_ended(self) -> None:
        now = self.clock()
        with self.lock:
            self._slots(now)
            self.sub_open = max(0, self.sub_open - 1)

    def finish(self) -> None:
        now = self.clock()
        with self.lock:
            if self.active == 0 and self.quiet_since is not None:
                self._idle(now)
            self._slots(now)
            self.ended = now

    # -- inside

    def _slots(self, now: float) -> None:
        self.busy_slots_ms += min(self.sub_open, self.slots) * (now - self.sub_since) * 1000
        self.sub_since = now

    def _idle(self, now: float) -> None:
        gap = (now - self.quiet_since) * 1000
        if gap > 0:
            self.total["idle"] += gap
            self.durations["idle"].append(gap)
            self.count["idle"] += 1
            del self.durations["idle"][:-KEEP]
        self.quiet_since = None

    def _activity(self, now: float, step: int) -> None:
        if self.active == 0 and step > 0 and self.quiet_since is not None:
            self._idle(now)
        self.active = max(0, self.active + step)
        if self.active == 0:
            self.quiet_since = now

    def _record(self, cat: str, ms: float, label: str, sub: str | None, more: dict) -> None:
        if cat not in CATS:
            cat = "app"
        if cat == "app":
            bucket = self.app_steps[label if label in APP_STEPS else "other"]
            bucket[0] += 1
            bucket[1] += ms
        self.total[cat] += ms
        self.count[cat] += 1
        kept = self.durations[cat]
        kept.append(ms)
        if len(kept) > KEEP:
            del kept[:len(kept) - KEEP]
        why = self._why(cat, ms, label, more)
        if ms > self.slowest.get(cat, (-1, ""))[0]:
            self.slowest[cat] = (ms, why)
        if cat not in ("idle", "app"):
            self.top.append((ms, cat, why))
            self.top.sort(key=lambda t: -t[0])
            del self.top[TOP:]
        if cat == "model":
            tin, tout = more.get("tokens_in"), more.get("tokens_out")
            if isinstance(tin, int):
                self.tokens[0] += tin
            if isinstance(tout, int) and tout > 0:
                self.tokens[1] += tout
                self.out_ms += ms
            if isinstance(more.get("ttft_ms"), (int, float)):
                self.ttft.append(float(more["ttft_ms"]))
        if sub:
            split = self.subs.setdefault(sub, {"label": "", "split": {}})["split"]
            split[cat] = split.get(cat, 0.0) + ms

    @staticmethod
    def _why(cat: str, ms: float, label: str, more: dict) -> str:
        took = seconds_text(ms)
        if cat == "model":
            tin = more.get("tokens_in")
            return f"모델 응답 {took}" + (f" · 입력 {tokens_text(tin)} tokens" if isinstance(tin, int) and tin else "")
        if cat == "db":
            rows = more.get("rows")
            return f"SQL {took}" + (f" · {rows:,}행" if isinstance(rows, int) else "") + (
                f" · {label}" if label in DB_TOOLS else "")
        if cat in ("web_read", "render", "web_search"):
            host = more.get("host") or host_of(label)
            word = {"web_read": "읽기", "render": "그리기", "web_search": "검색"}[cat]
            return f"{host or '웹'} {word} {took}"
        if cat == "queue":
            return f"대기열 {took}" + (f" · {label}" if label else "")
        if cat == "rag":
            return f"위키/의미 검색 {took}"
        if cat == "app" and label == "mcp_ready":
            return f"도구 서버 시작 {took}"
        return f"{LABELS[cat]} {took}"

    # -- reading it

    def inflight(self) -> dict:
        with self.lock:
            out: dict[str, int] = {}
            for span in self.open.values():
                out[span.cat] = out.get(span.cat, 0) + 1
            return out

    def now_line(self, running: bool = True) -> str:
        """'지금: 모델 응답 기다리는 중 · 18초': the in-flight kind that says most, with the age of its oldest."""
        now = self.clock()
        with self.lock:
            spans = list(self.open.values())
        if not running:
            return ""
        for cat in NOW_ORDER:
            mine = [s for s in spans if s.cat == cat]
            if mine:
                oldest = min(s.start for s in mine)
                extra = f" ({len(mine)}개)" if len(mine) > 1 else ""
                host = next((s.more.get("host") for s in mine if s.more.get("host")), "")
                return f"지금: {DOING[cat]}{extra} · {seconds_text((now - oldest) * 1000)}" + (f" · {host}" if host else "")
        return f"지금: {DOING['idle']}"

    def summary(self, running: bool = False, previous: dict | None = None, hints: dict | None = None) -> dict:
        now = self.ended if (self.ended is not None and not running) else self.clock()
        with self.lock:
            total = dict(self.total)
            if self.active == 0 and self.quiet_since is not None and running:
                total["idle"] += (now - self.quiet_since) * 1000  # the gap so far, not yet recorded
            count = dict(self.count)
            app_steps = [{"key": key, "count": n, "total_ms": round(ms)}
                         for key, (n, ms) in self.app_steps.items() if n]
            durations = {c: list(v) for c, v in self.durations.items()}
            slowest = dict(self.slowest)
            top = list(self.top)
            subs = {k: {"label": v["label"], "split": dict(v["split"])} for k, v in self.subs.items()}
            tokens, out_ms, ttft = list(self.tokens), self.out_ms, list(self.ttft)
            busy_slots = self.busy_slots_ms + min(self.sub_open, self.slots) * (now - self.sub_since) * 1000
        wall = max(0.0, (now - self.t0) * 1000)
        summed = sum(total.values())
        shares = _shares(total, summed)
        cats = []
        for cat in CATS:
            values = durations[cat]
            if not count[cat] and not total[cat]:
                continue
            cats.append({"key": cat, "label": LABELS[cat], "count": count[cat], "total_ms": round(total[cat]),
                         "avg_ms": round(total[cat] / count[cat]) if count[cat] else 0,
                         "p95_ms": round(_p95(values)), "max_ms": round(max(values) if values else 0),
                         "share": shares[cat], "slowest": slowest.get(cat, (0, ""))[1]})
        inflight = self.inflight()
        util = round(100 * busy_slots / (wall * self.slots)) if wall > 0 else 0
        out = {"wall_ms": round(wall), "busy_ms": round(summed - total["idle"]), "cats": cats,
               "summed_ms": round(summed), "app_steps": sorted(app_steps, key=lambda row: -row["total_ms"]),
               "line": line_of(shares),
               "now": {"line": self.now_line(running), "inflight": inflight, "slots": self.slots},
               "util": {"slots": self.slots, "busy_pct": max(0, min(100, util))} if self.subs_seen else None,
               "tokens": {"in": tokens[0], "out": tokens[1],
                          "per_s": round(tokens[1] / (out_ms / 1000), 1) if out_ms > 0 and tokens[1] else None,
                          "ttft_ms": round(sorted(ttft)[len(ttft) // 2]) if ttft else None},
               "subs": [{"qid": k, "label": v["label"], "total_ms": round(sum(v["split"].values())),
                         "split": {c: round(ms) for c, ms in v["split"].items()},
                         "slowest": LABELS[max(v["split"], key=v["split"].get)] if v["split"] else ""}
                        for k, v in subs.items()],
               "top": [{"cat": cat, "ms": round(ms), "why": why} for ms, cat, why in top],
               "note": NOTE}
        out["diagnosis"] = diagnose(out, {"kind": self.kind, **(hints or {})})
        out["compare"] = compare(out, previous)
        return out


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))]


def _shares(total: dict, summed: float) -> dict:
    """Whole percentages that add up to exactly 100 (largest remainder), 0 for an empty run."""
    if summed <= 0:
        return {c: 0 for c in CATS}
    raw = {c: 100 * total[c] / summed for c in CATS}
    out = {c: int(raw[c]) for c in CATS}
    left = 100 - sum(out.values())
    for c in sorted(CATS, key=lambda c: -(raw[c] - out[c]))[:left]:
        out[c] += 1
    return out


def line_of(shares: dict) -> str:
    """'모델 71% · 웹 18% · DB 2% · 대기 9%': the categories with a share, biggest first (web kinds together)."""
    folded = {"model": shares.get("model", 0), "db": shares.get("db", 0), "rag": shares.get("rag", 0),
              "web_read": shares.get("web_read", 0) + shares.get("web_search", 0) + shares.get("render", 0),
              "queue": shares.get("queue", 0), "idle": shares.get("idle", 0) + shares.get("app", 0)}
    words = {"model": "모델", "db": "DB", "rag": "검색", "web_read": "웹", "queue": "대기", "idle": "기타"}
    parts = [f"{words[k]} {v}%" for k, v in sorted(folded.items(), key=lambda kv: -kv[1]) if v > 0]
    return " · ".join(parts)


def diagnose(summary: dict, hints: dict) -> list[dict]:
    """Plain-Korean lines with the setting to change. `hints`: {"queue_reason": "연결 한도 3", "queue_link": …,
    "slow_host": "seller.example"}."""
    by = {c["key"]: c for c in summary["cats"]}
    share = lambda k: by.get(k, {}).get("share", 0)
    out = []
    if share("model") >= 50 and hints.get("kind") == "chat":
        out.append({"text": f"모델 응답이 시간의 {share('model')}%를 차지합니다 → 답 방식 '가벼운'이나 더 빠른 모델을 고르면 "
                            "빨라집니다", "setting": None})
    elif share("model") >= 50:
        out.append({"text": f"모델 응답이 시간의 {share('model')}%를 차지합니다 → 가벼운 모델을 쓰거나 동시에 조사할 수를 늘리면 "
                            "빨라집니다", "setting": "research"})
    if share("queue") >= 20:
        reason = hints.get("queue_reason") or "동시에 실행할 수·연결 한도"
        out.append({"text": f"대기열에서 {share('queue')}% 기다렸습니다 → {reason}", "setting": hints.get("queue_link") or "chat"})
    if share("idle") >= 20:
        out.append({"text": f"놀고 있는 시간 {share('idle')}% → 앞 단계가 끝나기를 기다리는 순서 대기입니다", "setting": None})
    db = by.get("db")
    if db and (db["avg_ms"] >= 3000 or db["max_ms"] >= 10000):
        out.append({"text": f"DB 조회가 느립니다(가장 느린 {seconds_text(db['max_ms'])}) → 큰 표를 통째로 훑는 질문이면 범위를 좁혀 "
                            "물어보세요", "setting": None})
    if share("render") >= 15:
        out.append({"text": f"브라우저로 그리는 데 {share('render')}%를 썼습니다 → 자바스크립트로 그리는 사이트가 많습니다",
                    "setting": None})
    if share("web_read") + share("web_search") >= 25:
        host = hints.get("slow_host")
        out.append({"text": f"웹 읽기가 {share('web_read') + share('web_search')}%입니다" + (f" → 느린 사이트: {host}" if host else ""),
                    "setting": None})
    return out


def compare(summary: dict, previous: dict | None) -> dict | None:
    if not previous or not previous.get("wall_ms") or not summary.get("wall_ms"):
        return None
    delta = round(100 * (summary["wall_ms"] - previous["wall_ms"]) / previous["wall_ms"])
    return {"delta_pct": delta, "prev_wall_ms": previous["wall_ms"],
            "text": f"지난 실행 대비 {'+' if delta > 0 else ''}{delta}%"}


def from_timeline_step(meter: Meter, kind: str, name: str, ms: float, sub: str | None, more: dict) -> None:
    """A `timing.Timeline` step into the meter (the listener of a sub-question's timeline)."""
    tokens = more.get("tokens") or {}
    extra = {}
    if isinstance(tokens, dict):
        extra = {"tokens_in": tokens.get("in"), "tokens_out": tokens.get("out")}
    if name == "closing":  # the CLI's closing message after the report: not waited for
        return
    cat = category_of(kind, name)
    label = _tool(name) if kind == "tool" else name
    if cat == "app":
        if kind == "persist":
            label = "persist"
        elif kind == "tool" and label.startswith("ext__"):
            label = "external"
        elif label not in APP_STEPS:
            label = "other"
    elif label not in DB_TOOLS:
        label = ""
    meter.add(cat, ms, label, sub, **extra)
