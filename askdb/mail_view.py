"""Mail import totals and receipts from the warehouse that questions and files use."""
from __future__ import annotations

import os
import unicodedata
from functools import lru_cache
from pathlib import Path

from . import files, mail, osdep
from .db import QueryError, run_query
from .ingest import lit
from .reuse import warehouse_stamp

EXTENSIONS = "('.pst', '.ost', '.eml', '.msg')"
MAIL_FILE = f"lower(ext) IN {EXTENSIONS}"
MAIL_PATH = "regexp_matches(lower(path), '\\.(pst|ost|eml|msg)$')"
DIRECT_REASON = "starts_with(reason, 'Outlook 데이터 파일(.pst/.ost)은 폴더와 함께 읽지 않습니다')"
PAGE_SIZE = 50
SKIPPED_PAGE = 100


def _path(text):
    return unicodedata.normalize("NFC", os.path.normcase(os.path.normpath(text)))


def linked_archives(project):
    # Compare registered paths without probing the filesystem. A disconnected network
    # drive must not block the sources screen or turn a registration into a new one.
    folders, archives = {}, {}
    for item in project.load().get("sources", []):
        if item.get("outlook_file"):
            archives[_path(item["outlook_file"])] = item["name"]
        elif item.get("type") == "folder" and item.get("path"):
            if item.get("file"):
                archives[_path(Path(item["path"]) / item["file"])] = item["name"]
            else:
                folders[item["name"]] = Path(_path(item["path"]))
    result = {}
    for name, parent in folders.items():
        for file, target in archives.items():
            if Path(file).is_relative_to(parent):
                result[name, Path(file).relative_to(parent).as_posix()] = target
    return result


@lru_cache(maxsize=32)
def counts(warehouse, stamp: tuple, linked=()) -> dict[str, dict]:
    """Counts for source cards. The stamp changes whenever the published warehouse changes."""
    separate = DIRECT_REASON
    if linked:
        keys = ",".join(f"({lit(name)},{lit(path)})" for name, path in linked)
        path_sql = "lower(nfc_normalize(path))" if osdep.WINDOWS else "nfc_normalize(path)"
        separate += f" AND (source, {path_sql}) NOT IN ({keys})"
    sql = (
        f"SELECT source, count(*) AS indexed, 0, 0 FROM docs.files WHERE {MAIL_FILE} GROUP BY source "
        "UNION ALL "
        f"SELECT source, 0, count(DISTINCT path), count(DISTINCT path) FILTER (WHERE {separate}) "
        f"FROM agents.skipped WHERE {MAIL_PATH} GROUP BY source"
    )
    found = run_query(warehouse, sql, max_rows=5000, timeout=5)["rows"]
    out = {}
    for source, indexed, skipped, separate in found:
        row = out.setdefault(source, {"indexed": 0, "skipped": 0, "separate": 0})
        row["indexed"] += indexed
        row["skipped"] += skipped
        row["separate"] += separate
    return out


def overview(project) -> dict[str, dict] | None:
    """None means the warehouse could not be queried. An empty mapping is a verified empty result."""
    if not project.warehouse.is_file():
        return {}
    stamp = warehouse_stamp(project.warehouse)
    if stamp is None:
        return None
    try:
        return counts(project.warehouse, tuple(stamp), tuple(linked_archives(project)))
    except QueryError:
        return None


def inspect(project, source: str, page: int, skipped_page: int = 1) -> dict:
    """A page of imported mail paths and the recorded reasons for skipped inputs."""
    if not files.usable(source, 64):
        raise ValueError("자료 이름을 확인하세요.")
    if not project.warehouse.is_file():
        return {"indexed": 0, "searchable": 0, "items": [], "skipped": [], "after": None}
    owner = lit(source)
    rows = files.rows(project, (
        "SELECT count(*) AS indexed, count(*) FILTER (WHERE EXISTS ("
        "SELECT 1 FROM docs.chunks AS c WHERE c.source = f.source AND c.path = f.path)) AS searchable "
        f"FROM docs.files AS f WHERE f.source = {owner} AND {MAIL_FILE}"), 1)
    indexed, searchable = rows[0]
    offset = (page - 1) * PAGE_SIZE
    paths = files.rows(project, f"SELECT path, lines FROM docs.files WHERE source = {owner} AND {MAIL_FILE} "
                       f"ORDER BY path LIMIT {PAGE_SIZE} OFFSET {offset}", PAGE_SIZE)
    # Source-wide errors or reasons recorded against the registered file name are informative even
    # if there is no mail in the warehouse. Other skipped files are found on the general file list.
    excluded = (f"SELECT DISTINCT path, reason FROM agents.skipped WHERE source = {owner} "
                f"AND ({MAIL_PATH} OR path = '(소스 전체)' OR starts_with(path, 'Outlook/'))")
    skipped_total = files.rows(project, f"SELECT count(*) FROM ({excluded})", 1)[0][0]
    start = (skipped_page - 1) * SKIPPED_PAGE
    skipped = files.rows(project, f"{excluded} ORDER BY path, reason LIMIT {SKIPPED_PAGE} OFFSET {start}", SKIPPED_PAGE)
    links = linked_archives(project)
    reasons = []
    for path, why in skipped:
        linked = links.get((source, Path(_path(path)).as_posix())) if why == mail.ARCHIVE_REASON else None
        item = {"path": path, "reason": why, "register": why == mail.ARCHIVE_REASON and not linked}
        if linked:
            item["linked"] = linked
        reasons.append(item)
    return {"indexed": indexed, "searchable": searchable, "items": [{"path": p, "lines": n} for p, n in paths],
            "skipped": reasons, "skipped_total": skipped_total,
            "skipped_after": skipped_page + 1 if start + SKIPPED_PAGE < skipped_total else None,
            "after": page + 1 if offset + PAGE_SIZE < indexed else None}
