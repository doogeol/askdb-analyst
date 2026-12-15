"""그림 읽기: the background job of L2 (design spec images §2.4, piece 4).

Off until the person agrees, for one document, one source or all documents (`모든 문서에서 그림 읽기`), to
send pictures to the model connection that is chosen now; the agreement names that connection and holds only
while it stays the same. Only a connection whose model is marked as reading pictures (`backends.image_support`)
is used: otherwise nothing runs and the screen says why. The sync never reads pictures with a model.

The job, like the 의미 검색 worker: one per project, two pictures at a time, a cap per document (60 by default),
per run (300) and in time (4 h); each result is written to the picture's cache file as soon as it comes, so a
pause, a cancel or a closed app loses nothing done, and 다시 시작 goes on with what is left. A picture is known
by its sha: one read once is not read again for another document. When pictures were read the project is synced
(without pulling) so that they become searchable; if it cannot be now, the next sync does it.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import threading
import time
import uuid
from pathlib import Path

from . import imgread, osdep
from .config import Project
from .db import run_query

PER_DOC = 60
PER_DOC_MOST = 300
PER_RUN = 300
CONCURRENCY = 2
PICTURE_SECONDS = 300
RUN_SECONDS = 4 * 3600
CONSENT_TEXT = ("그림을 읽으면 이 프로젝트 문서의 그림(그림 파일, PDF·HTML·Office 문서 속 그림)이 그림마다 한 장씩 "
                "지금 고른 AI 연결 «{connection}» 으로 전송됩니다. {destination} 그림 속 비밀번호·개인정보는 가릴 수 "
                "없습니다. 회원 전용 규격서 등 사용권이 있는 문서는 보내도 되는지 직접 판단하세요. 모델이 읽은 내용은 "
                "틀릴 수 있어 '미검증' 또는 '기계 대조 통과'로만 표시합니다.")
JOBS: dict[str, dict] = {}
PAUSED_CHANGED = "paused: connection changed / consent withdrawn"
CHANGED_TEXT = "AI 연결이 바뀌었거나 동의가 거두어져 멈췄습니다. 다시 확인하고 동의한 뒤 시작하세요."
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def lock_of(project: Project) -> threading.RLock:
    """One lock per project around every read-modify-write of reading.json and the pictures' cache files."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key_of(project.root), threading.RLock())


def _write_json(target: Path, data: dict) -> None:
    temp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")  # never shared
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")
        osdep.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def key_of(root) -> str:
    return str(Path(root).resolve())


def folder(project: Project) -> Path:
    return project.root / "specs" / "img"


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# --- the agreement --------------------------------------------------------------------------------------

