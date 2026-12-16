"""Web server: the folders and settings of an 'outlook-live' source (outlook_live.py). `ctx` is built
by `web.create_app`. Asking Outlook for its folders runs the read-only script once, only with consent
and on Windows."""
from __future__ import annotations

from starlette.routing import Route

from . import outlook_live, sources


def routes(ctx) -> list:
    def listing(store: str | None) -> dict:
        try:
            found = outlook_live.list_folders(store)
        except outlook_live.Unavailable as exc:
            raise ctx.ApiError(409, str(exc), "outlook") from None
        folders = [{key: f[key] for key in ("id", "parent", "name", "path", "count", "unread", "role", "default",
                                            "blocked", "mail", "top")} for f in found["folders"]]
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
        if name:
            entry = next((s for s in project.load()["sources"] if s["name"] == name), None)
            if entry is None or entry.get("type") != sources.OUTLOOK_LIVE:
                raise ctx.ApiError(404, "Outlook 앱에서 읽는 자료가 아닙니다.", "not_found")
            if not outlook_live.consented(entry):
                raise ctx.ApiError(400, outlook_live.NO_CONSENT, "agree")
            store = entry.get("store")
            chosen = entry.get("folders")
        else:
            if ctx.boolean(data, "consent", False) is not True:
                raise ctx.ApiError(400, outlook_live.NO_CONSENT, "agree")
            chosen = None
        if not outlook_live.on_windows():
            raise ctx.ApiError(400, outlook_live.NOT_WINDOWS, "not_windows")
        found = await ctx.blocking(listing, store)
        picked = {str(v).upper() for v in chosen} if isinstance(chosen, list) else None
        for folder in found["folders"]:
            folder["selected"] = (folder["id"] in picked if picked is not None else folder["default"]) \
                and folder["mail"] and not folder["blocked"] and not folder["top"]
        return found

    @ctx.api
    async def outlook_settings(request):
        """Change the folders (null: the default), the date window or attachment reading of a source."""
        ctx.here_only(request)
        _, project, hub = ctx.open_project(request)
        name = request.path_params["name"]
        data = await ctx.body(request)
        options = {key: data[key] for key in ("folders", "months", "since", "attachments") if key in data}
        async with hub.edit:
            ctx.idle_for_edit(hub)
            entry = await ctx.blocking(sources.set_outlook_live, project, name, options)
        return {"source": entry}

    return [Route(ctx.base + "/sources/outlook-live/folders", outlook_folders, methods=["POST"]),
            Route(ctx.base + "/sources/{name}/outlook-live", outlook_settings, methods=["POST"])]
