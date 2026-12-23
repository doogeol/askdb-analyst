"""Web server: the work that runs in the background, over all projects (the 작업 panel of the shell).

Every long job of askdb runs in this server (a sync, a wiki build, the wiki AI, an evaluation, a connection
test, a repository job): the page only looks at it, so leaving a page or closing the window never stops it.
`GET /api/jobs` lists what runs now, with a heartbeat (the last time it moved), and the last ten that ended.
A small watcher reads the same state every two seconds, so that the history and the heartbeats are kept
while no page is open. `ctx` is built by `web.create_app`.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import datetime as dt
import json
import traceback
from urllib.parse import quote

from starlette.routing import Route

from . import aijobs, autosync, imgjob, repo_watch, statlog, vault, web_mindmap
from .config import Project
from .ingest import redact

KEEP = 10  # finished jobs kept for the panel
EVERY = 2.0  # seconds between two readings of the watcher
STALL = 45  # seconds without progress before the page asks whether it still runs (said to the page)

WORDS = {"sync": "동기화", "full": "전체 동기화", "quick": "첨부 파일 읽기", "auto": "자동 동기화",
         "publish": "저장소 반영", "wiki": "위키 만들기", "assist": "위키 AI", "eval": "평가",
         "test": "연결 테스트", "test_all": "모든 모델 테스트", "repo": "저장소 받기", "upload": "파일 올리기",
         "imgread": "그림 읽기", "sched": "예약 작업", "pull": "구독 가져오기"}
STAGES = {"first_sync": "첫 동기화 대기 중", "pull": "자료 가져오는 중", "crawl": "사이트 수집하는 중", "load": "파일 읽는 중",
          "model": "분석용 데이터 만드는 중", "swap": "마무리하는 중", "done": "마무리하는 중",
          "swap_wait": "새 자료 반영 준비 중", "swapped": "마무리하는 중",
          "read": "문서 읽는 중", "write": "쓰는 중", "check": "확인하는 중", "files": "파일 정리 중",
          "index": "색인 만드는 중", "plan": "계획하는 중", "manifest": "목록 확인 중", "fetch": "가져오는 중", "waiting": "차례 기다리는 중", "search": "근거 찾는 중", "model_ai": "AI가 쓰는 중", "queued": "차례 기다리는 중",
          "save": "새 노트 저장하는 중"}


MEANWHILE = "동기화 중에도 질문, 대시보드, 자료 추가를 계속할 수 있습니다."  # the line under a running sync (design-work-during-sync §8)


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def iso(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


def aware(text) -> str | None:
    """A time of the jobs' own state as an ISO string with its offset (some are written without one, in local time)."""
    if not isinstance(text, str):
        return None
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return iso(moment if moment.tzinfo else moment.astimezone())


def short(text, most: int = 300) -> str:
    # An error can quote a command line or a connection string: masked as every other shown text.
    lines = [line for line in redact(vault.scrub(str(text or "")))[0].splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    return last if len(last) <= most else last[: most - 1] + "…"


# --- one job of each kind --------------------------------------------------------------------------

def sync_job(name: str, state: dict, alive: bool | None) -> dict:
    """A running sync: its stage, how far the current source is, the file being read."""
    events = [e for e in state.get("events", []) if e.get("stage") != "log"]
    last = events[-1] if events else {}
    kind = ("publish" if state.get("kind") == "publish" else "auto" if state.get("auto")
            else "quick" if state.get("quick") else "full" if state.get("full") else "sync")
    done, total = last.get("done"), last.get("total")
    numbers = isinstance(done, int) and isinstance(total, int) and total > 0
    stage = STAGES.get(last.get("stage"), "시작하는 중")
    return {"kind": kind, "project": name, "word": WORDS[kind], "started_at": aware(state.get("started_at")),
            "beat_at": state.get("beat_at"), "stage": stage, "source": str(last.get("source") or "")[:100],
            "done": done if numbers else None, "total": total if numbers else None,
            "item": str(state.get("item") or "")[:100], "alive": alive, "meanwhile": MEANWHILE,
            "cancel": f"/api/projects/{quote(name, safe='')}/sync/cancel", "view": "sources"}


def sync_outcome(state: dict) -> dict:
    if state.get("cancelled"):
        return {"result": "cancelled", "text": "중지했습니다."}
    if state.get("error"):
        return {"result": "failed", "text": short(state["error"])}
    stats = state.get("result") or {}
    if reason := statlog.sync_problem(stats):
        return {"result": "failed", "text": short(reason), "stats": counts(stats)}
    if stats.get("unchanged"):
        return {"result": "done", "text": stats.get("note") or "바뀐 것이 없어 데이터는 그대로 두었습니다.", "stats": counts(stats)}
    return {"result": "done", "text": "", "stats": counts(stats)}


def counts(stats: dict) -> dict:
    """The numbers of a sync's result that a person reads: tables, documents, skipped, files left as they were,
    and what the sync opened (reading: ints only)."""
    out = {}
    for key in ("tables", "docs", "skipped", "reused_files"):
        value = stats.get(key)
        if isinstance(value, (list, tuple, set, dict)):
            value = len(value)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    reading = stats.get("reading")
    if isinstance(reading, dict):
        out["reading"] = {key: value for key, value in reading.items()
                          if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool)}
    if stats.get("unchanged"):
        out["unchanged"] = True
    return out


