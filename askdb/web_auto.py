"""Web server: automatic sync routes. `ctx` is built by `web.create_app`.

A change waits for other changes to the project's files (`hub.edit`), not for a sync or an
answer: the warehouse is not involved.
"""
from __future__ import annotations

from starlette.routing import Route

from . import autosync, backends, categories
from .config import Project

COPY_MAX = 50  # target projects of one copy


def words(view: dict) -> str:
    """`매일 09:00 외 2건`: the schedule in words (the entries' own, from the planner)."""
    try:
        from . import sync_plan

        return str(sync_plan.words(view.get("entries") or []) or "")
    except Exception:  # the words are a nicety; the schedule still shows
        return ""


def routes(ctx) -> list:
    def shown(project, hub) -> dict:
        view = autosync.view(project, ctx)
        return {**view, "summary": words(view), "running": bool(hub.sync.get("auto") and hub.sync["running"])}

    @ctx.api
    async def show_autosync(request):
        _, project, hub = ctx.open_project(request)
        return shown(project, hub)

    @ctx.api
    async def put_autosync(request):  # noqa: F811 - the old body or {"entries", "paused", "catch_up"}
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        if "entries" in data:
            entries = data["entries"]
            if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
                raise ctx.ApiError(400, "entries 는 객체의 목록이어야 합니다.")
            paused = ctx.boolean(data, "paused", False)
            catch_up = ctx.boolean(data, "catch_up", True)
            async with hub.edit:
                try:  # no await: a run that ends meanwhile cannot be overwritten
                    autosync.change_entries(project, entries, paused, catch_up)
                except ValueError as exc:
                    raise ctx.ApiError(400, str(exc)) from None
                return shown(project, hub)
        if "every" not in data or "paused" not in data:
            raise ctx.ApiError(400, "every 와 paused 가 필요합니다.")
        paused = ctx.boolean(data, "paused", False)
        async with hub.edit:
            try:
                extra = {key: data[key] for key in ("day", "hours", "window", "catch_up") if key in data}
                autosync.change(project, data["every"], data.get("at"), paused, **extra)
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
            return shown(project, hub)

    async def workspace_view() -> dict:
        from . import sync_queue  # the queue module is the scheduler's; read here only

        out = await ctx.blocking(sync_queue.overview, ctx)
        concurrency = (await ctx.blocking(backends.load_settings))[0].get("autosync_concurrency", 2)
        return {**out, "concurrency": concurrency}

    @ctx.api
    async def show_workspace(request):
        return await workspace_view()

    @ctx.api
    async def put_workspace(request):
        data = await ctx.body(request)
        if "concurrency" not in data:
            raise ctx.ApiError(400, "concurrency 가 필요합니다.")
        try:
            backends.update_settings({"autosync_concurrency": data["concurrency"]})  # no await before it is written
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return await workspace_view()

    def lacks(entry: dict, project: Project) -> bool:
        """Whether the scope names a source or a category that `project` does not have."""
        scope = entry.get("scope")
        if not isinstance(scope, dict):
            return False
        names = set(categories.names(project))
        cats = {c["id"] for c in categories.load(project).categories}
        return any(n not in names for n in scope.get("sources") or []) or any(c not in cats for c in scope.get("categories") or [])

    @ctx.api
    async def copy_autosync(request):
        data = await ctx.body(request)
        names = ctx.project_names()
        source, targets = data.get("from"), data.get("to")
        if not isinstance(source, str) or source not in names:
            raise ctx.ApiError(404, "복사할 프로젝트를 찾을 수 없습니다.", "not_found")
        if (not isinstance(targets, list) or not targets or len(targets) > COPY_MAX
                or not all(isinstance(t, str) for t in targets)):
            raise ctx.ApiError(400, "복사할 대상 프로젝트를 골라 주세요.")
        wanted = data.get("entries")
        if wanted is not None and (not isinstance(wanted, list) or not all(isinstance(i, str) for i in wanted)):
            raise ctx.ApiError(400, "entries 는 예약 id의 목록이거나 null 이어야 합니다.")
        replace, widen = ctx.boolean(data, "replace", False), ctx.boolean(data, "widen", False)
        _, source_project, _ = ctx.open_named(source)
        have = [e for e in autosync.view(source_project).get("entries") or [] if wanted is None or e.get("id") in wanted]
        if not have:
            raise ctx.ApiError(400, "복사할 예약이 없습니다.")
        copies = [{k: v for k, v in e.items() if k not in ("id", "next", "legacy")} for e in have]
        results = []
        for target in dict.fromkeys(targets):
            if target not in names or target == source:
                results.append({"project": target, "ok": False, "error": "복사할 수 없는 프로젝트입니다."})
                continue
            _, project, hub = ctx.open_named(target)
            async with hub.edit:
                try:
                    now = autosync.view(project)
                    mine, refused = [], 0
                    for entry in copies:
                        if lacks(entry, project):
                            if not widen:
                                refused += 1
                                continue
                            entry = {**entry, "scope": "all"}
                        mine.append(entry)
                    if refused:
                        raise ValueError(f"이 프로젝트에 없는 자료나 분류가 범위에 있는 예약 {refused}건이 있어 복사하지 않았습니다.")
                    kept = [] if replace else [{k: v for k, v in e.items() if k not in ("next", "legacy")}
                                               for e in now.get("entries") or []]
                    autosync.change_entries(project, kept + mine, bool(now.get("paused")), bool(now.get("catch_up", True)))
                    results.append({"project": target, "ok": True, "error": None})
                except ValueError as exc:
                    results.append({"project": target, "ok": False, "error": str(exc)})
        return {"results": results}

    base = ctx.base + "/autosync"
    return [Route(base, show_autosync, methods=["GET"]), Route(base, put_autosync, methods=["PUT"]),
            Route("/api/autosync", show_workspace, methods=["GET"]), Route("/api/autosync", put_workspace, methods=["PUT"]),
            Route("/api/autosync/copy", copy_autosync, methods=["POST"])]
