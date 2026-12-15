"""Web server: 설정 › 검색 › 의미 검색. `ctx` is built by `web.create_app`.

The setting is the person's (settings.json); the vectors and their job belong to each project.
"""
from __future__ import annotations

from starlette.routing import Route

from . import backends, vectors


def routes(ctx) -> list:
    base = ctx.base + "/semantic"

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def put(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        on = data.get("enabled")
        if not isinstance(on, bool):
            raise ctx.ApiError(400, "의미 검색 설정은 켜짐/꺼짐(true/false)이어야 합니다.")
        try:
            backends.update_settings({"semantic": on})  # no await: another change cannot come between
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        if on:
            await ctx.blocking(vectors.start, project, False)
        else:
            await ctx.blocking(vectors.stop_all)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def resume(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(vectors.start, project, False)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def stop(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(vectors.stop, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def rebuild(request):
        _, project, _ = ctx.open_project(request)
        if not vectors.present():
            raise ctx.ApiError(409, "의미 검색 모델이 없습니다.", "missing")
        await ctx.blocking(vectors.rebuild, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def licence(request):
        return {"text": await ctx.blocking(vectors.licence_text)}

    return [Route("/api/settings/semantic/licence", licence, methods=["GET"]),
            Route(base, show, methods=["GET"]), Route(base, put, methods=["PUT"]),
            Route(base + "/start", resume, methods=["POST"]), Route(base + "/stop", stop, methods=["POST"]),
            Route(base + "/rebuild", rebuild, methods=["POST"])]
