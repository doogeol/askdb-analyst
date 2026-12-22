"""Web server: 관련 그림 · 표 under an answer (relpics). `ctx` is built by `web.create_app`; every route passes the
server's own cross-site and session guard (`web.Guard`), and every picture is reached only through an answer that
stored it: the conversation, the answer and the item's id name it, never a path.

- `GET {entry}/related/{rid}/thumb`: the thumbnail kept with the conversation, else the catalog's (ETag).
- `GET {entry}/related/{rid}/original`: the original from the project's picture store, when it is kept (checked
  against the catalog id and its sha256; never SVG).
- `GET {entry}/related/{rid}/table`: the rows of a related table (the catalog's, else the stored first rows).
- `GET/POST {entry}/related/visibility`: preview or update selected pictures on this answer or project.
- `POST {entry}/related/wiki`: a new wiki page with the pictures (as wiki pictures) and their ids.
- `POST {entry}/related/pin`: a 대시보드 card of the pictures (`dashboard`: which one, when there is a tree).
Nothing here calls a model.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets

from starlette.responses import Response
from starlette.routing import Route

from . import boards, chats, dash_fs, dashboard, imgjob, osdep, relpics, wiki, wiki_fs, web_wiki_tree
from .db import run_query

MAX_ORIGINAL = 20_000_000
GONE = "그림을 찾을 수 없습니다."
SAFE = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": "inline"}


def routes(ctx) -> list:
    ctx.extra_hooks.append(relpics.extra_hook)
    ctx.answer_hooks.append(relpics.hook)

    async def read(request, raw=False):
        """(project, hub, store, cid, entry) of a `.../related/...` route."""
        _, project, hub, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        ctx.chat_node(store, cid)
        eid = request.path_params["eid"]
        entry = next((e for e in await ctx.blocking(store._read if raw else store.entries, cid) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        return project, hub, store, cid, entry

    async def item(request, kind: str | None = None):
        project, hub, store, cid, entry = await read(request)
        found = relpics.item_of(entry, request.path_params["rid"])
        if found is None or (kind and found.get("kind") != kind):
            raise ctx.ApiError(404, GONE, "not_found")
        return project, store, cid, entry, found

    @ctx.api
    async def thumb(request):
        project, store, cid, _, found = await item(request, "image")
        got = await ctx.blocking(relpics.thumb_bytes, project, store, cid, found)
        if got is None:
            raise ctx.ApiError(404, "작은 그림이 없습니다.", "not_found")
        data, kind = got
        tag = '"' + hashlib.sha256(data).hexdigest()[:24] + '"'
        headers = {**SAFE, "ETag": tag, "Cache-Control": "private, max-age=86400"}
        if tag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type=kind, headers=headers)

    def original_bytes(project, found: dict) -> tuple[bytes, str]:
        sha = found.get("sha") or ""
        source = (found.get("doc") or {}).get("source")
        try:
            rows = run_query(project.warehouse, (
                f"SELECT i.format, i.file FROM docs.images i WHERE i.image_sha = '{sha}' AND EXISTS (SELECT 1 FROM "
                f"docs.image_uses u WHERE u.image_sha = i.image_sha AND u.source = '{str(source).replace(chr(39), chr(39) * 2)}')"),
                max_rows=1)["rows"] if relpics.re.fullmatch(r"[0-9a-f]{64}", sha) else []
        except Exception:
            rows = []
        if not rows:
            raise ctx.ApiError(404, GONE, "not_found")
        kind, name = rows[0]
        if not isinstance(name, str):
            raise ctx.ApiError(404, "원본을 보관하지 않아 작은 그림만 있습니다.", "no_original")
        if kind not in relpics.SHOWN_TYPES or name != f"{sha}.{kind}":
            raise ctx.ApiError(415, "이 형식의 그림은 화면에 보여 줄 수 없습니다.", "unsupported")
        folder = imgjob.folder(project)
        path = folder / name
        if any(os.path.lexists(p) and osdep.is_link(p) for p in (folder, path)):
            raise ctx.ApiError(404, GONE, "not_found")
        try:
            if path.stat().st_size > MAX_ORIGINAL:
                raise ctx.ApiError(413, "그림이 너무 큽니다.", "too_large")
            data = path.read_bytes()
        except OSError:
            raise ctx.ApiError(404, "원본을 보관하지 않아 작은 그림만 있습니다.", "no_original") from None
        if hashlib.sha256(data).hexdigest() != sha:
            raise ctx.ApiError(404, GONE, "not_found")
        return data, relpics.SHOWN_TYPES[kind]

    @ctx.api
    @ctx.reads
    async def original(request):
        project, _, _, _, found = await item(request, "image")
        data, kind = await ctx.blocking(original_bytes, project, found)
        return Response(data, media_type=kind, headers={**SAFE, "Cache-Control": "private, max-age=3600",
                                                         "ETag": '"' + found["sha"][:24] + '"'})

    def table_rows(project, found: dict) -> dict:
        doc = found.get("doc") or {}
        number = found.get("table")
        rows, header = [], list(found.get("header") or [])
        live = False
        if isinstance(number, int):
            esc = lambda v: "'" + str(v).replace("'", "''") + "'"
            place = f"source = {esc(doc.get('source'))} AND path = {esc(doc.get('path'))} AND table_id = {number}"
            try:
                head = run_query(project.warehouse, f"SELECT header FROM docs.tables WHERE {place}", max_rows=1)["rows"]
                if head:
                    header = list(head[0][0] or [])
                    rows = [list(r[0] or []) for r in run_query(
                        project.warehouse, f"SELECT cells FROM docs.table_rows WHERE {place} ORDER BY row_no LIMIT 500",
                        max_rows=500)["rows"]]
                    live = True
            except Exception:
                pass
        if not live:
            rows = [list(r) for r in found.get("rows") or []]
        return {"header": header, "rows": rows, "live": live, "caption": found.get("caption"), "doc": doc,
                "locator": found.get("locator"), "n_rows": found.get("n_rows"),
                "note": None if live else "문서가 바뀌어 저장해 둔 앞부분만 보여 줍니다."}

    @ctx.api
    @ctx.reads
    async def table(request):
        project, _, _, _, found = await item(request, "table")
        return await ctx.blocking(table_rows, project, found)

    def chosen(entry: dict, data: dict) -> dict:
        ids = data.get("ids")
        if ids is not None and not (isinstance(ids, list) and 0 < len(ids) <= relpics.MAX_ITEMS
                                    and all(isinstance(i, str) for i in ids)):
            raise ctx.ApiError(400, "ids: 그림 id 목록이어야 합니다.")
        items = [i for i in relpics.stored(entry) if ids is None or i["id"] in ids]
        if not items:
            raise ctx.ApiError(404, GONE, "not_found")
        return {**entry, relpics.RELATED: items}

    @ctx.api
    async def to_wiki(request):
        project, hub, store, cid, entry = await read(request)
        picked = chosen(entry, await ctx.body(request))
        if await ctx.blocking(wiki.reserved, project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        from . import wiki_assets

        def make() -> dict:
            names = {}
            for one in relpics.stored(picked):
                if one.get("kind") != "image" or one.get("sensitive"):
                    continue
                got = relpics.thumb_bytes(project, store, cid, one)
                if got is None:
                    continue
                try:
                    names[one["id"]] = wiki_assets.store(project, got[0])["name"]
                except wiki_assets.AssetError:
                    continue
            body = relpics.wiki_body(picked, names, depth=1)  # a new page is in 노트/
            question = " ".join(str(entry.get("question") or "").split())[:40]
            base = "".join(" " if c in '\\/:*?"<>|#[]' or ord(c) < 32 else c for c in question).strip() or "답"
            for number in range(1, 10):
                title = f"관련 그림 - {base}" + (f" {number}" if number > 1 else "")
                try:
                    path = wiki_fs.new_page(project, "", title, body)
                except wiki.WikiError as exc:
                    if getattr(exc, "code", "") == "exists":
                        continue
                    raise
                return {"path": path, "title": wiki_fs.title_of(title), "pictures": len(names)}
            raise ctx.ApiError(409, "같은 제목의 문서가 너무 많습니다.", "exists")

        try:
            return await web_wiki_tree.gated(ctx, hub, project, True, make)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), getattr(exc, "code", "failed")) from None

    @ctx.api
    async def pin(request):
        project, hub, _, cid, entry = await read(request)
        data = await ctx.body(request)
        picked = chosen(entry, data)
        heading = dashboard.title_of(data.get("title")) or dashboard.title_of("관련 그림 · " + str(entry.get("question") or ""))
        source = {"chat": cid, "entry": str(entry.get("id"))}
        question = str(entry.get("question") or "")[:500]

        def add_to_tree() -> tuple:
            target = data.get("dashboard")
            if target is not None and not (isinstance(target, str) and dash_fs.DASH_ID.fullmatch(target)):
                raise ctx.ApiError(404, "대시보드를 찾을 수 없습니다.", "not_found")
            sha = data.get("sha")
            if sha is not None and not isinstance(sha, str):
                raise ctx.ApiError(400, "sha: 문자열이어야 합니다.")
            try:
                if dash_fs.pending(project):
                    dash_fs.migrate(project)
                return dash_fs.pin_pictures(project, target, sha, heading or "관련 그림",
                                            relpics.card_items(picked, None), source, question)
            except (wiki.WikiError, boards.BoardError) as exc:
                raise ctx.ApiError(exc.status, getattr(exc, "message", None) or str(exc), exc.code) from None

        if dash_fs.moved(project):  # the old board is no longer shown: the card goes into a dashboard file
            async with hub.edit:
                ctx.edit_ok(hub)
                card, board = await ctx.blocking(add_to_tree)
            return {"id": card["id"], "title": card["title"], "dashboard": board["id"],
                    "dashboard_title": board["title"]}, 201

        def add() -> dict:
            cards = dashboard.load_cards(project)
            if len(cards) >= dashboard.MAX_CARDS:
                raise dashboard.BoardError(f"대시보드 카드는 {dashboard.MAX_CARDS}장까지입니다. 쓰지 않는 카드를 떼세요.", 409, "full")
            items = relpics.card_items(picked, None)
            card = {"id": f"d{secrets.token_hex(5)}", "title": heading or "관련 그림", "view": relpics.CARD_VIEW,
                    "w": 2 if len(items) > 2 else 1, "from": source,
                    "items": items, "question": question, "created": chats._now()}
            dashboard._store(project, [*cards, card])
            return card

        async with hub.edit:  # one change at a time, as web_board does; nothing is awaited inside
            try:
                card = add()
            except dashboard.BoardError as exc:
                raise ctx.ApiError(exc.status, exc.message, exc.code) from None
        return {"id": card["id"], "title": card["title"]}, 201

    @ctx.api
    async def visibility(request):
        from . import asset_visibility, model

        project, hub, store, cid, entry = await read(request, raw=True)
        preview = request.method in ("GET", "HEAD")
        data = {} if preview else await ctx.body(request)
        rid = request.path_params.get("rid")
        if rid is not None:  # single-item menus also manage reconstructed tables
            target = relpics.item_of(entry, rid)
            if not target:
                raise ctx.ApiError(404, "그림이나 표를 찾을 수 없습니다.", "not_found")
            targets = [target]
        else:
            ids = request.query_params.getlist("ids") if preview else data.get("ids")
            if not (isinstance(ids, list) and 0 < len(ids) <= relpics.MAX_ITEMS
                    and all(isinstance(i, str) for i in ids) and len(set(ids)) == len(ids)):
                raise ctx.ApiError(400, "선택한 그림 목록을 확인하세요.")
            # The caller can only name pictures on this answer. Reject the whole set on a stale id.
            available = {i["id"]: i for i in relpics.stored(entry) if i.get("kind") == "image"
                         and isinstance(i.get("sha"), str) and re.fullmatch(r"[0-9a-f]{64}", i["sha"])}
            if not all(i in available for i in ids):
                raise ctx.ApiError(404, GONE, "not_found")
            targets = [available[i] for i in ids]
        if preview:
            return await ctx.blocking(asset_visibility.impact_many, project, store, targets)
        scope, hidden = data.get("scope"), data.get("hidden")
        if scope not in ("output", "source") or type(hidden) is not bool or data.get("confirm") is not True:
            raise ctx.ApiError(400, "대상과 적용 범위를 확인하세요.")
        async with hub.edit:
            try:
                return await ctx.blocking(asset_visibility.change_many, project, cid, entry["id"], targets, scope, hidden)
            except model.Busy as exc:
                raise ctx.ApiError(409, str(exc), "busy") from None
            except OSError:
                raise ctx.ApiError(409, "제외 기록을 저장하지 못했습니다. 저장 공간과 쓰기 권한을 확인하세요.") from None

    @ctx.api
    async def exclusions(request):
        from . import asset_visibility, model

        _, project, hub = ctx.open_project(request)
        if request.method in ("GET", "HEAD"):
            return await ctx.blocking(asset_visibility.catalog, project.root)
        data = await ctx.body(request)
        token = data.get("token")
        if not isinstance(token, str) or data.get("confirm") is not True:
            raise ctx.ApiError(400, "복원할 항목을 확인하세요.")
        async with hub.edit:
            record = asset_visibility.load(project.root)["hidden"].get(token)
            if not record or record["scope"] != "source":
                raise ctx.ApiError(404, "제외한 항목을 찾을 수 없습니다.", "not_found")
            try:
                return await ctx.blocking(asset_visibility.change, project, None, None, record, "source", False)
            except model.Busy as exc:
                raise ctx.ApiError(409, str(exc), "busy") from None

    path = ctx.base + "/chats/{cid}/entries/{eid}/related"
    return [Route(ctx.base + "/asset-exclusions", exclusions, methods=["GET", "POST"]),
            Route(path + "/visibility", visibility, methods=["GET", "POST"]),
            Route(path + "/{rid}/visibility", visibility, methods=["GET", "POST"]),
            Route(path + "/{rid}/thumb", thumb, methods=["GET"]),
            Route(path + "/{rid}/original", original, methods=["GET"]),
            Route(path + "/{rid}/table", table, methods=["GET"]),
            Route(path + "/wiki", to_wiki, methods=["POST"]),
            Route(path + "/pin", pin, methods=["POST"])]
