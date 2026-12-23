"""Web server: the scheduled jobs of the 에이전트 menu (contract docs/agent-contract.md, Phase 1). `ctx` is built by
`web.create_app`; `ctx.sched` is the engine the 작업 panel reads."""
from __future__ import annotations

import asyncio
import contextlib
import functools

from starlette.routing import Route

from . import (apps, backends, connections, peer_copy, sched, sched_model, sched_run, sched_when, sched_wiki,
               subwork, wiki)

SUMMARY = ("id", "job", "run", "page", "title", "op", "why", "created")


def routes(ctx) -> list:
    engine = sched_run.Engine(ctx)
    ctx.sched = engine
    clock: list = []

    async def started() -> None:
        engine.recover()
        clock.append(asyncio.create_task(engine.clock()))

    async def stopping() -> None:
        for task in clock:
            task.cancel()
        await engine.shutdown()

    ctx.attention_hooks = []  # fn() -> more 확인할 것 items, appended by the later `web_*` modules
    ctx.project_attention_hooks = []  # fn(project) -> more of the open project's
    ctx.startup_hooks.append(started)
    ctx.shutdown_hooks.append(stopping)
    ctx.activity_hooks.append(lambda: [{"kind": "sched", "project": e.name, "text": f"예약 작업 실행 중: {e.title}"}
                                       for e in engine.listing() if e.executing])

    def api(handler):
        @functools.wraps(handler)
        async def refused(request):
            try:
                return await handler(request)
            except sched.SchedError as exc:
                raise ctx.ApiError(exc.status, exc.message, exc.code) from None
            except wiki.WikiError as exc:
                raise ctx.ApiError(getattr(exc, "status", 400), str(exc), getattr(exc, "code", "bad_request")) from None
        return ctx.api(refused)

    def found(request):
        """(name, project, hub, job) of a route with `{jid}`."""
        name, project, hub = ctx.open_project(request)
        return name, project, hub, sched.get(project, request.path_params["jid"])

    def chat_folders(name, project):
        store = sched_run.chat_store(project, ctx.hubs[name])
        return sched_run.chat_folders(store)

    def target_input(name, project, data):
        target = data.get("target") if isinstance(data, dict) else None
        if isinstance(target, dict) and target.get("chat_folder_id") is not None:
            folder = next((row for row in chat_folders(name, project) if row["id"] == target["chat_folder_id"]), None)
            if not folder:
                raise sched.SchedError("저장할 대화 폴더를 찾을 수 없습니다. 폴더를 다시 선택하세요.")
            target["chat_folder"] = folder["title"]
        return data

    def view(name, project, job, paths=None) -> dict:
        result = engine.view(name, project, job)
        if fid := job["target"].get("chat_folder_id"):
            if paths is None:
                paths = {f["id"]: f["path"] for f in chat_folders(name, project)}
            result["status"]["chat_path"] = paths.get(fid)
            if fid not in paths and not result["status"]["reason"]:
                result["status"]["reason"] = "저장할 대화 폴더가 없습니다. 설정에서 다시 선택하세요."
        return result

    def schedule_from_now(project, job) -> None:
        due = sched_when.next_due(job["when"], sched_when.now()) if job["when"]["every"] != "off" else None
        sched.update_state(project, job["id"], next_due=due and sched_when.stamp(due), catching=False)

    def kinds() -> list[dict]:
        ready = [{"id": key, "label": kind.label, "ready": True, "reason": None} for key, kind in sched.KINDS.items()]
        return ready + [{"id": key, "label": label, "ready": False, "reason": "다음 버전에서 쓸 수 있습니다."}
                        for key, label in sched.NOT_YET.items() if key not in sched.KINDS]

    @api
    async def listing(request):
        name, project, _ = ctx.open_project(request)
        jobs = sched.jobs(project)[:sched.PAGE]
        paths = ({f["id"]: f["path"] for f in chat_folders(name, project)}
                 if any(j["target"].get("chat_folder_id") for j in jobs) else {})
        return {"jobs": [view(name, project, job, paths) for job in jobs], "note": sched_run.NOTE,
                "local_time": sched_when.now().astimezone().isoformat(timespec="seconds"),
                "kinds": kinds(), "defaults": {"budget": sched.BUDGET, "target_wiki": sched.TARGET_WIKI,
                                               "target_chat": sched.TARGET_CHAT},
                "limits": {"instruction": sched.INSTRUCTION_MOST}}

    def subscriptions(project) -> list[dict]:
        try:
            return peer_copy.options(project)
        except peer_copy.SubError:
            return []

    def connection_rows(project) -> list[dict]:
        settings, _ = backends.load_settings()
        out = []
        for id_ in connections.enabled_ids(settings):
            state = connections.status(settings, id_, project=project)
            ready, reason = state["ready"], state["reason"]
            if state["app"]:
                try:
                    sched_model.check_app(id_)
                except (sched_model.Refused, sched_model.Limited) as exc:
                    ready, reason = False, str(exc)
            out.append({"id": id_, "name": state["name"], "ready": ready, "app": state["app"], "reason": reason})
        return out

    def connection_options(project):
        rows = connection_rows(project)
        try:
            default = sched_model.resolve(project, {})
        except (sched_model.Refused, sched_model.Limited) as exc:
            return rows, {"name": "기본 연결", "ready": False, "reason": str(exc)}
        return rows, next((row for row in rows if row["id"] == default.backend), None)

    @api
    async def options(request):
        name, project, _ = ctx.open_project(request)
        rows, default = await ctx.blocking(connection_options, project)
        names = [s["name"] for s in project.load().get("sources", [])
                 if isinstance(s, dict) and s.get("name") not in (None, wiki.SOURCE)]
        return {"sources": [{"name": n, "label": n} for n in names], "wiki_folders": sched_wiki.folders(project),
                "connections": rows, "default_connection": default, "chat_folders": chat_folders(name, project),
                "subs": subscriptions(project)}

    @api
    async def create(request):
        name, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        job = sched.add(project, target_input(name, project, data))
        schedule_from_now(project, job)
        return {"job": view(name, project, job)}, 201

    @api
    async def show(request):
        name, project, _, job = found(request)
        return {"job": view(name, project, job),
                "runs": [{**run, "started": sched_when.aware(run["started"]), "ended": sched_when.aware(run["ended"])}
                         for run in sched.runs(project, job["id"])[:sched.RUNS_KEPT]],
                "proposals": [summary(project, p) for p in sched.proposals(project, job["id"])[:sched.PAGE]]}

    def summary(project, item) -> dict:
        return {**{key: item[key] for key in SUMMARY}, "stale": sched_wiki.stale(project, item)}

    @api
    async def change(request):
        name, project, _, job = found(request)
        data = await ctx.body(request)
        old, new = sched.change(project, job["id"], target_input(name, project, data))
        reschedule = old["when"] != new["when"] or old["enabled"] != new["enabled"]
        entry = engine.entries.get((name, job["id"]))
        if data.get("enabled") is True:  # also ends 멈춤
            reschedule = reschedule or bool(sched.state_of(project, new["id"])["paused"])
            sched.update_state(project, new["id"], paused=None, blocked=None, fails=0)
        elif data:
            sched.update_state(project, new["id"], blocked=None)
        if reschedule:
            schedule_from_now(project, new)
        if reschedule and entry and not entry.executing and entry.trigger != "manual":
            await engine.stop(name, job["id"])
        return {"job": view(name, project, new)}

    @api
    async def remove(request):
        name, project, _, job = found(request)
        await engine.stop(name, job["id"])
        sched.remove(project, job["id"])
        return {"ok": True}

    @api
    async def run_now(request):
        name, project, _, job = found(request)
        if (name, job["id"]) in engine.entries:
            raise ctx.ApiError(409, "이미 실행 중입니다.", "running")
        try:
            sched_model.resolve(project, job)
        except sched_model.Refused as exc:
            engine.record_attempt(project, job, "manual", "blocked", str(exc))
            raise ctx.ApiError(409, str(exc), "connection_unavailable") from None
        except sched_model.Limited as exc:
            engine.record_attempt(project, job, "manual", "limit", str(exc))
            raise ctx.ApiError(409, str(exc), "limit") from None
        return {"run": engine.start(name, job["id"], "manual")}, 202

    @api
    async def stop(request):
        name, _, _, job = found(request)
        await engine.stop(name, job["id"])
        return {"ok": True}

    @api
    async def reclaim(request):
        _, project, hub, job = found(request)
        data = await ctx.body(request)
        async with hub.edit:
            sched_wiki.reclaim(project, job, data.get("page"))
        return {"ok": True}

    @api
    async def show_proposal(request):
        _, project, _, job = found(request)
        item = sched.proposal(project, job["id"], request.path_params["pid"])
        return {**summary(project, item), "before": item["before"], "after": item["after"],
                "base_sha": item["base_sha"]}

    async def applied(project, hub, job, pid, text=None) -> str:
        async with hub.edit:
            return sched_wiki.apply_proposal(project, job, pid, text)

    async def reindex(project, hub) -> None:
        if catch_up := getattr(ctx, "catch_up_wiki", None):
            with contextlib.suppress(Exception):
                await catch_up(project, hub)

    @api
    async def apply(request):
        _, project, hub, job = found(request)
        data = await ctx.body(request)
        page = await applied(project, hub, job, request.path_params["pid"], data.get("text"))
        await reindex(project, hub)
        return {"ok": True, "page": page}

    @api
    async def discard(request):
        _, project, _, job = found(request)
        sched.drop_proposal(project, job["id"], request.path_params["pid"])
        return {"ok": True}

    @api
    async def apply_all(request):
        _, project, hub, job = found(request)
        done, failed = 0, []
        for item in sched.proposals(project, job["id"]):
            try:
                await applied(project, hub, job, item["id"])
                done += 1
            except (sched.SchedError, wiki.WikiError) as exc:
                failed.append({"id": item["id"], "page": item["page"], "reason": str(exc)})
        if done:
            await reindex(project, hub)
        return {"applied": done, "failed": failed}

    @api
    async def undo(request):
        name, project, hub, job = found(request)
        record = sched.run_of(project, job["id"], request.path_params["rid"])
        if (name, job["id"]) in engine.entries:
            raise ctx.ApiError(409, "실행 중에는 되돌릴 수 없습니다.", "running")
        if record.get("undone") or not record.get("can_undo"):
            raise ctx.ApiError(409, "되돌릴 것이 없습니다.", "nothing_to_undo")
        async with hub.edit:
            result = sched.KINDS[job["kind"]].undo(project, job, record["id"])
        sched.save_run(project, {**record, "undone": True, "can_undo": False})
        if result["restored"]:
            await reindex(project, hub)
        return result

    @api
    async def show_settings(request):
        return sched.settings()

    @api
    async def put_settings(request):
        return sched.save_settings(await ctx.body(request))

    @api
    async def show_subwork(request):
        return subwork.settings_view()

    @api
    async def put_subwork(request):
        try:
            subwork.save_settings(await ctx.body(request))
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_request") from None
        return subwork.settings_view()

    def item(kind: str, text: str, ref: str) -> dict:
        return {"kind": kind, "text": text, "tab": "jobs", "ref": ref}

    @api
    async def attention(request):
        _, project, _ = ctx.open_project(request)
        items = [found for hook in ctx.attention_hooks for found in hook()]
        items += [found for hook in ctx.project_attention_hooks for found in hook(project)]
        count = len(items)
        for job in sched.jobs(project):
            state, jid = sched.state_of(project, job["id"]), job["id"]
            if waiting := len(sched.proposals(project, jid)):
                items.append(item("proposals", f"'{job['name']}' 제안 {waiting}개", jid))
                count += waiting
            last = state["last_run"]
            if job["enabled"] and (state["paused"] or state["blocked"]):
                word = "멈춤" if state["paused"] else "연결 불가"
                items.append(item("paused", f"'{job['name']}' {word}: {state['paused'] or state['blocked']}", jid))
                count += 1
            elif last and last["result"] in ("failed", "missed", "partial", "limit"):
                word = sched_run.WORDS[last["result"]]
                items.append(item("failed", f"'{job['name']}' 마지막 실행 · {word}", jid))
                count += 1
        return {"count": count, "items": items[:sched.PAGE]}

    base, one = ctx.base + "/sched", ctx.base + "/sched/{jid}"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base, listing), ("POST", base, create), ("GET", base + "/options", options),
        ("GET", one, show), ("PATCH", one, change), ("DELETE", one, remove),
        ("POST", one + "/run", run_now), ("POST", one + "/stop", stop), ("POST", one + "/reclaim", reclaim),
        ("POST", one + "/proposals/apply-all", apply_all),
        ("GET", one + "/proposals/{pid}", show_proposal), ("POST", one + "/proposals/{pid}/apply", apply),
        ("POST", one + "/proposals/{pid}/discard", discard), ("POST", one + "/runs/{rid}/undo", undo),
        ("GET", ctx.base + "/agent/attention", attention),
        ("GET", "/api/sched/settings", show_settings), ("PUT", "/api/sched/settings", put_settings),
        ("GET", "/api/subwork/settings", show_subwork), ("PUT", "/api/subwork/settings", put_subwork))]
