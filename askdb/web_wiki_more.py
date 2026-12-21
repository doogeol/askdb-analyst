"""Web server: the wiki's templates, and what else design wiki more adds. `ctx` is built by `web.create_app`."""
from __future__ import annotations

import datetime as dt

from starlette.routing import Route

from . import backends, diagram, layout_qa, wave_data, wave_svg, wiki_due, wiki_fs, wiki_links, wiki_notes, wiki_templates
from .web_wiki_tree import gated, refusing


def routes(ctx) -> list:
    refused = refusing(ctx)

    def fields(data: dict) -> tuple:
        return (ctx.string(data, "name", 200), ctx.string(data, "body", wiki_templates.MAX_BODY, optional=True),
                ctx.string(data, "title", 200, optional=True), ctx.string(data, "folder", 400, optional=True))

    @ctx.api
    async def templates(request):
        _, project, _ = ctx.open_project(request)
        return {"templates": await ctx.blocking(wiki_templates.listing, project)}

    @ctx.api
    async def template(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_templates.read, project, request.path_params["item"])

    @ctx.api
    async def template_new(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        if "from" in data:
            args = (wiki_templates.from_note, project, ctx.string(data, "name", 200), ctx.string(data, "from", 400))
        else:
            args = (wiki_templates.create, project, *fields(data))
        return {"id": await ctx.blocking(refused, *args)}, 201

    @ctx.api
    async def template_change(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        await ctx.blocking(refused, wiki_templates.update, project, request.path_params["item"], *fields(data))
        return {}

    @ctx.api
    async def template_delete(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(refused, wiki_templates.delete, project, request.path_params["item"])
        return {}

    # --- the review cycle (§4) -----------------------------------------------------------------

    @ctx.api
    async def due(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_due.rows, project, dt.date.today())

    @ctx.api
    async def due_check(request):
        _, project, hub = ctx.open_project(request)
        paths = (await ctx.body(request)).get("paths")
        return {"results": await gated(ctx, hub, project, False, wiki_due.check, project, paths)}

    @ctx.api
    async def due_default(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        return await ctx.blocking(refused, wiki_due.set_options, project, data.get("review_days"), data.get("old_days"))

    @ctx.api
    async def due_snooze(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        if "paths" in data:
            return {"until": await ctx.blocking(refused, wiki_due.defer, project, data["paths"], dt.date.today())}
        path = ctx.string(data, "path", 400)
        return {"until": await ctx.blocking(refused, wiki_due.snooze, project, path, dt.date.today())}

    @ctx.api
    async def me(request):
        return {"name": backends.load_settings()[0]["wiki"]["me"]}

    @ctx.api
    async def set_me(request):
        name = ctx.string(await ctx.body(request), "name", 200, optional=True)
        try:
            backends.update_settings({"wiki": {"me": name}})
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return {"name": backends.load_settings()[0]["wiki"]["me"]}

    # --- the link graph (§3) -------------------------------------------------------------------

    @ctx.api
    async def graph(request):
        _, project, _ = ctx.open_project(request)
        query = request.query_params
        path, depth = query.get("path") or None, query.get("depth") or "1"
        if depth not in ("1", "2") or path is not None and len(path) > 400:
            raise ctx.ApiError(400, "depth 는 1 또는 2입니다.")
        return await ctx.blocking(refused, wiki_links.graph, project, path, int(depth), query.get("missing") == "1",
                                  query.get("detail") == "1")

    @ctx.api
    async def graph_note(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        title = ctx.string(data, "title", 120)
        rows = data.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
            raise ctx.ApiError(400, "그래프의 연결을 1~500개 선택하세요.")
        lines = ["| 시작 | 관계 | 대상 |", "| --- | --- | --- |"]
        for row in rows:
            if not isinstance(row, list) or len(row) != 3 or any(
                    not isinstance(v, str) or len(v) > 200 for v in row):
                raise ctx.ApiError(400, "그래프 연결 형식을 확인하세요.")
            # Literal table cells only. Source labels do not create links, embeds or active Markdown.
            def cell(text):
                safe = text.translate(str.maketrans("|[]<>", "｜［］＜＞")).replace(chr(96), "ˋ")
                return " ".join(safe.split())
            lines.append("| " + " | ".join(map(cell, row)) + " |")
        made = await gated(ctx, hub, project, False, wiki_fs.new_page, project, "", title, "\n".join(lines))
        return {"path": made}, 201

    # --- diagrams (§6) -------------------------------------------------------------------------

    def wave_reply(source, theme, data):
        reply = wave_svg.app_reply(source, theme, data)
        if reply.get("frozen") is None and "from" in source:   # 자료 고정본 복사: the fence with its data written in
            text, count = wave_svg.freeze(source, data)
            reply["frozen"] = text if count else None
        return reply

    def wave_guarded(fn, *args):
        try:
            return fn(*args)
        except diagram.DiagramError as exc:
            text = exc.message if exc.code == "unsupported" else f"{exc.line}번째 줄: {exc.message}"
            raise ctx.ApiError(422, text, "diagram") from None

    @ctx.api
    async def draw(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        if ctx.string(data, "lang", 10, optional=True) == "wave":  # ```wave: server-drawn, with a data resolver
            return await ctx.blocking(wave_guarded, wave_reply,
                                      ctx.string(data, "source", wave_svg.MAX_SOURCE),
                                      ctx.string(data, "theme", 10, optional=True) or "light",
                                      wave_data.resolver(project))
        source, theme = ctx.string(data, "source", diagram.MAX_SOURCE), ctx.string(data, "theme", 10, optional=True)
        asked = data.get("view")   # the width it will be shown in; snapped to the nearest of the checked widths
        view = 680
        if isinstance(asked, int) and not isinstance(asked, bool) and asked > 0:
            view = min(layout_qa.VIEWS, key=lambda v: (abs(v - asked), v))

        def render():
            try:
                return diagram.render(source, theme or "light", view)
            except diagram.DiagramError as exc:
                # "unsupported" says it for the whole block, so no line
                text = exc.message if exc.code == "unsupported" else f"{exc.line}번째 줄: {exc.message}"
                raise ctx.ApiError(422, text, "diagram") from None

        found = await ctx.blocking(render)
        return {"svg": found.svg, "width": found.width, "height": found.height, "qa": found.qa}

    # --- comments (§5) -------------------------------------------------------------------------

    def my_name() -> str:
        return backends.load_settings()[0]["wiki"]["me"]

    @ctx.api
    async def comments(request):
        _, project, _ = ctx.open_project(request)
        items = await ctx.blocking(refused, wiki_notes.comments, project, request.path_params["rel"])
        return {"items": items, "me": my_name()}

    @ctx.api
    async def comment_add(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        ident = await ctx.blocking(refused, wiki_notes.add, project, request.path_params["rel"], data.get("body"),
                                   data.get("anchor"), data.get("author") or my_name(), data.get("reply_to"))
        return {"id": ident}, 201

    @ctx.api
    async def comment_change(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        await ctx.blocking(refused, wiki_notes.change, project, request.path_params["rel"], request.path_params["cid"],
                           data.get("body"), data.get("status"))
        return {}

    @ctx.api
    async def comment_delete(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(refused, wiki_notes.delete, project, request.path_params["rel"], request.path_params["cid"])
        return {}

    # --- change requests (§5) ------------------------------------------------------------------

    @ctx.api
    async def requests(request):
        _, project, _ = ctx.open_project(request)
        return {"requests": await ctx.blocking(refused, wiki_notes.requests, project)}

    @ctx.api
    async def request_new(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        ident = await ctx.blocking(refused, wiki_notes.request_add, project, ctx.string(data, "path", 400),
                                   data.get("body"), data.get("from") or "file", data.get("note"),
                                   data.get("author") or "")
        return {"id": ident}, 201

    @ctx.api
    async def request_show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_notes.request_view, project, request.path_params["item"])

    @ctx.api
    async def request_close(request):
        _, project, hub = ctx.open_project(request)
        item, data = request.path_params["item"], await ctx.body(request)
        action = ctx.string(data, "action", 10)
        if action == "reject":
            await ctx.blocking(refused, wiki_notes.request_reject, project, item)
            return {"status": "rejected"}
        if action != "accept":
            raise ctx.ApiError(400, "action 은 accept, reject 중 하나입니다.")
        status = await gated(ctx, hub, project, False, wiki_notes.request_accept, project, item,
                             ctx.string(data, "sha", 64), data.get("picks"))
        return {"status": status}

    base = ctx.base + "/wiki"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base + "/templates", templates), ("POST", base + "/templates", template_new),
        ("GET", base + "/templates/{item}", template), ("PUT", base + "/templates/{item}", template_change),
        ("DELETE", base + "/templates/{item}", template_delete),
        ("GET", base + "/due", due), ("POST", base + "/due/check", due_check),
        ("PUT", base + "/due/default", due_default), ("POST", base + "/due/snooze", due_snooze),
        ("GET", base + "/me", me), ("PUT", base + "/me", set_me),
        ("GET", base + "/graph", graph), ("POST", base + "/graph/note", graph_note),
        ("POST", base + "/diagram", draw),
        ("GET", base + "/comments/{rel:path}", comments), ("POST", base + "/comments/{rel:path}", comment_add),
        ("PUT", base + "/comments/{rel:path}/{cid}", comment_change),
        ("DELETE", base + "/comments/{rel:path}/{cid}", comment_delete),
        ("GET", base + "/requests", requests), ("POST", base + "/requests", request_new),
        ("GET", base + "/requests/{item}", request_show), ("POST", base + "/requests/{item}", request_close))]
