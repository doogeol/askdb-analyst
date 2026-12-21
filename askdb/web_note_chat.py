"""Web server: 노트 대화, conversations about wiki notes (design-note-chat §5.2). `ctx` is built by `web.create_app`.

A note conversation is an ordinary conversation (`chats.ChatStore` node, the usual `POST …/chats/{cid}/ask`); these
routes make one for a note, keep its scope (the notes and folders it may use), count what a scope covers and show
what a question would send. The block of a question itself is built in `note_chat`, once, for the preview and the
real send alike.
"""
from __future__ import annotations

import threading

from starlette.routing import Route

from . import chats, longnote, note_chat, wiki, wiki_fs

LIMITS = {"note": note_chat.NOTE_CHARS, "other": note_chat.OTHER_CHARS, "whole": note_chat.MAX_WHOLE,
          "found": note_chat.FOUND, "selection": note_chat.SELECTION_CHARS, "per_note": note_chat.MAX_PER_NOTE,
          "scope_notes": note_chat.MAX_SCOPE_NOTES, "scope_folders": note_chat.MAX_SCOPE_FOLDERS}
TOO_MANY = f"노트 하나에 대화는 {note_chat.MAX_PER_NOTE}개까지입니다. 오래된 대화를 지우세요."
_OPEN = threading.Lock()


