"""Web server: asking the model for a wiki page (design wiki ai §2). `ctx` is built by `web.create_app`.

One job per project, kept in memory: a proposal is gone after a restart, and nothing was saved. The
job takes no edit lock and does not make the project busy; it takes one slot of the server's limit
of model runs, and a wiki build's next call waits for it."""
from __future__ import annotations

import asyncio
import datetime as dt
import secrets
import traceback

from starlette.routing import Route

from . import agent, apps, backends, wiki, wiki_ai

STOPPED = "중지했습니다."
KEYS = ("running", "id", "stage", "started_at", "result", "error", "code")


def routes(ctx) -> list:
    async def execute(project, hub, state: dict, choice, given: dict) -> None:
        try:
            if ctx.slots.locked():
                state["stage"] = "queued"
            async with ctx.slots:
                with apps.clicked():  # "AI에게 시키기" is a press of a button
                    state["result"] = await wiki_ai.propose(project, choice, given,
                                                            lambda name: state.update(stage=name))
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

    @ctx.api
    async def start(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        given = {name: data[name] for name in ("mode", "ask", "path", "base", "from", "to", "evidence")
                 if name in data}
        _, choice, ai = await ctx.blocking(backends.current)
        try:
            await ctx.blocking(wiki_ai.check, project, given)  # a bad request never shows as a job
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        # No await from here to the task: two requests cannot both pass the checks.
        if hub.assist.get("running"):
            raise ctx.ApiError(409, "이미 AI가 쓰는 중입니다.", "busy")
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if wiki.reserved(project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        state = {"running": True, "id": secrets.token_hex(8), "stage": "search" if given.get("evidence") else "model",
                 "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                 "result": None, "error": None, "code": None, "task": None, "cancelled": False}
        hub.assist = state
        task = state["task"] = asyncio.create_task(execute(project, hub, state, choice, given))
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
        await ctx.body(request)
        state = hub.assist
        if not state.get("running"):
            hub.assist = {}  # the kept result is forgotten
            return {"cancelled": False}
        if not state["cancelled"]:
            state["cancelled"] = True
            state["task"].cancel()
        await asyncio.wait([state["task"]], timeout=10)
        return {"cancelled": True}

    base = ctx.base + "/wiki/ai"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("POST", base, start), ("GET", base, show), ("POST", base + "/cancel", cancel))]
