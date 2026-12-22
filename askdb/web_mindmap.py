"""Web server: the mind map job and its routes (design mindmap §4, §6.1). `ctx` is built by `web.create_app`.

A job is one `asyncio` task that takes one slot of the server's limit of model runs (`ctx.slots`), like the wiki
AI; unlike it, a project may have up to `MAX_RUNNING` of them, and their states live in this module (`JOBS`),
not in the project's hub. A new map is written as a new draft note when the job ends; what would change a map
a person has (다시 만들기, 이 노드 더 자세히) is kept as a proposal until `apply`. A proposal is gone after a
restart, and nothing was saved. The job takes no edit lock while it runs.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import re
import secrets
import traceback
from pathlib import Path
from urllib.parse import quote

from starlette.routing import Route

from . import (agent, aijobs, apps, appshot, backends, chats, connections, diagram_svg, mindmap, mindmap_ai, mindmap_svg, slides,
               svg, wiki, wiki_ai, wiki_fs, wiki_limits, wiki_longgen)

JOBS: dict[str, dict[str, dict]] = {}   # str(project.root) -> {job id -> state}; module level, like imgjob.JOBS
MAX_RUNNING, KEEP, KEEP_PROPOSALS = 3, 10, 20
WORD = "마인드맵 만들기"
STAGES = {"queued": "차례 기다리는 중", "read": "자료 읽는 중", "map": "AI가 가지를 뽑는 중",
          "merge": "가지를 합치는 중", "save": "저장하는 중"}
STOPPED = "중지했습니다."
KEYS = ("id", "kind", "running", "stage", "progress", "started_at", "title", "from", "target", "node", "error", "code",
        "notices", "fallback", "saved", "proposal", "counts")
BUSY = "마인드맵을 만드는 작업이 이미 {n}개 실행 중입니다. 끝난 뒤에 시키세요."
TESTING = "연결 테스트 중에는 AI에게 시킬 수 없습니다."
GONE = "지도가 있던 노트나 가지를 찾을 수 없습니다."
SPENT = "이 제안은 이미 처리했거나 버렸습니다."
RUNNING = "아직 만드는 중입니다."
NOTHING_NEW = "새로 더할 하위 가지가 없습니다. 이미 있는 가지와 같거나 지운 가지입니다."
NO_PDF = "PDF를 만들 Edge 또는 Chrome을 찾지 못했습니다. SVG로 내보낸 뒤 인쇄하세요."
TYPES = {"svg": "image/svg+xml", "md": "text/markdown", "pdf": "application/pdf",
         "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}


def key_of(root) -> str:
    return str(Path(root).resolve())


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def jobs_of(name: str, root) -> list[dict]:
    """The running jobs of a project as `web_jobs.running()` lists them."""
    from .web_jobs import aware, fingerprint

    out = []
    for state in JOBS.get(key_of(root), {}).values():
        if not state["running"]:
            continue
        part = (state.get("progress") or {}).get("part")
        stage = STAGES.get(state["stage"], WORD) + (f" {part[0]}/{part[1]}" if part else "")
        out.append({"kind": "mindmap", "project": name, "word": WORD, "started_at": aware(state["started_at"]),
                    "stage": stage, "done": part[0] if part else None, "total": part[1] if part else None,
                    "item": str(state.get("title") or "")[:100],
                    "cancel": f"/api/projects/{quote(name, safe='')}/mindmap/jobs/{state['id']}/cancel",
                    "view": "wiki", "key": f"mindmap:{name}:{state['id']}",
                    "fp": fingerprint(state["stage"], state.get("progress")),
                    "end": lambda state=state: outcome(state)})
    return out


def outcome(state: dict) -> dict:
    """How a job ended, for the 작업 panel."""
    from .web_jobs import short

    if state.get("cancelled") or state.get("code") == "stopped":
        return {"result": "cancelled", "text": STOPPED}
    if state.get("error"):
        return {"result": "failed", "text": short(state["error"])}
    if state.get("proposal"):
        return {"result": "done", "text": "마인드맵 제안을 만들었습니다. 지도에서 확인하세요."}
    return {"result": "done", "text": "마인드맵을 만들었습니다. 위키에서 여세요."}


def retarget(root, old: str, new: str) -> None:
    """A renamed or moved note takes the target of its jobs with it."""
    for state in JOBS.get(key_of(root), {}).values():
        target = state.get("target")
        if target and (target["path"] == old or target["path"].startswith(old + "/")):
            target["path"] = new + target["path"][len(old):]


def view(state: dict, tree: bool = False) -> dict:
    out = {name: state.get(name) for name in KEYS}
    out["notices"] = list(state.get("notices") or [])
    out["target"] = {"path": state["target"]["path"], "n": state["target"]["n"]} if state.get("target") else None
    if tree and state.get("proposal"):
        out["tree"] = state.get("tree")
    return out


def title_of(source: dict) -> str:
    return f"{source.get('source', '')}/{source.get('path', '')}".strip("/")


def with_titles(project, tree: dict, store=None) -> dict:
    """A copy of the map whose sources carry `title` and `found` (read-only: never stored)."""
    pages = {p.rel: p for p in wiki.pages(project)}
    talks = {}
    if any(s["kind"] == "chat" for n, _, _ in mindmap.walk(tree) for s in n["sources"]):
        try:
            talks = {n["id"]: n["title"] for n in (store or chats.ChatStore(project)).tree()[1] if n["type"] == "chat"}
        except (chats.ChatError, OSError):
            talks = {}
    out = mindmap.clone(tree)
    for node, _, _ in mindmap.walk(out):
        for source in node["sources"]:
            if source["kind"] == "page":
                page = pages.get(source["path"])
                source["found"] = page is not None
                source["title"] = mindmap_ai.one_line(page.title) if page else source["path"].rsplit("/", 1)[-1].removesuffix(".md")
            elif source["kind"] == "chat":
                source["found"] = source["cid"] in talks
                source["title"] = mindmap_ai.one_line(talks.get(source["cid"], source["cid"]))
            else:
                source["found"] = True
                source["title"] = title_of(source)
    return out


def file_name(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title).strip()[:80] or mindmap.DEFAULT_TITLE


def mirror(hub, state: dict) -> None:
    """The job as the server's list of AI jobs shows it (aijobs, `kind` "mindmap"): the status bar, the job list and the
    sidebar's busy marks of the wiki all read that one list, so a map being built is seen where every AI job is. `mm`
    is this module's own kind (build, rebuild, expand). Only a job still in the list is kept in step: one the person has
    seen (aijobs.forget) does not come back. A new map the job saved shows as a saved AI note; a proposal for a
    map that exists shows as a result to review (opened on the map's note)."""
    shown = hub.ai_jobs.get(state["id"])
    if shown is None:
        return
    result = None
    if not state["running"] and not state.get("error"):
        if state.get("saved") and state["kind"] == "build":
            result = {"mode": "new", "title": state.get("path_title") or state.get("title") or "", "saved": dict(state["saved"]),
                      "text": ""}
        elif state.get("proposal"):
            result = {"mode": "edit", "title": state.get("title") or "", "proposal": True,
                      "target": state.get("target") and dict(state["target"])}
        else:
            result = {"mode": "edit", "title": state.get("title") or ""}
        if state.get("autopilot"):
            from . import autopilot
            autopilot.note_job(result)
    shown.update(running=state["running"], stage=state.get("stage"), progress=state.get("progress"), error=state.get("error"),
                 code=state.get("code"), title=state.get("title") or "", result=result,
                 ended_at=None if state["running"] else (shown.get("ended_at") or now()))


def routes(ctx) -> list:
    def refuse(exc) -> Exception:
        return ctx.ApiError(exc.status, str(exc), exc.code)

    def mapped(function, gone: bool = False):
        """`function` run where the wiki's errors are the routes' own: a stale page is `conflict`, a vanished one
        `not_found` (`gone` for what was a job's target)."""
        def run(*args):
            try:
                return function(*args)
            except wiki.Conflict:
                raise ctx.ApiError(409, mindmap_ai.STALE, "conflict") from None
            except wiki.WikiError as exc:
                if gone and exc.code == "not_found":
                    raise ctx.ApiError(409, GONE, "gone") from None
                raise refuse(exc) from None
            except mindmap.MapError as exc:
                raise ctx.ApiError(400, str(exc), "bad_request") from None
        return run

    async def picked(choice, ai: dict, settings: dict, data: dict):
        """The request's own model and level over the current setting, as a conversation's (web.effective)."""
        model, effort = data.get("model") or None, data.get("effort") or None
        if not (model or effort) or backends.BACKENDS.get(choice.backend) is None:
            return choice, ai
        if choice.backend in apps.ADAPTERS:
            try:
                return backends.app_pick(choice, model, effort), ai
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc), "bad_choice") from None
        cat = await backends.catalog()
        problem = backends.check_choice(model, effort, cat) if cat["supported"] else cat["reason"]
        if problem:
            raise ctx.ApiError(400, problem, "bad_choice")
        chosen = backends.Choice(choice.backend, model or choice.model, choice.source, effort)
        if chosen.model != choice.model:   # its own connection test
            ai = await ctx.blocking(backends.status_of, settings, chosen)
            if not ai["ready"] and ai["reason"] == backends.NO_PROOF:
                ai = {**ai, "reason": f"{chosen.model} 모델은 연결 테스트를 통과하지 않았습니다. "
                                      "이 모델로 연결 테스트를 먼저 실행하세요."}
        return chosen, ai

    def jobs_in(project) -> dict:
        return JOBS.setdefault(key_of(project.root), {})

    def prune(project) -> None:
        """Ended jobs: the last `KEEP` are kept, and the proposals still waiting up to `KEEP_PROPOSALS`."""
        mine = jobs_in(project)
        ended = sorted((s for s in mine.values() if not s["running"]), key=lambda s: s["seq"], reverse=True)
        plain = [s for s in ended if not s["proposal"]]
        waiting = [s for s in ended if s["proposal"]]
        for state in plain[KEEP:] + waiting[KEEP_PROPOSALS:]:
            mine.pop(state["id"], None)

    def find_job(request, project) -> dict:
        state = jobs_in(project).get(request.path_params["jid"])
        if state is None:
            raise ctx.ApiError(404, "작업을 찾을 수 없습니다.", "not_found")
        return state

    def oversize(project, origin: dict) -> None:
        """413 before any reading: the pages asked for are over the safety ceiling together."""
        if origin["type"] not in ("notes", "folder", "wiki"):
            return
        listed = wiki_ai.listed_notes(project)
        if origin["type"] == "notes":
            pages = [listed[p] for p in origin["paths"] if p in listed]
        elif origin["type"] == "folder":
            pages = [p for rel, p in listed.items() if rel.startswith(origin["path"].strip("/") + "/")]
        else:
            pages = list(listed.values())
        if sum(p.size or len(p.raw) for p in pages) > wiki_limits.CEILING:
            raise ctx.ApiError(413, wiki_longgen.SOURCES_TOO_LARGE, "too_large")

    async def work(project, hub, state: dict, choice, asked: dict, store) -> None:
        """The model's part of a job, and what it makes of it (the state at the end)."""
        def stage(name, progress=None):
            state.update(stage=name, progress=progress or None)
            mirror(hub, state)

        kind = state["kind"]
        if state["outline"]:   # 제목만으로 만들기: no model, no slot
            made = await ctx.blocking(mindmap_ai.build_outline, project, asked["from"], asked["title"] or None, store)
        else:
            if ctx.slots.locked():
                state["stage"] = "queued"
            async with ctx.slots:
                with apps.clicked():   # "마인드맵 만들기" is a press of a button
                    if kind == "expand":
                        got = await mindmap_ai.expand(project, choice, asked["tree"], asked["node"], stage, store)
                    else:
                        made = await mindmap_ai.build(project, choice, asked["from"], asked["title"] or None, stage, store)
        if kind == "expand":
            tree, added = mindmap.graft(asked["tree"], asked["node"], got["children"])
            if not added:
                state.update(error=NOTHING_NEW, code="empty")
                return
            state.update(tree=tree, children=got["children"], notices=got["notices"], proposal=True,
                         counts={"kept": 0, "updated": 0, "added": added, "removed": 0})
            return
        state.update(tree=made["tree"], notices=made["notices"], fallback=made["fallback"],
                     title=state["title"] or made["tree"]["title"])
        if kind == "rebuild":
            try:
                _, old, _ = await ctx.blocking(mindmap_ai.read_map, project, asked["target"]["path"], asked["target"]["n"])
                state["counts"] = mindmap.merge(old, made["tree"])[1]
            except wiki.WikiError:
                pass   # the map went away: apply says so
            state["proposal"] = True
            return
        # a new map: written as a new draft note (D6)
        stage("save")
        try:
            saved = await save_build(project, hub, state, state["title"], asked["folder"])
            state.update(saved={"path": saved["path"], "n": 0}, path_title=saved["title"])
        except (wiki.WikiError, ctx.ApiError) as exc:
            state.update(proposal=True, saved=None, error=str(exc), code=getattr(exc, "code", "busy"))

    async def save_build(project, hub, state: dict, title: str, folder: str) -> dict:
        """A new map is saved at once, the way an AI note is (aijobs): the journal record first, then the page under
        the edit lock (web_wiki_tree.gated), then the record goes. A crash between the two loses nothing: the next
        start of the server (aijobs.restore) writes the page and shows it."""
        from . import web_wiki_tree

        marker = "fallback" if state["fallback"] else "ai"
        name = title or state["title"] or state["tree"]["title"]
        record = {"version": 1, "id": state["id"], "title": mindmap_ai.note_title(name), "folder": folder or mindmap_ai.FOLDER,
                  "text": mindmap_ai.body_of(state["tree"], marker), "ask": WORD, "summary": "", "at": aijobs.now_iso(), "path": None}
        journal = await ctx.blocking(aijobs.journal_put, project, record)
        try:
            saved = await web_wiki_tree.gated(ctx, hub, project, True, mapped(mindmap_ai.save_new), project, name, folder,
                                              state["tree"], marker, state["id"])
        except BaseException as exc:
            if not isinstance(exc, asyncio.CancelledError):   # a refused save is the job's proposal; a stop keeps the record
                with contextlib.suppress(OSError):
                    journal.unlink()
            raise
        with contextlib.suppress(OSError):
            journal.unlink()
        return saved

    async def execute(project, hub, state: dict, choice, asked: dict, store) -> None:
        try:
            await work(project, hub, state, choice, asked, store)
        except asyncio.CancelledError:
            state.update(error=STOPPED, code="stopped")
            raise
        except (backends.BackendError, wiki.WikiError) as exc:   # said as they are
            state.update(error=str(exc), code=getattr(exc, "code", "ai"))
        except (Exception, SystemExit) as exc:
            traceback.print_exc()
            state.update(error=agent.describe_error(exc), code="ai")
        finally:
            state.update(running=False, stage="done", progress=None)
            mirror(hub, state)
            prune(project)

    @ctx.api
    async def start(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        outline = data.get("outline")
        if outline is not None and type(outline) is not bool:
            raise ctx.ApiError(400, "outline: true 또는 false 입니다.")
        try:
            asked = await ctx.blocking(mindmap_ai.check, project, data, store)   # a bad request never shows as a job
            if asked["kind"] == "build":
                await ctx.blocking(oversize, project, asked["from"])
        except wiki.WikiError as exc:
            raise refuse(exc) from None
        outline = bool(outline) and asked["kind"] != "expand"
        choice = None
        if not outline:
            settings, choice, ai = await ctx.blocking(connections.current_for, "wiki")   # 용도별 연결
            choice, ai = await picked(choice, ai, settings, data)
        # No await from here to the task: two requests cannot both pass the checks.
        mine = jobs_in(project)
        running = sum(1 for s in mine.values() if s["running"])
        if running >= MAX_RUNNING:
            raise ctx.ApiError(409, BUSY.format(n=running), "busy")
        if not outline:
            if ctx.testing():
                raise ctx.ApiError(409, TESTING, "busy")
            if not ai["ready"]:
                raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if asked["kind"] == "build" and wiki.reserved(project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        counter = max((s["seq"] for s in mine.values()), default=0) + 1
        state = {"id": secrets.token_hex(8), "seq": counter, "kind": asked["kind"], "running": True, "stage": "read",
                 "progress": None, "started_at": now(), "title": asked["title"], "from": asked["from"],
                 "target": asked["target"], "node": asked["node"], "error": None, "code": None, "notices": [],
                 "fallback": False, "saved": None, "proposal": False, "counts": None, "tree": None, "children": None,
                 "task": None, "cancelled": False, "outline": outline, "busy": False,
                 "autopilot": data.get("autopilot") is True}   # 알아서 다하기: the log says what it decided; a change to a map that exists stays a proposal
        mine[state["id"]] = state
        task = state["task"] = asyncio.create_task(execute(project, hub, state, choice, asked, store))
        # In the list of AI jobs too (status bar, busy marks): the same task, stopped by the same cancel.
        hub.ai_jobs[state["id"]] = {
            "id": state["id"], "kind": "mindmap", "mm": state["kind"], "running": True, "stage": state["stage"], "progress": None,
            "started_at": state["started_at"], "ended_at": None, "result": None, "error": None, "code": None,
            "title": state["title"] or "", "target": None, "task": task, "cancelled": False, "mode": "new" if state["kind"] == "build" else "edit",
            "path": state["target"]["path"] if state.get("target") else None, "folder": asked.get("folder") or "",
            "ask": WORD, "autopilot": state["autopilot"]}
        aijobs._trim(hub)

        def finished(done):   # A task cancelled before it first ran never entered its `try`.
            state.update(running=False, **({"error": STOPPED, "code": "stopped"} if done.cancelled() else {}))
            mirror(hub, state)
        task.add_done_callback(finished)
        return {"id": state["id"]}, 202

    @ctx.api
    async def listing(request):
        _, project, _ = ctx.open_project(request)
        found = sorted(jobs_in(project).values(), key=lambda s: s["seq"], reverse=True)
        return {"jobs": [view(s) for s in found]}

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return view(find_job(request, project), tree=True)

    @ctx.api
    async def cancel(request):
        _, project, _ = ctx.open_project(request)
        state = find_job(request, project)
        if not state["running"]:
            return {"cancelled": False}
        if not state["cancelled"]:
            state["cancelled"] = True
            state["task"].cancel()
        await asyncio.wait([state["task"]], timeout=10)
        return {"cancelled": True}

    @ctx.api
    async def discard(request):
        _, project, hub = ctx.open_project(request)
        state = find_job(request, project)
        if state["running"]:
            raise ctx.ApiError(409, RUNNING, "busy")
        state.update(proposal=False, tree=None, children=None)
        aijobs.forget(hub, state["id"])   # the person has dealt with it: it leaves the list of AI jobs too
        return {}

    def counts_of(**given) -> dict:
        return {"kept": 0, "updated": 0, "added": 0, "removed": 0, **given}

    def apply_change(project, state: dict, data: dict) -> dict:
        """Rebuild and expand: the proposal written into the note as it is now (blocking, under the edit lock)."""
        target = state["target"]
        sha = ctx.string(data, "sha", 64)
        try:
            page, old, _ = mindmap_ai.read_map(project, target["path"], target["n"])
        except wiki.WikiError as exc:
            if exc.code == "not_found":
                raise ctx.ApiError(409, GONE, "gone") from None
            raise refuse(exc) from None
        if sha != wiki.sha(page.raw):
            raise ctx.ApiError(409, mindmap_ai.STALE, "conflict")
        if state["kind"] == "rebuild":
            mode = data.get("mode")
            if mode not in ("merge", "replace"):
                raise ctx.ApiError(400, "mode: merge 또는 replace 입니다.")
            new = state["tree"]
            if mode == "merge":
                tree, counts = mindmap.merge(old, new)
            else:
                tree = mindmap.clean({**new, "removed": [], "from": old["from"] or new["from"]})[0]
                counts = counts_of(added=mindmap.count(tree), removed=mindmap.count(old))
        else:
            keep = data.get("keep")
            if keep is not None and not (isinstance(keep, list) and all(isinstance(k, str) for k in keep)):
                raise ctx.ApiError(400, "keep: 가지 번호의 목록입니다.")
            children = state["children"]
            if keep is not None:
                added = mindmap.find(state["tree"], state["node"])
                names = {mindmap.ident(c["label"]) for c in added["children"] if c["id"] in keep}
                children = [c for c in children if mindmap.ident(c["label"]) in names]
            try:
                tree, number = mindmap.graft(old, state["node"], children)
            except LookupError:
                raise ctx.ApiError(409, GONE, "gone") from None
            counts = counts_of(added=number)
        saved = mindmap_ai.save_into(project, page.rel, target["n"], sha, tree, True)
        return {"path": page.rel, "n": target["n"], "sha": saved["sha"], "counts": counts}

    @ctx.api
    async def apply(request):
        from . import web_wiki_tree

        _, project, hub = ctx.open_project(request)
        state = find_job(request, project)
        data = await ctx.body(request)
        if state["running"]:
            raise ctx.ApiError(409, RUNNING, "busy")
        if not state["proposal"] or state["busy"]:
            raise ctx.ApiError(409, SPENT, "gone")
        state["busy"] = True
        try:
            if state["kind"] == "build":
                title = ctx.string(data, "title", 400, optional=True) or state["title"]
                folder = ctx.string(data, "folder", 400, optional=True) or ""
                saved = await save_build(project, hub, state, title, folder)
                done = {"path": saved["path"], "n": 0, "sha": saved["sha"],
                        "counts": counts_of(added=mindmap.count(state["tree"]))}
            else:
                done = await web_wiki_tree.gated(ctx, hub, project, False, mapped(apply_change, True), project, state, data)
        finally:
            state["busy"] = False
        state.update(proposal=False, tree=None, children=None, error=None, code=None,
                     saved={"path": done["path"], "n": done["n"]})
        aijobs.forget(hub, state["id"])
        return done

    def tree_of(project, data: dict, store=None) -> tuple[dict, wiki.Page | None]:
        """The map a request names: a note's n-th (`path`, `n`), the fence text `source`, or a `tree` body."""
        if "path" in data:
            page, tree, _ = mindmap_ai.read_map(project, data.get("path"), data.get("n", 0))
            return tree, page
        if isinstance(data.get("source"), str):
            if len(data["source"]) > mindmap.MAX_SOURCE:
                raise wiki.TooLarge(f"마인드맵 글은 {mindmap.MAX_SOURCE:,}자까지입니다.")
            found = mindmap.parse(data["source"])
            if found is None:
                raise wiki.WikiError(mindmap.TEXT["empty"])
            return found[0], None
        if "tree" in data:
            try:
                return mindmap.clean(data["tree"])[0], None
            except mindmap.MapError as exc:
                raise wiki.WikiError(str(exc)) from None
        raise wiki.WikiError("path, source, tree 중 하나가 필요합니다.")

    def unmarked(project, data: dict, page) -> None:
        """A new note never carries another PC's text: the source page, or the notes the map was made from, may
        not be marked `from_peer`."""
        marked = wiki_ai.peer_pages(project)
        if not marked:
            return
        origin = mindmap.clean_from((data.get("tree") or {}).get("from") if isinstance(data.get("tree"), dict) else None)
        named = ([page.rel] if page is not None else []) + (origin["paths"] if origin and origin["type"] == "notes" else [])
        for rel in named:
            if rel in marked:
                title = next((p.title for p in wiki.pages(project) if p.rel == rel), rel)
                raise ctx.ApiError(422, wiki_ai.FROM_PEER_NOTE.format(title=title), "from_peer")

    @ctx.api
    async def read_note(request):
        _, project, hub, store = ctx.open_store(request)
        path, n = request.query_params.get("path", ""), request.query_params.get("n", "0")
        if not (n.isascii() and n.isdigit() and len(n) <= 4):
            raise ctx.ApiError(404, mindmap_ai.NO_MAP, "not_found")

        def read() -> dict:
            page, tree, notices = mindmap_ai.read_map(project, path, int(n))
            return {"path": page.rel, "n": int(n), "sha": wiki.sha(page.raw), "tree": with_titles(project, tree, store),
                    "notices": notices}

        try:
            return await ctx.blocking(read)
        except wiki.WikiError as exc:
            raise refuse(exc) from None

    @ctx.api
    async def write_note(request):
        from . import web_wiki_tree

        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, number = ctx.string(data, "path", 500), data.get("n")
        sha = ctx.string(data, "sha", 64)
        if type(number) is not int or not 0 <= number <= 1000 or not isinstance(data.get("tree"), dict):
            raise ctx.ApiError(400, "path, n, sha, tree 가 필요합니다.")
        return await web_wiki_tree.gated(ctx, hub, project, False, mapped(mindmap_ai.save_into), project, path, number, sha,
                                         data["tree"], False)

    def make_note(project, title: str, folder: str, tree: dict, marker) -> dict:
        saved = mindmap_ai.save_new(project, title, folder, tree, marker)
        return {"path": saved["path"], "title": saved["title"]}

    @ctx.api
    async def create_note(request):
        from . import web_wiki_tree

        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        title, folder = ctx.string(data, "title", 400), ctx.string(data, "folder", 400, optional=True)
        try:
            tree, source = await ctx.blocking(tree_of, project, data)
            await ctx.blocking(unmarked, project, data, source)
        except wiki.WikiError as exc:
            raise refuse(exc) from None
        return await web_wiki_tree.gated(ctx, hub, project, False, mapped(make_note), project, title, folder, tree, None), 201

    def outline_note(project, data: dict, store) -> dict:
        tree, page = tree_of(project, data, store)
        unmarked(project, data, page)
        node = data.get("node")
        if not (isinstance(node, str) and mindmap.ID.fullmatch(node)) or mindmap.find(tree, node) is None:
            raise ctx.ApiError(404, mindmap_ai.NO_NODE, "not_found")
        branch = mindmap.find(tree, node)
        titled = with_titles(project, tree, store)
        body = mindmap.outline_markdown(titled, node, True)
        folder = (data.get("folder") if isinstance(data.get("folder"), str) and data["folder"] else
                  (page.folder if page is not None else mindmap_ai.FOLDER))
        name = data.get("title") if isinstance(data.get("title"), str) and data["title"].strip() else branch["label"]
        try:
            rel = wiki_fs.new_page(project, folder, name, body)
        except wiki.WikiError as exc:
            if exc.code == "exists":
                raise ctx.ApiError(409, str(exc), "exists", **({"path": exc.path} if getattr(exc, "path", None) else {})) from None
            raise
        return {"path": rel, "title": name}

    @ctx.api
    async def outline(request):
        from . import web_wiki_tree

        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        return await web_wiki_tree.gated(ctx, hub, project, False, mapped(outline_note), project, data, store), 201

    @ctx.api
    async def export(request):
        _, project, _, store = ctx.open_store(request)
        data = await ctx.body(request)
        form, theme, shown = data.get("format"), data.get("theme", "light"), data.get("shown", "all")
        if form not in TYPES or theme not in ("light", "dark"):
            raise ctx.ApiError(400, "format: svg, md, pdf, pptx 중 하나이고 theme 은 light 또는 dark 입니다.")
        if shown != "all" and not (isinstance(shown, list) and len(shown) <= mindmap.MAX_NODES
                                   and all(isinstance(i, str) and mindmap.ID.fullmatch(i) for i in shown)):
            raise ctx.ApiError(400, "shown: all 또는 가지 번호의 목록입니다.")
        try:
            tree, _ = await ctx.blocking(tree_of, project, data, store)
        except wiki.WikiError as exc:
            raise refuse(exc) from None
        name = file_name(tree["title"]) + "." + form
        if form == "svg":
            text = diagram_svg.to_svg(mindmap_svg.scene(tree, shown), theme)[0]
            if not svg.safe(text):
                raise ctx.ApiError(413, "이 마인드맵은 너무 커서 SVG로 만들 수 없습니다.", "too_large")
            return ctx.attachment(text.encode("utf-8"), TYPES[form], name)
        if form == "md":
            titled = with_titles(project, tree, store)
            text = f"# {tree['title']}\n\n" + mindmap.outline_markdown(titled, None, True)
            return ctx.attachment(text.encode("utf-8"), TYPES[form], name)
        if form == "pdf":
            if not await ctx.blocking(appshot.available):
                raise ctx.ApiError(409, NO_PDF, "no_browser")
            try:
                page = await ctx.blocking(mindmap_svg.page_html, tree, tree["title"])
                pdf = await ctx.blocking(appshot.print_pdf, page, tree["title"])
            except appshot.NoBrowser:
                raise ctx.ApiError(409, NO_PDF, "no_browser") from None
            except appshot.RenderError as exc:
                raise ctx.ApiError(502, f"{exc} 브라우저의 인쇄 창에서 'PDF로 저장'을 고를 수 있습니다.", "render_failed") from None
            return ctx.attachment(pdf, TYPES[form], name)

        def deck() -> bytes:
            return slides.to_pptx({"title": tree["title"], "slides": mindmap_svg.slides_of(tree)}, request.path_params["id"])

        return ctx.attachment(await ctx.blocking(deck), TYPES[form], name)

    async def stopping() -> None:
        tasks = [s["task"] for jobs in JOBS.values() for s in jobs.values() if s["running"] and s.get("task")]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    def activity() -> list[dict]:
        names = {key_of(ctx.workspace / name): name for name in ctx.project_names()}
        return [{"kind": "mindmap", "project": names.get(root, Path(root).name), "text": f"마인드맵 만드는 중: {names.get(root, Path(root).name)}"}
                for root, jobs in JOBS.items() if any(s["running"] for s in jobs.values())]

    ctx.activity_hooks.append(activity)
    ctx.shutdown_hooks.append(stopping)
    base = ctx.base + "/mindmap"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("POST", base + "/jobs", start), ("GET", base + "/jobs", listing),
        ("GET", base + "/jobs/{jid}", show), ("POST", base + "/jobs/{jid}/cancel", cancel),
        ("POST", base + "/jobs/{jid}/apply", apply), ("POST", base + "/jobs/{jid}/discard", discard),
        ("GET", base + "/note", read_note), ("PUT", base + "/note", write_note), ("POST", base + "/note", create_note),
        ("POST", base + "/outline", outline), ("POST", base + "/export", export))]
