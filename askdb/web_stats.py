"""This PC's activity. The same project, origin, session and local-client checks apply to reads and writes."""
from starlette.routing import Route

from . import statlog


def routes(ctx):
    @ctx.api
    async def settings(request):
        ctx.here_only(request)
        _, project, _ = ctx.open_project(request)
        try:
            if request.method == "POST":
                data = await ctx.body(request)
                if set(data) - {"enabled", "days", "clear"} or not data or any(v is None for v in data.values()):
                    raise ValueError("통계 기록 설정을 확인하세요.")
                return await ctx.blocking(statlog.configure, project, **data)
            return await ctx.blocking(statlog.settings, project)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_request") from None
        except OSError:
            raise ctx.ApiError(409, "통계 기록 폴더를 확인하세요.", "unavailable") from None

    return [Route(ctx.base + "/stats/settings", settings, methods=["GET", "POST"])]
