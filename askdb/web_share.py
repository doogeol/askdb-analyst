"""Web server: a wiki note as a file and as a link from this PC (design wiki share §1.2, §2.5). `ctx` is
built by `web.create_app`.

What is previewed and what is downloaded are the same bytes: the build is kept here for a short
while and both routes hand it out. The browser only ever names a page of the listing, and no HTML
of its own is served.
"""
from __future__ import annotations

import contextlib
import re
import secrets
import time
from collections import OrderedDict
from urllib.parse import quote

from starlette.responses import Response
from starlette.routing import Route

from . import chat_share, chats, share, wiki, wiki_share
from .config import Project

KEPT, SECONDS = 2, 600  # builds of one project, and how long each stays
BUILD_ID = re.compile(r"b[0-9a-f]{10}")
EXPIRED = "미리보기가 만료되었습니다. 공유 창을 다시 여세요."


def builds(hub) -> OrderedDict:
    """id -> (until, Built), without those whose time is over."""
    kept = hub.share.setdefault("builds", OrderedDict())
    for bid in [bid for bid, (until, *_) in kept.items() if until <= time.monotonic()]:
        del kept[bid]
    return kept


def routes(ctx) -> list:
    control = ctx.control
    sharing = share.Sharing(lambda: [Project(ctx.workspace / name) for name in ctx.project_names()],
                            share.NOT_HERE if control is not None else None)

    async def startup():
        sharing.start_watching()

    ctx.startup_hooks.append(startup)
    ctx.shutdown_hooks.append(sharing.close)

    async def refused(call):
        try:
            return await call
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    def machine() -> dict:
        conf, why = share.settings(), sharing.why_not()
        return {"allowed": why is None, "why": why, "enabled": conf["enabled"] and why is None,
                "running": sharing.listener.running, "address": conf["address"], "port": conf["port"],
                "problem": sharing.problem}

    def overview() -> dict:
        links = []
        for project in sharing.projects():
            links += [{**sharing.public(project, item), "project": project.root.name}
                      for item in share.rows(project) if item["expires"] > time.time()]
        addresses = [] if sharing.why_not() else share.candidates()
        return {**machine(), "addresses": addresses, "links": links}

    @ctx.api
    async def show(request):
        return await ctx.blocking(overview)

    @ctx.api
    async def put(request):
        data = await ctx.body(request)
        if why := sharing.why_not():
            raise ctx.ApiError(403, why, "forbidden")
        conf = share.settings()
        enabled = ctx.boolean(data, "enabled", conf["enabled"])
        if enabled and not conf["enabled"] and not ctx.boolean(data, "consent", False):
            raise ctx.ApiError(400, share.NEEDS_CONSENT, "consent")
        port = data.get("port", conf["port"])
        if not share.valid_port(port):
            raise ctx.ApiError(400, "포트는 1024~65535의 숫자입니다.")
        address = data.get("address", conf["address"])
        if enabled and ("address" in data or address is None):
            usable = [item["ip"] for item in await ctx.blocking(share.candidates) if item["usable"]]
            if address is None:
                address = usable[0] if usable else None
            if address not in usable:
                raise ctx.ApiError(409, share.BAD_ADDRESS if address else share.NO_ADDRESS, "share_refused")
        share.save_settings({"enabled": enabled, "address": address, "port": port, "allowed": conf["allowed"]})
        if not enabled:
            await sharing.stop_all()
        else:
            await refused(sharing.apply())
        return await ctx.blocking(overview)

    @ctx.api
    async def stop(request):
        await sharing.stop_all()
        return await ctx.blocking(overview)

    @ctx.api
    async def start(request):
        await refused(sharing.resume_all())
        return await ctx.blocking(overview)

    def listing(project, path: str, store=None) -> dict:
        items = [item for item in share.rows(project)  # no path: every link of the project
                 if (not path or item["path"] == path) and item["expires"] > time.time()]
        page_sha = None
        if items and path.startswith(share.CHAT):
            with contextlib.suppress(chats.ChatError, OSError):
                cid = path[len(share.CHAT):]
                store._node(cid, "chat")
                page_sha = chat_share.source_sha(store.entries(cid))
        elif items and path:
            with contextlib.suppress(wiki.WikiError, OSError):
                page_sha = wiki.sha(wiki.find(project, path).raw)
        return {**machine(), "links": [sharing.public(project, item, page_sha) for item in items]}

    @ctx.api
    async def links(request):
        _, project, _, store = ctx.open_store(request)
        path = wiki.nfc(request.query_params.get("path", ""))[:400]
        return await ctx.blocking(listing, project, path, store)

    def kept_build(hub, bid):
        found = builds(hub).get(bid) if BUILD_ID.fullmatch(bid) else None
        if found is None:
            raise ctx.ApiError(404, EXPIRED, "not_found")
        return found

    def sid_of(request) -> str:
        sid = request.path_params["sid"]
        if not share.SHARE_ID.fullmatch(sid):
            raise ctx.ApiError(404, "없는 링크입니다.", "not_found")
        return sid

    def checked():
        try:
            sharing.check()
        except share.ShareError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    async def done(call, *args):
        try:
            return await ctx.blocking(call, *args)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    @ctx.api
    async def make(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        _, built, rel = kept_build(hub, ctx.string(data, "build", 20))
        checked()
        if rel.startswith(share.CHAT):  # the conversation may have been deleted since the preview
            ctx.open_store(request)[3]._node(rel[len(share.CHAT):], "chat")
        sid, token = await done(share.create, project, rel, built.data, built.source_sha,
                          ctx.string(data, "expires", 4), built.report.get("title"))
        try:
            await refused(sharing.run(project, sid, token))
        except BaseException:  # no row for a link that never ran
            await done(share.revoke, project, sid)
            raise
        return {"id": sid, "url": sharing.url(sid)}, 201

    @ctx.api
    async def refresh(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        _, built, rel = kept_build(hub, ctx.string(data, "build", 20))
        checked()
        await done(share.refresh, project, sid_of(request), rel, built.data, built.source_sha)
        await refused(sharing.apply())
        return {}

    @ctx.api
    async def rotate(request):
        _, project, _ = ctx.open_project(request)
        checked()
        sid = sid_of(request)
        token = await done(share.rotate, project, sid)
        sharing.tokens.pop(sid, None)
        await refused(sharing.run(project, sid, token))
        return {"url": sharing.url(sid)}

    @ctx.api
    async def resume(request):
        _, project, _ = ctx.open_project(request)
        checked()
        sid = sid_of(request)
        if not any(item["id"] == sid for item in share.rows(project)):
            raise ctx.ApiError(404, "없는 링크입니다.", "not_found")
        await refused(sharing.run(project, sid))
        return {}

    @ctx.api
    async def revoke(request):
        _, project, _ = ctx.open_project(request)
        await done(share.revoke, project, sid_of(request))
        await refused(sharing.apply())
        return {}

    @ctx.api
    async def build(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, evidence = ctx.string(data, "path", 400), ctx.boolean(data, "evidence", False)
        try:
            built = await ctx.blocking(wiki_share.build, project, path, None, evidence)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        kept, bid = builds(hub), "b" + secrets.token_hex(5)
        kept[bid] = (time.monotonic() + SECONDS, built, path)
        while len(kept) > KEPT:
            kept.popitem(last=False)
        return {"build": bid, "name": built.name, "report": built.report}

    @ctx.api
    async def build_chat(request):
        """The file of one conversation, with the person's options (SQL in or out, rows per table)."""
        _, project, hub, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        store._node(cid, "chat")
        data = await ctx.body(request)
        rows = data.get("rows", 50)
        built = await done(chat_share.build, project, cid, ctx.boolean(data, "sql", True), rows)
        kept, bid = builds(hub), "b" + secrets.token_hex(5)
        kept[bid] = (time.monotonic() + SECONDS, built, share.CHAT + cid)
        while len(kept) > KEPT:
            kept.popitem(last=False)
        return {"build": bid, "name": built.name, "report": built.report}

    def held(request):
        _, _, hub = ctx.open_project(request)
        bid = request.path_params["bid"]
        found = builds(hub).get(bid) if BUILD_ID.fullmatch(bid) else None
        if found is None:
            raise ctx.ApiError(404, EXPIRED, "not_found")
        return found[1]

    @ctx.api
    async def preview(request):
        return Response(held(request).data, media_type="text/html")

    @ctx.api
    async def download(request):
        built = held(request)
        return Response(built.data, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(built.name, safe='', errors='replace')}"})

    base = ctx.base + "/wiki/share"
    books = ctx.base + "/wiki/shares"
    ctx.app_state["sharing"] = sharing
    return [Route(base + "/build", build, methods=["POST"]),
            Route(ctx.base + "/chats/{cid}/share/build", build_chat, methods=["POST"]),
            Route(base + "/builds/{bid}", preview), Route(base + "/builds/{bid}/file", download),
            Route("/api/share", show), Route("/api/share", put, methods=["PUT"]),
            Route("/api/share/stop", stop, methods=["POST"]), Route("/api/share/start", start, methods=["POST"]),
            Route(books, links), Route(books, make, methods=["POST"]),
            Route(books + "/{sid}/refresh", refresh, methods=["POST"]),
            Route(books + "/{sid}/rotate", rotate, methods=["POST"]),
            Route(books + "/{sid}/resume", resume, methods=["POST"]),
            Route(books + "/{sid}", revoke, methods=["DELETE"])]
