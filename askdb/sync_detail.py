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
    if all(n in REASONS or n.startswith(excluded) or isolate.kind_of(n) == isolate.TOO_BIG for n in notes):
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


def page(project, source="", state="", query="", offset=0):
    """Only one page and totals are held in memory, even for very large folder sources."""
    missing = {"available": False}
    path = project.local / FILE
    if not project.warehouse.is_file() or path.is_symlink():
        return missing
    try:
        with gzip.open(path, "rt", encoding="utf-8") as log:
            header = json.loads(log.readline())
            if not isinstance(header, dict) or header.get("mode") not in {"quick", "selected", "all"}:
                return missing
            terms = query.strip().casefold()
            counts, rows, matched = Counter(), [], 0
            for line in log:
                name, rel, kind, reason = json.loads(line)
                if source and name != source:
                    continue
                if terms and terms not in f"{name} {rel} {reason}".casefold():
                    continue
                counts[kind] += 1
                if state and state != kind:
                    continue
                if offset <= matched < offset + PAGE:
                    rows.append({"source": name, "path": rel, "state": kind, "reason": reason})
                matched += 1
            return {**header, "available": True, "counts": dict(counts), "matched": matched,
                    "offset": offset, "limit": PAGE, "rows": rows}
    except (OSError, ValueError, TypeError, EOFError, zlib.error):
        return missing
