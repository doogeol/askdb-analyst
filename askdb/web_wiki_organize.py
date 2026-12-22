"""Web server: several notes at once (move, delete) and the model's proposal of folders for notes. `ctx` is built by
`web.create_app`.

Each note is moved or deleted by the wiki's own `wiki_fs.move` / `wiki_fs.delete` (the sha the person saw, the links
that follow a move, drafts, pins, the trash): a list of them is those calls one after another under one gate, and
what could not be done is reported by name. The proposal reads TITLES AND PATHS of at most `MAX_NOTES` notes, never
a body, and writes nothing; applying it is a separate request the person presses."""
from __future__ import annotations

import asyncio
import json
import secrets
import traceback

from starlette.routing import Route

from . import agent, aijobs, apps, backends, connections, koguard, web_wiki_ai, wiki, wiki_ai, wiki_build, wiki_fs, wiki_longgen
from .web_chats_tree import MAX_NAME, RULES, parse_json
from .web_wiki_tree import forget_removed, gated, tree_target

MAX_NOTES = 200
MAX_ITEMS = 200
MAX_DELETE = 500  # a delete goes to the trash, so it can be taken back
MAX_GROUPS = 30


def digest(project) -> list[dict]:
    """Notes of the person's own folders (not the built ones, not the index): path, title, folder."""
    found = []
    for page in wiki.pages(project):
        if page.kind != "note" or page.rel == "index.md" or wiki_fs.system(page.rel.split("/")[0]):
            continue
        found.append({"id": page.rel, "title": page.title, "parent": page.folder or None, "mtime": page.mtime,
                      "sha": wiki.sha(page.raw)})
    found.sort(key=lambda n: (-n["mtime"], n["id"]))
    return found[:MAX_NOTES]


def prompt_of(project) -> tuple[str, list[dict], list[str]]:
    notes = digest(project)
    folders = [f["path"] for f in wiki_fs.tree(project) if not f["system"]]
    fence = secrets.token_hex(6)
    clean = wiki_ai.one_line
    text = RULES.format(groups=MAX_GROUPS, name=MAX_NAME).replace("대화", "노트").replace("id", "경로")
    text += f"[기존 폴더] <<<{fence}\n" + ("\n".join(clean(f) for f in folders) or "(없음)") + f"\n{fence}>>>\n"
    text += f"[노트] <<<{fence}\n" + "\n".join(
        f"{clean(n['id'])} | 폴더: {clean(n['parent'] or '맨 위')} | 제목: {clean(n['title'])}" for n in notes) + f"\n{fence}>>>\n"
    return text + wiki_build.TOOL_LINE, notes, folders


def read_reply(reply: str, notes: list[dict], folders: list[str]) -> dict:
    data = parse_json(reply)
    if not (isinstance(data, dict) and isinstance(data.get("folders"), list)):
        raise wiki_fs.error(422, "unreadable", "모델의 답을 폴더 제안으로 읽지 못했습니다. 다시 시도하세요.")
    sent = {n["id"]: n for n in notes}
    tops = {f.casefold(): f for f in folders if "/" not in f}
    used: set[str] = set()
    groups, dropped = [], 0
    for item in data["folders"][:MAX_GROUPS]:
        pages = item.get("pages", item.get("chats")) if isinstance(item, dict) else None
        if not isinstance(pages, list):
            continue
        existing = item.get("existing") if item.get("existing") in folders else None
        try:
            name = wiki_fs.folder_name(item.get("name") or existing or "")
        except wiki.WikiError:
            continue
        name = name[:MAX_NAME].rstrip()
        if existing is None:
            existing = tops.get(name.casefold())
        picked = []
        for path in pages:
            if not (isinstance(path, str) and path in sent) or path in used:
                dropped += 1
                continue
            used.add(path)
            if existing is None or sent[path]["parent"] != existing:
                picked.append({"id": path, "title": sent[path]["title"], "first": sent[path]["parent"] or "",
                               "sha": sent[path]["sha"]})
        if picked:
            groups.append({"name": existing or name, "existing": existing, "chats": picked})
    return {"folders": groups, "total": len(notes), "dropped": dropped, "moves": sum(len(g["chats"]) for g in groups)}


