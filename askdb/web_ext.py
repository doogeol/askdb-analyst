"""Web server: 설정 › 외부 도구 (MCP servers and skills), the chat's picker and the '물어보고 실행' answers.

No answer carries a secret value: only whether one is kept. Starting a server (도구 목록 가져오기) runs
a program on this PC, so it happens only when the request says the person pressed that button.
"""
from __future__ import annotations

import asyncio

from starlette.routing import Route

from . import ext_registry as registry
from . import ext_runtime

FETCH_TIMEOUT = 60  # seconds for starting a server and reading its tool list on the settings screen


async def fetch_tools(sid: str) -> dict:
    """Start (or connect to) the server once, read its identity and tool list, and stop it."""
    from . import ext_mcp

    server = registry.server_of(registry.load(), sid)
    problem = registry.policy_problem(server)
    if problem:
        raise registry.RegistryError(problem)
    launch = registry.resolve_launch(server)
    expected = registry.digest(registry.launch_key(server))
    stderr = ""
    try:
        async with asyncio.timeout(FETCH_TIMEOUT):
            async with ext_mcp.connect(launch) as client:
                try:
                    raw = await client.list_tools()
                finally:
                    stderr = client.stderr_tail()
                info = client.info
    except TimeoutError:
        raise registry.RegistryError(f"{FETCH_TIMEOUT}초 안에 도구 목록을 받지 못했습니다. 서버를 종료했습니다.") from None
    except ext_mcp.McpError as exc:
        raise registry.RegistryError(str(exc)) from None
    except ValueError as exc:
        raise registry.RegistryError(str(exc)) from None
    stored = registry.store_review(sid, info, raw, expected)
    return {"server": registry.server_view(stored, registry.policy()), "stderr": stderr[-4000:]}


