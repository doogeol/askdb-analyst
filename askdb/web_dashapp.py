"""Web server: web app cards of a dashboard (`docs/dash-contract.md` "Web app cards"). `ctx` is built by `web.create_app`.

A page is served to run only inside askdb's own frame (`Sec-Fetch-Dest: iframe`), only for the current version
and only after this PC agreed to exactly that version; `web.py` puts `htmlapp.RUN_HEADERS` on `RUN` and the dead
preview's headers on `PREVIEW`. Sources come from stored assets or, for a pin, from the stored answer: never
from a request that also asks to run them.
"""
from __future__ import annotations

import re

from starlette.responses import Response
from starlette.routing import Route

from . import agent, autosync, backends, dash_apps, dash_fs, dashboard, htmlapp, wiki, wiki_ai, wiki_build, wiki_chat

RUN = re.compile(r"/api/projects/[^/]+/dash/b/b[0-9a-f]{10}/cards/d[0-9a-f]{10}/app/run")
PREVIEW = re.compile(r"/api/projects/[^/]+/dash/(?:b/b[0-9a-f]{10}/cards/d[0-9a-f]{10}/app(?:/ai/[0-9a-f]{16})?"
                     r"|app-assets/[0-9a-f]{20}\.html)/preview")
ONLY_FRAMED = "실행 화면은 askdb 대시보드 안에서만 열립니다."
NO_CLICKS = "<style>a,area{pointer-events:none!important}</style>"


def dead_page(text: str) -> Response:
    """The source with nothing that runs (served under the strict preview policy with its own `sandbox`)."""
    page = htmlapp.defused(text)
    if not re.search(r"<html|<!doctype", page, re.IGNORECASE):
        page = '<!doctype html><meta charset="utf-8"><body>' + page
    return Response((page + NO_CLICKS).encode("utf-8", "replace"), media_type="text/html")