def routes(ctx) -> list:
    def items_of(data: dict, limit: int = MAX_ITEMS) -> list[dict]:
        items = data.get("items")
        if not (isinstance(items, list) and 1 <= len(items) <= limit and all(
                isinstance(i, dict) and isinstance(i.get("path"), str) and i.get("type") in ("page", "folder")
                for i in items)):
            raise ctx.ApiError(400, f"items: 경로와 종류가 있는 항목 1~{limit}개여야 합니다.")
        paths = [wiki.nfc(i["path"]) for i in items]
        # What sits in a chosen folder goes with it.
        return [i for i, p in zip(items, paths) if not any(
            q != p and p.startswith(q + "/") and j["type"] == "folder" for q, j in zip(paths, items))]

    def failure(item: dict, exc) -> dict:
        return {"path": item["path"], "error": str(exc), "code": getattr(exc, "code", "failed")}

    @ctx.api
    async def move_many(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        items, to = items_of(data), ctx.string(data, "to", 400, optional=True)
        links = ctx.boolean(data, "links", True)

        def run():
            moved, failed = [], []
            for item in items:
                try:
                    with tree_target(hub, project, item["path"], item["type"], to):
                        done = wiki_fs.move(project, item["path"], item["type"], to,
                                            item.get("sha") if item["type"] == "page" else None, links, False)
                    moved.append({"from": item["path"], "path": done["path"], "type": item["type"],
                                  "failed": done.get("failed", [])})
                except (wiki.WikiError, OSError) as exc:
                    failed.append(failure(item, exc))
            return moved, failed

        moved, failed = await gated(ctx, hub, project, False, run)
        for item in moved:
            web_wiki_ai.retarget(hub, wiki.nfc(item["from"]), item["path"])
        return {"moved": moved, "failed": failed}

    @ctx.api
    async def delete_many(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        items = items_of(data, MAX_DELETE)
        empty_only = ctx.boolean(data, "empty_only", False)

        def run():
            ids, failed, removed = [], [], []
            for item in items:
                try:
                    with tree_target(hub, project, item["path"], item["type"]):
                        if empty_only and (item["type"] != "folder" or
                                           any(wiki_fs.locate(project, item["path"], "folder").iterdir())):
                            raise wiki_fs.error(409, "not_empty", "폴더에 다른 자료가 있어 그대로 두었습니다.")
                        ids.append(wiki_fs.delete(project, item["path"], item["type"],
                                                  item.get("sha") if item["type"] == "page" else None,
                                                  defer_index=True))
                    removed.append(item["path"])
                except (wiki.WikiError, OSError) as exc:
                    failed.append(failure(item, exc))
            if removed:
                wiki_fs.refresh_index(project)
            return ids, failed, removed

        ids, failed, removed = await gated(ctx, hub, project, False, run)
        forget_removed(hub, removed)
        return {"ids": ids, "removed": removed, "failed": failed}

    @ctx.api
    async def propose(request):
        """The model's folders for the notes. With {"background": true} it is a job of `aijobs` (the dialog closes at
        once; the proposal waits for its review); one organising of the wiki at a time."""
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        settings, choice, ai = await ctx.blocking(connections.current_for, "wiki")  # 용도별 연결
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        text, notes, folders = await ctx.blocking(prompt_of, project)  # the snapshot: only these notes are proposed
        if not notes:
            raise ctx.ApiError(409, "정리할 노트가 없습니다.", "empty")

        async def work(say=lambda *a, **k: None):
            try:
                if ctx.slots.locked():
                    say("queued")
                async with ctx.slots:
                    say("model")
                    with apps.clicked():  # "AI로 정리하기" is a press of a button
                        async def call(prompt: str) -> str:
                            with wiki_build.empty_project() as root:
                                return await backends.complete(choice, prompt, root, max_tokens=agent.MAX_OUTPUT, loose=True)

                        # a long answer that reached the output window is continued and stitched, never used in part
                        reply, _ = await wiki_longgen.generate(call, text, check=False)
                        reply = koguard.guard_text(reply, evidence=(text,))[0]  # 언어 점검: folder names
            except backends.Cut:
                raise ctx.ApiError(422, "모델의 답이 중간에 끊겼습니다. 다시 시도하세요.", "cut") from None
            except backends.BackendError as exc:
                raise ctx.ApiError(502, str(exc), "ai") from None
            except wiki.WikiError:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                traceback.print_exc()
                raise ctx.ApiError(502, agent.describe_error(exc), "ai") from None
            try:
                return await ctx.blocking(read_reply, reply, notes, folders)
            except wiki.WikiError as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None

        if data.get("background") is True:
            there = aijobs.same_target(hub, "organize:wiki")
            if there is not None and there["running"]:
                raise ctx.ApiError(409, "이미 AI가 위키 정리를 제안하는 중입니다. 끝나거나 중지한 뒤에 시키세요.", "busy",
                                   job=there["id"])
            if there is not None:
                aijobs.forget(hub, there["id"])  # a new proposal replaces the one that waited
            state = aijobs.start(ctx, hub, "organize", work, title="위키 노트 정리", target="organize:wiki")
            return {"id": state["id"]}, 202
        return await work()

    @ctx.api
    async def apply(request):
        """The proposal the person ticked. Each note is checked again just before it moves: one that was changed,
        moved, opened or given unsaved text since the proposal was made is skipped and reported, never forced; a new
        folder whose name is taken meanwhile is not made twice (its notes are skipped)."""
        _, project, hub = ctx.open_project(request)
        plan = (await ctx.body(request)).get("folders")

        def entry(value):  # a path (an older window), or {id, sha, first} of the proposal
            return value if isinstance(value, str) or (isinstance(value, dict) and isinstance(value.get("id"), str)
                                                       and all(isinstance(value.get(k), (str, type(None)))
                                                               for k in ("sha", "first"))) else None

        if not (isinstance(plan, list) and 1 <= len(plan) <= MAX_GROUPS and all(
                isinstance(g, dict) and isinstance(g.get("existing"), (str, type(None)))
                and isinstance(g.get("chats"), list) and len(g["chats"]) <= MAX_ITEMS
                and all(entry(p) is not None for p in g["chats"]) for g in plan)):
            raise ctx.ApiError(400, "제안의 형식이 잘못되었습니다.")
        open_items, open_folders = aijobs.held(hub, "wiki")

        def run():
            created, moved, failed = [], [], []

            def skip(path, why):
                failed.append({"path": path, "error": why, "code": "skipped"})

            for group in plan:
                target = group.get("existing")
                items = [p if isinstance(p, dict) else {"id": p} for p in group["chats"]]
                if target is None:
                    try:
                        name = wiki_fs.folder_name(group.get("name") or "")
                        if name.casefold() in wiki_fs.names_in(project.wiki):
                            for item in items:
                                skip(item["id"], f"‘{name}’ 폴더가 그 사이에 생겨 만들지 않았습니다")
                            continue
                        target = wiki_fs.new_folder(project, None, name)
                    except (wiki.WikiError, OSError) as exc:  # this group only: what moved before stays reported
                        failed += [failure({"path": item["id"]}, exc) for item in items]
                        continue
                    created.append(target)
                for item in items:
                    path = wiki.nfc(item["id"])
                    if path in open_items:
                        skip(path, "열려 있는 노트라 옮기지 않았습니다")
                        continue
                    if wiki_fs.draft_info(project, path) is not None:
                        skip(path, "저장하지 않은 글이 있어 옮기지 않았습니다")
                        continue
                    if "first" in item and item["first"] is not None and wiki_fs.parts(path)[0] != item["first"]:
                        skip(path, "그 사이에 옮겨져 건너뛰었습니다")
                        continue
                    try:
                        with tree_target(hub, project, path, "page", target):
                            done = wiki_fs.move(project, path, "page", target, item.get("sha"), True, False)
                        moved.append({"from": path, "path": done["path"], "folder": wiki_fs.parts(path)[0]})
                    except (wiki.WikiError, OSError) as exc:
                        if getattr(exc, "code", None) == "stale":
                            skip(path, "그 사이에 고쳐져 건너뛰었습니다")
                        else:
                            failed.append(failure({"path": path}, exc))
            return created, moved, failed

        created, moved, failed = await gated(ctx, hub, project, False, run)
        for item in moved:
            web_wiki_ai.retarget(hub, item["from"], item["path"])
        return {"created": created, "moved": moved, "failed": failed}

    base = ctx.base + "/wiki"
    return [Route(path, handler, methods=["POST"]) for path, handler in (
        (base + "/tree/move-many", move_many), (base + "/tree/delete-many", delete_many),
        (base + "/organize", propose), (base + "/organize/apply", apply))]
