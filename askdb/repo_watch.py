"""Repository analytics, near real time (design repo-analytics section 4 and the matrix of 3.3).

The server's one clock calls `tick` once a minute (and once, early, at start). A pass does two things:

* a poll: `ls-remote` of ONE source in a thread (at most one poll in the whole server); different
  heads start the job, a subprocess `askdb repo` (at most one job in the whole server);
* a publish: when a snapshot is newer than the warehouse and nobody is asking, `askdb sync --publish`
  runs as an automatic sync of the project (`kind="publish"`), and a question cancels it.

Rules of this file: what is checked is still true when the thing it guards starts (no await between
the two); a question never waits for a job (the job is in `hub.repo`, not in `hub.sync`); a poll
and a job never overlap another poll or job; `watch.json` has this module, on the event loop, as its
only writer. Nothing from git's text, a URL, or the job's stderr is ever stored or shown.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import sys
import time
import traceback
import uuid
from functools import partial
from pathlib import Path

import duckdb
from anyio import to_thread

from . import config, osdep, repo_git, repo_publish, repo_store
from .ingest import redact

FIRST = 20  # seconds after the server starts: the first poll (catch-up)
PUBLISH_QUIET = 20  # seconds without a question before a publish may start
POLL_LIMIT = 35  # seconds a poll may take (git's own limit is 30 per call)
RETRY = 60  # seconds until a poll whose job could not start is made again
HOLD_YIELDED = 60  # a publish that gave way to a question is tried again after this
HOLD_FAILED = 300
CAP = 60  # minutes: the longest backoff
KEEP_EVENTS = 20
STDERR_KEEP = 4096
STOP_WAIT = 10
HALTED = ("stopped", "limit")  # states a scheduled poll leaves alone
RESULTS = ("same", "changed", "failed", "auth")
WORST = ("auth", "failed", "limit", "running", "pending", "ready")  # worst first
EVENT_KEYS = ("stage", "phase", "percent", "done", "total", "message", "stats")
EPOCH = dt.datetime(1970, 1, 1)


def now() -> dt.datetime:
    """UTC without a zone, as repo_sync writes its stamps; the tests replace it."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def stamp(moment: dt.datetime | None = None) -> str:
    return (moment or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None


# --- which sources, and watch.json ---------------------------------------------------------------

def settings_of(source: dict) -> dict | None:
    try:
        return config.analytics(source)
    except ValueError:
        return None


def sources_of(project) -> list[dict]:
    """The github sources with valid `analytics:` and a `watch` interval (not off)."""
    out = []
    for source in project.load()["sources"]:
        if source.get("type") != "github":
            continue
        settings = settings_of(source)
        if settings is None or settings["watch"] is None:
            continue
        try:
            repo_store.paths(project, source)
        except RuntimeError:
            continue
        out.append(source)
    return out


def named(project, source) -> dict:
    """`source` as a dict: a name is looked up in project.yaml (ValueError when absent)."""
    if isinstance(source, dict):
        return source
    found = next((s for s in project.load()["sources"] if s.get("name") == source), None)
    if found is None:
        raise ValueError("자료를 찾지 못했습니다.")
    return found


def watch_path(project, source: dict) -> Path:
    return repo_store.paths(project, source).data / "watch.json"


def _blank() -> dict:
    return {"checked_at": None, "next_at": None, "fails": 0, "interval": None, "auth": False,
            "failing_since": None, "result": None}


def read_watch(project, source: dict) -> dict | None:
    """watch.json with every key, or None when there is none (or it cannot be trusted)."""
    try:
        data = json.loads(watch_path(project, source).read_text("utf-8"))
    except (OSError, ValueError, RuntimeError):
        return None
    if not isinstance(data, dict):
        return None
    out = _blank()
    for key in ("checked_at", "next_at", "failing_since"):
        if parse(data.get(key)) is not None:
            out[key] = data[key]
    if type(data.get("fails")) is int and data["fails"] >= 0:
        out["fails"] = data["fails"]
    if type(data.get("interval")) is int and data["interval"] > 0:
        out["interval"] = data["interval"]
    out["auth"] = data.get("auth") is True
    out["result"] = data["result"] if data.get("result") in RESULTS else None
    return out


def write_watch(project, source: dict, data: dict) -> None:
    path = watch_path(project, source)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    osdep.replace(temporary, path)


def record(project, source: dict, result: str, retry: bool = False) -> dict:
    """What a finished poll does to watch.json. No await between the read and the write."""
    settings = settings_of(source) or {}
    watch = settings.get("watch") or 10
    moment = now()
    data = read_watch(project, source) or _blank()
    data["checked_at"], data["result"] = stamp(moment), result
    if result in ("same", "changed"):
        data.update(fails=0, auth=False, failing_since=None, interval=watch,
                    next_at=stamp(moment + dt.timedelta(seconds=RETRY if retry else watch * 60)))
    elif result == "failed":
        base = data["interval"] if data["fails"] and data["interval"] else watch
        data["fails"] += 1
        data["interval"] = min(CAP, base * 2)
        data["failing_since"] = data["failing_since"] or stamp(moment)
        data["next_at"] = stamp(moment + dt.timedelta(minutes=data["interval"]))
    else:  # auth: no next poll until check_now; repeated attempts can lock an account
        data.update(auth=True, next_at=None, interval=data["interval"] or watch)
        data["failing_since"] = data["failing_since"] or stamp(moment)
    write_watch(project, source, data)
    return data


def check_now(project, source) -> dict:
    """The person pressed 다시 확인: the auth stop ends and the next pass polls this source."""
    source = named(project, source)
    data = read_watch(project, source) or _blank()
    data.update(auth=False, next_at=stamp())
    write_watch(project, source, data)
    return data


# --- the poll (a thread) --------------------------------------------------------------------------

def stored_heads(path: Path) -> dict[str, str] | None:
    """{branch: head_sha} of a snapshot, or None when there is none or it cannot be read."""
    if not path.is_file():
        return None
    try:
        con = duckdb.connect(str(path), read_only=True)
    except duckdb.Error:
        return None
    try:
        return dict(con.execute("SELECT branch, head_sha FROM git_branches").fetchall())
    except duckdb.Error:
        return None
    finally:
        con.close()


def poll(project, source: dict) -> str:
    """"same", "changed", "failed" or "auth". Step 1 of the job, without the store: the remote's
    heads against those of the snapshot. git's text goes nowhere."""
    settings = settings_of(source)
    if settings is None:
        return "failed"
    p = repo_store.paths(project, source)
    status = repo_store.read_status(p)
    stored = stored_heads(p.snapshot)
    unknown = stored is None or not status.get("complete")
    if unknown and status.get("state") != "auth":
        return "changed"
    try:
        names = None
        if settings["branches"] == "default":
            default = repo_git.default_branch(source["url"])
            if not default:
                return "failed"
            names = [default]
        elif isinstance(settings["branches"], list):
            names = list(settings["branches"])
        remote = repo_git.remote_heads(source["url"], names)
    except RuntimeError as exc:
        return "auth" if repo_git.AUTH.search(str(exc)) else "failed"
    if unknown:  # the last job needed a login and the remote answers now: try again
        return "changed"
    cut = status.get("branches_cut") or 0
    if cut:
        same = all(remote.get(b) == sha for b, sha in stored.items()) and len(remote) == status.get("remote_branches")
    else:
        same = stored == remote
    return "same" if same else "changed"


# --- jobs ------------------------------------------------------------------------------------------

def job_of(hub) -> dict | None:
    return hub.repo.get("job") if hub is not None else None


def job_running(ctx, hub=None) -> bool:
    """A job exists (its slot is reserved before its process) anywhere in the server."""
    return any(job_of(h) for h in [*ctx.hubs.values(), *([hub] if hub is not None else [])])


def command(project, name: str, reset: bool) -> list[str]:
    return [*osdep.self_command(), "repo", str(project.root), "--source", name, "--progress",
            *(["--reset"] if reset else [])]


def clean_event(line: str) -> dict | None:
    """A progress line of the job as a small dict; anything else (stray text) is dropped."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    out = {}
    for key in EVENT_KEYS:
        value = event.get(key)
        if isinstance(value, str) and "://" not in value:
            out[key] = value[:200]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
        elif key == "stats" and isinstance(value, dict):
            out[key] = {k: v for k, v in value.items() if isinstance(v, (int, float, bool))}
    return out or None


def start_job(ctx, project, hub, source_name: str, reset: bool = False, watched: bool = False) -> bool:
    """One job per SERVER. No await: the slot is taken before anyone else can look at it. A job the
    watcher started (`watched`) feeds its end into watch.json (backoff)."""
    if job_running(ctx, hub):
        return False
    job = {"source": source_name, "proc": None, "task": None, "started_at": stamp(), "events": [],
           "stderr": bytearray(), "stopping": False, "watched": watched}
    hub.repo["job"] = job
    job["task"] = asyncio.create_task(_run_job(project, hub, job, reset))
    return True


async def _run_job(project, hub, job: dict, reset: bool) -> None:
    proc, draining = None, None
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        proc = job["proc"] = await asyncio.create_subprocess_exec(
            *command(project, job["source"], reset), stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env={**env, "PYTHONIOENCODING": "utf-8"}, limit=2**24,
            **osdep.group_options())

        async def drain():
            while chunk := await proc.stderr.read(4096):  # kept, never shown
                job["stderr"].extend(chunk)
                del job["stderr"][:-STDERR_KEEP]

        draining = asyncio.create_task(drain())
        if job["stopping"]:  # stopped before the process existed
            await osdep.terminate(proc)
        async for raw in proc.stdout:
            event = clean_event(raw.decode("utf-8", "replace").strip())
            if event is not None:
                job["events"] = [*job["events"], event][-KEEP_EVENTS:]
        await draining
        await proc.wait()
        if job["watched"]:
            _job_ended(project, job)  # no await between its read and its write
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        print(f"[repo] 작업을 실행하지 못했습니다: {type(exc).__name__}", file=sys.stderr)
    finally:
        if draining is not None and not draining.done():
            draining.cancel()
        if proc is not None:  # the whole group: git children too
            osdep.kill_tree(proc.pid, proc.returncode is None)
        if hub.repo.get("job") is job:
            hub.repo.pop("job", None)


def _job_ended(project, job: dict) -> None:
    """A watcher's job ended: a failure backs the source off like a failed poll, a success clears it."""
    try:
        source = named(project, job["source"])
        state = repo_store.read_status(repo_store.paths(project, source)).get("state")
        result = {"failed": "failed", "auth": "auth", "ready": "changed"}.get(state)
        if result:
            record(project, source, result)
    except Exception as exc:
        print(f"[repo] 작업 결과를 저장하지 못했습니다: {type(exc).__name__}", file=sys.stderr)


async def stop_job(hub) -> bool:
    """Ask the running job to stop (SIGTERM to its group: the job writes status "stopped")."""
    job = job_of(hub)
    if not job:
        return False
    job["stopping"] = True
    proc = job["proc"]
    if proc is not None and proc.returncode is None:
        await osdep.terminate(proc)
    return True


async def shutdown(ctx) -> None:
    """At server exit: no poll, no job, no git process left. Called after the scheduler is cancelled."""
    poll_task = ctx.repo.get("poll")
    if poll_task is not None and not poll_task.done():
        poll_task.cancel()
        await asyncio.wait([poll_task], timeout=STOP_WAIT)
    jobs = [job for hub in ctx.hubs.values() if (job := job_of(hub))]
    for job in jobs:
        job["stopping"] = True
    for job in jobs:
        if job["proc"] is not None:
            await osdep.terminate(job["proc"])
    tasks = [job["task"] for job in jobs if job["task"] is not None]
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=STOP_WAIT)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending, timeout=STOP_WAIT)


