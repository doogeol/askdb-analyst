"""Web server: automatic organising of the sidebar trees (design in `autoorg`). `ctx` is built by `web.create_app`.

What runs where:
- A run is observe → plan in a worker thread (no gate held: the model may take long), then the apply under the
  tree's own gate: the chat store's changes run on the event loop (the store has no lock of its own and every chat
  route changes it there), the wiki's under `hub.edit` with the index brought up to date after, the categories'
  under `hub.edit`. One run per tree (`autoorg.tree_lock`), a stop button, progress in `GET …/autoorg`.
- Triggers: a chat's first answer (an answer hook queues it), a new wiki note once it has a title or text and no
  open draft, new sources after a sync, the daily tidy (idle, at least `min_unfiled` unfiled items), and the
  person's '지금 정리'. A run waits while the person changed that tree in the last 30 seconds.
- The model: the same connection as chat, asked only when 규칙만 is off and the connection is ready. An app
  connection (the person's own signed-in CLI) is used only for a run the person pressed; automatic runs stay with
  the rules there (no wider-use switch exists for this work). Only titles and ≤200-character redacted excerpts are
  sent, never for sensitive items.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import time
import traceback

from starlette.routing import Route

from . import agent, aijobs, apps, autoorg, backends, cli_claude, organizer, plainchat, wiki, wiki_build
from .autoorg import OrganiseError
from .autoorg_adapters import ChatsAdapter, DashboardAdapter, SourcesAdapter, WikiAdapter, dashboard_backend

POLL = 15.0  # seconds between two looks of the background worker
QUIET_ASK = 30.0  # seconds after a question before the chat tree is organised automatically
NEW_WAIT = 86_400  # seconds a new untitled, empty note waits for a title before it is left to the daily tidy
PHASES = {"규칙으로 고르는 중", "AI에게 묻는 중", "옮기는 중", "묶는 중", "읽는 중", "끝"}


class Runtime:
    """What this server remembers about automatic organising: progress, stop flags, queued triggers."""

    def __init__(self):
        self.status: dict[tuple[str, str], dict] = {}
        self.queue: dict[tuple[str, str], dict[str, tuple[str, float]]] = {}  # (root, tree) -> {id: (trigger, at)}
        self.recovered: set[str] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.wake: asyncio.Event | None = None
        self.task: asyncio.Task | None = None

    def state_of(self, root, tree) -> dict:
        return self.status.setdefault((str(root), tree), {"running": False, "done": 0, "total": 0, "phase": None,
                                                          "trigger": None, "waiting": None, "cancel": False})

    def enqueue(self, root, tree: str, ids, trigger: str) -> None:
        bucket = self.queue.setdefault((str(root), tree), {})
        for item in ids:
            bucket.setdefault(item, (trigger, autoorg._now()))
        if self.loop is not None and self.wake is not None:
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.wake.set)


def adapter_for(ctx, project, hub, tree: str, loop=None):
    def holding():  # what the person's windows have open now, read at each look of the run
        return aijobs.held(hub, tree)
    if tree == "chats":
        if hub.store is None:
            from . import chats
            hub.store = chats.ChatStore(project)
        adapter = ChatsAdapter(hub.store, set(hub.asks), holding)
        return OnLoop(adapter, loop) if loop is not None else adapter
    if tree == "wiki":
        return WikiAdapter(project, holding)
    if tree == "sources":
        return SourcesAdapter(project)
    if tree == "dashboards":
        return DashboardAdapter(dashboard_backend(project))
    raise OrganiseError(404, "없는 목록입니다.", "not_found")


class OnLoop(autoorg.TreeAdapter):
    """An adapter whose changes run on the event loop, for a store that only the loop may change. Called from a
    worker thread; reads run where they are called."""

    def __init__(self, inner, loop):
        self.inner, self.loop = inner, loop
        self.tree, self.max_depth, self.inbox = inner.tree, inner.max_depth, inner.inbox
        self.titles, self.available = inner.titles, inner.available

    @property
    def held_folders(self):
        return self.inner.held_folders

    def _on_loop(self, name, *args):
        async def call():
            return getattr(self.inner, name)(*args)
        try:
            asyncio.get_running_loop()
            return getattr(self.inner, name)(*args)  # already on the loop
        except RuntimeError:
            return asyncio.run_coroutine_threadsafe(call(), self.loop).result()

    def list_items(self):
        return self.inner.list_items()

    def list_folders(self):
        return self.inner.list_folders()

    def move(self, *args):
        return self._on_loop("move", *args)

    def create_folder(self, *args):
        return self._on_loop("create_folder", *args)

    def rename_folder(self, *args):
        return self._on_loop("rename_folder", *args)

    def move_folder(self, *args):
        return self._on_loop("move_folder", *args)

    def delete_folder(self, *args):
        return self._on_loop("delete_folder", *args)

    def restore_folder(self, *args):
        return self._on_loop("restore_folder", *args)

    def set_title(self, *args):
        return self._on_loop("set_title", *args)


def rules_only(settings: dict, ai: dict) -> bool:
    """规칙만: the person's switch, or (not set) whether there is no ready connection."""
    return settings["rules_only"] if settings["rules_only"] is not None else not ai.get("ready")


