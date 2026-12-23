"""AI pages without a draft step, and many drafts confirmed at once (초안 모두 확정).

Two things live here, so that `wiki.py` only calls in:

1. 설정 › 위키 › "AI가 만든 새 페이지를 바로 확정" (this PC's, `wiki-confirm.json` beside `settings.json`; on when
   missing). With it on, a page the wiki build makes is written as `reviewed` at once. The safety does not hang on
   that word: every page askdb writes carries `origin: ai` and `auto_text_sha`, the hash of its body (everything
   after the front matter) as askdb wrote it. A build rewrites a confirmed page only while its body is still exactly
   that text (`as_written`); a page a person edited or wrote is never overwritten (it gets the "갱신 대기"
   proposal, as before). A draft that exists stays a draft until a person confirms it.

2. 초안 모두 확정: one job over the AI drafts a person chose. The job is a journal (`artifacts/wiki/confirm.json`),
   worked through in chunks (`step`), each under `wiki.lock` for a moment only. A page is confirmed only while it is
   still an AI draft and its bytes are the ones the person was shown (`sha`); one that changed meanwhile is skipped
   and reported. Only the front matter changes (`status: reviewed`, `confirm_job`): the text, its history and
   `되돌리기` stay as they were. After a crash the job goes on where its journal says; a page written just before
   the crash is known by its `confirm_job`. `undo` gives every page this job confirmed its draft status back, unless
   it was changed after the confirmation.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
from time import monotonic, sleep
from pathlib import Path

from . import wiki
from .config import Project

FILE_NAME = "wiki-confirm.json"
CHUNK = 200            # maximum pages per hold of the lock
HOLD_SECONDS = 0.85     # yield earlier on slow disks, after at least one page
MOST_ITEMS = 10_000    # pages one job may name
SHOWN_SKIPS = 200      # skipped pages told to the screen by name
REASONS = {
    "changed": "그 사이 바뀜",
    "not_draft": "이미 초안이 아님",
    "not_ai": "AI 초안이 아님",
    "gone": "문서가 없어짐",
    "big": "너무 큰 문서",
    "edited": "확정한 뒤 고쳐짐",
    "not_reviewed": "확정이 이미 풀림",
}


# --- the setting ------------------------------------------------------------------------------

def _settings_path() -> Path:
    from . import backends   # settings live beside the app's own
    return backends.settings_path().with_name(FILE_NAME)


def settings() -> dict:
    """{"auto": bool}: a missing or damaged file is on (the owner's choice: no draft step for new AI pages)."""
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {"auto": True}
    given = data.get("auto") if isinstance(data, dict) else None
    return {"auto": given if isinstance(given, bool) else True}


def save_settings(data) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("auto"), bool):
        raise ValueError("auto: true 또는 false 를 주세요.")
    path = _settings_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{secrets.token_hex(8)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                       encoding="utf-8", newline="\n") as handle:
            json.dump({"version": 1, "auto": data["auto"]}, handle)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return settings()


def auto_on() -> bool:
    return settings()["auto"]


# --- what askdb wrote -------------------------------------------------------------------------

def body_of(page: wiki.Page) -> str:
    return page.before + page.open + (page.block or "") + page.close + page.after


def text_sha(body: str) -> str:
    """Of a page's body, line ends and trailing blanks aside (a CRLF checkout is no edit)."""
    return wiki.block_sha(body)


def as_written(page: wiki.Page) -> bool:
    """The page is byte for byte (line ends aside) what askdb last wrote: it may be written again."""
    return (not page.big and page.meta.get("origin") == "ai"
            and page.meta.get("auto_text_sha") == text_sha(body_of(page)))


def stamped(text: str, page: wiki.Page | None = None) -> str:
    """`text` (a whole page askdb is about to write) with `origin: ai` and `auto_text_sha` of its body."""
    rel, path = (page.rel, page.path) if page is not None else ("x.md", Path("x.md"))
    written = wiki.parse_page(rel, path, text.encode("utf-8", "replace"))
    meta = {**written.meta, "origin": "ai", "auto_text_sha": text_sha(body_of(written))}
    newline = "\r\n" if "\r\n" in text else "\n"
    return wiki.dump_front(meta).replace("\n", newline) + text[len(written.head):]


