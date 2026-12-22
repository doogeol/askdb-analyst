"""Read-only projections of the local activity log. Dates are those of the machine running askdb."""
from __future__ import annotations

import datetime as dt
import heapq
import math
import re
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

from . import app_usage, apps, autosync, chats, dash_fs, db, ingest, osdep, sched, statlog, wiki, wiki_due, wiki_links

PAGE = 100
CACHE_BYTES = 36_000_000
_CACHE = OrderedDict()
_COUNTS = OrderedDict()
_GUARD = threading.Lock()


def _month(file: Path):
    """Index each month independently. Only an appended month can change during normal use."""
    info = file.stat()
    version = (info.st_ino, info.st_mtime_ns, info.st_size)
    with _GUARD:
        old = _CACHE.get(file)
        if old and old[0] == version:
            _CACHE.move_to_end(file)
            return old[1]
    with file.open("rb") as stream:
        events = [event for raw in stream if (event := statlog.parse(raw))]
    # Newest first, including an import of historic entries after live records.
    events.reverse()
    events.sort(key=lambda x: x["t"], reverse=True)
    with _GUARD:
        _CACHE[file] = version, events
        while sum(data[0][2] for data in _CACHE.values()) > CACHE_BYTES:
            _CACHE.popitem(last=False)
    return events


def forget(project):
    with _GUARD:
        _COUNTS.pop(project.local, None)
        for path in list(_CACHE):
            if path.parent == project.local / "stats":
                del _CACHE[path]


def period(params, today):
    try:
        if params.get("from") or params.get("to"):
            begin = dt.date.fromisoformat(params.get("from", ""))
            end = dt.date.fromisoformat(params.get("to", ""))
        else:
            days = int(params.get("days", 30))
            end, begin = today, today - dt.timedelta(days=days - 1)
        if not dt.date(1971, 1, 1) <= begin <= end <= today or (end - begin).days >= 3660:
            raise ValueError
        return begin, end
    except (ValueError, OverflowError):
        raise ValueError("오늘까지 최대 10년 안에서 시작일과 종료일을 확인하세요.") from None


def events(project, begin, end):
    start = dt.datetime.combine(begin, dt.time()).timestamp()
    stop = dt.datetime.combine(end + dt.timedelta(days=1), dt.time()).timestamp()
    # File names use the time zone at write time. A different local zone can shift
    # dates by up to 26 hours, and records from adjacent months can interleave.
    first = (begin - dt.timedelta(days=2)).strftime("%Y-%m")
    last = (end + dt.timedelta(days=2)).strftime("%Y-%m")
    months = (_month(file) for file in reversed(statlog.files(project)) if first <= file.stem[7:] <= last)
    for event in heapq.merge(*months, key=lambda e: e["t"], reverse=True):
        if start <= event["t"] < stop:
            yield event