def wiki_job(name: str, state: dict) -> dict:
    event = state.get("event") or {}
    done, total = event.get("done"), event.get("total")
    numbers = isinstance(done, int) and isinstance(total, int) and total > 0
    return {"kind": "wiki", "project": name, "word": WORDS["wiki"], "started_at": aware(state.get("started_at")),
            "stage": STAGES.get(event.get("stage"), "시작하는 중"), "done": done if numbers else None,
            "total": total if numbers else None, "item": str(event.get("item") or "")[:100],
            "cancel": f"/api/projects/{quote(name, safe='')}/wiki/build/cancel", "view": "wiki"}


def wiki_outcome(state: dict) -> dict:
    if state.get("cancelled"):
        return {"result": "cancelled", "text": "중지했습니다."}
    if state.get("error"):
        return {"result": "failed", "text": short(state["error"])}
    return {"result": "done", "text": ""}


ASSIST_WORDS = {"wiki": "위키 AI", "dash": "대시보드 AI", "organize": "AI 정리", "wiki_guide": "위키 가이드"}
ASSIST_VIEWS = {"wiki": "wiki", "dash": "dash", "organize": None, "wiki_guide": "wiki"}


def assist_job(name: str, state: dict) -> dict:
    stage, kind = state.get("stage"), state.get("kind", "wiki")
    return {"kind": "assist", "project": name, "word": ASSIST_WORDS.get(kind, WORDS["assist"]),
            "started_at": aware(state.get("started_at")),
            "stage": STAGES.get("model_ai" if stage == "model" else stage, "AI가 쓰는 중"), "done": None, "total": None,
            "item": str(state.get("title") or state.get("path") or "")[:100],
            "cancel": f"/api/projects/{quote(name, safe='')}/ai/jobs/{state.get('id')}/cancel", "cancel_body": {},
            "view": ASSIST_VIEWS.get(kind) or ("wiki" if state.get("target") == "organize:wiki" else "ask")}


def assist_outcome(state: dict) -> dict:
    if state.get("cancelled") or state.get("code") == "stopped":
        return {"result": "cancelled", "text": "중지했습니다."}
    if state.get("error"):
        return {"result": "failed", "text": short(state["error"])}
    if state.get("kind") == "wiki_guide":  # a proposal for the wizard: nothing is saved until the person confirms it
        return {"result": "done", "text": "제안을 만들었습니다. 위키 만들기에서 확인하세요." if state.get("result") else ""}
    return {"result": "done", "text": "제안을 만들었습니다. 검토한 뒤에만 적용됩니다." if state.get("result") else ""}


def eval_job(name: str, state: dict) -> dict:
    return {"kind": "eval", "project": name, "word": WORDS["eval"], "started_at": aware(state.get("started_at")),
            "stage": "문항 답하는 중", "done": state.get("done"), "total": state.get("total"),
            "item": str(state.get("question") or "")[:100],
            "cancel": f"/api/projects/{quote(name, safe='')}/evals/runs/cancel", "view": "evals"}


def eval_outcome(state: dict) -> dict:
    task = state.get("task")
    if task is not None and task.done() and task.cancelled():
        return {"result": "cancelled", "text": f"중지했습니다. {state.get('done', 0)}/{state.get('total', 0)}문항."}
    return {"result": "done", "text": f"{state.get('done', 0)}/{state.get('total', 0)}문항."}


