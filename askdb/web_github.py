"""Web server: GitHub issues, pull requests and Projects of a `github` source (design-github-api section 3).

Every route is under `/api/projects/{id}/sources/{name}/github`. The product only reads from GitHub; all of
the network work lives in `github_sync`. A token travels in the body of PUT /token and nowhere else: it is
never put in an answer, an error text or a log line."""
from __future__ import annotations

import re

from starlette.routing import Route

from . import github_sync

NOT_GITHUB = "GitHub 이슈·PR·프로젝트는 GitHub 저장소 자료에만 있습니다."
TOKEN_TEXT = "토큰은 한 줄의 글(400자 이하)이어야 합니다."
OFF = "가져올 항목이 모두 꺼져 있습니다."
WRITE = "쓰기 권한이 있는 토큰입니다. 읽기 전용 토큰으로 바꾸거나 확인한 뒤 가져오세요."
BUSY = "이미 가져오는 중입니다."
TOKEN_CHARS = re.compile(r"[\x21-\x7e]+")  # visible ASCII only: GitHub tokens are, and a header must be
FETCHED = ("issues", "pulls", "projects", "releases")


def fetching(status: dict) -> bool:
    """Is anything switched on that a fetch would read? (projects only count while a token exists)"""
    settings, effective = status.get("settings") or {}, status.get("effective") or {}
    return any(effective.get(key, settings.get(key)) for key in FETCHED)


def routes(ctx) -> list[Route]:
    Error = ctx.ApiError

    def find(project, name: str) -> dict:
        entry = next((s for s in project.load()["sources"] if s.get("name") == name), None)
        if entry is None:
            raise Error(404, "없는 자료입니다.", "not_found")
        if entry.get("type") != "github" or github_sync.target(entry) is None:
            raise Error(404, NOT_GITHUB, "not_github")
        return entry

    async def target(request):
        _, project, hub = ctx.open_project(request)
        entry = await ctx.blocking(find, project, request.path_params["name"])
        return project, hub, entry

    def status_of(project, entry):
        return ctx.blocking(github_sync.status, project, entry)

    @ctx.api
    async def show(request):
        project, _, entry = await target(request)
        return await status_of(project, entry)

    @ctx.api
    async def change(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        name = request.path_params["name"]
        value = data.get("github")
        if not isinstance(value, dict):
            raise Error(400, "github: 설정 묶음이어야 합니다.", "bad_settings")
        try:
            settings = github_sync.normalise(value)
        except ValueError as exc:
            raise Error(400, str(exc), "bad_settings") from None
        async with hub.edit:
            ctx.refuse_sync(hub, "자료를 읽는 중입니다. 동기화가 끝난 뒤 가져오기 설정을 변경하세요.")
            loaded = await ctx.blocking(project.load)
            entry = next((s for s in loaded["sources"] if s.get("name") == name), None)
            if entry is None:
                raise Error(404, "없는 자료입니다.", "not_found")
            if entry.get("type") != "github" or await ctx.blocking(github_sync.target, entry) is None:
                raise Error(404, NOT_GITHUB, "not_github")
            before = await ctx.blocking(github_sync.settings_of, entry)
            if before != settings:
                if not any(settings.values()):  # everything off: the cache goes (design section 2, forget)
                    await ctx.blocking(github_sync.stop, project, entry)
                entry["github"] = settings
                await ctx.blocking(project.save, loaded)
                if not any(settings.values()):
                    await ctx.blocking(github_sync.forget, project, entry)
        return await status_of(project, entry)

    @ctx.api
    async def put_token(request):
        project, _, entry = await target(request)
        data = await ctx.body(request)
        token = data.get("token")
        if not isinstance(token, str):
            raise Error(400, TOKEN_TEXT, "token")
        token = token.strip()
        if not token or len(token) > 400 or not TOKEN_CHARS.fullmatch(token):
            raise Error(400, TOKEN_TEXT, "token")
        return await ctx.blocking(github_sync.set_token, project, entry, token)

    @ctx.api
    async def drop_token(request):
        project, _, entry = await target(request)
        return await ctx.blocking(github_sync.drop_token, project, entry)

    @ctx.api
    async def confirm(request):
        project, _, entry = await target(request)
        data = await ctx.body(request)
        if data.get("confirm") is not True:
            raise Error(400, "확인이 필요합니다.", "confirm")
        return await ctx.blocking(github_sync.confirm_write, project, entry)

    @ctx.api
    async def fetch(request):
        project, _, entry = await target(request)
        data = await ctx.body(request)
        full = ctx.boolean(data, "full", False)
        current = await status_of(project, entry)
        if current.get("state") == "write_scopes":
            raise Error(409, WRITE, "write_scopes")
        if not fetching(current):
            raise Error(409, OFF, "off")
        if current.get("state") == "running":
            raise Error(409, BUSY, "busy")
        if not await ctx.blocking(github_sync.start, project, entry, full):
            raise Error(409, BUSY, "busy")
        return {"started": True}

    @ctx.api
    async def stop(request):
        project, _, entry = await target(request)
        return {"stopped": bool(await ctx.blocking(github_sync.stop, project, entry))}

    path = ctx.base + "/sources/{name}/github"
    return [Route(path, show, methods=["GET"]), Route(path, change, methods=["PUT"]),
            Route(path + "/token", put_token, methods=["PUT"]), Route(path + "/token", drop_token, methods=["DELETE"]),
            Route(path + "/confirm-write-token", confirm, methods=["POST"]),
            Route(path + "/fetch", fetch, methods=["POST"]), Route(path + "/stop", stop, methods=["POST"])]
