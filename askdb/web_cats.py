"""Web server: category routes. `ctx` is built by `web.create_app`.

A change waits for other changes to the project's files (`hub.edit`), not for a sync or an
answer: the warehouse is not involved.
"""
from __future__ import annotations

from starlette.routing import Route

from . import agent, categories, wiki

SHA = 64


def routes(ctx) -> list:
    def refused(exc: categories.CategoryError):
        return ctx.ApiError(exc.status, str(exc), exc.code)

    async def change(hub, function, *args, **kwargs):
        async with hub.edit:
            try:
                return await ctx.blocking(function, *args, **kwargs)
            except categories.CategoryError as exc:
                raise refused(exc) from None

    def parent_of(data: dict) -> str | None:
        value = data.get("parent")
        if value is not None and not isinstance(value, str):
            raise ctx.ApiError(400, "parent: 분류 id 또는 null 이어야 합니다.")
        return value

    def sha_of(data: dict) -> str:
        return ctx.string(data, "sha", SHA, optional=True)

    def shown(cats: categories.Cats, node: dict, count: int) -> dict:
        return {**node, "path": cats.path(node["id"]), "count": count}

    def listing(project) -> dict:
        cats = categories.load(project)
        filed = {name: cats.sources[name] for name in categories.names(project) if name in cats.sources}
        found = []
        for node in cats.categories:
            below = cats.below(node["id"])
            found.append(shown(cats, node, sum(cid in below for cid in filed.values())))
        return {"sha": cats.sha, "error": cats.error, "categories": found, "sources": filed}

    @ctx.api
    async def list_categories(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(listing, project)

    @ctx.api
    async def create_category(request):
        """`{"reset": true, "sha"}` is "새로 만들기" for a damaged file."""
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        if ctx.boolean(data, "reset", False):
            return {"sha": await change(hub, categories.reset, project, sha_of(data))}
        name = ctx.string(data, "name", 200)
        node, cats = await change(hub, categories.create, project, name, parent_of(data), sha=sha_of(data))
        return {"category": shown(cats, node, 0), "sha": cats.sha}, 201

    @ctx.api
    async def update_category(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        wanted = {}
        if "name" in data:
            wanted["name"] = ctx.string(data, "name", 200)
        if "parent" in data:
            wanted["parent"] = parent_of(data)
        node, cats = await change(hub, categories.update, project, request.path_params["kid"],
                                  sha=sha_of(data), **wanted)
        below = cats.below(node["id"])
        known = await ctx.blocking(categories.names, project)
        count = sum(cats.sources.get(name) in below for name in known)
        return {"category": shown(cats, node, count), "sha": cats.sha}

    @ctx.api
    async def delete_category(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        return {"sha": await change(hub, categories.delete, project, request.path_params["kid"], sha=sha_of(data))}

    @ctx.api
    async def file_source(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        cid = data.get("category")
        if "category" not in data or not (cid is None or isinstance(cid, str)):
            raise ctx.ApiError(400, "category: 분류 id 또는 null 이어야 합니다.")
        name = request.path_params["name"]
        if name not in await ctx.blocking(categories.names, project):
            raise ctx.ApiError(404, "없는 자료입니다.", "not_found")
        return {"sha": await change(hub, categories.assign, project, name, cid, sha=sha_of(data))}

    def scope_hook(project, hub, node, data):
        """What the conversation's category scope adds to a question."""
        scope = node.get("scope") or []
        if not scope:
            return [], None, {}
        cats = categories.load(project)
        only = categories.sources_in(project, scope, cats)
        # The wiki is an implicit source with no category: a scoped question always has it (design §2, §11).
        if only and "wiki" not in only and (wiki.reserved(project) or next(project.wiki.glob("*/*.md"), None)):
            only.append("wiki")
        labels = [cats.path(cid) for cid in scope if cats.find(cid)]
        if not (only and labels):
            raise ctx.ApiError(409, "선택한 분류에 자료가 없습니다.", "empty_scope")
        return [agent.scope_note(only, labels)], only, {"scope": labels}

    ctx.extra_hooks.append(scope_hook)
    return [Route(ctx.base + "/categories", list_categories, methods=["GET"]),
            Route(ctx.base + "/categories", create_category, methods=["POST"]),
            Route(ctx.base + "/categories/{kid}", update_category, methods=["PATCH"]),
            Route(ctx.base + "/categories/{kid}", delete_category, methods=["DELETE"]),
            Route(ctx.base + "/sources/{name}/category", file_source, methods=["PUT"])]
