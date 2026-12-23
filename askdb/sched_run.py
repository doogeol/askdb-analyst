"""The clock and the runs of the scheduled jobs (design-agent §4.2, §4.3, §4.7), and the kind `ask`.

One task looks at every job every PASS seconds; a due job gets a task of its own that waits its turn: one run
per job and per project, JOBS_AT_ONCE over all. A job that reads synced data uses the last published snapshot,
waiting only if the first one is still building. 중지 cancels the running call. A run that is cut off by the program
ending is taken back at the next start and due again. `web.run_scheduler` is not involved.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import datetime as dt
import shutil
import traceback
import uuid

from . import (apps, backends, chats, connections, document_language, read_snapshot, sched, sched_answer, sched_model,
               sched_when, sched_wiki, share, subwork, worksync)
from .config import Project
from .ingest import redact

JOBS_AT_ONCE = 2
PASS = 30  # seconds between two looks of the clock
WAIT_POLL = 1.0
PAUSE_AFTER = 3  # failed runs in a row
MIN_FREE = 500_000_000  # bytes: a job stops before writing on a disk as full as this
ERROR_MOST = 300
WORDS = {"ok": "성공", "nothing": "읽을 자료 없음", "partial": "일부 완료", "failed": "실패", "stopped": "중지됨",
         "limit": "한도에 닿아 멈춤", "interrupted": "중단됨", "blocked": "연결 불가", "missed": "건너뜀"}
CEILING = "한 번에 쓸 수 있는 한도에 닿아 멈췄습니다. 남은 일은 다음 실행에서 합니다."
NOTE = "askdb가 켜져 있을 때만 실행됩니다. 실행 시각은 askdb를 실행한 PC 기준입니다. 놓친 실행은 작업별 설정에 따라 한 번 보충하거나 건너뜁니다."


_RESERVED: contextvars.ContextVar[bool] = contextvars.ContextVar("askdb_sched_reserved", default=False)


class Stopped(Exception):
    """중지 was pressed."""


class BudgetReached(subwork.BudgetReached):
    """str() names the limit. A sub-worker that meets it stops the steps not started (subwork.Crew)."""


def short(text) -> str:
    return redact(" ".join(str(text or "").split()))[0][:ERROR_MOST]


def today() -> str:
    return sched_when.now().date().isoformat()


@dataclasses.dataclass
class Entry:
    """A job that is waiting or running."""
    name: str  # the project
    jid: str
    rid: str
    trigger: str
    title: str
    step: str = "waiting"
    done: int = 0
    total: int = 0
    started: str | None = None
    executing: bool = False
    waiting_for: str | None = None
    delayed: str | None = None
    stop: bool = False
    task: asyncio.Task | None = None
    crew: subwork.Crew | None = None  # the sub-workers of a parallel kind while its steps run


class Run:
    """What a kind is given for one run."""

    def __init__(self, engine, entry: Entry, project, hub, job: dict, choice):
        self.engine, self.ctx, self.entry, self.project, self.hub, self.job = engine, engine.ctx, entry, project, hub, job
        self.choice, self.rid = choice, entry.rid
        self.chat_id: str | None = None
        self.mail: dict | None = None
        self.calls, self.chars = 0, 0
        self.reserved = 0  # calls held for parallel steps that started and have not called yet (`reserve`)
        self.pages = {"created": [], "updated": [], "proposed": [], "skipped": []}
        self.failures: list[str] = []
        self.limit_hit: str | None = None
        self.wrote, self.changed = False, False
        self.reused = False
        self.empty_reason: str | None = None
        self.docs, self.waiting = {}, {}
        self.crew_view: dict | None = None  # the sub-workers of the last parallel steps, as they ended
        self.settings = subwork.load_settings()  # 설정 › 에이전트: 병렬 일꾼 수, 깊이 (read once per run)

    def skipped(self, page: str | None, reason: str) -> None:
        self.pages["skipped"].append({"page": page or "", "reason": short(reason)})

    def progress(self, step: str, done: int, total: int) -> None:
        self.entry.step, self.entry.done, self.entry.total = step, done, total

    async def checkpoint(self) -> None:
        """The sync publishes a different file. Save under the normal edit lock, even during a build."""
        if self.entry.stop:
            raise Stopped()
        if shutil.disk_usage(self.project.root).free < MIN_FREE:
            raise sched.SchedError("디스크에 남은 공간이 거의 없어 멈췄습니다.", 409, "disk")

    def reserve(self) -> None:
        """A parallel step about to start holds the first call it will make, in the order of the plan: which
        pages a run's call budget reaches does not depend on which worker happens to call first."""
        if self.calls + self.reserved >= self.job["budget"]["calls_run"]:
            raise BudgetReached("한 번에 모델을 부를 수 있는 횟수에 닿았습니다. 남은 일은 다음 실행에서 합니다.")
        self.reserved += 1
        _RESERVED.set(True)

    def release(self) -> None:
        if _RESERVED.get():
            _RESERVED.set(False)
            self.reserved -= 1

    def count_call(self) -> None:
        """One model call against every budget; BudgetReached names the one that is used up."""
        self.release()  # a step's first call: it held its place, so it is not counted against itself
        budget, state = self.job["budget"], sched.state_of(self.project, self.job["id"])
        day = state["calls_day"] if state["day"] == today() else 0
        if self.calls + self.reserved >= budget["calls_run"]:
            raise BudgetReached("한 번에 모델을 부를 수 있는 횟수에 닿았습니다. 남은 일은 다음 실행에서 합니다.")
        if day >= budget["calls_day"]:
            raise BudgetReached("이 작업의 하루 모델 호출 한도에 닿았습니다. 남은 일은 내일 이어서 합니다.")
        if sched.calls_today_all(today()) >= sched.settings()["calls_day_all"]:
            raise BudgetReached("이 PC의 하루 모델 호출 한도에 닿았습니다. 남은 일은 내일 이어서 합니다.")
        if self.chars // 2 >= budget["out_tokens_run"]:  # an estimate: connections do not report tokens of a call
            raise BudgetReached(CEILING)
        self.calls += 1
        sched.update_state(self.project, self.job["id"], day=today(), calls_day=day + 1)
        sched.count_call_all(today())

    async def model(self, purpose: str, prompt: str) -> str:
        await self.checkpoint()
        self.count_call()
        prompt = document_language.told(prompt)
        try:
            reply = await sched_model.run_model(self.ctx, self.job, purpose, prompt, project=self.project,
                                                choice=self.choice)
        except backends.Cut as cut:
            self.chars += len(cut.partial or "")
            raise
        self.chars += len(reply)
        return reply


