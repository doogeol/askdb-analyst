"""File outcomes of the last completed sync. Local only, outside the queryable warehouse."""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import tempfile
import zlib
from collections import Counter
from pathlib import Path

from . import isolate

FILE = "sync-detail.jsonl.gz"
PAGE = 50
EXCLUDED = "동기화 상세보기에서 제외한 파일"
STATES = ("failed", "partial", "excluded", "empty", "ready", "reused")
REASONS = {"secret": "비밀 정보가 들어갈 수 있는 파일 이름", "excluded": "자료의 제외 규칙에 해당",
           "include": "자료의 포함 규칙에 맞지 않음"}


def reason_text(notes):
    from .ingest import redact
    # Readers can include a sample of input on subsequent lines of an error.
    lines = [REASONS.get(n, n.split("\n", 1)[0][:240]) for n in notes if n]
    return redact(" · ".join(dict.fromkeys(lines))[:600])[0] if lines else ""


def outcome(loaded, reused, notes):
    if loaded:
        return "partial" if notes else "reused" if reused else "ready"
    if not notes:
        return "empty"
    excluded = ("지원하지 않는", "바이너리", "테이블 수 제한", "파일 수 제한", "크기 제한")
    if all(n in REASONS or n == EXCLUDED or n.startswith(excluded) or isolate.kind_of(n) == isolate.TOO_BIG for n in notes):
        return "excluded"
    return "failed"


def record(project, loader=None, *, added=None):
    """Publish after the warehouse swap. A cancelled or failed build leaves the prior report intact."""
    target = project.local / FILE
    temp = None
    try:
        quick = added is not None
        retained = sorted(loader.retained_sources) if not quick else []
        sources = [s["name"] for s in project.load()["sources"]]
        warnings = []
        if quick:
            rows = ((f["source"], f["path"], outcome(f["state"] == "ready", False, f["notes"]),
                     reason_text(f["notes"])) for f in added)
        else:
            rows = loader.sync_rows
            for note in loader.skipped:
                if note["source"] in retained or note["path"] == "(include)":
                    continue
                if note["path"].startswith("(") or note["path"].endswith("/"):
                    warnings.append([note["source"], note["path"], reason_text([note["reason"]])])
                    if len(warnings) >= 100:
                        break
        header = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                  "mode": "quick" if quick else "selected" if retained else "all",
                  "sources": sources, "retained": retained, "warnings": warnings}
        project.local.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=project.local, delete=False) as raw:
            temp = Path(raw.name)
            with gzip.open(raw, "wt", encoding="utf-8", newline="\n", compresslevel=1) as log:
                log.write(json.dumps(header, ensure_ascii=False) + "\n")
                for row in rows:
                    log.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(temp, target)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # A report is optional. Do not mistake an older report for the just completed run.
        for path in (temp, target):
            if path:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def change(project, source, rel, excluded):
    """An exact source-relative name, never a glob, and never a filesystem operation."""
    config = project.load()
    item = next((s for s in config["sources"] if s["name"] == source), None)
    if not item or not rel or "\0" in rel:
        raise ValueError("자료 또는 파일을 확인하세요.")
    paths = set(item.get("sync_excluded", []))
    if excluded == (rel in paths):
        return
    if excluded:
        report = project.local / FILE
        try:
            if not project.warehouse.is_file() or report.is_symlink():
                raise ValueError
            with gzip.open(report, "rt", encoding="utf-8") as log:
                next(log, None)
                if not any(json.loads(line)[:2] == [source, rel] for line in log):
                    raise ValueError
        except (OSError, ValueError, TypeError, EOFError, zlib.error):
            raise ValueError("최근 동기화 목록에 없는 파일입니다. 상세보기를 다시 열어 주세요.") from None
        paths.add(rel)
    else:
        paths.remove(rel)
    if paths:
        item["sync_excluded"] = sorted(paths)
    else:
        item.pop("sync_excluded", None)
    project.save(config)


def page(project, source="", state="", query="", offset=0):
    """Read one page of results. The current exclusion list survives unrelated and quick syncs."""
    configured = {s["name"]: set(s.get("sync_excluded", ())) for s in project.load()["sources"]}
    terms = query.strip().casefold()
    future = [(name, rel) for name, paths in configured.items() if not source or source == name
              for rel in sorted(paths) if terms in f"{name} {rel}".casefold()]
    missing = {"available": False, "sources": list(configured), "warnings": [], "retained": []}
    result = missing
    path = project.local / FILE
    if project.warehouse.is_file() and not path.is_symlink():
        try:
            with gzip.open(path, "rt", encoding="utf-8") as log:
                header = json.loads(log.readline())
                if isinstance(header, dict) and header.get("mode") in {"quick", "selected", "all"}:
                    counts, rows, matched = Counter(), [], 0
                    for line in log:
                        name, rel, kind, reason = json.loads(line)
                        if name not in configured or source and name != source:
                            continue
                        if terms and terms not in f"{name} {rel} {reason}".casefold():
                            continue
                        counts[kind] += 1
                        if state and state != kind:
                            continue
                        if offset <= matched < offset + PAGE:
                            rows.append({"source": name, "path": rel, "state": kind, "reason": reason,
                                         "excluded": rel in configured[name]})
                        matched += 1
                    result = {**header, "available": True, "counts": dict(counts), "matched": matched,
                              "offset": offset, "limit": PAGE, "rows": rows}
        except (OSError, ValueError, TypeError, EOFError, zlib.error):
            pass
    result["future"] = len(future)
    if state == "future":
        result.update(offset=offset, limit=PAGE, matched=len(future),
                      rows=[{"source": name, "path": rel, "state": "future", "reason": EXCLUDED, "excluded": True}
                            for name, rel in future[offset:offset + PAGE]])
    return result