def test_job(test: dict) -> dict:
    items = test.get("all")
    if items:
        done = sum(1 for item in items if item.get("state") in ("ok", "fail", "skip"))
        now_on = next((item for item in items if item.get("state") == "run"), None)
        return {"kind": "test_all", "project": None, "word": WORDS["test_all"], "started_at": test.get("started_at"),
                "stage": "모델마다 확인하는 중", "done": done, "total": len(items),
                "item": str(now_on["id"] if now_on else "")[:100], "cancel": "/api/settings/test/cancel", "view": "settings"}
    step = next((s for s in test.get("steps") or [] if s.get("state") == "run"), None)
    return {"kind": "test", "project": None, "word": WORDS["test"], "started_at": test.get("started_at"),
            "stage": str(step.get("label")) if step else "확인하는 중", "done": None, "total": None,
            "item": str(test.get("model") or "")[:100], "cancel": "/api/settings/test/cancel", "view": "settings"}


def test_outcome(test: dict) -> dict:
    items = test.get("all")
    if test.get("error") == "중지했습니다.":
        return {"result": "cancelled", "text": "중지했습니다."}
    if test.get("error"):
        return {"result": "failed", "text": short(test["error"])}
    if items:
        good = sum(1 for item in items if item.get("state") == "ok")
        return {"result": "done", "text": f"통과 {good} · 실패 {len(items) - good}"}
    ok = (test.get("result") or {}).get("ok")
    return {"result": "done" if ok else "failed", "text": "" if ok else "연결 테스트를 통과하지 못했습니다."}


def repo_job(name: str, job: dict) -> dict:
    event = (job.get("events") or [{}])[-1]
    done, total = event.get("done"), event.get("total")
    numbers = isinstance(done, int) and isinstance(total, int) and total > 0
    source = job.get("source", "")
    return {"kind": "repo", "project": name, "word": WORDS["repo"], "started_at": aware(job.get("started_at")),
            "stage": str(event.get("phase") or event.get("message") or "받는 중")[:60], "done": done if numbers else None,
            "total": total if numbers else None, "item": str(source)[:100],
            "cancel": f"/api/projects/{quote(name, safe='')}/sources/{quote(source, safe='')}/repo/stop", "view": "sources"}


def imgread_outcome(job: dict) -> dict:
    if job.get("state") == "paused":
        return {"result": "cancelled", "text": f"멈췄습니다. {job.get('done', 0)}/{job.get('total', 0)}장. 다시 시작하면 이어서 읽습니다."}
    if job.get("state") == "failed":
        return {"result": "failed", "text": short(job.get("error"))}
    return {"result": "done", "text": f"{job.get('done', 0)}장 읽음 · 실패 {job.get('failed', 0)}장"}


def sched_job(entry) -> dict:
    """A scheduled job that waits or runs (`ctx.sched`, web_sched)."""
    numbers = entry.total > 0
    return {"kind": "sched", "project": entry.name, "word": WORDS["sched"], "started_at": aware(entry.started),
            "stage": STAGES.get(entry.step, "시작하는 중"), "done": entry.done if numbers else None,
            "total": entry.total if numbers else None, "item": entry.title[:100],
            "cancel": f"/api/projects/{quote(entry.name, safe='')}/sched/{entry.jid}/stop", "view": "agent"}


def sched_outcome(ctx, entry) -> dict:
    from . import sched

    project = Project(ctx.workspace / entry.name)
    record = next((r for r in sched.runs(project, entry.jid) if r["id"] == entry.rid), None)
    if record is None:
        return {"result": "cancelled", "text": "실행하지 않았습니다."}
    result = {"stopped": "cancelled", "failed": "failed", "blocked": "failed", "limit": "failed"}.get(record["result"], "done")
    return {"result": result, "text": record["word"]}


def pull_job(entry) -> dict:
    """A pull of a subscription (`ctx.peer_sync`, web_peersubs)."""
    numbers = entry.total > 0
    return {"kind": "pull", "project": entry.name, "word": WORDS["pull"], "started_at": aware(entry.started),
            "stage": STAGES.get(entry.step, "시작하는 중"), "done": entry.done if numbers else None,
            "total": entry.total if numbers else None, "item": entry.title[:100],
            "cancel": f"/api/projects/{quote(entry.name, safe='')}/peer/subs/{entry.sid}/stop", "view": "agent"}


def pull_outcome(ctx, entry) -> dict:
    from . import peer_copy

    sub = peer_copy.find(Project(ctx.workspace / entry.name), entry.sid)
    if entry.stop or sub is None:
        return {"result": "cancelled", "text": "중지했습니다."}
    if sub.get("state") != "ok":
        return {"result": "failed", "text": ctx.peer_sync.word(sub, False)}
    return {"result": "done", "text": ctx.peer_sync.word(sub, False)}


