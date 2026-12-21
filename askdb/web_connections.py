"""설정 › AI 연결 with several connections at once (docs/design-multi-ai.md, piece 2): the cards, the per-connection
settings, the optional '확인하기', the models of one connection, and what `web.ask` asks of the registry: which
connection a question uses, '자동 전환' when a start fails, and the marks a real use leaves.

No connection needs a test before it is used: a found and agreed connection is usable at once; a check runs only
when the person asks for it. A connection that cannot be used is refused with its reason, never replaced, unless
the person turned '자동 전환' on (then only by a connection that is on, agreed to and usable)."""
from __future__ import annotations

import asyncio
import os
import time
import traceback

from . import apps, backends, connections, model_switch

KINDS_SHOWN = ("opencode", "claude_code", "codex", "direct", "claude_api")  # the order of the cards


def settings_now() -> dict:
    """The settings as saved, read at most every half second (each queue decision asks for the numbers)."""
    path = backends.settings_path()
    try:
        stamp = (str(path), os.stat(path).st_mtime_ns)
    except OSError:
        stamp = (str(path), None)
    if _cache.get("stamp") != stamp or time.monotonic() - _cache.get("at", 0) > 0.5:
        _cache.update(stamp=stamp, at=time.monotonic(), settings=backends.load_settings()[0])
    return _cache["settings"]


_cache: dict = {}


def forget() -> None:
    _cache.clear()


def total() -> int:
    return connections.max_runs(settings_now())


def limit(id) -> int:
    return connections.limit_of(settings_now(), id) if id in backends.BACKENDS else total()


def backoff(id) -> float | None:
    return connections.backoff_until(id) if id in backends.BACKENDS else None


# --- which connection a question uses ------------------------------------------------------------------

def wanted(node: dict, data: dict | None = None) -> dict | None:
    """The connection named for this question (the request's, else the chat's), or None: the default."""
    data = data or {}
    if data.get("connection"):
        return {"connection": data["connection"], "model": data.get("model") or None, "effort": data.get("effort") or None}
    if node.get("connection"):
        return {"connection": node["connection"], "model": node.get("model") or None, "effort": node.get("effort") or None}
    return None


def check_wanted(data: dict) -> None:
    for key, pattern in (("connection", None), ("model", backends.MODEL_ID), ("effort", backends.EFFORT_ID)):
        value = data.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or (pattern is None and value not in backends.BACKENDS) or (
                pattern is not None and not pattern.fullmatch(value)):
            raise ValueError(f"{key}: 값이 잘못됐습니다.")


def pick(settings: dict, project, want: dict, file_error=None):
    """(choice, status) of the named connection, or raises `connections.ConnectionUnavailable` with the
    refusal; with '자동 전환' on, a connection that cannot be used now gives way to the next usable one and
    the status says `switched_from`."""
    result = connections.resolve(settings, project, "chat", request=want, file_error=file_error)
    if result.ok:
        return result.choice, backends.status_of(settings, result.choice, file_error)
    if model_switch.steps(settings) is not None:
        current = connections.choice_for(settings, want["connection"], want.get("model"))
        reason = result.refusal["reason"]
        choice = model_switch.choose(settings, project, [current], reason)
        if choice:
            state = backends.status_of(settings, choice, file_error)
            if state["ready"]:
                return choice, {**state, "switched_from": model_switch.switched(settings, current, reason)}
        raise connections.ConnectionUnavailable(result.refusal)
    for other in connections.fallbacks(settings, project, "chat", [want["connection"]]):
        choice = connections.choice_for(settings, other)
        state = backends.status_of(settings, choice, file_error)
        if state["ready"]:
            return choice, {**state, "switched_from": {"id": want["connection"],
                                                       "label": connections.display_name(settings, want["connection"]),
                                                       "reason": result.refusal["reason"]}}
    raise connections.ConnectionUnavailable(result.refusal)


def purpose_default(settings: dict, project, file_error=None):
    """The chat purpose of 용도별 연결 when it names a connection other than the default: (choice, status)."""
    pick_ = connections.purpose_pick(settings, "chat")
    if not pick_ or (pick_["connection"] == connections.default_id(settings) and not (pick_["model"] or pick_["effort"])):
        return None
    return pick(settings, project, pick_, file_error)


def failed_start(found, error: str | None, queries: list) -> bool:
    """A run that may go on another connection: nothing came back, no query ran, and it did not end by a stop."""
    return found is None and bool(error) and not queries


def next_connection(settings: dict, project, tried: list, error: str | None, purpose="click", pictures=0):
    """The connection '자동 전환' moves a failed start to, or None (off, or none left)."""
    if model_switch.steps(settings) is not None:
        return model_switch.choose(settings, project, tried, error, unattended=purpose != "click", pictures=pictures)
    if purpose != "click":
        return None
    for other in connections.fallbacks(settings, project, "chat", [c.backend for c in tried]):
        candidate = connections.choice_for(settings, other)
        if pictures and model_switch.reason_blocked(settings, project, {"enabled": True}, candidate, pictures=pictures):
            continue
        return candidate
    return None


