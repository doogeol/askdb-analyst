"""Web server: wiki routes (design wiki §7.2, design v07 §11-§12). `ctx` is built by `web.create_app`.

A build does not set `hub.busy`: questions stay available, and the build waits at its gate while
one is being answered. The chosen scope is saved in `local/wiki.json`, not in `project.yaml`. Page
paths from the browser are only compared with the listing of a wiki folder.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import os
import time
import traceback
from functools import partial

import duckdb
from anyio import to_thread
from starlette.routing import Route

from . import (agent, aijobs, backends, connections, model, read_snapshot, wiki, wiki_assets, wiki_build, wiki_due, wiki_fs,
               wiki_guide, wiki_history, wiki_limits, wiki_links, wiki_notes, wiki_ocr, wiki_text)
from . import worksync
from .ingest import redact

MINUTES_RANGE, MOST_CALLS, MOST_SOURCES = (5, 600), 1_000_000, 500  # what `start` accepts
MOST_BATCHES = 1000
CLEANING: set = set()  # projects whose cache is being cleaned: no build starts meanwhile
GATE_POLL = 0.3  # seconds between looks while the build waits for a question
EMPTY = {"documents": 0, "parts": 0, "cached": 0, "calls": 0}
IMAGE, IMAGES = 10_000_000, 500_000_000  # the limits of design §6.5, told to the screen (W2 enforces them)
# A save writes the file only; the warehouse follows once the page has been quiet, or at the latest.
INDEX_QUIET, INDEX_MOST, INDEX_AGAIN, INDEX_TRIES = 20.0, 120.0, 30.0, 3


def answering(hub) -> bool:
    """Whether the build's next call must wait."""
    return (bool(hub.asks) or bool(aijobs.running(hub))
            or bool(hub.eval.get("running")) and hub.eval.get("phase") not in (None, "queued"))


def index_soon(project, hub, now: bool = False) -> None:
    """One waiting index per project: each save moves it, `now` makes it due at once."""
    if hub.sync["running"]:  # a sync reads the pages itself and the index cannot run beside it: one item for its end
        worksync.enqueue(project, "wiki_index", "위키 검색 색인 갱신", "")
        return
    moment, state = time.monotonic(), hub.wiki_index
    task = state.get("task")
    if task is None or task.done():
        state.update(first=moment, last=moment, now=now, wake=asyncio.Event())
        state["task"] = asyncio.create_task(indexer(project, hub))
    else:
        state.update(last=moment, now=state["now"] or now)
        state["wake"].set()


async def indexer(project, hub) -> None:
    state, tries, retry_at = hub.wiki_index, 0, 0.0
    while True:
        due = 0.0 if state["now"] else min(state["last"] + INDEX_QUIET, state["first"] + INDEX_MOST)
        wait = max(due, retry_at) - time.monotonic()
        if wait > 0:
            state["wake"].clear()
            with contextlib.suppress(asyncio.TimeoutError, TimeoutError):
                await asyncio.wait_for(state["wake"].wait(), wait)
            continue
        async with hub.edit:
            seen, busy = state["last"], False
            state["now"] = False
            if hub.busy == "sync":  # a sync reads the pages itself: what it did not read is one item for its end
                worksync.enqueue(project, "wiki_index", "위키 검색 색인 갱신", "")
            else:
                state["running"] = running = asyncio.get_running_loop().create_future()
                try:
                    await to_thread.run_sync(wiki.index, project)
                except model.Busy:  # a command-line sync holds the warehouse
                    busy = True
                except (Exception, SystemExit):
                    traceback.print_exc()
                finally:
                    state.pop("running", None)
                    running.set_result(None)
        if busy and tries < INDEX_TRIES:
            tries, retry_at = tries + 1, time.monotonic() + INDEX_AGAIN
        elif state["last"] != seen:
            state["first"], tries, retry_at = state["last"], 0, 0.0
        else:
            return