class Engine:
    def __init__(self, ctx):
        self.ctx = ctx
        self.entries: dict[tuple[str, str], Entry] = {}
        self.closing = False

    # --- what runs -------------------------------------------------------------------------------------

    def listing(self) -> list[Entry]:
        return list(self.entries.values())

    def may_go(self, entry: Entry, hub, project=None, job=None) -> bool:
        going = [e for e in self.entries.values() if e.executing]
        entry.waiting_for = (
            "백업이나 자료 이동이 끝나면 실행합니다." if hub.backup.get("running") or self.ctx.maintenance.get("moving") else
            "다른 예약 작업이 끝나기를 기다리고 있습니다." if len(going) >= JOBS_AT_ONCE or any(e.name == entry.name for e in going) else None)
        if not entry.waiting_for and hub.sync.get("running") and job and sched_answer.uses_warehouse(job):
            if not project.warehouse.is_file():
                entry.waiting_for = "첫 동기화로 자료가 준비되면 자동으로 실행합니다."
                entry.delayed = "첫 동기화로 자료가 준비될 때까지 대기했습니다."
            elif hub.sync.get("swapping"):
                entry.waiting_for = "새 자료를 반영한 뒤 바로 실행합니다."
        return entry.waiting_for is None

    def start(self, name: str, jid: str, trigger: str) -> str:
        """The run id of a new run of the job; SchedError 409 "running" when it waits or runs already."""
        if (name, jid) in self.entries:
            raise sched.SchedError("이미 실행 중입니다.", 409, "running")
        _, project, hub = self.ctx.open_named(name)
        job = sched.get(project, jid)
        rid = sched.new_id("r", 12, {r["id"] for r in sched.runs(project, jid)})
        entry = self.entries[name, jid] = Entry(name, jid, rid, trigger, job["name"])
        self.may_go(entry, hub, project, job)
        entry.task = asyncio.create_task(self.execute(entry, project, hub))
        entry.task.add_done_callback(lambda task: self.entries.pop((name, jid), None))
        return rid

    async def stop(self, name: str, jid: str) -> None:
        entry = self.entries.get((name, jid))
        if entry is None:
            return
        entry.stop = True
        entry.task.cancel()
        await asyncio.wait([entry.task], timeout=10)

    async def shutdown(self) -> None:
        self.closing = True
        tasks = [e.task for e in self.entries.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    # --- one run ---------------------------------------------------------------------------------------

    async def execute(self, entry: Entry, project, hub) -> None:
        run = None
        result, error = "failed", None
        try:
            try:
                job = sched.get(project, entry.jid)
                while not self.may_go(entry, hub, project, job):
                    await asyncio.sleep(WAIT_POLL)
                    job = sched.get(project, entry.jid)
                entry.executing, entry.started, entry.step = True, sched_when.stamp(sched_when.now()), "plan"
                try:
                    choice = sched_model.resolve(project, job)
                except sched_model.Refused as exc:
                    self.record_attempt(project, job, entry.trigger, "blocked", str(exc), entry.rid)
                    return
                run = Run(self, entry, project, hub, job, choice)
                sched.update_state(project, entry.jid, blocked=None,
                                   running={"id": entry.rid, "started": entry.started, "trigger": entry.trigger})
                # Keep source validation, excerpts, tools and answer hooks on one published revision.
                # web.run_ask reuses the snapshot and never re-enters the swap gate on a fallback read.
                pin = sched_answer.uses_warehouse(job) and project.warehouse.is_file()
                if pin:
                    # A swap can also publish a new sync-pin.json immediately after we get our old copy.
                    # Check both sides so its authorization cannot be borrowed for the previous folder.
                    await asyncio.to_thread(sched_answer.check_sources, project, job["inputs"]["sources"])
                async with (read_snapshot.use(project, hub) if pin else contextlib.nullcontext(project)) as source:
                    if pin and job["kind"] == "encyclopedia" and not sched_answer.mail_summary(job):
                        await asyncio.to_thread(sched_answer.check_sources, source, job["inputs"]["sources"])
                    run.project = source
                    result, error = await self.go(run)
            except asyncio.CancelledError:
                if self.closing or run is None and not entry.stop:
                    raise  # the next start takes back what was cut off
                asyncio.current_task().uncancel()
                result, error = "stopped", None
            except Stopped:
                result, error = "stopped", None
            except sched_model.Limited as exc:
                result, error = "limit", short(exc)
            except BudgetReached as exc:
                result, error = "limit", short(exc)
            except sched.SchedError as exc:
                if exc.code == "not_found":
                    return  # deleted while it waited
                result, error = "failed", short(exc.message)
            except (Exception, SystemExit) as exc:
                traceback.print_exc()
                result, error = "failed", short(exc)
            await self.finish(entry, project, hub, run, result, error)
        except sched.SchedError:
            pass  # the job was deleted while it ran

    def record_attempt(self, project, job: dict, trigger: str, result: str, reason: str, rid=None) -> None:
        """A slot skipped or refused before a model call. Never count it as a crash or spend its budget."""
        jid = job["id"]
        rid = rid or sched.new_id("r", 12, {r["id"] for r in sched.runs(project, jid)})
        now = sched_when.now()
        stamp = sched_when.stamp(now)
        sched.save_run(project, {"id": rid, "job": jid, "started": stamp, "ended": stamp, "trigger": trigger,
                                 "result": result, "word": WORDS[result], "calls": 0, "tokens": None,
                                 "pages": {"created": [], "updated": [], "proposed": [], "skipped": []},
                                 "error": short(reason), "undone": False, "can_undo": False})
        changes = {"last_run": {"id": rid, "at": stamp, "result": result},
                   "blocked": short(reason) if result == "blocked" else None}
        if trigger != "manual":
            due = sched_when.next_due(job["when"], now)
            changes.update(next_due=due and sched_when.stamp(due), catching=False)
        sched.update_state(project, jid, **changes)

    async def go(self, run: Run) -> tuple[str, str | None]:
        kind = sched.KINDS[run.job["kind"]]
        # Older versions defaulted to encyclopedia, whose document index excludes mail.
        # Keep its input and review permissions, even when the answer uses the mail reader.
        if sched_answer.mail_summary(run.job):
            kind = sched.KINDS["ask"]
        items = await kind.plan(run)
        if kind.parallel and len(items) > 1:
            await self.together(run, kind, items)
        else:
            for number, item in enumerate(items):
                await run.checkpoint()
                run.progress("write", number, len(items))
                await kind.step(run, item)
        made = run.pages["created"] or run.pages["updated"] or run.pages["proposed"]
        first = short(run.failures[0]) if run.failures else None
        if run.limit_hit:
            return "limit", run.limit_hit
        if run.failures and not made:
            return "failed", first
        if run.failures:
            return "partial", first
        if not items and not run.changed:
            return "nothing", run.empty_reason
        return "ok", None

    async def together(self, run: Run, kind, items: list) -> None:
        """The steps of a parallel kind by sub-workers: `병렬 일꾼 수` at a time, every model call through the run
        queue (background priority) and the run's own budgets (`count_call` is synchronous, so workers never pass
        a ceiling together). A step that fails is recorded by the kind; a budget reached stops the steps not
        started; 중지 cancels every worker. The pages are listed in the order of the plan, not of finishing."""
        order = {id(item): n for n, item in enumerate(items)}
        total = getattr(self.ctx.slots, "total", None)
        crew = subwork.Crew(workers=subwork.workers(run.settings, total() if callable(total) else None),
                            on_change=lambda: run.progress("write", crew_done(), len(items)))
        ending: list[BaseException] = []  # what ends the whole run: a rate limit, 중지, a full disk
        run.entry.crew = crew

        def crew_done() -> int:
            return sum(1 for s in crew.statuses if s.state in ("done", "failed", "skipped", "stopped"))

        async def work(item: subwork.Item, _crew) -> None:
            run.reserve()  # before any await: the budget reaches the pages in the order of the plan
            try:
                await run.checkpoint()
                await kind.step(run, item.data)
            except (sched_model.Limited, Stopped, sched.SchedError) as exc:
                ending.append(exc)
                crew.stop()
                raise
            finally:
                run.release()

        work_items = [subwork.Item(f"i{order[id(item)]}", label_of(item), item) for item in items]
        try:
            outcome = await crew.run(work_items, work)
        finally:
            run.entry.crew = None
            run.crew_view = crew.view()
        if ending:
            raise ending[0]
        for item in items:  # a step that raised what the kind does not catch: that page failed, the others went on
            if (reason := outcome.failed.get(f"i{order[id(item)]}")) is not None:
                run.skipped(label_of(item), reason)
                run.failures.append(reason)
        rank = {label_of(item): n for n, item in enumerate(items)}
        for key in ("created", "updated", "proposed"):
            run.pages[key].sort(key=lambda name: rank.get(name, len(rank)))
        run.pages["skipped"].sort(key=lambda item: rank.get(item["page"], -1))
        if outcome.limit and not run.limit_hit:
            raise BudgetReached(next((s.error for s in crew.statuses if s.error), CEILING))

    async def finish(self, entry: Entry, project, hub, run: Run | None, result: str, error: str | None) -> None:
        job = sched.get(project, entry.jid)
        state = sched.state_of(project, entry.jid)
        wrote = run is not None and run.wrote
        pages = run.pages if run else {"created": [], "updated": [], "proposed": [], "skipped": []}
        record = {"id": entry.rid, "job": entry.jid, "started": entry.started or sched_when.stamp(sched_when.now()),
                  "ended": sched_when.stamp(sched_when.now()), "trigger": entry.trigger, "result": result,
                  "word": WORDS[result], "calls": run.calls if run else 0, "tokens": None, "pages": pages,
                  "error": error, "undone": False, "delay": entry.delayed,
                  "reused": bool(run and run.reused),
                  "can_undo": any(sched.journal_read(project, entry.rid))}
        if run and run.mail is not None:
            record["mail"] = run.mail
        if run and run.chat_id:
            record["chat_id"] = run.chat_id
        sched.save_run(project, record)
        self._finish_state(project, job, state, record)
        if wrote:
            with contextlib.suppress(Exception):
                async with hub.edit:
                    sched_wiki.after_writes(project)
                    if hub.sync.get("running"):
                        worksync.enqueue(project, "wiki_index", "위키 검색 색인 갱신", "")
                if catch_up := getattr(self.ctx, "catch_up_wiki", None):
                    await catch_up(project, hub)

    @staticmethod
    def _finish_state(project, job: dict, state: dict, record: dict) -> dict:
        result, error = record["result"], record["error"]
        fails, paused = state["fails"], state["paused"]
        if result == "failed":
            fails += 1
            if fails >= PAUSE_AFTER:
                paused = f"{PAUSE_AFTER}번 연속 실패해 멈췄습니다. {error or ''}".strip()
        elif result in ("ok", "nothing", "partial"):
            fails, paused = 0, None
        # A manual run can span the scheduled time. Leave that slot for the clock to decide.
        manual = record["trigger"] == "manual"
        ended = sched_when.parse(record["ended"]) or sched_when.now()
        due = sched_when.parse(state["next_due"])
        if not manual and (due is None or due <= ended):
            due = sched_when.next_due(job["when"], ended)
        return sched.update_state(project, job["id"], running=None, fails=fails, paused=paused, blocked=None,
                                  next_due=due and sched_when.stamp(due), catching=manual and state["catching"],
                                  last_run={"id": record["id"], "at": record["ended"], "result": result})

    # --- the clock --------------------------------------------------------------------------------------

    def projects(self):
        try:
            names = self.ctx.project_names()
        except OSError:
            # A temporarily unavailable workspace must not end the scheduler task.
            traceback.print_exc()
            return
        for name in names:
            try:
                if not (sched.folder(Project(self.ctx.workspace / name)) / "jobs.json").is_file():
                    continue  # opening a project records its version (backup.on_open)
                yield self.ctx.open_named(name)
            except (Exception, SystemExit):
                traceback.print_exc()

    @staticmethod
    def missing_due(project, job, moment):
        """A job definition can survive without its clock state. Rebuild from the last consumed slot."""
        if job["when"]["every"] == "off":
            return None
        anchor = sched_when.parse(job.get("created")) or moment
        for record in sched.runs(project, job["id"]):
            if record.get("trigger") in ("schedule", "catch_up"):
                ended = sched_when.parse(record.get("ended"))
                if ended and ended > anchor:
                    anchor = ended
        return sched_when.next_due(job["when"], anchor)

    def _restore_state(self, project, job: dict) -> tuple[dict, bool]:
        """No task is live. A saved result is final even if the app exited before its clock update."""
        state = sched.state_of(project, job["id"])
        running = state["running"]
        if not running:
            return state, False
        for record in sched.runs(project, job["id"]):
            if record["id"] == running["id"] and record.get("result") != "interrupted":
                return self._finish_state(project, job, state, record), False
        self.interrupted(project, job, running)
        return sched.state_of(project, job["id"]), True

    def recover(self) -> None:
        """At start: runs cut off by the program ending are taken back, recorded as 중단됨 and due again;
        then what was missed while askdb was off is spaced out (`sched_when.at_start`)."""
        started, catching = sched_when.now(), 0
        for name, project, _ in self.projects():
            for job in sched.jobs(project):
                try:
                    state, cut = self._restore_state(project, job)
                    if not job["enabled"] or state["paused"] or job["when"]["every"] == "off":
                        continue
                    previous = sched_when.parse(state["next_due"])
                    if previous and state["catching"] and not cut:
                        continue  # repeated restarts must not push the same catch-up back indefinitely
                    previous = previous or self.missing_due(project, job, started)
                    due, late = sched_when.at_start(job["when"], previous, started, catching, interrupted=cut)
                    if previous and due != previous and not late:
                        self.record_attempt(project, job, "schedule", "missed",
                                            f"{previous:%Y-%m-%d %H:%M}에 askdb가 꺼져 있었고 놓친 실행 보충이 꺼져 있습니다.")
                        continue
                    catching += late
                    sched.update_state(project, job["id"], next_due=due and sched_when.stamp(due),
                                       catching=late)
                except (Exception, SystemExit):
                    traceback.print_exc()

    def interrupted(self, project, job: dict, running: dict) -> None:
        rid, jid = running["id"], job["id"]
        sched_wiki.recover(project, jid, rid)
        record = {"id": rid, "job": jid, "started": running["started"], "ended": sched_when.stamp(sched_when.now()),
                  "trigger": running["trigger"], "result": "interrupted", "word": WORDS["interrupted"], "calls": 0,
                  "tokens": None, "pages": {"created": [], "updated": [], "proposed": [], "skipped": []},
                  "error": "실행 중에 askdb가 꺼졌습니다. 다시 실행합니다.", "undone": False,
                  "can_undo": any(line["done"] for line in sched.journal_read(project, rid))}
        sched.save_run(project, record)
        sched.update_state(project, jid, running=None, next_due=sched_when.stamp(sched_when.now() - dt.timedelta(seconds=1)),
                           last_run={"id": rid, "at": record["ended"], "result": "interrupted"})

    def pass_once(self) -> None:
        """Start a task for every job that is due."""
        moment = sched_when.now()
        for name, project, _ in self.projects():
            for job in sched.jobs(project):
                try:
                    if (name, job["id"]) in self.entries or not job["enabled"]:
                        continue
                    # A project on an offline disk might not have been visible on startup.
                    state, cut = self._restore_state(project, job)
                    if state["paused"]:
                        continue
                    saved = sched_when.parse(state["next_due"])
                    due = saved or self.missing_due(project, job, moment)
                    catching = cut or state["catching"]
                    what, after = sched_when.decide(job["when"], due, moment, catching)
                    if (due and after != due and not job["when"]["catch_up"] and
                            sched_when.overdue_long(job["when"], due, moment)):
                        self.record_attempt(project, job, "schedule", "missed",
                                            f"{due:%Y-%m-%d %H:%M}에 예약 확인이 지연됐습니다. 절전 또는 앱 상태를 확인하세요. 놓친 실행 보충이 꺼져 있습니다.")
                        continue
                    if after != saved or cut:
                        sched.update_state(project, job["id"], next_due=after and sched_when.stamp(after), catching=catching)
                    if what == "run":
                        late = catching or sched_when.overdue_long(job["when"], due, moment)
                        self.start(name, job["id"], "catch_up" if late else "schedule")
                except (Exception, SystemExit):
                    traceback.print_exc()

    async def clock(self) -> None:
        while True:
            if not self.ctx.maintenance.get("moving"):
                self.pass_once()
            await asyncio.sleep(PASS)

    # --- what the screen is told ------------------------------------------------------------------------

    def view(self, name: str, project, job: dict) -> dict:
        """The job with its `status` (contract `JobView`)."""
        jid, moment = job["id"], sched_when.now()
        state = sched.state_of(project, jid)
        entry = self.entries.get((name, jid))
        waiting = sum(1 for _ in sched.proposals(project, jid))
        records = sched.runs(project, jid)
        last = records[0] if records else None
        reason = state["paused"] or state["blocked"]
        word = ("실행 중" if entry and entry.executing else "대기" if entry else "꺼짐" if not job["enabled"]
                else "멈춤" if reason else "실패" if last and last["result"] == "failed"
                else "제안 있음" if waiting else "대기")
        kind = ("running" if entry and entry.executing else "waiting" if entry else "idle" if not job["enabled"]
                else "paused" if reason else "failed" if last and last["result"] == "failed"
                else "proposals" if waiting else "idle")
        if state["blocked"] and not state["paused"] and job["enabled"] and not entry:
            word, kind = WORDS["blocked"], "blocked"
        if entry:
            reason = entry.waiting_for
        elif not reason and last and last["result"] in ("failed", "limit", "missed", "partial", "nothing"):
            reason = last["error"]
        note = "꺼짐" if not job["enabled"] else "멈춰 있습니다" if state["paused"] else ""
        off = job["when"]["every"] == "off"
        due = sched_when.parse(state["next_due"])
        if not off and due is None and not note:
            due = sched_when.next_due(job["when"], moment)
        due = None if off or not job["enabled"] or state["paused"] else due
        if entry and due and due <= moment:
            due = None  # the current slot is already queued
        line = sched_when.line(job["when"], sched_when.parse(last["ended"]) if last else None,
                               last["word"] if last else "", due, moment, note)
        running = None
        if entry and entry.executing:
            running = {"run": entry.rid, "step": entry.step, "done": entry.done, "total": entry.total,
                       "workers": entry.crew.view() if entry.crew else None}
        return {**job, "status": {
            "estimate": estimate_of(job), "catching": bool(due and state["catching"]),
            "state": kind, "word": word, "line": line, "reason": reason,
            "next_due": due and due.astimezone().isoformat(timespec="seconds"),
            "last_run": last and {"id": last["id"], "at": sched_when.aware(last["ended"]), "result": last["result"],
                                  "word": last["word"], "chat_id": last.get("chat_id"),
                                  "reused": last.get("reused", False),
                                  **({"mail": last["mail"]} if "mail" in last else {}),
                                  "wiki_page": (last["pages"]["created"][0] if not last.get("undone")
                                                and last.get("pages", {}).get("created") else None)},
            "proposals": waiting, "running": running}}


def estimate_of(job: dict) -> str | None:
    """Before a run of a parallel kind: the most it may do (pages and calls are not known until it plans)."""
    kind = sched.KINDS.get(job["kind"])
    if kind is None or not kind.parallel or sched_answer.mail_summary(job):
        return None
    settings = subwork.load_settings()
    per = 3 if subwork.deep(settings) else 1  # 깊게: a review and maybe a rewrite per page
    shown = subwork.estimate(job["budget"]["pages_run"], per, subwork.workers(settings), fixed=1)
    calls = min(shown["calls"], job["budget"]["calls_run"])
    return (f"한 번 실행에 최대 문서 {shown['items']}개 · 일꾼 {shown['workers']}명 · 모델 호출 최대 {calls}회"
            f"(깊이: {subwork.DEPTH_WORDS[settings['depth']]}). {subwork.COST_NOTE}")


def label_of(item) -> str:
    """A step as the run's page lists name it (the encyclopedia's ops carry their page)."""
    if isinstance(item, dict) and isinstance(item.get("rel"), str):
        return sched_wiki.label(item["rel"])
    return str(item)


# --- the kind `ask` (§4.6) ----------------------------------------------------------------------------

def chat_store(project, hub) -> chats.ChatStore:
    if hub.store is None:
        hub.store = chats.ChatStore(project)
        with contextlib.suppress(Exception):
            hub.store.recover_running()
    return hub.store


def chat_folders(store: chats.ChatStore) -> list[dict]:
    folders = {n["id"]: n for n in store.tree()[1] if n["type"] == "folder"}
    rows = []
    for fid, node in folders.items():
        path = [node["title"]]
        parent = node["parent"]
        while parent in folders and len(path) < chats.MAX_DEPTH:
            path.append(folders[parent]["title"])
            parent = folders[parent]["parent"]
        rows.append({"id": fid, "title": node["title"], "path": " / ".join(reversed(path))})
    return sorted(rows, key=lambda r: (r["path"].casefold(), r["id"]))


def destination(nodes: dict, job: dict) -> str | None:
    """Follow a picked folder across renames and moves. Never redirect a missing destination."""
    wanted = job["target"]["chat_folder"]
    folder = job["target"].get("chat_folder_id")
    if folder:
        if nodes.get(folder, {}).get("type") != "folder":
            raise sched.SchedError("저장할 대화 폴더를 찾을 수 없습니다. 폴더를 다시 선택하세요.")
    else:
        matches = [n["id"] for n in nodes.values()
                   if n["type"] == "folder" and n["parent"] is None and n["title"] == wanted]
        if len(matches) > 1:
            raise sched.SchedError("이름이 같은 대화 폴더가 여러 개입니다. 목록에서 폴더를 선택하세요.")
        folder = matches[0] if matches else None
    return folder


def chat_for(store: chats.ChatStore, job: dict, state: dict) -> str:
    nodes = {n["id"]: n for n in store.tree()[1]}
    folder = destination(nodes, job) or store.create("folder", None, job["target"]["chat_folder"])["id"]
    if job["same_chat"] and state["chats"] and state.get("chat_version", 1) == job["text_version"]:
        node = nodes.get(state["chats"][-1])
        if node and node["type"] == "chat" and node["count"] < chats.MAX_ENTRIES and node["parent"] == folder:
            return node["id"]
    title = f"{job['name']} {sched_when.now():%Y-%m-%d %H:%M}"
    return store.create("chat", folder, title)["id"]


def remember_chat(run: Run, cid: str) -> None:
    state = sched.state_of(run.project, run.job["id"])
    sched.update_state(run.project, run.job["id"], chats=[*(c for c in state["chats"] if c != cid), cid],
                       chat_version=run.job["text_version"])
    run.chat_id = cid


async def drop_old_chats(run: Run, store) -> None:
    state = sched.state_of(run.project, run.job["id"])
    held = state["chats"]
    for cid in held[:-run.job["keep"]]:
        try:
            removed = store.delete(cid, set(run.hub.asks))
        except chats.ChatError as exc:
            if exc.code == "busy":
                continue
            removed = []  # already gone
        if removed and await asyncio.to_thread(share.drop_chats, run.project, removed):
            if sharing := run.ctx.app_state.get("sharing"):
                await sharing.apply()
        held = [c for c in held if c != cid]
    sched.update_state(run.project, run.job["id"], chats=held)


async def ask_plan(run: Run) -> list:
    run.changed = True
    return [None]


async def _answer(run: Run, store, extra, peers) -> dict | None:
    ctx, project, hub, job = run.ctx, run.project, run.hub, run.job
    # Do not create an empty chat or include a user's unrelated messages as context.
    cid = run.rid
    run.count_call()
    run.progress("write", 0, 1)
    choice = run.choice
    key = f"{choice.backend}|{choice.model or 'default'}" + (f"#{choice.variant}" if choice.variant else "")
    plain = run.mail is not None or not project.warehouse.is_file()
    if plain and not project.warehouse.is_file():
        # There is no DB for hooks to narrow on a first sync. Plain runs have no tools.
        extra.only = None
    ask = ctx.new_ask(uuid.uuid4().hex[:8], cid, job["instruction"], 0, key, store.estimate(key),
                      None, entry={"job": job["id"], **({"from_peer": peers} if peers else {})},
                      extra=extra, plain=plain,
                      scheduled_result={}, connection=choice.backend, purpose=sched_model.PURPOSE)
    hub.asks[cid] = ask
    ask.task = asyncio.create_task(ctx.run_ask(project, hub, ask, choice, ctx.slots, ctx.answer_hooks))
    ask.task.add_done_callback(lambda task: task.cancelled() and hub.asks.get(cid) is ask and hub.asks.pop(cid))
    try:
        await asyncio.wait([ask.task])
    except asyncio.CancelledError:
        ask.stop()
        await asyncio.wait([ask.task], timeout=10)
        raise
    entry = ask.scheduled_result
    error = entry.get("error") if entry else "답을 저장하지 못했습니다."
    if not error and entry.get("clarification"):
        error = "추가 확인이 필요합니다. 기간과 자료를 작업 지시에 명시하세요."
    if not error and not (entry.get("text") or "").strip():
        error = "답변이 비어 있습니다. 선택한 자료와 동기화 상태를 확인하세요."
    if error:
        if sched_model.limited(error):
            raise sched_model.Limited(error)
        run.failures.append(error)
        return None
    return entry


async def ask_step(run: Run, _) -> None:
    """One question through the app's own answer path (`web.run_ask`: read-only, with the answer hooks),
    marked as `sched` and never as a click."""
    project, hub, job = run.project, run.hub, run.job
    extra, peers, mail = await asyncio.to_thread(sched_answer.context, project, job)
    if mail is not None:
        run.mail = sched_answer.counts(mail)
        sched_answer.check_mail(mail)
    await run.checkpoint()
    store = chat_store(project, hub)
    note = bool(job["target"]["wiki_folder"])
    if not note:
        destination({n["id"]: n for n in store.tree()[1]}, job)
    if mail is not None and not mail["total"]:
        # Record an actual empty interval. Do not let a model fill it from older search hits.
        entry = {"id": uuid.uuid4().hex[:8], "question": job["instruction"], "job": job["id"],
                 "at": sched_when.stamp(sched_when.now()), "error": None, "text": "", "sources": [],
                 "tokens": {"in": 0, "out": 0}, "queries": [], "assumptions": [], "seconds": 0}
    else:
        entry = await _answer(run, store, extra, peers)
        if entry is None:
            return
    if mail is not None:
        entry["text"] = sched_answer.mail_text(mail, entry["text"])
        # Retain the summary and its references, never a second raw copy in a digest or language log.
        entry.update(digest=None, koguard={}, queries=[], sources=[], result=None, sql=None, chart=None,
                     assumptions=[], followups=[], mail_summary=run.mail)
    await run.checkpoint()
    if note:
        async with hub.edit:
            sched_answer.save_note(run, entry)
    else:
        while True:
            cid = chat_for(store, job, sched.state_of(project, job["id"]))
            if cid not in hub.asks:
                break
            await asyncio.sleep(WAIT_POLL)
            await run.checkpoint()
        store.append(cid, entry)
        remember_chat(run, cid)
        await drop_old_chats(run, store)


sched.register("ask", sched.Kind("질문·요약 자동 저장", ask_plan, ask_step, sched_wiki.undo))

from . import sched_digest  # noqa: E402,F401  (registers the kind `digest`)
