"""Private project plans and the activity behind the calendar."""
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

    return [Route(ctx.base + "/calendar", calendar, methods=["GET", "POST"])]
