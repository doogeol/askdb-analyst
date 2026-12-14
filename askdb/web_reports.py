"""Web server: scheduled reports (design-ask-dashboard §B7). `ctx` is built by `web.create_app`."""
from __future__ import annotations

from starlette.routing import Route

from . import boards, reports

TYPES = {"html": "application/octet-stream",  # never opened as a page of this origin: it has a script
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}


def routes(ctx) -> list:
    def refused(exc: boards.BoardError):
        return ctx.ApiError(exc.status, exc.message, exc.code)

    async def changed(hub, function, *args):
        async with hub.edit:  # one change at a time; nothing is awaited inside
            try:
                return function(*args)
            except boards.BoardError as exc:
                raise refused(exc) from None

    def listing(project, hub) -> dict:
        try:
            items = reports.show(project)
        except boards.BoardError as exc:
            raise refused(exc) from None
        return {"items": items, "running": sorted(reports.running(hub)), "max": reports.MAX_REPORTS}

    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        return listing(project, hub)

    @ctx.api
    async def add(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        item = await changed(hub, reports.add, project, data)
        return {"id": item["id"]}, 201

    @ctx.api
    async def change(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        await changed(hub, reports.change, project, request.path_params["rid"], data)
        return {}

    @ctx.api
    async def remove(request):
        _, project, hub = ctx.open_project(request)
        await changed(hub, reports.remove, project, request.path_params["rid"])
        return {}

    @ctx.api
    async def seen(request):
        _, project, hub = ctx.open_project(request)
        await changed(hub, reports.seen, project, request.path_params["rid"])
        return {}

    @ctx.api
    async def run(request):
        _, project, hub = ctx.open_project(request)
        try:
            item = reports.find(project, request.path_params["rid"])
        except boards.BoardError as exc:
            raise refused(exc) from None
        if reports.blocked(hub):
            raise ctx.ApiError(409, "동기화나 복원이 끝난 뒤 다시 누르세요.", "busy")
        if item["id"] in reports.running(hub):
            raise ctx.ApiError(409, "이미 만드는 중입니다.", "busy")
        hub.reporting.add(item["id"])
        return {"run": await reports.make(ctx, project, hub, item, None)}

    @ctx.api
    async def download(request):
        _, project, _ = ctx.open_project(request)
        params = request.path_params
        try:
            item = reports.find(project, params["rid"])
            path = reports.file_path(project, item["id"], params["stamp"], params["file"])
        except boards.BoardError as exc:
            raise refused(exc) from None
        kind = reports.FILES[path.name]
        name = f"{item['title']} {params['stamp'][:13]}.{kind}".replace("/", " ").replace("\\", " ")
        return ctx.attachment(await ctx.blocking(path.read_bytes), TYPES[kind], name)

    def activity() -> list[dict]:
        return [{"kind": "report", "project": name, "text": f"보고서 만드는 중: {name}"}
                for name, hub in ctx.hubs.items() if getattr(hub, "reporting", None)]

    ctx.activity_hooks.append(activity)
    base = ctx.base + "/reports"
    return [Route(base, show, methods=["GET"]), Route(base, add, methods=["POST"]),
            Route(base + "/{rid}", change, methods=["PATCH"]), Route(base + "/{rid}", remove, methods=["DELETE"]),
            Route(base + "/{rid}/run", run, methods=["POST"]), Route(base + "/{rid}/seen", seen, methods=["POST"]),
            Route(base + "/{rid}/runs/{stamp}/{file}", download, methods=["GET"])]
