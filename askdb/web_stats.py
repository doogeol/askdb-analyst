"""This PC's activity. The same project, origin, session and local-client checks apply to reads and writes."""
from starlette.routing import Route

from . import statlog, stats, wiki
from .web_wiki_tree import gated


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
                saved = await ctx.blocking(statlog.configure, project, **data)
                stats.forget(project)
                return saved
            return await ctx.blocking(statlog.settings, project)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_request") from None
        except OSError:
            raise ctx.ApiError(409, "통계 기록 폴더를 확인하세요.", "unavailable") from None

    @ctx.api
    async def show(request):
        ctx.here_only(request)
        _, project, hub = ctx.open_project(request)
        tab = request.path_params.get("tab")
        try:
            if request.method == "POST":
                data = await ctx.body(request)
                if not set(data) <= {"days", "from", "to"} or not all(isinstance(v, str) for v in data.values()):
                    raise ValueError("기간을 확인하세요.")
                path = await gated(ctx, hub, project, False, stats.export_note, project, data)
                return {"path": path}, 201
            if tab not in ("summary", "timeline", "sources", "wiki", "speed", "usage"):
                raise ctx.ApiError(404, "통계 화면을 찾을 수 없습니다.", "not_found")
            result = await ctx.blocking(stats.read, project, tab, dict(request.query_params))
            if tab == "summary":
                result["waiting"] = sum(bool(job.get("result")) and not job.get("running")
                                        for job in hub.ai_jobs.values())
            return result
        except (ValueError, wiki.WikiError) as exc:
            raise ctx.ApiError(400, str(exc), "bad_request") from None
        except OSError:
            raise ctx.ApiError(409, "통계 기록 폴더를 확인하세요.", "unavailable") from None

    base = ctx.base + "/stats"
    return [Route(base + "/settings", settings, methods=["GET", "POST"]),
            Route(base + "/note", show, methods=["POST"]), Route(base + "/{tab}", show)]
