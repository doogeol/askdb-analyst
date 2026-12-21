"""Where the time of a 딥리서치 goes, on a fake workload: no AI connection, no network.

What is REAL here: the research engine (plan, crew of sub-workers, review rounds, sections, check), the answer loop of
each sub-question (`agent.ask_once`: model turns, tool calls, budgets), the live reader (`live.Reader`: budgets,
caches, the research's shared pages, slow hosts, '바로 쓰기') and the run-queue gate.
What is FAKE (latencies are arguments, defaults below): the model (each call sleeps `--model` seconds and answers from a
script), the tool server start (`--start`, measured 1.2 s on the Mac Studio: python -c "import askdb.mcp_server"),
the document search before the first turn (`--rag`), the page fetch (`--fetch`), the JavaScript drawing (`--render`,
plus `--launch` when a browser process has to start; one per page without the warm pool, the first page of a
sub-question's tool server with it; measured on the Mac with Chrome 159: cold 1.44 s, warm 1.10 s per page).

The same script runs against an older checkout (PYTHONPATH) for a before/after table; what the version offers (the
warm pool, the perf meter) is detected, not assumed. `--scale` shrinks every fake latency (0.2: 3 s become 0.6 s) and
the times printed are scaled back. Output: one JSON line per run with the phase timeline and the split.

  ASKDB python scripts/research_profile.py --scale 0.2 --workers default --wander 0
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace


def parse():
    p = argparse.ArgumentParser()
    p.add_argument("--scale", type=float, default=0.2)
    p.add_argument("--model", type=float, default=3.0)
    p.add_argument("--render", type=float, default=2.0)
    p.add_argument("--launch", type=float, default=0.4)
    p.add_argument("--fetch", type=float, default=0.5)
    p.add_argument("--start", type=float, default=1.2)
    p.add_argument("--rag", type=float, default=0.3)
    p.add_argument("--subs", type=int, default=8)
    p.add_argument("--pages", type=int, default=20)
    p.add_argument("--per-sub", type=int, default=4)
    p.add_argument("--js", type=float, default=0.5, help="share of pages drawn with JavaScript")
    p.add_argument("--wander", type=int, default=0, help="extra turns a sub-question re-reads pages after it has enough")
    p.add_argument("--workers", default="default", help="'default' (the version's own) or a number")
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--label", default="")
    p.add_argument("--save", default="", help="folder for report.md, sources.json and perf.json of the run")
    return p.parse_args()


ARGS = parse()
S = ARGS.scale
HOME = Path(tempfile.mkdtemp(prefix="rprof-"))
os.environ.update({"ASKDB_CONFIG_DIR": str(HOME / "cfg"), "ASKDB_HOME": str(HOME), "ASKDB_EMBED_MODEL": "off"})

from askdb import agent, live, research, research_plan as rp, webrender  # noqa: E402
from askdb.config import Project  # noqa: E402

HAS_POOL = hasattr(webrender, "stats")
HAS_PERF = hasattr(research, "_tell")
SITE = {"name": "site", "url": "https://docs.example/", "type": "site", "live": True, "live_agreed": "x"}
URLS = [f"https://docs.example/p{i:02d}" for i in range(ARGS.pages)]
JS = {u for i, u in enumerate(URLS) if i % round(1 / ARGS.js) == 0} if ARGS.js else set()
COUNT = {"fetch": 0, "render": 0, "launch": 0, "shared": 0, "turns": 0, "tools": 0}
LOCK = threading.Lock()
TIMES = {"model_text": [], "model_turn": [], "fetch": [], "render": [], "queue": [], "start": []}


def pages_of(n: int) -> list[str]:
    """Sub-question n reads `per_sub` neighbouring pages from its own offset: neighbours overlap, so 8 x 4 reads
    cover the 20 pages with 12 reads of a page another sub-question read too."""
    start = n * ARGS.pages // ARGS.subs
    return [URLS[(start + k) % ARGS.pages] for k in range(ARGS.per_sub)]


def sleep_s(seconds: float) -> None:
    time.sleep(seconds * S)


# --- the fake page layer under the real live.Reader -----------------------------------------------------------

def fake_fetch(self, site, url):
    began = time.monotonic()
    sleep_s(ARGS.fetch)
    with LOCK:
        COUNT["fetch"] += 1
        TIMES["fetch"].append((time.monotonic() - began) / S)
    page = {"source": site.name, "url": url, "fetched_at": "2026-12-17T10:00:00", "title": f"문서 {url[-3:]}",
            "text": f"# 문서 {url[-3:]}\n{url[-3:]} 의 규정 본문입니다. " * 20, "tables": [], "links": [], "anchors": []}
    if url in JS:
        gate = getattr(self, "_gate", None)
        if gate is None:
            gate = self._gate = threading.BoundedSemaphore(getattr(webrender, "CONCURRENCY", 2))
        with gate:
            drew = time.monotonic()
            cold = not (HAS_POOL and getattr(self, "_warm", False))
            sleep_s(ARGS.render + (ARGS.launch if cold else 0))
            self._warm = True
            with LOCK:
                COUNT["render"] += 1
                COUNT["launch"] += cold
                TIMES["render"].append((time.monotonic() - drew) / S)
        page["rendered"] = True
        page["render_ms"] = int((time.monotonic() - drew) * 1000)  # real (scaled) time, as the meter's
    return page


live.Reader._fetch = fake_fetch
live.Reader._pages_of = lambda self, site: set(URLS)  # every page is in the stored copy of the site


def fake_prepare(project, question, extra, cite):
    sleep_s(ARGS.rag)
    found = agent.Found()
    found.retrieval = {}
    return "", found, []


agent.prepare = fake_prepare


# --- the fake model -----------------------------------------------------------------------------------------

def block(kind, **kw):
    return SimpleNamespace(type=kind, **kw)


def reply(content, stop):
    usage = SimpleNamespace(input_tokens=4000, output_tokens=300, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop, usage=usage)


SCRIPTS: dict[str, list[str]] = {}


class Client:
    """`client.beta.messages.stream(...)` of the answer loop: one scripted turn per call."""

    def __init__(self):
        self.beta = SimpleNamespace(messages=self)

    def stream(self, **request):
        owner = self

        class Stream:
            async def __aenter__(self):
                self.message = await owner.turn(request["messages"])
                return self

            async def __aexit__(self, *_):
                return False

            async def get_final_message(self):
                return self.message

        return Stream()

    async def turn(self, messages):
        began = time.monotonic()
        await asyncio.sleep(ARGS.model * S)
        with LOCK:
            COUNT["turns"] += 1
            TIMES["model_turn"].append((time.monotonic() - began) / S)
        first = messages[0]["content"]
        question = first if isinstance(first, str) else first[-1].get("text", "")
        urls = SCRIPTS[question.split("질문: ")[-1].strip()]
        done = sum(1 for m in messages if m["role"] == "assistant")
        told = [str(r.get("content")) for m in messages if m["role"] == "user" and isinstance(m["content"], list)
                for r in m["content"]]
        stop_words = [w for w in (getattr(live, "NOTHING_NEW", None), getattr(live, "WRITING_NOW", None), "한도") if w]
        plan = [urls[0:2], urls[2:4]] + [urls[0:2]] * ARGS.wander
        if done < len(plan) and not any(w in t for t in told for w in stop_words):
            return reply([block("tool_use", id=f"t{done}{k}", name="read_web", input={"url": u, "query": "규정"})
                          for k, u in enumerate(plan[done])], "tool_use")
        findings = {"findings": [{"claim": f"{u[-3:]} 문서에 규정이 있다", "refs": [u], "quote": ""} for u in urls]}
        answer = "찾은 것을 정리했습니다.\n```research-findings\n" + json.dumps(findings, ensure_ascii=False) + "\n```"
        return reply([block("tool_use", id=f"r{done}", name="report", input={"answer": answer})], "tool_use")


class Session:
    """The tool server of one sub-question, in this process: the real live.Reader behind read_web, the trace lines
    handed back as `log` as mcp_server does."""

    def __init__(self, reader):
        self.reader = reader

    async def list_tools(self):
        tool = SimpleNamespace(name="read_web", description="read", input_schema={"type": "object"})
        return SimpleNamespace(tools=[tool])

    async def call_tool(self, name, args):
        with LOCK:
            COUNT["tools"] += 1

        def work():
            try:
                result = self.reader.read(args["url"], query=args.get("query", ""))
                result["log"] = self.reader.take_events()
                return json.dumps(result, ensure_ascii=False), False
            except live.Refused as exc:
                self.reader.take_events()
                return exc.text, True
        text, error = await asyncio.to_thread(work)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], is_error=error)


class Models:
    """research.Models for this workload: writing calls sleep and answer from a script; a sub-question runs the
    real answer loop against the fake model and the real reader."""

    def __init__(self, project):
        self.project = project

    async def run(self, purpose, *, project, prompt, tools=False, scopes=None, live=False, extra=None, gate=None,
                  max_tokens=0):
        if tools:
            return await self.sub(prompt, extra, gate)
        began = time.monotonic()
        await asyncio.sleep(ARGS.model * S)
        TIMES["model_text"].append((time.monotonic() - began) / S)
        return research.Reply(text=self.text(purpose, prompt), tokens=(4000, 600))

    async def sub(self, prompt, extra, gate):
        from askdb import timing

        holder = gate if gate is not None else research._nothing()
        waited = time.monotonic()
        token = None
        timeline = timing.Timeline()
        if HAS_PERF:
            timeline.listener = lambda kind, name, ms, more: research._tell("step", kind=kind, name=name, ms=ms, more=more)
        token = timing.CURRENT.set(timeline)
        try:
            async with holder:
                TIMES["queue"].append((time.monotonic() - waited) / S)
                share = live.RESEARCH.get()
                started = time.monotonic()
                await asyncio.sleep(ARGS.start * S)  # the tool server starts
                TIMES["start"].append((time.monotonic() - started) / S)
                timeline.add("start", "mcp_ready", ARGS.start * S * 1000)
                kw = {"research": share[0], "pages": share[1], "requests": share[2]} if share else {}
                reader = live.Reader(self.project, ["site"], sources=[SITE], **kw)
                found = await agent.ask_once(self.project, prompt, Client(), Session(reader), [], model="fake",
                                             extra=extra, cite=True,
                                             on_web=(lambda item: research._tell("web", item=item)) if HAS_PERF else None)
        finally:
            timing.CURRENT.reset(token)
        return research.Reply(text=found.text, web=list(found.web), tokens=(found.input_tokens, found.output_tokens))

    def text(self, purpose, prompt):
        if purpose == "research-clarify":
            return json.dumps({"questions": []})
        if purpose == "research-plan":
            items = [{"text": f"하위 질문 {i + 1}: 규정 {i + 1}", "scopes": ["web"], "expect": "규정"} for i in range(ARGS.subs)]
            return "```json\n" + json.dumps({"questions": items}, ensure_ascii=False) + "\n```"
        if purpose == "research-review":
            COUNT["reviews"] = COUNT.get("reviews", 0) + 1
            more = [] if COUNT["reviews"] > 1 else [{"text": f"추가 질문 {k}: 예외 규정 {k}", "scopes": ["web"]} for k in (1, 2)]
            return json.dumps({"contradictions": [], "gaps": [], "followups": more}, ensure_ascii=False)
        if purpose == "research-outline":
            return json.dumps({"title": "규정 조사", "sections": [
                {"title": f"절 {k}", "questions": [f"q{j}" for j in range(k * 2 + 1, k * 2 + 3)], "focus": "규정"}
                for k in range(4)]}, ensure_ascii=False)
        if purpose in ("research-section", "research-summary"):
            # cite the sources it was shown for the two lowest pages, by the ids the prompt gives them (as a model would)
            ids = sorted({(m[2], m[1]) for m in re.finditer(r"(S\d+)\b[^\n]*?docs\.example/(p\d\d)", prompt)})
            a, b = (ids + [("", "S1"), ("", "S2")])[:2]
            if purpose == "research-summary":  # the citation of the first section it summarises
                first = re.search(r"\[(S\d+)\]", prompt)
                return f"- 규정이 있다 [{first[1] if first else a[1]}]"
            return f"규정이 있다 [{a[1]}]. 예외가 있다 [{b[1]}]."
        if purpose == "research-section-check":
            return json.dumps({"problems": [], "more": []})
        if purpose == "research-condense":
            return "- 줄임"
        raise AssertionError(purpose)


class Gate:
    """The run queue's place of a sub-question (web_research.Gate without the swap gate): `places` at once."""

    def __init__(self, places):
        self.sem = asyncio.Semaphore(places)

    async def __aenter__(self):
        await self.sem.acquire()

    async def __aexit__(self, *exc):
        self.sem.release()


