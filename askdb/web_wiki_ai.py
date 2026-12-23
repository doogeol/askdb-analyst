"""Web server: asking the model for a wiki page (design wiki ai §2). `ctx` is built by `web.create_app`.

Each request is a job of `aijobs` (kind "wiki"), kept in memory: a proposal is gone after a restart, and nothing was
saved. It runs whether or not a screen is waiting for it, and its result is kept until the person applies or
discards it (design wiki ai §13), so that a reloaded or second window finds it. Several may run at once (new notes,
other pages); a second request for a page that already has one running or waiting for its review is refused. A
job takes no edit lock and does not make the project busy; each of its model calls takes its own place of the
server's run queue for the choice's connection, behind a person's questions (several at once when the note is
written section by section), and a wiki build's next call waits for it."""
from __future__ import annotations

import asyncio
import contextlib

from starlette.routing import Route

from . import agent, aijobs, apps, autopilot, backends, chats, connections, keepsession, progress, read_snapshot, runq, waits, web_cats, wiki, wiki_ai

STOPPED = aijobs.STOPPED


def busy_message(state: dict) -> str:
    name = f"'{state['title']}' 문서" if state.get("title") else "새 문서"
    return f"이미 AI가 {name}를 쓰는 중입니다. 끝나거나 중지한 뒤에 시키세요. 다른 문서나 새 노트는 지금 시킬 수 있습니다."


WAITING = "이 문서에 아직 확인하지 않은 AI 제안이 있습니다. 적용하거나 버린 뒤에 시키세요."


def target_of(mode: str, path: str | None) -> str | None:
    return f"wiki:{path}" if mode == "edit" and path else None


def settle_session(project, state: dict, saved=None) -> None:
    """대화 세션 유지: a new note's session is kept under the job id. `saved` (the path the proposal was
    saved as) moves it to that note; without one the job is forgotten and its session goes."""
    if state.get("mode") != "new" or not state.get("id"):
        return
    if isinstance(saved, str) and 0 < len(saved) <= 500:
        with contextlib.suppress(OSError, ValueError, wiki.WikiError):
            root, rel = str(project.root), wiki.find(project, saved).rel
            keepsession.rekey(project, keepsession.Unit(root, "wiki", state["id"]), keepsession.Unit(root, "wiki", rel))
    with contextlib.suppress(OSError, ValueError):
        keepsession.drop_unit(project, "wiki", state["id"])  # nothing left under it after a rekey


def retarget(hub, old: str, new: str, title: str | None = None) -> None:
    """A note or folder was renamed or moved: its jobs go with it."""
    for state in aijobs.jobs_of(hub, "wiki"):
        saved = (state.get("result") or {}).get("saved") if isinstance(state.get("result"), dict) else None
        if saved and (saved["path"] == old or saved["path"].startswith(old + "/")):
            saved["path"] = new + saved["path"][len(old):]
            if title is not None and saved["path"] == new:
                saved["title"] = title
        path = state.get("path")
        if path and (path == old or path.startswith(old + "/")):
            state["path"] = new + path[len(old):]
            state["target"] = target_of(state.get("mode"), state["path"])
            if title is not None and path == old:
                state["title"] = title