# --- the pass ---------------------------------------------------------------------------------------

async def pass_once(ctx) -> None:
    """The early pass of the scheduler: the poll side only needs the projects, which are opened
    here the way `autosync.tick` opens them."""
    found = []
    for name in ctx.project_names():
        try:
            _, project, hub = ctx.open_named(name)
            found.append((project, hub))
        except (Exception, SystemExit):
            traceback.print_exc()
    await tick(ctx, found)


def poll_pass(ctx, found: list) -> None:
    """Start at most one poll: the most overdue due source of the whole server. No await."""
    running = ctx.repo.get("poll")
    if running is not None and not running.done():
        return
    moment, best = now(), None
    for project, hub in found:
        try:
            listed = sources_of(project)
        except (Exception, SystemExit):
            traceback.print_exc()
            continue
        for source in listed:
            job = job_of(hub)
            if job and job["source"] == source["name"]:
                continue
            data = read_watch(project, source)
            if data and data["auth"]:
                continue
            if repo_store.read_status(repo_store.paths(project, source)).get("state") in HALTED:
                continue  # stopped or over the limit: only an explicit action resumes it
            due = parse(data["next_at"]) if data and data["next_at"] else None
            if due is not None and due > moment:
                continue
            key = due or EPOCH
            if best is None or key < best[0]:
                best = (key, project, hub, source)
    if best is not None:
        _, project, hub, source = best
        ctx.repo["poll"] = asyncio.create_task(_poll(ctx, project, hub, source))