def note(choice, found, error: str | None, seconds: float, stopped: bool) -> None:
    """The marks a run leaves on its connection: checked on a pass, the reason and fix on a failure, a back-off
    on a rate limit, the counters."""
    id = getattr(choice, "connection", None) or getattr(choice, "backend", None)
    if id is None or stopped:
        return
    ok = found is not None and not error
    tokens_in = getattr(found, "input_tokens", 0) or 0
    tokens_out = getattr(found, "output_tokens", 0) or 0
    try:
        connections.note_use(id, ok, error, tokens_in, tokens_out, seconds)
        if not ok and connections.rate_limited(error):
            connections.back_off(id)
        if ok:
            connections.record_time(id, choice.model, seconds)
    except Exception:  # the answer is never lost to a counter
        traceback.print_exc()


# --- the screens ---------------------------------------------------------------------------------------

def overview(project=None) -> dict:
    settings, file_error = backends.load_settings()
    ids = [i for i in KINDS_SHOWN if i in backends.BACKENDS] + [i for i in backends.BACKENDS if i not in KINDS_SHOWN]
    cards = [connections.card(settings, i, project, file_error) for i in ids]
    for c in cards:
        c["checking"] = bool(_checks.get(c["connection"], {}).get("running"))
    cards.sort(key=lambda c: (not c["default"], not c["enabled"], c["order"]))
    runs = settings.get("runs") or connections.check_runs(None)
    purposes = {name: connections.purpose_pick(settings, name) for name in connections.PURPOSES}
    return {"connections": cards, "default": connections.default_id(settings), "max_runs": connections.max_runs(settings),
            "max_runs_most": connections.MOST_ASKS, "max_runs_env": bool(os.environ.get("ASKDB_MAX_ASKS")),
            "auto_switch": bool(runs["auto_switch"]), "order": connections.run_order(settings),
            "model_order": model_switch.display(settings, project), "switch_reasons": model_switch.REASONS,
            "purposes": purposes, "purpose_labels": dict(connections.PURPOSE_LABELS)}


_checks: dict = {}  # id -> {"running", "ok", "error", "steps", "task"}