def is_ai_draft(page: wiki.Page) -> bool:
    """A page that waits for a person only because a model wrote it."""
    return (page.kind != "index" and page.status == "draft" and not page.big
            and (page.owned or page.meta.get("origin") == "ai" or bool(page.meta.get("ai_created"))))


def drafts(project: Project) -> list[dict]:
    """The AI drafts, with what the screen sorts and chooses by, and the sha each is confirmed against."""
    out = []
    for page in wiki.pages(project):
        if not is_ai_draft(page):
            continue
        sources = sorted({item["source"] for item in page.sources if item["source"]})
        out.append({"path": page.rel, "title": page.title, "kind": page.kind,
                    "folder": "" if page.rel == "index.md" else page.folder,
                    "source": sources[0] if sources else "", "sources": sources,
                    "bytes": page.size or len(page.raw), "updated": page.updated, "changed": float(page.mtime),
                    "sha": wiki.sha(page.raw)})
    return out


# --- the job ------------------------------------------------------------------------------------

def journal_path(project: Project) -> Path:
    return project.artifacts / "wiki" / "confirm.json"


def load(project: Project) -> dict | None:
    # start, step and undo replace this record under the same reentrant lock.
    # A Windows sharing violation during replacement must not look like a missing job.
    path = journal_path(project)
    with wiki.lock(project):
        for pause in (0.02, 0.06, 0):
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                break
            except FileNotFoundError:
                return None
            except OSError as exc:
                if not pause:
                    raise wiki.Conflict("확정 작업 기록을 읽을 수 없습니다. 잠시 후 다시 확인하세요.") from exc
                sleep(pause)
            except (ValueError, RecursionError):
                return None
        if isinstance(job, dict) and job.get("version") == 1 and isinstance(job.get("items"), list):
            return job
        return None


def _save(project: Project, job: dict) -> None:
    path = journal_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    wiki.write_file(path, json.dumps(job, ensure_ascii=False))


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def running(job: dict | None) -> bool:
    return bool(job) and job.get("state") == "running"


def start(project: Project, items) -> dict:
    """A new job over `items` ([{"path", "sha"}], as the screen listed them). Refused while another runs."""
    if not isinstance(items, list) or not items:
        raise wiki.WikiError("확정할 문서를 하나 이상 고르세요.")
    if len(items) > MOST_ITEMS:
        raise wiki.WikiError(f"한 번에 {MOST_ITEMS:,}개까지 확정할 수 있습니다.")
    wanted, seen = [], set()
    for item in items:
        if not (isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("sha"), str)
                and 0 < len(item["path"]) <= 1000 and len(item["sha"]) == 64):
            raise wiki.WikiError("items: 각 항목에 path 와 sha 가 있어야 합니다.")
        rel = wiki.nfc(item["path"])
        if rel not in seen:
            seen.add(rel)
            wanted.append([rel, item["sha"]])
    with wiki.lock(project):
        if running(load(project)):
            raise wiki.Conflict("초안을 확정하는 중입니다. 끝난 뒤에 다시 하세요.")
        job = {"version": 1, "id": secrets.token_hex(6), "mode": "confirm", "state": "running",
               "items": wanted, "at": 0, "confirmed": [], "skipped": [],
               "undo_at": 0, "undone": 0, "undo_skipped": [], "started": _now(), "finished": None}
        _save(project, job)
    return job


def start_undo(project: Project, job_id: str) -> dict:
    with wiki.lock(project):
        job = load(project)
        if not job or job.get("id") != job_id or job.get("mode") != "confirm":
            raise wiki.Conflict("되돌릴 확정이 없습니다. 다시 불러오세요.")
        if running(job):
            raise wiki.Conflict("확정이 끝난 뒤에 되돌릴 수 있습니다.")
        if not job["confirmed"]:
            raise wiki.Conflict("되돌릴 문서가 없습니다.")
        job.update(mode="undo", state="running", undo_at=0, undone=0, undo_skipped=[], started=_now(), finished=None)
        _save(project, job)
    return job


