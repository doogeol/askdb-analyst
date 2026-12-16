"""Web server: where the projects are kept (design docs/design-storage-location.md §2, §8).
`ctx` is built by `web.create_app`. A folder named in a request reaches the disk only through
`location.check`; a path is only ever in a request body, never in a URL."""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import threading
from pathlib import Path

from . import backends, backup, location, move, osdep, repoint

PINNED = "명령줄(또는 환경 변수 ASKDB_DATA_DIR)로 지정되어 여기서 바꿀 수 없습니다."
BUSY = "먼저 끝내거나 중지해야 하는 작업이 있습니다."
NEEDS_ACCEPT = "확인이 필요한 내용이 있습니다."
MOVING_ALREADY = "이미 옮기는 중입니다."
BROWSE_LIMIT = 500  # names of one folder offered
BROWSE_SCAN = 20_000  # entries of one folder looked at
BROWSE_SECONDS = 5.0


def routes(ctx) -> list:
    from starlette.routing import Route

    place = ctx.place
    moving = {"state": move.new_state(), "cancel": threading.Event(), "task": None}  # the one move of this app
    deleting = {"running": False, "result": None, "error": None}  # `이전 사본 삭제`

    def current() -> Path | None:
        """The workspace in use, or None in setup mode (then nothing is "the current one")."""
        return None if ctx.maintenance["setup"] else ctx.workspace

    def backup_object(saved: dict) -> dict:
        """The backup folder as the card shows it: where, whether it is there now, the room left, the
        count kept, and how many backups wait in `_backups/` for the folder to come back."""
        places = backup.place(ctx.workspace)
        free = None
        available = places.readable and (places.main.is_dir() or not places.custom)
        if available:
            with contextlib.suppress(OSError):
                free = shutil.disk_usage(places.main if places.main.is_dir() else places.spool.parent).free
        return {"folder": str(places.main), "custom": places.custom, "available": bool(available), "free": free,
                "keep": saved["keep"], "spooled": backup.spool_count(ctx.workspace) if places.custom else 0}

    def describe(with_usage: bool) -> dict:
        data, error = location.read()
        frozen = osdep.frozen()
        workspace = ctx.workspace
        usable = not ctx.maintenance["setup"]
        free = None
        if usable:
            try:
                free = shutil.disk_usage(workspace).free
            except OSError:
                pass
        found = {
            "workspace": str(workspace), "origin": place.origin, "how": place.how, "pinned": place.pinned,
            "default": str(location.default_workspace(frozen)), "id": place.id,
            "projects": len(location.projects(workspace)) if usable else 0, "free": free,
            "warnings": location.warnings_of(workspace) if usable else [],
            "config_folder": str(backends.settings_path().parent), "recent": location.recent_existing(),
            "previous": dict(data["previous"], deleting=deleting["running"], result=deleting["result"],
                             error=deleting["error"]) if data["previous"] else None,
            "move": dict(moving["state"]) if moving["state"]["phase"] != "idle" else None,
            "backup": backup_object(data["backup"]),
        }
        if error:
            found["error"] = error
        if with_usage and usable:
            used = location.usage(workspace)
            found["bytes"], found["files"] = used if used else (None, None)
        return found

    @ctx.api
    async def show_data(request):
        return await ctx.blocking(describe, request.query_params.get("usage") == "1")

    def text_of(data: dict) -> str:
        value = data.get("path")
        if not isinstance(value, str):
            raise ctx.ApiError(400, "path: 문자열이어야 합니다.", "bad_path")
        return value[:2000]  # `check` refuses anything over 1000 characters with its own sentence

    def accepted(data: dict) -> set[str]:
        given = data.get("accept", [])
        if not (isinstance(given, list) and all(isinstance(item, str) for item in given)) or len(given) > 20:
            raise ctx.ApiError(400, "accept: 문자열 목록이어야 합니다.", "bad_accept")
        return set(given)

    @ctx.api
    async def check_folder(request):
        data = await ctx.body(request)
        purpose = data.get("purpose")
        if purpose not in location.PURPOSES:
            raise ctx.ApiError(400, "purpose 는 use, move, backup, export, scan 중 하나입니다.", "bad_purpose")
        create = ctx.boolean(data, "create", False)
        return await ctx.blocking(location.check, text_of(data), purpose, current(), create)

    # --- the folder browser (design §5) ----------------------------------------------------------

    def browse_roots() -> list[dict]:
        """Home and the drives, the parent of the default place, and the places used before."""
        found = list(osdep.list_roots())
        default = location.default_workspace(osdep.frozen()).parent
        found.append({"path": str(default), "label": default.name or str(default)})
        found += [{"path": text, "label": Path(text).name or text} for text in location.recent_existing()]
        seen, roots = set(), []
        for item in found:
            key = os.path.normcase(item["path"])
            if key not in seen and os.path.isdir(item["path"]):
                seen.add(key)
                roots.append(item)
        return roots

    def browse_dirs(folder: Path) -> tuple[list[dict], bool]:
        """Directory names only, left out: dot and `$` names, Windows hidden/system, and anything in
        a system or blocked folder. A link is listed and cannot be entered."""
        barred = [*location.system_roots(), *osdep.blocked_roots()]
        names: list[tuple[str, bool]] = []
        scanned, truncated = 0, False
        with os.scandir(folder) as entries:
            for entry in entries:
                scanned += 1
                if scanned > BROWSE_SCAN:
                    truncated = True
                    break
                name = entry.name
                if name.startswith((".", "$")):
                    continue
                try:
                    if not entry.is_dir() or osdep.hidden(entry):
                        continue
                    link = osdep.is_link(entry.path)
                except OSError:
                    continue
                if not link and any(folder / name == bar or (folder / name).is_relative_to(bar) for bar in barred):
                    continue
                names.append((name, not link))
        names.sort(key=lambda item: (item[0].casefold(), item[0]))
        if len(names) > BROWSE_LIMIT:
            names, truncated = names[:BROWSE_LIMIT], True
        return [{"name": name, "enter": enter} for name, enter in names], truncated

    def browse(path: str | None) -> dict:
        roots = browse_roots()
        if path is None:
            return {"path": None, "parent": None, "roots": roots, "dirs": [], "truncated": False}
        report = location.check(path, "scan", None)  # the gate: nothing else reads the typed name
        if report["problems"]:
            raise ctx.ApiError(400, report["problems"][0]["text"], "problems", report=report)
        folder = Path(report["path"])
        dirs, truncated = browse_dirs(folder)
        parent = None if folder.parent == folder else str(folder.parent)
        return {"path": str(folder), "parent": parent, "roots": roots, "dirs": dirs, "truncated": truncated}

    @ctx.api
    async def browse_folders(request):
        data = await ctx.body(request)
        path = None if data.get("path") is None else text_of(data)
        try:
            return await asyncio.wait_for(ctx.blocking(browse, path), BROWSE_SECONDS)
        except asyncio.TimeoutError:
            raise ctx.ApiError(503, "응답 없음: 폴더를 읽는 데 너무 오래 걸립니다. 연결을 확인하세요.", "timeout") from None
        except OSError as exc:
            raise ctx.ApiError(400, f"폴더를 읽을 수 없습니다 ({exc.strerror or type(exc).__name__}).", "unreadable") from None

    def refuse_report(report: dict, accept: set[str]) -> None:
        if report["problems"]:
            raise ctx.ApiError(400, report["problems"][0]["text"], "problems", report=report)
        missing = [item["code"] for item in report["warnings"] if not item["info"] and item["code"] not in accept]
        if missing:
            raise ctx.ApiError(409, NEEDS_ACCEPT, "needs_accept", report=report, needs=missing)

    def refuse_busy() -> None:
        busy = ctx.activity()
        if busy:
            raise ctx.ApiError(409, BUSY, "busy", activity=busy)

    @ctx.api
    async def put_data(request):
        data = await ctx.body(request)
        if place.pinned:
            raise ctx.ApiError(409, PINNED, "pinned")
        accept = accepted(data)
        wanted = data.get("path")
        refuse_busy()
        default = location.default_workspace(osdep.frozen())
        if wanted is None:  # 기본 위치로
            if current() is not None and default.exists() and osdep.same(default, current()):
                await ctx.blocking(location.update, workspace=None, workspace_id=None)
                return {"restart": False}  # first run: the default stays, and the picker is not shown again
            if default.exists():
                refuse_report(await ctx.blocking(location.check, str(default), "use", current()), accept)
            refuse_busy()  # again: the check was awaited
            ctx.maintenance["closing"] = True  # no await from the last look at the activity to here
            try:
                await ctx.blocking(location.use_default, ctx.workspace if place.origin == "saved" else None)
            except location.LocationError as exc:
                ctx.maintenance["closing"] = False
                raise ctx.ApiError(500, str(exc), "not_saved") from None
            ctx.restart()
            return {"restart": True}
        target = text_of(data)
        # Warnings first, without creating anything; then once more, creating the one missing
        # level, right before the switch (design T4: the check is repeated inside the action).
        refuse_report(await ctx.blocking(location.check, target, "use", current()), accept)
        report = await ctx.blocking(location.check, target, "use", current(), True)
        refuse_report(report, accept)
        refuse_busy()
        ctx.maintenance["closing"] = True  # no await between the activity check and this

        def switch() -> None:
            where = Path(report["path"])
            chosen = location.prepare(location.Place(where, "saved", "ok" if where.exists() else "new"))
            location.remember(chosen.path, chosen.id)

        try:
            await ctx.blocking(switch)
        except (OSError, ValueError) as exc:
            ctx.maintenance["closing"] = False
            raise ctx.ApiError(500, str(exc), "not_saved") from None
        ctx.restart()
        return {"restart": True}

    @ctx.api
    async def put_backup(request):
        """The backup folder and the count kept: per computer, so it works while the data folder is pinned."""
        data = await ctx.body(request)
        accept = accepted(data)
        folder = data.get("folder", location.UNCHANGED)  # absent: only the count changes
        if folder is not None and folder is not location.UNCHANGED and not isinstance(folder, str):
            raise ctx.ApiError(400, "folder: 문자열이나 null 이어야 합니다.", "bad_path")
        keep = data.get("keep")
        if keep is not None and (type(keep) is not int or not 1 <= keep <= 30):
            raise ctx.ApiError(400, "keep: 1~30 사이의 정수여야 합니다.", "bad_keep")
        try:
            report, saved = await ctx.blocking(location.set_backup, folder[:2000] if isinstance(folder, str) else folder, keep,
                                               current(), accept)
        except location.LocationError as exc:
            raise ctx.ApiError(500, str(exc), "not_saved") from None
        if saved is None:
            refuse_report(report, accept)
        return await ctx.blocking(backup_object, saved)

    @ctx.api
    async def recover(request):
        data = await ctx.body(request)
        action = data.get("action")
        if not ctx.maintenance["setup"]:
            raise ctx.ApiError(409, "지금은 복구할 것이 없습니다.", "not_applicable")
        if action == "retry":
            ctx.restart()
            return {"restart": True}
        pending = place.detail.get("move")
        if action == "rollback" and place.state == "incoming" and isinstance(pending, dict):
            ctx.maintenance["closing"] = True
            try:
                result = await ctx.blocking(move.rollback, Path(pending["to"]), pending["id"])
            except (OSError, location.LocationError, move.MoveError) as exc:
                ctx.maintenance["closing"] = False
                raise ctx.ApiError(409, getattr(exc, "message", None) or str(exc), "not_applicable") from None
            ctx.restart()
            return {"restart": True, "cleanup": result}
        previous = location.read()[0]["previous"]
        old = None
        if place.state == "lost":
            old = place.path
        elif place.state == "missing" and previous and isinstance(previous.get("path"), str):
            old = Path(previous["path"])  # the saved place is gone; the copy the move left behind is not
        if action == "revive" and old is not None:
            ctx.maintenance["closing"] = True
            try:
                await ctx.blocking(move.revive, old)
            except (move.MoveError, location.LocationError) as exc:
                ctx.maintenance["closing"] = False
                raise ctx.ApiError(409, getattr(exc, "message", str(exc)), "not_applicable") from None
            ctx.restart()
            return {"restart": True}
        if action == "default":
            ctx.maintenance["closing"] = True
            try:
                await ctx.blocking(location.use_default, place.path if place.origin == "saved" else None)
            except location.LocationError as exc:
                ctx.maintenance["closing"] = False
                raise ctx.ApiError(500, str(exc), "not_saved") from None
            ctx.restart()
            return {"restart": True}
        raise ctx.ApiError(409, "이 상태에서는 할 수 없는 동작입니다.", "not_applicable")

    # --- the move (design §4) ----------------------------------------------------------------

    def lift() -> None:
        """A move that failed or was cancelled before the switch: the same app goes on."""
        ctx.maintenance["moving"] = False
        ctx.start_scheduler()

    async def carry(target: Path, skip_derived: bool, locks) -> None:
        """The thread of the move, then what follows it: a restart on the new place, or the old one again."""
        state = moving["state"]
        try:
            await ctx.blocking(move.run, ctx.workspace, target, skip_derived, state, moving["cancel"])
        except BaseException:  # `run` never raises; a cancelled task (server ending) still releases below
            state.update(phase="failed", error=state.get("error") or "옮기지 못했습니다.")
            raise
        finally:
            locks.close()  # step 4: the project locks; `.askdb.lock` follows with the restart
        tombstoned = location.tombstone(ctx.workspace) is not None
        if state["phase"] == "done" or tombstoned:  # from the tombstone on, only a new start repairs
            ctx.restart()
        else:
            lift()

    @ctx.api
    async def start_move(request):
        data = await ctx.body(request)
        if place.pinned:
            raise ctx.ApiError(409, PINNED, "pinned")
        if ctx.maintenance["setup"]:
            raise ctx.ApiError(409, "저장 위치를 열 수 없는 상태에서는 옮길 수 없습니다.", "no_workspace")
        if ctx.maintenance["moving"]:
            raise ctx.ApiError(409, MOVING_ALREADY, "moving")
        accept, target = accepted(data), text_of(data)
        skip_derived = ctx.boolean(data, "skip_derived", False)
        refuse_busy()
        found = await ctx.blocking(move.plan, ctx.workspace, skip_derived)  # preflight: nothing is written
        first = await ctx.blocking(location.check, target, "move", ctx.workspace, False, found.bytes)
        refuse_report(first, accept)
        if ctx.maintenance["moving"]:
            raise ctx.ApiError(409, MOVING_ALREADY, "moving")
        refuse_busy()
        ctx.maintenance["moving"] = True  # no await between the activity check and this (design §4.2)
        moving.update(state=move.new_state(), cancel=threading.Event())
        moving["state"].update(phase="stopping", files=len(found.files), bytes=found.bytes,
                               **{"from": str(ctx.workspace), "to": target})
        try:
            stopping = ctx.stop_scheduler()
            if stopping:
                await asyncio.wait(stopping, timeout=10)
            # The check once more, inside the action (T4), creating the one missing level so that the
            # probe (writing, locking, the analysis DB) runs on the real target.
            report = await ctx.blocking(location.check, target, "move", ctx.workspace, True, found.bytes)
            refuse_report(report, accept)
            if not first["exists"]:  # made by this check for its probe: `begin` makes it again and so
                with contextlib.suppress(OSError):  # records it as its own, which a rollback may remove
                    os.rmdir(report["path"])
            locks = await ctx.blocking(move.hold_projects, ctx.workspace)
        except move.MoveError as exc:
            moving["state"].update(phase="idle")
            lift()
            raise ctx.ApiError(409, exc.message, "busy", activity=[{"kind": "lock", "text": exc.message}]) from None
        except BaseException:
            moving["state"].update(phase="idle")
            lift()
            raise
        moving["state"]["to"] = report["path"]
        moving["task"] = asyncio.create_task(carry(Path(report["path"]), skip_derived, locks))
        return {"move": dict(moving["state"])}, 202

    @ctx.api
    async def show_move(request):
        return dict(moving["state"])

    @ctx.api
    async def cancel_move(request):
        if moving["state"]["phase"] in ("switching", "done"):
            raise ctx.ApiError(409, "전환을 시작해 취소할 수 없습니다.", "too_late")
        if not ctx.maintenance["moving"]:
            raise ctx.ApiError(409, "옮기는 중이 아닙니다.", "not_moving")
        moving["cancel"].set()
        return {}, 202

    # --- the old copy (design §4.8) -----------------------------------------------------------

    def delete_old(derived: bool) -> None:
        try:
            deleting["result"] = move.delete_previous(derived)
        except move.MoveError as exc:
            deleting["error"] = exc.message
        except OSError as exc:
            deleting["error"] = f"이전 사본을 지우지 못했습니다 ({exc.strerror})."
        finally:
            deleting["running"] = False

    @ctx.api
    async def delete_previous(request):
        data = await ctx.body(request)
        derived = ctx.boolean(data, "derived", False)
        confirm = data.get("confirm")
        previous = location.read()[0]["previous"]
        if not previous or not isinstance(previous.get("path"), str):
            raise ctx.ApiError(409, "지울 이전 사본이 없습니다.", "no_previous")
        if not isinstance(confirm, str) or confirm.strip() != Path(previous["path"]).name:
            raise ctx.ApiError(400, "폴더 이름이 맞지 않습니다.", "bad_confirm")
        if ctx.maintenance["setup"]:
            raise ctx.ApiError(409, "저장 위치를 열 수 없는 상태에서는 이전 사본을 지울 수 없습니다.", "no_workspace")
        if deleting["running"] or ctx.maintenance["moving"]:
            raise ctx.ApiError(409, BUSY, "busy")
        deleting.update(running=True, result=None, error=None)  # no await from the check to the thread
        threading.Thread(target=delete_old, args=(derived,), name="askdb-delete-previous", daemon=True).start()
        return {}, 202

    def deleting_activity() -> list[dict]:
        return [{"kind": "delete", "text": "이전 사본을 지우는 중"}] if deleting["running"] else []

    ctx.activity_hooks.append(deleting_activity)

    async def end_move() -> None:
        """Ctrl+C or the window closed while moving: stop at the next chunk and let the thread finish,
        so that the rollback and the release of the project locks happen before the process ends."""
        task = moving["task"]
        if task is not None and not task.done():
            moving["cancel"].set()
            await asyncio.wait([task], timeout=600)

    ctx.shutdown_hooks.append(end_move)

    # --- the folders of the folder sources (design §7.3) -----------------------------------------

    @ctx.api
    async def show_paths(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(repoint.view, project)

    @ctx.api
    async def fill_paths(request):
        """The prefix box: which fields it fills. Reads the recorded paths, writes nothing (one
        implementation of `apply_prefix`, the one that is tested)."""
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        old, new = ctx.string(data, "old", 2000), ctx.string(data, "new", 2000)
        return {"fill": await ctx.blocking(filled, project, old, new)}

    def exists_of(path: str) -> bool:
        """Whether a typed folder would be accepted: the same function the PUT uses, its refusal means no."""
        try:
            ctx.folder_target(path)
        except (ctx.ApiError, OSError, ValueError):
            return False
        return True

    def filled(project, old: str, new: str) -> list[dict]:
        return [dict(row, exists=exists_of(row["path"])) for row in repoint.fill(project, old, new)]

    @ctx.api
    async def check_paths(request):
        """The new folder of each typed field: is it there (and allowed)? Reads, writes nothing."""
        ctx.open_project(request)
        rows = (await ctx.body(request)).get("map")
        if not (isinstance(rows, list) and 1 <= len(rows) <= repoint.MAX_ROWS and all(
                isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("path"), str) for row in rows)):
            raise ctx.ApiError(400, f"map: {{name, path}} 1~{repoint.MAX_ROWS}개의 목록이어야 합니다.", "bad_map")
        return {"map": await ctx.blocking(
            lambda: [{"name": row["name"], "exists": exists_of(row["path"][:2000])} for row in rows])}

    @ctx.api
    async def put_paths(request):
        """New folders for some folder sources: each through `folder_target`, all or nothing."""
        ctx.here_only(request)
        _, project, hub = ctx.open_project(request)
        rows = (await ctx.body(request)).get("map")
        if not (isinstance(rows, list) and 1 <= len(rows) <= repoint.MAX_ROWS and all(isinstance(row, dict) for row in rows)):
            raise ctx.ApiError(400, f"map: {{name, path}} 1~{repoint.MAX_ROWS}개의 목록이어야 합니다.", "bad_map")
        wanted: dict[str, str] = {}
        for row in rows:
            name, path = row.get("name"), row.get("path")
            if not (isinstance(name, str) and isinstance(path, str) and path.strip()) or name in wanted:
                raise ctx.ApiError(400, "map: 자료마다 이름과 새 경로가 하나씩 있어야 합니다.", "bad_map")
            wanted[name] = path[:2000]

        def check() -> dict[str, str]:
            return {name: ctx.folder_target(path) for name, path in wanted.items()}  # the first bad one raises

        async with hub.edit:
            ctx.idle_for_edit(hub)
            paths = await ctx.blocking(check)
            try:
                changed = await ctx.blocking(repoint.apply, project, paths)  # the one write of project.yaml
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc), "not_a_folder_source") from None
            return {"changed": changed, **await ctx.blocking(repoint.view, project)}

    return [Route("/api/data", show_data, methods=["GET"]), Route("/api/data", put_data, methods=["PUT"]),
            Route("/api/data/check", check_folder, methods=["POST"]),
            Route("/api/data/browse", browse_folders, methods=["POST"]),
            Route("/api/data/backup", put_backup, methods=["PUT"]),
            Route("/api/data/recover", recover, methods=["POST"]),
            Route("/api/data/move", start_move, methods=["POST"]), Route("/api/data/move", show_move, methods=["GET"]),
            Route("/api/data/move/cancel", cancel_move, methods=["POST"]),
            Route("/api/data/previous/delete", delete_previous, methods=["POST"]),
            Route(ctx.base + "/sources/paths", show_paths, methods=["GET"]),
            Route(ctx.base + "/sources/paths", put_paths, methods=["PUT"]),
            Route(ctx.base + "/sources/paths/fill", fill_paths, methods=["POST"]),
            Route(ctx.base + "/sources/paths/check", check_paths, methods=["POST"])]