def routes(ctx):
    from starlette.routing import Route

    from . import mcp_registration

    def known(request) -> str:
        id = request.path_params["id"]
        if id not in backends.BACKENDS:
            raise ctx.ApiError(404, "없는 연결입니다.", "not_found")
        return id

    def runs_view() -> dict:
        queue = ctx.slots
        return {"running": queue.held() if hasattr(queue, "held") else 0,
                "waiting": len(getattr(queue, "waiting", [])), "max": total()}

    def with_runs(view: dict) -> dict:
        queue = ctx.slots
        for c in view["connections"]:
            if hasattr(queue, "counts"):
                c.update(queue.counts(c["connection"]))
        return {**view, "runs": runs_view()}

    def changed() -> None:
        forget()
        if hasattr(ctx.slots, "poke"):
            ctx.slots.poke()  # more places, a lower limit: the queue looks again

    @ctx.api
    async def show(request):
        return with_runs(await ctx.blocking(overview))

    @ctx.api
    async def update_one(request):
        id = known(request)
        data = await ctx.body(request)
        allowed_keys = {"enabled", "name", "limit", "default", "model", "effort"}
        if not isinstance(data, dict) or set(data) - allowed_keys:
            raise ctx.ApiError(400, "바꿀 수 있는 값은 enabled, name, limit, default, model, effort 입니다.")
        changes: dict = {}
        item = {k: data[k] for k in ("enabled", "name", "limit") if k in data}
        if data.get("default") is True:
            if id in apps.ADAPTERS and (reason := apps.unavailable()):
                raise ctx.ApiError(409, reason, "blocked")
            changes["backend"] = id
            item["enabled"] = True
        if item:
            changes["connections"] = {id: item}
        if "model" in data or "effort" in data:
            if id == "claude_api" and "effort" in data:
                raise ctx.ApiError(400, "Claude API 연결에는 추론 강도가 없습니다.")
            section = {k: data[k] or None for k in ("model", "effort") if k in data and (k != "effort" or id in apps.ADAPTERS)}
            if id == "direct":
                if data.get("model"):
                    changes["direct"] = {"model": data["model"]}
            elif section:
                changes[id] = section
        try:
            await ctx.blocking(backends.update_settings, changes)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        except backends.BackendError as exc:
            raise ctx.ApiError(500, str(exc)) from None
        changed()
        view = with_runs(await ctx.blocking(overview))
        return {"connection": next(c for c in view["connections"] if c["connection"] == id)}

    @ctx.api
    async def update_all(request):
        data = await ctx.body(request)
        if not isinstance(data, dict) or set(data) - {"max_runs", "auto_switch", "order", "model_order", "purposes", "project"}:
            raise ctx.ApiError(400, "바꿀 수 있는 값은 max_runs, auto_switch, order, model_order, purposes 입니다.")
        changes: dict = {}
        runs = {k: data[v] for k, v in (("max", "max_runs"), ("auto_switch", "auto_switch"), ("order", "order")) if v in data}
        try:
            if "model_order" in data:
                runs["model_order"] = model_switch.check(data["model_order"])
                settings = await ctx.blocking(settings_now)
                owner = data.get("project")
                if owner is not None and (not isinstance(owner, str) or owner not in ctx.project_names()):
                    raise ValueError("프로젝트를 확인하세요.")
                project = ctx.open_named(owner)[1] if owner else None
                for step in runs["model_order"] or []:
                    allowed, reason = connections.allowed(settings, project, step["connection"])
                    if not allowed:
                        raise ValueError(reason)
            if runs:
                changes["runs"] = runs
            if "purposes" in data:
                changes["features"] = connections.set_purposes(data["purposes"])
            await ctx.blocking(backends.update_settings, changes)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        except backends.BackendError as exc:
            raise ctx.ApiError(500, str(exc)) from None
        changed()
        return with_runs(await ctx.blocking(overview))

    @ctx.api
    async def start_check(request):
        """'확인하기': the connection test of this connection, beside questions (it blocks none of them)."""
        id = known(request)
        held = _checks.get(id)
        if held and held.get("running"):
            raise ctx.ApiError(409, "이미 확인하는 중입니다.", "busy")
        settings, _ = await ctx.blocking(backends.load_settings)
        st = await ctx.blocking(connections.status, settings, id)
        if st["state"] in ("off", "blocked", "consent", "missing"):
            raise ctx.ApiError(409, st["reason"] or st["chip"], "not_ready")
        choice = connections.choice_for(settings, id)
        state = _checks[id] = {"running": True, "ok": None, "error": None, "steps": []}

        async def run() -> None:
            try:
                if id == "claude_api":
                    from . import agent

                    ok = await ctx.blocking(agent.credentials_ready)
                    state.update(ok=ok, error=None if ok else backends.NO_CREDENTIALS)
                else:
                    prove = backends.prove_app if id in apps.ADAPTERS else backends.prove
                    with apps.clicked():
                        result = await prove(choice, lambda steps: state.update(steps=steps))
                    failed = next((s for s in result["steps"] if s["state"] == "fail"), None)
                    reason = result.get("error") or (
                        f"{failed['code']} {failed['label']}: {failed.get('hint') or failed.get('detail')}" if failed else None)
                    state.update(ok=bool(result["ok"]), error=None if result["ok"] else reason or "확인을 통과하지 못했습니다.")
            except backends.BackendError as exc:
                state.update(ok=False, error=str(exc))
            except asyncio.CancelledError:
                state.update(ok=False, error="중지했습니다.")
                raise
            except Exception as exc:
                traceback.print_exc()
                state.update(ok=False, error=f"내부 오류: {type(exc).__name__}")
            finally:
                state["running"] = False
                if state["ok"] is not None and state["error"] != "중지했습니다.":
                    await ctx.blocking(connections.note_checked, id, bool(state["ok"]), state["error"])
                changed()

        state["task"] = asyncio.create_task(run())
        return {"checking": True}, 202

    @ctx.api
    async def show_check(request):
        id = known(request)
        held = _checks.get(id) or {"running": False, "ok": None, "error": None, "steps": []}
        return {k: held.get(k) for k in ("running", "ok", "error", "steps")}

    @ctx.api
    async def list_models(request):
        id = known(request)
        settings, _ = await ctx.blocking(backends.load_settings)
        choice = connections.choice_for(settings, id)
        return await backends.catalog(refresh=request.query_params.get("refresh") == "1", choice=choice)

    @ctx.api
    async def passing(request):
        _, project, _ = ctx.open_project(request)
        return {"steps": await ctx.blocking(model_switch.passing, settings_now(), project)}

    async def stop_checks() -> None:
        tasks = [held["task"] for held in _checks.values() if held.get("task") and not held["task"].done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    ctx.shutdown_hooks.append(stop_checks)
    return [*mcp_registration.routes(ctx), Route(ctx.base + "/model-fallbacks", passing, methods=["GET"]),
            Route("/api/connections", show, methods=["GET"]),
            Route("/api/connections", update_all, methods=["PUT"]),
            Route("/api/connections/{id}", update_one, methods=["PATCH"]),
            Route("/api/connections/{id}/check", start_check, methods=["POST"]),
            Route("/api/connections/{id}/check", show_check, methods=["GET"]),
            Route("/api/connections/{id}/models", list_models, methods=["GET"])]

