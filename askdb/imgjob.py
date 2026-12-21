"""그림 읽기: the background job of L2 (design spec images §2.4, piece 4).

Off until the person agrees, for one document, one source or all documents (`모든 문서에서 그림 읽기`), to
send pictures to the model connection that is chosen now; the agreement names that connection and holds only
while it stays the same. Only a connection whose model is marked as reading pictures (`backends.image_support`)
is used: otherwise nothing runs and the screen says why. The sync never reads pictures with a model.

The job, like the 의미 검색 worker: one per project, a cap per document (60 by default), per run (300) and in
time (4 h); each result is written to the picture's cache file as soon as it comes, so a pause, a cancel or a
closed app loses nothing done, and 다시 시작 goes on with what is left. A picture is known by its sha: one read
once is not read again for another document, nor (같은 그림 재사용) in another project by the same model. When
pictures were read the project is synced (without pulling) so that they become searchable; if it cannot be now,
the next sync does it.

Speed (release notes 0.8.7): before the model every picture is triaged (imgtriage) and, by the policy of
설정 › 그림 읽기, read by the model, left to its OCR words or skipped, with the counts shown before starting; the
queue goes by usefulness (`order`) and a picture an answer shows can be read on demand (`read_now`); up to
`parallel` requests at a time (4 by default), small pictures several to a request; a connection's 요청 한도
makes only this job wait; 느림 감지 says what to do when a picture takes more than SLOW_SECONDS on average.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import imgread, imgtriage, osdep, progress
from .config import Project
from .db import run_query

PER_DOC = 60
PER_DOC_MOST = 300
PER_RUN = 300
CONCURRENCY = 4  # requests at a time by default (설정: 1 … PARALLEL_MOST)
PARALLEL_MOST = 20  # the app's global limit of concurrent runs
BATCH = 4  # small pictures in one request (묶음 읽기) when the call takes several
SMALL_SIDE = 768  # a picture whose longer side is at most this (and SMALL_BYTES) may share a request
SMALL_BYTES = 300_000
PREFETCH_MOST = 50  # more candidates than this: 미리 모두 읽기 is off unless the person turns it on
SIDES = (768, 1024)  # the longer side a picture is sent at (큰 그림 줄이기: 768)
SLOW_SECONDS = 20  # an average per picture above this shows the 느림 감지 hint
TRIAGE_PIXELS = 20_000  # pixels sampled for the statistics of one picture (a 160 x 120 grid is enough)
TRIAGE_BUDGET = 1.5  # seconds of pixel statistics one `plan` may spend (the rest next time)
PICTURE_SECONDS = None  # a test's value; else 설정 › 답변 › 시간 제한 '그림 한 장 읽기' (default none)


SKIPPED = "건너뜀 (상태 표시줄의 건너뛰기)"
SILENT_PICTURE = 300  # seconds of one picture after which the progress says it does not end (no limit set)


def picture_seconds() -> float | None:
    from . import waits

    return PICTURE_SECONDS if PICTURE_SECONDS is not None else waits.get("picture")
RUN_SECONDS = 4 * 3600
CONSENT_TEXT = ("그림을 읽으면 이 프로젝트 문서의 그림(그림 파일, PDF·HTML·Office 문서 속 그림)이 한 장씩 또는 작은 "
                "그림 몇 장씩 묶여 지금 고른 AI 연결 «{connection}» 으로 전송됩니다. {destination} 그림 속 비밀번호·개인정보는 가릴 수 "
                "없습니다. 회원 전용 규격서 등 사용권이 있는 문서는 보내도 되는지 직접 판단하세요. 이 기능은 모델을 학습시키지 않습니다. 모델이 읽은 내용은 "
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
    from . import imgstore

    return imgstore.folder_of(project.root)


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
            "excluded_sources": [s for s in data.get("excluded_sources") or [] if isinstance(s, str)],
            "docs": [d for d in data.get("docs") or [] if isinstance(d, list) and len(d) == 2],
            "per_doc": _int(data.get("per_doc"), PER_DOC, 1, PER_DOC_MOST), "second": data.get("second") is True,
            "connection": data.get("connection") if isinstance(data.get("connection"), str) else None,
            "endpoint": data.get("endpoint") if isinstance(data.get("endpoint"), str) else None,
            "agreed_at": data.get("agreed_at"), "again": [s for s in data.get("again") or [] if imgread.SHA.fullmatch(str(s))],
            "running": data.get("running") is True, "policy": imgtriage.policy_of(data.get("policy")),
            "parallel": _int(data.get("parallel"), CONCURRENCY, 1, PARALLEL_MOST),
            "batch": data.get("batch") is not False, "reuse": data.get("reuse") is not False,
            "prefetch": data.get("prefetch") if isinstance(data.get("prefetch"), bool) else None,
            "side": data.get("side") if data.get("side") in SIDES else imgread.SEND_SIDE}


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


_KEEP = object()


def tune(project: Project, policy=None, parallel=None, batch=None, reuse=None, prefetch=_KEEP, side=None) -> dict:
    """The speed settings of 설정 › 그림 읽기 (none of them widens what may be sent): which kinds the model reads
    (`policy`, imgtriage), requests at a time, 묶음 읽기, 같은 그림 재사용, 미리 모두 읽기 (None: by the count)."""
    def change(data: dict) -> None:
        if isinstance(policy, dict):
            data["policy"] = imgtriage.policy_of({**data["policy"], **policy})
        if parallel is not None:
            data["parallel"] = _int(parallel, data["parallel"], 1, PARALLEL_MOST)
        for name, value in (("batch", batch), ("reuse", reuse)):
            if isinstance(value, bool):
                data[name] = value
        if side in SIDES:
            data["side"] = side
        if prefetch is not _KEEP:
            data["prefetch"] = prefetch if isinstance(prefetch, bool) else None
    return update_consent(project, change)


def prefetching(data: dict, counts: dict) -> bool:
    """미리 모두 읽기: as the person set it, else on only for a small project (PREFETCH_MOST candidates)."""
    if isinstance(data.get("prefetch"), bool):
        return data["prefetch"]
    return counts.get("pending", 0) <= PREFETCH_MOST


def _agree(project, connection, all_docs, source, doc, on, per_doc, second, stamp, endpoint) -> dict:
    data = consent(project)
    # Consent is specific to the destination. A new grant cannot transfer older grants.
    if (stamp and (connection, endpoint) != (data["connection"], data["endpoint"])) or all_docs is False:
        data.update(all=False, sources=[], docs=[])
    if all_docs is not None:
        data["all"] = bool(all_docs)
    if source is not None:
        data["sources"] = [s for s in data["sources"] if s != source] + ([source] if on else [])
        data["excluded_sources"] = [s for s in data["excluded_sources"] if s != source]
        if not on:
            data["excluded_sources"].append(source)
            data["docs"] = [d for d in data["docs"] if d[0] != source]
    if doc is not None and doc[0] not in data["excluded_sources"]:
        data["docs"] = [d for d in data["docs"] if d != list(doc)] + ([list(doc)] if on else [])
    if per_doc is not None:
        data["per_doc"] = _int(per_doc, data["per_doc"], 1, PER_DOC_MOST)
    if second is not None:
        data["second"] = bool(second)
    if stamp:
        data["connection"], data["endpoint"], data["agreed_at"] = connection, endpoint, _now()
    return save_consent(project, data)


def allowed(data: dict, source: str, path: str) -> bool:
    return source not in data.get("excluded_sources", ()) and (
        data["all"] or source in data["sources"] or [source, path] in data["docs"])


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


def _write_triage(project: Project, sha: str, triage: dict) -> None:
    """The triage of a picture kept in its cache file. Not a reading: the stamp that makes a sync rebuild is
    not touched."""
    with lock_of(project):
        old = _cache(project, sha)
        if old.get("triage") == triage:
            return
        with contextlib.suppress(OSError):
            folder(project).mkdir(parents=True, exist_ok=True)
            _write_json(folder(project) / f"{sha}.json", {**old, "v": 1, "triage": triage})


# --- 같은 그림 재사용: readings by content across projects ------------------------------------------------
_SHARED_GUARD = threading.Lock()


def shared_folder() -> Path:
    """Readings of this PC by picture sha (the picture itself is never kept here), so that the same picture
    in another document or project is not sent again: `<settings folder>/picture-readings/<sha>.json`,
    {"<model>|<prompt rev>": l2}. A reading is reused only for the same model and prompt revision."""
    from .backends import settings_path
    return settings_path().parent / "picture-readings"


def _shared_key(model: str) -> str:
    return f"{model}|{imgread.PROMPT_REV}"


def shared_get(sha: str, model: str) -> dict | None:
    try:
        data = json.loads((shared_folder() / f"{sha}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = data.get(_shared_key(model)) if isinstance(data, dict) else None
    return found if isinstance(found, dict) and found.get("status") not in (None, "failed") else None


def shared_put(sha: str, model: str, l2: dict) -> None:
    if not imgread.SHA.fullmatch(sha) or l2.get("status") in (None, "failed"):
        return
    target = shared_folder()
    with _SHARED_GUARD, contextlib.suppress(OSError):
        target.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads((target / f"{sha}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        data[_shared_key(model)] = {k: v for k, v in l2.items() if k not in ("reused",)}
        _write_json(target / f"{sha}.json", dict(list(data.items())[-4:]))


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
        "u.labels, u.section_id, i.status, i.width, i.height, i.bytes FROM docs.images i JOIN docs.image_uses u USING (image_sha) "
        "WHERE NOT coalesce(i.decoration, false) AND i.file IS NOT NULL AND i.status <> 'skipped' "
        "ORDER BY u.source, u.path, u.use_id")
FIELDS = ("sha", "format", "file", "class", "words", "source", "path", "page", "label", "caption", "labels",
          "section_id", "status", "width", "height", "bytes")


def uses(project: Project) -> list[dict]:
    try:
        rows = run_query(project.warehouse, USES, max_rows=200_000, timeout=60)["rows"]
    except Exception:  # no warehouse yet, or one built before the picture store
        return []
    return [dict(zip(FIELDS, row)) for row in rows]


def _words_of(use: dict) -> list:
    words = use.get("words")
    if isinstance(words, str):
        try:
            words = json.loads(words or "[]")
        except ValueError:
            words = []
    return words if isinstance(words, list) else []


def triage_of(project: Project, use: dict, repeats: int, cache: dict, budget: list) -> dict:
    """The triage kind of a picture (imgtriage): kept in its cache file once its pixels were looked at;
    `budget` [seconds] is what is left for pixel statistics in this pass (the rest decide without pixels)."""
    words = _words_of(use)
    item = {"format": use.get("format"), "width": use.get("width"), "height": use.get("height"),
            "bytes": use.get("bytes"), "words": words, "class": use.get("class"), "caption": use.get("caption"),
            "repeats": repeats, "ocr_done": bool(words) or use.get("status") not in (None, "listed")}
    kept = cache.get("triage")
    if (isinstance(kept, dict) and kept.get("rev") == imgtriage.TRIAGE_REV and kept.get("words") == len(words)
            and kept.get("repeats") == min(repeats, 3) and kept.get("kind") in imgtriage.KINDS):
        return {**kept, "item": item}
    feats = None
    if budget[0] > 0 and use.get("file") and use.get("format") in ("png", "jpg", "gif", "webp", "bmp"):
        begun = time.monotonic()
        try:
            feats = imgtriage.features((folder(project) / use["file"]).read_bytes(), use.get("format"),
                                       use.get("width"), use.get("height"), budget_pixels=TRIAGE_PIXELS)
        except OSError:
            feats = None
        budget[0] -= time.monotonic() - begun
    kind, why = imgtriage.kind_of(item, feats)
    found = {"rev": imgtriage.TRIAGE_REV, "kind": kind, "why": why, "words": len(words), "repeats": min(repeats, 3)}
    if feats is not None or use.get("format") not in ("png", "jpg", "gif", "webp", "bmp"):
        _write_triage(project, use["sha"], found)
    return {**found, "item": item}


def plan(project: Project, data: dict | None = None, every: bool = False, only=None,
         budget: float = TRIAGE_BUDGET) -> dict:
    """{"queue": [use of each picture the model reads, one per sha], "counts": {...}}. `every`: as if all
    documents were agreed (the estimate of 모든 문서에서 그림 읽기). `only`: these shas (읽어 달라는 그림).
    `budget`: seconds of pixel statistics for pictures not triaged yet (the job passes 0: the card's last
    look already kept them, and the job must not wait).
    Before the model: every picture not read yet is triaged (imgtriage) and, by the policy of 설정 › 그림 읽기,
    given to the model, left to its OCR words (OCR로 충분) or skipped (장식·아이콘, 글자 없는 사진)."""
    data = data or consent(project)
    counts = {"pictures": 0, "read": 0, "agreed": 0, "conflict": 0, "failed": 0, "held": 0, "pending": 0,
              "over_cap": 0, "unsynced": 0, "documents": 0, "by_class": {},
              "triage": {"model": 0, "ocr": 0, "skip": 0, "by_kind": {}}}
    per_doc: dict = {}
    seen: set = set()
    queue = []
    listed = uses(project)
    docs_of: dict = {}
    for use in listed:
        docs_of.setdefault(use["sha"], set()).add((use["source"], use["path"]))
    # The same image can occur under two source names. Select a permitted occurrence first.
    grants = {**data, "all": True} if every else data
    listed = sorted(listed, key=lambda u: not allowed(grants, u["source"], u["path"]))
    budget = [budget]
    only = set(only) if only else None
    for use in listed:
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
        if only is not None and sha not in only:
            continue
        if not allowed(grants, use["source"], use["path"]):
            continue
        triage = triage_of(project, use, len(docs_of.get(sha, ())), cache, budget)
        action = imgtriage.action_of(triage["kind"], data["policy"], triage["item"])
        if only is not None and action != "model" and triage["kind"] != "decoration":
            action = "model"  # asked for by name (a picture of an answer): read unless it is an icon
        counts["triage"][action] += 1
        row = counts["triage"]["by_kind"].setdefault(triage["kind"], {"model": 0, "ocr": 0, "skip": 0})
        row[action] += 1
        if action != "model":
            continue
        key = (use["source"], use["path"])
        per_doc[key] = per_doc.get(key, 0) + 1
        if per_doc[key] > data["per_doc"] and only is None:
            counts["over_cap"] += 1
            continue
        counts["pending"] += 1
        queue.append({**use, "kind": triage["kind"]})
    counts["documents"] = len(per_doc)
    counts["triage"]["candidates"] = sum(counts["triage"][k] for k in ("model", "ocr", "skip"))
    return {"queue": queue, "counts": counts}


# --- what is read first -------------------------------------------------------------------------------------

def wanted(project: Project, chats_most: int = 60) -> dict:
    """{"shas": {sha: weight}, "docs": {(source, path): weight}} from the recent conversations of the project:
    a picture an answer cited (3), a document an answer's evidence came from (2). Read only, never sent."""
    shas: dict = {}
    docs: dict = {}
    try:  # read only: the conversation files themselves (the chat store's constructor may write)
        files = sorted(Path(project.chats).glob("c*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
        for path in files[:chats_most]:
            for line in path.read_bytes().split(b"\n")[-40:]:
                try:
                    entry = json.loads(line.decode("utf-8"))
                except ValueError:
                    continue
                for item in (entry.get("evidence") or []) if isinstance(entry, dict) else []:
                    if not isinstance(item, dict):
                        continue
                    if isinstance(item.get("image"), str) and imgread.SHA.fullmatch(item["image"]):
                        shas[item["image"]] = 3
                    if item.get("source") and item.get("path"):
                        docs[(item["source"], item["path"])] = 2
    except Exception:  # noqa: BLE001 (no conversations, or files of another version: nothing is first)
        pass
    return {"shas": shas, "docs": docs}


def _changed_recently(project: Project, queue: list, days: int = 14) -> set:
    """The documents of `queue` whose file changed in the last `days` (a folder source only)."""
    roots = {}
    with contextlib.suppress(Exception, SystemExit):  # load() says "not a project" with SystemExit
        for source in project.load().get("sources", []):
            if isinstance(source, dict) and isinstance(source.get("path"), str) and source.get("name"):
                roots[source["name"]] = Path(source["path"])
    since, out = time.time() - days * 86400, set()
    for key in {(u["source"], u["path"]) for u in queue}:
        root = roots.get(key[0])
        with contextlib.suppress(OSError, ValueError):
            if root is not None and (root / key[1]).stat().st_mtime >= since:
                out.add(key)
    return out


def order(project: Project, queue: list, urgent=()) -> list:
    """The queue by usefulness: pictures asked for now (읽어 달라는 그림), pictures cited by past answers, those of
    documents the person asked about, those of recently changed documents, then the rest in listing order."""
    want = wanted(project)
    recent = _changed_recently(project, queue)
    urgent = set(urgent)

    def score(use: dict) -> int:
        key = (use["source"], use["path"])
        return (10 if use["sha"] in urgent else 0) + want["shas"].get(use["sha"], 0) + want["docs"].get(key, 0) \
            + (1 if key in recent else 0)
    return sorted(queue, key=lambda u: -score(u))  # stable: the listing order within a score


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

STREAK = 5  # the same failure this many times in a row stops the job (not a time limit)
TRIALS: dict[str, dict] = {}
JOB_FILE = "imgread-job.json"  # in project.local: pid and the last beat, to tell a job that ended with its app
LOG_FILE = "imgread.log"
LOG_MOST = 64_000
NO_IMAGES = "그림을 읽을 수 있는 모델이 아닙니다"
# What the transports and the models say when a picture cannot go to them (OpenCode, an OpenAI-style server,
# Claude Code, askdb's own refusals). Only to name the reason sooner: an unmatched one still stops after STREAK.
REJECTS = re.compile(
    r"(image|vision|multimodal|multi-modal|attachment|picture)[^\n]{0,60}(not supported|unsupported|does not support|"
    r"doesn't support|not allowed|cannot|can't|invalid|not enabled)|(does not support|doesn't support|unsupported|"
    r"not support)[^\n]{0,40}(image|vision|multimodal|attachment)|image_url|사진을 보낼 수 없습니다|사진 입력이 없는|"
    r"사진을 읽는지|이미지[^\n]{0,20}(지원하지|읽을 수 없|보낼 수 없)", re.I)
INTERRUPTED = ("앱이 닫히거나 멈춰서 그림 읽기가 {at}에 중단되었습니다 ({done}/{total}장 처리). 읽은 것은 남아 있습니다.")


def _job_path(project: Project) -> Path:
    return project.local / JOB_FILE


def _save_job(project: Project, job: dict) -> None:
    """The job as the next start of the app sees it: never a picture, only counts, the pid and the time."""
    keep = {k: job.get(k) for k in ("state", "done", "total", "failed", "errors", "started_at", "ended_at", "last_error")}
    keep.update(pid=os.getpid(), beat=_now())
    with contextlib.suppress(OSError):
        project.local.mkdir(parents=True, exist_ok=True)
        _write_json(_job_path(project), keep)


def _saved_job(project: Project) -> dict:
    try:
        data = json.loads(_job_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _interrupted(project: Project) -> str | None:
    """The note of a job that a closed or crashed app left as running; the file is marked so it is said once
    per start of the job (the note itself stays with the job until the next start)."""
    saved = _saved_job(project)
    if saved.get("state") != "running":
        return None
    if saved.get("pid") == os.getpid() and key_of(project.root) in JOBS:
        return None
    saved["state"] = "interrupted"
    with contextlib.suppress(OSError):
        _write_json(_job_path(project), saved)
    note = INTERRUPTED.format(at=str(saved.get("beat") or "?")[:16].replace("T", " "),
                              done=_int(saved.get("done"), 0, 0, 10**9), total=_int(saved.get("total"), 0, 0, 10**9))
    log(project, f"interrupted: the last run (pid {saved.get('pid')}) ended without finishing at {saved.get('beat')}")
    return note


def log(project: Project, line: str) -> None:
    """One line of the job's log (진단 결과). Never a picture, a document's words or its name: counts, sizes,
    the first 12 characters of a picture's sha, and the error a transport gave."""
    from .backends import redact
    text = f"{_now()} {redact(line)[:500]}".replace("\r", " ").replace("\n", " ") + "\n"
    target = project.local / LOG_FILE
    with contextlib.suppress(OSError):
        project.local.mkdir(parents=True, exist_ok=True)
        with _LOG_GUARD:
            if target.is_file() and target.stat().st_size > LOG_MOST:
                kept = target.read_text(encoding="utf-8", errors="replace")[-LOG_MOST // 2:]
                target.write_text(kept[kept.find("\n") + 1:], encoding="utf-8", newline="\n")
            with open(target, "a", encoding="utf-8", newline="\n") as file:
                file.write(text)


_LOG_GUARD = threading.Lock()


def log_tail(project: Project, lines: int = 30) -> list[str]:
    try:
        return (project.local / LOG_FILE).read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


def classify(exc: BaseException) -> tuple[str, str]:
    """(kind, words) of a failure of the transport: timeout | no_images | connection | error."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        from . import waits

        return "timeout", waits.message("picture", picture_seconds() or 0)
    text = " ".join(str(exc).split())[:300]
    if REJECTS.search(text):
        return "no_images", f"{NO_IMAGES}: {text}"
    from .backends import BackendError
    if isinstance(exc, BackendError):
        return "connection", text or type(exc).__name__
    return "error", f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _same(text: str) -> str:
    return re.sub(r"\d+", "#", text)


def state(project: Project) -> dict:
    key = key_of(project.root)
    job = JOBS.get(key)
    if not job:
        note = _interrupted(project)
        out = {"state": "idle", "done": 0, "total": 0, "failed": 0, "errors": 0, "item": "", "error": None,
               "note": note, "current": [], "item_seconds": 0, "rate": None, "last_error": None, "kind": None,
               "recent": [], "slow": False, "waiting_seconds": 0, "per_picture": None, "eta_seconds": None}
        if note:
            JOBS[key] = {**out}
        return out
    task = job.get("task")
    if job.get("state") == "running" and task is not None and task.done():  # it ended without saying how
        cause = None if task.cancelled() else task.exception()
        job.update(state="failed", kind="error", ended_at=_now(),
                   error="그림 읽기 작업이 예기치 않게 끝났습니다" + (f": {type(cause).__name__}: {cause}"[:300] if cause else "."))
    now = time.monotonic()
    current = job.get("current") or {}
    started = job.get("started_mono")
    rate = None
    if started and job.get("done"):
        rate = round(job["done"] / max((now - started) / 60, 1 / 60), 1)
    out = {k: job.get(k) for k in ("state", "done", "total", "failed", "item", "error", "started_at", "ended_at",
                                   "errors", "last_error", "last_error_at", "kind", "note", "streak", "changed",
                                   "read", "reused", "calls", "parallel", "batch_most", "triage", "only")}
    per_picture = (job.get("call_seconds") or 0) / job["called"] if job.get("called") else None
    left = max((job.get("total") or 0) - (job.get("done") or 0), 0)
    waiting = (job.get("waiting_until") or 0) - now
    out.update(errors=job.get("errors") or 0, current=[label for label, _ in current.values()][:PARALLEL_MOST],
               item_seconds=int(max((now - at for _, at in current.values()), default=0)), rate=rate,
               running_seconds=int(now - started) if started and job.get("state") == "running" else None,
               per_picture=round(per_picture, 1) if per_picture is not None else None,
               eta_seconds=int(left / rate * 60) if rate and job.get("state") == "running" else None,
               slow=bool(per_picture is not None and per_picture > SLOW_SECONDS and (job.get("calls") or 0) >= 2),
               waiting_seconds=int(waiting) + 1 if waiting > 0 and job.get("state") == "running" else 0,
               recent=list(job.get("recent") or [])[:RECENT_MOST])
    return out


def running(project: Project) -> bool:
    return state(project)["state"] == "running"


class _Skip(Exception):
    """This picture may no longer be sent (held, or its document no longer agreed)."""


class _Changed(Exception):
    """The connection is no longer the one agreed to, or the agreement was withdrawn: the job pauses."""


REFUSALS = {  # why `why_not` says no: every reason a picture is not sent at the moment of sending
    "connection": "동의한 AI 연결과 지금 연결이 다릅니다.",
    "endpoint": "동의한 뒤 연결의 주소·프로그램·모델이 바뀌었습니다.",
    "withdrawn": "그림 읽기 동의가 모두 거두어졌습니다.",
    "not_agreed": "이 그림의 문서는 동의한 범위에 없습니다.",
    "held": "이 그림은 ‘읽지 않기’로 표시되어 있습니다.",
}


def why_not(project: Project, use: dict, agreed: dict, endpoint=None) -> tuple[str, str | None]:
    """("ok" | "skip" | "changed", the REFUSALS key). Re-reads the agreement and the picture's cache file, and
    `endpoint()` (where the current connection goes)."""
    now = consent(project)
    if now["connection"] != agreed["connection"]:
        return "changed", "connection"
    if now["endpoint"] != agreed["endpoint"]:
        return "changed", "endpoint"
    if not (now["all"] or now["sources"] or now["docs"]):
        return "changed", "withdrawn"
    if endpoint is not None and endpoint() != agreed["endpoint"]:
        return "changed", "endpoint"
    if not allowed(now, use["source"], use["path"]):
        return "skip", "not_agreed"
    from . import asset_visibility

    if "image:" + use["sha"] in asset_visibility.load(project.root)["hidden"]:
        return "skip", "held"
    if _cache(project, use["sha"]).get("hold"):
        return "skip", "held"
    return "ok", None


def may_send(project: Project, use: dict, agreed: dict, endpoint=None) -> str:
    """Checked right before every send: "ok", "skip" (this picture) or "changed" (the whole job)."""
    return why_not(project, use, agreed, endpoint)[0]


def _label(use: dict) -> str:
    return f"{use['path']}" + (f" · {use['page']}쪽" if use.get("page") else "")


def _sent_info(use: dict, raw: bytes | None, sent) -> dict:
    """What goes (or would go) to the model, without a pixel: format, type, sizes."""
    from . import imgtools
    found = imgtools.sniff(sent.data) if sent is not None else None
    return {"file": _label(use), "format": use.get("format"), "bytes_original": len(raw) if raw is not None else None,
            "type": sent.type if sent is not None else None, "bytes": len(sent.data) if sent is not None else None,
            "width": getattr(found, "width", None), "height": getattr(found, "height", None)}


def _prepare(project: Project, use: dict, side: int = imgread.SEND_SIDE) -> dict:
    """The picture as it would go (read, made smaller), without sending: {"raw", "sent", "info", "why"}."""
    try:
        raw = (folder(project) / use["file"]).read_bytes()
    except OSError as exc:
        return {"raw": None, "sent": None, "info": _sent_info(use, None, None),
                "why": f"그림 파일을 열 수 없습니다 ({exc.strerror or exc})", "missing": True}
    side = imgread.side_for(use.get("width"), use.get("height"), _words_of(use), side)
    try:
        sent, broke = imgread.sendable(raw, use["format"], max_side=side), None
    except Exception as exc:  # noqa: BLE001 (a converter that broke is this picture's failure)
        sent, broke = None, f"{type(exc).__name__}: {exc}"[:200]
    why = None if sent is not None else "보낼 수 없는 형식이거나 너무 큽니다" + (f" ({broke})" if broke else "")
    return {"raw": raw, "sent": sent, "info": _sent_info(use, raw, sent), "why": why}


def small(use: dict) -> bool:
    """A picture that may share a request with others (묶음 읽기): its longer side and its bytes are small."""
    side = max(use.get("width") or 0, use.get("height") or 0)
    return 0 < side <= SMALL_SIDE and (use.get("bytes") or 0) <= SMALL_BYTES


async def _read(project: Project, use: dict, call, model: str, second_call, data: dict, endpoint, on_sent=None) -> dict:
    """One picture through the whole path (`_read_many` of one)."""
    return (await _read_many(project, [use], call, model, second_call, data, endpoint, on_sent))[0]


async def _read_many(project: Project, batch: list, call, model: str, second_call, data: dict, endpoint,
                     on_sent=None) -> list[dict]:
    """Pictures through the whole path, in one request when there are several. For each: {"outcome": "read" |
    "answer" (the model answered, unusable) | "unsendable" | "skip" | "changed" | "missing" | "failure" |
    "limited" (the connection said: too many requests), "l2", "kind", "why", "sent", "retry_after"}. Never
    raises but for a cancel."""
    out: list = [None] * len(batch)
    ready = []
    for at, use in enumerate(batch):
        got = await asyncio.to_thread(_prepare, project, use, data.get("side", imgread.SEND_SIDE))
        if on_sent:
            on_sent(got["info"])
        if got.get("missing"):
            out[at] = {"outcome": "missing", "kind": "missing", "why": got["why"], "sent": got["info"]}
        elif got["sent"] is None:
            out[at] = {"outcome": "unsendable", "kind": "unsendable", "sent": got["info"], "why": got["why"],
                       "l2": {"status": "failed", "why": "보낼 수 없는 형식이거나 너무 큽니다", "model": model,
                              "prompt_rev": imgread.PROMPT_REV, "read_at": _now()}}
        else:
            ready.append((at, use, got))
    if not ready:
        return out
    refusal: list = []
    uses_ = [use for _, use, _ in ready]

    def guarded(fn):
        async def send(prompt: str, picture):  # checked before every request: every picture in it
            for use in uses_:
                verdict, why = await asyncio.to_thread(why_not, project, use, data, endpoint)
                if verdict != "ok":
                    refusal.append((why, use["sha"]))
                    raise _Changed() if verdict == "changed" else _Skip()
            return await fn(prompt, picture)
        return send

    kind = ready[0][1].get("kind")
    second = guarded(second_call) if second_call and kind in (None, "structure") else None
    try:
        pictures = []
        for _, use, got in ready:
            context, rows = await asyncio.to_thread(context_of, project, use)
            pictures.append((got["sent"], context, rows))
        limit = picture_seconds()
        l2s = await asyncio.wait_for(imgread.read_many(guarded(call), pictures, model=model, kind=kind,
                                                       second_call=second), limit * len(ready) if limit else None)
    except asyncio.CancelledError:
        raise
    except _Skip:
        if len(ready) > 1:  # one picture of the batch may not go: the others go without it
            held = {sha for _, sha in refusal}
            rest = [use for use in uses_ if use["sha"] not in held]
            again = await _read_many(project, rest, call, model, second_call, data, endpoint) if rest else []
            for (at, use, got) in ready:
                if use["sha"] in held:
                    out[at] = {"outcome": "skip", "kind": "skip", "why": REFUSALS.get(refusal[-1][0], ""),
                               "sent": got["info"]}
                else:
                    out[at] = again.pop(0)
            return out
        for at, _, got in ready:
            out[at] = {"outcome": "skip", "kind": "skip", "why": REFUSALS.get(refusal[-1][0] if refusal else "", ""),
                       "sent": got["info"]}
        return out
    except _Changed:
        for at, _, got in ready:
            out[at] = {"outcome": "changed", "kind": "changed", "sent": got["info"],
                       "why": REFUSALS.get(refusal[-1][0] if refusal else "", "")}
        return out
    except Exception as exc:  # noqa: BLE001 (the transport failed: nothing is kept, the pictures stay to read)
        wait = getattr(exc, "retry_after", None)
        kind_, why = ("limited", f"요청 한도: {wait:g}초 뒤 다시 보냅니다") if wait is not None else classify(exc)
        for at, _, got in ready:
            out[at] = {"outcome": "limited" if wait is not None else "failure", "kind": kind_, "why": why,
                       "sent": got["info"], "retry_after": wait}
        return out
    for (at, _, got), l2 in zip(ready, l2s):
        if l2.get("status") == "failed":
            out[at] = {"outcome": "answer", "kind": "answer", "why": f"모델의 답을 쓸 수 없습니다: {l2.get('why')}",
                       "l2": l2, "sent": got["info"]}
        else:
            out[at] = {"outcome": "read", "kind": None, "why": None, "l2": l2, "sent": got["info"]}
    return out


RECENT_MOST = 12  # finished pictures the card shows as a strip


async def run(project: Project, call, model: str, second_call=None, on_done=None, endpoint=None, only=None) -> None:
    """Read what `plan` gives, by usefulness (`order`), up to the person's number of requests at a time, small
    pictures several to a request, until done, cancelled, over a cap, or stopped by the same failure STREAK
    times in a row (or at once by a model that does not take pictures). A connection that says "too many
    requests" makes this job wait as long as it asks (other jobs are not touched) and the pictures go again.
    Before every send the agreement is checked again (`why_not`): a picture held or no longer agreed is
    skipped; a changed connection or a withdrawn agreement pauses the job. Progress counts every picture as it
    ends; each result is saved at once. `only`: just these shas (읽어 달라는 그림)."""
    key = key_of(project.root)
    job = JOBS[key]
    job.update(done=0, failed=0, errors=0, read=0, reused=0, streak=0, current={}, last_error=None,
               last_error_at=None, kind=None, item="", calls=0, call_seconds=0.0, called=0, waiting_until=None,
               recent=job.get("recent") or [], started_mono=job.get("started_mono") or time.monotonic())
    job.setdefault("urgent", [])
    data = consent(project)
    stopped: list[str] = []
    retry: list[str] = []  # read with a failed answer during a streak: read again at the next run
    try:
        planned = await asyncio.to_thread(plan, project, data, False, only, 0)
        queue = await asyncio.to_thread(order, project, planned["queue"], job["urgent"])
        queue = queue if only else queue[:PER_RUN]
    except Exception as exc:  # noqa: BLE001
        job.update(state="failed", kind="error", error=f"읽을 그림 목록을 만들지 못했습니다: {type(exc).__name__}: {exc}"[:300],
                   ended_at=_now())
        log(project, f"stop: plan failed {type(exc).__name__}")
        await asyncio.to_thread(update_consent, project, lambda d: d.update(running=False))
        _save_job(project, job)
        return
    job["total"] = len(queue)
    job["triage"] = planned["counts"]["triage"]
    inflight: set = set()  # the readings under way (건너뛰기 cancels them)
    rid = progress.start("pictures", progress.key_of("pictures", getattr(call, "connection", None), model), "그림 읽기",
                         units=len(queue) or None, stop=asyncio.current_task().cancel,
                         skip=lambda: [t.cancel() for t in list(inflight)])
    parallel = max(1, min(data["parallel"], getattr(call, "parallel_most", PARALLEL_MOST)))
    batch_most = max(1, getattr(call, "batch_most", BATCH)) if data["batch"] else 1
    job["parallel"], job["batch_most"] = parallel, batch_most
    log(project, f"start: {len(queue)} pictures, model {model}, {parallel} at a time, batch {batch_most}, "
                 f"second reading {'on' if second_call else 'off'}, triage {json.dumps(job['triage'])[:200]}")
    _save_job(project, job)
    pending = list(queue)
    deadline = time.monotonic() + RUN_SECONDS
    last: list = [None, []]  # the failure key of the streak, its shas

    def failed(use: dict, kind: str, why: str, sha_to_retry: str | None = None) -> None:
        job["errors"] = (job.get("errors") or 0) + 1
        job.update(last_error=why, last_error_at=_now(), kind=kind)
        log(project, f"fail {use['sha'][:12]} {use.get('format')} {kind}: {why}")
        same = (kind, _same(why))
        if last[0] == same:
            job["streak"] += 1
            last[1].append(sha_to_retry)
        else:
            last[0], last[1], job["streak"] = same, [sha_to_retry], 1
        if stopped and sha_to_retry:  # one that was on its way when the job stopped
            retry.append(sha_to_retry)
        elif kind == "no_images" or job["streak"] >= STREAK:
            if not stopped:
                retry.extend(s for s in last[1] if s)
                stopped.append(kind)
                times = "" if kind == "no_images" else f"같은 오류가 {job['streak']}번 이어져 멈췄습니다: "
                job.update(error=f"{times}{why}"[:400], kind=kind)

    def take() -> list:
        """The next request: an asked-for picture first, then the queue's head with up to batch_most - 1 more
        small pictures of the same kind."""
        urgent = job.get("urgent") or []
        at = next((i for i, u in enumerate(pending) if u["sha"] in urgent), 0)
        first = pending.pop(at)
        if first["sha"] in urgent:
            urgent.remove(first["sha"])
        batch = [first]
        if batch_most > 1 and small(first):
            for use in list(pending):
                if len(batch) >= batch_most:
                    break
                if small(use) and use.get("kind") == first.get("kind") and use["sha"] not in urgent:
                    pending.remove(use)
                    batch.append(use)
        return batch

    def finished(use: dict, l2: dict | None, outcome: str) -> None:
        item = {"sha": use["sha"], "source": use["source"], "path": _label(use), "outcome": outcome,
                "status": (l2 or {}).get("status"), "class": (l2 or {}).get("class"),
                "description": str((l2 or {}).get("description") or "")[:120]}
        job["recent"] = ([item] + [r for r in job.get("recent") or [] if r["sha"] != use["sha"]])[:RECENT_MOST]

    async def settle(use: dict, got: dict) -> None:
        outcome = got["outcome"]
        if outcome in ("read", "answer", "unsendable"):
            if not await asyncio.to_thread(_write_cache, project, use["sha"], {"l2": got["l2"]}, True):
                outcome = "skip"  # held while it was read: what came is dropped
            elif outcome == "read" and data["reuse"]:
                await asyncio.to_thread(shared_put, use["sha"], model, got["l2"])
        job["done"] += 1
        progress.event(rid, "running", done=job["done"], units=job["total"] or None)
        if outcome == "read":
            job["read"] += 1
            job["streak"], last[0], last[1] = 0, None, []
        elif outcome == "skip":
            log(project, f"skip {use['sha'][:12]}: {got.get('why') or 'held'}")
        elif outcome == "unsendable":
            job["failed"] += 1
            log(project, f"unsendable {use['sha'][:12]} {use.get('format')} {got['sent'].get('bytes_original')} bytes")
        else:
            job["failed"] += 1
            failed(use, got["kind"], got["why"], use["sha"] if outcome == "answer" else None)
        finished(use, got.get("l2"), outcome)

    async def reuse(use: dict) -> bool:
        """같은 그림 재사용: a reading of the same picture by the same model kept on this PC; nothing is sent."""
        if not data["reuse"]:
            return False
        found = await asyncio.to_thread(shared_get, use["sha"], model)
        if not found:
            return False
        verdict, _ = await asyncio.to_thread(why_not, project, use, data, endpoint)
        if verdict != "ok":
            return False
        if await asyncio.to_thread(_write_cache, project, use["sha"], {"l2": {**found, "reused": True}}, True):
            job["done"] += 1
            job["read"] += 1
            job["reused"] += 1
            progress.event(rid, "running", done=job["done"], units=job["total"] or None)
            finished(use, found, "reused")
            log(project, f"reused {use['sha'][:12]}")
            return True
        return False

    async def asked() -> None:
        """Pictures asked for while the job runs that are not in its queue: planned (agreement, triage, hold)
        and put first."""
        have = {u["sha"] for u in pending}
        missing = [s for s in job.get("urgent") or [] if s not in have and s not in job.setdefault("asked", set())]
        if not missing:
            return
        job["asked"].update(missing)
        extra = (await asyncio.to_thread(plan, project, data, False, missing, 0))["queue"]
        pending[:0] = [u for u in extra if u["sha"] not in have]
        job["total"] += len(extra)

    async def worker() -> None:
        while not stopped and time.monotonic() <= deadline:
            await asked()
            if not pending:
                break
            wait = (job.get("waiting_until") or 0) - time.monotonic()
            if wait > 0:  # this job's connection asked to wait (요청 한도): every worker of the job waits
                await asyncio.sleep(min(wait, 1.0))
                continue
            batch = take()
            batch = [u for u in batch if not await reuse(u)]
            if not batch:
                continue
            token = object()
            job["item"] = _label(batch[0])
            job["current"][token] = (", ".join(_label(u) for u in batch), time.monotonic())
            begun = time.monotonic()
            reading = asyncio.ensure_future(_read_many(project, batch, call, model, second_call, data, endpoint))
            inflight.add(reading)
            try:
                results = await reading
            except asyncio.CancelledError:
                # 건너뛰기 from the status bar cancels only the reading; a stop of the job cancels this worker
                if not reading.cancelled() or asyncio.current_task().cancelling():
                    raise
                results = [{"outcome": "skip", "why": SKIPPED} for _ in batch]
            finally:
                inflight.discard(reading)
                job["current"].pop(token, None)
            called = [r for r in results if r["outcome"] in ("read", "answer")]
            if called:
                job["calls"] += 1
                job["called"] += len(batch)
                job["call_seconds"] += time.monotonic() - begun
            if any(r["outcome"] == "changed" for r in results):
                if "changed" not in stopped:
                    stopped.append("changed")
                    why = next(r.get("why") for r in results if r["outcome"] == "changed")
                    job.update(error=CHANGED_TEXT, changed=why)
                    log(project, f"stop: {why or 'changed'}")
                return
            limited = [u for u, r in zip(batch, results) if r["outcome"] == "limited"]
            if limited:
                wait = min(max(next(r["retry_after"] for r in results if r["outcome"] == "limited"), 1.0), 120.0)
                job["waiting_until"] = time.monotonic() + wait
                job.update(last_error=f"요청 한도: {wait:g}초 기다린 뒤 다시 보냅니다", last_error_at=_now())
                job["limited"] = (job.get("limited") or 0) + 1
                progress.note(rid, "backoff", wait)
                log(project, f"limited: wait {wait:g} s, {len(limited)} pictures back to the queue")
                pending[:0] = limited
            for use, got in zip(batch, results):
                if got["outcome"] != "limited":
                    await settle(use, got)
            _save_job(project, job)

    final = None  # the end the work reached: a cancel after it (the app closing) does not turn it into "paused"
    try:
        await asyncio.gather(*(worker() for _ in range(parallel)))
        final = PAUSED_CHANGED if "changed" in stopped else "failed" if stopped else "done"
        # Said only once the agreement file is written: a job no longer "running" has nothing left to do.
        done = {u["sha"] for u in queue}

        def finish(rest: dict) -> None:  # read fresh under the lock: nothing turned off comes back
            if not stopped:
                rest["again"] = [s for s in rest["again"] if s not in done]
            elif retry:
                rest["again"] = [*rest["again"], *(s for s in retry if s not in rest["again"])][-1000:]
            rest["running"] = False if not only else rest["running"]

        await asyncio.to_thread(update_consent, project, finish)
        job["state"] = final
        log(project, f"end: {job['state']} {job['done']}/{job['total']} read {job.get('read', 0)} "
                     f"reused {job.get('reused', 0)} failed {job['failed']} calls {job.get('calls', 0)}")
    except asyncio.CancelledError:
        job["state"] = final or "paused"  # (the thread writing the agreement file goes on to its end)
        log(project, f"{'end' if final else 'paused'}: {job['done']}/{job['total']}")
        raise
    except Exception as exc:  # noqa: BLE001
        job.update(state="failed", kind="error", error=f"{type(exc).__name__}: {exc}"[:300])
        log(project, f"stop: {type(exc).__name__}")
    finally:
        progress.finish(rid, ok=final == "done" and not only)
        job["ended_at"] = _now()
        job["item"] = ""
        job["current"] = {}
        job["waiting_until"] = None
        _save_job(project, job)
        with contextlib.suppress(Exception):  # the direct connection's kept connections end with the job
            (getattr(call, "close", None) or (lambda: None))()
        if job.get("read") and on_done:
            on_done()


def start(project: Project, call, model: str, second_call=None, on_done=None, endpoint=None, only=None) -> dict:
    """Start (or go on with) the job; already running: as it is. `only`: just these shas (`read_now`)."""
    key = key_of(project.root)
    if running(project):
        return state(project)
    note = _interrupted(project) or (JOBS.get(key) or {}).get("note")
    JOBS[key] = job = {"state": "running", "done": 0, "total": 0, "failed": 0, "errors": 0, "item": "", "error": None,
                       "started_at": _now(), "ended_at": None, "started_mono": time.monotonic(), "current": {},
                       "note": note, "only": bool(only), "recent": (JOBS.get(key) or {}).get("recent") or [],
                       "urgent": list(only or [])}
    if not only:
        update_consent(project, lambda d: d.update(running=True))
    job["task"] = asyncio.get_running_loop().create_task(run(project, call, model, second_call, on_done, endpoint, only))
    return state(project)


ASK_MOST = 12  # pictures one 지금 읽기 of an answer may ask for


def read_now(project: Project, shas: list, call, model: str, second_call=None, on_done=None, endpoint=None) -> dict:
    """읽어 달라는 그림 (on demand): the pictures an answer shows that have no model reading yet, read right away
    with the same agreement and checks. A running job takes them first; else a small job reads just these."""
    shas = [s for s in dict.fromkeys(shas) if isinstance(s, str) and imgread.SHA.fullmatch(s)][:ASK_MOST]
    if not shas:
        return state(project)
    job = JOBS.get(key_of(project.root))
    if running(project) and job is not None:
        urgent = job.setdefault("urgent", [])
        urgent.extend(s for s in shas if s not in urgent)
        return state(project)
    return start(project, call, model, second_call, on_done, endpoint, only=shas)


def refused(project: Project, why: str) -> None:
    """A start that could not be made (at the app's start, or by the person): said on the card, not lost."""
    key = key_of(project.root)
    job = JOBS.get(key)
    if job and job.get("state") == "running":
        return
    JOBS[key] = {**(job or {}), "state": "idle", "note": why, "task": None}
    log(project, f"not started: {why}")


def pause(project: Project) -> dict:
    job = JOBS.get(key_of(project.root))
    if job and job.get("state") == "running" and job.get("task"):
        job["task"].cancel()
        job["state"] = "paused"
    update_consent(project, lambda d: d.update(running=False))
    return state(project)


# --- one picture to try ----------------------------------------------------------------------------------

def trial(project: Project) -> dict:
    found = TRIALS.get(key_of(project.root))
    if not found:
        return {"state": "idle"}
    return {k: v for k, v in found.items() if k != "task"}


async def try_one(project: Project, call, model: str, endpoint=None) -> dict:
    """그림 1장 읽어 보기: the first picture the job would read, through the whole path (agreement, conversion,
    the model, the checks). What came is kept as the job keeps it; a failure of the transport is not."""
    key = key_of(project.root)
    out = TRIALS[key]
    data = consent(project)
    begun = time.monotonic()
    try:
        queue = (await asyncio.to_thread(plan, project, data))["queue"]
        if not queue:
            out.update(state="done", error="읽어 볼 그림이 없습니다: 동의한 문서에 아직 읽지 않은 그림이 없습니다.")
            return trial(project)
        use = queue[0]
        log(project, f"try {use['sha'][:12]} {use.get('format')}")
        got = await _read(project, use, call, model, None, data, endpoint, on_sent=lambda info: out.update(sent=info))
        out["sent"] = got.get("sent") or out.get("sent")
        if got["outcome"] in ("read", "answer", "unsendable"):
            await asyncio.to_thread(_write_cache, project, use["sha"], {"l2": got["l2"]}, True)
        l2 = got.get("l2") or {}
        if got["outcome"] == "read":
            out["result"] = {"status": l2.get("status"), "label": imgread.label(l2.get("status")),
                             "class": l2.get("class"), "description": str(l2.get("description") or "")[:400]}
        else:
            out.update(error=got.get("why") or got["outcome"], kind=got.get("kind"))
        log(project, f"try end {got['outcome']}: {got.get('why') or l2.get('status')}")
    except asyncio.CancelledError:
        out.update(error="멈췄습니다.")
        raise
    except Exception as exc:  # noqa: BLE001
        out.update(error=f"{type(exc).__name__}: {exc}"[:300], kind="error")
    finally:
        out.update(state="done", seconds=round(time.monotonic() - begun, 1), ended_at=_now())
        with contextlib.suppress(Exception):
            (getattr(call, "close", None) or (lambda: None))()
    return trial(project)


def start_trial(project: Project, call, model: str, endpoint=None) -> dict:
    key = key_of(project.root)
    if (TRIALS.get(key) or {}).get("state") == "running":
        return trial(project)
    TRIALS[key] = found = {"state": "running", "started_at": _now(), "sent": None, "result": None, "error": None,
                           "kind": None, "seconds": None, "model": model}
    found["task"] = asyncio.get_running_loop().create_task(try_one(project, call, model, endpoint))
    return trial(project)


# --- what the card says ------------------------------------------------------------------------------------

def _minutes(seconds: int) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}분 {seconds % 60}초" if seconds >= 60 else f"{seconds}초"


def triage_line(counts: dict) -> str:
    """'300장 중 모델이 읽을 것 74장 · OCR로 충분 120장 · 건너뜀 106장' (the pictures not read yet)."""
    found = counts.get("triage") or {}
    total = found.get("candidates") or 0
    if not total:
        return ""
    return (f"{total}장 중 모델이 읽을 것 {found.get('model', 0)}장 · OCR로 충분 {found.get('ocr', 0)}장 · "
            f"건너뜀 {found.get('skip', 0)}장")


SLOW_ACTIONS = {"batch": "묶음 읽기 켜기", "smaller": "큰 그림 줄이기", "kinds": "읽을 종류 줄이기",
                "parallel": "동시에 보내는 수 늘리기", "connection": "다른 연결 선택"}


def slow_hint(job: dict, data: dict) -> dict | None:
    """느림 감지: the average seconds per picture is over SLOW_SECONDS: the words and what can be done."""
    if not job.get("slow"):
        return None
    actions = [a for a, ok in (("batch", not data.get("batch")), ("smaller", data.get("side", imgread.SEND_SIDE) > 768),
                               ("kinds", True), ("parallel", data.get("parallel", CONCURRENCY) < 8),
                               ("connection", True)) if ok]
    return {"seconds": job.get("per_picture"), "text": f"이 연결은 그림 한 장에 평균 {job.get('per_picture'):g}초 "
            "걸립니다 · " + " · ".join(SLOW_ACTIONS[a] for a in actions),
            "actions": [{"id": a, "label": SLOW_ACTIONS[a]} for a in actions]}


def describe(job: dict, support: dict, data: dict, current: bool, counts: dict) -> dict:
    """The card's state in plain words: {"phase", "title", "reason", "lines", "action", "slow", "triage"}.
    phase: idle (대기) | consent (동의 필요) | connection (연결 필요) | running (읽는 중) | paused (일시정지) |
    failed (오류) | done (완료). `reason` is never empty: a count without a why is what this replaces."""
    state_ = job.get("state") or "idle"
    connection = support.get("connection") or "(연결 없음)"
    pending = counts.get("pending", 0)
    lines: list[str] = []
    told = triage_line(counts)
    if job.get("note"):
        lines.append(job["note"])
    if job.get("last_error") and state_ in ("running", "done", "failed", "paused"):
        lines.append(f"마지막 오류: {job['last_error']}")
    any_ = bool(data.get("all") or data.get("sources") or data.get("docs"))

    def out(phase, title, reason, action=None):
        if told and phase != "running":
            lines.append(told)
        return {"phase": phase, "title": title, "reason": reason, "lines": lines, "action": action,
                "slow": slow_hint(job, data) if phase == "running" else None, "triage": told}

    if state_ == "running":
        done, total = job.get("done") or 0, job.get("total") or 0
        now = ", ".join(job.get("current") or []) or job.get("item") or ""
        waited = job.get("item_seconds") or 0
        if job.get("waiting_seconds"):
            reason = (f"요청 한도: 연결이 잠시 쉬라고 해서 {_minutes(job['waiting_seconds'])} 기다립니다. "
                      "기다린 뒤 같은 그림을 다시 보냅니다.")
        elif total == 0 and not done:
            reason = "읽을 그림을 고르는 중입니다."
        elif waited > (picture_seconds() or SILENT_PICTURE) + 60:
            reason = (f"지금 그림이 {_minutes(waited)}째 끝나지 않습니다. 멈춘 뒤 ‘그림 1장 읽어 보기’로 "
                      "연결을 확인하세요.")
        elif done == 0:
            reason = (f"첫 그림의 답을 {_minutes(waited)}째 기다리는 중입니다 ({'한 장에 최대 ' + _minutes(picture_seconds()) if picture_seconds() else '시간 제한 없음'}, "
                      f"동시에 {job.get('parallel') or CONCURRENCY}건).")
        else:
            eta = f" · 남은 시간 약 {_minutes(job['eta_seconds'])}" if job.get("eta_seconds") is not None else ""
            reason = f"분당 {job.get('rate') or 0}장{eta} · 실패 {job.get('failed') or 0}장"
            if job.get("reused"):
                reason += f" · 재사용 {job['reused']}장"
        if now:
            lines.insert(0, f"지금 그림: {now}")
        return out("running", f"읽는 중 {done}/{total}", reason, "pause")
    if not support.get("ok"):
        return out("connection", "연결 필요", support.get("reason") or "그림을 읽는 모델이 연결되어 있지 않습니다. "
                   "설정 › AI 연결에서 그림을 읽는 모델을 고르세요.", "settings")
    if state_ == "failed" and job.get("kind") in ("no_images", "connection"):
        return out("connection", "연결 필요", f"«{connection}»: {job.get('error') or job.get('last_error')}", "retry")
    if not any_:
        return out("consent", "동의 필요", f"아직 그림 읽기에 동의하지 않았습니다. 보낼 곳 «{connection}»을 확인하고 "
                   "동의하면 시작합니다.", "agree")
    if not current:
        return out("consent", "동의 필요", f"동의한 연결 «{data.get('connection') or '?'}»과 지금 연결 «{connection}»이 "
                   "다릅니다. 새 연결로 보내려면 다시 동의하세요.", "agree")
    if state_ == PAUSED_CHANGED:
        why = f" ({job['changed']})" if job.get("changed") else ""
        return out("consent", "동의 필요", (job.get("error") or CHANGED_TEXT) + why, "agree")
    if state_ == "failed":
        return out("failed", "오류", job.get("error") or "그림 읽기가 멈췄습니다.", "retry")
    if state_ == "paused":
        return out("paused", "일시정지", f"멈췄습니다. {job.get('done') or 0}/{job.get('total') or 0}장 처리했고 "
                   f"남은 그림은 {pending}장입니다. 읽은 것은 남아 있습니다.", "resume" if pending else None)
    if pending == 0:
        if not counts.get("pictures"):
            return out("idle", "대기", "읽을 그림이 없습니다. 동기화한 문서에 그림이 없거나 모두 장식·SVG입니다.")
        read = counts.get("read", 0) + counts.get("agreed", 0) + counts.get("conflict", 0)
        cap = f" 문서당 한도({data.get('per_doc')}장)를 넘은 {counts['over_cap']}장은 읽지 않습니다." if counts.get("over_cap") else ""
        if not read and not counts.get("failed"):
            return out("idle", "대기", "동의한 문서에 읽을 그림이 없습니다." + cap)
        return out("done", "완료", f"읽음 {read}장 · 실패 {counts.get('failed', 0)}장.{cap}")
    if state_ == "done" and not job.get("only"):
        more = (f" 이번 실행에서 {job.get('errors')}장은 연결 문제로 읽지 못해 남겨 두었습니다." if job.get("errors") else "")
        return out("idle", "대기", f"한 번에 최대 {PER_RUN}장씩 읽습니다. 남은 그림 {pending}장은 ‘이어서 읽기’로 "
                   f"읽습니다.{more}", "start")
    if not prefetching(data, counts):
        return out("idle", "대기", f"모델이 읽을 그림 {pending}장이 남아 있습니다. 미리 모두 읽기가 꺼져 있어, 질문의 답에 "
                   "나온 그림을 필요할 때 읽습니다. 모두 읽으려면 ‘지금 읽기’를 누르세요.", "start")
    return out("idle", "대기", f"읽을 그림 {pending}장이 남아 있습니다. ‘지금 읽기’를 누르면 한 번에 최대 {PER_RUN}장씩 "
               "읽습니다.", "start")


def diagnosis(projects: list) -> str:
    """The 진단 결과 lines of 그림 읽기: per project the job's state and the last lines of its log (counts,
    sizes, short shas and the errors the transports gave; never a picture or a document's name)."""
    parts = []
    for project in projects:
        lines = log_tail(project, 30)
        job = JOBS.get(key_of(project.root)) or _saved_job(project)
        if not lines and not job:
            continue
        head = (f"상태 {job.get('state') or '-'} · {job.get('done') or 0}/{job.get('total') or 0} · "
                f"실패 {job.get('failed') or 0}" if job else "상태 -")
        parts += ["", f"### {project.root.name}", head, *lines]
    return ("\n\n## 그림 읽기" + "\n".join(parts)) if parts else ""
