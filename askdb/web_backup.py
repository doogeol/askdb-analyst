"""Web server: backup and restore (design v07 section 8). `ctx` is built by `web.create_app`.

No route sends or receives the bytes of a backup: the browser learns the folder and the names.
A backup needs no `hub.edit` and may run beside a question; only a sync of the same project
refuses it. A folder typed in a request is read only by `scan`, through `location.check`; it comes
back as a token (`place`), and every later request names the token, never a path.
"""
from __future__ import annotations

import asyncio
import re
import secrets
import traceback
from collections import OrderedDict
from pathlib import Path

from starlette.routing import Route

from . import backup, location, prefsbackup, projname

TOKEN = re.compile(r"[0-9a-f]{16}")
PLACES = 8  # scanned folders remembered, for this run
SCAN_SECONDS = 20.0


def routes(ctx) -> list:
    scanned: OrderedDict[str, Path] = OrderedDict()  # token -> the resolved folder `check` passed
    checking: set[tuple] = set()  # (token or None, file) being checked now
    restoring = {"running": False, "file": None, "name": None, "title": None, "error": None, "folder_sources": 0}  # one at a time
    ctx.activity_hooks.append(lambda: [{"kind": "restore", "project": restoring["name"],
                                        "text": f"백업/복원 중: {restoring.get('title') or restoring['name']}"}] if restoring["running"] else [])
    ctx.activity_hooks.append(lambda: [{"kind": "carry", "text": "백업 파일을 백업 폴더로 옮기는 중"}]
                              if backup.CARRY["running"] else [])

    async def run(function, *args):
        try:
            return await ctx.blocking(function, *args)
        except backup.BackupError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    def state(hub) -> dict:
        found = {"running": bool(hub.backup.get("running")), "file": hub.backup.get("file"),
                 "error": hub.backup.get("error")}
        if hub.backup.get("kind") == "export":  # the dialog of 내보내기 reads these two
            found.update(kind="export", export=hub.backup.get("export"))
        return found

    def listing() -> dict:
        done = dict(restoring)  # before the files are looked at
        places = backup.place(ctx.workspace)
        return {"folder": str(places.main), "backups": backup.list_backups(ctx.workspace), "restore": done,
                "spool": {"folder": str(places.spool), "count": backup.spool_count(ctx.workspace)} if places.custom else None,
                "carry": dict(backup.CARRY), "checking": sorted(file for token, file in checking if token is None)}

    def remember(folder: Path) -> str:
        """The token of a folder that `location.check` passed (the same one when it is known)."""
        token = next((key for key, value in scanned.items() if value == folder), None)
        if token is None:
            token = secrets.token_hex(8)
            scanned[token] = folder
            while len(scanned) > PLACES:
                scanned.popitem(last=False)
        else:
            scanned.move_to_end(token)
        return token

    async def folder_of(token) -> Path | None:
        """The folder a token stands for, checked again now (T4), or None for no token."""
        if token is None:
            return None
        if not (isinstance(token, str) and TOKEN.fullmatch(token) and token in scanned):
            raise ctx.ApiError(404, "찾아 둔 폴더가 아닙니다. 폴더를 다시 찾아 보세요.", "no_place")
        report = await ctx.blocking(location.check, str(scanned[token]), "scan", None)
        if report["problems"]:
            raise ctx.ApiError(400, report["problems"][0]["text"], "problems", report=report)
        return Path(report["path"])

    def restore(file: str, name: str, folder: Path | None, title: str) -> None:
        error, listed = None, 0
        try:
            listed = backup.restore(ctx.workspace, file, name, folder, title)
            ctx.hubs.pop(name, None)  # of a folder of that name that was removed by hand
        except BaseException as exc:
            traceback.print_exc()
            error = backup.describe(exc)
        restoring.update(running=False, error=error, folder_sources=listed)  # the callout of an import counts them

    @ctx.api
    async def list_backups(request):
        return await ctx.blocking(listing)

    @ctx.api
    async def delete_backup(request):
        data = await ctx.body(request)
        file = ctx.string(data, "file", 300)
        if data.get("place") is not None:  # a scanned folder is only read from
            await folder_of(data.get("place"))  # an unknown token is still 404 `no_place`
            raise ctx.ApiError(400, "다른 폴더의 백업은 여기서 지울 수 없습니다.", "read_only")
        await run(backup.delete, ctx.workspace, file, None)
        return {"deleted": file}

    @ctx.api
    async def restore_backup(request):
        data = await ctx.body(request)
        file = ctx.string(data, "file", 300)
        given = data.get("name")  # the display name; its folder is made from it (projname)
        folder = await folder_of(data.get("place"))
        await run(backup.find, ctx.workspace, file, folder)
        titles = await ctx.blocking(lambda: [projname.title_of(ctx.workspace / n) for n in ctx.project_names()])
        try:
            name, title = projname.resolve_new(given, ctx.workspace, titles)
        except projname.BadName as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        await run(backup.check_name, ctx.workspace, name)
        if restoring["running"]:  # no await from here to the thread
            raise ctx.ApiError(409, "다른 복원이 진행 중입니다.", "busy")
        restoring.update(running=True, file=file, name=name, title=title, error=None, folder_sources=0)
        backup.start(restore, file, name, folder, title)
        return {"id": name, "name": title}, 202

    @ctx.api
    async def scan_folder(request):
        """The zips of a folder somebody typed: the one place a folder from a request is read."""
        text = ctx.string(await ctx.body(request), "folder", 2000)
        report = await ctx.blocking(location.check, text, "scan", None)  # the gate
        if report["problems"]:
            raise ctx.ApiError(400, report["problems"][0]["text"], "problems", report=report)
        folder = Path(report["path"])
        try:
            found = await asyncio.wait_for(ctx.blocking(backup.scan, folder), SCAN_SECONDS)
        except asyncio.TimeoutError:
            raise ctx.ApiError(503, "응답 없음: 폴더를 읽는 데 너무 오래 걸립니다. 연결을 확인하세요.", "timeout") from None
        except OSError as exc:
            raise ctx.ApiError(400, f"폴더를 읽을 수 없습니다 ({exc.strerror or type(exc).__name__}).", "unreadable") from None
        token = remember(folder)
        return {"place": token, "folder": str(folder), "backups": [item for item, _ in found],
                "checking": sorted(file for key, file in checking if key == token)}

    def run_check(token, file: str, folder: Path | None) -> None:
        try:
            backup.check_file(ctx.workspace, file, folder)
        except BaseException:
            traceback.print_exc()
        finally:
            checking.discard((token, file))

    @ctx.api
    async def check_backup(request):
        data = await ctx.body(request)
        file = ctx.string(data, "file", 300)
        token = data.get("place")
        folder = await folder_of(token)
        await run(backup.find, ctx.workspace, file, folder)  # 404 for a name that is not listed
        checking.add((token, file))  # no await from here to the thread
        backup.start(run_check, token, file, folder)
        return {}, 202

    @ctx.api
    async def carry_backups(request):
        await ctx.body(request)
        if not backup.start_carry(ctx.workspace):
            raise ctx.ApiError(409, "이미 옮기는 중입니다.", "busy")
        return {}, 202

    @ctx.api
    async def export_target(request):
        """A folder for a bundle, typed by the person: checked for the purpose "export" (the write test
        and the free space are in it), and remembered as a token like a scanned folder. Nothing is made
        here; `backup.create` checks the folder again and makes its one missing level."""
        text = ctx.string(await ctx.body(request), "folder", 2000)
        report = await ctx.blocking(location.check, text, "export", ctx.workspace)  # the gate
        if report["problems"]:
            raise ctx.ApiError(400, report["problems"][0]["text"], "problems", report=report)
        return {"place": remember(Path(report["path"])), "folder": report["path"]}

    @ctx.api
    async def make_export(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        chosen = data.get("with", {})
        names = (*backup.EXPORT_OPTIONS, "reports")
        if not (isinstance(chosen, dict) and set(chosen) <= set(names) and all(isinstance(v, bool) for v in chosen.values())):
            raise ctx.ApiError(400, "with: wiki, dashboards, chats, uploads, reports 를 true 나 false 로 적어야 합니다.", "bad_with")
        options = {name for name in backup.EXPORT_OPTIONS if chosen.get(name, True)}  # on unless unticked
        token = data.get("place")
        target = None
        if token is not None:
            if not (isinstance(token, str) and TOKEN.fullmatch(token) and token in scanned):
                raise ctx.ApiError(404, "찾아 둔 폴더가 아닙니다. 폴더를 다시 확인하세요.", "no_place")
            target = scanned[token]  # `backup.create` checks it again, with the purpose "export"
        # No await from here to the thread.
        if hub.sync["running"]:
            raise ctx.ApiError(409, "동기화 중에는 백업할 수 없습니다.", "busy")
        if hub.backup.get("running"):
            raise ctx.ApiError(409, "백업이 이미 진행 중입니다.", "busy")
        backup.begin(hub, project, "export", bool(chosen.get("reports", False)), options, target)
        return {}, 202

    @ctx.api
    async def make_backup(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        with_reports = ctx.boolean(data, "with_reports", False)
        with_settings = ctx.boolean(data, "with_settings", False)  # 설정 포함: a settings backup beside it
        # No await from here to the thread.
        if hub.sync["running"]:
            raise ctx.ApiError(409, "동기화 중에는 백업할 수 없습니다.", "busy")
        if hub.backup.get("running"):
            raise ctx.ApiError(409, "백업이 이미 진행 중입니다.", "busy")
        backup.begin(hub, project, "manual", with_reports)
        if not with_settings:
            return {}, 202
        # A file of its own (never inside the project's zip), in the same folder; never the API keys.
        places = backup.place(ctx.workspace)
        folder = places.main if places.custom and places.readable and places.main.is_dir() else places.spool
        try:
            made = await ctx.blocking(prefsbackup.create, folder)
        except (prefsbackup.ArchiveError, OSError) as exc:
            return {"settings_error": f"설정 백업을 만들지 못했습니다: {exc}"}, 202
        return {"settings_file": made.name}, 202

    @ctx.api
    async def show_backup(request):
        _, _, hub = ctx.open_project(request)
        return state(hub)

    @ctx.api
    async def show_auto(request):
        _, project, _ = ctx.open_project(request)
        return {"every": await ctx.blocking(backup.every, project)}

    @ctx.api
    async def put_auto(request):
        _, project, hub = ctx.open_project(request)
        value = (await ctx.body(request)).get("every")
        if not (isinstance(value, str) and value in backup.EVERY):
            raise ctx.ApiError(400, "every 는 off, daily, weekly 중 하나입니다.")
        async with hub.edit:
            await ctx.blocking(backup.set_every, project, value)
        return {"every": value}

    one = ctx.base + "/backup"
    return [Route("/api/backups", list_backups, methods=["GET"]),
            Route("/api/backups", delete_backup, methods=["DELETE"]),
            Route("/api/backups/restore", restore_backup, methods=["POST"]),
            Route("/api/backups/scan", scan_folder, methods=["POST"]),
            Route("/api/backups/check", check_backup, methods=["POST"]),
            Route("/api/backups/carry", carry_backups, methods=["POST"]),
            Route("/api/backups/target", export_target, methods=["POST"]),
            Route(one, make_backup, methods=["POST"]),
            Route(ctx.base + "/export", make_export, methods=["POST"]),
            Route(one, show_backup, methods=["GET"]),
            Route(one + "/auto", show_auto, methods=["GET"]),
            Route(one + "/auto", put_auto, methods=["PUT"])]