async def past_index(hub) -> None:
    """Waits for an index that is running now: it holds `hub.edit` only for the moment, and a
    question or a sync that arrives meanwhile is not to be refused for it."""
    if running := hub.wiki_index.get("running"):
        await asyncio.wait([running])


async def catch_up(project, hub) -> None:
    """Pages changed outside the app are in the warehouse before it is asked (`wiki.catch_up`)."""
    seen = hub.wiki_index.setdefault("seen", {})
    try:
        touched = seen.get(project.root) != await to_thread.run_sync(wiki.stamp, project)
    except OSError:
        return
    await past_index(hub)  # also one that another question started here
    if hub.wiki_index.get("running"):
        return await past_index(hub)
    # A held lock is a change being written: the caller refuses then, and must not wait here.
    if not touched or hub.busy == "sync" or hub.edit.locked():
        return
    async with hub.edit:
        hub.wiki_index["running"] = running = asyncio.get_running_loop().create_future()
        try:
            await to_thread.run_sync(wiki.catch_up, project, seen)
        except model.Busy:  # a command-line sync holds the warehouse
            pass
        except (Exception, SystemExit):
            traceback.print_exc()
        finally:
            hub.wiki_index.pop("running", None)
            running.set_result(None)


def read_soon(project, hub, batches: int | None = None) -> None:
    """Starts reading the pictures that have not been read, if an engine is here and nobody is
    working. One task per project, one batch at a time."""
    task = hub.wiki_text.get("task")
    if task is None or task.done():
        hub.wiki_text["task"] = asyncio.create_task(reader(project, hub, batches))


async def reader(project, hub, batches: int | None) -> None:
    try:
        engine, _ = await to_thread.run_sync(wiki_ocr.pick)
        while engine and not hub.busy and not hub.backup.get("running") and batches != 0:
            names = await to_thread.run_sync(wiki_text.pending, project, engine.name)
            if not names:
                return
            found = await to_thread.run_sync(wiki_text.read_batch, project, engine, names)
            if found["words"]:
                index_soon(project, hub)
            batches = None if batches is None else batches - 1
            await asyncio.sleep(0)
    except (Exception, SystemExit):
        traceback.print_exc()