# --- the registry ------------------------------------------------------------------------------------

class Registry:
    """The jobs seen running, their heartbeats, and the last ones that ended.

    `observe` takes what runs now: each job with a `key` (the same for the whole run), a `fp` (anything
    that changes when it moves) and an `end` callable that says how it ended, read once it has."""

    def __init__(self):
        self.recent: collections.deque = collections.deque(maxlen=KEEP)
        self.seen: dict = {}  # key -> the job as last seen (with its fp and end)
        self.beats: dict = {}  # key -> (fp, iso time it last changed)

    def observe(self, running: list[dict], moment: dt.datetime | None = None) -> list[dict]:
        moment = moment or now()
        stamp = iso(moment)
        current = {}
        for job in running:
            key, fp = job["key"], job.get("fp")
            before = self.beats.get(key)
            if before is None or before[0] != fp:
                self.beats[key] = (fp, stamp)
            if not job.get("beat_at"):
                job["beat_at"] = self.beats[key][1]
            current[key] = job
        for key in [k for k in self.seen if k not in current]:
            self.ended(self.seen.pop(key), stamp)
            self.beats.pop(key, None)
        self.seen.update(current)
        return [public(job) for job in current.values()]

    def ended(self, job: dict, stamp: str) -> None:
        try:
            outcome = job["end"]() if job.get("end") else {"result": "done", "text": ""}
        except Exception:  # a list of jobs must not break on one odd state
            traceback.print_exc()
            outcome = {"result": "done", "text": ""}
        self.recent.appendleft({**public(job), **outcome, "ended_at": stamp, "cancel": None})

    def history(self) -> list[dict]:
        return list(self.recent)


def public(job: dict) -> dict:
    return {key: value for key, value in job.items() if key not in ("fp", "end", "alive_fn")}


def fingerprint(*parts) -> str:
    return json.dumps(parts, default=str, ensure_ascii=False)


# --- the routes --------------------------------------------------------------------------------------

