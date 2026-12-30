"""Web server: 딥리서치 routes. `ctx` is built by `web.create_app`.

Each run holds one warehouse snapshot until it ends or pauses. Its sub-questions and writing calls
take individual places in the model queue at background priority, without re-entering the sync gate.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import time
import traceback
import uuid

from starlette.responses import Response
from starlette.routing import Route

from . import agent, apps, autopilot, chats, research, runq, web_connections, web_wiki_chat, wiki, wiki_send
from . import read_snapshot, report_layout, research_plan as rp, visuals, writing_styles
from .research import ResearchError

_SEEN: dict = {}  # state.json path -> (mtime_ns, the few fields the side tree needs): a file is read again only when it changed
_MARK_FIELDS = ("chat", "status", "owner", "heartbeat", "started_at")
_MARKED = ("running", "planning", "elsewhere", "clarifying", "waiting_plan")  # live, or waiting for the person


def _read_state(path) -> dict:
    """The fields of one research's state.json that its mark needs ({} when it cannot be read)."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: state.get(name) for name in _MARK_FIELDS} if isinstance(state, dict) else {}


MAX_RUNNING = 3  # researches running at once over all projects (each also holds answer slots)
MAX_QUESTION = 4000


def routes(ctx) -> list:
    def state_of(hub) -> dict:
        if not isinstance(getattr(hub, "research", None), dict):
            hub.research = {}
        hub.research.setdefault("tasks", {})
        hub.research.setdefault("engines", {})  # rid -> the Engine of a running research (skip, retry, 바로 쓰기)
        return hub.research

    def running(hub, rid: str) -> bool:
        task = state_of(hub)["tasks"].get(rid)
        return task is not None and not task.done()

    def refused(exc: ResearchError):
        return ctx.ApiError(exc.status, exc.message, exc.code)

    def view(project, hub, rid: str) -> dict:
        try:
            active = running(hub, rid)
            shown = research.view(project, rid, active)
            # The engine writes waiting_plan / done before releasing its read snapshot.
            # Keep polling until idle() can accept the very next click.
            if active and shown["status"] not in ("planning", "running"):
                planning = shown["status"] in ("clarifying", "waiting_plan")
                pending = "planning" if planning else "running"
                shown.update(status=pending, status_label=research.STATUS_WORDS[pending],
                             phase_label="조사 자료 정리 중", last_activity="조사 자료 정리 중")
            engine = state_of(hub)["engines"].get(rid)
            if active and engine is None and hub.sync.get("running") and not project.warehouse.is_file():
                shown.update(waiting_for_sync=True, phase_label="첫 동기화 대기 중")
            if engine and shown.get("workers"):
                shown["workers"] = engine.with_parallel(shown["workers"])
                shown["parallel"] = shown["workers"]["parallel"]
            return shown
        except ResearchError as exc:
            raise refused(exc) from None

    def owned(project, rid: str, chat: str | None = None) -> research.Store:
        try:
            store = research.Store(project, rid).must_exist()
        except ResearchError as exc:
            raise refused(exc) from None
        return store

    def idle(project, hub, rid: str) -> dict:
        """The state of a research no one runs now; 409 while this app or the command line runs it."""
        if running(hub, rid):
            raise ctx.ApiError(409, "이 조사는 진행 중입니다. 먼저 중지하세요.", "busy")
        shown = research.view(project, rid, False)
        if shown["status"] == "elsewhere":
            raise ctx.ApiError(409, "다른 곳(명령줄)에서 진행 중인 조사입니다.", "busy")
        return shown

    def place():
        """A ticket of the research's connection, behind a person's questions."""
        return ctx.slots.ticket(research.connection("research").backend, priority=runq.BACKGROUND)

    class Gate:
        """One queue ticket per sub-question, all for the same research connection."""

        def __init__(self):
            self.held: list[runq.Ticket] = []  # alike: whichever is given back

        async def __aenter__(self):
            ticket = place()
            await ctx.slots.wait(ticket)
            self.held.append(ticket)
            return self

        async def __aexit__(self, *exc):
            ctx.slots.give_back(self.held.pop())
            return False

    def capacity(connection) -> dict:
        """The run queue as a research's '지금 N개 진행 (…)' explains it."""
        total, own = max(1, ctx.slots.total()), ctx.slots.limit(connection)
        held = ctx.slots.held()
        workers = sum(engine.inflight for hub in ctx.hubs.values() for engine in state_of(hub)["engines"].values())
        return {"total": total, "connection": own if own < total else None, "others": max(0, held - workers),
                "free": max(0, total - held)}

    @contextlib.asynccontextmanager
    async def writing():
        """The place of a worker's writing or checking call (it reads no warehouse)."""
        ticket = place()
        await ctx.slots.wait(ticket)
        try:
            yield
        finally:
            ctx.slots.give_back(ticket)

    def chat_extra(project, node: dict):
        """The chat's scope, as a question of the chat has it (web_cats.scope_hook)."""
        scope = node.get("scope") or []
        if not scope:
            return None
        from .web_cats import resolve_scope

        try:
            only, labels = resolve_scope(project, scope)
        except LookupError as exc:
            raise ctx.ApiError(409, str(exc), "empty_scope") from None
        return agent.Extra(only=only, notes=[agent.scope_note(only, labels)])

    def posted(project, hub):
        def on_done(store: research.Store, state: dict, report: str) -> str | None:
            """The report as an entry of its chat, so that it reads, exports and is followed up as an answer."""
            cid = state.get("chat")
            if not cid or hub.store is None:
                return None
            from .web import MAX_ROWS

            shown = research.first_chart(project, store.id)
            if state.get("embedded_visuals"):
                shown.pop("chart", None)
                from . import visual_plan
                if visual_plan.result_is_secret(shown):
                    shown = {}
            if shown.get("result") and len(shown["result"]["rows"]) > MAX_ROWS:
                shown["result"] = {**shown["result"], "rows": shown["result"]["rows"][:MAX_ROWS], "truncated": True}
            tokens = state.get("tokens") or [0, 0]
            eid = uuid.uuid4().hex[:8]
            entry = {"id": eid, "question": state["question"], "at": dt.datetime.now().isoformat(timespec="seconds"),
                     "text": report, "assumptions": [], "clarification": None, "sql": shown.get("sql"),
                     "result": shown.get("result"), "chart": shown.get("chart"), "queries": [],
                     "tokens": {"in": tokens[0], "out": tokens[1]}, "artifact": None, "error": None,
                     "backend": state.get("backend") or "", "model": state.get("model") or "",
                     "connection": state.get("connection"), "effort": state.get("effort"),
                     "seconds": state.get("seconds", 0.0), "digest": research.digest(report), "sources": [],
                     **({"timing": {"line": f"시간 내역: {state['perf'].get('line') or ''}", "steps": [],
                                    "perf": state["perf"]}} if isinstance(state.get("perf"), dict) else {}),
                     "research": store.id, "report_layout": report_layout.view(report, state.get("numbered", True))}
            if model := state.get("writing_style"):
                entry.update(writing_styles.annotated(model, report))
                displayed, _ = report_layout.restore_headings(report, model)
                entry["report_layout"] = report_layout.view(displayed, state.get("numbered", True))
            try:
                hub.store.append(cid, entry)
            except chats.ChatError:  # a deleted or full chat: the report stays in the research folder
                return None
            except Exception:
                traceback.print_exc()
                return None
            auto_send(project, hub, store, state, cid, entry, report)
            return eid
        return on_done

    def auto_send(project, hub, store, state, cid, entry, report) -> None:
        """딥리서치가 끝나면 위키에 자동 저장 (off unless set; a delegated run may ask for it with `wiki_auto`): the
        same note as 위키에 보내기 makes. A failure is kept on the entry, which offers to try again."""
        try:
            conf = wiki_send.settings(project)
            if not (conf["auto_research"] or state.get("wiki_auto") is True):
                return
            result = wiki_send.save(project, hub.store, cid, entry, folder=conf["auto_folder"], report=report,
                                    sources=store.ledger().listed(), project_id=project.root.name)
            hub.wiki_saved = time.monotonic()
            hub.store.update_entry(cid, entry["id"], {"wiki_sent": wiki_send.remembered(result)})
        except Exception as exc:  # the report is in the chat whatever happens here
            if not isinstance(exc, wiki.WikiError):
                traceback.print_exc()
            with contextlib.suppress(Exception):
                hub.store.update_entry(cid, entry["id"], {"wiki_sent_error": str(exc) or "위키에 저장하지 못했습니다."})
            return
        with contextlib.suppress(Exception):   # search and answers find it; a busy warehouse catches up later
            wiki.index(project)

    def launch(name: str, project, hub, rid: str, extra, *, choice) -> None:
        tasks, engines = state_of(hub)["tasks"], state_of(hub)["engines"]
        # Tie a new or resumed investigation to this import, not to any later retry.
        first = hub.sync if not project.warehouse.is_file() else None
        # Mark a retry active before taking the snapshot. Otherwise its first response can still
        # say "done" or "failed", and the browser stops polling for the new result.
        store = research.Store(project, rid)
        state = store.state()
        planning = first is not None or state["phase"] in ("clarify", "plan")
        activity = "첫 동기화가 끝나면 조사를 자동으로 시작합니다." if first is not None else "조사 자료를 준비하고 있습니다."
        store.save_state({**state, "status": "planning" if planning else "running", "owner": f"app:{id(ctx)}",
                          "heartbeat": research.now(), "error": None, "stop_reason": None, "last_activity": activity})

        async def go():
            # Never take a model slot or a reader while waiting for the first import to publish.
            if first is not None:
                while hub.sync is first and first.get("running") and not project.warehouse.is_file():
                    await asyncio.sleep(0.1)
                if not project.warehouse.is_file():
                    message = ("첫 동기화에서 조사할 근거 자료를 확보하지 못했습니다. "
                               "자료 화면에서 동기화 결과를 확인하고 다시 동기화한 뒤 ‘이어서 하기’를 누르세요.")
                    store.save_state({**store.state(), "status": "failed", "owner": None,
                                      "last_activity": message, "error": message})
                    return
            with apps.clicked():  # started by a person's press, as a question is
                # Answer against one version. Post the report and index the wiki in the live project.
                async with read_snapshot.use(project, hub) as snapshot:
                    engine = research.Engine(snapshot, rid, gate=Gate(), slot=writing, extra=extra,
                                             capacity=lambda: capacity(choice.backend), on_done=posted(project, hub),
                                             owner=f"app:{id(ctx)}", choice=choice)
                    engines[rid] = engine
                    try:
                        await engine.run()
                    finally:
                        engines.pop(rid, None)

        def finished(task):
            if tasks.get(rid) is not task:
                return
            tasks.pop(rid)
            if task.cancelled():
                # A stop while acquiring the snapshot comes before Engine.run can mark it stopped.
                state = store.state()
                if state.get("status") in ("planning", "running"):
                    store.save_state({**state, "owner": None, "status": "stopped",
                                      "stop_reason": "중지했습니다.", "last_activity": "중지했습니다."})

        task = asyncio.create_task(go())
        tasks[rid] = task
        task.add_done_callback(finished)

    def total_running() -> int:
        return sum(1 for hub in ctx.hubs.values() for task in state_of(hub)["tasks"].values() if not task.done())

    def not_plain(node: dict) -> None:
        if node.get("mode") == "plain":  # 일반 대화 says no registered data is used
            raise ctx.ApiError(409, "일반 대화에서는 딥리서치를 쓸 수 없습니다. 자료 질문으로 바꾼 뒤 하세요.", "plain_chat")

    def can_start(project, hub, node: dict, *, data=None, saved=None):
        not_plain(node)
        try:
            if data is not None:
                web_connections.check_wanted(data)
            choice = research.select_choice(project, node, data, saved)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_choice") from None
        except ResearchError as exc:
            raise refused(exc) from None
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 조사할 수 없습니다.", "busy")
        if not hub.sync.get("running") and not project.warehouse.is_file():
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        if node["count"] >= chats.MAX_ENTRIES:
            raise ctx.ApiError(409, chats.FULL, "too_long")
        if total_running() >= MAX_RUNNING:
            raise ctx.ApiError(409, f"딥리서치는 동시에 {MAX_RUNNING}개까지 진행합니다. 진행 중인 조사가 끝난 뒤 다시 하세요.",
                               "queue_full")
        return choice

    def chat_of(project, hub, store, cid) -> dict:
        if not isinstance(cid, str) or not chats.ID.fullmatch(cid):
            raise ctx.ApiError(404, "대화를 찾을 수 없습니다.", "not_found")
        return ctx.chat_node(store, cid)

    def modes_path(project):
        return research.folder(project) / "modes.json"

    def modes(project) -> dict:
        try:
            found = json.loads(modes_path(project).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: True for k, v in found.items() if v is True and chats.ID.fullmatch(str(k))} if isinstance(found, dict) else {}

    # -- routes

    @ctx.api
    async def list_items(request):
        _, project, hub, store = ctx.open_store(request)
        cid = request.query_params.get("chat")
        chat_of(project, hub, store, cid)
        # Polling one conversation should not parse other chats' ledgers or walk their files.
        ids = await ctx.blocking(research.list_ids, project, cid)
        items = []
        for rid in ids:
            shown = view(project, hub, rid)
            if shown["chat"] == cid:
                items.append(shown)
        return {"items": items, "mode": bool(modes(project).get(cid)), "settings": research.settings_view()}

    @ctx.api
    async def create(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        node = chat_of(project, hub, store, data.get("chat"))
        not_plain(node)
        question = data.get("question")
        question = question.strip() if isinstance(question, str) else ""
        if not 1 <= len(question) <= MAX_QUESTION:
            raise ctx.ApiError(400, f"질문은 1~{MAX_QUESTION}자여야 합니다.")
        for rid in await ctx.blocking(research.list_ids, project):
            if running(hub, rid) and research.Store(project, rid).state().get("chat") == node["id"]:
                raise ctx.ApiError(409, "이 대화에서 진행 중인 조사가 있습니다.", "busy")
        choice = can_start(project, hub, node, data=data)
        extra = chat_extra(project, node)
        # 알아서 다하기: as the request says, else the person's setting (off unless turned on)
        auto = data["autopilot"] if type(data.get("autopilot")) is bool else autopilot.load()["research"]
        try:
            model = writing_styles.resolve(project, node["id"], choice=data.get("writing_style"))
            made = research.new_store(project, node["id"], question, scope=node.get("scope"), autopilot=auto)
            research.save_choice(made, choice)
            updates = {}
            if writing_styles.instruction(model):
                updates["writing_style"] = model
            if chosen := visuals.required_of(node):
                updates["visual_required"] = chosen
            if updates:
                made.save_state({**made.state(), **updates})
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        except ResearchError as exc:
            raise refused(exc) from None
        store.name_from_question(node["id"], question)
        launch("", project, hub, made.id, extra, choice=choice)
        return {"research": view(project, hub, made.id)}, 202

    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        return {"research": view(project, hub, request.path_params["rid"])}

    @ctx.api
    async def clarify(request):
        data = await ctx.body(request)
        return await run_again(request, lambda project, rid: research.answer_clarify(
            project, rid, data.get("answers"), ctx.boolean(data, "skip", False)))

    @ctx.api
    async def edit_plan(request):
        _, project, hub = ctx.open_project(request)
        rid = request.path_params["rid"]
        owned(project, rid)
        idle(project, hub, rid)
        data = await ctx.body(request)
        try:
            research.edit_plan(project, rid, data.get("questions"))
        except ResearchError as exc:
            raise refused(exc) from None
        return {"research": view(project, hub, rid)}

    async def run_again(request, prepare) -> dict:
        _, project, hub, store = ctx.open_store(request)
        rid = request.path_params["rid"]
        investigation = owned(project, rid)
        idle(project, hub, rid)
        state = investigation.state()
        node = chat_of(project, hub, store, state.get("chat"))
        # Do not advance a plan or discard completed work when the saved connection is denied.
        choice = can_start(project, hub, node, saved=state.get("picked"))
        extra = chat_extra(project, node)
        try:
            prepare(project, rid)
        except ResearchError as exc:
            raise refused(exc) from None
        if "picked" not in state:  # Adopt the chat's choice when resuming older reports.
            research.save_choice(investigation, choice)
        launch("", project, hub, rid, extra, choice=choice)
        return {"research": view(project, hub, rid)}

    @ctx.api
    async def approve(request):
        return await run_again(request, research.approve)

    @ctx.api
    async def resume(request):
        def prepare(project, rid):
            shown = research.view(project, rid, False)
            if shown["status"] not in ("stopped", "interrupted", "limit", "failed"):
                raise ResearchError("멈춘 조사만 이어서 할 수 있습니다.", code="stale")
            return research.prepare_continue(project, rid)
        return await run_again(request, prepare)

    @ctx.api
    async def redo(request):
        qid = request.path_params["qid"]
        return await run_again(request, lambda project, rid: research.redo(project, rid, qid))

    @ctx.api
    async def stop(request):
        _, project, hub = ctx.open_project(request)
        rid = request.path_params["rid"]
        owned(project, rid)
        task = state_of(hub)["tasks"].get(rid)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(task), 10)
        return {"research": view(project, hub, rid)}

    def engine_of(hub, rid: str):
        engine = state_of(hub)["engines"].get(rid)
        return engine if engine is not None and running(hub, rid) else None

    @ctx.api
    async def write_now(request):
        """지금까지 모은 것으로 바로 쓰기: a running research stops investigating and writes; a stopped one goes on
        to the writing from what it found."""
        _, project, hub, store = ctx.open_store(request)
        rid = request.path_params["rid"]
        owned(project, rid)
        engine = engine_of(hub, rid)
        if engine is not None:
            engine.write_now_please()
            return {"research": view(project, hub, rid)}

        def prepare(project, rid):
            shown = research.view(project, rid, False)
            if shown["status"] not in ("stopped", "interrupted", "limit", "failed"):
                raise ResearchError("진행 중이거나 멈춘 조사에서만 바로 쓸 수 있습니다.", code="stale")
            state = research.prepare_continue(project, rid)
            state["write_now"] = True
            research.Store(project, rid).save_state(state)
            return state
        return await run_again(request, prepare)

    async def control(request, what: str) -> dict:
        _, project, hub = ctx.open_project(request)
        rid, qid = request.path_params["rid"], request.path_params["qid"]
        owned(project, rid)
        engine = engine_of(hub, rid)
        if engine is None:
            raise ctx.ApiError(409, "진행 중인 조사에서만 할 수 있습니다.", "stale")
        if not (engine.skip(qid) if what == "skip" else engine.retry(qid)):
            raise ctx.ApiError(409, "지금 조사 중인 하위 질문이 아닙니다.", "stale")
        await asyncio.sleep(0)
        return {"research": view(project, hub, rid)}

    @ctx.api
    async def skip_question(request):
        return await control(request, "skip")

    @ctx.api
    async def retry_question(request):
        return await control(request, "retry")

    @ctx.api
    async def diagnostic(request):
        """지금 상태 보내기: numbers and states only (no question, page or answer text), to paste to the developer."""
        _, project, hub = ctx.open_project(request)
        rid = request.path_params["rid"]
        store = owned(project, rid)
        engine = engine_of(hub, rid)
        if engine is not None:
            found = engine.diagnostic()
        else:
            state, plan = store.state(), store.plan()["questions"]
            found = {"askdb": "research-diagnostic", "at": research.now(), "phase": state.get("phase"),
                     "status": research.view(project, rid, False)["status"], "calls": state.get("calls"),
                     "questions": [{"id": q["id"], "status": q["status"], "sources": q.get("sources"),
                                    "error": (q.get("error") or "")[:120]} for q in plan],
                     "perf": {k: v for k, v in (state.get("perf") or {}).items() if k in ("wall_ms", "busy_ms", "line")}}
        found["version"] = __import__("askdb").__version__
        return {"text": json.dumps(found, ensure_ascii=False, indent=1), "data": found}

    @ctx.api
    async def remove(request):
        _, project, hub = ctx.open_project(request)
        rid = request.path_params["rid"]
        owned(project, rid)
        idle(project, hub, rid)
        await ctx.blocking(research.delete, project, rid)
        return {}

    @ctx.api
    async def ledger(request):
        _, project, _ = ctx.open_project(request)
        rid = request.path_params["rid"]
        owned(project, rid)
        return {"sources": await ctx.blocking(research.ledger_view, project, rid)}

    @ctx.api
    async def report(request):
        _, project, _ = ctx.open_project(request)
        store = owned(project, request.path_params["rid"])
        text = await ctx.blocking(store.report)
        if text is None:
            raise ctx.ApiError(404, "보고서가 아직 없습니다.", "not_found")
        fmt = request.query_params.get("format", "md")
        if fmt not in report_layout.MIME:
            raise ctx.ApiError(400, "지원하지 않는 보고서 형식입니다.")
        state = store.state()
        payload = await ctx.blocking(report_layout.export, text, state.get("numbered", True), fmt,
                                     state.get("writing_style"))
        return ctx.attachment(payload, report_layout.MIME[fmt], f"딥리서치-{store.id}.{fmt}")

    @ctx.api
    async def to_wiki(request):
        """위키에 보내기 of the report: a confirmed note made now (wiki_send), the same as the entry's own send.
        A report that is not in its chat (a deleted chat) is sent from the research folder."""
        name, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request) if await request.body() else {}
        rid = request.path_params["rid"]
        made = owned(project, rid)
        state = made.state()
        text, sources = await ctx.blocking(web_wiki_chat.research_parts, project, rid)
        if text is None:
            raise ctx.ApiError(409, "조사가 끝나 보고서가 나온 뒤 위키에 보낼 수 있습니다.", "not_ready")
        entry = None
        if state.get("chat") and state.get("entry"):
            with contextlib.suppress(chats.ChatError):
                entry = next((e for e in await ctx.blocking(store.entries, state["chat"])
                              if e.get("id") == state["entry"]), None)
        if entry is not None:
            return await web_wiki_chat.send_now(ctx, name, project, hub, store, state["chat"], entry, data,
                                                report=text, sources=sources)
        alone = {"id": f"r{rid}", "question": state.get("question") or "", "research": rid,
                 "wiki_sent": state.get("wiki_sent"), "report_layout": {"enabled": state.get("numbered", True)}}

        def remember(kept):
            fresh = made.state()
            fresh["wiki_sent"] = kept
            made.save_state(fresh)
        return await web_wiki_chat.send_now(ctx, name, project, hub, store, state.get("chat") or "", alone, data,
                                            report=text, sources=sources, remember=remember)

    @ctx.api
    async def put_mode(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        node = chat_of(project, hub, store, data.get("chat"))
        on = ctx.boolean(data, "on", False)

        def write():
            found = modes(project)
            if on:
                found[node["id"]] = True
            else:
                found.pop(node["id"], None)
            research.folder(project).mkdir(parents=True, exist_ok=True)
            research._write(modes_path(project), json.dumps(found))
        await ctx.blocking(write)
        return {"mode": on}

    @ctx.api
    async def show_settings(request):
        return research.settings_view()

    @ctx.api
    async def project_settings(request):
        # Resolve the same defaults as select_choice without starting a model or testing access.
        from . import connections

        _, project, _, _ = ctx.open_store(request)
        settings = web_connections.settings_now()
        level = connections.named_level(settings, project, "chat", None, None)
        default = connections.default_id(settings)
        return {**research.settings_view(), "default_connection": level[1] if level else default,
                "model_connection": settings.get("legacy_connection") or default}

    @ctx.api
    async def put_settings(request):
        data = await ctx.body(request)
        changes = {k: data[k] for k in ("numbered", "confirm_plan", "concurrency", "max_calls", "max_rounds", "web_pages",
                                        "web_requests", "watch_seconds") if k in data}
        try:
            await ctx.blocking(research.save_settings, changes)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return research.settings_view()

    async def stopping():
        tasks = [task for hub in ctx.hubs.values() for task in state_of(hub)["tasks"].values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    def activity() -> list[dict]:
        return [{"kind": "research", "project": name, "text": f"딥리서치 진행 중: {name}"}
                for name, hub in ctx.hubs.items()
                if any(not task.done() for task in state_of(hub)["tasks"].values())]

    def marks(project, hub) -> list[dict]:
        """The researches of this project that are running or wait for the person, for the side tree: [{chat,
        status, started_at}]. Stat only on the hot path (the /chats feed asks every second while work goes on);
        a file is read again when its time changed, the status is worked out again each time (heartbeats go stale)."""
        found, seen = [], set()
        base = research.folder(project)
        try:
            names = [p for p in base.iterdir() if research.ID.fullmatch(p.name)] if base.is_dir() else []
        except OSError:
            return []
        for folder in names:
            path = folder / "state.json"
            seen.add(path)
            try:
                stamp = path.stat().st_mtime_ns
            except OSError:
                _SEEN.pop(path, None)
                continue
            cached = _SEEN.get(path)
            if cached is None or cached[0] != stamp:
                cached = _SEEN[path] = (stamp, _read_state(path))
            state = cached[1]
            if not state.get("chat") or not state.get("status"):
                continue
            status = research.status_of(state, running(hub, folder.name))
            if status in _MARKED:
                found.append({"chat": state["chat"], "status": status, "started_at": state.get("started_at")})
        for path in [p for p in _SEEN if p.parent.parent == base and p not in seen]:
            del _SEEN[path]
        return found

    ctx.research_marks = marks
    ctx.shutdown_hooks.append(stopping)
    ctx.activity_hooks.append(activity)
    base = ctx.base + "/research"
    one = base + "/{rid}"
    return [Route("/api/research/settings", show_settings, methods=["GET"]),
            Route("/api/research/settings", put_settings, methods=["PUT"]),
            Route(base, list_items, methods=["GET"]), Route(base, create, methods=["POST"]),
            Route(base + "/settings", project_settings, methods=["GET"]),
            Route(base + "/mode", put_mode, methods=["PUT"]),  # before "{rid}"
            Route(one, show, methods=["GET"]), Route(one, remove, methods=["DELETE"]),
            Route(one + "/clarify", clarify, methods=["POST"]), Route(one + "/plan", edit_plan, methods=["PUT"]),
            Route(one + "/approve", approve, methods=["POST"]), Route(one + "/stop", stop, methods=["POST"]),
            Route(one + "/continue", resume, methods=["POST"]),
            Route(one + "/questions/{qid}/redo", redo, methods=["POST"]),
            Route(one + "/questions/{qid}/skip", skip_question, methods=["POST"]),
            Route(one + "/questions/{qid}/retry", retry_question, methods=["POST"]),
            Route(one + "/write-now", write_now, methods=["POST"]),
            Route(one + "/diagnostic", diagnostic, methods=["POST"]),
            Route(one + "/ledger", ledger, methods=["GET"]), Route(one + "/report.md", report, methods=["GET"]),
            Route(one + "/wiki", to_wiki, methods=["POST"])]

