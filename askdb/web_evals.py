"""Web server: answer evaluation routes (design v07 §9). `ctx` is built by `web.create_app`."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import traceback

from starlette.routing import Route

from . import __version__, agent, app_usage, apps, autosync, backends, evals, web_wiki


def routes(ctx) -> list:
    # Evaluations of all projects together hold one question slot: people keep the others.
    turn = asyncio.Semaphore(1)
    read: dict = {}  # run file path -> (mtime_ns, size, summary)

    class Turn:
        async def __aenter__(self):
            await turn.acquire()
            try:
                await ctx.slots.acquire()
            except BaseException:
                turn.release()
                raise

        async def __aexit__(self, *exc):
            ctx.slots.release()
            turn.release()

    def refused(function, *args):
        try:
            return function(*args)
        except evals.CaseError as exc:
            raise ctx.ApiError(exc.status, exc.message, exc.code) from None

    def summaries(project, running: str | None) -> list[dict]:
        out = []
        for rid in evals.run_ids(project):
            if rid == running:  # shown as the running one
                continue
            path = evals.runs_dir(project) / f"{rid}.json"
            try:
                stat = path.stat()
            except OSError:
                continue
            held = read.get(path)
            if held is None or held[:2] != (stat.st_mtime_ns, stat.st_size):
                data = evals.read_run(project, rid)
                if data is None:
                    continue
                held = read[path] = (stat.st_mtime_ns, stat.st_size, evals.summary(data))
            out.append(held[2])
        return out

    def state_of(hub) -> dict | None:
        if not hub.eval.get("running"):
            return None
        return {key: hub.eval[key] for key in ("id", "done", "total", "case", "question", "phase", "started_at")}

    def listing(project, running: str | None) -> dict:
        sha = evals.sha_of(project)
        cases = evals.public_cases(evals.load_cases(project))
        runs = summaries(project, running)
        # Seconds one case is likely to take: from earlier runs, else from chat questions.
        taken = sorted(s for run in runs[:5] for s in run["seconds"] if s > 0)
        median = round((taken[(len(taken) - 1) // 2] + taken[len(taken) // 2]) / 2, 1) if taken else None
        return {"sha": sha, "cases": cases, "median": median,
                "runs": [{k: v for k, v in run.items() if k != "seconds"} for run in runs]}

    @ctx.api
    async def show(request):
        _, project, hub, store = ctx.open_store(request)
        # One moment for both: a run that ends while the files are read is still "running" here.
        running = state_of(hub)
        found = await ctx.blocking(listing, project, running and running["id"])
        if found["median"] is None:
            _, choice, _ = await ctx.blocking(backends.current)
            if choice.backend:
                taken = store.estimate(f"{choice.backend}|{choice.model or 'default'}") or {}
                found["median"] = taken.get("median")
        return {**found, "running": running}

    @ctx.api
    async def save(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        cases, sha = data.get("cases"), ctx.string(data, "sha", 64)
        async with hub.edit:
            sha = await ctx.blocking(refused, evals.save_cases, project, cases, sha)
            return {"sha": sha, "cases": evals.public_cases(await ctx.blocking(evals.load_cases, project))}

    @ctx.api
    async def gold(request):
        _, project, _ = ctx.open_project(request)
        if not project.warehouse.is_file():
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        records = await ctx.blocking(evals.check_gold, project)
        return {"records": [{**record, "id": str(record["id"])} for record in records]}

    # --- a run ------------------------------------------------------------------------------

    def mode_of(choice) -> str:
        adapter = backends.BACKENDS.get(choice.backend)
        if adapter is None:
            return "tool"
        key = backends.key_of(choice)
        return "text" if key and backends.text_marker(key).is_file() else "tool"

    def finish(project, state: dict, run: dict) -> None:
        if not state["running"]:
            return
        run["ended_at"] = dt.datetime.now().isoformat(timespec="seconds")
        try:
            evals.write_run(project, run)
        except Exception:  # a full disk: the project must not stay "evaluating" for ever
            traceback.print_exc()
        finally:
            state["running"] = False

    async def execute(project, state: dict, run: dict, cases: list[dict], choice) -> None:
        async def ask(case: dict, queries: list[str]):
            def enter(name: str, turn: int = 0) -> None:
                state["phase"] = name

            enter("starting")
            try:
                # No history, and nothing is written to a conversation.
                # One question a person started by hand may use an app connection; a batch may not.
                # Several only when the person switched "evals" on (app_usage); each then waits its turn.
                with apps.clicked() if len(cases) == 1 else apps.purpose("evals"):
                    answer, error = await ctx.answer(project, case["question"], [], choice, queries.append, enter)
            except (Exception, SystemExit) as exc:
                answer, error = None, agent.describe_error(exc)
            if asyncio.current_task().cancelling():  # what a stopped question raised is not its result
                raise asyncio.CancelledError
            if answer is not None:
                answer.catalog_given = run["mode"] == "text"
                run["model"] = answer.model or run["model"]
            return answer, error

        def on_record(record: dict) -> None:
            run["cases"].append(record)
            state["done"] += 1
            if state["done"] < len(cases):
                following = cases[state["done"]]
                state.update(case=following["id"], question=following["question"], phase="queued")
            evals.write_run(project, run)  # what is finished outlives a kill

        try:
            run["mode"] = await ctx.blocking(mode_of, choice)
            await evals.run_cases(project, cases, ask, on_record, Turn())
        except asyncio.CancelledError:
            run["cancelled"] = True
            raise
        except Exception:
            traceback.print_exc()
            run["cancelled"] = True
        finally:
            finish(project, state, run)

    @ctx.api
    async def start(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        wanted = data.get("cases")
        if wanted is not None and not (isinstance(wanted, list) and 0 < len(wanted) <= evals.MAX_CASES
                                       and all(isinstance(item, str) for item in wanted)):
            raise ctx.ApiError(400, "cases: 문항 id 목록이어야 합니다.")
        _, choice, ai = await ctx.blocking(backends.current)
        await autosync.yield_to_person(hub)  # an automatic sync gives way
        await web_wiki.past_index(hub)
        # No await from here to the task: two requests cannot both pass the checks.
        if hub.busy == "sync":
            raise ctx.ApiError(409, "동기화 중에는 평가할 수 없습니다.", "busy")
        if hub.edit.locked():
            raise ctx.ApiError(409, "다른 작업이 실행 중입니다.", "busy")
        if hub.eval.get("running"):
            raise ctx.ApiError(409, "이미 평가 중입니다.", "busy")
        if hub.wiki.get("running"):
            raise ctx.ApiError(409, "위키 만들기를 중지한 뒤 평가하세요.", "busy")
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 평가할 수 없습니다.", "busy")
        if not project.warehouse.is_file():
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        cases = evals.public_cases(evals.load_cases(project))
        if wanted is not None:
            cases = [case for case in cases if case["id"] in set(wanted)]
            if len(cases) != len(set(wanted)):
                raise ctx.ApiError(404, "없는 문항이 있습니다. 다시 불러오세요.", "not_found")
        if not cases:
            raise ctx.ApiError(400, "평가할 문항이 없습니다.", "no_cases")
        if len(cases) > evals.MAX_CASES:
            raise ctx.ApiError(400, f"문항은 {evals.MAX_CASES}개까지입니다.")
        if choice.backend in apps.ADAPTERS and len(cases) > 1:
            if reason := await ctx.blocking(app_usage.refusal, choice.backend, "evals"):
                raise ctx.ApiError(409, f"{reason} 또는 문항 하나만 고르세요.", "app_batch")
        label, model_label = backends.labels(choice)
        now = dt.datetime.now().isoformat(timespec="seconds")
        run = {"id": evals.new_run_id(project), "started_at": now, "ended_at": None, "askdb": __version__,
               "backend": label, "model": model_label, "mode": "tool",
               "synced_at": ctx.warehouse_state(project)["synced_at"], "cancelled": False, "cases": []}
        evals.write_run(project, run)
        state = {"running": True, "task": None, "id": run["id"], "done": 0, "total": len(cases),
                 "case": cases[0]["id"], "question": cases[0]["question"], "phase": "queued", "started_at": now}
        task = state["task"] = asyncio.create_task(execute(project, state, run, cases, choice))
        hub.eval = state

        def ended(done: asyncio.Task) -> None:  # a task cancelled before it first ran never entered its `try`
            if state["running"]:
                run["cancelled"] = run["cancelled"] or done.cancelled()
                finish(project, state, run)

        task.add_done_callback(ended)
        return {"id": run["id"]}, 202

    @ctx.api
    async def cancel(request):
        _, _, hub = ctx.open_project(request)
        state = hub.eval
        if not state.get("running"):
            return {"cancelled": False}
        if not state["task"].cancelling():  # once: a second cancel would interrupt the clean-up
            state["task"].cancel()
        await asyncio.wait([state["task"]], timeout=10)
        return {"cancelled": True}

    def stored(project, request) -> dict:
        rid = request.path_params["rid"]
        found = evals.read_run(project, rid) if evals.RUN_ID.fullmatch(rid) else None
        if found is None:
            raise ctx.ApiError(404, "평가 기록을 찾을 수 없습니다.", "not_found")
        return found

    @ctx.api
    async def show_run(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(stored, project, request)

    @ctx.api
    async def judge(request):
        _, project, hub = ctx.open_project(request)
        passed = (await ctx.body(request)).get("passed")
        if not isinstance(passed, bool):
            raise ctx.ApiError(400, "passed: true 또는 false 여야 합니다.")
        # No await from here on: the file is read and written back in one piece.
        run = stored(project, request)
        if hub.eval.get("running") and hub.eval["id"] == run["id"]:
            raise ctx.ApiError(409, "평가가 끝난 뒤에 판정하세요.", "busy")
        record = next((c for c in run["cases"] if str(c.get("id")) == request.path_params["case"]), None)
        if record is None:
            raise ctx.ApiError(404, "이 실행에 없는 문항입니다.", "not_found")
        record.update(passed=passed, judged=True)
        evals.write_run(project, run)
        return {"passed": passed, "score": run["score"]}

    base = ctx.base + "/evals"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base, show), ("PUT", base, save), ("POST", base + "/gold", gold),
        ("POST", base + "/runs", start), ("POST", base + "/runs/cancel", cancel),
        ("GET", base + "/runs/{rid}", show_run), ("PATCH", base + "/runs/{rid}/cases/{case}", judge))]
