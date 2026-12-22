"""Project calendar. Plans are local project data. Reading history never creates a second activity log."""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets

from . import chats, ingest, osdep, statlog, stats, wiki

LIMIT = 5000
MAX_BYTES = 16 * 1024 * 1024


class Conflict(Exception):
    pass


def day(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            parsed = dt.date.fromisoformat(value)
            if 1900 <= parsed.year <= 2100:
                return parsed
        except ValueError:
            pass
    raise ValueError("날짜를 확인하세요. 1900년부터 2100년까지 입력할 수 있습니다.")


def _text(value, size):
    if not isinstance(value, str) or len(value) > size or "\0" in value:
        raise ValueError(f"입력한 내용을 확인하세요. 최대 {size}자입니다.")
    return value.strip()


COLOURS = ("lemon", "mint", "sky", "rose", "lilac")


def _checked(item):
    if not isinstance(item, dict) or set(item) - {"id", "rev", "title", "memo", "kind", "status", "start", "end", "time", "color", "pinned"}:
        raise ValueError("일정 항목을 확인하세요.")
    title = _text(item.get("title"), 120)
    if not title:
        raise ValueError("제목을 입력하세요.")
    if item.get("kind") not in ("plan", "project", "sticky") or item.get("status") not in ("todo", "active", "done"):
        raise ValueError("종류와 진행 상태를 확인하세요.")
    sticky = item["kind"] == "sticky"
    if sticky:
        if item.get("color") not in COLOURS or type(item.get("pinned")) is not bool:
            raise ValueError("포스트잇 색상과 고정 여부를 확인하세요.")
    elif "color" in item or "pinned" in item:
        raise ValueError("색상과 고정은 포스트잇에서 사용할 수 있습니다.")
    undated = sticky and item.get("start") == item.get("end") == "" and not item.get("time")
    if not undated and day(item.get("start")) > day(item.get("end")):
        raise ValueError("종료일은 시작일과 같거나 이후여야 합니다.")
    clock = _text(item.get("time", ""), 5)
    if clock and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
        raise ValueError("시작 시간을 확인하세요.")
    return {**item, "title": title, "memo": _text(item.get("memo", ""), 1500), "time": clock}


def _plans(project):
    path = project.local / "calendar.json"
    if osdep.unsafe_destination(project.local) or osdep.unsafe_destination(path):
        raise OSError
    try:
        if path.stat().st_size > MAX_BYTES or not path.is_file():
            raise OSError
        items = json.loads(path.read_text("utf-8"))
        if not isinstance(items, list) or len(items) > LIMIT:
            raise OSError
        out = {}
        for raw in items:
            item = _checked(raw)
            key = item.get("id")
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key) or key in out or type(item.get("rev")) is not int:
                raise OSError
            out[key] = item
        return out
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        raise OSError from None


def change(project, data):
    items = _plans(project)
    key = data.get("id")
    if "id" in data or "rev" in data:
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key) or type(data.get("rev")) is not int:
            raise ValueError("일정 번호를 확인하세요.")
        if key not in items or items[key]["rev"] != data["rev"]:
            raise Conflict
    elif len(items) >= LIMIT:
        raise ValueError("일정은 프로젝트당 5,000개까지 저장할 수 있습니다.")
    if key and data.get("delete") is True and set(data) == {"id", "rev", "delete"}:
        del items[key]
        result = {"deleted": True}
    else:
        key = key or secrets.token_hex(12)
        checked = _checked(data)
        if key in items and (items[key]["kind"] == "sticky") != (checked["kind"] == "sticky"):
            raise ValueError("포스트잇과 일정은 서로 바꿀 수 없습니다.")
        items.pop(key, None)
        result = items[key] = {**checked, "id": key, "rev": data.get("rev", 0) + 1}
    encoded = json.dumps(list(items.values()), ensure_ascii=False).encode()
    if len(encoded) > MAX_BYTES:
        raise ValueError("일정 저장 공간이 가득 찼습니다. 오래된 일정을 정리해 주세요.")
    project.local.mkdir(mode=0o700, exist_ok=True)
    statlog._private(project.local / "calendar.json", encoded)
    return result


def notes(project):
    return {"entries": [e for e in reversed(_plans(project).values()) if e["kind"] == "sticky"]}


def read(project, start, end):
    first, last = day(start), day(end)
    if not 0 <= (last - first).days <= 366:
        raise ValueError("최대 1년 단위로 기간을 선택하세요.")
    entries = [e for e in _plans(project).values() if e["start"] <= end and e["end"] >= start]
    seen = set()
    truncated = False

    def record(kind, stamp, title, **target):
        nonlocal truncated
        date = stamp[:10]
        if not start <= date <= end:
            return
        if len(entries) >= 30000:
            truncated = True
            return
        entries.append({"start": date, "end": date, "time": stamp[11:16], "title": ingest.redact(title[:240])[0],
                        "kind": kind, **target})
        if "path" in target:
            seen.add((target["path"], date))

    if not osdep.is_link(project.chats) and not osdep.is_link(project.chats / "index.json"):
        for node in wiki.read_json(project.chats / "index.json").get("nodes") or []:
            if (isinstance(node, dict) and node.get("type") == "chat" and isinstance(node.get("id"), str)
                    and chats.ID.fullmatch(node["id"]) and isinstance(node.get("created_at"), str)):
                record("chat", node["created_at"], str(node.get("title") or "대화"), chat=node["id"])
    salt = statlog.salt(project)
    pages = {}
    for page in wiki.iter_pages(project):
        if page.kind == "index":
            continue
        pages[statlog.digest(salt, page.rel)] = (page.rel, page.title, page.updated, page.mtime)
    aliases = {}
    # Resolve renames later than the requested month as well.
    if salt and first <= dt.date.today():
        for event in stats.events(project, first, dt.date.today()):
            kind = event["k"]
            if not kind.startswith("wiki."):
                continue
            key = stats.wiki_target(event, aliases)
            if kind not in ("wiki.new", "wiki.save"):
                continue
            action = "created" if kind == "wiki.new" else "edited"
            if key in pages:
                path, title, _, _ = pages[key]
                record(action, stats.stamp(event["t"]), title, path=path)
            elif key is None and event.get("o"):
                record(action, stats.stamp(event["t"]), "삭제된 노트", deleted=True)
    for path, title, updated, mtime in pages.values():
        date = updated[:10] if wiki.day(updated) else dt.date.fromtimestamp(mtime).isoformat()
        if (path, date) not in seen:
            record("updated", date, title, path=path)
    return {"entries": entries, "truncated": truncated}
