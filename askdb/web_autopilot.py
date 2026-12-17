"""Web server: 알아서 다하기 (autopilot.py) settings. `ctx` is built by `web.create_app`.

GET/PUT /api/autopilot           the person's own switches: {"research": bool, "wiki": bool}
GET/PUT <project>/autopilot/chats 'keep on' of one conversation: ?chat=<cid> / {"chat", "on"}
"""
from __future__ import annotations

from starlette.routing import Route

from . import autopilot, chats


def routes(ctx) -> list:
    def chat_id(project, store, cid) -> str:
        if not isinstance(cid, str) or not chats.ID.fullmatch(cid):
            raise ctx.ApiError(404, "대화를 찾을 수 없습니다.", "not_found")
        node = ctx.chat_node(store, cid)
        if node.get("mode") == "plain":  # 일반 대화 looks nothing up: there is nothing to do by itself
            raise ctx.ApiError(409, "일반 대화에서는 알아서 다하기를 쓸 수 없습니다.", "plain_chat")
        return node["id"]

    @ctx.api
    async def show(request):
        return await ctx.blocking(autopilot.load)

    @ctx.api
    async def put(request):
        data = await ctx.body(request)
        try:
            return await ctx.blocking(autopilot.save, {k: data[k] for k in autopilot.DEFAULTS if k in data})
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None

    @ctx.api
    async def show_chat(request):
        _, project, _, store = ctx.open_store(request)
        cid = request.query_params.get("chat")
        if not isinstance(cid, str) or not chats.ID.fullmatch(cid):
            raise ctx.ApiError(404, "대화를 찾을 수 없습니다.", "not_found")
        ctx.chat_node(store, cid)
        return {"on": await ctx.blocking(autopilot.chat_on, project, cid)}

    @ctx.api
    async def put_chat(request):
        _, project, _, store = ctx.open_store(request)
        data = await ctx.body(request)
        on = ctx.boolean(data, "on", False)
        cid = chat_id(project, store, data.get("chat")) if on else data.get("chat")
        if not on and (not isinstance(cid, str) or not chats.ID.fullmatch(cid)):
            raise ctx.ApiError(404, "대화를 찾을 수 없습니다.", "not_found")
        return {"on": await ctx.blocking(autopilot.set_chat, project, cid, on)}

    base = ctx.base + "/autopilot/chats"
    return [Route("/api/autopilot", show, methods=["GET"]), Route("/api/autopilot", put, methods=["PUT"]),
            Route(base, show_chat, methods=["GET"]), Route(base, put_chat, methods=["PUT"])]
