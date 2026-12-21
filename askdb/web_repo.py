"""Web server: repository analytics routes (design repo-analytics section 6.2). `ctx` is built by `web.create_app`.

Every route is under `/api/projects/{id}/sources/{name}`. None takes a URL, a path or a git
argument: only the source name and validated settings. Nothing of the remote's address, a path,
git's own text or an e-mail address is put in a response."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import shutil

import duckdb
from anyio import to_thread
from starlette.routing import Route

from . import config, repo_git, repo_store, repo_sync, repo_watch

ESTIMATE_LIMIT = 30  # seconds
STOP_WAIT = 10  # seconds a stopped job may take to leave
SHOWN = 20
MOST = 1000
STATUS_KEYS = ("phase", "percent", "done", "total", "message", "branches", "branches_cut", "commits", "files",
               "cache_bytes", "new_commits", "rewritten", "finished_at", "checked_at", "complete", "state")
WATCH_KEYS = ("checked_at", "next_at", "interval", "fails", "auth", "failing_since", "result")
SHAPE = ("branches", "history", "emails")  # a change here needs a new store
BRANCH_SQL = ("SELECT branch, head_sha, head_at, head_author, is_default, ahead, behind, merged, rewritten, "
              "changed_at FROM git_branches ORDER BY is_default DESC, head_at DESC LIMIT ?")
AT_STATES = ("failed", "limit", "auth", "stopped", "partial")
UNDER_WAY = ("cloning", "fetching", "extracting", "finishing")
EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>]+")
NOT_GITHUB = "저장소 분석은 GitHub 저장소 자료에만 있습니다."
OFF = "저장소 분석이 꺼져 있습니다."
BUSY = "다른 저장소를 받는 중입니다. 끝난 뒤 다시 시도하세요."
CACHE_READ = "동기화가 이 캐시를 읽고 있습니다. 끝난 뒤 다시 누르세요."
NEEDS_RESET = "설정을 바꾸면 캐시를 지우고 다시 받습니다."
CONSENT = "이메일 주소를 저장하려면 동의가 필요합니다."
AUTH_TEXT = "인증이 필요합니다. 이 컴퓨터의 git 로그인 정보를 확인하세요."
UNREACHABLE = "원격 저장소에 연결하지 못했습니다."


def iso(value):
    """A date as text; a naive datetime is UTC here and is marked so with a Z."""
    if isinstance(value, dt.datetime):
        text = value.isoformat(timespec="seconds")
        return text + "Z" if value.tzinfo is None else text
    return value.isoformat() if isinstance(value, dt.date) else value


def plain(value):
    """A JSON-safe value of a status field; text never carries an address or an e-mail."""
    if isinstance(value, str):
        return None if "://" in value else EMAIL.sub("", value)
    return value if value is None or isinstance(value, (bool, int, float)) else None


def settings_of(entry: dict) -> dict | None:
    try:
        return config.analytics(entry)
    except ValueError:
        return None


def branch_rows(path, limit: int) -> tuple[list[dict], int]:
    """(rows, total) from snapshot.duckdb, read only and closed at once; ([], 0) when there is none."""
    if not path.is_file():
        return [], 0
    try:
        con = duckdb.connect(str(path), read_only=True)
    except duckdb.Error:
        return [], 0
    try:
        total = con.execute("SELECT count(*) FROM git_branches").fetchone()[0]
        cursor = con.execute(BRANCH_SQL, [limit])
        names = [d[0] for d in cursor.description]
        return [{n: iso(v) for n, v in zip(names, row)} for row in cursor.fetchall()], total
    except duckdb.Error:
        return [], 0
    finally:
        con.close()


def state_of(enabled: bool, view: dict, snapshot_exists: bool) -> str:
    status = view["status"]
    watch = view["watch"]
    if not enabled:
        return "off"
    if view["running"]:
        return "running"
    if watch and watch["auth"]:
        return "auth"
    given = status.get("state")
    if given in AT_STATES:
        return given
    if given in UNDER_WAY:  # no job any more: it was cut off
        return "stopped"
    if view["pending"]:
        return "pending"
    if given in (None, "idle") and not snapshot_exists:
        return "never"
    return "ready"


def failing_a_day(watch: dict | None) -> bool:
    since = repo_watch.parse(watch["failing_since"]) if watch else None
    return since is not None and repo_watch.now() - since > dt.timedelta(hours=24)


def describe(project, entry: dict, hub, everything: bool) -> dict:
    """The body of GET and of the answers that follow a change (blocking)."""
    settings = settings_of(entry)
    p = repo_store.paths(project, entry)
    view = repo_watch.view(project, entry, hub)
    watch = view["watch"] or {key: None for key in WATCH_KEYS}
    rows, total = branch_rows(p.snapshot, MOST if everything else SHOWN)
    published = {k: plain(v) for k, v in view["published"].items()} if view["published"] else None
    return {"source": entry["name"], "enabled": settings is not None, "settings": settings,
            "defaults": config.ANALYTICS_DEFAULTS,
            "state": state_of(settings is not None, view, p.snapshot.is_file()),
            "status": {k: plain(view["status"][k]) for k in STATUS_KEYS if k in view["status"]},
            "watch": {k: watch.get(k) for k in WATCH_KEYS}, "published": published,
            "pending": view["pending"], "running": view["running"], "events": view["events"],
            "branches": rows, "branch_total": total, "day_failing": failing_a_day(view["watch"])}


def file_bytes(*paths) -> int:
    total = 0
    for path in paths:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def cache_bytes(p, with_clone: bool) -> int:
    files = [p.store, p.store.with_name(p.store.name + ".wal"), p.snapshot, p.snapshot.with_name(p.snapshot.name + ".wal")]
    return file_bytes(*files) + (repo_sync.clone_bytes(p.clone) if with_clone else 0)


def snapshot_shape(path) -> tuple[str | None, str | None]:
    """(settings_hash, history) the snapshot was made with; (None, None) when there is no snapshot."""
    if not path.is_file():
        return None, None
    try:
        con = duckdb.connect(str(path), read_only=True)
    except duckdb.Error:
        return None, None
    try:
        found = dict(con.execute("SELECT key, value FROM meta WHERE key IN ('settings_hash', 'history')").fetchall())
        return found.get("settings_hash"), found.get("history")
    except duckdb.Error:
        return None, None
    finally:
        con.close()


def forget_cache(project, entry: dict, clone: bool = True) -> None:
    """Delete this source's cache: the files of repo_store.paths and (unless `clone` is False) the
    clone, nothing else."""
    p = repo_store.paths(project, entry)
    for path in (p.store, p.store.with_name(p.store.name + ".wal"), p.snapshot,
                 p.snapshot.with_name(p.snapshot.name + ".wal"), p.status, p.data / "watch.json", p.published):
        path.unlink(missing_ok=True)
    if clone:
        repo_sync.remove_clone(project, p.data.name)


def free_bytes(project) -> int:
    where = project.repos if project.repos.is_dir() else project.root
    return shutil.disk_usage(where).free


def estimate(project, entry: dict) -> dict:
    """Blocking; RuntimeError for a remote that cannot be read (its text is not used)."""
    heads = repo_git.remote_heads(entry["url"])
    p = repo_store.paths(project, entry)
    settings = settings_of(entry) or config.ANALYTICS_DEFAULTS
    return {"branches": len(heads), "cache_bytes": repo_sync.clone_bytes(p.clone),
            "free_bytes": free_bytes(project), "max_gb": settings["max_gb"], "server_bytes": None}


def routes(ctx) -> list[Route]:
    Error = ctx.ApiError

    def find(project, name: str) -> dict:
        entry = next((s for s in project.load()["sources"] if s.get("name") == name), None)
        if entry is None:
            raise Error(404, "없는 자료입니다.", "not_found")
        if entry.get("type") != "github":
            raise Error(404, NOT_GITHUB, "not_github")
        try:
            repo_store.paths(project, entry)
        except RuntimeError as exc:
            raise Error(400, str(exc), "bad_dir") from None
        return entry

    async def target(request, enabled: bool = False):
        _, project, hub = ctx.open_project(request)
        entry = await ctx.blocking(find, project, request.path_params["name"])
        if enabled and settings_of(entry) is None:
            raise Error(409, OFF, "off")
        return project, hub, entry

    def mine(hub, entry) -> bool:
        job = repo_watch.job_of(hub)
        return bool(job and job["source"] == entry["name"])

    async def stop_mine(hub, entry) -> bool:
        """Stop this source's job and wait until it has left; False when it did not leave in time."""
        job = repo_watch.job_of(hub)
        if not (job and job["source"] == entry["name"]):
            return True
        await repo_watch.stop_job(hub)
        task = job.get("task")
        if task is not None:
            await asyncio.wait([task], timeout=STOP_WAIT)
        return not mine(hub, entry)

    def answer(project, hub, entry, everything=False):
        return ctx.blocking(describe, project, entry, hub, everything)

    @ctx.api
    async def show(request):
        project, hub, entry = await target(request)
        return await answer(project, hub, entry, request.query_params.get("all") == "1")

    @ctx.api
    async def change(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        name = request.path_params["name"]
        if "analytics" not in data or not (data["analytics"] is None or isinstance(data["analytics"], dict)):
            raise Error(400, "analytics: 설정 묶음이거나 null 이어야 합니다.")
        confirm, consent = ctx.boolean(data, "confirm", False), ctx.boolean(data, "email_consent", False)
        value = data["analytics"]
        queued = None
        async with hub.edit:
            ctx.edit_ok(hub)  # a setting: the next sync reads it; only a cache reset waits (below)
            loaded = await ctx.blocking(project.load)
            entry = next((s for s in loaded["sources"] if s.get("name") == name), None)
            if entry is None:
                raise Error(404, "없는 자료입니다.", "not_found")
            if entry.get("type") != "github":
                raise Error(404, NOT_GITHUB, "not_github")
            before = settings_of(entry)
            reset = with_clone = False
            if value is not None:
                try:
                    after = config.analytics({**entry, "analytics": value})
                except ValueError as exc:
                    raise Error(400, str(exc), "bad_settings") from None
                if after["emails"] == "plain" and not consent:
                    raise Error(400, CONSENT, "consent")
                p = repo_store.paths(project, entry)
                if p.store.exists():
                    old = before or config.ANALYTICS_DEFAULTS
                    changed = [key for key in SHAPE if old[key] != after[key]]
                    # What the cache was really made with decides (project.yaml may have been edited by hand).
                    made, made_history = await ctx.blocking(snapshot_shape, p.snapshot)
                    if made is not None:
                        shaped = made != repo_sync.settings_hash(after)
                        if shaped and made_history is not None:
                            changed = [*(k for k in changed if k != "history"),
                                       *(["history"] if made_history != json.dumps(after["history"], sort_keys=True) else [])]
                        if shaped and not changed:
                            changed = ["branches"]
                        if not shaped:
                            changed = []
                    if changed:
                        ctx.refuse_sync(hub, CACHE_READ)  # the sync reads this cache
                        if not confirm:
                            size = await ctx.blocking(cache_bytes, p, "history" in changed)
                            return {"error": NEEDS_RESET, "code": "needs_reset", "needs": "reset",
                                    "bytes": size}, 409
                        reset, with_clone = True, "history" in changed
            if (value is None or reset) and not await stop_mine(hub, entry):
                raise Error(409, "받기를 멈추는 중입니다. 잠시 뒤 다시 시도하세요.", "busy")
            if value is None:
                entry["analytics"] = False  # remembered, so that it is not turned on again
            else:
                entry["analytics"] = value
            await ctx.blocking(project.save, loaded)
            if reset:  # at once, so that the saved settings never meet the old cache
                try:
                    await ctx.blocking(forget_cache, project, entry, with_clone)
                except (OSError, RuntimeError):
                    raise Error(500, "캐시를 지우지 못했습니다.", "failed") from None
                queued = repo_watch.start_job(ctx, project, hub, name)
        body = await answer(project, hub, entry)
        if queued is not None:
            body["started"] = queued
        return body

    @ctx.api
    async def probe(request):
        project, hub, entry = await target(request)
        try:
            found = await asyncio.wait_for(
                to_thread.run_sync(estimate, project, entry, abandon_on_cancel=True), ESTIMATE_LIMIT)
        except RuntimeError as exc:
            if repo_git.AUTH.search(str(exc)):
                raise Error(400, AUTH_TEXT, "auth") from None
            raise Error(400, UNREACHABLE, "unreachable") from None
        except (asyncio.TimeoutError, Exception, SystemExit):
            raise Error(400, UNREACHABLE, "unreachable") from None
        return found

    @ctx.api
    async def start(request):
        project, hub, entry = await target(request, enabled=True)
        if not repo_watch.start_job(ctx, project, hub, entry["name"]):  # no await since the check
            raise Error(409, BUSY, "busy")
        return {"started": True}

    @ctx.api
    async def stop(request):
        _, hub, entry = await target(request)
        return {"stopped": await repo_watch.stop_job(hub) if mine(hub, entry) else False}

    @ctx.api
    async def check(request):
        project, hub, entry = await target(request, enabled=True)
        if mine(hub, entry):
            return {"result": "running", "started": False}
        running = ctx.repo.get("poll")
        if running is not None and not running.done():
            raise Error(409, "이미 확인하는 중입니다.", "busy")
        repo_watch.check_now(project, entry)  # a small file, written on the event loop
        task = ctx.repo["poll"] = asyncio.create_task(repo_watch.poll_now(ctx, project, hub, entry))
        result = await task
        return {"result": result, "started": result == "changed" and mine(hub, entry)}

    @ctx.api
    async def reset(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        if data.get("confirm") is not True:
            raise Error(400, "캐시를 지우려면 확인이 필요합니다.", "confirm")
        entry = await ctx.blocking(find, project, request.path_params["name"])
        if settings_of(entry) is None:
            raise Error(409, OFF, "off")
        async with hub.edit:
            ctx.refuse_sync(hub, CACHE_READ)  # a sync or a publish is reading the snapshot
            if not await stop_mine(hub, entry):
                raise Error(409, "받기를 멈추는 중입니다. 잠시 뒤 다시 시도하세요.", "busy")
            try:
                await ctx.blocking(forget_cache, project, entry)
            except (OSError, RuntimeError):
                raise Error(500, "캐시를 지우지 못했습니다.", "failed") from None
            started = repo_watch.start_job(ctx, project, hub, entry["name"])
        return {"reset": True, "started": started}

    path = ctx.base + "/sources/{name}/repo"
    return [Route(path, show, methods=["GET"]), Route(path, change, methods=["PUT"]),
            Route(path + "/estimate", probe, methods=["POST"]), Route(path + "/start", start, methods=["POST"]),
            Route(path + "/stop", stop, methods=["POST"]), Route(path + "/check", check, methods=["POST"]),
            Route(path + "/reset", reset, methods=["POST"])]