def routes(ctx) -> list:
    ApiError = ctx.ApiError

    def refused(exc: Exception):
        return ApiError(400, str(exc), "ext_refused")

    def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
        """`ctx.extra_hooks`: the skills that apply and the external tools picked in the chat."""
        if node.get("mode") == "plain":  # 일반 대화 offers no external tool, not even when it looks data up
            data = {**data, "ext_tools": None}
        if data.get("ext_tools") is None and data.get("skills") is None and not registry.path().is_file():
            return [], None, {}
        try:
            notes, fields = ext_runtime.plan(str(data.get("question") or ""), data.get("ext_tools"), data.get("skills"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return notes, None, fields

    def answer_hook(project, hub, ask, found) -> dict:
        """`ctx.answer_hooks`: the external calls of the answer for the 근거 panel (no result text)."""
        calls = ext_runtime.calls_of(ask.id)
        return {"ext_calls": calls} if calls else {}

    answer_hook.without_answer = True  # a call that was made is shown even when the answer failed
    ctx.extra_hooks.append(extra_hook)
    ctx.answer_hooks.append(answer_hook)

    def guarded(function, *args):
        try:
            return function(*args)
        except registry.RegistryError as exc:
            raise refused(exc) from None

    async def run(function, *args):
        try:
            return await ctx.blocking(function, *args)
        except registry.RegistryError as exc:
            raise refused(exc) from None

    @ctx.api
    async def show(request):
        return await ctx.blocking(registry.view)

    @ctx.api
    async def add(request):
        data = await ctx.body(request)
        entry = guarded(registry.add_server, data)  # no await: two adds cannot interleave the file
        return {"id": entry["id"], **(await ctx.blocking(registry.view))}

    @ctx.api
    async def change(request):
        data = await ctx.body(request)
        guarded(registry.change_server, request.path_params["sid"], data)
        return await ctx.blocking(registry.view)

    @ctx.api
    async def remove(request):
        guarded(registry.remove_server, request.path_params["sid"])
        return await ctx.blocking(registry.view)

    @ctx.api
    async def fetch(request):
        data = await ctx.body(request)
        if data.get("confirm") is not True:  # it runs a program: only after the person pressed the button
            raise ApiError(400, "도구 목록 가져오기는 서버를 실행합니다. 화면에서 확인한 뒤 누르세요.")
        try:
            return await fetch_tools(request.path_params["sid"])
        except registry.RegistryError as exc:
            raise refused(exc) from None

    @ctx.api
    async def acknowledge(request):
        data = await ctx.body(request)
        if data.get("confirm") is not True:
            raise ApiError(400, "동의를 확인하지 못했습니다.")
        guarded(registry.acknowledge, request.path_params["sid"])
        return await ctx.blocking(registry.view)

    @ctx.api
    async def revoke(request):
        guarded(registry.revoke, request.path_params["sid"])
        return await ctx.blocking(registry.view)

    @ctx.api
    async def set_mode(request):
        data = await ctx.body(request)
        guarded(registry.set_mode, request.path_params["sid"], ctx.string(data, "tool", 200),
                data.get("mode"), data.get("confirm_auto") is True)
        return await ctx.blocking(registry.view)

    @ctx.api
    async def put_secret(request):
        data = await ctx.body(request)
        which = data.get("which")
        if which not in ("env", "header"):
            raise ApiError(400, "which: env 또는 header 입니다.")
        name = ctx.string(data, "name", 100)
        if data.get("clear") is True:
            await run(registry.clear_secret, request.path_params["sid"], which, name)
        else:
            await run(registry.set_secret, request.path_params["sid"], which, name, data.get("value"))
        return await ctx.blocking(registry.view)

    @ctx.api
    async def candidates(request):
        return {"files": await ctx.blocking(registry.import_candidates)}

    @ctx.api
    async def scan(request):
        data = await ctx.body(request)
        return await run(registry.scan_import, data.get("path"))

    @ctx.api
    async def do_import(request):
        data = await ctx.body(request)
        names = data.get("names")
        if not (isinstance(names, list) and all(isinstance(n, str) for n in names) and len(names) <= registry.MAX_SERVERS):
            raise ApiError(400, "names: 가져올 서버 이름 목록이어야 합니다.")
        added = await run(registry.import_servers, data.get("path"), names)
        return {"added": len(added), **(await ctx.blocking(registry.view))}

    @ctx.api
    async def skill_preview(request):
        data = await ctx.body(request)
        return await run(registry.preview_skill, data.get("path"))

    @ctx.api
    async def skill_add(request):
        data = await ctx.body(request)
        expected = data.get("hash")
        entry = await run(registry.add_skill, data.get("path"), expected if isinstance(expected, str) else None)
        if data.get("consent") is True:  # the full text was shown with the notice, and agreed to
            await run(registry.consent_skill, entry["id"], entry["hash"])
        return {"id": entry["id"], **(await ctx.blocking(registry.view))}

    @ctx.api
    async def skill_text(request):
        data = await ctx.blocking(registry.load)
        skill = guarded(registry.skill_of, data, request.path_params["kid"])
        found = await run(registry.preview_skill, skill["path"])
        return {"body": found["body"], "hash": found["hash"], "changed": found["hash"] != skill["hash"],
                "files": found["files"], "warnings": found["warnings"]}

    @ctx.api
    async def skill_consent(request):
        data = await ctx.body(request)
        guarded(registry.consent_skill, request.path_params["kid"], ctx.string(data, "hash", 100))
        return await ctx.blocking(registry.view)

    @ctx.api
    async def skill_refresh(request):
        await run(registry.refresh_skill, request.path_params["kid"])
        return await ctx.blocking(registry.view)

    @ctx.api
    async def skill_put(request):
        data = await ctx.body(request)
        guarded(registry.set_skill, request.path_params["kid"], data.get("default_on"))
        return await ctx.blocking(registry.view)

    @ctx.api
    async def skill_remove(request):
        guarded(registry.remove_skill, request.path_params["kid"])
        return await ctx.blocking(registry.view)

    @ctx.api
    async def export(request):
        return await ctx.blocking(registry.export_view)

    @ctx.api
    async def import_backup(request):
        data = await ctx.body(request)
        result = await run(registry.import_export, data.get("data"))
        return {**result, **(await ctx.blocking(registry.view))}

    @ctx.api
    async def choices(request):
        return await ctx.blocking(registry.choices)

    @ctx.api
    async def audit(request):
        return {"lines": await ctx.blocking(registry.audit_lines)}

    @ctx.api
    async def show_pending(request):
        chat = request.query_params.get("chat")
        if not chat:  # never every chat's waiting arguments at once
            raise ApiError(400, "chat: 대화를 지정해야 합니다.")
        return {"pending": ext_runtime.pending(chat)}

    @ctx.api
    async def answer_pending(request):
        data = await ctx.body(request)
        allow, remember = data.get("allow"), data.get("remember", False)
        if not isinstance(allow, bool) or not isinstance(remember, bool):
            raise ApiError(400, "allow, remember: true 또는 false 여야 합니다.")
        chat = ctx.string(data, "chat", 200)
        if not ext_runtime.answer(request.path_params["aid"], allow, remember, chat):
            raise ApiError(409, "이미 끝난 요청입니다.", "stale")
        return {}

    base = "/api/ext"
    return [Route(base, show, methods=["GET"]),
            Route(base + "/servers", add, methods=["POST"]),
            Route(base + "/servers/{sid}", change, methods=["PUT"]),
            Route(base + "/servers/{sid}", remove, methods=["DELETE"]),
            Route(base + "/servers/{sid}/fetch", fetch, methods=["POST"]),
            Route(base + "/servers/{sid}/ack", acknowledge, methods=["POST"]),
            Route(base + "/servers/{sid}/revoke", revoke, methods=["POST"]),
            Route(base + "/servers/{sid}/mode", set_mode, methods=["PUT"]),
            Route(base + "/servers/{sid}/secret", put_secret, methods=["PUT"]),
            Route(base + "/import/candidates", candidates, methods=["GET"]),
            Route(base + "/import/scan", scan, methods=["POST"]),
            Route(base + "/import", do_import, methods=["POST"]),
            Route(base + "/skills/preview", skill_preview, methods=["POST"]),
            Route(base + "/skills", skill_add, methods=["POST"]),
            Route(base + "/skills/{kid}/text", skill_text, methods=["GET"]),
            Route(base + "/skills/{kid}/consent", skill_consent, methods=["POST"]),
            Route(base + "/skills/{kid}/refresh", skill_refresh, methods=["POST"]),
            Route(base + "/skills/{kid}", skill_put, methods=["PUT"]),
            Route(base + "/skills/{kid}", skill_remove, methods=["DELETE"]),
            Route(base + "/export", export, methods=["GET"]),
            Route(base + "/backup", import_backup, methods=["POST"]),
            Route(base + "/choices", choices, methods=["GET"]),
            Route(base + "/audit", audit, methods=["GET"]),
            Route(base + "/pending", show_pending, methods=["GET"]),
            Route(base + "/pending/{aid}", answer_pending, methods=["POST"])]
