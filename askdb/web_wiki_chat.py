"""Web server: making what a chat answer proposed for the wiki (design chat wiki §1.5). `ctx` is built by
`web.create_app`. What is written comes from the stored conversation; the request only says which
notes, and the title and folder the person typed over the proposed ones."""
from __future__ import annotations

import asyncio
import contextlib
import time
import traceback

from starlette.routing import Route

from . import agent, chats, model, wiki, wiki_chat, wiki_send, web_wiki_tree


def routes(ctx) -> list:
    def asked(data: dict) -> list[dict]:
        items = data.get("items")
        sound = isinstance(items, list) and 1 <= len(items) <= agent.MAX_WIKI_NOTES and all(
            isinstance(item, dict) and type(item.get("n")) is int
            and all(item.get(key) is None or isinstance(item[key], str) and len(item[key]) <= 400
                    for key in ("title", "folder"))
            for item in items)
        if not sound or len({item["n"] for item in items}) != len(items):
            raise ctx.ApiError(400, f"items: 만들 제안을 1~{agent.MAX_WIKI_NOTES}개 고르세요.")
        return items

    def make(project, store, cid, eid, wanted, peers) -> tuple[list, list]:
        """Each item succeeds or fails alone."""
        done, failed = [], []
        for item, note in wanted:
            try:
                result = wiki_chat.make(project, store, cid, eid, note, item.get("title"), item.get("folder"), peers)
            except wiki.WikiError as exc:
                failed.append({"n": note["n"], "code": getattr(exc, "code", "failed"), "error": str(exc),
                               **({"path": exc.path} if getattr(exc, "path", None) else {})})
            except OSError as exc:
                failed.append({"n": note["n"], "code": "failed", "error": f"만들지 못했습니다 ({exc.strerror})."})
            else:
                done.append({"n": note["n"], **{key: result[key] for key in ("path", "title", "folder")}})
        return done, failed

    @ctx.api
    async def create(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        items = asked(data)
        cid, eid = ctx.path_id(request), request.path_params["eid"]
        ctx.chat_node(store, cid)
        entries = await ctx.blocking(store.entries, cid)
        entry = next((e for e in entries if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        notes = {note.get("n"): note for note in entry.get("wiki_notes") or []}
        if any(item["n"] not in notes for item in items):
            raise ctx.ApiError(404, "제안을 찾을 수 없습니다.", "not_found")
        if await ctx.blocking(wiki.reserved, project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        # wiki_chat.make creates notes exclusively in personal folders under wiki.lock.
        done, failed = await web_wiki_tree.gated(
            ctx, hub, project, False, make, project, store, cid, eid, [(item, notes[item["n"]]) for item in items],
            wiki_chat.from_peer(entries, eid, project))
        return {"made": done, "failed": failed}

    @ctx.api
    async def send(request):
        """위키에 보내기: the whole answer (or deep research report) as a confirmed note, made now (wiki_send)."""
        name, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        cid, eid = ctx.path_id(request), request.path_params["eid"]
        ctx.chat_node(store, cid)
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        report = sources = None
        if entry.get("research"):
            report, sources = await ctx.blocking(research_parts, project, entry["research"])
        return await send_now(ctx, name, project, hub, store, cid, entry, data, report=report, sources=sources)

    @ctx.api
    async def show_settings(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(wiki_send.settings, project)

    @ctx.api
    async def put_settings(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        return await ctx.blocking(web_wiki_tree.refusing(ctx), wiki_send.save_settings, project, data)

    path = ctx.base + "/chats/{cid}/entries/{eid}"
    return [Route(path + "/wiki-notes", create, methods=["POST"]), Route(path + "/wiki-note", send, methods=["POST"]),
            Route(ctx.base + "/wiki/send-settings", show_settings, methods=["GET"]),
            Route(ctx.base + "/wiki/send-settings", put_settings, methods=["PUT"])]


def research_parts(project, rid: str) -> tuple[str | None, list[dict]]:
    """(the report, the ledger) of a deep research; (None, []) when it is gone (the entry's text is the report)."""
    from . import research
    try:
        made = research.Store(project, rid)
        return made.report(), made.ledger().listed()
    except research.ResearchError:
        return None, []


async def send_now(ctx, name: str, project, hub, store, cid: str, entry: dict, data: dict, *, report=None,
                   sources=None, remember=None) -> dict:
    """The note made now under the person's lock (one quick write: no model, no wait for a build or another job), the
    entry told which note it is, the folder remembered, the warehouse brought up to date after the reply.
    `remember(result)`: where the note is kept when there is no chat entry (a report not posted)."""
    if ctx.boolean(data, "lookup_only", False):
        # An open request must never create a replacement after a move or deletion.
        async with hub.edit:
            return {"found": await ctx.blocking(wiki_send.existing, project, cid, entry)}
    folder = data.get("folder")
    if folder is not None and not (isinstance(folder, str) and len(folder) <= 400):
        raise ctx.ApiError(400, "folder: 폴더 이름을 적으세요.")
    if "writing_style" in data:
        from . import writing_styles
        try:
            chosen = writing_styles.selected(project, data["writing_style"])
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        entry = {**entry, "writing_style": chosen,
                 "report_layout": {"enabled": chosen["numbered"]} if entry.get("research") or chosen["numbered"] else None}
    again = data.get("again") is True
    refused = web_wiki_tree.refusing(ctx)
    async with hub.edit:
        result = await ctx.blocking(lambda: refused(
            lambda: wiki_send.save(project, store, cid, entry, folder=folder, again=again, report=report,
                                   sources=sources, project_id=name)))
    if result["already"]:
        return result
    if model := entry.get("writing_style"):
        from . import writing_styles
        try:
            async with hub.edit:
                await ctx.blocking(writing_styles.remember, project, "page", model, None, result["path"])
        except (ValueError, OSError):
            result["style_notice"] = "노트는 저장했지만 양식 설정을 저장하지 못했습니다."
    hub.wiki_saved = time.monotonic()
    kept = wiki_send.remembered(result)
    try:   # no await between reading the chat and writing it
        if remember is not None:
            remember(kept)
        else:
            store.update_entry(cid, entry["id"], {"wiki_sent": kept})
    except (chats.ChatError, OSError):   # the note is made; a second press finds it by its front matter
        traceback.print_exc()
    if isinstance(folder, str) and folder.strip():
        with contextlib.suppress(Exception):
            await ctx.blocking(wiki_send.save_settings, project, {"folders": {result["kind"]: folder}})
    queue_index(ctx, hub, project)
    return result


def queue_index(ctx, hub, project) -> None:
    """The warehouse (search, answers, backlinks) is brought up to date in the background: the reply does not wait."""
    async def run():
        with contextlib.suppress(model.Busy, Exception):
            async with hub.edit:
                await ctx.blocking(wiki.index, project)
    tasks = getattr(hub, "send_tasks", None)
    if tasks is None:
        tasks = hub.send_tasks = set()
    task = asyncio.create_task(run())
    tasks.add(task)
    task.add_done_callback(tasks.discard)