async def _poll(ctx, project, hub, source: dict) -> None:
    await poll_now(ctx, project, hub, source)


async def poll_now(ctx, project, hub, source) -> str:
    """Poll one source now (a thread, POLL_LIMIT seconds), write watch.json, and start the job
    when the heads differ. Returns the result. After the thread there is no await: the job
    starts under the same look at the slots."""
    try:
        source = named(project, source)
        result = await asyncio.wait_for(to_thread.run_sync(poll, project, source, abandon_on_cancel=True),
                                        POLL_LIMIT)
    except asyncio.TimeoutError:
        result = "failed"
    except Exception as exc:
        print(f"[repo] 확인하지 못했습니다: {type(exc).__name__}", file=sys.stderr)
        result = "failed"
    if result not in RESULTS:
        result = "failed"
    try:  # from here no await: the job starts under the same look at the slots
        started = result == "changed" and start_job(ctx, project, hub, source["name"], watched=True)
        record(project, source, result, retry=result == "changed" and not started)
    except Exception as exc:
        print(f"[repo] 확인 결과를 저장하지 못했습니다: {type(exc).__name__}", file=sys.stderr)
    return result


def quiet(ctx, hub) -> bool:
    """Whether a publish may start in this project right now (all in memory, so it can be asked
    again at the moment of the start)."""
    return (hub.busy is None and not hub.edit.locked() and not hub.backup.get("running")
            and not hub.eval.get("running") and not hub.wiki.get("running")
            and time.monotonic() - hub.last_ask >= PUBLISH_QUIET
            and time.monotonic() >= hub.repo.get("hold_until", 0)
            and not hub.sync.get("running") and _room(ctx))


