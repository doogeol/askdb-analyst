"""Web server: the account folder (askdb/account.py), the screen's preferences kept there (`/api/ui`),
the offer to copy what an earlier askdb left elsewhere (askdb/legacy.py) and the settings backup
(askdb/prefsbackup.py). `ctx` is built by `web.create_app`.

A path never comes from the page: an older place is named by the page only as one `legacy.scan`
found (checked again), and a settings backup only by its file name in the backup folder.
"""
from __future__ import annotations

import threading
import traceback
from pathlib import Path

from starlette.routing import Route

from . import account, backup, legacy, location, osdep, prefsbackup

REMOTE = "이 화면은 서버의 askdb를 보고 있어 그 서버의 폴더를 이 PC에서 열 수 없습니다."


def routes(ctx) -> list:
    importing = {"running": False, "kind": None, "path": None, "progress": None, "result": None, "error": None}
    lock = threading.Lock()
    ctx.activity_hooks.append(lambda: [{"kind": "import", "text": "이전 위치에서 프로젝트를 가져오는 중"}]
                              if importing["running"] else [])

    def current() -> Path | None:
        return None if ctx.maintenance["setup"] else ctx.workspace

    def remote() -> bool:
        return ctx.control is not None and bool(getattr(ctx.control, "remote", False))

    # --- ui.json -----------------------------------------------------------------------------------

    @ctx.api
    async def show_ui(request):
        found = await ctx.blocking(account.load_ui)
        return found or {"prefs": None, "updated_at": None}

    @ctx.api
    async def put_ui(request):
        data = await ctx.body(request)
        first = ctx.boolean(data, "first", False)  # the page's own copy, sent once when the server has none
        with lock:
            if first:
                found = account.load_ui()
                if found is not None:
                    return {**found, "kept": True}
            try:
                return account.save_ui(data.get("prefs"))
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc), "bad_prefs") from None
            except account.AccountError as exc:
                raise ctx.ApiError(507, str(exc), "unwritable") from None

    # --- the account folder ------------------------------------------------------------------------

    @ctx.api
    async def show_account(request):
        found = await ctx.blocking(account.report, current())
        found["remote"] = remote()
        return found

    @ctx.api
    async def open_folder(request):
        data = await ctx.body(request)
        which = data.get("which")
        if remote():
            raise ctx.ApiError(409, REMOTE, "remote")
        if which == "account":
            target = account.folder()
            inside = target / "settings.json"
        elif which == "workspace" and current() is not None:
            target = current()
            inside = target / location.MARKER
        else:
            raise ctx.ApiError(400, "which 는 account 또는 workspace 입니다.", "bad_which")
        if not target.is_dir():
            raise ctx.ApiError(404, f"폴더가 아직 없습니다: {target}", "missing")
        await ctx.blocking(osdep.reveal, str(inside if inside.exists() else target))
        return {"opened": str(target)}

    # --- an earlier askdb's places -----------------------------------------------------------------

    def scanned() -> dict:
        found = legacy.scan(current(), ctx.place.pinned)
        found["import"] = dict(importing)
        return found

    @ctx.api
    async def show_legacy(request):
        return await ctx.blocking(scanned)

    def run_import(kind: str, path: str, replace: bool) -> None:
        try:
            if kind == "projects":
                result = legacy.import_projects(Path(path), ctx.workspace,
                                                lambda step: importing.update(progress=step))
            else:
                result = legacy.import_settings(Path(path), replace)
            importing.update(result=result, error=None)
        except (legacy.LegacyError, account.AccountError) as exc:
            importing.update(error=str(exc), result=None)
        except Exception as exc:  # the page must learn it ended
            traceback.print_exc()
            importing.update(error=f"가져오지 못했습니다 ({type(exc).__name__}).", result=None)
        finally:
            importing["running"] = False

    @ctx.api
    async def import_legacy(request):
        data = await ctx.body(request)
        kind = data.get("kind")
        if kind not in ("projects", "settings"):
            raise ctx.ApiError(400, "kind 는 projects 또는 settings 입니다.", "bad_kind")
        path = ctx.string(data, "path", 2000)
        replace = ctx.boolean(data, "replace", False)
        if kind == "projects" and current() is None:
            raise ctx.ApiError(409, "저장 위치를 먼저 정해야 프로젝트를 가져올 수 있습니다.", "no_workspace")
        try:
            found = await ctx.blocking(legacy.find, kind, path, current(), ctx.place.pinned)
        except legacy.LegacyError as exc:
            raise ctx.ApiError(404, str(exc), "not_found") from None
        with lock:
            if importing["running"]:
                raise ctx.ApiError(409, "이미 가져오는 중입니다.", "busy")
            if kind == "projects" and ctx.activity():
                raise ctx.ApiError(409, "먼저 끝내거나 중지해야 하는 작업이 있습니다.", "busy", activity=ctx.activity())
            importing.update(running=True, kind=kind, path=found["path"], progress=None, result=None, error=None)
        threading.Thread(target=run_import, args=(kind, found["path"], replace), name="askdb-legacy", daemon=True).start()
        return {"started": True, "import": dict(importing)}

    @ctx.api
    async def dismiss_legacy(request):
        data = await ctx.body(request)
        path = ctx.string(data, "path", 2000)
        kind = data.get("kind") if data.get("kind") in ("projects", "settings") else "projects"
        try:
            found = await ctx.blocking(legacy.find, kind, path, current(), ctx.place.pinned)
        except legacy.LegacyError as exc:
            raise ctx.ApiError(404, str(exc), "not_found") from None
        try:
            await ctx.blocking(legacy.dismiss, found["path"])
        except account.AccountError as exc:
            raise ctx.ApiError(507, str(exc), "unwritable") from None
        return await ctx.blocking(scanned)

    # --- the settings backup -----------------------------------------------------------------------

    def folders() -> list[Path]:
        if current() is None:
            return []
        places = backup.place(ctx.workspace)
        return backup.read_dirs(places)

    def target_folder() -> Path:
        places = backup.place(ctx.workspace)
        return places.main if places.custom and places.readable and places.main.is_dir() else places.spool

    def listing() -> dict:
        return {"folder": str(target_folder()) if current() is not None else None,
                "archives": prefsbackup.listing(folders()), "crypto": prefsbackup.crypto_available(),
                "included": [{"name": name, "holds": account.FILES[name][0]} for name in prefsbackup.IN_ARCHIVE],
                "left_out": prefsbackup.LEFT_OUT}

    def archive_path(data: dict) -> Path:
        name = ctx.string(data, "file", 200)
        if not prefsbackup.FILE_NAME.fullmatch(name):
            raise ctx.ApiError(400, "설정 백업 파일 이름이 아닙니다.", "bad_file")
        for folder in folders():
            if (folder / name).is_file():
                return folder / name
        raise ctx.ApiError(404, "그 설정 백업이 백업 폴더에 없습니다.", "not_found")

    def passphrase_of(data: dict) -> str | None:
        value = data.get("passphrase")
        if value is None or value == "":
            return None
        if not isinstance(value, str) or len(value) > 1000:
            raise ctx.ApiError(400, "암호는 1000자까지의 문자열입니다.", "bad_passphrase")
        return value

    @ctx.api
    async def list_archives(request):
        if current() is None:
            raise ctx.ApiError(409, "저장 위치를 먼저 정하세요.", "no_workspace")
        return await ctx.blocking(listing)

    @ctx.api
    async def make_archive(request):
        data = await ctx.body(request)
        if current() is None:
            raise ctx.ApiError(409, "저장 위치를 먼저 정하세요.", "no_workspace")
        with_vault = ctx.boolean(data, "include_vault", False)
        secret = passphrase_of(data)
        try:
            made = await ctx.blocking(prefsbackup.create, target_folder(), with_vault, secret)
        except prefsbackup.ArchiveError as exc:
            raise ctx.ApiError(400, str(exc), "bad_archive") from None
        except OSError as exc:
            raise ctx.ApiError(507, f"설정 백업을 쓰지 못했습니다 ({exc.strerror or type(exc).__name__}).", "unwritable") from None
        return {"file": made.name, "folder": str(made.parent), **(await ctx.blocking(listing))}

    @ctx.api
    async def preview_archive(request):
        data = await ctx.body(request)
        path = archive_path(data)
        try:
            return await ctx.blocking(prefsbackup.preview, path, ctx.boolean(data, "apply_location", False))
        except prefsbackup.ArchiveError as exc:
            raise ctx.ApiError(400, str(exc), "bad_archive") from None

    @ctx.api
    async def restore_archive(request):
        data = await ctx.body(request)
        path = archive_path(data)
        busy = ctx.activity()
        if busy:
            raise ctx.ApiError(409, "먼저 끝내거나 중지해야 하는 작업이 있습니다.", "busy", activity=busy)
        try:
            return await ctx.blocking(prefsbackup.restore, path, ctx.boolean(data, "apply_location", False),
                                      passphrase_of(data))
        except prefsbackup.ArchiveError as exc:
            raise ctx.ApiError(400, str(exc), "bad_archive") from None
        except account.AccountError as exc:
            raise ctx.ApiError(507, str(exc), "unwritable") from None

    return [Route("/api/ui", show_ui, methods=["GET"]), Route("/api/ui", put_ui, methods=["PUT"]),
            Route("/api/data/account", show_account, methods=["GET"]),
            Route("/api/data/account/open", open_folder, methods=["POST"]),
            Route("/api/data/legacy", show_legacy, methods=["GET"]),
            Route("/api/data/legacy/import", import_legacy, methods=["POST"]),
            Route("/api/data/legacy/dismiss", dismiss_legacy, methods=["POST"]),
            Route("/api/settings-backups", list_archives, methods=["GET"]),
            Route("/api/settings-backups", make_archive, methods=["POST"]),
            Route("/api/settings-backups/preview", preview_archive, methods=["POST"]),
            Route("/api/settings-backups/restore", restore_archive, methods=["POST"])]
