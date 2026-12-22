"""Web server: the folders and settings of an 'outlook-live' source (outlook_live.py). `ctx` is built
by `web.create_app`. Asking Outlook for its folders runs the read-only script once, only with consent
and on Windows."""
from __future__ import annotations

from pathlib import Path

from starlette.routing import Route

from . import outlook_live, sources


def file_target(ctx, data: dict) -> str | None:
    raw = ctx.string(data, "outlook_file", 1000, optional=True).strip()
    if not raw:
        return None
    target = ctx.folder_target(raw)
    path = Path(target)
    if path.suffix.lower() not in (".pst", ".ost") or not path.is_file():
        raise ctx.ApiError(400, "Outlook 데이터 파일(.pst/.ost)을 선택하세요.", "not_mailbox")
    return target


def routes(ctx) -> list:
    def listing(store: str | None, file_path: str | None) -> dict:
        try:
            found = outlook_live.list_folders(store, file_path=file_path)
        except outlook_live.Unavailable as exc:
            raise ctx.ApiError(409, str(exc), "outlook") from None
        keys = ("id", "parent", "name", "path", "unread", "role", "default", "blocked", "mail", "top")
        folders = [{**{key: f[key] for key in keys}, "count": outlook_live.candidate_count(f)}
                   for f in found["folders"]]
        return {"stores": [{"name": s["name"]} for s in found["stores"]], "folders": folders, "notes": found["notes"]}

    @ctx.api
    async def outlook_folders(request):
        """The folder tree of the running Outlook, with counts and what is read by default. `name`: of
        an added source, whose consent and store are used; otherwise `consent` must be true."""
        ctx.here_only(request)  # the mailbox of this PC's person
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        name = ctx.string(data, "name", 64, optional=True).strip()
        store = ctx.string(data, "store", 200, optional=True).strip() or None
        if not name and ctx.boolean(data, "consent", False) is not True:
            raise ctx.ApiError(400, outlook_live.NO_CONSENT, "agree")
        if not outlook_live.on_windows():
            raise ctx.ApiError(400, outlook_live.NOT_WINDOWS, "not_windows")
        if name:
            entry = next((s for s in project.load()["sources"] if s["name"] == name), None)
            if entry is None or entry.get("type") != sources.OUTLOOK_LIVE:
                raise ctx.ApiError(404, "Outlook 앱에서 읽는 자료가 아닙니다.", "not_found")
            if not outlook_live.consented(entry):
                raise ctx.ApiError(400, outlook_live.NO_CONSENT, "agree")
            store = entry.get("store")
            file_path = entry.get("outlook_file")
            chosen = entry.get("folders")
        else:
            file_path = await ctx.blocking(file_target, ctx, data)
            chosen = None
        found = await ctx.blocking(listing, None if file_path else store, file_path)
        picked = {str(v).upper() for v in chosen} if isinstance(chosen, list) else None
        for folder in found["folders"]:
            folder["selected"] = (folder["id"] in picked if picked is not None else folder["default"]) \
                and folder["mail"] and not folder["blocked"]
        return found

    @ctx.api
    async def outlook_settings(request):
        """Change the folders (null: the default), the date window or attachment reading of a source."""
        ctx.here_only(request)
        _, project, hub = ctx.open_project(request)
        name = request.path_params["name"]
        data = await ctx.body(request)
        options = {key: data[key] for key in ("folders", "months", "since", "all_dates", "attachments") if key in data}
        async with hub.edit:
            ctx.edit_ok(hub)
            entry = await ctx.blocking(sources.set_outlook_live, project, name, options)
        return {"source": entry}

    from . import web_mail

    return [*web_mail.routes(ctx), Route(ctx.base + "/sources/outlook-live/folders", outlook_folders, methods=["POST"]),
            Route(ctx.base + "/sources/{name}/outlook-live", outlook_settings, methods=["POST"])]
