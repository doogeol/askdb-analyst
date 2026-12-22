"""Private project plans and the activity behind the calendar."""
from starlette.responses import Response
from starlette.routing import Route

from . import planner


def routes(ctx):
    @ctx.api
    async def calendar(request):
        ctx.here_only(request)
        _, project, hub = ctx.open_project(request)
        try:
            if request.method == "POST":
                data = await ctx.body(request)
                async with hub.edit:
                    ctx.edit_ok(hub)
                    return await ctx.blocking(planner.change, project, data)
            params = request.query_params
            if params.get("view") == "stickies":
                return await ctx.blocking(planner.notes, project)
            return await ctx.blocking(planner.read, project, params.get("start"), params.get("end"))
        except planner.Conflict:
            raise ctx.ApiError(409, "다른 창에서 일정이 바뀌었습니다. 새로 고침 후 다시 확인하세요.", "conflict") from None
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_request") from None
        except OSError:
            raise ctx.ApiError(409, "프로젝트의 달력 파일과 저장 위치를 확인하세요.", "unavailable") from None

    @ctx.api
    async def image(request):
        ctx.here_only(request)
        _, project, _ = ctx.open_project(request)
        try:
            raw, mime = await ctx.blocking(planner.image, project, request.path_params["ident"])
        except (OSError, ValueError):
            raise ctx.ApiError(404, "포스트잇 그림을 찾을 수 없습니다.", "not_found") from None
        return Response(raw, media_type=mime, headers={"Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin"})

    return [Route(ctx.base + "/calendar", calendar, methods=["GET", "POST"]),
            Route(ctx.base + "/calendar/images/{ident}", image, methods=["GET"])]
