"""The AI jobs of a project that run while the person does something else ('AI에게 시키기' of the wiki and of the
dashboards, 'AI로 정리하기' of the wiki and the conversations). `ctx` is built by `web.create_app`.

A job is pressed once and then belongs to the server: the dialog that started it closes at once, the job runs in
the background in the server's queue of model runs (`ctx.slots`, its limits and order), and what it made is kept
until the person reviews it, applies it or throws it away. Nothing a job makes is ever applied by itself. Several
jobs may run at once, of the same kind too; only two jobs on the same target (one wiki page, one organising of
one tree) are refused, so that two proposals for one page never race each other.

Jobs live in memory (`hub.ai_jobs`, by id, oldest first): a restart forgets them, and nothing was saved. A window
that still waits for a forgotten one finds its id in `gone` and says that it was lost.

`hub.holding` is what the person's windows have open right now (a note in the editor, a folder chosen in the
new-note dialog, an open conversation), reported every few seconds: what is held is never moved or renamed by an
organising run (`autoorg_adapters`).

A NEW note the model wrote is never held for a review: it is saved the moment it is written (`save_note`). First a
small journal record (`<project>/local/ai-results/<job>.json`, flushed), then the page; the record goes only when
the person has seen the job (`forget`). A crash between the two, a restart or a closed window loses nothing:
`restore` writes what the journal holds and was not written yet, and shows the job again. A dashboard proposal is
on the disk already (`dash_ai.store`) and comes back the same way. Edits of existing pages keep their review."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import re
import secrets
import time
import traceback
from pathlib import Path

from starlette.routing import Route

from . import statlog

STOPPED = "중지했습니다."
KEEP = 30  # finished jobs kept per project (the oldest finished go first); running ones are always kept
GONE = 40  # forgotten ids remembered per project
HOLD_FOR = 45.0  # seconds a report of open items counts; windows report every 15
MAX_HELD = 200  # items or folders one report may hold, per tree
TREES = ("wiki", "chats", "dashboards", "sources")
PUBLIC = ("id", "kind", "running", "stage", "progress", "started_at", "ended_at", "result", "error", "code", "title",
          "ask", "target", "mode", "path", "folder", "refs", "chats", "scope", "pick", "autopilot", "type")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def jobs_of(hub, kind: str | None = None) -> list[dict]:
    return [s for s in hub.ai_jobs.values() if kind is None or s["kind"] == kind]


def running(hub, kind: str | None = None) -> list[dict]:
    return [s for s in jobs_of(hub, kind) if s["running"]]


def public(state: dict) -> dict:
    return {key: state.get(key, False if key == "running" else None) for key in PUBLIC}


def same_target(hub, target: str | None) -> dict | None:
    """The job already on this target, running or waiting for its review."""
    if not target:
        return None
    return next((s for s in hub.ai_jobs.values() if s.get("target") == target and (s["running"] or s.get("result"))),
                None)


def forget(hub, job_id: str) -> None:
    """The person has seen the job (opened, applied or thrown away): it goes, with what kept it over a restart."""
    state = hub.ai_jobs.pop(job_id, None)
    if state is not None:
        hub.ai_gone = [*hub.ai_gone, job_id][-GONE:]
        for key in ("journal", "stored"):
            if state.get(key):
                with contextlib.suppress(OSError):
                    Path(state[key]).unlink()


def _trim(hub) -> None:
    finished = [s for s in hub.ai_jobs.values() if not s["running"]]
    for state in [s for s in finished if not s.get("journal") and not s.get("stored")][:max(0, len(finished) - KEEP)]:
        forget(hub, state["id"])


def start(ctx, hub, kind: str, work, *, title: str = "", target: str | None = None, **meta) -> dict:
    """Run `work(say)` as a job; `say(stage, progress=None)` tells what it does. Gives the job's state at once.
    The caller has checked everything that can be refused before: no await between its checks and this call."""
    state = {"id": secrets.token_hex(8), "kind": kind, "running": True, "stage": "model", "progress": None,
             "started_at": now_iso(), "ended_at": None, "result": None, "error": None, "code": None,
             "title": title, "target": target, "task": None, "cancelled": False, **meta}
    hub.ai_jobs[state["id"]] = state
    project = getattr(hub, "stats_project", None)
    if project:
        statlog.emit(project, "job.start", a="job", name=target)
    _trim(hub)

    def say(stage, progress=None):
        state.update(stage=stage, progress=progress or None)
    say.state = state  # the job itself, for a work that keeps what it made (save_note)

    async def run():
        try:
            state["result"] = await work(say)
        except asyncio.CancelledError:
            state.update(error=STOPPED, code="stopped")
            raise
        except ctx.ApiError as exc:
            state.update(error=str(exc), code=getattr(exc, "code", "ai"))
        except Exception as exc:  # said as it is: the next look of the window shows it
            code = getattr(exc, "code", None)
            if code is None:
                traceback.print_exc()
            from . import agent
            state.update(error=str(exc) if code else agent.describe_error(exc), code=code or "ai")
        finally:
            state.update(running=False, ended_at=now_iso())
            if project:
                statlog.emit(project, "job.done", a="job", name=target,
                             r=statlog.outcome(state["error"], state["code"] == "stopped"),
                             d=max(0, statlog.epoch(state["ended_at"]) - statlog.epoch(state["started_at"])) * 1000)

    task = state["task"] = asyncio.create_task(run())
    # A task cancelled before it first ran never entered its `try`.
    task.add_done_callback(lambda done: state.update(running=False, ended_at=state["ended_at"] or now_iso(), **(
        {"error": STOPPED, "code": "stopped"} if done.cancelled() else {})))
    return state


async def stop(state: dict) -> bool:
    if not state["running"]:
        return False
    if not state["cancelled"]:
        state["cancelled"] = True
        state["task"].cancel()
    await asyncio.wait([state["task"]], timeout=10)
    return True


# --- new notes are saved at once, and nothing is lost on the way -------------------------------------------------

JOB_ID = re.compile(r"[0-9a-f]{16}")


def journal_dir(project) -> Path:
    return project.local / "ai-results"


def journal_put(project, record: dict) -> Path:
    """Written and flushed before the page is: what a crash leaves here is saved by `restore`."""
    folder = journal_dir(project)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f"{record['id']}.json"
    temporary = folder / f".{secrets.token_hex(6)}.tmp"
    handle_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle_fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return path


def journal_all(project) -> list[dict]:
    folder = journal_dir(project)
    found = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and isinstance(record.get("id"), str) and JOB_ID.fullmatch(record["id"]) \
                and isinstance(record.get("text"), str):
            found.append({**record, "_path": str(path)})
    return found


def write_note(project, record: dict) -> dict:
    """The page of a journal record, made now (or found again: a record that names a page that is there)."""
    from . import wiki, wiki_fs
    path = record.get("path")
    if isinstance(path, str) and (project.wiki / path).is_file():
        return {"path": path, "title": record.get("saved_title") or record.get("title") or ""}
    sent = record.get("sent") if isinstance(record.get("sent"), dict) else None  # 위키에 보내기 (wiki_send)
    if sent is None and not record.get("language_checked"):
        record = _checked_record(record)
    rel = wiki_fs.new_ai_page(project, record.get("folder") or "", record.get("title") or "AI 초안",
                              record["text"], record["id"], **({} if sent is None else {
                                  "status": "reviewed", "extra": sent.get("meta") or {},
                                  "fallback": sent.get("fallback") or None, "planned_depth": sent.get("depth")}),
                              type="mdx" if record.get("type") == "mdx" else "md")
    title = wiki.find(project, rel).title
    journal_put(project, {**{k: v for k, v in record.items() if k != "_path"}, "path": rel, "saved_title": title})
    return {"path": rel, "title": title}


def _checked_record(record):
    from . import document_language
    language = document_language.Guard(record.get("ask"))
    return {**record, "text": language.marked(record["text"]), "title": language.clean(record.get("title")),
            "summary": language.clean(record.get("summary")), "language_checked": True}


async def save_note(ctx, project, hub, state: dict, result: dict, folder: str) -> dict:
    """A new note the model wrote: journal, page (under the person's lock, one quick write), index. A failed index
    update loses nothing: the page is on the disk and the next index finds it."""
    record = {"version": 1, "id": state["id"], "title": result.get("title") or "", "text": result.get("text") or "",
              "folder": folder or "", "ask": state.get("ask") or "", "summary": result.get("summary") or "",
              "at": now_iso(), "path": None, "type": "mdx" if state.get("type") == "mdx" else "md"}
    record = await ctx.blocking(_checked_record, record)
    result.update({key: record[key] for key in ("title", "text", "summary")})
    state["journal"] = str(await ctx.blocking(journal_put, project, record))
    async with hub.edit:
        saved = await ctx.blocking(write_note, project, record)
    hub.wiki_saved = time.monotonic()  # automatic organising waits its quiet time after a new page, as after a save
    with contextlib.suppress(Exception):
        from . import wiki
        async with hub.edit:
            await ctx.blocking(wiki.index, project)
    return saved


def _saved_notes(project, records: list[dict]) -> dict:
    """Match each save by job id. Search the wiki once only for missing or moved pages."""
    from . import wiki, wiki_fs
    def receipt(page):
        # A confirmed answer uses send_id, so it never appears as an AI draft.
        return page.meta.get("ai_created") or page.meta.get("send_id")

    saved = {}
    missing = set()
    for record in records:
        job, path = record["id"], record.get("path")
        if isinstance(path, str):
            with contextlib.suppress(OSError, wiki.WikiError):
                page = wiki.read_page(path, wiki_fs.locate(project, path, "page"), most=2 * wiki.MAX_FRONT)
                if receipt(page) == job:
                    saved[job] = {"path": path, "title": page.title}
                    continue
        missing.add(job)
    if missing:
        for page in wiki.iter_pages(project, bounded=True):
            job = receipt(page)
            if isinstance(job, str) and job in missing:
                saved[job] = {"path": page.rel, "title": page.title}
                missing.remove(job)
                if not missing:
                    break
    return saved


def restore(ctx, project, hub) -> int:
    """After a restart (or a crash between a note's journal and its page): every new note the journal holds is
    written if it is not yet, and shown again as a job until the person has seen it; every dashboard proposal
    still stored comes back too. Gives how many notes were written only now. Runs once per project and server."""
    if getattr(hub, "ai_restored", False):
        return 0
    hub.ai_restored = True
    written = 0
    records = [record for record in journal_all(project) if record["id"] not in hub.ai_jobs]
    existing = _saved_notes(project, records)
    for record in records:
        saved = existing.get(record["id"])
        if saved and saved["path"] != record.get("path"):
            # Repair a move or a crash between page creation and recording its path.
            with contextlib.suppress(OSError):
                journal_put(project, {**{k: v for k, v in record.items() if k != "_path"},
                                      "path": saved["path"], "saved_title": saved["title"]})
        late = saved is None
        if late:
            if record.get("path") is not None:
                # Deleted or temporarily unavailable. Never resurrect the note or
                # attach its job to a different page that now occupies its path.
                continue
            try:
                saved = write_note(project, record)
            except Exception:  # left in the journal: the next start tries again
                traceback.print_exc()
                continue
            written += 1
        hub.ai_jobs[record["id"]] = {
            "id": record["id"], "kind": "wiki", "running": False, "stage": None, "progress": None,
            "started_at": record.get("at"), "ended_at": record.get("at"), "error": None, "code": None,
            "title": "", "target": None, "task": None, "cancelled": False, "mode": "new", "path": None,
            "ask": record.get("ask") or "", "folder": record.get("folder") or "", "refs": [], "chats": [], "scope": None,
            "type": "mdx" if record.get("type") == "mdx" else "md", "journal": record["_path"],
            "result": {"mode": "new", "title": saved["title"], "text": record["text"], "summary": record.get("summary"),
                       "saved": saved, "recovered": late}}
    from . import dash_ai
    folder = dash_ai.folder(project)
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime) if folder.is_dir() else ():
        token = path.stem
        if any(s.get("stored") == str(path) for s in hub.ai_jobs.values()):
            continue
        try:
            data = dash_ai.proposal(project, token)
        except Exception:
            continue
        job_id = secrets.token_hex(8)
        hub.ai_jobs[job_id] = {
            "id": job_id, "kind": "dash", "running": False, "stage": None, "progress": None,
            "started_at": data.get("created"), "ended_at": data.get("created"), "error": None, "code": None,
            "title": str(data.get("ask") or data.get("title") or "")[:40], "target": None, "task": None,
            "cancelled": False, "ask": data.get("ask") or "", "folder": data.get("folder") or "", "stored": str(path),
            "result": {"proposal": token, "title": data.get("title"), "cards": data.get("cards"),
                       "dropped": data.get("dropped") or []}}
    return written


def held_saved(hub) -> set:
    """New notes the model saved that the person has not seen yet: organising leaves them where they were made."""
    return {s["result"]["saved"]["path"] for s in hub.ai_jobs.values()
            if isinstance(s.get("result"), dict) and isinstance(s["result"].get("saved"), dict)}


def queued_word(ctx) -> str:
    return "queued" if ctx.slots.locked() else "model"


# --- what the person's windows have open ---------------------------------------------------------------------

def held(hub, tree: str) -> tuple[set, set]:
    """(items, folders) of `tree` that a window has open now: never moved or renamed by organising."""
    moment = time.monotonic()
    items, folders = set(), set()
    for report in list(hub.holding.values()):
        if moment - report["at"] > HOLD_FOR:
            continue
        got = report["trees"].get(tree) or {}
        items |= got.get("items", set())
        folders |= got.get("folders", set())
    if tree == "wiki":
        items |= held_saved(hub)
    return items, folders


def routes(ctx) -> list:
    @ctx.api
    async def listing(request):
        _, project, hub = ctx.open_project(request)
        if not getattr(hub, "ai_restored", False):
            async with hub.edit:
                await ctx.blocking(restore, ctx, project, hub)
        return {"jobs": [public(s) for s in hub.ai_jobs.values()], "gone": hub.ai_gone}

    @ctx.api
    async def cancel(request):
        """Stops a running job; a finished one is forgotten (its proposal thrown away)."""
        _, _, hub = ctx.open_project(request)
        state = hub.ai_jobs.get(request.path_params["jid"])
        if state is None:
            return {"cancelled": False}
        if not state["running"]:
            forget(hub, state["id"])
            return {"cancelled": False}
        return {"cancelled": await stop(state)}

    @ctx.api
    async def holding(request):
        _, _, hub = ctx.open_project(request)
        data = await ctx.body(request)
        window = data.get("window")
        if not (isinstance(window, str) and 1 <= len(window) <= 40):
            raise ctx.ApiError(400, "window: 창 id 가 필요합니다.")
        trees = data.get("trees") if isinstance(data.get("trees"), dict) else {}
        report = {}
        for tree in TREES:
            got = trees.get(tree) if isinstance(trees.get(tree), dict) else {}
            report[tree] = {name: {v for v in (got.get(name) or [])[:MAX_HELD] if isinstance(v, str) and len(v) <= 500}
                            for name in ("items", "folders")}
        if not any(r["items"] or r["folders"] for r in report.values()):
            hub.holding.pop(window, None)
        else:
            hub.holding[window] = {"at": time.monotonic(), "trees": report}
        for key in [k for k, r in hub.holding.items() if time.monotonic() - r["at"] > HOLD_FOR]:
            hub.holding.pop(key, None)
        return {"ok": True}

    base = ctx.base + "/ai"
    return [Route(base + "/jobs", listing, methods=["GET"]), Route(base + "/jobs/{jid}/cancel", cancel, methods=["POST"]),
            Route(base + "/holding", holding, methods=["POST"])]
