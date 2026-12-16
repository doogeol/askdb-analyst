"""Web server: automatic sync routes. `ctx` is built by `web.create_app`.

A change waits for other changes to the project's files (`hub.edit`), not for a sync or an
answer: the warehouse is not involved.
"""
from __future__ import annotations

from starlette.routing import Route

from . import autosync


def routes(ctx) -> list:
    def shown(project, hub) -> dict:
        return {**autosync.view(project), "running": bool(hub.sync.get("auto") and hub.sync["running"])}

    @ctx.api
    async def show_autosync(request):
        _, project, hub = ctx.open_project(request)
        return shown(project, hub)

    @ctx.api
    async def put_autosync(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        if "every" not in data or "paused" not in data:
            raise ctx.ApiError(400, "every 와 paused 가 필요합니다.")
        paused = ctx.boolean(data, "paused", False)
        async with hub.edit:
            try:  # no await: a run that ends meanwhile cannot be overwritten
                extra = {key: data[key] for key in ("day", "hours", "window", "catch_up") if key in data}
                autosync.change(project, data["every"], data.get("at"), paused, **extra)
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
            return shown(project, hub)

    base = ctx.base + "/autosync"
    return [Route(base, show_autosync, methods=["GET"]), Route(base, put_autosync, methods=["PUT"])]
