"""Web server: the wiki's folders, notes and trash (design wiki editor §9). `ctx` is built by `web.create_app`.

Page changes take hub.edit, then wiki.lock in a worker thread. A build can run alongside
edits of ordinary notes. Its generated pages and shared assets remain protected.
"""
from __future__ import annotations

import contextlib
import time

from starlette.responses import Response
from starlette.routing import Route

from . import aijobs, worksync, backends, diffs, web_wiki_ai, wiki, wiki_assets, wiki_fs, wiki_history, wiki_links, wiki_mdx, wiki_text

BUILDING = "위키 만들기가 이 항목을 사용하고 있습니다. 작업이 끝난 뒤 다시 시도하세요."
KINDS = ("page", "folder")


def refusing(ctx):
    """`refused(function, *args)`: the call, with what the wiki refuses as the route's error."""
    def refused(function, *args):
        try:
            return function(*args)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    return refused


def _build_target(project, path, kind, to):
    """The builder matches by kind and title, including front matter in an ordinary folder."""
    if kind == "trash":
        folder = wiki_fs.trashed(project, path)
        info = wiki.read_json(folder / "item.json")
        kind, path = info.get("type"), info.get("rel")
        if kind not in KINDS or not isinstance(path, str):
            return True
        found = wiki_fs.trash_payload(folder, kind)
    else:
        found = wiki_fs.locate(project, path, kind)
    rel = wiki.nfc(path)
    if wiki_fs.system(rel.partition("/")[0].casefold()) or wiki_fs.system(to.partition("/")[0].casefold()):
        return True
    entries = [(rel, found)] if kind == "page" else wiki._people(found, rel + "/", rel.count("/") + 1)
    for name, file in entries:
        page = wiki.read_page(name, file, most=2 * wiki.MAX_FRONT)
        if page.kind != "note" or page.meta.get("built_from"):
            return True
    return False


@contextlib.contextmanager
def tree_target(hub, project, path, kind, to=""):
    """Check the affected subtree and mutate it under the same lock as wiki.write_pages."""
    with wiki.lock(project), wiki_fs.writing():
        if hub.wiki.get("running") and _build_target(project, path, kind, to):
            raise wiki_fs.error(409, "busy", BUILDING)
        yield


def forget_removed(hub, removed):
    """A deleted, previously saved AI draft no longer has a page to open in the jobs list."""
    paths = {wiki.nfc(path) for path in removed}
    for job in aijobs.jobs_of(hub, "wiki"):
        saved = (job.get("result") or {}).get("saved")
        if saved and any(saved["path"] == path or saved["path"].startswith(path + "/") for path in paths):
            aijobs.forget(hub, job["id"])


async def gated(ctx, hub, project, build: bool, function, *args, target=None):
    """For shared resources keep the build gate. For a tree operation protect only its targets."""
    def change():
        if target is not None:
            with tree_target(hub, project, *target):
                return function(*args)
        return function(*args)

    async with hub.edit:
        if build and target is None and hub.wiki.get("running"):
            raise ctx.ApiError(409, BUILDING, "busy")
        ctx.edit_ok(hub)
        result = await ctx.blocking(refusing(ctx), change)
        await worksync.index_pages(ctx, hub, project)  # while a sync runs: one item for its end
    return result