def routes(ctx) -> list:
    registry = Registry()
    ctx.jobs = registry
    watcher: list = []

    def running() -> list[dict]:
        """What runs now, read with no await."""
        found = []
        for name, hub in sorted(ctx.hubs.items()):
            state = hub.sync
            if state.get("running"):
                proc = hub.proc
                alive = None if proc is None else proc.returncode is None
                job = sync_job(name, state, alive)
                # questions read the warehouse of before while it runs; only the first sync has none
                job["chat"] = Project(ctx.workspace / name).warehouse.is_file()
                job["swapping"] = bool(state.get("swapping"))
                events = state.get("events", [])
                job.update(key=f"sync:{name}:{state.get('started_at')}",
                           fp=fingerprint(len(events), events[-1:] if events else None, state.get("item")),
                           end=lambda state=state: sync_outcome(state))
                found.append(job)
            if hub.wiki.get("running"):
                state = hub.wiki
                found.append({**wiki_job(name, state), "key": f"wiki:{name}:{state.get('started_at')}",
                              "fp": fingerprint(state.get("event")), "end": lambda state=state: wiki_outcome(state)})
            for state in aijobs.running(hub):
                if state["kind"] == "mindmap":   # listed once, by web_mindmap.jobs_of
                    continue
                found.append({**assist_job(name, state), "key": f"assist:{name}:{state.get('id')}",
                              "fp": fingerprint(state.get("stage"), state.get("progress")),
                              "end": lambda state=state: assist_outcome(state)})
            if hub.eval.get("running"):
                state = hub.eval
                found.append({**eval_job(name, state), "key": f"eval:{name}:{state.get('id')}",
                              "fp": fingerprint(state.get("done"), state.get("case"), state.get("phase")),
                              "end": lambda state=state: eval_outcome(state)})
            pictures = imgjob.JOBS.get(imgjob.key_of(ctx.workspace / name))
            if pictures and pictures.get("state") == "running":
                found.append({"kind": "imgread", "project": name, "word": WORDS["imgread"],
                              "started_at": aware(pictures.get("started_at")), "stage": "그림을 모델이 읽는 중",
                              "done": pictures.get("done"), "total": pictures.get("total") or None,
                              "item": str(pictures.get("item") or "")[:100],
                              "cancel": f"/api/projects/{quote(name, safe='')}/images/reading/pause", "view": "settings",
                              "key": f"imgread:{name}:{pictures.get('started_at')}",
                              "fp": fingerprint(pictures.get("done"), pictures.get("item")),
                              "end": lambda p=pictures: imgread_outcome(p)})
            found.extend(web_mindmap.jobs_of(name, ctx.workspace / name))
            job = repo_watch.job_of(hub)
            if job:
                found.append({**repo_job(name, job), "key": f"repo:{name}:{job.get('started_at')}",
                              "fp": fingerprint(len(job.get("events") or []), (job.get("events") or [None])[-1]),
                              "end": lambda: {"result": "done", "text": ""}})
        for entry in (ctx.sched.listing() if hasattr(ctx, "sched") else []):
            found.append({**sched_job(entry), "key": f"sched:{entry.name}:{entry.rid}",
                          "fp": fingerprint(entry.step, entry.done, entry.executing),
                          "end": lambda e=entry: sched_outcome(ctx, e)})
        for entry in (ctx.peer_sync.listing() if hasattr(ctx, "peer_sync") else []):
            found.append({**pull_job(entry), "key": f"pull:{entry.name}:{entry.sid}:{entry.started}",
                          "fp": fingerprint(entry.step, entry.done), "end": lambda e=entry: pull_outcome(ctx, e)})
        test = ctx.test
        if test.get("running"):
            if not test.get("started_at"):
                test["started_at"] = iso(now())
            found.append({**test_job(test), "key": f"test:{test['started_at']}",
                          "fp": fingerprint(test.get("steps"), test.get("all")), "end": lambda: test_outcome(test)})
        elif test.get("started_at"):
            test["started_at"] = None  # read again by the next test
        uploads = ctx.maintenance.get("uploads") or 0
        if uploads:
            found.append({"kind": "upload", "project": None, "word": WORDS["upload"], "started_at": None,
                          "stage": f"파일 {uploads}개 받는 중", "done": None, "total": None, "item": "",
                          "cancel": None, "local": True, "key": "upload", "fp": fingerprint(uploads),
                          "end": lambda: {"result": "done", "text": ""}})
        return found

    def words_of(data: dict) -> str:
        """`매일 09:00 외 2건`, from the schedule's entries (older schedules read as one)."""
        try:
            from . import sync_plan

            return str(sync_plan.words(sync_plan.entries_of(data)) or "")
        except Exception:  # the summary is a nicety; the line still shows
            return ""

    def waiting_of(name: str) -> dict | None:
        """The queue's item of a project that is due but has not started: why, and since when."""
        item = (getattr(ctx, "autoq", None) or {}).get("waiting", {}).get(name)
        if not isinstance(item, dict):
            return None
        return {"why": short(item.get("why"), 100), "due": aware(item.get("due")), "since": aware(item.get("since"))}

    def autos() -> list[dict]:
        """The automatic sync of each project that has one: its next run and how the last one ended."""
        out = []
        for name in ctx.project_names():
            with contextlib.suppress(Exception):  # one odd folder must not hide the others
                data, _ = autosync.read(Project(ctx.workspace / name))
                if data["every"] == "off":
                    continue
                last = data["history"][-1] if data["history"] else None
                out.append({"project": name, "every": data["every"], "at": data["at"], "paused": data["paused"],
                            "next": aware(data["next"]), "summary": words_of(data),
                            "waiting": waiting_of(name), "note": short((last or {}).get("note"), 200),
                            "last": last and {"result": last.get("result"), "ended_at": aware(last.get("ended_at")),
                                              "reason": short(last.get("reason"), 200)}})
        return out

    async def watch() -> None:
        while True:
            with contextlib.suppress(Exception):
                registry.observe(running())
            await asyncio.sleep(EVERY)

    async def started() -> None:
        watcher.append(asyncio.create_task(watch()))

    async def stopping() -> None:
        for task in watcher:
            task.cancel()

    ctx.startup_hooks.append(started)
    ctx.shutdown_hooks.append(stopping)

    @ctx.api
    async def show(request):
        if ctx.maintenance.get("setup"):
            return {"boot": ctx.boot, "now": iso(now()), "stall": STALL, "running": [], "recent": [], "auto": []}
        moment = now()
        listed = registry.observe(running(), moment)
        return {"boot": ctx.boot, "now": iso(moment), "stall": STALL, "running": listed,
                "recent": registry.history(), "auto": await ctx.blocking(autos)}

    return [Route("/api/jobs", show, methods=["GET"])]
