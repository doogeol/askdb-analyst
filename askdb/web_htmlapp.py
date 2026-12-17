"""Web server: running a page an answer holds (design chat web app). `ctx` is built by `web.create_app`;
the page is always taken from the stored answer, by its number among the answer's own page blocks."""
from __future__ import annotations

from starlette.responses import Response
from starlette.routing import Route

from . import htmlapp, wiki, wiki_chat, wiki_fs, web_wiki_tree

NOT_FOUND = "HTML 블록이 없습니다."
TOO_LARGE = "HTML 앱이 너무 커서(512KB 초과) 실행하지 않습니다. 코드를 내려받아 쓰세요."
ONLY_FRAMED = "실행 화면은 askdb 대화 안에서만 열립니다."


def routes(ctx) -> list:
    async def read(request) -> tuple[str, object, object, dict, str]:
        """(project id, project, hub, entry, page) of a `.../html/{n}/...` route."""
        name, project, hub, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        ctx.chat_node(store, cid)
        eid = request.path_params["eid"]
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        number = request.path_params["n"]
        page = None
        if number.isascii() and number.isdigit() and len(number) <= 6:
            page = htmlapp.source(str(entry.get("text") or ""), int(number))
        if page is None:
            raise ctx.ApiError(404, NOT_FOUND, "not_found")
        if len(page.encode("utf-8", "replace")) > htmlapp.MAX_APP:
            raise ctx.ApiError(413, TOO_LARGE, "too_large")
        return name, project, hub, entry, page

    @ctx.api
    async def run(request):
        # A frame of askdb's own page asks for it; a tab of its own would hold the page unframed.
        if request.headers.get("sec-fetch-dest", "iframe") != "iframe":
            raise ctx.ApiError(403, ONLY_FRAMED, "not_framed")
        _, _, _, entry, page = await read(request)
        data = htmlapp.data_of(entry) if request.query_params.get("data") == "1" else None
        fit = request.query_params.get("fit")  # the frame's id for its size messages (htmlapp.FIT)
        return Response(htmlapp.run_page(page, data, fit), media_type="text/html")

    @ctx.api
    async def download(request):
        _, _, _, entry, page = await read(request)
        stem = " ".join(str(entry.get("question") or "").split())[:40] or "askdb 앱"
        return ctx.attachment(htmlapp.file_page(page), "application/octet-stream",
                              "".join(" " if c in '\\/:*?"<>|' or ord(c) < 32 else c for c in stem).strip() + ".html")

    @ctx.api
    async def to_wiki(request):
        _, project, hub, entry, page = await read(request)
        store, cid = ctx.open_store(request)[3], ctx.path_id(request)
        peers = wiki_chat.from_peer(await ctx.blocking(store.entries, cid), entry.get("id"), project)  # §8.2
        body = htmlapp.wiki_body(page)
        try:
            wiki.check_size(body + " " * 2000, "앱 문서")  # with room for the title and the front matter
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, f"{exc} 다운로드를 쓰세요.", exc.code) from None
        if await ctx.blocking(wiki.reserved, project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        base = htmlapp.masked(" ".join(str(entry.get("question") or "").split()))[:40].strip() or "HTML 앱"
        base = "".join(" " if c in '\\/:*?"<>|#[]' or ord(c) < 32 else c for c in base).strip() or "HTML 앱"

        def make() -> dict:
            named = base if "앱" in base else f"{base} 앱"
            for number in range(1, 10):
                title = named if number == 1 else f"{named} {number}"
                try:
                    path = wiki_fs.new_page(project, "", title, body, {"from_peer": peers} if peers else None)
                except wiki.WikiError as exc:
                    if getattr(exc, "code", "") == "exists":
                        continue
                    raise
                return {"path": path, "title": wiki_fs.title_of(title)}
            raise ctx.ApiError(409, "같은 제목의 문서가 너무 많습니다.", "exists")

        try:
            return await web_wiki_tree.gated(ctx, hub, project, True, make)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), getattr(exc, "code", "failed")) from None

    path = ctx.base + "/chats/{cid}/entries/{eid}/html/{n}"
    return [Route(path + "/run", run), Route(path + "/file", download),
            Route(path + "/wiki", to_wiki, methods=["POST"])]
