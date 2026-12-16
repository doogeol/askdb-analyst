"""Web server: making what a chat answer proposed for the wiki (design chat wiki §1.5). `ctx` is built by
`web.create_app`. What is written comes from the stored conversation; the request only says which
notes, and the title and folder the person typed over the proposed ones."""
from __future__ import annotations

from starlette.routing import Route

from . import agent, wiki, wiki_apps, wiki_chat, web_wiki_tree

BUILDING = "위키를 만드는 중입니다. 끝난 뒤 다시 누르세요."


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

    def make(project, store, cid, eid, wanted) -> tuple[list, list]:
        """Each item succeeds or fails alone."""
        done, failed = [], []
        for item, note in wanted:
            try:
                result = wiki_chat.make(project, store, cid, eid, note, item.get("title"), item.get("folder"))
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
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        notes = {note.get("n"): note for note in entry.get("wiki_notes") or []}
        if any(item["n"] not in notes for item in items):
            raise ctx.ApiError(404, "제안을 찾을 수 없습니다.", "not_found")
        if await ctx.blocking(wiki.reserved, project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        if hub.wiki.get("running"):
            raise ctx.ApiError(409, BUILDING, "busy")
        done, failed = await web_wiki_tree.gated(
            ctx, hub, project, True, make, project, store, cid, eid, [(item, notes[item["n"]]) for item in items])
        return {"made": done, "failed": failed}

    @ctx.api
    async def send(request):
        """위키에 보내기: the whole answer as a new note (wiki_apps.answer_body), made from the stored entry."""
        _, project, hub, store = ctx.open_store(request)
        cid, eid = ctx.path_id(request), request.path_params["eid"]
        ctx.chat_node(store, cid)
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if entry is None:
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        if await ctx.blocking(wiki.reserved, project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        return await web_wiki_tree.gated(ctx, hub, project, True, wiki_apps.send_answer, project, store, cid, entry)

    path = ctx.base + "/chats/{cid}/entries/{eid}"
    return [Route(path + "/wiki-notes", create, methods=["POST"]), Route(path + "/wiki-note", send, methods=["POST"])]