def _room(ctx) -> bool:
    """One publish at a time, and none while the automatic syncs fill every slot (autosync v2 runs
    several at once; a publish waiting for all of them to end could wait all day)."""
    from . import sync_queue

    running = [h for h in ctx.hubs.values() if h.sync.get("auto") and h.sync.get("running")]
    return (not any(h.sync.get("kind") == "publish" for h in running)
            and len(running) < sync_queue.cap())


async def publish_pass(ctx, found: list) -> None:
    waiting = []
    for project, hub in found:
        if not quiet(ctx, hub):
            continue
        try:
            if not repo_publish.analytics_sources(project) or not project.warehouse.is_file():
                continue
            names = await to_thread.run_sync(repo_publish.stale_sources, project)
        except (Exception, SystemExit):  # a warehouse being swapped: the next pass
            continue
        job = job_of(hub)
        if [name for name in names if not (job and job["source"] == name)]:
            waiting.append((project, hub))
    # No await from here to the task: what is checked still holds when the publish starts.
    for project, hub in waiting:
        if quiet(ctx, hub):
            start_publish(ctx, project, hub)
            return


async def tick(ctx, found: list) -> None:
    """One pass over the projects `found` ([(project, hub)]). A failure in one half never stops the other."""
    try:
        poll_pass(ctx, found)
    except (Exception, SystemExit):
        traceback.print_exc()
    await publish_pass(ctx, found)


# --- publishing -----------------------------------------------------------------------------------

def start_publish(ctx, project, hub) -> None:
    hub.sync = state = ctx.new_sync_state(running=True, auto=True, kind="publish",
                                          started_at=dt.datetime.now().isoformat(timespec="seconds"))
    hub.sync_task = asyncio.create_task(ctx.run_sync(project, hub, False))
    hub.sync_task.add_done_callback(partial(_published, project, hub, state))