def counters(rows):
    questions = [e for e in rows if e["k"] == "ask.done"]
    times = sorted(e["d"] for e in questions if e.get("d") and e.get("r") == "ok")
    elapsed, counts, results = Counter(), Counter(), Counter()
    for event in questions:
        if event.get("r") == "ok" and event.get("d"):
            elapsed.update(event.get("ph", {}))
        counts.update(event.get("n", {}))
        results[event.get("r")] += 1
    return {"activity": len(rows), "questions": len(questions), "failures": results["error"],
            "stopped": results["stopped"], "limits": sum(e.get("r") == "limit" for e in rows),
            "tokens": counts["tin"] + counts["tout"], "calls": counts["turns"], "tools": counts["tools"],
            "samples": len(times), "mean": round(sum(times) / len(times)) if times else None,
            "median": (times[(len(times) - 1) // 2] + times[len(times) // 2]) // 2 if len(times) >= 5 else None,
            "p90": times[math.ceil(len(times) * 0.9) - 1] if len(times) >= 5 else None,
            "duration": sum(times), "phases": dict(elapsed), "refresh": sum(e["k"] == "dash.refresh" for e in rows),
            "sync_errors": sum(e["k"] == "sync.done" and e.get("r") == "error" for e in rows),
            "job_errors": sum(e["k"] in ("job.done", "sched.done", "report.done")
                              and e.get("r") in ("error", "blocked", "interrupted") for e in rows)}


def distribution(rows):
    days, hours = Counter(), [[0] * 24 for _ in range(7)]
    for event in rows:
        at = dt.datetime.fromtimestamp(event["t"])
        days[at.date().isoformat()] += 1
        hours[at.weekday()][at.hour] += 1
    return {"days": dict(sorted(days.items())), "hours": hours}


def wiki_counts(project, refresh=False):
    with _GUARD:
        cached = _COUNTS.get(project.local)
        if not refresh and cached and time.monotonic() - cached[0] < 60:
            return cached[1]
    result = _wiki_counts(project)
    with _GUARD:
        _COUNTS[project.local] = time.monotonic(), result
        while len(_COUNTS) > 24:
            _COUNTS.popitem(last=False)
    return result


def _wiki_counts(project):
    pages = [p for p in wiki.pages(project) if p.kind != "index"]
    due = wiki_due.rows(project, dt.date.today(), pages)
    graph = wiki_links.graph(project, missing=True)
    pending = wiki.load_pending(project)
    cutoff = dt.date.today() - dt.timedelta(days=14)
    return {"pages": len(pages), "stale": sum(p.status == "reviewed" and wiki.is_stale(p, pending) for p in pages), "reviewed": sum(p.status == "reviewed" for p in pages),
            "drafts": sum(p.status == "draft" for p in pages),
            "ai_drafts": sum(p.status == "draft" and wiki_due.changed_day(p) < cutoff and (p.origin == "ai" or p.meta.get("ai_created") is not None) for p in pages),
            **due["counts"], "orphans": graph["orphan_count"], "missing": graph["missing_count"],
            "cut": graph["cut"], "topics": Counter(ingest.redact(t)[0] for p in pages for t in p.tags).most_common(20)}


def _source_counts(project, rows):
    key = statlog.salt(project)
    configured = {s["name"]: s.get("type") for s in project.load().get("sources", []) if isinstance(s.get("name"), str)}
    values = {n: {"name": ingest.redact(n)[0], "kind": kind, "used": 0} for n, kind in configured.items()}
    hashes = {statlog.digest(key, n): value for n, value in values.items()}
    for row in rows:
        if item := hashes.get(row.get("o")):
            if row["k"] == "sync.src" and "at" not in item:
                item.update(at=stamp(row["t"]), status=row.get("r"), duration=row.get("d"))
            if row["k"] == "use.src":
                item["used"] += row.get("n", {}).get("refs", 0)
    failed = Counter()
    available = project.warehouse.is_file()
    incomplete = False
    if available:
        for columns, sql in [
            (("files", "size", "empty"), "SELECT source, count(*), sum(bytes), count(*) FILTER (WHERE lines=0) FROM docs.files GROUP BY 1"),
            (("tables", "cut"), "SELECT source, count(*), count(*) FILTER (WHERE truncated) FROM docs.tables GROUP BY 1"),
            (("images",), "SELECT source, count(DISTINCT image_sha) FROM docs.image_uses GROUP BY 1"),
            (("skipped",), "SELECT source, count(*) FROM agents.skipped GROUP BY 1"),
            ((), """SELECT CASE WHEN reason LIKE '%암호%' THEN '암호' WHEN reason LIKE '%사용 중%' THEN '사용 중'
                       WHEN reason LIKE '%권한%' THEN '권한' WHEN reason LIKE '%크기%' THEN '크기'
                       WHEN reason LIKE '%형식%' THEN '형식' ELSE '기타' END, count(*) FROM agents.skipped GROUP BY 1""")]:
            try:
                for name, *data in db.run_query(project.warehouse, sql, max_rows=10000)["rows"]:
                    if not columns:
                        failed[name] = data[0]
                    elif name in values:
                        values[name].update(zip(columns, data))
            except db.QueryError:
                incomplete = True
    synced = next((e for e in rows if e["k"] == "sync.done"), None)
    return {"sources": list(values.values()), "reasons": failed.most_common(), "available": available,
            "incomplete": incomplete, "sync": {"at": stamp(synced["t"]), **synced} if synced else None}


def stamp(epoch):
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def chat_names(project):
    """Lookup only. A log ID is never joined into a filesystem path."""
    out = {}
    if not osdep.is_link(project.chats) and not osdep.is_link(project.chats / "index.json"):
        nodes = wiki.read_json(project.chats / "index.json").get("nodes") or []
        by_id = {node["id"]: node for node in nodes if isinstance(node, dict) and isinstance(node.get("id"), str)}
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("id"), str) and chats.ID.fullmatch(node["id"]):
                try:
                    parents = chats._above(by_id, node["id"])[::-1]
                except (TypeError, KeyError):
                    parents = []
                out[node["id"]] = {"parents": parents, "label": ingest.redact(str(node.get("title") or "대화"))[0],
                                    "area": "chat", "folder": node["id"].startswith("f")}
    return out


def targets(project):
    key = statlog.salt(project)
    out = chat_names(project)
    for page in wiki.pages(project):
        if page.kind == "index":
            continue
        parents = []
        out[statlog.digest(key, page.rel)] = {"parents": parents, "label": ingest.redact(page.title)[0], "area": "wiki", "path": page.rel,
                                            "folder": False, "owner": statlog.digest(key, page.owner) if page.owner else None}
        parts = page.rel.split("/")
        for i in range(1, len(parts)):
            path = "/".join(parts[:i])
            parents.append(statlog.digest(key, path))
            out[parents[-1]] = {"parents": parents[:-1], "label": ingest.redact(path)[0], "path": path, "area": "wiki", "folder": True}
    for board in dash_fs.scan(project)[1]:
        if not board.get("id"):
            continue
        out[board["id"]] = {"label": ingest.redact(board["title"])[0], "area": "dash", "folder": False}
    for job in sched.jobs(project):
        ident = "sched:" + statlog.digest(key, job["id"])
        out[ident] = {"label": ingest.redact(str(job.get("name") or "예약 작업"))[0],
                      "area": "sched", "folder": False, "job": job["id"]}
    for src in project.load().get("sources", []):
        if isinstance(src.get("name"), str):
            ident = "source:" + statlog.digest(key, src["name"])
            out[ident] = {"label": ingest.redact(src["name"])[0], "area": "source", "folder": False}
    return out


def wiki_target(event, aliases):
    """Resolve paths newest first. A creation or deletion ends a path's previous lifetime."""
    obj = event.get("o")
    if not obj:
        return None
    kind = event["k"]
    if kind == "wiki.del":
        aliases[obj] = None
        return None
    current = aliases.get(obj, obj)
    if obj not in aliases:
        # Never follow a reused folder to a different child. A moved folder alone
        # does not give us the new hash of its child, so leave its link unresolved.
        for parent in event.get("p", ()):
            if parent in aliases:
                current = None if aliases[parent] is None else ""
                break
    old = event.get("old")
    if old and old != obj:
        aliases[old] = current
    if kind == "wiki.new" or (old and old != obj):
        aliases[obj] = None
    return current


def timeline(project, rows, params, later=()):
    names = targets(project)
    actors, kind = params.get("actor"), params.get("kind")
    area, scope = params.get("area"), params.get("scope")
    nested = params.get("nested", "1") == "1"
    if ((actors and actors not in statlog.ACTORS) or (kind and kind not in statlog.KINDS | {"review", "draft"})
            or (area and area not in ("chat", "wiki", "source", "dash", "sched"))
            or (scope and scope not in names and not statlog.ID.fullmatch(scope))):
        raise ValueError("활동 필터를 확인하세요.")
    if not re.fullmatch(r"[0-9]{1,7}", params.get("offset", "0")):
        raise ValueError("목록 위치를 확인하세요.")
    skip = int(params.get("offset", 0))
    selected, aliases = [], {}
    folders, owners = Counter(), Counter()
    for event in later:
        if event["k"].startswith("wiki."):
            wiki_target(event, aliases)
    for event in rows:
        current = event.get("o")
        if event["k"].startswith(("wiki.", "share.")):
            current = wiki_target(event, aliases)
        elif event["k"] in ("use.src", "sync.src") and current:
            current = "source:" + current
        elif event["k"] == "sched.done" and current:
            current = "sched:" + current
        if kind == "draft":
            match = event["k"] in ("wiki.new", "wiki.save") and event["a"] in ("auto", "job")
        elif kind == "review":
            match = event["k"] == "wiki.status" and event.get("w") in ("review", "accept", "keep")
        else:
            match = not kind or kind == event["k"]
        if (actors and actors != event["a"]) or not match:
            continue
        target = names.get(current, {})
        category = target.get("area") or ("chat" if event["k"] == "ask.done" else
                                          "source" if event["k"] in ("sync.src", "use.src") else event["k"].split(".")[0])
        if area and area != category:
            continue
        parents = target.get("parents", [aliases.get(parent, parent) for parent in event.get("p", [])])
        if scope and scope != current and scope not in (parents if nested else parents[-1:]):
            continue
        if parents:
            folders[names.get(parents[-1], {}).get("label", "이전 폴더")] += 1
        if target.get("owner"):
            owners[target["owner"]] += 1
        selected.append((event, current))
    entries = []
    for event, key in selected[skip:skip + PAGE]:
        entries.append({"at": stamp(event["t"]), "target": key if key in names else None,
                        **({"deleted": True} if key is None and event.get("o") and event["k"].startswith("wiki.") else {}),
                        **{k: event[k] for k in ("a", "k", "r", "w", "d", "bf") if k in event}})
    counts = Counter(dt.date.fromtimestamp(e["t"]).isoformat() for e, _ in selected)
    for item in names.values():
        if not item["folder"] and item["area"] == "wiki" and item.get("parents"):
            item["folderId"] = item["parents"][-1]
    return {"items": entries, "total": len(selected), "days": dict(sorted(counts.items())), "offset": skip,
            "folders": folders.most_common(20), "owners": [n for _, n in owners.most_common(20)],
            "targets": {k: {f: v for f, v in item.items() if f not in ("owner", "parents")} for k, item in names.items()}}


def read(project, tab, params):
    today = dt.date.today()
    first, last = period(params, today)
    base = {"today": today.isoformat(), "from": first.isoformat(), "to": last.isoformat()}
    refresh = params.get("refresh") == "1"
    if tab == "wiki":
        return {**base, "wiki": wiki_counts(project, refresh)}
    statlog.backfill(project)
    base["enabled"] = statlog.settings(project)["enabled"]
    rows = list(events(project, first, last))
    if tab == "timeline":
        later = events(project, last + dt.timedelta(days=1), today) if last < today else ()
        return {**base, **timeline(project, rows, params, later)}
    if tab == "sources":
        return {**base, **_source_counts(project, rows)}
    current = counters(rows)
    if tab == "usage":
        groups = defaultdict(list)
        for event in rows:
            if event["k"] == "ask.done":
                groups[event.get("c"), event.get("m")].append(event)
        connections = sorted({c for c, _ in groups if c})
        models = sorted({m for _, m in groups if m})
        matrix = [{"connection": connections.index(c) + 1 if c else None, "model": models.index(m) + 1 if m else None,
                   **counters(group)} for (c, m), group in groups.items()]
        caps = []
        for name in apps.ADAPTERS:
            usage = app_usage.counts(name)
            if usage["day"]:
                caps.append({"hour": usage["wider_hour"], "day": usage["wider_day"], "total": usage["day"],
                             "caps": app_usage.wider(name)["caps"]})
        return {**base, "now": current, "groups": matrix, "apps": caps, "limit": sched.settings()["calls_day_all"],
                "today_calls": sched.calls_today_all(today.isoformat())}
    if tab == "speed":
        names = chat_names(project)
        return {**base, "now": current, "slow": [{"at": stamp(r["t"]), "ms": r["d"], "phases": r.get("ph", {}),
                "cid": r["o"] if r.get("o") in names else None, "title": names.get(r.get("o"), {}).get("label")}
                for r in sorted((e for e in rows if e["k"] == "ask.done" and e.get("d")), key=lambda e: -e["d"])[:10]]}
    previous = list(events(project, first - (last - first) - dt.timedelta(days=1), first - dt.timedelta(days=1)))
    boards = dash_fs.scan(project)[1]
    auto = autosync.read(project)[0]
    paused = sum(isinstance(v, dict) and bool(v.get("paused")) and type(v.get("fails")) is int and v["fails"] >= 3
                 for v in sched.states(project).values())
    last_sync = next((e for e in rows if e["k"] == "sync.done"), {})
    return {**base, "now": current, "paused": paused, "auto_paused": bool(auto["paused"] and auto["fails"] >= 3),
            "sync_failed": last_sync.get("r") == "error", "skipped": last_sync.get("n", {}).get("skipped", 0),
            "previous": counters(previous), **distribution(rows),
            "boards": len(boards), "cards": sum(b.get("cards", 0) for b in boards), "wiki": wiki_counts(project, refresh)}


def export_note(project, params):
    from . import wiki_fs
    result = read(project, "summary", params)
    now = result["now"]
    body = (f"기간 {result['from']} ~ {result['to']}\n\n"
            "| 항목 | 값 |\n| --- | ---: |\n"
            f"| 활동 | {now['activity']} |\n| 질문 | {now['questions']} |\n| 실패 | {now['failures']} |\n"
            f"| 중단 | {now['stopped']} |\n| 토큰 | {now['tokens']} |\n| 평균 응답 시간(ms) | {now['mean'] or '—'} |\n"
            f"| 점검 기한 지난 노트 | {result['wiki']['overdue']} |\n| 대시보드 카드 | {result['cards']} |")
    title = f"통계 {dt.datetime.now():%Y-%m-%d %H%M%S}"
    return wiki_fs.new_page(project, "", title, body)
