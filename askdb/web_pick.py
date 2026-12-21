"""Web server: the system's file and folder dialog, the check of a picked or typed path, the page's
own browser for when no dialog can be shown, and showing a path in the file manager (askdb/pick.py).
`ctx` is built by `web.create_app`. A path is only ever in a request body, never in a URL.

The dialog opens on the PC the server runs on. That is the person's own PC only when the server is
reached over loopback TCP: a server for another PC (`control.remote`) or one reached through an SSH
tunnel (`control.socket_path`) answers "fallback", and the page lists that machine's folders itself."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from . import lanaccess, osdep, pick
from .config import Project

LOOPBACK = ("127.0.0.1", "::1")
LIST_SECONDS = 5.0
NOT_LOCAL = "이 PC에서 연 askdb 에서만 쓸 수 있습니다."
NOT_HERE = "다른 PC의 askdb 라서 이 PC의 파일 탐색기로 열 수 없습니다."


def popen(argv: list[str]) -> None:
    """The seam that starts the file manager (tests replace it)."""
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **osdep.detached_options())


def routes(ctx) -> list:
    from starlette.routing import Route

    picker = getattr(ctx, "picker", None) or pick.Picker()
    ctx.picker = picker  # tests reach it through app.state.ctx

    def elsewhere() -> bool:
        """Whether the dialog would open on another machine than the person's."""
        control = ctx.control
        return control is not None and bool(control.remote or control.socket_path)

    def local_only(request) -> None:
        """Belt and braces on top of Guard: a TCP request must come from loopback. Over the Unix
        socket of a tunnel there is no address; `elsewhere` already says what to do there."""
        if ctx.control is not None and ctx.control.socket_path:
            return
        host = request.client.host if request.client else ""
        if host not in LOOPBACK or not lanaccess.arrived_locally(request.scope):  # the 127.0.0.1 socket only
            raise ctx.ApiError(403, NOT_LOCAL, "not_local")

    def refused(exc: pick.PickError):
        return ctx.ApiError(409 if exc.code == "busy" else 400, str(exc), exc.code)

    @ctx.api
    async def start_pick(request):
        local_only(request)
        data = await ctx.body(request)
        if elsewhere():
            return {"status": "fallback", "reason": "remote"}
        try:
            return await picker.start(data.get("kind"), data.get("title"), data.get("filters"),
                                      data.get("initial"), data.get("name"))
        except pick.PickError as exc:
            raise refused(exc) from None

    @ctx.api
    async def cancel_pick(request):
        local_only(request)
        await ctx.body(request)
        return {"cancelled": picker.cancel()}

    @ctx.api
    async def show_pick(request):
        local_only(request)
        return picker.state()

    def sources_of(name) -> list[str]:
        """The paths of a project's folder sources (a registered Outlook file counts as its file)."""
        if not isinstance(name, str) or name not in ctx.project_names():
            raise ctx.ApiError(404, "없는 프로젝트입니다.", "not_found")
        try:
            config = Project(ctx.workspace / name).load()
        except (OSError, SystemExit, ValueError):
            return []
        found = []
        for source in config.get("sources") or []:
            if isinstance(source, dict) and source.get("type") == "folder" and isinstance(source.get("path"), str):
                file = source.get("file")
                found.append(str(Path(source["path"]) / file) if isinstance(file, str) else source["path"])
        return found

    def text(data: dict, key: str = "path") -> str:
        value = data.get(key)
        if not isinstance(value, str):
            raise ctx.ApiError(400, f"{key}: 문자열이어야 합니다.", "bad_path")
        return value[:2000]

    @ctx.api
    async def check_pick(request):
        local_only(request)
        data = await ctx.body(request)
        path, want, purpose = text(data), data.get("want", "either"), data.get("purpose")
        project = data.get("project")
        listed = await ctx.blocking(sources_of, project) if project is not None else None
        try:
            return await ctx.blocking(pick.check_path, path, want, purpose, listed)
        except pick.PickError as exc:
            raise refused(exc) from None

    @ctx.api
    async def list_pick(request):
        local_only(request)
        data = await ctx.body(request)
        path = None if data.get("path") is None else text(data)
        files = ctx.boolean(data, "files", False)
        hidden = ctx.boolean(data, "show_hidden", False)
        try:
            return await asyncio.wait_for(ctx.blocking(pick.list_dir, path, files, data.get("filters"),
                                                       query=data.get("query", ""), offset=data.get("offset", 0),
                                                       show_hidden=hidden),
                                          LIST_SECONDS)
        except asyncio.TimeoutError:
            raise ctx.ApiError(503, "응답 없음: 폴더를 읽는 데 너무 오래 걸립니다. 연결을 확인하세요.", "timeout") from None
        except pick.PickError as exc:
            raise refused(exc) from None
        except OSError as exc:
            raise ctx.ApiError(400, f"폴더를 읽을 수 없습니다 ({exc.strerror or type(exc).__name__}).",
                               "unreadable") from None

    @ctx.api
    async def reveal_pick(request):
        local_only(request)
        data = await ctx.body(request)
        if elsewhere():
            raise ctx.ApiError(403, NOT_HERE, "remote")
        path, select = text(data), ctx.boolean(data, "select", True)
        report = await ctx.blocking(pick.check_path, path, "either")
        if report["problems"]:
            raise ctx.ApiError(400, report["problems"][0]["text"], "problems", report=report)
        argv = osdep.reveal_argv(report["path"], select=select or report["kind"] == "file")
        try:
            await ctx.blocking(popen, argv)
        except OSError as exc:
            raise ctx.ApiError(400, f"파일 탐색기를 열 수 없습니다 ({exc.strerror or type(exc).__name__}).",
                               "failed") from None
        return {"revealed": True, "path": report["path"], "display": report["display"]}

    return [Route("/api/pick", start_pick, methods=["POST"]), Route("/api/pick", show_pick, methods=["GET"]),
            Route("/api/pick/cancel", cancel_pick, methods=["POST"]),
            Route("/api/pick/check", check_pick, methods=["POST"]),
            Route("/api/pick/list", list_pick, methods=["POST"]),
            Route("/api/pick/reveal", reveal_pick, methods=["POST"])]