def routes(ctx) -> list:
    def store_of(project):
        """The project's store: the hub's, or (before any chat request of this server run) one the hub then keeps."""
        hub = ctx.hubs.get(wiki.nfc(project.root.name))
        if hub is None:
            return chats.ChatStore(project)
        if hub.store is None:
            with _OPEN:
                if hub.store is None:
                    hub.store = chats.ChatStore(project)
        return hub.store

    def busy_of(project) -> set:
        hub = ctx.hubs.get(wiki.nfc(project.root.name))
        return set(hub.asks) if hub is not None else set()

    note_chat.bind(store_of, busy_of)
    for hooks, hook in ((ctx.extra_hooks, note_chat.extra_hook), (ctx.plain_hooks, note_chat.extra_hook),
                        (ctx.answer_hooks, note_chat.answer_hook)):
        if hook not in hooks:
            hooks.append(hook)

    def refused(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except note_chat.NoteChatError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None

    def scope_of(node: dict) -> dict:
        """The scope a conversation uses: its stored one, else its note alone."""
        stored = node.get("note_scope")
        if stored is not None:
            try:
                return note_chat.check_scope(stored)
            except ValueError:
                pass
        anchor = (node.get("note") or {}).get("path")
        return note_chat.preset("note", anchor) if anchor else note_chat.preset("wiki", None)

    def anchor_of(node: dict) -> str | None:
        note = node.get("note")
        return note["path"] if isinstance(note, dict) and not note.get("gone") else None

    def page_title(project, rel: str) -> str:
        """The title of a note that exists (404 `not_found` otherwise)."""
        try:
            with wiki.lock(project):
                return wiki.read_page(wiki.nfc(rel), wiki_fs.locate(project, rel, "page")).title
        except (wiki.WikiError, OSError):
            raise ctx.ApiError(404, note_chat.NOT_FOUND, "not_found") from None

    def path_of(value, required: bool = False) -> str | None:
        if value is None and not required:
            return None
        if not (isinstance(value, str) and 1 <= len(value) <= 400):
            raise ctx.ApiError(400, "path: 노트 경로(400자까지)여야 합니다.")
        return wiki.nfc(value)

    def listed(project, store, path: str | None, busy: set) -> dict:
        lst = note_chat._Wiki(project)
        if path is not None:
            title = page_title(project, path)
            for node in store.by_note(path):  # an automatic title follows the note's own
                note = node["note"]
                if note.get("title") not in (None, title) and node["title"] == note_chat.auto_title(note["title"]):
                    store.update(node["id"], title=note_chat.auto_title(title), note={**note, "title": title})
            nodes = store.by_note(path)
        else:
            nodes = [n for n in store.tree()[1] if n["type"] == "chat" and n.get("note_scope") and not n.get("note")]
        out = []
        for node in nodes[:100]:
            scope = scope_of(node)
            out.append({"id": node["id"], "title": node["title"], "count": node["count"], "updated_at": node["updated_at"],
                        "last": node.get("last"), "running": node["id"] in busy,
                        "scope": note_chat.summary(project, scope, anchor_of(node), _lst=lst)})
        return {"chats": out, "limits": LIMITS}

    @ctx.api
    async def show(request):
        _, project, hub, store = ctx.open_store(request)
        path = path_of(request.query_params.get("path"))
        return await ctx.blocking(refused, listed, project, store, path, set(hub.asks))

    def made(project, store, data: dict) -> dict:
        path = path_of(data.get("path"))
        given = data.get("scope")
        scope = None
        if given is not None:
            try:
                scope = note_chat.check_scope(given)
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        if path is None:
            title, note = "위키 대화", None
            scope = scope or note_chat.preset("wiki", None)
        else:
            page = page_title(project, path)
            if len(store.by_note(path)) >= note_chat.MAX_PER_NOTE:
                raise ctx.ApiError(409, TOO_MANY, "limit")
            title, note = note_chat.auto_title(page), {"path": path, "title": page}
        node = store.create("chat", None, title, mode="plain", note=note, note_scope=scope)
        shown = scope_of(node)
        return {"node": node, "rev": store.rev, "scope": note_chat.summary(project, shown, anchor_of(node))}

    @ctx.api
    async def create(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        return await ctx.blocking(refused, made, project, store, data), 201

    def kept(project, store, hub, cid: str, data: dict) -> dict:
        node = ctx.chat_node(store, cid)
        if node.get("mode") != "plain":
            raise ctx.ApiError(409, "범위는 일반 대화에서만 정합니다.", "not_plain")
        if cid in hub.asks:
            raise ctx.ApiError(409, "이 대화는 답변 중입니다.", "busy")
        anchor = anchor_of(node)
        if "preset" in data and "scope" not in data:
            try:
                scope = note_chat.preset(data["preset"], anchor)
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        else:
            try:
                scope = note_chat.check_scope(data.get("scope"))
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        node = store.update(cid, note_scope=scope)
        return {"node": node, "rev": store.rev, "scope": note_chat.summary(project, scope, anchor)}

    @ctx.api
    async def put_scope(request):
        _, project, hub, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        data = await ctx.body(request)
        return await ctx.blocking(refused, kept, project, store, hub, cid, data)

    def counted(project, data: dict) -> dict:
        try:
            scope = note_chat.check_scope(data.get("scope"))
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        path = path_of(data.get("path"))
        if path is not None:
            page_title(project, path)
        return note_chat.summary(project, scope, path)

    @ctx.api
    async def count(request):
        _, project, _, _ = ctx.open_store(request)
        return await ctx.blocking(refused, counted, project, await ctx.body(request))

    def previewed(project, store, data: dict) -> dict:
        cid, question = data.get("cid"), data.get("question", "")
        if not isinstance(question, str) or len(question) > 1_000_000:
            raise ctx.ApiError(400, "question: 문자열이어야 합니다.")
        given = data.get("scope")
        if given is not None:
            try:
                given = note_chat.check_scope(given)
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        note = data.get("note")
        if cid is not None:
            if not (isinstance(cid, str) and chats.ID.fullmatch(cid)):
                raise ctx.ApiError(404, "대화를 찾을 수 없습니다.", "not_found")
            node = ctx.chat_node(store, cid)
        else:  # a conversation that does not exist yet: the open note is its note
            shaped = note_chat.check(note) if note is not None else {"path": None}
            node = {"note": {"path": shaped["path"]}} if shaped["path"] else {}
            if given is None and shaped["path"]:
                given = note_chat.preset("note", shaped["path"])
            elif given is None:
                raise ctx.ApiError(400, "scope: 범위를 정하세요.")
        built = note_chat.for_ask(project, node, note, question, scope=given)
        if built is None:
            return {"path": None, "title": "", "unsaved": False, "scope": None, "lookup": None, "summary": None,
                    "sources": [], "refs": [], "notices": [], "selection": None, "block": "", "chars": 0}
        return {"path": built.path, "title": built.title, "unsaved": built.unsaved, "scope": built.scope,
                "lookup": built.lookup, "summary": built.summary, "sources": built.sources, "refs": built.refs,
                "notices": built.notices, "selection": built.selection, "block": built.block,
                "chars": len(built.block),
                **({"long_note": built.work.estimate()} if built.work else {}), **({"gone": True} if built.gone else {})}

    @ctx.api
    async def preview(request):
        _, project, _, store = ctx.open_store(request)
        return await ctx.blocking(refused, previewed, project, store, await ctx.body(request))

    def proposal_for(project, store, cid, data):
        node = ctx.chat_node(store, cid)
        entry = next((e for e in store.entries(cid) if e.get("id") == data.get("id")), None)
        path = anchor_of(node)
        if not path or not entry or entry.get("error") or (entry.get("note") or {}).get("path") != path:
            raise ctx.ApiError(404, "이 노트의 교정 초안을 찾을 수 없습니다.")
        source = data.get("base")
        if not isinstance(source, str) or data.get("path") != path:
            raise ctx.ApiError(409, longnote.STALE)
        page_title(project, path)
        return {"text": longnote.proposal(project, cid, entry, source)}

    @ctx.api
    async def proposal(request):
        _, project, _, store = ctx.open_store(request)
        return await ctx.blocking(refused, proposal_for, project, store, ctx.path_id(request), await ctx.body(request))

    base = ctx.base + "/note-chats"
    return [Route(base, show, methods=["GET"]), Route(base, create, methods=["POST"]),
            Route(base + "/scope/summary", count, methods=["POST"]),
            Route(base + "/preview", preview, methods=["POST"]),
            Route(base + "/{cid}/proposal", proposal, methods=["POST"]),
            Route(base + "/{cid}/scope", put_scope, methods=["PUT"])]