def routes(ctx) -> list:
    refused = refusing(ctx)

    def kind(data: dict) -> str:
        value = data.get("type")
        if value not in KINDS:
            raise ctx.ApiError(400, "type 은 page, folder 중 하나입니다.")
        return value

    def sha_of(data: dict, type: str) -> str | None:
        """A page operation carries the sha the person saw; a folder operation carries none."""
        return ctx.string(data, "sha", 64) if type == "page" else None

    @ctx.api
    async def new_note(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        folder, title = ctx.string(data, "folder", 400, optional=True), ctx.string(data, "title", 1000)
        html = ctx.string(data, "html", 40, optional=True) or None
        template = ctx.string(data, "template", 20, optional=True) or None
        owner = backends.load_settings()[0]["wiki"]["me"]
        type = ctx.string(data, "type", 3, optional=True) or "md"
        made = await gated(ctx, hub, project, False, wiki_fs.new_note, project, folder, title, html, template, owner,
                           type)
        return {"path": made}, 201

    @ctx.api
    async def convert(request):
        """`md` <-> `mdx`: the only way a page's type changes (design mdx D4). `dry` writes nothing."""
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, to, sha = ctx.string(data, "path", 400), ctx.string(data, "to", 3), ctx.string(data, "sha", 64)
        links, dry = ctx.boolean(data, "links", True), ctx.boolean(data, "dry", False)
        if dry:
            return await ctx.blocking(refused, wiki_mdx.convert, project, path, to, sha, links, True)
        done = await gated(ctx, hub, project, True, wiki_mdx.convert, project, path, to, sha, links, False,
                           target=(path, "page"))
        web_wiki_ai.retarget(hub, wiki.nfc(path), done["path"])
        return done

    @ctx.api
    async def new_folder(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        parent, name = ctx.string(data, "parent", 400, optional=True), ctx.string(data, "name", 1000)
        return {"path": await gated(ctx, hub, project, False, wiki_fs.new_folder, project, parent, name)}, 201

    @ctx.api
    async def rename(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, type = ctx.string(data, "path", 400), kind(data)
        new = ctx.string(data, "title" if type == "page" else "name", 1000)
        links, dry = ctx.boolean(data, "links", True), ctx.boolean(data, "dry", False)
        if dry:  # writes nothing: the lock only, no gate, no new index
            return await ctx.blocking(refused, wiki_fs.rename, project, path, type, new, sha_of(data, type), links, True)
        done = await gated(ctx, hub, project, True, wiki_fs.rename, project, path, type, new, sha_of(data, type),
                           links, dry, target=(path, type))
        web_wiki_ai.retarget(hub, wiki.nfc(path), done["path"], new if type == "page" else None)
        return done

    @ctx.api
    async def move(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, type, to = ctx.string(data, "path", 400), kind(data), ctx.string(data, "to", 400, optional=True)
        links, dry = ctx.boolean(data, "links", True), ctx.boolean(data, "dry", False)
        if dry:
            return await ctx.blocking(refused, wiki_fs.move, project, path, type, to, sha_of(data, type), links, True)
        done = await gated(ctx, hub, project, True, wiki_fs.move, project, path, type, to, sha_of(data, type),
                           links, dry, target=(path, type, to))
        web_wiki_ai.retarget(hub, wiki.nfc(path), done["path"])
        return done

    @ctx.api
    async def duplicate(request):
        _, project, hub = ctx.open_project(request)
        path = ctx.string(await ctx.body(request), "path", 400)
        return {"path": await gated(ctx, hub, project, False, wiki_fs.duplicate, project, path)}, 201

    @ctx.api
    async def delete(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, type = ctx.string(data, "path", 400), kind(data)
        item = await gated(ctx, hub, project, True, wiki_fs.delete, project, path, type, sha_of(data, type),
                           target=(path, type))
        forget_removed(hub, [path])
        return {"id": item}

    @ctx.api
    async def pin(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        path, pinned = ctx.string(data, "path", 400), ctx.boolean(data, "pinned", True)
        return {"pinned": await ctx.blocking(refused, wiki_fs.pin, project, path, pinned)}

    @ctx.api
    async def show_trash(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_fs.trash, project)

    @ctx.api
    async def restore(request):
        _, project, hub = ctx.open_project(request)
        item = request.path_params["item"]
        return {"path": await gated(ctx, hub, project, True, wiki_fs.restore, project, item, target=(item, "trash"))}

    @ctx.api
    async def purge_one(request):
        _, project, hub = ctx.open_project(request)
        await gated(ctx, hub, project, False, wiki_fs.purge, project, request.path_params["item"])
        return {}

    @ctx.api
    async def purge_all(request):
        _, project, hub = ctx.open_project(request)
        await gated(ctx, hub, project, False, wiki_fs.purge, project, None)
        return {}

    @ctx.api
    async def sweep(request):
        _, project, hub = ctx.open_project(request)
        return await gated(ctx, hub, project, True, wiki_fs.sweep, project)

    @ctx.api
    async def upload(request):
        # Lock only, outside `hub.edit`: pictures are not read by a sync or the warehouse (design §7.6).
        _, project, hub = ctx.open_project(request)
        data = await request.body()
        made = await ctx.blocking(refused, wiki_assets.store, project, data)
        if read := getattr(ctx, "read_pictures", None):
            read(project, hub)
        return made, 201

    @ctx.api
    async def upload_html(request):
        # As a picture: lock only. A sync and the warehouse do not read it (design wiki html §11).
        _, project, _ = ctx.open_project(request)
        data = await request.body()
        def keep():
            made = wiki_assets.store_doc(project, data)
            with contextlib.suppress(Exception):   # a failure here never fails the upload
                wiki_text.extract_html(project, made["name"])
            return made

        return await ctx.blocking(refused, keep), 201

    @ctx.api
    async def picture(request):
        _, project, _ = ctx.open_project(request)
        name = request.path_params["name"]
        if wiki_assets.DOC.fullmatch(name):
            # Only inside the app's sandboxed frame: in a tab of its own no parent policy would hold it.
            if request.headers.get("sec-fetch-dest", "iframe") != "iframe":
                raise ctx.ApiError(403, "위키 화면 안에서만 볼 수 있습니다.", "frame_only")
            page = await ctx.blocking(lambda: wiki_assets.doc_page(refused(wiki_assets.opened_doc, project, name)))
            return Response(page, 200, {**wiki_assets.DOC_HEADERS, "Content-Type": "text/html; charset=utf-8"})
        data, type = await ctx.blocking(refused, wiki_assets.opened, project, name)
        return Response(data, 200, {**wiki_assets.SERVE_HEADERS, "Content-Type": type})

    @ctx.api
    async def html_file(request):
        _, project, _ = ctx.open_project(request)
        name = request.path_params["name"]
        data = await ctx.blocking(refused, wiki_assets.opened_doc, project, name)
        # no `filename`: the link's `download` then names the file after the note
        return Response(data, 200, {**wiki_assets.DOWNLOAD_HEADERS, "Content-Disposition": "attachment"})

    @ctx.api
    async def picture_uses(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_assets.uses, project, request.path_params["name"],
                                  request.query_params.get("path", ""))

    @ctx.api
    async def picture_retire(request):
        """The original is to be erased; with `others`, the other pages showing it show the new one."""
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        name, by = request.path_params["name"], ctx.string(data, "by", 40)
        path, others = ctx.string(data, "path", 400), ctx.boolean(data, "others", False)

        def work():
            changed = wiki_fs.swap_picture(project, name, by, path) if others else []
            wiki_assets.retire(project, name, by, path)
            return {"changed": changed}

        if others:
            return await gated(ctx, hub, project, True, work)
        return await ctx.blocking(refused, work)

    @ctx.api
    async def picture_keep(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_assets.cancel, project, request.path_params["name"])

    @ctx.api
    async def picture_reap(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_assets.reap, project)

    @ctx.api
    async def search(request):
        _, project, _ = ctx.open_project(request)
        q = request.query_params.get("q")
        if q is None or not q.strip():
            raise ctx.ApiError(400, "q: 검색어를 쓰세요.")
        try:
            limit = int(request.query_params.get("limit", wiki_links.MAX_RESULTS))
        except ValueError:
            raise ctx.ApiError(400, "limit: 정수여야 합니다.") from None
        found = await ctx.blocking(wiki_links.search, project, q, limit)
        return await ctx.blocking(wiki_links.by_meaning, project, q, found)

    @ctx.api
    async def draft_show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(refused, wiki_fs.draft_get, project, request.path_params["rel"])

    @ctx.api
    async def draft_keep(request):
        _, project, hub = ctx.open_project(request)  # no `hub.edit`: it touches neither pages nor warehouse
        data = await ctx.body(request)
        sha, text = ctx.string(data, "sha", 64), data.get("text")
        hub.wiki_saved = time.monotonic()  # someone is writing: no automatic sync just now
        return await ctx.blocking(refused, wiki_fs.draft_put, project, request.path_params["rel"], sha, text,
                                  data.get("hold"))

    @ctx.api
    async def history_show(request):
        """The versions of a page, or with `?id=` one of them. Read only."""
        _, project, _ = ctx.open_project(request)
        rel, wanted = wiki_fs.draft_rel(request.path_params["rel"]), request.query_params.get("id")
        if wanted is None:
            return {"versions": await ctx.blocking(refused, wiki_history.listing, project, rel)}
        return await ctx.blocking(refused, wiki_history.read, project, rel, wanted)

    @ctx.api
    async def history_keep(request):
        """The person's own text, before it is given up for the newer page."""
        _, project, _ = ctx.open_project(request)
        rel, text = wiki_fs.draft_rel(request.path_params["rel"]), (await ctx.body(request)).get("text")

        def keep():
            if not isinstance(text, str):
                raise wiki.WikiError("text: 문자열이어야 합니다.")
            wiki.check_size(text, "보관할 글")
            with wiki.lock(project):
                wiki_fs.locate(project, rel, "page")
                wiki_history.keep_text(project, rel, text)
            return {}

        return await ctx.blocking(refused, keep)

    @ctx.api
    async def compare(request):
        """Two texts of a note (a version or the saved page, and the editor's), compared here. No limit on the lines
        of a note: only what differs is matched; the patch shown is cut for display (`truncated`), the texts never."""
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        texts, names = [], []
        for key in ("a", "b"):
            given = data.get(key)
            if not (isinstance(given, dict) and isinstance(given.get("text"), str)):
                raise ctx.ApiError(400, f"{key}: text 가 필요합니다.")
            texts.append(given["text"].encode("utf-8", "replace").decode("utf-8"))
            name = given.get("name")
            names.append(" ".join(name.split())[:80] if isinstance(name, str) and name.strip() else key)

        def run() -> dict:
            found = diffs.unified_of(*texts, *names, 3, most_lines=None)
            return {"patch": {"text": found["text"], "truncated": found["truncated"], "note": found["note"]},
                    "added": found["added"], "deleted": found["deleted"]}

        try:
            return await ctx.blocking(run)
        except diffs.DiffError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    @ctx.api
    async def draft_drop(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(refused, wiki_fs.draft_delete, project, request.path_params["rel"])
        return {}

    base = ctx.base + "/wiki"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("POST", base + "/tree/note", new_note), ("POST", base + "/tree/folder", new_folder),
        ("POST", base + "/tree/rename", rename), ("POST", base + "/tree/convert", convert), ("POST", base + "/tree/move", move),
        ("POST", base + "/tree/duplicate", duplicate), ("POST", base + "/tree/delete", delete),
        ("POST", base + "/pin", pin), ("GET", base + "/trash", show_trash),
        ("POST", base + "/trash/purge", purge_all), ("POST", base + "/trash/unused", sweep),
        ("POST", base + "/assets", upload), ("GET", base + "/assets/{name}", picture),
        ("POST", base + "/html", upload_html), ("GET", base + "/assets/{name}/file", html_file),
        ("POST", base + "/assets/reap", picture_reap), ("GET", base + "/assets/{name}/uses", picture_uses),
        ("POST", base + "/assets/{name}/retire", picture_retire), ("POST", base + "/assets/{name}/keep", picture_keep),
        ("POST", base + "/trash/{item}/restore", restore),
        ("POST", base + "/trash/{item}/purge", purge_one), ("GET", base + "/search", search),
        ("POST", base + "/diff", compare), ("GET", base + "/drafts/{rel:path}", draft_show), ("PUT", base + "/drafts/{rel:path}", draft_keep),
        ("DELETE", base + "/drafts/{rel:path}", draft_drop),
        ("GET", base + "/history/{rel:path}", history_show), ("POST", base + "/history/{rel:path}", history_keep))]
