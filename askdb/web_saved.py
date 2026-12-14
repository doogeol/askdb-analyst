"""Web server: saved questions (design-ask-dashboard §A3). `ctx` is built by `web.create_app`.
Running one is the page's own `POST chats` + `POST chats/{cid}/ask`: there is no second way to ask."""
from __future__ import annotations

from starlette.routing import Route

from . import boards


def routes(ctx) -> list:
    async def changed(hub, function, *args):
        async with hub.edit:  # one change at a time; nothing is awaited inside, so no question is refused for it
            try:
                return function(*args)
            except boards.BoardError as exc:
                raise ctx.ApiError(exc.status, exc.message, exc.code) from None

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        try:
            return {"items": boards.load_saved(project)}
        except boards.BoardError as exc:
            raise ctx.ApiError(exc.status, exc.message, exc.code) from None

    @ctx.api
    async def add(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        item, new = await changed(hub, boards.add_saved, project, data.get("question"))
        return {"item": item, "new": new}, 201 if new else 200

    @ctx.api
    async def rename(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        return {"item": await changed(hub, boards.rename_saved, project, request.path_params["sid"],
                                      data.get("title"))}

    @ctx.api
    async def remove(request):
        _, project, hub = ctx.open_project(request)
        await changed(hub, boards.remove_saved, project, request.path_params["sid"])
        return {}

    @ctx.api
    async def ran(request):
        _, project, hub = ctx.open_project(request)
        return {"item": await changed(hub, boards.ran_saved, project, request.path_params["sid"])}

    base = ctx.base + "/saved"
    return [Route(base, show, methods=["GET"]), Route(base, add, methods=["POST"]),
            Route(base + "/{sid}", rename, methods=["PATCH"]), Route(base + "/{sid}", remove, methods=["DELETE"]),
            Route(base + "/{sid}/ran", ran, methods=["POST"])]