def routes(ctx) -> list:
    def refused(function, *args):
        try:
            return function(*args)
        except dash_fs.Changed as exc:
            extra = {}
            project = args[0] if args and hasattr(args[0], "root") else None
            if project is not None and exc.ident:
                try:
                    extra["server"] = dash_fs.page(project, dash_fs.find(project, exc.ident))
                except wiki.WikiError:
                    pass
            raise ctx.ApiError(409, str(exc), "changed", **extra) from None
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, getattr(exc, "message", None) or str(exc), exc.code) from None

    async def gated(hub, function, *args):
        await autosync.yield_to_person(hub)
        async with hub.edit:
            ctx.idle_for_edit(hub)
            return await ctx.blocking(refused, function, *args)

    async def read(function, *args):
        return await ctx.blocking(refused, function, *args)

    def ids(request) -> tuple[str, str]:
        bid, cid = request.path_params["bid"], request.path_params.get("cid", "")
        if not dash_fs.DASH_ID.fullmatch(bid) or (cid and not dash_fs.CARD_ID.fullmatch(cid)):
            raise ctx.ApiError(404, "카드를 찾을 수 없습니다.", "not_found")
        return bid, cid

    def asset_name(request) -> str:
        name = request.path_params["asset"]
        if not dash_apps.is_app_asset(name):
            raise ctx.ApiError(404, "앱 파일을 찾을 수 없습니다.", "not_found")
        return name

    def framed(request) -> None:
        if request.headers.get("sec-fetch-dest", "") != "iframe":
            raise ctx.ApiError(403, ONLY_FRAMED, "not_framed")

    # --- sources before they are a card ---

    @ctx.api
    async def upload(request):
        _, project, hub = ctx.open_project(request)
        data = await request.body()
        if len(data) > htmlapp.MAX_APP:
            raise ctx.ApiError(413, dash_apps.TEXT["big"], "too_long")
        asset = await gated(hub, dash_fs.put_asset, project, data, True)
        text = await read(dash_apps.source_of, project, asset)
        return {"asset": asset, "bytes": len(text.encode("utf-8", "replace")), "scan": dash_apps.scan(text)}, 201

    @ctx.api
    async def asset(request):
        _, project, _ = ctx.open_project(request)
        text = await read(dash_apps.source_of, project, asset_name(request))
        return {"asset": request.path_params["asset"], "bytes": len(text.encode("utf-8", "replace")), "source": text,
                "scan": dash_apps.scan(text)}

    @ctx.api
    async def asset_preview(request):
        _, project, _ = ctx.open_project(request)
        return dead_page(await read(dash_apps.source_of, project, asset_name(request)))

    # --- a chat's app block onto a dashboard ---

    @ctx.api
    async def pin(request):
        _, project, hub, store = ctx.open_store(request)
        bid, _ = ids(request)
        data = await ctx.body(request)
        sha = data.get("sha")
        if sha is not None and not (isinstance(sha, str) and len(sha) <= 64):
            raise ctx.ApiError(400, "sha: 문자열이어야 합니다.")
        chat, eid, number = ctx.string(data, "chat", 40), ctx.string(data, "entry", 40), data.get("n")
        if type(number) is not int or not 0 <= number < 1000:
            raise ctx.ApiError(400, "n: 답 안의 앱 번호여야 합니다.")
        title = data.get("title")
        if title is not None and not (isinstance(title, str) and len(title) <= 200):
            raise ctx.ApiError(400, "title: 200자까지의 문자열이어야 합니다.")
        ctx.chat_node(store, chat)
        entry = next((e for e in await ctx.blocking(store.entries, chat) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답을 찾을 수 없습니다.", "not_found")
        page = htmlapp.source(str(entry.get("text") or ""), number)
        if page is None:
            raise ctx.ApiError(404, "HTML 블록이 없습니다.", "not_found")
        if wiki_chat.from_peer(await ctx.blocking(store.entries, chat), eid, project):  # §8.2
            raise ctx.ApiError(422, "다른 PC에서 구독한 내용을 담은 답이라 대시보드에 고정할 수 없습니다.", "from_peer")
        card, found = await gated(hub, dash_apps.pin_chat, project, bid, sha, page, chat, eid, number, title)
        return {"id": card["id"], "title": card["title"], "sha": found["sha"]}, 201

    # --- one app card ---

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        bid, cid = ids(request)
        entry, card = await read(dash_apps.app_card, project, bid, cid)
        return await read(dash_apps.described, project, entry, card, request.query_params.get("v"),
                          request.query_params.get("source") == "1")

    async def version_text(request) -> str:
        _, project, _ = ctx.open_project(request)
        bid, cid = ids(request)
        _, card = await read(dash_apps.app_card, project, bid, cid)
        version = request.query_params.get("v") or card.get("current")
        if not any(isinstance(v, dict) and v.get("asset") == version for v in card.get("versions") or []):
            raise ctx.ApiError(404, dash_apps.TEXT["version"], "not_found")
        return await read(dash_apps.source_of, project, version)

    @ctx.api
    async def preview(request):
        return dead_page(await version_text(request))

    @ctx.api
    async def run(request):
        framed(request)
        _, project, _ = ctx.open_project(request)
        bid, cid = ids(request)
        entry, card = await read(dash_apps.app_card, project, bid, cid)
        version = request.query_params.get("v")
        await read(dash_apps.may_run, project, card, version)
        text = await read(dash_apps.source_of, project, version)
        if len(text.encode("utf-8", "replace")) > htmlapp.MAX_APP:
            raise ctx.ApiError(413, dash_apps.TEXT["big"], "too_long")
        data = None
        if request.query_params.get("data") == "1" and dash_apps.consent_of(project, card)["data"]:
            data = await ctx.blocking(dash_apps.snapshot, project, entry["_doc"], card)
        return Response(htmlapp.run_page(text, data, request.query_params.get("fit")), media_type="text/html")

    @ctx.api
    async def consent(request):
        _, project, hub = ctx.open_project(request)
        bid, cid = ids(request)
        if request.method == "DELETE":
            await read(dash_apps.withdraw, project, bid, cid)
            return {}
        data = await ctx.body(request)
        return await read(dash_apps.agree, project, bid, cid, ctx.string(data, "v", 40), ctx.boolean(data, "data", False))

    @ctx.api
    async def download(request):
        _, project, _ = ctx.open_project(request)
        bid, cid = ids(request)
        _, card = await read(dash_apps.app_card, project, bid, cid)
        text = await read(dash_apps.source_of, project, card.get("current"))
        stem = "".join(" " if c in '\\/:*?"<>|' or ord(c) < 32 else c for c in str(card.get("title") or "")).strip()[:60]
        return ctx.attachment(htmlapp.file_page(text), "application/octet-stream", f"{stem or 'askdb 앱'}.html")

    # --- the AI: a proposal the person saves or leaves ---

    @ctx.api
    async def ai(request):
        _, project, _ = ctx.open_project(request)
        bid, cid = ids(request)
        data = await ctx.body(request)
        ask = " ".join(ctx.string(data, "ask", dash_apps.MAX_ASK).split())
        if not ask:
            raise ctx.ApiError(400, dash_apps.TEXT["ask"], "bad_request")
        settings, choice, state = await ctx.blocking(backends.current)
        if not state["ready"]:
            raise ctx.ApiError(409, state["reason"], "ai_not_ready")
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        entry, card = await read(dash_apps.app_card, project, bid, cid)
        base = card.get("current")
        text = await read(dash_apps.source_of, project, base)
        columns = []
        for bound in dash_apps.bound_cards(entry["_doc"], card):  # names only: no rows reach the model
            query = next(c for c in entry["_doc"]["cards"] if c["id"] == bound["id"])
            shown = await ctx.blocking(dashboard.view, project, query)
            columns.append((bound["title"], [str(c) for c in (shown.get("result") or {}).get("columns") or []]))
        prompt = dash_apps.fix_prompt(text, ask, columns, wiki_build.TOOL_LINE)
        try:
            with wiki_build.empty_project() as root:
                reply = await backends.complete(choice, prompt, root, max_tokens=wiki_ai.MAX_TOKENS, loose=True)
        except backends.BackendError as exc:
            raise ctx.ApiError(502, agent.describe_error(wiki_ai.told(exc, len(prompt))), "ai") from None
        page = dash_apps.page_of(reply)
        if page is None:
            raise ctx.ApiError(422, dash_apps.TEXT["reply"], "reply")
        return await read(dash_apps.keep_proposal, project, bid, cid, base, page)

    @ctx.api
    async def ai_preview(request):
        _, project, _ = ctx.open_project(request)
        bid, cid = ids(request)
        made = await read(dash_apps.proposal, project, bid, cid, request.path_params["pid"])
        return dead_page(made["source"])

    @ctx.api
    async def ai_accept(request):
        _, project, hub = ctx.open_project(request)
        bid, cid = ids(request)
        data = await ctx.body(request)
        entry = await gated(hub, dash_apps.accept, project, bid, cid, request.path_params["pid"], ctx.string(data, "sha", 64))
        return {"sha": entry["sha"], "dashboard": await read(dash_fs.page, project, entry)}

    base = ctx.base + "/dash"
    one = base + "/b/{bid}/cards/{cid}/app"
    return [
        Route(base + "/app-assets", upload, methods=["POST"]),
        Route(base + "/app-assets/{asset}", asset, methods=["GET"]),
        Route(base + "/app-assets/{asset}/preview", asset_preview, methods=["GET"]),
        Route(base + "/b/{bid}/apps", pin, methods=["POST"]),
        Route(one, show, methods=["GET"]),
        Route(one + "/preview", preview, methods=["GET"]),
        Route(one + "/run", run, methods=["GET"]),
        Route(one + "/consent", consent, methods=["POST", "DELETE"]),
        Route(one + "/file", download, methods=["GET"]),
        Route(one + "/ai", ai, methods=["POST"]),
        Route(one + "/ai/{pid}/preview", ai_preview, methods=["GET"]),
        Route(one + "/ai/{pid}/accept", ai_accept, methods=["POST"]),
    ]
