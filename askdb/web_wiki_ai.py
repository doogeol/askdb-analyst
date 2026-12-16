"""Web server: asking the model for a wiki page (design wiki ai §2). `ctx` is built by `web.create_app`.

One job per project, kept in memory: a proposal is gone after a restart, and nothing was saved. It runs
whether or not a screen is waiting for it, and its result is kept until the person applies or discards it
(design wiki ai §13), so that a reloaded or second window finds it. The
job takes no edit lock and does not make the project busy; it takes one slot of the server's limit
of model runs, and a wiki build's next call waits for it."""
from __future__ import annotations

import asyncio
import datetime as dt
import secrets
import traceback

from starlette.routing import Route

from . import agent, apps, backends, chats, connections, web_cats, wiki, wiki_ai

STOPPED = "중지했습니다."
KEYS = ("running", "id", "stage", "started_at", "result", "error", "code", "mode", "path", "title", "ask", "folder", "gone", "refs", "chats", "scope",
        "progress")
GONE = 20  # how many forgotten jobs are remembered, so that a window holding one knows it was not lost


def busy_message(state: dict) -> str:
    name = f"'{state['title']}' 문서" if state.get("title") else "새 문서"
    return f"이미 AI가 {name}를 쓰는 중입니다. 끝나거나 중지한 뒤에 시키세요."


WAITING = "아직 확인하지 않은 AI 제안이 있습니다. 적용하거나 버린 뒤에 시키세요."


def forgotten(state: dict) -> list:
    return [*state.get("gone", []), *([state["id"]] if state.get("id") else [])][-GONE:]


def retarget(hub, old: str, new: str, title: str | None = None) -> None:
    """A note or folder was renamed or moved: the job goes with it."""
    path = hub.assist.get("path")
    if path and (path == old or path.startswith(old + "/")):
        hub.assist["path"] = new + path[len(old):]
        if title is not None and path == old:
            hub.assist["title"] = title


def routes(ctx) -> list:
    async def execute(project, hub, state: dict, choice, given: dict, store=None) -> None:
        try:
            if ctx.slots.locked():
                state["stage"] = "queued"
            async with ctx.slots:
                with apps.clicked():  # "AI에게 시키기" is a press of a button
                    # progress: {"section": [3, 8], "rest": [2, 8], "sources": [1, 4]}, each only while it applies
                    state["result"] = await wiki_ai.propose(
                        project, choice, given, lambda name, progress=None: state.update(stage=name, progress=progress or None),
                        store)
        except asyncio.CancelledError:
            state.update(error=STOPPED, code="stopped")
            raise
        except (backends.BackendError, wiki.WikiError) as exc:  # said as they are
            state.update(error=str(exc), code=getattr(exc, "code", "ai"))
        except (Exception, SystemExit) as exc:
            traceback.print_exc()
            state.update(error=agent.describe_error(exc), code="ai")
        finally:
            state["running"] = False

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
        given = {name: data[name] for name in ("mode", "ask", "path", "base", "from", "to", "evidence", "refs", "chats")
                 if name in data}
        settings, choice, ai = await ctx.blocking(connections.current_for, "wiki")  # 용도별 연결
        choice, ai = await picked(choice, ai, settings, data)
        given.update(await ctx.blocking(narrowed, project, data))
        try:
            asked = await ctx.blocking(wiki_ai.check, project, given, store)  # a bad request never shows as a job
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        # No await from here to the task: two requests cannot both pass the checks.
        if hub.assist.get("running"):
            raise ctx.ApiError(409, busy_message(hub.assist), "busy")
        if hub.assist.get("result") and data.get("replace") is not True:
            raise ctx.ApiError(409, WAITING, "waiting")
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if wiki.reserved(project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        state = {"running": True, "id": secrets.token_hex(8), "stage": "search" if given.get("evidence") else "model",
                 "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                 "result": None, "error": None, "code": None, "task": None, "progress": None, "cancelled": False,
                 "mode": asked["mode"], "path": asked["path"], "title": asked["title"], "ask": asked["ask"],
                 "folder": data.get("folder") if isinstance(data.get("folder"), str) else "",
                 "refs": [r["path"] for r in asked["refs"]], "chats": [c["id"] for c in asked["chats"]],
                 "scope": data.get("scope") if "only" in given else None,
                 "gone": forgotten(hub.assist)}
        hub.assist = state
        task = state["task"] = asyncio.create_task(execute(project, hub, state, choice, given, store))
        # A task cancelled before it first ran never entered its `try`.
        task.add_done_callback(lambda done: state.update(running=False, **(
            {"error": STOPPED, "code": "stopped"} if done.cancelled() else {})))
        return {"id": state["id"]}, 202

    @ctx.api
    async def show(request):
        _, _, hub = ctx.open_project(request)
        return {key: hub.assist.get(key, False if key == "running" else None) for key in KEYS}

    @ctx.api
    async def cancel(request):
        _, _, hub = ctx.open_project(request)
        data = await ctx.body(request)
        state = hub.assist
        if data.get("id") and data["id"] != state.get("id"):
            return {"cancelled": False}  # another window has started a new one meanwhile
        if not state.get("running"):
            hub.assist = {"gone": forgotten(state)}  # the kept result is forgotten
            return {"cancelled": False}
        if not state["cancelled"]:
            state["cancelled"] = True
            state["task"].cancel()
        await asyncio.wait([state["task"]], timeout=10)
        return {"cancelled": True}

    base = ctx.base + "/wiki/ai"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base + "/notes", list_notes), ("GET", base + "/chats", list_chats), ("POST", base, start), ("GET", base, show), ("POST", base + "/cancel", cancel))]