async def main():
    project = Project(HOME / "ws" / "shop")
    project.init()
    project.warehouse.touch()
    for n in range(ARGS.subs):
        SCRIPTS[f"하위 질문 {n + 1}: 규정 {n + 1}"] = pages_of(n)
    for k in (1, 2):
        SCRIPTS[f"추가 질문 {k}: 예외 규정 {k}"] = pages_of(k + 3)
    if ARGS.workers != "default":
        research.save_settings({"concurrency": int(ARGS.workers)})
    store = research.new_store(project, None, "사내 규정 전체 정리")
    state = store.state()
    state.update(confirm=False, max_rounds=ARGS.rounds, max_calls=500)
    store.save_state(state)
    phases: list = []
    t0 = time.monotonic()

    def changed(rid):
        phase = store.state().get("phase")
        if not phases or phases[-1][0] != phase:
            phases.append((phase, time.monotonic() - t0))

    engine = research.Engine(project, store.id, models=Models(project), live_names=["site"], gate=Gate(20),
                             on_change=changed, skip_clarify=True, approve=True)
    state = await engine.run()
    wall = (time.monotonic() - t0) / S
    marks = phases + [("end", time.monotonic() - t0)]
    timeline = {}
    for (phase, at), (_, nxt) in zip(marks, marks[1:]):
        timeline[phase] = round(timeline.get(phase, 0) + (nxt - at) / S, 1)
    stat = lambda xs: {"n": len(xs), "avg": round(statistics.mean(xs), 2) if xs else 0,
                       "p95": round(sorted(xs)[max(0, int(len(xs) * 0.95) - 1)], 2) if xs else 0,
                       "sum": round(sum(xs), 1)}
    report = store.report() or ""
    out = {"label": ARGS.label, "version": "after" if HAS_PERF else "before", "pool": HAS_POOL, "status": state["status"],
           "wall_s": round(wall, 1), "phases_s": timeline, "workers": engine.limit(),
           "questions": len(store.plan()["questions"]), "sources": len(store.ledger().sources),
           "check": state.get("check"), "report_chars": len(report),
           "counts": COUNT, "model_text": stat(TIMES["model_text"]), "model_turn": stat(TIMES["model_turn"]),
           "fetch": stat(TIMES["fetch"]), "render": stat(TIMES["render"]), "queue": stat(TIMES["queue"]),
           "tool_server_start": stat(TIMES["start"]),
           "source_order": [s["url"][-3:] for s in store.ledger().listed()],
           "args": {k: v for k, v in vars(ARGS).items() if k != "label"}}
    if HAS_PERF and state.get("perf"):
        p = state["perf"]
        out["perf_line"] = p["line"]
        out["perf"] = {c["key"]: {"n": c["count"], "sum_s": round(c["total_ms"] / 1000 / S, 1), "share": c["share"]}
                       for c in p["cats"]}
    if HAS_POOL:
        out["pool_stats"] = webrender.stats()
    if ARGS.save:
        folder = Path(ARGS.save)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.md").write_text(report, encoding="utf-8")
        (folder / "sources.json").write_text(json.dumps(research.ledger_view(project, store.id), ensure_ascii=False,
                                                        indent=1), encoding="utf-8")
        (folder / "findings.json").write_text(json.dumps(
            sorted(i["claim"] for f in engine.findings().values() for i in f["findings"]), ensure_ascii=False), encoding="utf-8")
        (folder / "run.json").write_text(json.dumps({**out, "perf_full": state.get("perf")}, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
