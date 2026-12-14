"""Web server: conversation tab routes. `ctx` is built by `web.create_app`."""
from __future__ import annotations

from starlette.routing import Route


def routes(ctx) -> list:
    @ctx.api
    async def mark_seen(request):
        _, _, _, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        count = (await ctx.body(request)).get("count")
        if type(count) is not int or count < 0:  # `true` is not a count
            raise ctx.ApiError(400, "count: 0 이상의 정수여야 합니다.")
        node = store.mark_seen(cid, count)
        return {"node": node, "rev": store.rev}

    return [Route(ctx.base + "/chats/{cid}/seen", mark_seen, methods=["POST"])]
