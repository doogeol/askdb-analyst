"""Web server: 설정 › 그림과 표 and the pictures/tables browser of the 자료 screen (0.8.5). `ctx` is built by
`web.create_app`; every route passes the server's own cross-site and token guard (`web.Guard`).

- `GET/PUT {base}/images/settings`: caps, what is kept, counts, size on disk, where the store is.
- `POST {base}/images/rebuild`: every document's pictures and tables are taken out again at the next sync (started
  now when nothing else runs).
- `GET {base}/images/catalog`: the pictures of the documents (filters: source, origin, size, has text, words).
- `GET {base}/images/{sha}/thumb?source=`: a thumbnail, only of a picture one of whose uses is in that source.
- `GET {base}/doc-tables`, `GET {base}/doc-tables/rows`: the tables inside documents and the rows of one.
- `GET {base}/doc-items/counts`: 그림 N · 표 N of every source.
Nothing here calls a model or sends anything off this PC.
"""
from __future__ import annotations

import datetime as dt
import os
import re

from starlette.responses import Response
from starlette.routing import Route

from . import imgread, imgstore, osdep
from .config import Project
from .db import run_query

ORIGINS = {"file": "그림 파일", "pdf_bitmap": "PDF", "office": "Word·Excel·한글", "slide": "슬라이드", "html": "HTML",
           "mail": "메일", "chat": "대화"}
SIZES = {"small": "greatest(coalesce(i.width, 0), coalesce(i.height, 0)) < 300",
         "medium": "greatest(coalesce(i.width, 0), coalesce(i.height, 0)) BETWEEN 300 AND 999",
         "large": "greatest(coalesce(i.width, 0), coalesce(i.height, 0)) >= 1000"}
PAGE = 60
MAX_THUMB = 3_000_000
TYPES = {"png": "image/png", "jpg": "image/jpeg"}
BACKUP_WARN = 500_000_000  # bytes of pictures from which the card says backups grow by that much