def _confirm_one(job: dict, files: dict, rel: str, want: str) -> tuple[str, str]:
    """("ok", sha of what was written) or (reason, title)."""
    path = files.get(rel)
    if path is None:
        return "gone", rel
    try:
        page = wiki.read_page(rel, path)
    except OSError:
        return "gone", rel
    if page.status == "reviewed" and page.meta.get("confirm_job") == job["id"]:
        return "ok", wiki.sha(page.raw)   # written just before a crash: the journal had not said so yet
    if page.big:
        return "big", page.title
    if wiki.sha(page.raw) != want:
        return "changed", page.title
    if page.status != "draft" or page.kind == "index":
        return "not_draft", page.title
    if not is_ai_draft(page):
        return "not_ai", page.title
    written = wiki.rewrite(page, {**page.meta, "status": "reviewed", "confirm_job": job["id"]})
    wiki.write_file(page.path, written)
    return "ok", wiki.sha(written)


def _undo_one(job: dict, files: dict, rel: str, want: str) -> tuple[str, str]:
    path = files.get(rel)
    if path is None:
        return "gone", rel
    try:
        page = wiki.read_page(rel, path)
    except OSError:
        return "gone", rel
    if page.status == "draft" and "confirm_job" not in page.meta:
        return "ok", ""   # given back just before a crash (or by a person): it is a draft again
    if page.big:
        return "big", page.title
    if wiki.sha(page.raw) != want:
        return "edited", page.title
    if page.status != "reviewed" or page.meta.get("confirm_job") != job["id"]:
        return "not_reviewed", page.title
    meta = {key: value for key, value in page.meta.items() if key != "confirm_job"}
    wiki.write_file(page.path, wiki.rewrite(page, {**meta, "status": "draft"}))
    return "ok", ""


def step(project: Project, most: int = CHUNK) -> dict | None:
    """One chunk of the running job, under the wiki's lock; the journal is written after it. Returns the job."""
    with wiki.lock(project):
        job = load(project)
        if not running(job):
            return job
        deadline = monotonic() + HOLD_SECONDS
        files = dict(wiki._listing(project.wiki))
        undo = job["mode"] == "undo"
        items, at = (job["confirmed"], job["undo_at"]) if undo else (job["items"], job["at"])
        end = min(at + max(1, most), len(items))
        for position, (rel, want) in enumerate(items[at:end], at):
            if position > at and monotonic() >= deadline:
                end = position
                break
            if undo:
                outcome, title = _undo_one(job, files, rel, want)
                if outcome == "ok":
                    job["undone"] += 1
                else:
                    job["undo_skipped"].append([rel, outcome, title])
            else:
                outcome, value = _confirm_one(job, files, rel, want)
                if outcome == "ok":
                    job["confirmed"].append([rel, value])
                else:
                    job["skipped"].append([rel, outcome, value])
        job["undo_at" if undo else "at"] = end
        if end >= len(items):
            job.update(state="done", finished=_now())
            _save(project, job)
            wiki.write_index(project)   # 목차 shows each page's status
        else:
            _save(project, job)
    return job


def run(project: Project, most: int = CHUNK) -> dict | None:
    """The whole job at once (the command line, tests)."""
    job = step(project, most)
    while running(job):
        job = step(project, most)
    return job


def view(job: dict | None) -> dict | None:
    """What the screen is told of a job."""
    if not job:
        return None
    undo = job["mode"] == "undo"
    total = len(job["confirmed"]) if undo else len(job["items"])
    skipped = job["undo_skipped"] if undo else job["skipped"]
    return {"id": job["id"], "mode": job["mode"], "state": job["state"], "total": total,
            "done": job["undo_at"] if undo else job["at"],
            "confirmed": len(job["confirmed"]), "undone": job["undone"],
            "skipped_count": len(skipped),
            "skipped": [{"path": rel, "reason": reason, "word": REASONS.get(reason, reason), "title": title}
                        for rel, reason, title in skipped[:SHOWN_SKIPS]],
            "undoable": job["mode"] == "confirm" and job["state"] == "done" and bool(job["confirmed"]),
            "started": job.get("started"), "finished": job.get("finished")}
