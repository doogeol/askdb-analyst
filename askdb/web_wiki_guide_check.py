"""Model work is opt-in, foreground questions keep priority, and checking never edits the wiki."""
from __future__ import annotations

import asyncio
import contextlib

from starlette.routing import Route

from . import (aijobs, app_usage, apps, backends, connections, document_language, runq, wiki, wiki_build,
               wiki_guide, wiki_guide_check as checks, worksync)

TARGET = "guide:check"


def current(hub):
    return next((state for state in reversed(list(hub.ai_jobs.values())) if state.get("target") == TARGET), None)


def ready(ctx, hub, *, writing=True):
    if writing:
        ctx.refuse_sync(hub, "동기화가 끝난 뒤 다시 시도하세요.")
    busy = any(s.get("target") in (TARGET, "guide:sample") for s in aijobs.running(hub, "wiki_guide"))
    if hub.wiki.get("running") or busy:
        raise ctx.ApiError(409, "위키 만들기·시험 빌드·점검이 끝난 뒤 다시 시도하세요.", "busy")


async def local(ctx, function, *args):
    try:
        return await ctx.blocking(function, *args)
    except wiki_guide.GuideError as exc:
        raise ctx.ApiError(400, str(exc), "bad_guide") from None
    except wiki.WikiError as exc:
        raise ctx.ApiError(exc.status, str(exc), exc.code) from None


async def start(ctx, project, hub, model, task, title, *, writing=True):
    choice = None
    if model:
        _, choice, ai = await ctx.blocking(connections.current_for, "wiki")
        if not project.warehouse.is_file():
            raise ctx.ApiError(409, "먼저 자료를 동기화하세요.", "no_warehouse")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if choice.backend in apps.ADAPTERS and (reason := app_usage.refusal(choice.backend, "wiki_build")):
            raise ctx.ApiError(409, reason, "ai_not_ready")
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트가 끝난 뒤 다시 시도하세요.", "busy")

    async def work(say):
        try:
            if not model:
                return await task(say, None)
            purpose = apps.purpose("wiki_build") if choice.backend in apps.ADAPTERS else contextlib.nullcontext()
            with purpose, wiki_build.empty_project() as root:
                async def call(prompt):
                    while hub.asks:
                        say("queued")
                        await asyncio.sleep(0.25)
                    if (writing and hub.sync["running"]) or hub.wiki.get("running"):
                        raise wiki.Conflict("다른 작업이 시작되어 점검을 멈췄습니다.")
                    prompt = document_language.told(prompt)
                    if len(prompt) > wiki_build.MAX_PROMPT:
                        raise wiki.WikiError("문서가 길어 한 번에 점검할 수 없습니다.")
                    async with ctx.slots.take(choice.backend, priority=runq.BACKGROUND):
                        return await backends.complete(choice, prompt, root)

                return await task(say, call)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        except wiki_guide.GuideError as exc:
            raise ctx.ApiError(400, str(exc), "bad_guide") from None

    ready(ctx, hub, writing=writing)
    job = aijobs.start(ctx, hub, "wiki_guide", work, title=title, target=TARGET)
    return {"id": job["id"]}, 202


async def change(ctx, project, hub, path, sha, data):
    ready(ctx, hub)
    if data["action"] != "conform":
        async with hub.edit:
            ready(ctx, hub)
            return await local(ctx, checks.change, project, path, sha, data)
    guide, outline, _, _ = await local(ctx, checks.one, project, path, sha, data)
    versions = {"guide_version": guide["version"], "outline_version": outline["version"]}

    async def conform(say, call):
        say("model")
        proposal = await checks.rewrite(project, path, sha, versions, call)
        say("save")
        async with hub.edit:
            ctx.refuse_sync(hub, "동기화가 끝난 뒤 다시 시도하세요.")
            result = await local(ctx, checks.apply, project, path, sha, versions, proposal)
            await worksync.index_pages(ctx, hub, project)
            return result

    return await start(ctx, project, hub, True, conform, "가이드에 맞게 다시 쓰기")


def routes(ctx):
    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        job = current(hub)
        if request.query_params.get("progress") == "1" and job and job["running"]:
            return {"job": aijobs.public(job)}
        report = await local(ctx, checks.report, project)
        return {**report, "job": aijobs.public(job) if job else None}

    @ctx.api
    async def check(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        model, paths, budget = data.get("model", False), data.get("pages"), data.get("max_calls", checks.BUDGET)
        if type(model) is not bool or type(budget) is not int or not 1 <= budget <= checks.LIMIT:
            raise ctx.ApiError(400, f"AI 사용 여부와 요청 한도(1~{checks.LIMIT})를 확인하세요.")
        if paths is not None and (not isinstance(paths, list) or not 1 <= len(paths) <= 2000 or
                                  any(not isinstance(p, str) or len(p) > 400 for p in paths)):
            raise ctx.ApiError(400, "점검할 문서 목록을 확인하세요.")
        plan = await local(ctx, checks.report, project, set(paths) if paths else None)
        if any(data.get(k, plan[k]) != plan[k] for k in ("guide_version", "outline_version")):
            raise ctx.ApiError(409, checks.STALE, "stale")
        model = model and bool(plan["counts"]["unchecked"])

        async def run(say, call):
            if not model:
                return {"kind": "check", "calls": 0, "checked": plan["counts"]["pages"]}
            return await checks.check_model(project, plan, budget, call, say)

        # Review only reads page files and writes cached verdicts, never the guide or index.
        return await start(ctx, project, hub, model, run, "가이드 준수 점검", writing=False)

    @ctx.api
    async def stop(request):
        _, _, hub = ctx.open_project(request)
        data = await ctx.body(request)
        job = current(hub)
        if not job or data.get("id", job["id"]) != job["id"] or not job["running"]:
            return {"cancelled": False}
        return {"cancelled": await aijobs.stop(job)}

    base = ctx.base + "/wiki/guide/check"
    return [Route(base, show), Route(base, check, methods=["POST"]), Route(base + "/cancel", stop, methods=["POST"])]
