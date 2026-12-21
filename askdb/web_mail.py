"""Local-only PST consent and preview. None of these routes asks Outlook to quit."""
from __future__ import annotations

import asyncio
import datetime as dt

from starlette.routing import Route

from . import backends, outlook_close as oc, outlook_live


def routes(ctx):
    def local(request):
        ctx.here_only(request)
        if getattr(ctx.control, "remote", False):
            raise ctx.ApiError(403, "Outlook 설정은 이 PC에서만 바꿀 수 있습니다.")

    def windows():
        if not outlook_live.on_windows():
            raise ctx.ApiError(400, "Windows 클래식 Outlook에서만 사용할 수 있습니다.")

    @ctx.api
    async def config(request):
        local(request)
        if request.method == "PUT":
            windows()
            data = await ctx.body(request)
            agree = data.pop("agree", False)
            if data.get("allow") is True and agree is not True:
                raise ctx.ApiError(400, "Outlook 자동 종료 허용을 확인하세요.")
            try:
                await ctx.blocking(backends.update_settings, {"outlook_close": oc.checked(data)})
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        return {"windows": outlook_live.on_windows(), "settings": await ctx.blocking(oc.settings)}

    @ctx.api
    async def consent(request):
        local(request)
        windows()
        _, project, hub = ctx.open_project(request)
        name = request.path_params["name"]
        data = await ctx.body(request)
        on = ctx.boolean(data, "on", False)
        if on and data.get("agree") is not True:
            raise ctx.ApiError(400, "이 PST 자료에서 Outlook을 잠깐 닫아도 되는지 확인하세요.")
        reopen = data.get("reopen")
        if reopen is not None and reopen not in oc.REOPEN:
            raise ctx.ApiError(400, "다시 여는 방법을 선택하세요.")
        always = ctx.boolean(data, "always", False)

        def save():
            saved = project.load()
            source = next((s for s in saved["sources"] if s["name"] == name), None)
            if not source or not oc.target(source):
                raise ctx.ApiError(404, "등록된 PST 자료를 찾을 수 없습니다.", "not_found")
            if on:
                if not oc.settings()["allow"]:
                    raise ctx.ApiError(409, "먼저 설정 › 메일에서 Outlook 자동 종료를 허용하세요.")
                source["outlook_close"] = {"on": True, "always": always, "reopen": reopen,
                                          "consent_at": dt.datetime.now().astimezone().isoformat()}
                project.save(saved)
                oc.grant(project, source, True)
            else:
                oc.grant(project, source, False)
                source.pop("outlook_close", None)
                project.save(saved)
            return {"on": on}

        async with hub.edit:
            ctx.edit_ok(hub)
            return await ctx.blocking(save)

    @ctx.api
    async def preview(request):
        local(request)
        _, project, _ = ctx.open_project(request)
        only = request.query_params.getlist("source")
        result = await ctx.blocking(oc.probe, project, only or None)
        return {**result, "reasons": [oc.BLOCKERS[code] for code in result["blockers"]]}

    async def recover():
        if outlook_live.on_windows() and not getattr(ctx.control, "remote", False) and oc.marker().is_file():
            await asyncio.to_thread(oc.recover_local)

    ctx.startup_hooks.append(recover)
    return [Route("/api/outlook-close", config, methods=["GET", "PUT"]),
            Route(ctx.base + "/outlook-close", preview, methods=["GET"]),
            Route(ctx.base + "/sources/{name}/outlook-close", consent, methods=["POST"])]
