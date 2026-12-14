"""Web server: file browser routes. `ctx` is built by `web.create_app`."""
from __future__ import annotations

from starlette.routing import Route

from . import files

MISSING = "이 파일은 지금 자료에 없습니다"


def routes(ctx) -> list:
    def number(request, key: str, default: int, most: int) -> int:
        value = request.query_params.get(key, str(default))
        if not (value.isascii() and value.isdigit() and len(value) <= 12 and 1 <= int(value) <= most):
            raise ctx.ApiError(400, f"{key}: 1에서 {most} 사이의 정수여야 합니다.")
        return int(value)

    @ctx.api
    async def list_files(request):
        _, project, _ = ctx.open_project(request)
        params = request.query_params
        q = params.get("q", "").strip()
        if q:
            if not 2 <= len(q) <= 100:
                raise ctx.ApiError(400, "q: 2~100자의 문자열이어야 합니다.")
            return await ctx.blocking(files.search, project, q)
        if "source" not in params:
            raise ctx.ApiError(400, "source 또는 q 가 필요합니다.")
        found = await ctx.blocking(files.list_dir, project, params["source"], params.get("dir", ""))
        if found is None:
            raise ctx.ApiError(404, "이 폴더는 지금 자료에 없습니다", "not_found")
        return found

    @ctx.api
    async def file_text(request):
        _, project, _ = ctx.open_project(request)
        params = request.query_params
        start = number(request, "from", 1, 10**12 - 1)
        count = number(request, "count", 500, files.MAX_COUNT)
        found = await ctx.blocking(files.read, project, params.get("source", ""), params.get("path", ""),
                                   start, count)
        if found is None:
            raise ctx.ApiError(404, MISSING, "not_found")
        return found

    return [Route(ctx.base + "/files", list_files, methods=["GET"]),
            Route(ctx.base + "/files/text", file_text, methods=["GET"])]
