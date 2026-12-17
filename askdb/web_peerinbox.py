"""Web server: 받은 제안 and the 편집 of other PCs (contract docs/agent-contract.md, Phase 3, the publisher's
side). Every route is refused to a request from another PC by `web.refusal` (all methods, `PEER_PATHS`).
"""
from __future__ import annotations

import functools
import time

from starlette.routing import Route

from . import peer_edit, peer_inbox, peer_shares, web_wiki_tree, wiki


def routes(ctx) -> list:
    def waiting(project) -> list[dict]:
        peer_inbox.settle(project, time.time())
        return [{"kind": "inbox", "text": f"'{r['title']}' 제안이 왔습니다.", "tab": "share", "ref": r["id"]}
                for r in peer_inbox.records(project) if r["state"] == "waiting"]

    ctx.project_attention_hooks.append(waiting)

    def api(handler):
        @functools.wraps(handler)
        async def refused(request):
            try:
                return await handler(request)
            except (wiki.WikiError, peer_shares.SharingError) as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        return ctx.api(refused)

    @api
    async def inbox(request):
        _, project, _ = ctx.open_project(request)
        return {"proposals": await ctx.blocking(peer_inbox.listing, project, time.time())}

    @api
    async def one(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(peer_inbox.show, project, request.path_params["pid"], time.time())

    @api
    async def apply(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        text, title = data.get("text"), data.get("title")
        if title is not None and not isinstance(title, str):
            raise ctx.ApiError(400, "title: 문자열이어야 합니다.", "bad_request")
        page = await web_wiki_tree.gated(ctx, hub, project, True, peer_inbox.apply, project,
                                         request.path_params["pid"], time.time(), text, title)
        return {"ok": True, "page": page}

    @api
    async def decline(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        await ctx.blocking(peer_inbox.decline, project, request.path_params["pid"], data.get("reason", ""),
                           time.time())
        return {"ok": True}

    @api
    async def edits(request):
        _, project, _ = ctx.open_project(request)
        return {"edits": await ctx.blocking(peer_edit.edits, project, request.query_params.get("peer") or None)}

    @api
    async def undo(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        page, sha = ctx.string(data, "page", 400), ctx.string(data, "sha", 64)
        await web_wiki_tree.gated(ctx, hub, project, True, peer_edit.undo, project, page, sha)
        return {"ok": True}

    base = ctx.base + "/peer"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base + "/inbox", inbox), ("GET", base + "/inbox/{pid}", one),
        ("POST", base + "/inbox/{pid}/apply", apply), ("POST", base + "/inbox/{pid}/decline", decline),
        ("GET", base + "/edits", edits), ("POST", base + "/edits/undo", undo))]