def lit(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def routes(ctx) -> list:
    base = ctx.base

    def sources_of(project: Project) -> list[str]:
        return [s["name"] for s in project.load().get("sources", []) if isinstance(s, dict) and "name" in s]

    def scope(project: Project, request) -> list[str]:
        """The sources asked for: one (`source`), else every source (narrowed by `only`)."""
        names = sources_of(project)
        source = request.query_params.get("source") or ""
        only = [s for s in (request.query_params.get("only") or "").split(",") if s]
        if source:
            if source not in names or (only and source not in only):
                raise ctx.ApiError(404, "없는 자료입니다.", "not_found")
            return [source]
        return [n for n in names if not only or n in only]

    def query(project: Project, sql: str, rows: int = 1000) -> list:
        if not project.warehouse.is_file():
            return []
        try:
            return run_query(project.warehouse, sql, max_rows=rows)["rows"]
        except Exception:  # a warehouse built before 0.8.5: nothing to show yet
            return []

    def number(request, key: str, default: int, most: int) -> int:
        try:
            return max(0, min(int(request.query_params.get(key, default)), most))
        except ValueError:
            raise ctx.ApiError(400, f"{key} 는 숫자여야 합니다.") from None

    def words(request) -> str:
        return " ".join((request.query_params.get("q") or "").split())[:100]

    # --- 설정 › 그림과 표 ------------------------------------------------------------------------------------

    def card(project: Project) -> dict:
        folder = imgstore.folder_of(project.root)
        found = imgstore.settings(folder)
        disk = imgstore.disk_use(folder)
        counts = query(project, (
            "SELECT (SELECT count(*) FROM docs.images WHERE NOT coalesce(decoration, false) AND format IS NOT NULL), "
            "(SELECT count(*) FROM docs.image_uses), (SELECT count(*) FROM docs.images WHERE decoration), "
            "(SELECT count(*) FROM docs.images WHERE thumb IS NOT NULL), "
            "(SELECT count(*) FROM docs.tables WHERE kind = 'table'), (SELECT count(*) FROM docs.tables WHERE kind = 'chart'), "
            "(SELECT count(*) FROM docs.images WHERE status = 'skipped')"))
        names = ("pictures", "uses", "decorations", "thumbs", "tables", "charts", "skipped")
        total = disk["originals"] + disk["thumbs"] + disk["readings"]
        try:
            shown = str(folder.relative_to(project.root))
        except ValueError:
            shown = str(folder)
        return {"settings": {k: v for k, v in found.items() if k != "generation"}, "defaults": imgstore.DEFAULTS,
                "ranges": imgstore.RANGES, "disk": {**disk, "total": total}, "folder": shown,
                "counts": dict(zip(names, counts[0])) if counts else dict.fromkeys(names, 0),
                "backup_warning": total >= BACKUP_WARN}

    @ctx.api
    @ctx.reads
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(card, project)

    @ctx.api
    async def put(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        if not isinstance(data, dict) or not data:
            raise ctx.ApiError(400, "바꿀 설정이 없습니다.")
        data.pop("generation", None)
        try:
            await ctx.blocking(imgstore.save_settings, imgstore.folder_of(project.root), data)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "invalid") from None
        return {**await ctx.blocking(card, project), "note": "다음 동기화부터 적용됩니다."}

    @ctx.api
    async def rebuild(request):
        _, project, hub = ctx.open_project(request)
        folder = imgstore.folder_of(project.root)
        now = imgstore.settings(folder)
        await ctx.blocking(imgstore.save_settings, folder, {"generation": now["generation"] + 1})
        started = False
        if not (hub.sync.get("running") or hub.edit.locked() or hub.eval.get("running") or hub.wiki.get("running")
                or hub.busy or not project.load()["sources"]):
            import asyncio

            hub.sync = ctx.new_sync_state(running=True, started_at=dt.datetime.now().isoformat(timespec="seconds"))
            hub.sync_task = asyncio.create_task(ctx.run_sync(project, hub, False))
            started = True
        return {"started": started, "note": "그림과 표를 다시 꺼내는 동기화를 시작했습니다." if started
                else "다른 작업이 끝난 뒤 다음 동기화에서 다시 꺼냅니다."}

    # --- pictures ---------------------------------------------------------------------------------------------

    def catalog(project: Project, request) -> dict:
        names = scope(project, request)
        if not names:
            return {"items": [], "total": 0, "origins": ORIGINS}
        where = [f"u.source IN ({', '.join(map(lit, names))})", "NOT coalesce(i.decoration, false)",
                 "i.format IS NOT NULL"]
        origin = request.query_params.get("origin") or ""
        if origin:
            if origin not in ORIGINS:
                raise ctx.ApiError(400, "종류를 잘못 골랐습니다.")
            where.append(f"u.origin = {lit(origin)}")
        size = request.query_params.get("size") or ""
        if size:
            if size not in SIZES:
                raise ctx.ApiError(400, "크기를 잘못 골랐습니다.")
            where.append(SIZES[size])
        text = request.query_params.get("text") or ""
        if text in ("yes", "no"):
            has = "(coalesce(i.ocr_text, '') <> '' OR coalesce(i.description, '') <> '' OR coalesce(u.caption, '') <> '')"
            where.append(has if text == "yes" else f"NOT {has}")
        found = words(request)
        if found:
            like = lit("%" + found.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
            where.append(f"(u.caption ILIKE {like} ESCAPE '\\' OR u.label ILIKE {like} ESCAPE '\\' OR u.path ILIKE {like} "
                         f"ESCAPE '\\' OR i.ocr_text ILIKE {like} ESCAPE '\\' OR i.description ILIKE {like} ESCAPE '\\')")
        offset, limit = number(request, "offset", 0, 1_000_000), number(request, "limit", PAGE, 200) or PAGE
        body = (f"FROM docs.image_uses u JOIN docs.images i USING (image_sha) WHERE {' AND '.join(where)} "
                "QUALIFY row_number() OVER (PARTITION BY u.image_sha, u.source ORDER BY u.path, u.use_id) = 1")
        rows = query(project, (
            "SELECT u.image_sha, u.source, u.path, u.page, u.label, u.caption, u.origin, i.width, i.height, i.format, "
            "i.bytes, i.status, coalesce(i.ocr_text, '') <> '' OR coalesce(i.description, '') <> '', "
            "i.thumb IS NOT NULL, i.class, count(*) OVER (PARTITION BY u.image_sha, u.source) "
            f"{body} ORDER BY u.source, u.path, u.page NULLS FIRST, u.use_id LIMIT {limit} OFFSET {offset}"), limit)
        # How many places use each picture (count(*) OVER above runs after QUALIFY): asked apart.
        total = query(project, f"SELECT count(*) FROM (SELECT 1 {body})")
        keys = ("sha", "source", "path", "page", "label", "caption", "origin", "width", "height", "format", "bytes",
                "status", "has_text", "thumb", "class", "places")
        items = [dict(zip(keys, row)) for row in rows]
        if items:
            shas = ", ".join(lit(i["sha"]) for i in items)
            places = dict(query(project, f"SELECT image_sha, count(*) FROM docs.image_uses WHERE image_sha IN ({shas}) "
                                         f"AND source IN ({', '.join(map(lit, names))}) GROUP BY 1", 1000))
            for item in items:
                item["places"] = places.get(item["sha"], 1)
                item["shown"] = item["format"] in ("png", "jpg", "gif", "webp", "bmp")
        return {"items": items, "total": total[0][0] if total else 0, "origins": ORIGINS, "offset": offset,
                "limit": limit}

    @ctx.api
    @ctx.reads
    async def pictures(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(catalog, project, request)

    def thumb_bytes(project: Project, request) -> tuple[bytes, str]:
        sha = request.path_params["sha"]
        if not imgread.SHA.fullmatch(sha):
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        names = scope(project, request)
        if len(names) != 1:
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        rows = query(project, (f"SELECT i.thumb FROM docs.images i WHERE i.image_sha = {lit(sha)} AND EXISTS "
                               f"(SELECT 1 FROM docs.image_uses u WHERE u.image_sha = i.image_sha AND u.source = {lit(names[0])})"), 1)
        name = rows[0][0] if rows else None
        if not isinstance(name, str) or name not in (f"{sha}.png", f"{sha}.jpg"):
            raise ctx.ApiError(404, "작은 그림이 없습니다.", "not_found")
        folder = imgstore.folder_of(project.root) / imgstore.THUMBS
        path = folder / name
        if any(os.path.lexists(p) and osdep.is_link(p) for p in (folder.parent, folder, path)):
            raise ctx.ApiError(404, "작은 그림이 없습니다.", "not_found")
        try:
            if path.stat().st_size > MAX_THUMB:
                raise ctx.ApiError(413, "그림이 너무 큽니다.", "too_large")
            data = path.read_bytes()
        except OSError:
            raise ctx.ApiError(404, "작은 그림이 없습니다.", "not_found") from None
        return data, TYPES[name.rsplit(".", 1)[1]]

    @ctx.api
    @ctx.reads
    async def thumb(request):
        _, project, _ = ctx.open_project(request)
        data, kind = await ctx.blocking(thumb_bytes, project, request)
        return Response(data, media_type=kind, headers={
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, max-age=600", "Content-Disposition": "inline"})

    # --- tables -----------------------------------------------------------------------------------------------

    def tables(project: Project, request) -> dict:
        names = scope(project, request)
        if not names:
            return {"items": [], "total": 0}
        where = [f"source IN ({', '.join(map(lit, names))})"]
        kind = request.query_params.get("kind") or ""
        if kind:
            if kind not in ("table", "chart"):
                raise ctx.ApiError(400, "종류를 잘못 골랐습니다.")
            where.append(f"kind = {lit(kind)}")
        found = words(request)
        if found:
            like = lit("%" + found.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
            where.append(f"(caption ILIKE {like} ESCAPE '\\' OR heading ILIKE {like} ESCAPE '\\' OR path ILIKE {like} ESCAPE '\\' "
                         f"OR array_to_string(header, ' ') ILIKE {like} ESCAPE '\\')")
        offset, limit = number(request, "offset", 0, 1_000_000), number(request, "limit", PAGE, 200) or PAGE
        sql = " AND ".join(where)
        rows = query(project, ("SELECT source, path, table_id, origin, kind, locator, page, caption, heading, header, n_rows, "
                               f"n_cols, truncated, len(coalesce(images, [])) FROM docs.tables WHERE {sql} "
                               f"ORDER BY source, path, table_id LIMIT {limit} OFFSET {offset}"), limit)
        total = query(project, f"SELECT count(*) FROM docs.tables WHERE {sql}")
        keys = ("source", "path", "id", "origin", "kind", "locator", "page", "caption", "heading", "header", "n_rows",
                "n_cols", "truncated", "pictures")
        items = [{**dict(zip(keys, row)), "header": list(row[9] or [])[:20]} for row in rows]
        return {"items": items, "total": total[0][0] if total else 0, "offset": offset, "limit": limit}

    @ctx.api
    @ctx.reads
    async def table_list(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(tables, project, request)

    def table_rows(project: Project, request) -> dict:
        names = scope(project, request)
        path = request.query_params.get("path") or ""
        try:
            number_ = int(request.query_params.get("id") or "")
        except ValueError:
            raise ctx.ApiError(400, "표 번호가 없습니다.") from None
        path = re.sub(r"#tables$", "", path)
        if len(names) != 1 or not path or len(path) > 2000:
            raise ctx.ApiError(404, "표를 찾을 수 없습니다.", "not_found")
        place = f"source = {lit(names[0])} AND path = {lit(path)} AND table_id = {number_}"
        head = query(project, ("SELECT origin, kind, locator, page, caption, heading, header, n_rows, n_cols, truncated, "
                               f"raw_table, coalesce(images, []) FROM docs.tables WHERE {place}"), 1)
        if not head:
            raise ctx.ApiError(404, "표를 찾을 수 없습니다.", "not_found")
        rows = query(project, f"SELECT cells FROM docs.table_rows WHERE {place} ORDER BY row_no LIMIT 500", 500)
        keys = ("origin", "kind", "locator", "page", "caption", "heading", "header", "n_rows", "n_cols", "truncated",
                "raw_table", "pictures")
        info = dict(zip(keys, head[0]))
        return {**info, "source": names[0], "path": path, "id": number_, "header": list(info["header"] or []),
                "pictures": list(info["pictures"] or [])[:10], "rows": [list(r[0] or []) for r in rows]}

    @ctx.api
    @ctx.reads
    async def table_one(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(table_rows, project, request)

    def counts(project: Project) -> dict:
        names = sources_of(project)
        out = {n: {"pictures": 0, "tables": 0} for n in names}
        for source, n in query(project, ("SELECT u.source, count(DISTINCT u.image_sha) FROM docs.image_uses u JOIN docs.images i "
                                         "USING (image_sha) WHERE NOT coalesce(i.decoration, false) AND i.format IS NOT NULL "
                                         "GROUP BY 1")):
            if source in out:
                out[source]["pictures"] = n
        for source, n in query(project, "SELECT source, count(*) FROM docs.tables GROUP BY 1"):
            if source in out:
                out[source]["tables"] = n
        return {"sources": out}

    @ctx.api
    @ctx.reads
    async def source_counts(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(counts, project)

    images = base + "/images"
    return [Route(images + "/settings", show, methods=["GET"]), Route(images + "/settings", put, methods=["PUT"]),
            Route(images + "/rebuild", rebuild, methods=["POST"]), Route(images + "/catalog", pictures, methods=["GET"]),
            Route(images + "/{sha}/thumb", thumb, methods=["GET"]),
            Route(base + "/doc-tables", table_list, methods=["GET"]),
            Route(base + "/doc-tables/rows", table_one, methods=["GET"]),
            Route(base + "/doc-items/counts", source_counts, methods=["GET"])]