def routes(ctx) -> list:
    runtime = Runtime()
    ctx.app_state["autoorg"] = runtime

    def tree_of(request) -> str:
        tree = request.path_params["tree"]
        if tree not in autoorg.TREES:
            raise ctx.ApiError(404, "없는 목록입니다.", "not_found")
        return tree

    def refused(exc: Exception):
        if isinstance(exc, OrganiseError):
            return ctx.ApiError(exc.status, exc.message, exc.code)
        status, code = getattr(exc, "status", 409), getattr(exc, "code", "failed")
        return ctx.ApiError(status if isinstance(status, int) else 409, str(exc), code)

    async def call(function, *args, **kwargs):
        try:
            return await ctx.blocking(function, *args, **kwargs)
        except OrganiseError as exc:
            raise refused(exc) from None

    async def ai_state() -> tuple[dict, object, dict]:
        try:
            return await ctx.blocking(backends.current)
        except Exception:  # no settings file yet: no connection
            return {}, None, {"ready": False, "reason": "AI 연결이 없습니다."}

    def recover(project, hub) -> None:
        """Batches a crash left half done, undone once per project and server run (worker thread)."""
        key = str(project.root)
        if key in runtime.recovered:
            return
        runtime.recovered.add(key)
        store = autoorg.Store.of(project)
        if not store.open_journals():
            return
        for tree in ("chats", "wiki", "sources"):
            try:
                autoorg.recover(adapter_for(ctx, project, hub, tree), store)
            except Exception:
                traceback.print_exc()

    def manual_efforts(choice, ai, settings):
        if (choice is None or choice.backend != cli_claude.NAME or not ai.get("ready")
                or rules_only(settings, ai) or ctx.testing()):
            return ()
        return cli_claude.EFFORTS

    def model_for(choice, ai: dict, settings: dict, clicked: bool, notes: list):
        """(ask, label) of the connection, or (None, None) for rules only."""
        if rules_only(settings, ai) or choice is None or not ai.get("ready") or ctx.testing():
            return None, None
        if choice.backend in apps.ADAPTERS and not clicked:
            notes.append("앱 연결은 직접 누른 정리에만 씁니다. 이번에는 규칙만으로 정리했습니다.")
            return None, None
        loop = runtime.loop or asyncio.get_running_loop()

        async def complete(prompt: str) -> str:
            async with ctx.slots:
                with apps.purpose("click" if clicked else "autoorg"):
                    with wiki_build.empty_project() as root:
                        return await backends.complete(choice, prompt + wiki_build.TOOL_LINE, root,
                                                       max_tokens=agent.MAX_OUTPUT, loose=True)

        def ask(prompt: str) -> str:
            return asyncio.run_coroutine_threadsafe(complete(prompt), loop).result()
        return ask, ai.get("label") or ai.get("model") or getattr(choice, "backend", None) or "AI"

    def edit_gate(hub, loop):
        """The person's own lock (`hub.edit`), taken from the worker thread around ONE operation of a batch: a change
        the person makes meanwhile waits at most for that operation, and never lands between a check and its change."""
        @contextlib.contextmanager
        def gate():
            asyncio.run_coroutine_threadsafe(hub.edit.acquire(), loop).result()
            try:
                yield
            finally:
                loop.call_soon_threadsafe(hub.edit.release)
        return gate

    async def gate(hub, tree: str, project, function, *args, stepwise: bool = False):
        """The apply, under the tree's own gate: the whole call, or (`stepwise`, a function that takes `gate=`) each
        of its operations."""
        if tree == "wiki" and hub.wiki.get("running"):
            raise OrganiseError(409, "위키를 만드는 중에는 정리하지 않습니다.", "busy")
        if tree in ("wiki", "sources", "dashboards"):
            if stepwise:
                result = await ctx.blocking(functools.partial(function, *args, gate=edit_gate(hub, asyncio.get_running_loop())))
            else:
                async with hub.edit:
                    result = await ctx.blocking(function, *args)
            if tree == "wiki":
                with contextlib.suppress(Exception):
                    async with hub.edit:
                        await ctx.blocking(wiki.index, project)
            return result
        return await ctx.blocking(function, *args)

    async def run_tree(project, hub, tree: str, *, trigger: str, clicked: bool, review_only: bool = False,
                       manual_ai=None, **given) -> dict:
        """One run: plan (thread), apply under the gate. Raises OrganiseError (busy, cancelled)."""
        store = autoorg.Store.of(project)
        settings = await ctx.blocking(store.settings)
        status = runtime.state_of(project.root, tree)
        loop = asyncio.get_running_loop()
        runtime.loop = runtime.loop or loop
        adapter = adapter_for(ctx, project, hub, tree, loop)
        if not adapter.available:
            raise OrganiseError(409, "이 목록은 아직 정리할 수 없습니다.", "unavailable")
        if clicked and manual_ai is not None:
            choice, ai = manual_ai
        else:
            _, choice, ai = await ai_state()
        notes: list[str] = []
        ask, label = model_for(choice, ai, settings, clicked, notes)
        lock = autoorg.tree_lock(store.dir, tree)
        lock.__enter__()
        status.update(running=True, done=0, total=0, phase="읽는 중", trigger=trigger, cancel=False, waiting=None)
        try:
            await ctx.blocking(recover, project, hub)

            def progress(done, total, phase):
                status.update(done=done, total=total, phase=phase if phase in PHASES else status["phase"])

            embed = await ctx.blocking(autoorg.local_embedder)
            state = await ctx.blocking(store.state, tree)
            now = autoorg._now()
            result = await call(autoorg.prepare, adapter, store, state, now, trigger=trigger, ask=ask,
                                model_label=label, embed=embed, progress=progress,
                                cancelled=lambda: status["cancel"], **given)
            result.notes[:0] = notes
            if status["cancel"]:
                raise OrganiseError(409, "정리를 멈췄습니다.", "cancelled")
            status.update(phase="옮기는 중")
            if tree == "chats":  # the chat store changes on the loop: no thread for the apply
                out = autoorg.commit(adapter.inner, store, result, state, now, review_only)
            else:
                out = await gate(hub, tree, project, autoorg.commit, adapter, store, result, state, now, review_only,
                                 stepwise=True)
            return out
        finally:
            status.update(running=False, phase=None, cancel=False)
            lock.__exit__(None, None, None)

    # --- triggers -----------------------------------------------------------------------------------------

    def answer_hook(project, hub, ask, found) -> dict:
        """`ctx.answer_hooks`: a conversation's first answer queues it for organising. Adds nothing to the entry."""
        try:
            node = next((n for n in hub.store.tree()[1] if n["id"] == ask.chat), None) if hub.store else None
            if node is not None and node.get("count", 0) == 0 and found is not None:
                runtime.enqueue(project.root, "chats", [ask.chat], "first_answer")
                # The hook runs before the answer is saved. A first pass can still see a busy chat.
                if ask.task is not None and runtime.loop is not None and runtime.wake is not None:
                    runtime.loop.call_soon_threadsafe(ask.task.add_done_callback, lambda _: runtime.wake.set())
        except Exception:
            traceback.print_exc()
        return {}

    plainchat.mark(answer_hook)  # it reads the conversation's title and count only: 일반 대화 is organised too
    ctx.answer_hooks.append(answer_hook)

    def quiet_for(hub, tree: str) -> str | None:
        """Why the person seems to be working on this tree now; None when it is quiet."""
        mono = time.monotonic()
        if hub.edit.locked() or hub.busy == "sync" or hub.backup.get("running"):
            return "다른 작업이 끝나기를 기다리는 중"
        if tree == "wiki" and (mono - getattr(hub, "wiki_saved", float("-inf")) < autoorg.QUIET or hub.wiki.get("running")):
            return "위키를 고치는 중이라 잠시 기다립니다"
        if tree == "chats" and mono - hub.last_ask < QUIET_ASK:
            return "대화 중이라 잠시 기다립니다"
        return None

    async def look(name: str, project, hub) -> None:
        """One look of the worker at one project."""
        store = autoorg.Store.of(project)
        settings = await ctx.blocking(store.settings)
        await ctx.blocking(recover, project, hub)
        loop = asyncio.get_running_loop()
        for tree in ("chats", "wiki", "sources", "dashboards"):
            mode = settings["trees"][tree]["mode"]
            status = runtime.state_of(project.root, tree)
            if mode == "off" or status["running"] or autoorg.running(store.dir, tree):
                continue
            adapter = adapter_for(ctx, project, hub, tree, loop)
            if not adapter.available:
                continue
            waiting = quiet_for(hub, tree)
            # Looking first: what the person did since the last look counts for the quiet time, and what is new
            # is queued even while this tree waits (the look has seen it: no later look would call it new).
            seen = await ctx.blocking(autoorg.observe, adapter, store)
            if waiting is None and not await ctx.blocking(autoorg.quiet, store, tree):
                waiting = "방금 직접 정리하셔서 잠시 기다립니다"
            status["waiting"] = waiting
            key = (str(project.root), tree)
            if tree == "wiki":
                for rel in seen["new"]:
                    runtime.enqueue(project.root, tree, [rel], "note_saved")
            elif tree == "sources":
                for item in seen["new"]:
                    runtime.enqueue(project.root, tree, [item], "after_sync")
            if waiting:
                continue
            queued = runtime.queue.get(key) or {}
            ready, trigger = await ctx.blocking(_ready, adapter, queued)
            try:
                if ready:
                    for item in ready:
                        queued.pop(item, None)
                    pending = await ctx.blocking(store.proposal, tree)
                    ids = list(ready)
                    if pending and mode == "suggest":  # the waiting proposal grows instead of being replaced
                        ids += [i["id"] for g in pending.get("groups", []) for i in g.get("items", [])]
                    await run_tree(project, hub, tree, trigger=trigger, clicked=False, scope="selected", ids=ids,
                                   structure=False)
                elif (await ctx.blocking(autoorg.should_tidy, adapter, store)
                      and not await ctx.blocking(store.proposal, tree)):  # never under a proposal being reviewed
                    await run_tree(project, hub, tree, trigger="periodic", clicked=False, scope="unfiled")
            except OrganiseError:
                pass  # busy or stopped: the next look tries again

    def _ready(adapter, queued: dict) -> tuple[list[str], str]:
        """The queued items that may be organised now: there, not busy, with a title or some text."""
        if not queued:
            return [], ""
        items = {i.id: i for i in adapter.list_items()}
        now, ready, trigger = autoorg._now(), [], ""
        for item_id, (why, at) in list(queued.items()):
            item = items.get(item_id)
            if item is None:
                queued.pop(item_id, None)
                continue
            if item.busy:
                continue
            if item.untitled and not item.text.strip() and now - at < NEW_WAIT:
                continue
            ready.append(item_id)
            trigger = trigger or why
        return ready, trigger or "manual"

    async def tick() -> None:
        """One pass over the projects this server has opened."""
        for name in list(ctx.hubs):
            try:
                _, project, hub = ctx.open_named(name)
                await look(name, project, hub)
            except (Exception, SystemExit):
                traceback.print_exc()

    runtime.tick = tick

    async def worker() -> None:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(runtime.wake.wait(), POLL)
            runtime.wake.clear()  # preserve any further wake-up arriving during tick()
            if ctx.maintenance.get("setup") or ctx.maintenance.get("moving"):
                continue
            await tick()

    async def started() -> None:
        runtime.loop = asyncio.get_running_loop()
        runtime.wake = asyncio.Event()
        runtime.task = asyncio.create_task(worker())

    async def stopping() -> None:
        if runtime.task is not None:
            runtime.task.cancel()

    ctx.startup_hooks.append(started)
    ctx.shutdown_hooks.append(stopping)

    # --- routes -------------------------------------------------------------------------------------------

    async def overview(project, hub) -> dict:
        store = autoorg.Store.of(project)
        settings = await ctx.blocking(store.settings)
        _, choice, ai = await ai_state()
        trees, status, pending, inbox, last = {}, {}, {}, {}, {}
        for tree in autoorg.TREES:
            adapter = adapter_for(ctx, project, hub, tree)
            trees[tree] = {**settings["trees"][tree], "available": adapter.available, "label": autoorg.LABELS[tree]}
            shown = runtime.state_of(project.root, tree)
            status[tree] = {k: shown[k] for k in ("running", "done", "total", "phase", "trigger", "waiting")}
            proposal = await ctx.blocking(store.proposal, tree)
            pending[tree] = {"id": proposal["id"], "count": proposal.get("count", 0),
                             **({"guard": proposal["guard"]} if proposal.get("guard") else {})} if proposal else None
            inbox[tree] = await ctx.blocking(autoorg.unfiled_count, adapter) if adapter.available else 0
            batches = await ctx.blocking(store.batches, tree)
            last[tree] = autoorg.summary(batches[-1]) if batches else None
            if last[tree]:
                last[tree]["batch"] = last[tree]["id"]
        shown_ai = {"ready": bool(ai.get("ready")), "reason": ai.get("reason")}
        if levels := manual_efforts(choice, ai, settings):
            shown_ai.update(app_efforts=list(levels), effort=choice.variant)
        return {"trees": trees, "rules_only": settings["rules_only"],
                "rules_only_effective": rules_only(settings, ai), "min_unfiled": settings["min_unfiled"],
                "disclosure": autoorg.DISCLOSURE, "ai": shown_ai,
                "status": status, "pending": pending, "inbox": inbox, "last": last}

    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        return await overview(project, hub)

    @ctx.api
    async def change_settings(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        trees = data.get("trees")
        if isinstance(trees, dict) and any(isinstance(t, dict) and "mode" in t for t in trees.values()):
            ctx.here_only(request)  # 자동 moves and renames with nobody watching: this PC decides the mode
        await call(autoorg.Store.of(project).change_settings, data)
        return await overview(project, hub)

    @ctx.api
    async def start(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        scope = data.get("scope", "unfiled")
        if scope not in ("selected", "unfiled", "all", "folder"):
            raise ctx.ApiError(400, "scope 는 selected, unfiled, all, folder 중 하나입니다.")
        ids = data.get("ids") or []
        if not (isinstance(ids, list) and len(ids) <= 500 and all(isinstance(i, str) for i in ids)):
            raise ctx.ApiError(400, "ids: 문자열 목록이어야 합니다.")
        folder = data.get("folder")
        if folder is not None and not isinstance(folder, str):
            raise ctx.ApiError(400, "folder: 폴더 id 여야 합니다.")
        bootstrap = ctx.boolean(data, "bootstrap", False)
        structure = data.get("structure")
        if structure is not None and not isinstance(structure, bool):
            raise ctx.ApiError(400, "structure 는 true 또는 false 입니다.")
        store = autoorg.Store.of(project)
        settings = await ctx.blocking(store.settings)
        # Validate before accepting the job. The override is local to this click and cannot
        # be forwarded to another connection if the default changes while the job starts.
        manual_ai = None
        effort = data.get("effort")
        if effort is not None:
            _, choice, ai = await ai_state()
            if effort not in manual_efforts(choice, ai, settings):
                raise ctx.ApiError(400, "현재 정리 설정에서 사용할 수 없는 추론 강도입니다.")
            try:
                manual_ai = (backends.app_pick(choice, effort=effort), ai)
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc)) from None
        if runtime.state_of(project.root, tree)["running"] or autoorg.running(store.dir, tree):
            raise ctx.ApiError(409, "이 목록은 이미 정리 중입니다.", "busy")
        if not adapter_for(ctx, project, hub, tree).available:
            raise ctx.ApiError(409, "이 목록은 아직 정리할 수 없습니다.", "unavailable")
        # The person pressed it: 끔 still lets them run it once, as a proposal; 제안만 proposes; 자동 applies.
        review_only = settings["trees"][tree]["mode"] != "auto"
        status = runtime.state_of(project.root, tree)
        status.update(running=True, phase="읽는 중", done=0, total=0, trigger="bootstrap" if bootstrap else "manual")

        async def job():
            try:
                await run_tree(project, hub, tree, trigger="manual", clicked=True, review_only=review_only, manual_ai=manual_ai,
                               scope=scope, ids=ids, folder=folder, bootstrap=bootstrap, structure=structure,
                               mode=settings["trees"][tree]["mode"] if not review_only else "suggest")
            except OrganiseError as exc:
                status["error"] = exc.message
            except Exception:
                traceback.print_exc()
                status["error"] = "정리하지 못했습니다."
            finally:
                status.update(running=False)

        with apps.clicked():
            asyncio.create_task(job())
        return {"started": True}, 202

    @ctx.api
    async def cancel(request):
        _, project, _ = ctx.open_project(request)
        status = runtime.state_of(project.root, tree_of(request))
        if status["running"]:
            status["cancel"] = True
            return {"cancelled": True}
        return {"cancelled": False}

    @ctx.api
    async def proposal(request):
        _, project, _ = ctx.open_project(request)
        found = await ctx.blocking(autoorg.Store.of(project).proposal, tree_of(request))
        if not found:
            raise ctx.ApiError(404, "기다리는 제안이 없습니다.", "none")
        return {k: v for k, v in found.items() if k != "ops"}

    @ctx.api
    async def apply_proposal(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        pid = ctx.string(data, "id", 40)
        ops = data.get("ops")
        if ops is not None and not (isinstance(ops, list) and len(ops) <= 2000 and all(isinstance(o, str) for o in ops)):
            raise ctx.ApiError(400, "ops: 작업 id 목록이거나 null 이어야 합니다.")
        store = autoorg.Store.of(project)
        if tree == "chats":
            adapter = adapter_for(ctx, project, hub, tree)
            try:
                return autoorg.apply_proposal(adapter, store, pid, ops)
            except OrganiseError as exc:
                raise refused(exc) from None
        adapter = adapter_for(ctx, project, hub, tree)
        try:
            return await gate(hub, tree, project, autoorg.apply_proposal, adapter, store, pid, ops, stepwise=True)
        except OrganiseError as exc:
            raise refused(exc) from None

    @ctx.api
    async def dismiss(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        return {"dismissed": await ctx.blocking(autoorg.dismiss, autoorg.Store.of(project), tree_of(request),
                                                ctx.string(data, "id", 40))}

    @ctx.api
    async def log(request):
        _, project, _ = ctx.open_project(request)
        batches = await ctx.blocking(autoorg.Store.of(project).batches, tree_of(request))
        return {"batches": [autoorg.summary(b) for b in reversed(batches)]}

    @ctx.api
    async def log_one(request):
        _, project, _ = ctx.open_project(request)
        found = await ctx.blocking(autoorg.Store.of(project).batch, tree_of(request), request.path_params["batch"])
        if not found:
            raise ctx.ApiError(404, "정리 기록을 찾을 수 없습니다.", "not_found")
        return {**autoorg.summary(found), "ops": [{k: o.get(k) for k in ("kind", "text", "reason", "state")}
                                                  for o in found.get("ops", [])],
                "failed_items": found.get("failed", []), "skipped_items": found.get("skipped", [])}

    @ctx.api
    async def undo(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        batch = ctx.string(data, "batch", 40)
        store = autoorg.Store.of(project)
        if autoorg.running(store.dir, tree):
            raise ctx.ApiError(409, "정리 중에는 되돌릴 수 없습니다. 끝난 뒤 다시 하세요.", "busy")
        adapter = adapter_for(ctx, project, hub, tree)
        try:
            with autoorg.tree_lock(store.dir, tree):
                if tree == "chats":
                    return autoorg.undo(adapter, store, batch)
                return await gate(hub, tree, project, autoorg.undo, adapter, store, batch)
        except OrganiseError as exc:
            raise refused(exc) from None

    @ctx.api
    async def marks(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        adapter = adapter_for(ctx, project, hub, tree)
        if not adapter.available:
            return {"folders": {}, "items": {}, "inbox": 0}
        return await call(autoorg.marks, adapter, autoorg.Store.of(project))

    @ctx.api
    async def why(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        item = request.query_params.get("item", "")
        found = await call(autoorg.why, adapter_for(ctx, project, hub, tree), autoorg.Store.of(project), item)
        return {"why": found}

    @ctx.api
    async def lock_items(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        ids = data.get("ids")
        if not (isinstance(ids, list) and 1 <= len(ids) <= 500 and all(isinstance(i, str) for i in ids)):
            raise ctx.ApiError(400, "ids: 1~500개의 id 목록이어야 합니다.")
        locked = ctx.boolean(data, "locked", True)
        adapter = adapter_for(ctx, project, hub, tree)
        items = {i.id: i for i in await ctx.blocking(adapter.list_items)}
        keys = [items[i].key if i in items else i for i in ids]
        await call(autoorg.set_locked, autoorg.Store.of(project), tree, keys, locked)
        return {"locked": ids if locked else []}

    @ctx.api
    async def folder_mark(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        fid = ctx.string(data, "id", 400)
        folders = {f.id for f in await ctx.blocking(adapter_for(ctx, project, hub, tree).list_folders)}
        if fid not in folders:
            raise ctx.ApiError(404, "폴더를 찾을 수 없습니다.", "not_found")
        excluded = data.get("excluded")
        managed = data.get("managed")
        if excluded is not None and not isinstance(excluded, bool) or managed is not None and not isinstance(managed, bool):
            raise ctx.ApiError(400, "excluded, managed 는 true 또는 false 입니다.")
        return await call(autoorg.set_folder, autoorg.Store.of(project), tree, fid, excluded, managed)

    @ctx.api
    async def propose_structure(request):
        """폴더 구조 다시 짜기: `{depth, granularity, split, model}` → the preview (organizer.view_of)."""
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        depth, grain = data.get("depth", organizer.DEPTH), data.get("granularity", 2)
        if type(depth) is not int or type(grain) is not int:
            raise ctx.ApiError(400, "depth, granularity 는 정수입니다.")
        split = data.get("split") or []
        if not (isinstance(split, list) and len(split) <= 50 and all(isinstance(p, str) and len(p) <= 400 for p in split)):
            raise ctx.ApiError(400, "split: 폴더 경로 목록이어야 합니다.")
        adapter = adapter_for(ctx, project, hub, tree)
        if not adapter.available:
            raise ctx.ApiError(409, "이 목록은 아직 정리할 수 없습니다.", "unavailable")
        store = autoorg.Store.of(project)
        settings = await ctx.blocking(store.settings)
        ask = label = None
        if ctx.boolean(data, "model", True):
            _, choice, ai = await ai_state()
            runtime.loop = runtime.loop or asyncio.get_running_loop()
            with apps.clicked():
                ask, label = model_for(choice, ai, settings, True, [])
        return await call(organizer.structure, adapter, store, depth=depth, granularity=grain, split=split,
                          ask=ask, model_label=label)

    @ctx.api
    async def apply_structure(request):
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        sid = ctx.string(data, "id", 40)
        edits = {k: data.get(k) for k in ("skip", "skip_folders", "rename", "merge", "include_hand")}
        store = autoorg.Store.of(project)
        adapter = adapter_for(ctx, project, hub, tree)
        try:
            if tree == "chats":  # the chat store changes on the loop
                return organizer.apply_structure(adapter, store, sid, edits)
            return await gate(hub, tree, project, organizer.apply_structure, adapter, store, sid, edits, stepwise=True)
        except OrganiseError as exc:
            raise refused(exc) from None

    @ctx.api
    async def pin(request):
        """`{"id", "by": "host"|"class"|"path", "folder"?}` makes a rule; `{"by", "value", "remove": true}` drops one."""
        _, project, hub = ctx.open_project(request)
        tree = tree_of(request)
        data = await ctx.body(request)
        by = ctx.string(data, "by", 10)
        if by not in ("host", "class", "path"):
            raise ctx.ApiError(400, "by 는 host, class, path 중 하나입니다.")
        store = autoorg.Store.of(project)
        if ctx.boolean(data, "remove", False):
            return {"removed": await call(autoorg.drop_pin, store, tree, by, ctx.string(data, "value", 1000))}
        folder = data.get("folder")
        if folder is not None and not isinstance(folder, str):
            raise ctx.ApiError(400, "folder: 폴더 id 여야 합니다.")
        adapter = adapter_for(ctx, project, hub, tree)
        return {"rule": await call(autoorg.set_pin, adapter, store, ctx.string(data, "id", 400), by, folder)}

    base = ctx.base + "/autoorg"
    tree = base + "/{tree}"
    return [Route(base, show, methods=["GET"]), Route(base + "/settings", change_settings, methods=["PATCH"]),
            Route(tree + "/run", start, methods=["POST"]), Route(tree + "/cancel", cancel, methods=["POST"]),
            Route(tree + "/proposal", proposal, methods=["GET"]),
            Route(tree + "/proposal/apply", apply_proposal, methods=["POST"]),
            Route(tree + "/proposal/dismiss", dismiss, methods=["POST"]),
            Route(tree + "/log", log, methods=["GET"]), Route(tree + "/log/{batch}", log_one, methods=["GET"]),
            Route(tree + "/undo", undo, methods=["POST"]), Route(tree + "/marks", marks, methods=["GET"]),
            Route(tree + "/why", why, methods=["GET"]), Route(tree + "/lock", lock_items, methods=["POST"]),
            Route(tree + "/folder", folder_mark, methods=["POST"]), Route(tree + "/pin", pin, methods=["POST"]),
            Route(tree + "/structure", propose_structure, methods=["POST"]),
            Route(tree + "/structure/apply", apply_structure, methods=["POST"])]
