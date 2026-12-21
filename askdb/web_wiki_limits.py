"""Web server: the limits of building a wiki (docs/wiki-build-limits.md). `ctx` is built by `web.create_app`.

Read only and cheap: the list of limits is computed from the code, the person's own numbers and the check of the
sources read the warehouse once and send nothing to a model."""
from __future__ import annotations

import duckdb
from starlette.routing import Route

from . import wiki_build, wiki_build_limits, wiki_guide


def routes(ctx) -> list:
    def guide_of(project):
        try:
            return wiki_guide.load(project)
        except wiki_guide.GuideError:
            return None  # a bad file is shown by the guide screen; the limits still are

    def gathered(project):
        if not project.warehouse.is_file():
            return None
        try:
            return wiki_build.gather(project, every=True)
        except duckdb.Error:  # a damaged or very old warehouse
            return None

    def names(data) -> list[str] | None:
        given = data.get("sources")
        if given is None:
            return None
        if not (isinstance(given, list) and len(given) <= 500 and all(isinstance(s, str) for s in given)):
            raise ctx.ApiError(400, "sources: 자료 이름의 목록이어야 합니다.")
        return given

    def read(project, sources) -> dict:
        found = gathered(project)
        body = {"limits": wiki_build_limits.limits(), "groups": wiki_build_limits.groups(),
                "reasons": wiki_build_limits.REASONS, "mine": None, "measured": wiki_build_limits.MEASURED or None}
        if found is not None:
            try:
                body["mine"] = wiki_build_limits.mine(project, found, guide_of(project), sources)
            except duckdb.Error:
                body["mine"] = None
        return body

    def check(project, sources) -> dict:
        found = gathered(project)
        if found is None:
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        return wiki_build_limits.check_sources(project, found, guide_of(project), sources)

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(read, project, None)

    @ctx.api
    async def checked(request):
        _, project, _ = ctx.open_project(request)
        sources = names(await ctx.body(request))
        return await ctx.blocking(check, project, sources)

    base = ctx.base + "/wiki/limits"
    return [Route(base, show, methods=["GET"]), Route(base + "/check", checked, methods=["POST"])]
