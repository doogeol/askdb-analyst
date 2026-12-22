"""Web server: the dashboard (design-ask-dashboard §B6). `ctx` is built by `web.create_app`."""
from __future__ import annotations

import asyncio

from starlette.routing import Route

from . import boardfiles, boards, dash_fs, dashboard, slides, xlsx


MOVED = "대시보드는 새 화면(대시보드 목록)으로 옮겼습니다."


def routes(ctx) -> list:
    def live(project) -> None:
        """The single board is closed once the dashboards have a tree (design-dashboard-tree §2)."""
        if dash_fs.moved(project):
            raise ctx.ApiError(410, MOVED, "moved")

    async def changed(hub, function, *args):
        async with hub.edit:  # one change at a time; nothing is awaited inside
            try:
                return function(*args)
            except boards.BoardError as exc:
                raise ctx.ApiError(exc.status, exc.message, exc.code) from None

    async def guarded(function, *args):
        try:
            return await ctx.blocking(function, *args)
        except boards.BoardError as exc:
            raise ctx.ApiError(exc.status, exc.message, exc.code) from None

    def lock(hub) -> asyncio.Lock:
        if not hasattr(hub, "board_lock"):
            hub.board_lock = asyncio.Lock()
        return hub.board_lock

    async def bring_up_to_date(project, hub, force: bool = False) -> bool:
        """Compute what is out of date. False while a restore runs, or when a sync swaps its new warehouse in
        meanwhile: the page asks again. During a sync the cards read the warehouse of before."""
        if hub.backup.get("running"):
            return False
        async with ctx.reading(hub), lock(hub):
            return await guarded(dashboard.refresh, project, force, lambda: bool(hub.sync.get("swapping")))

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        live(project)
        return await guarded(dashboard.show, project)

    @ctx.api
    async def add(request):
        _, project, hub, store = ctx.open_store(request)
        live(project)
        data = await ctx.body(request)
        cid, eid = ctx.string(data, "chat", 40), ctx.string(data, "entry", 40)
        ctx.chat_node(store, cid)
        found = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if found is None:  # the SQL comes from the stored answer only, never from the request
            raise ctx.ApiError(404, "답을 찾을 수 없습니다.", "not_found")
        card = await changed(hub, dashboard.add_card, project, found, cid, data.get("view"), data.get("title"),
                             data.get("column_index"))
        return {"id": card["id"], "title": card["title"]}, 201

    @ctx.api
    async def change(request):
        _, project, hub = ctx.open_project(request)
        live(project)
        data = await ctx.body(request)
        card = await changed(hub, dashboard.change_card, project, request.path_params["card"], data)
        return {"id": card["id"], "title": card["title"], "w": card["w"]}

    @ctx.api
    async def remove(request):
        _, project, hub = ctx.open_project(request)
        live(project)
        await changed(hub, dashboard.remove_card, project, request.path_params["card"])
        return {}

    @ctx.api
    async def order(request):
        _, project, hub = ctx.open_project(request)
        live(project)
        data = await ctx.body(request)
        await changed(hub, dashboard.reorder, project, data.get("order"))
        return {}

    @ctx.api
    async def refresh(request):
        _, project, hub = ctx.open_project(request)
        live(project)
        data = await ctx.body(request)
        done = await bring_up_to_date(project, hub, ctx.boolean(data, "force", False))
        return {**await guarded(dashboard.show, project), "busy": not done}

    async def export(request):
        """The dashboard as one file, of cards computed from the warehouse there is now."""
        name, project, hub = ctx.open_project(request)
        live(project)
        kind = request.path_params["kind"]
        if kind not in ("xlsx", "pptx"):
            raise ctx.ApiError(404, "없는 형식입니다.", "not_found")
        if kind == "xlsx" and not xlsx.available():
            raise ctx.ApiError(501, xlsx.UNAVAILABLE, "unavailable")
        done = await bring_up_to_date(project, hub)
        cards = (await guarded(dashboard.show, project))["cards"]
        if not cards:
            raise ctx.ApiError(404, "내보낼 카드가 없습니다.", "not_found")
        if not done and any(card["state"] == "pending" for card in cards):
            raise ctx.ApiError(409, "동기화나 복원이 끝난 뒤 다시 내보내세요.", "busy")
        title = f"{name} 대시보드"
        if kind == "xlsx":
            content = await ctx.blocking(boardfiles.to_xlsx, cards, title)
            media = xlsx.XLSX_TYPE
        else:
            content = await ctx.blocking(boardfiles.to_pptx, cards, title, name)
            media = slides.PPTX_TYPE
        return ctx.attachment(content, media,
                              f"{boardfiles.safe_name(title)} {boardfiles.now_text()}.{kind}")

    base = ctx.base + "/board"
    return [Route(base + "/export.{kind}", ctx.api(export), methods=["GET"]),
            Route(base, show, methods=["GET"]), Route(base + "/cards", add, methods=["POST"]),
            Route(base + "/cards/{card}", change, methods=["PATCH"]),
            Route(base + "/cards/{card}", remove, methods=["DELETE"]),
            Route(base + "/order", order, methods=["PUT"]), Route(base + "/refresh", refresh, methods=["POST"])]
