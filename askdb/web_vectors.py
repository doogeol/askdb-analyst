"""Web server: 설정 › 의미 검색 (AI 검색 색인). `ctx` is built by `web.create_app`.

The settings are the person's (settings.json: `semantic`, `semantic_auto`); the index and its job
belong to each project. Actions: 업데이트 · 새로 만들기 · 일시정지 · 재개 · 중지 · 점검 · 시험 · 장치 시험 · 검색해 보기.
계산 장치 (`semantic_device`) and 스레드 수 (`semantic_threads`) are the person's settings too.
The addresses of 0.8.4 stay: /start is 업데이트, /stop is 중지, /rebuild is 새로 만들기.
"""
from __future__ import annotations

from starlette.routing import Route

from . import agent, backends, embed_device, vectors


def hook(project, hub, ask, found) -> dict:
    """`ctx.answer_hooks`: how the answer's documents were found (the 근거 panel's line)."""
    retrieval = getattr(found, "retrieval", None)
    return {"retrieval": retrieval} if isinstance(retrieval, dict) and retrieval else {}


def routes(ctx) -> list:
    base = ctx.base + "/semantic"
    ctx.answer_hooks.append(hook)

    def need_model() -> None:
        if not vectors.present():
            raise ctx.ApiError(409, "의미 검색 모델 파일이 없습니다.", "missing")

    def need_on() -> None:
        need_model()
        if not vectors.enabled():
            raise ctx.ApiError(409, "의미 검색이 꺼져 있습니다. 먼저 켜세요.", "off")

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def put(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        changes = {}
        if "enabled" in data:
            if not isinstance(data["enabled"], bool):
                raise ctx.ApiError(400, "의미 검색 설정은 켜짐/꺼짐(true/false)이어야 합니다.")
            changes["semantic"] = data["enabled"]
        if "auto" in data:
            if data["auto"] not in backends.SEMANTIC_AUTO:
                raise ctx.ApiError(400, "자동 업데이트는 동기화 직후, 유휴일 때만, 끔 중 하나여야 합니다.")
            changes["semantic_auto"] = data["auto"]
        if "device" in data:
            if data["device"] not in embed_device.MODES:
                raise ctx.ApiError(400, "계산 장치는 자동, CPU만, GPU 우선 중 하나여야 합니다.")
            changes["semantic_device"] = data["device"]
        if "threads" in data:
            try:
                changes["semantic_threads"] = embed_device.check_threads(data["threads"])
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        if "memory_mb" in data:
            try:
                changes["semantic_memory_mb"] = embed_device.check_memory(data["memory_mb"])
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        if not changes:
            raise ctx.ApiError(400, "바꿀 설정이 없습니다.")
        try:
            backends.update_settings(changes)  # no await: another change cannot come between
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        if {"semantic_device", "semantic_threads", "semantic_memory_mb"} & set(changes):
            await ctx.blocking(vectors.close_service)  # the next question or job starts on the new setting
        if changes.get("semantic") is False:
            await ctx.blocking(vectors.stop_all)
        elif changes.get("semantic") is True or changes.get("semantic_auto") in ("sync", "idle"):
            await ctx.blocking(vectors.request, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def update(request):
        _, project, _ = ctx.open_project(request)
        need_on()
        await ctx.blocking(vectors.start, project, False)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def rebuild(request):
        _, project, _ = ctx.open_project(request)
        need_on()
        await ctx.blocking(vectors.rebuild, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def pause(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(vectors.pause, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def resume(request):
        _, project, _ = ctx.open_project(request)
        need_on()
        await ctx.blocking(vectors.resume, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def stop(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(vectors.stop, project)
        return await ctx.blocking(vectors.status, project)

    @ctx.api
    async def verify(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(vectors.verify, project)

    @ctx.api
    async def selftest(request):
        ctx.open_project(request)
        need_model()
        return await ctx.blocking(vectors.selftest)

    @ctx.api
    async def benchmark(request):
        ctx.open_project(request)
        need_model()
        data = await ctx.body(request)
        device = data.get("device", "auto")
        if device not in embed_device.MODES:
            raise ctx.ApiError(400, "계산 장치는 자동, CPU만, GPU 우선 중 하나여야 합니다.")
        chunks = data.get("chunks", vectors.BENCH_CHUNKS)
        if not isinstance(chunks, int) or isinstance(chunks, bool) or not 10 <= chunks <= 2000:
            raise ctx.ApiError(400, "시험 조각 수는 10에서 2000 사이여야 합니다.")
        return await ctx.blocking(vectors.benchmark, device, chunks)

    @ctx.api
    async def compare(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        query = data.get("q")
        if not isinstance(query, str) or not query.strip():
            raise ctx.ApiError(400, "검색할 문장을 입력하세요.")
        return await ctx.blocking(agent.compare, project, query[:500])

    @ctx.api
    async def licence(request):
        return {"text": await ctx.blocking(vectors.licence_text)}

    return [Route("/api/settings/semantic/licence", licence, methods=["GET"]),
            Route(base, show, methods=["GET"]), Route(base, put, methods=["PUT"]),
            Route(base + "/update", update, methods=["POST"]), Route(base + "/start", update, methods=["POST"]),
            Route(base + "/rebuild", rebuild, methods=["POST"]),
            Route(base + "/pause", pause, methods=["POST"]), Route(base + "/resume", resume, methods=["POST"]),
            Route(base + "/stop", stop, methods=["POST"]), Route(base + "/verify", verify, methods=["POST"]),
            Route(base + "/selftest", selftest, methods=["POST"]), Route(base + "/benchmark", benchmark, methods=["POST"]), Route(base + "/compare", compare, methods=["POST"])]
