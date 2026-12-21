"""Owner, review cycle and reminders (design wiki more §4).

Three front-matter keys: `owner`, `review_days`, `checked`. Due dates are worked out when the wiki
is read; no timer. Every function takes `today`, so nothing here asks the clock for it.
"""
from __future__ import annotations

import datetime as dt
import json

from . import wiki, wiki_fs
from .config import Project

SOON_DAYS, OLD_DAYS, SNOOZE_DAYS, MAX_CHECK = 14, 365, 7, 100


def options(project: Project) -> dict:
    """The project's `wiki: {review_days, old_days}`; a bad value means none / a year."""
    try:
        given = project.load().get("wiki")
    except (SystemExit, Exception):   # no project.yaml, or a broken one
        given = None
    given = given if isinstance(given, dict) else {}
    days, old = given.get("review_days"), given.get("old_days")
    return {"review_days": days if cycle(days) else 0,
            "old_days": old if type(old) is int and 30 <= old <= 3650 else OLD_DAYS}


def cycle(days) -> bool:
    return type(days) is int and (days == 0 or 7 <= days <= 1095)


def set_options(project: Project, review_days, old_days) -> dict:
    if not cycle(review_days):
        raise wiki.WikiError("점검 주기는 0(없음) 또는 7~1095일이어야 합니다.")
    if type(old_days) is not int or not 30 <= old_days <= 3650:
        raise wiki.WikiError("오래 안 고친 기준은 30~3650일이어야 합니다.")
    with wiki.lock(project):
        data = project.load()
        data["wiki"] = {"review_days": review_days, "old_days": old_days}
        project.save(data)
    return data["wiki"]


def changed_day(page: wiki.Page) -> dt.date:
    return wiki.day(page.updated) or dt.date.fromtimestamp(page.mtime)


def due(page: wiki.Page, default: int = 0) -> dt.date | None:
    """When the page is to be checked again, or None without a cycle."""
    days = page.review_days if page.review_days is not None else default
    if not days or page.kind == "index" or page.status == "rejected":
        return None
    try:
        return (wiki.day(page.checked) or changed_day(page)) + dt.timedelta(days=days)
    except OverflowError:
        return None


# --- snooze: kept beside the notes, not in them -------------------------------------------------

def snooze_path(project: Project):
    return project.local / "wiki-snooze.json"


def snoozed(project: Project) -> dict[str, str]:
    given = wiki.read_json(snooze_path(project)).get("until")
    return {k: v for k, v in given.items() if isinstance(v, str)} if isinstance(given, dict) else {}


def save_snoozed(project: Project, until: dict) -> None:
    wiki_fs.write_private(snooze_path(project), json.dumps({"until": until}, ensure_ascii=False))


def snooze(project: Project, path: str, today: dt.date, days: int = SNOOZE_DAYS) -> str:
    return defer(project, [path], today, days)


def defer(project: Project, paths: list[str], today: dt.date, days: int = SNOOZE_DAYS) -> str:
    """Validate the full batch before saving one copy of the reminder file."""
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_CHECK or any(
            not isinstance(path, str) or len(path) > 400 for path in paths):
        raise wiki.WikiError(f"미룰 노트를 1~{MAX_CHECK}개 선택하세요.")
    with wiki.lock(project):
        for path in paths:
            wiki_fs.locate(project, path, "page")
        until = {k: v for k, v in snoozed(project).items() if v > today.isoformat()}
        day = (today + dt.timedelta(days=days)).isoformat()
        until.update({wiki.nfc(path): day for path in paths})
        save_snoozed(project, until)
    return day


# --- the list -----------------------------------------------------------------------------------

def rows(project: Project, today: dt.date, found: list[wiki.Page] | None = None) -> dict:
    """`overdue`, `soon` (within 14 days) and `old` (no cycle, not changed for `old_days`)."""
    opts, later = options(project), snoozed(project)
    out: dict[str, list] = {"overdue": [], "soon": [], "old": []}
    pending, changed = wiki.load_pending(project), []
    for page in wiki.pages(project) if found is None else found:
        if page.kind == "index" or page.status == "rejected" or later.get(page.rel, "") > today.isoformat():
            continue
        day = due(page, opts["review_days"])
        row = {"path": page.rel, "title": wiki.redact(page.title)[0], "owner": wiki.redact(page.owner)[0],
               "due": day.isoformat() if day else None, "checked": page.checked, "days": 0}
        if wiki.is_stale(page, pending):
            row["changed"] = True
        if day and day <= today:
            out["overdue"].append({**row, "days": (today - day).days})
        elif day and (day - today).days <= SOON_DAYS:
            out["soon"].append({**row, "days": (day - today).days})
        elif day is None and page.review_days is None and (today - (wiki.day(page.checked) or changed_day(page))).days > opts["old_days"]:
            out["old"].append({**row, "days": (today - changed_day(page)).days})
        elif row.get("changed") and page.checked != today.isoformat():
            changed.append(row)
    out["overdue"].sort(key=lambda r: (-r["days"], r["path"]))
    out["soon"].sort(key=lambda r: (r["days"], r["path"]))
    out["old"].sort(key=lambda r: (-r["days"], r["path"]))
    return {"today": today.isoformat(), "changed": changed, **out, "counts": {k: len(v) for k, v in out.items()},
            "default_days": opts["review_days"], "old_days": opts["old_days"]}


def check(project: Project, paths: list[str]) -> list[dict]:
    """`점검했습니다` for several notes, one answer per path."""
    if not isinstance(paths, list) or len(paths) > MAX_CHECK or not all(isinstance(p, str) and len(p) <= 400
                                                                       for p in paths):
        raise wiki.WikiError(f"paths: 문서 경로를 {MAX_CHECK}개까지 줄 수 있습니다.")
    out = []
    for path in paths:
        try:
            wiki_fs.locate(project, path, "page")
            wiki.act(project, path, None, "check", None)
            out.append({"path": path, "ok": True})
        except wiki.WikiError as exc:
            out.append({"path": path, "ok": False, "error": str(exc)})
    return out


def follow(project: Project, mapped) -> None:
    """A rename, move or delete: the snoozes follow their notes."""
    until = snoozed(project)
    kept = {target: day for rel, day in until.items() if (target := mapped(rel)) is not None}
    if kept != until:
        save_snoozed(project, kept)
