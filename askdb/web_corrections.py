"""Web server: 정정 (design-ask-dashboard §A2). `ctx` is built by `web.create_app`. The entry that
is corrected is read from the stored conversation, never taken from the request."""
from __future__ import annotations

import contextlib

from starlette.routing import Route

from . import autosync, boards, corrections, evals, model, wiki


def routes(ctx) -> list:
    def refused(function, *args):
        try:
            return function(*args)
        except boards.BoardError as exc:
            raise ctx.ApiError(exc.status, exc.message, exc.code) from None
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    def write(project, cid, eid, found):
        page = case = problem = None
        if found["wiki"]:
            page = corrections.write_page(project, found)
        if found["eval"]:
            try:
                case = corrections.add_case(project, found)
            except evals.CaseError as exc:
                if not page:  # nothing was written
                    raise ctx.ApiError(exc.status, exc.message, exc.code) from None
                problem = exc.message
        return corrections.record(project, cid, eid, page, case), problem

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return {"items": await ctx.blocking(corrections.load, project)}

    @ctx.api
    async def add(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        cid, eid = ctx.string(data, "chat", 20), ctx.string(data, "entry", 40)
        ctx.chat_node(store, cid)
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        found = await ctx.blocking(refused, corrections.check, project, entry, data)
        await autosync.yield_to_person(hub)  # an automatic sync gives way
        applied = False
        async with hub.edit:
            ctx.idle_for_edit(hub)
            item, problem = await ctx.blocking(refused, write, project, cid, eid, found)
            if item["page"]:  # as a note that was just saved: searched from now on unless a sync is due
                with contextlib.suppress(model.Busy):
                    applied = await ctx.blocking(wiki.index, project)
        return {"correction": item, "problem": problem, "applied": applied, "unchanged_sql": found["unchanged"]}, 201

    base = ctx.base + "/corrections"
    return [Route(base, show, methods=["GET"]), Route(base, add, methods=["POST"])]