def routes(ctx) -> list:
    def refused(function, *args):
        try:
            return function(*args)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    def planned(project, syncing=False) -> tuple[dict, list]:
        if not project.warehouse.is_file():
            if syncing:
                return {**EMPTY, "waiting": True}, wiki_build.waiting_scope(project)
            return EMPTY, []
        try:
            data = wiki_build.gather(project)
        except duckdb.Error:  # a damaged or very old warehouse: the pages are still shown
            return EMPTY, []
        return wiki_build.plan(project, data), wiki_build.scope(project, data)

    def listing(project, wanted: bool, syncing: bool) -> dict:
        pending = wiki.load_pending(project)
        from types import SimpleNamespace
        cycle, today = wiki_due.options(project)["review_days"], dt.date.today().isoformat()
        later = wiki_due.snoozed(project)
        pages = [{**wiki.summary(page, pending, cycle), "snoozed": later.get(page.rel, "") > today}
                 for page in wiki.iter_pages(project)]
        names, ambiguous = wiki_links.names(
            SimpleNamespace(rel=p["path"], status=p["status"], title=p["title"], aliases=p["aliases"]) for p in pages)
        with wiki.lock(project):  # what is listed, not what was read: an unreadable page keeps its draft
            wiki_fs.sweep_drafts(project, {rel for rel, _ in wiki._listing(project.wiki)})
            with contextlib.suppress(OSError):
                wiki_history.sweep(project)
                wiki_text.sweep(project)
        counts = {status: sum(p["status"] == status and p["kind"] != "index" for p in pages)
                  for status in wiki.STATUSES}
        counts["stale"] = sum(p["stale"] for p in pages)
        plan, scope = planned(project, syncing) if wanted else (None, None)
        held = wiki_fs.trash(project, unused=False)["items"]
        return {"pages": pages, "counts": counts, "plan": plan, "scope": scope,
                "has_guide": os.path.lexists(wiki_guide.guide_dir(project) / wiki_guide.GUIDE_FILE),
                "folders": wiki_fs.tree(project),
                "names": names, "ambiguous": ambiguous,
                "pinned": wiki_fs.pins(project), "requests": wiki_notes.open_requests(project),
                "trash": {"count": len(held), "bytes": sum(item["bytes"] for item in held)},
                "limits": {"pages": wiki.PAGE_SIZE, "edit": wiki_limits.limit(), "ceiling": wiki_limits.CEILING,
                           "image": IMAGE, "images": IMAGES, "depth": wiki.MAX_DEPTH}}

    def refreshed(project, wanted, revision, syncing):
        # Compare the complete representation, including status, pins and external changes.
        # No project data is kept across requests. The build state is always sent separately.
        found = listing(project, wanted, syncing)
        if revision is None:
            return found
        payload = json.dumps(found, ensure_ascii=False, separators=(",", ":")).encode()
        current = hashlib.sha256(payload).hexdigest()
        if revision == current:
            return {"revision": current, "unchanged": True}
        return {**found, "revision": current}

    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        state = dict(hub.wiki)  # one moment, before anything is awaited
        running = bool(state.get("running"))
        # Building the estimate reads every document chunk. Only the build dialog needs it.
        wanted = not running and request.query_params.get("plan") != "0"
        async with ctx.reading(hub) if wanted else contextlib.nullcontext():
            found = await ctx.blocking(refreshed, project, wanted, request.query_params.get("revision"), hub.sync["running"])
        if running:  # what was planned at the start: not counted again at every poll
            found.update(plan=state["plan"], scope=state["scope"])
        build = {"running": running, **{key: state.get(key) for key in ("started_at", "event", "result", "error")}}
        return {**found, "build": build}

    async def execute(project, hub, state: dict, choice, given: dict) -> None:
        def on_event(event: dict) -> None:
            state["event"] = event

        async def gate() -> None:
            while answering(hub):
                state["event"] = {**(state["event"] or {}), "gated": True}
                await asyncio.sleep(GATE_POLL)
            if state["event"]:
                state["event"] = {key: value for key, value in state["event"].items() if key != "gated"}

        async def publish_index(project, result):
            # Never patch a pinned warehouse. When a sync owns the live one, only
            # the index waits; the generated pages are already on disk.
            async with hub.edit:
                if hub.sync["running"]:
                    index_soon(project, hub, now=True)
                    return
                hub.wiki_index["running"] = running = asyncio.get_running_loop().create_future()
                try:
                    await wiki_build.refresh(project, result)
                finally:
                    hub.wiki_index.pop("running", None)
                    running.set_result(None)

        try:
            if state["plan"].get("waiting"):
                # Hold no model slot, read gate or edit lock while the first import runs.
                while not project.warehouse.is_file():
                    sync = hub.sync
                    if not sync["running"] or sync["cancelled"] or sync["error"]:
                        raise wiki.WikiError("첫 동기화에서 자료를 읽지 못했습니다. 자료 화면에서 동기화 결과를 확인하세요.")
                    await asyncio.sleep(0.1)
                async with ctx.reading(hub):
                    plan, scope = await ctx.blocking(planned, project)
                sources = [item["source"] for item in scope if item["source"] in given["sources"]]
                if not sources:
                    raise wiki.WikiError("첫 동기화가 끝났지만 선택한 자료에 읽을 문서가 없습니다. 자료 화면에서 내용을 확인하세요.")
                await ctx.blocking(guided, project, given, given["basic"])
                wiki_build.save_selection(project, sources)
                given["sources"] = sources
                state.update(plan=plan, scope=[{**s, "selected": s["source"] in sources} for s in scope], event=None)
            options = {**given, "_slots": ctx.slots, "_snapshot": read_snapshot.use(project, hub),
                       "_publish_index": publish_index}
            result = await wiki_build.build(project, choice, options, on_event, gate)
            state.update(result=result, error=result.get("error"))
        except (ctx.ApiError, backends.BackendError, wiki.WikiError, model.Busy, wiki_guide.GuideError) as exc:  # said as they are
            state["error"] = str(exc)
        except (Exception, SystemExit) as exc:
            traceback.print_exc()
            state["error"] = agent.describe_error(exc)
        finally:
            state["running"] = False

    @ctx.api
    async def start(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        chosen, minutes = data.get("sources"), data.get("minutes")
        if not (isinstance(chosen, list) and 0 < len(chosen) <= MOST_SOURCES and all(isinstance(s, str) for s in chosen)):
            raise ctx.ApiError(400, "sources: 자료를 하나 이상 고르세요.")
        if minutes is not None and (type(minutes) is not int or not MINUTES_RANGE[0] <= minutes <= MINUTES_RANGE[1]):
            raise ctx.ApiError(400, f"minutes: {MINUTES_RANGE[0]}에서 {MINUTES_RANGE[1]} 사이의 정수여야 합니다.")
        versions = {}
        for name in ("guide_version", "outline_version"):
            if data.get(name) is not None and (type(data[name]) is not int or data[name] < 0):
                raise ctx.ApiError(400, f"{name}: 0 이상의 정수여야 합니다.")
            versions[name] = data.get(name)
        basic = data.get("basic", False)
        if not isinstance(basic, bool):
            raise ctx.ApiError(400, "basic: true 또는 false여야 합니다.")
        if basic and any(v is not None for v in versions.values()):
            raise ctx.ApiError(400, "기본 만들기는 가이드나 개요 버전을 지정할 수 없습니다.")
        most = data.get("max_calls")
        if most is not None and (type(most) is not int or not 0 <= most <= MOST_CALLS):
            raise ctx.ApiError(400, "max_calls: 0 이상의 정수여야 합니다.")
        wanted = data.get("batches")
        if wanted is not None:
            if versions["guide_version"] is None:
                raise ctx.ApiError(400, "batches: 나눠서 만들기는 가이드로 만들 때만 고를 수 있습니다.")
            if not (isinstance(wanted, list) and 0 < len(wanted) <= MOST_BATCHES and all(
                    isinstance(i, str) and 0 < len(i) <= 12 for i in wanted)):
                raise ctx.ApiError(400, "batches: 읽을 묶음을 하나 이상 고르세요.")
        _, choice, ai = await ctx.blocking(connections.current_for, "wiki")  # 용도별 연결
        async with ctx.reading(hub):
            plan, scope = await ctx.blocking(planned, project, hub.sync["running"])
        await past_index(hub)

        def check_available():
            if hub.edit.locked():
                raise ctx.ApiError(409, "다른 작업이 실행 중입니다.", "busy")
            if hub.wiki.get("running"):
                raise ctx.ApiError(409, "이미 위키를 만드는 중입니다.", "busy")
            if project.root in CLEANING:
                raise ctx.ApiError(409, "캐시를 정리하는 중입니다. 끝난 뒤에 시작하세요.", "busy")
            if any(job.get("target") in ("guide:sample", "guide:check") for job in aijobs.running(hub, "wiki_guide")):
                raise ctx.ApiError(409, "시험 빌드와 가이드 점검이 끝난 뒤에 시작하세요.", "busy")
            if hub.eval.get("running"):
                raise ctx.ApiError(409, "평가를 중지한 뒤 위키를 만드세요.", "busy")
            if ctx.testing():
                raise ctx.ApiError(409, "연결 테스트 중에는 위키를 만들 수 없습니다.", "busy")

        check_available()
        if not project.warehouse.is_file() and not plan.get("waiting"):
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if wiki.reserved(project):
            raise ctx.ApiError(409, wiki.RESERVED_MESSAGE, "reserved_name")
        known = [item["source"] for item in scope]
        sources = [name for name in known if name in chosen]
        if not sources:
            raise ctx.ApiError(400, "읽을 문서가 있는 자료를 고르세요.", "no_documents")
        await ctx.blocking(guided, project, versions, basic)
        # A second request may have started while we read the guide. No await after this last check.
        check_available()
        if not plan.get("waiting"):
            wiki_build.save_selection(project, sources)
        scope = [{**item, "selected": item["source"] in sources} for item in scope]
        state = {"running": True, "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "event": None,
                 "result": None, "error": None, "plan": plan, "scope": scope, "task": None, "cancelled": False,
                 "finish": asyncio.Event()}
        if plan.get("waiting"):
            state["event"] = {"stage": "first_sync"}
        hub.wiki = state
        task = state["task"] = asyncio.create_task(
            execute(project, hub, state, choice, {"sources": sources, "minutes": minutes, "max_calls": most,
                                                  "finish": state["finish"], "basic": basic, **versions,
                                                  "reuse_notes": data.get("reuse_notes") is True and versions.get("guide_version") is not None,
                                                  **({"batches": list(dict.fromkeys(wanted))} if wanted is not None else {})}))
        # A task cancelled before it first ran never entered its `try`.
        task.add_done_callback(lambda done: state.update(running=False))
        return {}, 202

    def guided(project, versions: dict, basic: bool) -> None:
        """Allow a first build without a guide only on an explicit basic request. Never ignore a guide that
        appeared while that dialog was open. Older callers retain their existing version checks."""
        try:
            guide = wiki_guide.load(project)
            outline = wiki_guide.load_outline(project, guide) if guide else None
        except wiki_guide.GuideError as exc:  # never an unguided build in silence
            raise ctx.ApiError(409, str(exc), "bad_guide") from None
        if guide is None:
            if versions["guide_version"] is not None:
                raise ctx.ApiError(409, "가이드가 바뀌었습니다. 다시 확인한 뒤 시작하세요.", "guide_changed")
            if basic or any(page.kind != "index" for page in wiki.pages(project)):
                return
            raise ctx.ApiError(409, "먼저 위키 가이드를 만드세요: 주제 한 문장과 유형이면 됩니다.", "guide_required")
        if basic:
            raise ctx.ApiError(409, "가이드가 바뀌었습니다. 다시 확인한 뒤 시작하세요.", "guide_changed")
        if versions["guide_version"] is None:  # legacy unguided request
            return
        if guide["type"] in wiki_guide.CLOSED_TYPES and not (outline and outline.get("accepted")):
            raise ctx.ApiError(409, "개요를 확정한 뒤에 시작하세요.", "outline_required")
        if guide["version"] != versions["guide_version"] or (
                versions["outline_version"] is not None and (outline["version"] if outline else 0) != versions["outline_version"]):
            raise ctx.ApiError(409, "가이드나 개요가 바뀌었습니다. 다시 확인한 뒤 시작하세요.", "guide_changed")

    @ctx.api
    async def cache_show(request):
        """How big the build's cache is (files, bytes, per 1000 parts), for the screen's clean-up line."""
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(wiki_build.cache_stats, project)

    def cleaning(project, dry: bool) -> dict:
        if not project.warehouse.is_file() and not plan.get("waiting"):
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        guide = wiki_guide.load(project)
        outline = wiki_guide.load_outline(project, guide) if guide else None
        return wiki_build.clean_cache(project, wiki_build.gather(project, every=guide is not None), guide, outline,
                                      dry=dry)

    @ctx.api
    async def cache_clean(request):
        """Removes the cache files no part or page of today refers to; never the pages. `{"dry": true}` only counts."""
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        if hub.wiki.get("running"):
            raise ctx.ApiError(409, "위키를 만드는 중에는 정리할 수 없습니다.", "busy")
        if hub.busy == "sync":
            raise ctx.ApiError(409, "동기화 중에는 정리할 수 없습니다.", "busy")
        if project.root in CLEANING:
            raise ctx.ApiError(409, "이미 정리하는 중입니다.", "busy")
        CLEANING.add(project.root)
        try:
            return await ctx.blocking(cleaning, project, bool(data.get("dry")))
        except wiki_guide.GuideError as exc:
            raise ctx.ApiError(409, str(exc), "bad_guide") from None
        finally:
            CLEANING.discard(project.root)

    @ctx.api
    async def finish(request):
        """Ends the reading and writes the pages from the notes so far (no more reading calls)."""
        _, _, hub = ctx.open_project(request)
        state = hub.wiki
        if not state.get("running") or "finish" not in state or state.get("plan", {}).get("waiting"):
            return {"finishing": False}
        state["finish"].set()
        return {"finishing": True}

    @ctx.api
    async def cancel(request):
        _, _, hub = ctx.open_project(request)
        state = hub.wiki
        if not state.get("running"):
            return {"cancelled": False}
        if not state["cancelled"]:  # once: the local steps that follow are to finish
            state["cancelled"] = True
            state["task"].cancel()
        await asyncio.wait([state["task"]], timeout=10)
        return {"cancelled": True}

    @ctx.api
    async def show_page(request):
        _, project, _ = ctx.open_project(request)
        def read():
            shown = wiki.detail(project, request.path_params["rel"])
            if "guide:" in shown["text"]:
                from . import wiki_guide_check as checks
                try:
                    guide, outline = checks.settings(project)
                    shown["guide_review"] = checks.row(project, wiki.find(project, shown["path"]), guide, outline)
                except (wiki_guide.GuideError, wiki.WikiError, OSError):
                    pass  # a damaged guide must not prevent reading the page
            return {**shown, "backlinks": wiki_links.backlinks(project, shown["path"]),
                    "draft": wiki_fs.draft_info(project, shown["path"])}

        return await ctx.blocking(refused, read)

    @ctx.api
    async def change_page(request):
        _, project, hub = ctx.open_project(request)
        rel = request.path_params["rel"]
        data = await ctx.body(request)
        action, sha = ctx.string(data, "action", 20), ctx.string(data, "sha", 64)
        if action in ("conform", "exempt", "include", "remove_outline"):
            from . import web_wiki_guide_check
            return await web_wiki_guide_check.change(ctx, project, hub, rel, sha, data)
        if action == "save":
            return await save(project, hub, rel, sha, data)
        async with hub.edit:
            ctx.edit_ok(hub)
            changed = await ctx.blocking(refused, wiki.act, project, rel, None, action, sha, data.get("text"),
                                         data.get("aliases"), data.get("tags"),
                                         {k: data[k] for k in ("owner", "review_days", "checked") if k in data})
            await worksync.index_pages(ctx, hub, project)  # while a sync runs: one item for its end
        return {"sha": changed} if action in ("props", "check") else {}

    async def save(project, hub, rel: str, sha: str, data: dict) -> dict:
        """`save` (design wiki autosave §6.2). Each flag must be `true` exactly."""
        text = data.get("text")
        flag = {name: data.get(name) is True for name in ("auto", "settle", "keep", "ai", "force", "restore", "first")}
        version = data.get("version") if isinstance(data.get("version"), str) and len(data["version"]) <= 40 else None
        try:
            async with hub.edit:
                ctx.edit_ok(hub)
                result = await ctx.blocking(refused, partial(
                    wiki.save_page, project, rel, sha, text,
                    **{name: flag[name] for name in ("ai", "force", "restore", "first")}, version=version))
                hub.wiki_saved = time.monotonic()
                waiting = not (hub.wiki_index.get("task") is None or hub.wiki_index["task"].done())
                if result["changed"] or flag["settle"] and waiting:
                    index_soon(project, hub, now=flag["settle"])
                    read_soon(project, hub)
        except ctx.ApiError as exc:
            if flag["keep"] and exc.code in ("stale", "busy"):  # the window may be gone by now
                with contextlib.suppress(wiki.WikiError, OSError):
                    await ctx.blocking(wiki_fs.draft_refused, project, rel, sha, text,
                                       "ai" if flag["ai"] else None)  # a held proposal stays held
            raise
        # what was typed is saved: its draft is not needed any more
        await ctx.blocking(wiki_fs.draft_saved, project, rel, sha, wiki.saved_body(text))
        return {"sha": result["sha"], "listed": result["listed"]}

    base = ctx.base + "/wiki"
    # --- the words in pictures (design wiki more §1.5) -----------------------------------------

    async def run_index(project, hub, item: dict) -> None:
        """The queued index of pages saved during a sync, after it: the indexer takes `hub.edit` once the list is done."""
        index_soon(project, hub, now=True)

    ctx.queue_runners["wiki_index"] = run_index
    ctx.catch_up_wiki = catch_up
    ctx.read_pictures = read_soon   # for the scheduler's catch-up, one batch a pass

    def reading(hub) -> bool:
        task = hub.wiki_text.get("task")
        return task is not None and not task.done()

    @ctx.api
    async def text_status(request):
        _, project, hub = ctx.open_project(request)
        return {**await ctx.blocking(wiki_text.status, project), "running": reading(hub)}

    @ctx.api
    async def text_run(request):
        _, project, hub = ctx.open_project(request)
        ctx.refuse_sync(hub, "동기화가 끝나면 시작할 수 있습니다.")
        read_soon(project, hub)
        return {}, 202

    def shown(record) -> dict:
        if record is None:
            return {"state": "pending", "engine": "", "at": "", "why": "", "text": ""}
        return {**{k: record.get(k, "") for k in ("state", "engine", "at", "why")},
                "text": redact(record["text"], keep_lines=True)[0]}

    def one(project, name: str, again: bool):
        refused(wiki_assets.opened_doc if name.endswith(".html") else wiki_assets.opened, project, name)
        if again and name.endswith(".html"):
            wiki_text.extract_html(project, name)
        elif again:
            engine, why = wiki_ocr.pick()
            if engine is None:
                raise ctx.ApiError(409, why, "no_engine")
            wiki_text.read_batch(project, engine, [name])
        return shown(wiki_text.read(project, name))

    @ctx.api
    async def text_show(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(one, project, request.path_params["name"], False)

    @ctx.api
    async def text_again(request):
        _, project, hub = ctx.open_project(request)
        found = await ctx.blocking(one, project, request.path_params["name"], True)
        index_soon(project, hub)
        return found

    @ctx.api
    async def size_settings(request):
        """설정 › 위키 › 노트 크기 제한: this PC's, like the other settings."""
        return await ctx.blocking(wiki_limits.settings)

    @ctx.api
    async def size_settings_put(request):
        data = await ctx.body(request)
        try:
            return await ctx.blocking(wiki_limits.save_settings, data)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_limit") from None

    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", "/api/settings/wiki", size_settings), ("PUT", "/api/settings/wiki", size_settings_put),
        ("GET", base, show), ("POST", base + "/build", start), ("POST", base + "/build/cancel", cancel),
        ("POST", base + "/build/finish", finish), ("GET", base + "/cache", cache_show),
        ("POST", base + "/cache/clean", cache_clean),
        ("GET", base + "/pages/{rel:path}", show_page), ("POST", base + "/pages/{rel:path}", change_page),
        ("GET", base + "/text", text_status), ("POST", base + "/text/run", text_run),
        ("GET", base + "/assets/{name}/text", text_show), ("POST", base + "/assets/{name}/text", text_again))]
