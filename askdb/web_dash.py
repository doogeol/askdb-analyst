"""Web server: the dashboard tree (design-dashboard-tree §2). `ctx` is built by `web.create_app`.

Routes are in `docs/dash-contract.md`. Every change takes the gate (an automatic sync gives way, then
`hub.edit`, a running sync refuses) and runs in a thread; paths from the browser reach the disk only
through `dash_fs`. Nothing here accepts SQL and nothing returns it: a card's SQL is read from a stored
answer (or a reviewed proposal) on the server.
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from starlette.responses import Response
from starlette.routing import Route

from . import agent, aijobs, apps, backends, boardfiles, boards, chat_share, dash_ai, dash_fs, dash_objects, dashboard, share, slides, web_share, wiki, wiki_share, xlsx

KINDS = ("dashboard", "folder")
MAX_DELETE = 500  # a delete goes to the trash, so it can be taken back
MOVED = "대시보드를 새 화면으로 옮겼습니다."


def routes(ctx) -> list:
    def refused(function, *args):
        """The call, with what the tree refuses as the route's error; a stale file brings its present form."""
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
        except (wiki.WikiError, boards.BoardError) as exc:
            raise ctx.ApiError(exc.status, getattr(exc, "message", None) or str(exc), exc.code) from None

    async def gated(hub, function, *args):
        async with hub.edit:
            ctx.edit_ok(hub)
            return await ctx.blocking(refused, function, *args)

    async def read(function, *args):
        return await ctx.blocking(refused, function, *args)

    def lock(hub) -> asyncio.Lock:
        if not hasattr(hub, "board_lock"):
            hub.board_lock = asyncio.Lock()
        return hub.board_lock

    async def opened(request):
        """(project, hub, notice): the first request of a project moves the old board into the tree."""
        _, project, hub = ctx.open_project(request)
        notice = None
        if dash_fs.pending(project):
            notice = await gated(hub, dash_fs.migrate, project)
        return project, hub, notice

    def ident(request) -> str:
        found = request.path_params["bid"]
        if not dash_fs.DASH_ID.fullmatch(found):
            raise ctx.ApiError(404, "대시보드를 찾을 수 없습니다.", "not_found")
        return found

    def target(data: dict) -> tuple:
        kind = data.get("type")
        if kind not in KINDS:
            raise ctx.ApiError(400, "type 은 dashboard, folder 중 하나입니다.")
        found, path = data.get("id"), data.get("path")
        if not (isinstance(found, str) or isinstance(path, str)):
            raise ctx.ApiError(400, "id 나 path 가 필요합니다.")
        sha = data.get("sha")
        if sha is not None and not (isinstance(sha, str) and len(sha) <= 64):
            raise ctx.ApiError(400, "sha: 문자열이어야 합니다.")
        return kind, found if isinstance(found, str) else None, path if isinstance(path, str) else None, sha

    async def end_links(project) -> None:
        """A dashboard that went to the trash loses its links (a snapshot of it is a copy that must not outlive it)."""
        def alive() -> set:
            return {e["id"] for e in dash_fs.scan(project)[1] if e["id"]}
        if await ctx.blocking(lambda: share.drop_dashboards(project, alive())) and (sharing := ctx.app_state.get("sharing")):
            await sharing.apply()

    async def shown(project, hub, found: str, busy: bool = False) -> dict:
        entry = await read(dash_fs.find, project, found)
        return {**await read(dash_fs.page, project, entry), "busy": busy}

    # --- the tree ---

    @ctx.api
    async def tree(request):
        project, _, notice = await opened(request)
        return {**await read(dash_fs.listing, project), "notice": notice}

    @ctx.api
    async def new(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        made = await gated(hub, dash_fs.create, project, ctx.string(data, "folder", 400, optional=True),
                           ctx.string(data, "title", 1000), ctx.string(data, "template", 20, optional=True) or "blank")
        return made, 201

    @ctx.api
    async def new_folder(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        return {"path": await gated(hub, dash_fs.new_folder, project, ctx.string(data, "parent", 400, optional=True),
                                    ctx.string(data, "name", 1000))}, 201

    @ctx.api
    async def rename(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        kind, found, path, sha = target(data)
        new = ctx.string(data, "title" if kind == "dashboard" else "name", 1000)
        dry = ctx.boolean(data, "dry", False)
        if dry:
            return await read(dash_fs.rename, project, kind, found, path, new, sha, True, False)
        return await gated(hub, dash_fs.rename, project, kind, found, path, new, sha, False, True)

    @ctx.api
    async def move(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        kind, found, path, sha = target(data)
        to, dry = ctx.string(data, "to", 400, optional=True), ctx.boolean(data, "dry", False)
        if dry:
            return await read(dash_fs.move, project, kind, found, path, to, sha, True, False)
        return await gated(hub, dash_fs.move, project, kind, found, path, to, sha, False, True)

    @ctx.api
    async def duplicate(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        return await gated(hub, dash_fs.duplicate, project, ctx.string(data, "id", 40)), 201

    @ctx.api
    async def delete(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        kind, found, path, sha = target(data)
        if ctx.boolean(data, "dry", False):
            return await read(dash_fs.delete, project, kind, found, path, sha, True, False)
        done = await gated(hub, dash_fs.delete, project, kind, found, path, sha, False, True)
        await end_links(project)
        return done

    def delete_each(project, items: list) -> tuple[list, list]:
        """`dash_fs.delete` for each item, one failing never stops the rest: (removed, failed). An item
        inside a chosen folder goes with it. Without a sha nothing is compared (the single route insists)."""
        with dash_fs.lock(project):
            paths = {e["id"]: e["path"] for e in dash_fs.scan(project)[1] if e["id"]}
            folders = [wiki.nfc(i["path"]) for i in items if i["kind"] == "folder" and i["path"]]
            removed, failed = [], []
            for item in items:
                kind, found, path, sha = item["kind"], item["id"], item["path"], item["sha"]
                where = wiki.nfc(path) if path else paths.get(found)
                if where and any(where != f and where.startswith(f + "/") for f in folders):
                    continue
                try:
                    # No sha is compared here on purpose (strict is off): the page goes to the trash, which keeps
                    # the text, so a delete of a page changed meanwhile can be taken back with 되돌리기.
                    done = dash_fs.delete(project, kind, found, path, sha)
                    removed.append({"type": kind, **({"id": found} if found else {}),
                                    "path": where or "", "trash": done["trash"]})
                except (wiki.WikiError, boards.BoardError, OSError) as exc:
                    failed.append({"type": kind, **({"id": found} if found else {}),
                                   **({"path": path} if path else {}),
                                   "error": getattr(exc, "message", None) or str(exc),
                                   "code": getattr(exc, "code", "failed")})
        return removed, failed

    @ctx.api
    async def delete_many(request):
        project, hub, _ = await opened(request)
        listed = (await ctx.body(request)).get("items")
        if not (isinstance(listed, list) and 1 <= len(listed) <= MAX_DELETE and all(isinstance(i, dict) for i in listed)):
            raise ctx.ApiError(400, f"items: 항목 1~{MAX_DELETE}개여야 합니다.")
        items = []
        for entry in listed:
            kind, found, path, sha = target(entry)
            items.append({"kind": kind, "id": found, "path": path, "sha": sha})
        removed, failed = await gated(hub, delete_each, project, items)
        if removed:
            await end_links(project)
        return {"removed": removed, "failed": failed}

    @ctx.api
    async def trash(request):
        project, _, _ = await opened(request)
        return await read(dash_fs.trash, project)

    @ctx.api
    async def restore(request):
        project, hub, _ = await opened(request)
        return await gated(hub, dash_fs.restore, project, request.path_params["tid"])

    @ctx.api
    async def purge_one(request):
        project, hub, _ = await opened(request)
        await gated(hub, dash_fs.purge, project, request.path_params["tid"])
        return {}

    @ctx.api
    async def purge_all(request):
        project, hub, _ = await opened(request)
        await gated(hub, dash_fs.purge, project, None)
        return {}

    @ctx.api
    async def search(request):
        project, _, _ = await opened(request)
        query = request.query_params.get("q", "")[:200]
        return {"hits": await read(dash_fs.search, project, query)}

    # --- one dashboard ---

    @ctx.api
    async def show(request):
        project, _, _ = await opened(request)
        return await shown(project, None, ident(request))

    @ctx.api
    async def change(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        sha, ops = ctx.string(data, "sha", 64), data.get("ops")
        if not (isinstance(ops, list) and all(isinstance(op, dict) for op in ops)):
            raise ctx.ApiError(400, "ops: 변경의 목록이어야 합니다.")
        ops = [{k: v for k, v in op.items() if not k.startswith("_")} for op in ops]  # nothing private from the page
        for op in ops:
            if op.get("op") == "fill":
                op["_entry"] = await answer(request, op)
        entry = await gated(hub, dash_fs.patch, project, ident(request), sha, ops)
        return {"sha": entry["sha"], "dashboard": await read(dash_fs.page, project, entry), "made": entry["_made"]}

    async def answer(request, data: dict):
        """The stored answer a request names (its SQL is read from here, never from the request)."""
        _, _, hub, store = ctx.open_store(request)
        cid, eid = ctx.string(data, "chat", 40), ctx.string(data, "entry", 40)
        ctx.chat_node(store, cid)
        found = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if found is None:
            raise ctx.ApiError(404, "답을 찾을 수 없습니다.", "not_found")
        return found

    @ctx.api
    async def pin(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        sha = data.get("sha")
        if sha is not None and not isinstance(sha, str):
            raise ctx.ApiError(400, "sha: 문자열이어야 합니다.")
        found = await answer(request, data)
        card, entry = await gated(hub, dash_fs.pin, project, ident(request), sha, found, ctx.string(data, "chat", 40),
                                  data.get("view"), data.get("title"), data.get("column_index"))
        return {"id": card["id"], "title": card["title"], "sha": entry["sha"]}, 201

    def card_id(request) -> str:
        found = request.path_params["cid"]
        if not dash_fs.CARD_ID.fullmatch(found):
            raise ctx.ApiError(404, "카드를 찾을 수 없습니다.", "not_found")
        return found

    @ctx.api
    async def objects(request):
        """Objects of a stored answer as cards (docs/dash-contract.md): what a card keeps is read from the entry."""
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        sha, replace = data.get("sha"), data.get("replace")
        if sha is not None and not (isinstance(sha, str) and len(sha) <= 64):
            raise ctx.ApiError(400, "sha: 문자열이어야 합니다.")
        if replace is not None and not (isinstance(replace, str) and dash_fs.CARD_ID.fullmatch(replace)):
            raise ctx.ApiError(400, "replace: 카드 id 여야 합니다.")
        items = data.get("objects")
        if not (isinstance(items, list) and 1 <= len(items) <= dash_objects.MAX_OBJECTS
                and all(isinstance(i, dict) for i in items)):
            raise ctx.ApiError(400, f"objects: 1~{dash_objects.MAX_OBJECTS}개의 항목이어야 합니다.")
        keep = ctx.boolean(data, "keep", False)
        found = await answer(request, data)
        made, entry = await gated(hub, dash_objects.pin, project, ident(request), sha, found,
                                  ctx.string(data, "chat", 40), items, keep, replace)
        return {"sha": entry["sha"], "cards": [{"id": c["id"], "type": c["type"], "title": c.get("title"),
                                                "object": dash_objects.object_of(c)} for c in made]}, 201

    @ctx.api
    async def pinned(request):
        project, _, _ = await opened(request)
        return {"pins": await read(dash_objects.pinned, project, request.query_params.get("chat", "")[:40])}

    @ctx.api
    async def keep_snapshot(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        if data.get("keep") is not True:
            raise ctx.ApiError(400, "keep: 결과를 카드에 저장하는 데 동의해야 합니다.")
        entry = await gated(hub, dash_objects.keep_snapshot, project, ident(request), ctx.string(data, "sha", 64),
                            card_id(request))
        return {"sha": entry["sha"], "dashboard": await read(dash_fs.page, project, entry)}

    async def svg_page(request):
        project, _, _ = await opened(request)
        page = await read(dash_objects.svg_page, project, ident(request), card_id(request))
        if page is None:
            raise ctx.ApiError(404, "SVG 그림을 그릴 수 없습니다.", "not_found")
        return Response(page, media_type="text/html")

    @ctx.api
    async def move_card(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        to, cid = ctx.string(data, "to", 40), request.path_params["cid"]
        if not (dash_fs.DASH_ID.fullmatch(to) and dash_fs.CARD_ID.fullmatch(cid)):
            raise ctx.ApiError(404, "카드를 찾을 수 없습니다.", "not_found")
        to_sha = data.get("to_sha")
        if to_sha is not None and not (isinstance(to_sha, str) and len(to_sha) <= 64):
            raise ctx.ApiError(400, "to_sha: 문자열이어야 합니다.")
        source, target = await gated(hub, dash_fs.move_card, project, ident(request), cid, to,
                                     ctx.string(data, "sha", 64), to_sha)
        return {"sha": source["sha"], "to_sha": target["sha"], "to": target["id"]}

    async def bring_up_to_date(project, hub, found: str, force: bool, only) -> bool:
        """False while a restore runs, or when a sync swaps its new warehouse in meanwhile (the rest of the cards
        waits, the page asks again). A sync that only builds changes nothing: the cards read the warehouse of
        before, inside `reading`."""
        if hub.backup.get("running"):
            return False
        entry = await read(dash_fs.find, project, found)
        cards = await read(dash_fs.query_cards, entry, only)
        if only is not None and not cards:
            raise ctx.ApiError(404, "카드를 찾을 수 없습니다.", "not_found")
        async with ctx.reading(hub), lock(hub):
            return await ctx.blocking(dashboard.refresh_cards, project, cards, force,
                                      lambda: bool(hub.sync.get("swapping")))

    @ctx.api
    async def refresh(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        only = data.get("card")
        if only is not None and not isinstance(only, str):
            raise ctx.ApiError(400, "card: 문자열이어야 합니다.")
        found = ident(request)
        done = await bring_up_to_date(project, hub, found, ctx.boolean(data, "force", False), only)
        return await shown(project, hub, found, busy=not done)

    @ctx.api
    async def draft_put(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        return await read(dash_fs.draft_put, project, ident(request), data.get("sha"), data.get("ops"))

    @ctx.api
    async def draft_get(request):
        project, _, _ = await opened(request)
        return await read(dash_fs.draft_get, project, ident(request))

    @ctx.api
    async def draft_delete(request):
        project, _, _ = await opened(request)
        await read(dash_fs.draft_delete, project, ident(request))
        return {}

    async def export(request):
        project, hub, _ = await opened(request)
        kind, found = request.path_params["kind"], ident(request)
        if kind not in ("html", "xlsx", "pptx", "pdf"):
            raise ctx.ApiError(404, "없는 형식입니다.", "not_found")
        if kind == "xlsx" and not xlsx.available():
            raise ctx.ApiError(501, xlsx.UNAVAILABLE, "unavailable")
        done = await bring_up_to_date(project, hub, found, False, None)
        page = await shown(project, hub, found)
        cards = await read(dash_fs.export_cards, project, page["cards"])
        items = page["layout"]["items"]
        if not cards:
            raise ctx.ApiError(404, "내보낼 카드가 없습니다.", "not_found")
        if not done and any(c.get("state") == "pending" for c in cards):
            raise ctx.ApiError(409, "동기화나 복원이 끝난 뒤 다시 내보내세요.", "busy")
        title = page["title"]
        if kind == "xlsx":
            content, media = await ctx.blocking(boardfiles.to_xlsx, cards, title), xlsx.XLSX_TYPE
        elif kind == "pptx":
            content, media = await ctx.blocking(boardfiles.to_pptx, cards, title, request.path_params["id"]), slides.PPTX_TYPE
        else:  # the page: apps run isolated in HTML (?apps=0: left out), a picture of each in a PDF
            try:
                if kind == "pdf":
                    content, media = await ctx.blocking(boardfiles.to_pdf, cards, title, (), project, items), "application/pdf"
                else:
                    apps = request.query_params.get("apps") != "0"
                    content = (await ctx.blocking(boardfiles.to_html, cards, title, (), project, apps, items)).encode("utf-8", "replace")
                    media = "text/html; charset=utf-8"
            except boardfiles.appshot.NoBrowser:
                raise ctx.ApiError(409, boardfiles.NO_BROWSER, "no_browser") from None
            except boardfiles.appshot.RenderError as exc:
                raise ctx.ApiError(409, f"PDF를 만들지 못했습니다. {exc}".strip(), "render_failed") from None
            except boardfiles.wiki_share.ShareError as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        return ctx.attachment(content, media, f"{boardfiles.safe_name(title)} {boardfiles.now_text()}.{kind}")

    @ctx.api
    async def share_build(request):
        """The page of one dashboard as a link's snapshot: the HTML export, kept ten minutes (preview = file = link).
        Apps run in their isolated frames unless `apps` is false; the response policy is the page's own (`view.header_policy`)."""
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        found, apps = ident(request), ctx.boolean(data, "apps", True)
        done = await bring_up_to_date(project, hub, found, False, None)
        page = await shown(project, hub, found)
        cards = await read(dash_fs.export_cards, project, page["cards"])
        if not cards:
            raise ctx.ApiError(404, "공유할 카드가 없습니다.", "not_found")
        if not done and any(c.get("state") == "pending" for c in cards):
            raise ctx.ApiError(409, "동기화나 복원이 끝난 뒤 다시 공유하세요.", "busy")
        title = page["title"]
        try:
            text, view = await ctx.blocking(boardfiles.page, cards, title, (), project, apps)
        except wiki_share.ShareError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        content = text.encode("utf-8", "replace")
        if len(content) > chat_share.MAX_FILE:
            raise ctx.ApiError(413, "대시보드가 너무 커서 공유 파일을 만들 수 없습니다. 카드를 줄이거나 앱을 빼 보세요.", "too_large")
        counts = view.counts
        report = {"title": title, "cards": len(cards), "tables": counts["tables"], "pictures": counts["pictures"],
                  "apps": counts["apps"], "apps_running": counts["apps_running"], "apps_boxed": counts["apps_boxed"],
                  "apps_on": apps, "bytes": len(content), "large": len(content) > chat_share.LARGE_FILE,
                  "policy": view.header_policy()}
        built = wiki_share.Built(content, f"{boardfiles.safe_name(title)}.html", report, page["sha"] or "")
        return {"build": web_share.keep(hub, built, share.DASH + found), "name": built.name, "report": report}

    # --- pictures and app pages ---

    @ctx.api
    async def upload(request):
        project, hub, _ = await opened(request)
        data = await request.body()
        html = request.headers.get("x-askdb-kind") == "html"
        return {"asset": await gated(hub, dash_fs.put_asset, project, data, html)}, 201

    @ctx.api
    async def asset(request):
        _, project, _ = ctx.open_project(request)
        file = await ctx.blocking(dash_fs.asset_file, project, request.path_params["name"])
        if file is None or file.suffix == ".html":
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        return Response(await ctx.blocking(file.read_bytes), media_type=dash_fs.MEDIA[file.suffix[1:]], headers={
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, max-age=3600"})

    # --- the AI ---

    @ctx.api
    async def propose(request):
        project, _, _ = await opened(request)
        data = await ctx.body(request)
        ask, folder = ctx.string(data, "ask", 2000), ctx.string(data, "folder", 400, optional=True)
        settings, choice, ai = await ctx.blocking(backends.current)
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        try:
            return await dash_ai.propose(project, choice, ask, folder)
        except backends.BackendError as exc:
            raise ctx.ApiError(502, agent.describe_error(exc), "ai") from None
        except (wiki.WikiError, boards.BoardError) as exc:
            raise ctx.ApiError(exc.status, getattr(exc, "message", None) or str(exc), exc.code) from None

    @ctx.api
    async def propose_job(request):
        """The same proposal as a job of `aijobs` (kind "dash"): the dialog closes at once and the proposal waits for
        its review; several may run at once."""
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        ask, folder = ctx.string(data, "ask", 2000), ctx.string(data, "folder", 400, optional=True)
        settings, choice, ai = await ctx.blocking(backends.current)
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if not dash_ai.clean_text(ask, dash_ai.MAX_ASK):
            raise ctx.ApiError(400, "무엇을 위한 대시보드인지 적어 주세요.", "bad_request")

        async def work(say):
            if ctx.slots.locked():
                say("queued")
            try:
                async with ctx.slots:
                    say("model")
                    with apps.clicked():  # "AI에게 시키기" is a press of a button
                        made = await dash_ai.propose(project, choice, ask, folder or "")
                # on the disk already (dash_ai.store): it comes back after a restart until the person has seen it
                say.state["stored"] = str(dash_ai.folder(project) / f"{made['proposal']}.json")
                return made
            except backends.BackendError as exc:
                raise ctx.ApiError(502, agent.describe_error(exc), "ai") from None
            except (wiki.WikiError, boards.BoardError) as exc:
                raise ctx.ApiError(exc.status, getattr(exc, "message", None) or str(exc), exc.code) from None

        state = aijobs.start(ctx, hub, "dash", work, title=dash_ai.clean_text(ask, 40), ask=ask, folder=folder or "")
        return {"id": state["id"]}, 202

    @ctx.api
    async def create(request):
        project, hub, _ = await opened(request)
        data = await ctx.body(request)
        keep, titles = data.get("keep"), data.get("titles") or {}
        if not (isinstance(keep, list) and all(type(i) is int for i in keep) and isinstance(titles, dict)):
            raise ctx.ApiError(400, "keep: 고른 카드 번호의 목록이어야 합니다.")
        proposal = ctx.string(data, "proposal", 40)

        def build():
            made = dash_ai.proposal(project, proposal)
            cards = dash_ai.cards_of(made, keep, titles)
            title = data.get("title") if isinstance(data.get("title"), str) and data["title"].strip() else made["title"]
            folder = data.get("folder") if isinstance(data.get("folder"), str) else made.get("folder", "")
            return dash_fs.create(project, folder, title, cards=cards)

        made = await gated(hub, build)
        # made: the proposal is used, and its job (here or come back after a restart) goes with it
        stored = str(dash_ai.folder(project) / f"{proposal}.json")
        for state in [s for s in hub.ai_jobs.values() if s.get("stored") == stored]:
            aijobs.forget(hub, state["id"])
        with contextlib.suppress(OSError):
            Path(stored).unlink()
        return made, 201

    base = ctx.base + "/dash"
    return [
        Route(base, tree, methods=["GET"]), Route(base + "/new", new, methods=["POST"]),
        Route(base + "/folders", new_folder, methods=["POST"]), Route(base + "/rename", rename, methods=["POST"]),
        Route(base + "/move", move, methods=["POST"]), Route(base + "/duplicate", duplicate, methods=["POST"]),
        Route(base + "/delete", delete, methods=["POST"]),
        Route(base + "/delete-many", delete_many, methods=["POST"]), Route(base + "/trash", trash, methods=["GET"]),
        Route(base + "/trash", purge_all, methods=["DELETE"]),
        Route(base + "/trash/{tid}/restore", restore, methods=["POST"]),
        Route(base + "/trash/{tid}", purge_one, methods=["DELETE"]),
        Route(base + "/search", search, methods=["GET"]), Route(base + "/pinned", pinned, methods=["GET"]),
        Route(base + "/assets", upload, methods=["POST"]), Route(base + "/assets/{name}", asset, methods=["GET"]),
        Route(base + "/ai/propose", propose, methods=["POST"]), Route(base + "/ai/jobs", propose_job, methods=["POST"]), Route(base + "/ai/create", create, methods=["POST"]),
        Route(base + "/b/{bid}/export.{kind}", ctx.api(export), methods=["GET"]),
        Route(base + "/b/{bid}/share/build", share_build, methods=["POST"]),
        Route(base + "/b/{bid}", show, methods=["GET"]), Route(base + "/b/{bid}", change, methods=["PATCH"]),
        Route(base + "/b/{bid}/cards", pin, methods=["POST"]),
        Route(base + "/b/{bid}/cards/{cid}/move", move_card, methods=["POST"]),
        Route(base + "/b/{bid}/objects", objects, methods=["POST"]),
        Route(base + "/b/{bid}/cards/{cid}/snapshot", keep_snapshot, methods=["POST"]),
        Route(base + "/b/{bid}/cards/{cid}/svg", ctx.api(svg_page), methods=["GET"]),
        Route(base + "/b/{bid}/refresh", refresh, methods=["POST"]),
        Route(base + "/b/{bid}/draft", draft_put, methods=["PUT"]),
        Route(base + "/b/{bid}/draft", draft_get, methods=["GET"]),
        Route(base + "/b/{bid}/draft", draft_delete, methods=["DELETE"]),
    ]
