"""Document style choices. Local, scoped, and independent of model connections."""
from starlette.routing import Route

from . import plainchat, report_layout, writing_styles as styles
from .ingest import redact


def extra(project, hub, node, data):
    model = data.get("_writing")
    note = styles.instruction(model)
    if not note:
        return [], None, {}
    return [note], None, {"writing_style": model}


def routes(ctx):
    plainchat.mark(extra, styles.hook)
    ctx.plain_hooks.append(extra)
    ctx.extra_hooks.append(extra)
    ctx.answer_hooks.append(styles.hook)

    @ctx.api
    async def settings(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        cid, path = data.get("chat"), data.get("path")
        if cid and cid != "new":
            if not isinstance(cid, str):
                raise ctx.ApiError(400, "대화를 확인하세요.")
            node = ctx.chat_node(store, cid)
            path = (node.get("note") or {}).get("path") or path

        def read():
            menus = styles.catalog(project)
            return {"templates": list(menus.values()), "options": styles.OPTIONS,
                    "selected": styles.resolve(project, cid, path)}

        try:
            if "template" in data:
                ctx.here_only(request)
                async with hub.edit:
                    return {"template": await ctx.blocking(styles.save_template, project, data["template"])}
            if "scope" in data:
                ctx.here_only(request)
                async with hub.edit:
                    await ctx.blocking(styles.remember, project, data["scope"], data.get("choice"), cid, path)
            return await ctx.blocking(read)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None

    @ctx.api
    async def document(request):
        _, project, hub, store = ctx.open_store(request)
        cid, eid = ctx.path_id(request), request.path_params["eid"]
        ctx.chat_node(store, cid)
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if not entry or not entry.get("text"):
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.")
        fmt = request.query_params.get("format", "md")
        if fmt not in report_layout.MIME:
            raise ctx.ApiError(400, "문서 형식을 확인하세요.")
        numbered = bool((entry.get("report_layout") or {}).get("enabled"))
        text = redact(entry["text"], keep_lines=True)[0]
        data = await ctx.blocking(report_layout.export, text, numbered, fmt)
        return ctx.attachment(data, report_layout.MIME[fmt], "답변." + fmt)

    return [Route(ctx.base + "/writing", settings, methods=["POST"]),
            Route(ctx.base + "/chats/{cid}/entries/{eid}/document", document, methods=["GET"])]