def routes(ctx) -> list:
    def places(state: dict, choice):
        """A call's place of the run queue; the job says it waits only while none of its calls runs."""
        running = [0]

        @contextlib.asynccontextmanager
        async def slot():
            queue = ctx.slots
            ticket = queue.ticket(choice.backend, priority=runq.BACKGROUND)
            before = state["stage"]
            if not running[0] and (queue.waiting or not queue.room(ticket.connection, ticket.priority)):
                state["stage"] = "queued"
            await queue.wait(ticket)
            running[0] += 1
            if state["stage"] == "queued":
                state["stage"] = before
            try:
                yield
            finally:
                running[0] -= 1
                queue.give_back(ticket)
        return slot

    def work_of(project, hub, choice, given: dict, store=None, folder: str = ""):
        async def evidence_reader(query, own, only):
            # A note without a data selection can be drafted immediately, even on the first import.
            if only is not None and hub.sync.get("running") and not project.warehouse.is_file():
                while hub.sync.get("running") and not project.warehouse.is_file():
                    await asyncio.sleep(0.1)
                if not project.warehouse.is_file():
                    raise wiki.WikiError("첫 동기화에서 선택한 자료를 읽지 못했습니다. 동기화 결과를 확인하세요.")
            if not project.warehouse.is_file():
                return []
            async with read_snapshot.use(project, hub) as pinned:
                return await ctx.blocking(wiki_ai.search, pinned, query, own, only)

        async def work(say):
            state = say.state
            try:
                # 대화 세션 유지: one session for a note (the job id until a new one is saved)
                with apps.clicked(), keepsession.unit(project, "wiki", state["path"] or state["id"]):
                    # "AI에게 시키기" is a press of a button
                    say("search" if given.get("evidence") else "model")
                    # progress: {"section": [3, 8], "rest": [2, 8], "sources": [1, 4], "workers": crew view}, each
                    # only while it applies; pick: the answer mode that runs
                    rid = state["progress_id"] = progress.start(
                        "wiki", progress.key_of("wiki", choice.backend, choice.model), "위키 AI 작업",
                        stop=asyncio.current_task().cancel)
                    progress.event(rid, "running")

                    def staged(name, shown=None):
                        say(name, shown)
                        part = (shown or {}).get("section") or (shown or {}).get("sources")
                        progress.event(rid, name, **({"done": part[0] - 1, "units": part[1]} if part else {}))
                        if (shown or {}).get("rest"):
                            progress.note(rid, "continuing")

                    told = f"{given.get('ask') or ''}\n\n{autopilot.NOTE}".strip()
                    sent = {**given, "ask": told} if state.get("autopilot") and len(told) <= wiki_ai.MAX_ASK else given  # 알아서 다하기: decide by itself
                    # 설정 › 답변 › 시간 제한 '위키 AI 작업' (default none): nothing is put in the wiki
                    result = await waits.guard("wiki_gen", wiki_ai.propose(
                        project, choice, sent, staged, store, slot=places(state, choice), evidence_reader=evidence_reader,
                        on_pick=lambda pick: state.update(pick=pick)))
                    progress.finish(rid, ok=True)
                if result.get("mode") == "new" and not result.get("unchanged"):
                    # a new note waits for nobody: on the disk now, whatever the window does (aijobs.save_note)
                    say("save")
                    # shielded: a stop pressed now still leaves the note whole on the disk
                    result = {**result, "saved": await asyncio.shield(
                        aijobs.save_note(ctx, project, hub, state, result, folder))}
                    settle_session(project, state, result["saved"]["path"])  # the session goes on under the note's path
                if state.get("autopilot"):  # 알아서 다하기: what it decided is written down; the note is the job's own save
                    autopilot.note_job(result)
                return result
            except (backends.BackendError, wiki.WikiError) as exc:  # said as they are
                raise ctx.ApiError(getattr(exc, "status", 502), str(exc), getattr(exc, "code", "ai")) from None
            except waits.Reached as exc:
                raise ctx.ApiError(409, str(exc), "time_limit") from None
            except asyncio.CancelledError:
                raise
            except (Exception, SystemExit) as exc:
                import traceback
                traceback.print_exc()
                raise ctx.ApiError(502, agent.describe_error(exc), "ai") from None
            finally:
                progress.finish(state.get("progress_id"), ok=False)  # nothing when it finished above
        return work

    async def picked(choice, ai: dict, settings: dict, data: dict):
        """The request's own model and level over the current setting, as a conversation's (web.effective)."""
        model, effort = data.get("model") or None, data.get("effort") or None
        if not (model or effort) or backends.BACKENDS.get(choice.backend) is None or choice.backend in apps.ADAPTERS:
            return choice, ai
        cat = await backends.catalog()
        problem = backends.check_choice(model, effort, cat) if cat["supported"] else cat["reason"]
        if problem:
            raise ctx.ApiError(400, problem, "bad_choice")
        chosen = backends.Choice(choice.backend, model or choice.model, choice.source, effort)
        if chosen.model != choice.model:  # its own connection test
            ai = await ctx.blocking(backends.status_of, settings, chosen)
            if not ai["ready"] and ai["reason"] == backends.NO_PROOF:
                ai = {**ai, "reason": f"{chosen.model} 모델은 연결 테스트를 통과하지 않았습니다. "
                                      "이 모델로 연결 테스트를 먼저 실행하세요."}
        return chosen, ai

    def narrowed(project, data: dict) -> dict:
        scope = data.get("scope")
        if not scope or data.get("evidence", data.get("mode") == "new") is not True:
            return {}
        if not (isinstance(scope, list) and len(scope) <= chats.MAX_SCOPE and all(
                isinstance(x, str) and (chats.CATEGORY.fullmatch(x) or chats.PICKED.fullmatch(x)) for x in scope)):
            raise ctx.ApiError(400, f"범위는 분류·자료 {chats.MAX_SCOPE}개까지입니다.", "bad_request")
        try:
            only, labels = web_cats.resolve_scope(project, scope)
        except LookupError as exc:
            raise ctx.ApiError(409, str(exc), "empty_scope") from None
        return {"only": only, "labels": labels}

    @ctx.api
    async def list_notes(request):
        _, project, _ = ctx.open_project(request)
        # no limit on their size: long ones are read in chunks; `most` is how many may be picked
        return {"notes": await ctx.blocking(wiki_ai.notes, project), "most": wiki_ai.MAX_REF_NOTES}

    @ctx.api
    async def list_chats(request):
        _, project, _, store = ctx.open_store(request)
        return {"chats": await ctx.blocking(wiki_ai.chat_list, project, store), "most": wiki_ai.MAX_REF_NOTES}

    @ctx.api
    async def start(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        given = {name: data[name] for name in ("mode", "ask", "path", "base", "from", "to", "evidence", "refs", "chats",
                                          "answer_mode", "type")
                 if name in data}
        settings, choice, ai = await ctx.blocking(connections.current_for, "wiki")  # 용도별 연결
        choice, ai = await picked(choice, ai, settings, data)
        given.update(await ctx.blocking(narrowed, project, data))
        try:
            asked = await ctx.blocking(wiki_ai.check, project, given, store)  # a bad request never shows as a job
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        # No await from here to the task: two requests cannot both pass the checks.
        target = target_of(asked["mode"], asked["path"])
        there = aijobs.same_target(hub, target)
        if there is not None and there["running"]:
            raise ctx.ApiError(409, busy_message(there), "busy", job=there["id"])
        if there is not None and data.get("replace") is not True:
            raise ctx.ApiError(409, WAITING, "waiting", job=there["id"])
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if wiki.reserved(project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        if there is not None:  # replaced: the proposal that waited is thrown away
            if not (there.get("result") or {}).get("saved"):
                settle_session(project, there)
            aijobs.forget(hub, there["id"])
        state = aijobs.start(
            ctx, hub, "wiki", work_of(project, hub, choice, given, store,
                                      data.get("folder") if isinstance(data.get("folder"), str) else ""),
            title=asked["title"], target=target,
            mode=asked["mode"], path=asked["path"], ask=asked["ask"],
            folder=data.get("folder") if isinstance(data.get("folder"), str) else "",
            refs=[r["path"] for r in asked["refs"]], chats=[c["id"] for c in asked["chats"]],
            scope=data.get("scope") if "only" in given else None, type=asked["type"],
            autopilot=data.get("autopilot") is True)  # 알아서 다하기: the note is saved by the job, as always; the log says what was decided
        state["stage"] = "search" if given.get("evidence") else "model"
        return {"id": state["id"]}, 202

    @ctx.api
    async def show(request):
        _, _, hub = ctx.open_project(request)
        return {"jobs": [aijobs.public(s) for s in aijobs.jobs_of(hub, "wiki")], "gone": hub.ai_gone}

    @ctx.api
    async def cancel(request):
        """Stops the job `id` (a finished one is forgotten); without an id, every running wiki job."""
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        wanted = data.get("id")
        states = [hub.ai_jobs[wanted]] if isinstance(wanted, str) and wanted in hub.ai_jobs else (
            [] if wanted else aijobs.running(hub, "wiki"))
        stopped = False
        for state in states:
            if state["running"]:
                stopped = await aijobs.stop(state) or stopped
                settle_session(project, state)
            else:
                if not (state.get("result") or {}).get("saved"):
                    settle_session(project, state)  # nothing was saved: the job's session goes
                aijobs.forget(hub, state["id"])
        return {"cancelled": stopped}

    base = ctx.base + "/wiki/ai"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base + "/notes", list_notes), ("GET", base + "/chats", list_chats), ("POST", base, start), ("GET", base, show), ("POST", base + "/cancel", cancel))]