def consent(project: Project) -> dict:
    try:
        data = json.loads((folder(project) / "reading.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {"all": data.get("all") is True, "sources": [s for s in data.get("sources") or [] if isinstance(s, str)],
            "docs": [d for d in data.get("docs") or [] if isinstance(d, list) and len(d) == 2],
            "per_doc": _int(data.get("per_doc"), PER_DOC, 1, PER_DOC_MOST), "second": data.get("second") is True,
            "connection": data.get("connection") if isinstance(data.get("connection"), str) else None,
            "endpoint": data.get("endpoint") if isinstance(data.get("endpoint"), str) else None,
            "agreed_at": data.get("agreed_at"), "again": [s for s in data.get("again") or [] if imgread.SHA.fullmatch(str(s))],
            "running": data.get("running") is True}


def _int(value, default: int, low: int, high: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high else default


def save_consent(project: Project, data: dict) -> dict:
    target = folder(project)
    target.mkdir(parents=True, exist_ok=True)
    with lock_of(project):
        _write_json(target / "reading.json", data)
        return consent(project)


def update_consent(project: Project, change) -> dict:
    """reading.json read, changed by `change(data)` and written under the project's lock: a write never
    brings back what another one took away in between."""
    with lock_of(project):
        data = consent(project)
        change(data)
        return save_consent(project, data)


def agree(project: Project, connection: str, *, all_docs=None, source=None, doc=None, on: bool = True,
          per_doc=None, second=None, stamp: bool | None = None, endpoint: str | None = None) -> dict:
    """Change what may be read. `stamp` (by default: when anything is turned on) records the connection the
    person agreed to send to, with `endpoint`, what identifies where it goes (address, program)."""
    with lock_of(project):
        return _agree(project, connection, all_docs, source, doc, on, per_doc, second,
                      bool(on or all_docs) if stamp is None else stamp, endpoint)


def _agree(project, connection, all_docs, source, doc, on, per_doc, second, stamp, endpoint) -> dict:
    data = consent(project)
    if all_docs is not None:
        data["all"] = bool(all_docs)
    if source is not None:
        data["sources"] = [s for s in data["sources"] if s != source] + ([source] if on else [])
    if doc is not None:
        data["docs"] = [d for d in data["docs"] if d != list(doc)] + ([list(doc)] if on else [])
    if per_doc is not None:
        data["per_doc"] = _int(per_doc, data["per_doc"], 1, PER_DOC_MOST)
    if second is not None:
        data["second"] = bool(second)
    if stamp:
        data["connection"], data["endpoint"], data["agreed_at"] = connection, endpoint, _now()
    return save_consent(project, data)


def allowed(data: dict, source: str, path: str) -> bool:
    return data["all"] or source in data["sources"] or [source, path] in data["docs"]


# --- the picture's cache file ---------------------------------------------------------------------------

def _cache(project: Project, sha: str) -> dict:
    try:
        data = json.loads((folder(project) / f"{sha}.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(project: Project, sha: str, change: dict, unless_held: bool = False) -> bool:
    """Merge `change` into the picture's cache file. `unless_held`: not when the picture was held meanwhile
    (the job's result never overwrites a 읽지 않기). Whether it was written."""
    with lock_of(project):
        old = _cache(project, sha)
        if unless_held and old.get("hold"):
            return False
        data = {**old, "v": 1, **change}
        data = {k: v for k, v in data.items() if v is not None}
        _write_json(folder(project) / f"{sha}.json", data)
    stamp = folder(project) / "l2.stamp"  # the next sync sees a change (reuse.fingerprint) and rebuilds
    stamp.write_text(f"{time.time_ns()}-{sha}", encoding="utf-8", newline="\n")
    return True


def hold(project: Project, sha: str, on: bool) -> None:
    """읽지 않기 (or take it back): the picture is never sent; what was read of it is dropped."""
    _write_cache(project, sha, {"hold": True if on else None, **({"l2": None} if on else {})})


def again(project: Project, sha: str) -> None:
    """다시 읽기: read at the next run even though it was read (also after a change of model)."""
    def add(data: dict) -> None:
        if sha not in data["again"]:
            data["again"] = [*data["again"], sha][-1000:]

    update_consent(project, add)
    _write_cache(project, sha, {"hold": None})


# --- what there is to read ------------------------------------------------------------------------------

USES = ("SELECT i.image_sha, i.format, i.file, i.class, i.ocr_words, u.source, u.path, u.page, u.label, u.caption, "
        "u.labels, u.section_id, i.status FROM docs.images i JOIN docs.image_uses u USING (image_sha) "
        "WHERE NOT coalesce(i.decoration, false) AND i.file IS NOT NULL AND i.status <> 'skipped' "
        "ORDER BY u.source, u.path, u.use_id")
FIELDS = ("sha", "format", "file", "class", "words", "source", "path", "page", "label", "caption", "labels",
          "section_id", "status")


def uses(project: Project) -> list[dict]:
    try:
        rows = run_query(project.warehouse, USES, max_rows=200_000, timeout=60)["rows"]
    except Exception:  # no warehouse yet, or one built before the picture store
        return []
    return [dict(zip(FIELDS, row)) for row in rows]


def plan(project: Project, data: dict | None = None, every: bool = False) -> dict:
    """{"queue": [use of each picture to read, one per sha], "counts": {...}}. `every`: as if all documents
    were agreed (the estimate of 모든 문서에서 그림 읽기)."""
    data = data or consent(project)
    counts = {"pictures": 0, "read": 0, "agreed": 0, "conflict": 0, "failed": 0, "held": 0, "pending": 0,
              "over_cap": 0, "unsynced": 0, "documents": 0, "by_class": {}}
    per_doc: dict = {}
    seen: set = set()
    queue = []
    for use in uses(project):
        sha = use["sha"]
        if sha in seen:
            continue
        seen.add(sha)
        counts["pictures"] += 1
        cache = _cache(project, sha)
        l2 = cache.get("l2") if isinstance(cache.get("l2"), dict) else None
        if cache.get("hold"):
            counts["held"] += 1
            continue
        if l2 and sha not in data["again"]:
            status = l2.get("status")
            if status in counts:
                counts[status] += 1
            if status != "failed":
                counts["by_class"][l2.get("class") or "?"] = counts["by_class"].get(l2.get("class") or "?", 0) + 1
            if use["status"] not in ("read", "agreed", "conflict") and status != "failed":
                counts["unsynced"] += 1
            continue
        if use["format"] == "svg":  # its words are its own text already; a model needs a raster
            continue
        if not (every or allowed(data, use["source"], use["path"])):
            continue
        key = (use["source"], use["path"])
        per_doc[key] = per_doc.get(key, 0) + 1
        if per_doc[key] > data["per_doc"]:
            counts["over_cap"] += 1
            continue
        counts["pending"] += 1
        queue.append(use)
    counts["documents"] = len(per_doc)
    return {"queue": queue, "counts": counts}


def context_of(project: Project, use: dict) -> tuple[dict, list]:
    """(what goes with the picture, the rows of the document's tables to check values against)."""
    around = ""
    rows: list = []
    lit = lambda v: "'" + str(v).replace("'", "''") + "'"  # noqa: E731
    try:
        if use.get("section_id") is not None:
            got = run_query(project.warehouse, "SELECT c.content FROM docs.chunk_meta m JOIN docs.chunks c USING (chunk_id) "
                            f"WHERE m.source = {lit(use['source'])} AND m.path = {lit(use['path'])} AND m.section_id = "
                            f"{int(use['section_id'])} AND m.kind <> 'image' ORDER BY c.chunk_id LIMIT 3", max_rows=3)["rows"]
            around = "\n".join(r[0] for r in got)[:1200]
        rows = [list(r[0] or []) for r in run_query(
            project.warehouse, f"SELECT cells FROM docs.spec_rows WHERE source = {lit(use['source'])} AND path = "
            f"{lit(use['path'])} LIMIT 3000", max_rows=3000)["rows"]]
    except Exception:  # a warehouse without the spec tables
        pass
    try:
        words = json.loads(use.get("words") or "[]")
    except ValueError:
        words = []
    where = " · ".join(p for p in (use["path"], f"{use['page']}쪽" if use.get("page") else "", use.get("label") or "") if p)
    return ({"caption": use.get("caption") or "", "where": where, "around": around, "words": words,
             "labels": use.get("labels") or "", "rule_class": use.get("class") if use.get("class") != "decoration" else None},
            rows)


# --- the job ----------------------------------------------------------------------------------------------

def state(project: Project) -> dict:
    job = JOBS.get(key_of(project.root))
    if not job:
        return {"state": "idle", "done": 0, "total": 0, "failed": 0, "item": "", "error": None}
    return {k: job.get(k) for k in ("state", "done", "total", "failed", "item", "error", "started_at", "ended_at")}


def running(project: Project) -> bool:
    return state(project)["state"] == "running"


class _Skip(Exception):
    """This picture may no longer be sent (held, or its document no longer agreed)."""


class _Changed(Exception):
    """The connection is no longer the one agreed to, or the agreement was withdrawn: the job pauses."""


def may_send(project: Project, use: dict, agreed: dict, endpoint=None) -> str:
    """Checked right before every send: "ok", "skip" (this picture) or "changed" (the whole job). Re-reads
    the agreement and the picture's cache file, and `endpoint()` (where the current connection goes)."""
    now = consent(project)
    if (now["connection"] != agreed["connection"] or now["endpoint"] != agreed["endpoint"]
            or not (now["all"] or now["sources"] or now["docs"])):
        return "changed"
    if endpoint is not None and endpoint() != agreed["endpoint"]:
        return "changed"
    if not allowed(now, use["source"], use["path"]) or _cache(project, use["sha"]).get("hold"):
        return "skip"
    return "ok"


async def run(project: Project, call, model: str, second_call=None, on_done=None, endpoint=None) -> None:
    """Read what `plan` gives, two at a time, until done, cancelled, or over a cap. Before every send the
    agreement is checked again (`may_send`): a picture held or no longer agreed is skipped; a changed
    connection or a withdrawn agreement pauses the job."""
    key = key_of(project.root)
    job = JOBS[key]
    data = consent(project)
    queue = (await asyncio.to_thread(plan, project, data))["queue"][:PER_RUN]
    job.update(total=len(queue), done=0, failed=0)
    gate = asyncio.Semaphore(CONCURRENCY)
    deadline = time.monotonic() + RUN_SECONDS
    stopped: list[str] = []
    from . import imgstore  # noqa: F401  (the cache format is the store's)

    def guarded(fn, use: dict):
        async def send(prompt: str, sent):
            verdict = await asyncio.to_thread(may_send, project, use, data, endpoint)
            if verdict == "changed":
                raise _Changed()
            if verdict == "skip":
                raise _Skip()
            return await fn(prompt, sent)
        return send

    async def one(use: dict) -> None:
        async with gate:
            if time.monotonic() > deadline or stopped:
                return
            job["item"] = f"{use['path']}" + (f" · {use['page']}쪽" if use.get("page") else "")
            try:
                raw = (folder(project) / use["file"]).read_bytes()
            except OSError:
                job["failed"] += 1
                return
            sent = await asyncio.to_thread(imgread.sendable, raw, use["format"])
            if sent is None:
                await asyncio.to_thread(_write_cache, project, use["sha"], {"l2": {
                    "status": "failed", "why": "보낼 수 없는 형식이거나 너무 큽니다", "model": model,
                    "prompt_rev": imgread.PROMPT_REV, "read_at": _now()}}, True)
                job["failed"] += 1
                job["done"] += 1
                return
            context, rows = await asyncio.to_thread(context_of, project, use)
            try:
                l2 = await asyncio.wait_for(imgread.read_one(
                    guarded(call, use), sent, context, model=model,
                    second_call=guarded(second_call, use) if second_call else None, table_rows=rows), PICTURE_SECONDS)
            except asyncio.CancelledError:
                raise
            except _Skip:
                job["done"] += 1
                return
            except _Changed:
                stopped.append("changed")
                return
            except Exception as exc:  # one picture's failure never stops the others
                l2 = {"status": "failed", "why": f"{type(exc).__name__}: {str(exc)[:200]}", "model": model,
                      "prompt_rev": imgread.PROMPT_REV, "read_at": _now()}
            if not await asyncio.to_thread(_write_cache, project, use["sha"], {"l2": l2}, True):
                job["done"] += 1  # held while it was read: what came is dropped
                return
            job["failed"] += l2["status"] == "failed"
            job["done"] += 1
            job["read"] = job.get("read", 0) + (l2["status"] != "failed")

    try:
        await asyncio.gather(*(one(use) for use in queue))
        if stopped:
            job.update(state=PAUSED_CHANGED, error=CHANGED_TEXT)
        else:
            job["state"] = "done"
        done = {u["sha"] for u in queue}

        def finish(rest: dict) -> None:  # read fresh under the lock: nothing turned off comes back
            if not stopped:
                rest["again"] = [s for s in rest["again"] if s not in done]
            rest["running"] = False

        await asyncio.to_thread(update_consent, project, finish)
    except asyncio.CancelledError:
        job["state"] = "paused"
        raise
    except Exception as exc:
        job.update(state="failed", error=str(exc)[:300])
    finally:
        job["ended_at"] = _now()
        job["item"] = ""
        if job.get("read") and on_done:
            on_done()


def start(project: Project, call, model: str, second_call=None, on_done=None, endpoint=None) -> dict:
    """Start (or go on with) the job; already running: as it is."""
    key = key_of(project.root)
    if running(project):
        return state(project)
    JOBS[key] = job = {"state": "running", "done": 0, "total": 0, "failed": 0, "item": "", "error": None,
                       "started_at": _now(), "ended_at": None}
    update_consent(project, lambda d: d.update(running=True))
    job["task"] = asyncio.get_running_loop().create_task(run(project, call, model, second_call, on_done, endpoint))
    return state(project)


def pause(project: Project) -> dict:
    job = JOBS.get(key_of(project.root))
    if job and job.get("state") == "running" and job.get("task"):
        job["task"].cancel()
        job["state"] = "paused"
    update_consent(project, lambda d: d.update(running=False))
    return state(project)
