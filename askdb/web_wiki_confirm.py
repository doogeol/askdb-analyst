"""Web server: 초안 모두 확정 and 설정 › 위키 › 바로 확정 (wiki_confirm). `ctx` is built by `web.create_app`.

The job runs in the background, one chunk at a time: each chunk takes `hub.edit` (a person's save waits at most one
chunk, never the whole job) and `wiki.lock` inside it. A running sync pauses it between chunks. A job the journal says
is running but no task here runs (the app was closed or crashed) is taken up again at the next look.
"""
from __future__ import annotations

import asyncio
import contextlib
import traceback

from starlette.routing import Route

from . import model, wiki, wiki_confirm
from .web_wiki_tree import refusing

PAUSE = 0.02   # seconds between chunks: a person's change that waits gets `hub.edit` first
SYNC_WAIT = 1.0
_tasks: dict[str, asyncio.Task] = {}


async def runner(ctx, project, hub) -> None:
    try:
        while True:
            while hub.busy == "sync":
                await asyncio.sleep(SYNC_WAIT)
            async with hub.edit:
                if hub.busy == "sync":
                    continue
                job = await ctx.blocking(wiki_confirm.step, project)
            if not wiki_confirm.running(job):
                break
            await asyncio.sleep(PAUSE)
        async with hub.edit:   # search and questions see the new statuses at once
            with contextlib.suppress(model.Busy):
                await ctx.blocking(wiki.index, project)
    except (Exception, SystemExit):
        traceback.print_exc()


def ensure(ctx, project, hub, job: dict | None) -> None:
    """One task per project while its journal says a job runs."""
    key = str(project.root)
    task = _tasks.get(key)
    if wiki_confirm.running(job) and (task is None or task.done()):
        _tasks[key] = asyncio.create_task(runner(ctx, project, hub))


def routes(ctx) -> list:
    refused = refusing(ctx)
    base = ctx.base + "/wiki/confirm"

    async def current(project, hub) -> dict | None:
        job = await ctx.blocking(refused, wiki_confirm.load, project)
        ensure(ctx, project, hub, job)
        return job

    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        return {"job": wiki_confirm.view(await current(project, hub))}

    @ctx.api
    async def listing(request):
        _, project, hub = ctx.open_project(request)
        job = await current(project, hub)
        return {"drafts": await ctx.blocking(wiki_confirm.drafts, project), "job": wiki_confirm.view(job),
                "auto": (await ctx.blocking(wiki_confirm.settings))["auto"]}

    @ctx.api
    async def start(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        ctx.refuse_sync(hub, "동기화가 끝난 뒤 위키를 일괄 확정하거나 되돌리세요.")
        job = await ctx.blocking(refused, wiki_confirm.start, project, data.get("items"))
        ensure(ctx, project, hub, job)
        return {"job": wiki_confirm.view(job)}, 202

    @ctx.api
    async def undo(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        ctx.refuse_sync(hub, "동기화가 끝난 뒤 위키를 일괄 확정하거나 되돌리세요.")
        job = await ctx.blocking(refused, wiki_confirm.start_undo, project, ctx.string(data, "id", 40))
        ensure(ctx, project, hub, job)
        return {"job": wiki_confirm.view(job)}, 202

    @ctx.api
    async def auto_settings(request):
        return await ctx.blocking(wiki_confirm.settings)

    @ctx.api
    async def auto_settings_put(request):
        data = await ctx.body(request)
        try:
            return await ctx.blocking(wiki_confirm.save_settings, data)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_setting") from None

    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", "/api/settings/wiki/confirm", auto_settings), ("PUT", "/api/settings/wiki/confirm", auto_settings_put),
        ("GET", base, show), ("POST", base, start), ("GET", base + "/drafts", listing), ("POST", base + "/undo", undo))]