def _published(project, hub, state: dict, task: asyncio.Task) -> None:
    """Done callback of a publish. It is not a record in the history of automatic syncs."""
    from . import autosync

    try:
        if task.cancelled():  # at shutdown
            state.update(running=False, cancelled=True)
        if state["cancelled"]:
            autosync._remove_building(project)
            if state.get("stopped_by") == "yielded":  # a question came: later, not at once
                hub.repo["hold_until"] = time.monotonic() + HOLD_YIELDED
        elif state["error"]:
            hub.repo["hold_until"] = time.monotonic() + HOLD_FAILED
            reason = redact(str(state["error"]))[0].strip().splitlines()[-1:] or [""]
            print(f"[repo] 반영하지 못했습니다: {reason[0][:300]}", file=sys.stderr)
        else:
            names = (state["result"] or {}).get("published") or []
            if not names:  # nothing was taken in: not again every minute
                hub.repo["hold_until"] = time.monotonic() + HOLD_FAILED
            commits = new_commits(project, names)
            if commits > 0:
                hub.repo["toast"] = {"id": uuid.uuid4().hex, "text": f"새 커밋 {commits}개 반영", "at": stamp()}
    except Exception:
        traceback.print_exc()
        hub.repo["hold_until"] = time.monotonic() + HOLD_FAILED


def new_commits(project, names: list) -> int:
    total = 0
    for source, _ in repo_publish.analytics_sources(project):
        if source["name"] in names:
            value = repo_store.read_status(repo_store.paths(project, source)).get("new_commits")
            total += value if type(value) is int and value > 0 else 0
    return total


# --- what the interface shows ---------------------------------------------------------------------

def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def pending_of(p, status: dict, published: dict) -> bool:
    ident = status.get("snapshot_id")
    return ident is not None and ident != published.get("snapshot_id")


def view(project, source, hub) -> dict:
    """Everything the card of one source needs, merged; small files only."""
    source = named(project, source)
    p = repo_store.paths(project, source)
    status, published = repo_store.read_status(p), read_json(p.published)
    job = job_of(hub)
    mine = bool(job and job["source"] == source["name"])
    return {"status": status, "watch": read_watch(project, source), "published": published,
            "running": mine, "events": list(job["events"]) if mine else [],
            "pending": pending_of(p, status, published)}


def source_state(project, source: dict, hub) -> tuple[str, bool, str | None]:
    """(state, pending, published_at) of one source."""
    p = repo_store.paths(project, source)
    status, published, watch = repo_store.read_status(p), read_json(p.published), read_watch(project, source)
    pending = pending_of(p, status, published)
    job = job_of(hub)
    publishing = hub is not None and hub.sync.get("kind") == "publish" and hub.sync["running"]
    if (watch and watch["auth"]) or status.get("state") == "auth":
        state = "auth"
    elif (watch and watch["fails"]) or status.get("state") == "failed":
        state = "failed"
    elif status.get("state") == "limit":
        state = "limit"
    elif (job and job["source"] == source["name"]) or (publishing and pending):
        state = "running"
    elif pending or status.get("state") in ("partial", "stopped"):
        state = "pending"
    else:
        state = "ready"
    at = published.get("published_at")
    return state, pending, at if isinstance(at, str) else None


def summary(project, hub) -> dict:
    """Keys added to the project's line in `/api/status`; `{}` without a repository source. Cheap
    (small JSON files, no database) and never raises: one broken project must not hide the others."""
    try:
        listed = repo_publish.analytics_sources(project)
        if not listed:
            return {}
        states, pending, last, watching = [], 0, None, 0
        for source, settings in listed:
            state, is_pending, at = source_state(project, source, hub)
            states.append(state)
            pending += is_pending
            watching += settings["watch"] is not None
            last = max(last, at) if last and at else last or at
        worst = min(states, key=WORST.index)
        out = {"watching": watching, "pending": pending, "last": last, "state": worst}
        if hub is not None and hub.repo.get("toast"):
            out["toast"] = hub.repo["toast"]
        return {"repo": out}
    except (Exception, SystemExit):
        traceback.print_exc()
        return {}
