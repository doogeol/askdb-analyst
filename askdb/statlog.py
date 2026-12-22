"""Local, content-free project activity. One small append per completed action.

This directory is in the machine backup but outside the allow-list of portable exports.
No caller can persist free text. Names are resolved from the live project when viewing.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import threading
import time
import unicodedata
from collections import Counter
from pathlib import Path

from . import osdep

CAP = 30_000_000
DEFAULTS = {"enabled": True, "days": 400, "backfilled": False}
RETENTION = (90, 180, 400, 0)
MONTH = re.compile(r"events-\d{4}-\d{2}\.jsonl")
ID = re.compile(r"(?:[cfb][0-9a-f]{10}|h:[0-9a-f]{16})")
PHASES = ("queue", "find", "connect", "first", "model", "tool", "lang", "cite", "save")
COUNTS = {
    "ask.done": ("turns", "tools", "tin", "tout", "refs"),
    "sync.done": ("docs", "tables", "files_total", "files_read", "skipped", "bytes_read", "unchanged", "unreadable"),
    "sync.src": ("files", "bytes", "failed"),
    "sched.done": ("calls", "created", "updated", "proposed"),
    "report.done": ("files",), "dash.new": ("cards",), "dash.save": ("cards",), "dash.refresh": ("cards",),
    "use.src": ("refs",), "job.done": ("pages",), "wiki.save": ("added", "removed"),
}
KINDS = set(COUNTS) | set("chat.new chat.move chat.rename chat.del wiki.new wiki.move wiki.rename wiki.del wiki.check "
                          "wiki.status job.start share.on share.off".split())
ACTORS = ("me", "job", "auto", "peer")
RESULTS = ("ok", "error", "stopped", "limit", "partial", "nothing", "yielded", "interrupted", "missed", "blocked")
REASONS = set("manual quick auto accept keep review reject draft props edit session overwrite ai restore mine picture "
              "request job peer convert suggest".split())
LOCK = threading.RLock()
_CLEANED = {}


def folder(project) -> Path:
    root = project.local
    path = root / "stats"
    if osdep.unsafe_destination(root) or osdep.unsafe_destination(path):
        raise OSError("통계 기록 위치를 확인하세요.")
    return path


def _ensure(project):
    place = folder(project)
    place.mkdir(mode=0o700, parents=True, exist_ok=True)
    ignore = place / ".gitignore"
    if not ignore.exists():
        _private(ignore, b"*\n")
    return place


def _private(file: Path, content: bytes) -> None:
    temp = file.with_name(secrets.token_hex(12) + ".tmp")
    try:
        with os.fdopen(os.open(temp, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "wb") as out:
            out.write(content)
        osdep.replace(temp, file)
    finally:
        temp.unlink(missing_ok=True)


def settings(project) -> dict:
    path = folder(project) / "settings.json"
    try:
        if not osdep.unsafe_destination(path):
            data = json.loads(path.read_text("utf-8"))
            if (isinstance(data, dict) and type(data.get("enabled")) is bool and data.get("days") in RETENTION
                    and type(data.get("days")) is int):
                return {**DEFAULTS, **{key: data[key] for key in DEFAULTS if key in data and type(data[key]) in (int, bool)}}
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (ValueError, OSError):
        pass
    return {**DEFAULTS, "enabled": False}  # unreadable opt-out never enables logging


def files(project):
    place = folder(project)
    if not place.is_dir():
        return []
    return sorted(p for p in place.iterdir() if MONTH.fullmatch(p.name) and not osdep.is_link(p) and p.is_file())


def _prune(project, days):
    cutoff = int(time.time()) - days * 86400 if days else 0
    remaining = CAP
    # The zone at write time can differ from the one used for retention today.
    first = dt.datetime.fromtimestamp(cutoff - 2 * 86400).strftime("events-%Y-%m.jsonl") if cutoff else ""
    last = dt.datetime.fromtimestamp(cutoff + 2 * 86400).strftime("events-%Y-%m.jsonl") if cutoff else ""
    for file in reversed(files(project)):
        size = file.stat().st_size
        if file.name < first or remaining <= 0:
            file.unlink()
        elif file.name <= last or size > remaining:
            # Retain the most recent complete lines of a partly expired or oversized month.
            with file.open("rb") as source:
                if size > remaining:
                    source.seek(size - remaining * 9 // 10)
                    source.readline()
                kept = bytearray()
                for raw in source:
                    if event := parse(raw):
                        if event["t"] >= cutoff:
                            kept.extend(raw)
            if not kept:
                file.unlink()
            elif len(kept) != size:
                _private(file, kept)
            remaining -= len(kept)
        else:
            remaining -= size
    _CLEANED[project.local] = (dt.date.today(), CAP - remaining)


def configure(project, *, enabled=None, days=None, clear=False, backfilled=None):
    if ((enabled is not None and type(enabled) is not bool) or type(clear) is not bool or
            (days is not None and (type(days) is not int or days not in RETENTION))):
        raise ValueError("통계 기록 여부와 보관 기간을 확인하세요.")
    with LOCK:
        place = _ensure(project)
        state = settings(project)
        if enabled is not None:
            state["enabled"] = enabled
        if days is not None:
            state["days"] = days
        if clear or enabled is False or backfilled:
            state["backfilled"] = True  # do not recreate erased / deliberately unrecorded activity
        _private(place / "settings.json", json.dumps(state).encode())
        if clear:
            for file in [*files(project), place / "salt"]:
                file.unlink(missing_ok=True)
        _prune(project, state["days"])
        return state


def salt(project, create=False):
    file = folder(project) / "salt"
    if osdep.unsafe_destination(file):
        raise OSError("통계 파일 위치를 확인하세요.")
    if create:
        with contextlib.suppress(FileExistsError):
            with os.fdopen(os.open(file, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as out:
                out.write(secrets.token_bytes(32))
    return file.read_bytes() if file.exists() else b""


def digest(key, value):
    return "h:" + hashlib.sha256(key + unicodedata.normalize("NFC", value).encode()).hexdigest()[:16]


def _numbers(data, keys):
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in keys if type(data.get(k)) is int and 0 < data[k] < 2**53}


def clean(item):
    kind, stamp = item.get("k"), item.get("t")
    if kind not in KINDS or type(stamp) is not int or not 0 < stamp < 253402214400:
        return None
    out = {"t": stamp, "k": kind, "a": item.get("a") if item.get("a") in ACTORS else "me"}
    for field, allowed in (("r", RESULTS), ("w", REASONS)):
        if item.get(field) in allowed:
            out[field] = item[field]
    for field in ("o", "old", "c", "m", "uid"):
        if isinstance(item.get(field), str) and ID.fullmatch(item[field]):
            out[field] = item[field]
    if isinstance(item.get("p"), list):
        out["p"] = [v for v in item["p"][:8] if isinstance(v, str) and ID.fullmatch(v)]
    if counts := _numbers(item.get("n"), COUNTS.get(kind, ())):
        out["n"] = counts
    out.update(_numbers(item, ("d",)))
    if kind == "ask.done" and (ph := _numbers(item.get("ph"), PHASES)):
        out["ph"] = ph
    if item.get("bf") is True:
        out["bf"] = True
    return out


def parse(raw):
    if raw.endswith(b"\n") and len(raw) <= 4096:
        with contextlib.suppress(ValueError, TypeError, AttributeError, RecursionError):
            return clean(json.loads(raw))
    return None


def emit(project, kind, *, name=None, previous=None, connection=None, model=None, identity=None, **fields):
    """Object names and aliases are hashed here, never by their callers. Failures never affect the underlying write."""
    try:
        with LOCK:
            state = settings(project)
            if not state["enabled"] or (fields.get("bf") and state["backfilled"]):
                return
            item = clean({**fields, "k": kind, "t": fields.get("t", int(time.time()))})
            if not item or (state["days"] and item["t"] < time.time() - state["days"] * 86400):
                return
            place = _ensure(project)
            if any((name, previous, connection, model, identity)):
                key = salt(project, create=True)
                for field, value in (("o", name), ("old", previous), ("c", connection), ("m", model), ("uid", identity)):
                    if isinstance(value, str) and value:
                        item[field] = digest(key, value)
                if name and kind.startswith(("wiki.", "share.")) and "/" in name:
                    parts = name.split("/")
                    item["p"] = [digest(key, "/".join(parts[:i])) for i in range(1, min(len(parts), 9))]
            file = place / dt.datetime.fromtimestamp(item["t"]).strftime("events-%Y-%m.jsonl")
            if osdep.unsafe_destination(file):
                return
            line = (json.dumps(item, separators=(",", ":")) + "\n").encode()
            if len(line) > 4096:
                return
            fd = os.open(file, os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
            date, size = _CLEANED.get(project.local, (None, 0))
            if date != dt.date.today() or size + len(line) > CAP:
                _prune(project, state["days"])
            else:
                _CLEANED[project.local] = date, size + len(line)
    except Exception:
        return


def epoch(value):
    if isinstance(value, str):
        with contextlib.suppress(ValueError, OSError, OverflowError):
            return int(dt.datetime.fromisoformat(value).timestamp())
    return int(time.time())


def outcome(error, stopped=False):
    if stopped:
        return "stopped"
    if not error:
        return "ok"
    return "limit" if re.search(r"429|한도|rate.limit|quota", str(error), re.I) else "error"


def question(project, cid, entry, parents, backfill=False, save_ms=0):
    with contextlib.suppress(Exception):
        from . import chats, timing
        if entry.get("from_peer") or not entry.get("id"):
            return
        clock, tokens = entry.get("timing") or {}, entry.get("tokens") or {}
        duration = clock.get("total_ms") or int((entry.get("seconds") or 0) * 1000)
        phases = timing.phases(clock)
        phases["save"] += save_ms
        emit(project, "ask.done", t=epoch(entry.get("at")), o=cid, p=parents, identity=cid + entry["id"],
             a="auto" if entry.get("job") else "me", bf=backfill,
             connection=entry.get("backend"), model=entry.get("model"),
             d=duration + save_ms, ph=phases, r=outcome(entry.get("error"), entry.get("error") == chats.STOPPED),
             n={"turns": clock.get("model_turns"), "tools": clock.get("tool_calls"),
                "tin": tokens.get("in"), "tout": tokens.get("out"), "refs": len(entry.get("sources") or [])})


        for source, refs in Counter(row["source"] for row in entry.get("sources") or []
                                    if isinstance(row, dict) and isinstance(row.get("source"), str)).items():
            emit(project, "use.src", t=epoch(entry.get("at")), name=source, n={"refs": refs}, bf=backfill)


def sync_problem(stats):
    if not isinstance(stats, dict):
        return ""
    names = [*stats.get("failed_sources", []), *stats.get("mailbox_failures", {})]
    if not names:
        return ""
    return "일부 자료를 읽지 못했습니다. 자료에서 원인을 확인하고 다시 동기화하세요. · " + ", ".join(names)[:500]


def sync(project, state, backfill=False):
    with contextlib.suppress(Exception):
        stats = state.get("stats") or state.get("result") or {}
        auto = backfill or state.get("auto")
        end = epoch(state.get("ended_at"))
        if backfill:
            result = "error" if state.get("result") == "failed" else state.get("result")
        else:
            result = outcome(state.get("error") or sync_problem(stats), state.get("cancelled"))
        counts = {**stats, **(stats.get("reading") or {})} if isinstance(stats, dict) else {}
        emit(project, "sync.done", t=end, a="auto" if auto else "me", r=result,
             w="quick" if state.get("quick") else "auto" if auto else "manual", bf=backfill,
             d=max(0, end - epoch(state.get("started_at"))) * 1000, n=counts)


def scheduled(project, run, backfill=False):
    with contextlib.suppress(Exception):
        emit(project, "sched.done", a="auto" if run["trigger"] != "manual" else "me", t=epoch(run.get("ended")),
             identity=run["id"], name=run.get("job"), bf=backfill, r="error" if run["result"] == "failed" else run["result"],
             d=max(0, epoch(run.get("ended")) - epoch(run.get("started"))) * 1000,
             n={"calls": run["calls"], **{k: len(v) for k, v in run["pages"].items()}})


def report(project, run, backfill=False):
    with contextlib.suppress(Exception):
        emit(project, "report.done", a="auto" if run.get("due") else "me", bf=backfill,
             t=epoch(run["at"]), r="error" if run["result"] == "failed" else run["result"],
             n={"files": len(run["files"])})


def activity(project, kind, target):
    """The reference to a snapshot never includes its address, key or access code."""
    if isinstance(target, str) and target.startswith(("chat:", "dash:")):
        emit(project, kind, o=target[5:])
    else:
        emit(project, kind, name=target)


def source(project, loader, name, before):
    with contextlib.suppress(Exception):
        began, files_read, size, skipped = before
        emit(project, "sync.src", name=name, a="auto" if os.environ.get("ASKDB_AUTO_SYNC") == "1" else "me", d=int((time.monotonic() - began) * 1000),
             r="error" if name in loader.failed_sources or name in loader.mailbox_failures else "ok",
             n={"files": loader.files_read - files_read, "bytes": loader.reading_counts["bytes_read"] - size,
                "failed": len(loader.skipped) - skipped})


_FILL = threading.Lock()


def backfill(project):
    with _FILL:
        _backfill(project)


def _backfill(project):
    """Once, from the worker serving this project's first statistics request. Read a single line at a time."""
    from . import autosync, chats, reports, sched, wiki, wiki_history
    with LOCK:
        state = settings(project)
        if not state["enabled"] or state["backfilled"]:
            return
        # Live records win. History can be shorter, less precise and have different time zones.
        existing = set()
        for file in files(project):
            with file.open("rb") as source:
                for raw in source:
                    if item := parse(raw):
                        existing.add((item["k"], item.get("uid", item["t"])))
        _ensure(project)
        key = salt(project, create=True)
    nodes = {}
    if not osdep.is_link(project.chats) and not osdep.is_link(project.chats / "index.json"):
        for node in wiki.read_json(project.chats / "index.json").get("nodes") or []:
            if isinstance(node, dict) and isinstance(node.get("id"), str) and chats.ID.fullmatch(node["id"]):
                nodes[node["id"]] = node
    for cid, node in nodes.items():
        path = project.chats / f"{cid}.jsonl"
        if node.get("type") != "chat" or osdep.is_link(path) or not path.is_file():
            continue
        if not settings(project)["enabled"]:
            return
        with contextlib.suppress(OSError, KeyError), path.open("rb") as source:
            parents = chats._above(nodes, cid)[::-1]
            for line in source:
                with contextlib.suppress(ValueError, TypeError, AttributeError, RecursionError):
                    item = json.loads(line)
                    if (item.get("timing") and isinstance(item.get("at"), str)
                            and ("ask.done", digest(key, cid + item.get("id", ""))) not in existing):
                        question(project, cid, item, parents, True)
    for where in wiki_history.folders(project):
        if where.name.startswith("trash-"):
            continue
        for file in wiki_history.versions(where):
            if data := wiki_history.read_version(file):
                t = epoch(data.get("at"))
                if ("wiki.save", t) not in existing:
                    why = data.get("why")
                    emit(project, "wiki.save", t=t, bf=True, name=data.get("rel"), w=why,
                         a="job" if why in ("ai", "job") else "me")
    for run in autosync.read(project)[0]["history"]:
        if ("sync.done", epoch(run.get("ended_at"))) not in existing:
            sync(project, run, True)
    for job in sched.jobs(project):
        for run in sched.runs(project, job["id"]):
            if ("sched.done", digest(key, run["id"])) not in existing:
                scheduled(project, run, True)
    for item in reports.read_state(project).values():
        for run in item.get("history", []):
            if isinstance(run, dict) and ("report.done", epoch(run.get("at"))) not in existing:
                report(project, run, True)
    configure(project, backfilled=True)
