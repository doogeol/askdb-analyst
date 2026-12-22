"""Project calendar. Plans are local project data. Reading history never creates a second activity log."""
from __future__ import annotations

import base64
import contextlib
import datetime as dt
import functools
import hashlib
import io
import json
import re
import secrets
import threading

from . import chats, ingest, osdep, statlog, stats, wiki

LIMIT = 5000
MAX_BYTES = 16 * 1024 * 1024
IMAGE_BYTES, IMAGE_TOTAL = 4 * 1024 * 1024, 8 * 1024 * 1024
IMAGE_ID = re.compile("[0-9a-f]{64}")
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
INVALID_IMAGE = "그림을 읽을 수 없습니다. PNG, JPEG, WebP 파일을 확인하세요."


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


def _image_dir(project):
    folder = project.local / "calendar-images"
    if osdep.unsafe_destination(project.local) or osdep.unsafe_destination(folder):
        raise OSError
    return folder


def _image_path(project, ident):
    if not isinstance(ident, str) or not IMAGE_ID.fullmatch(ident):
        raise ValueError(INVALID_IMAGE)
    path = _image_dir(project) / ident
    if osdep.unsafe_destination(path):
        raise OSError
    return path


def _format(raw, *, decode):
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw), formats=list(IMAGE_TYPES)) as picture:
            if picture.width * picture.height > 24_000_000 or getattr(picture, "is_animated", False):
                raise ValueError
            mime = IMAGE_TYPES[picture.format]
            if decode:
                picture.verify()
        if decode:  # verify alone may accept e.g. a JPEG missing its scan
            with Image.open(io.BytesIO(raw), formats=list(IMAGE_TYPES)) as picture:
                picture.load()
        return mime
    except Exception:
        raise ValueError(INVALID_IMAGE) from None


def _decode(data):
    if not isinstance(data, str):
        raise ValueError(INVALID_IMAGE)
    header, _, payload = data.partition(",")
    if header not in {f"data:{mime};base64" for mime in IMAGE_TYPES.values()}:
        raise ValueError(INVALID_IMAGE)
    if len(payload) > (IMAGE_BYTES + 2) // 3 * 4:
        raise ValueError("그림 한 장은 4MB까지 첨부할 수 있습니다.")
    try:
        raw = base64.b64decode(payload, validate=True)
    except ValueError:
        raise ValueError(INVALID_IMAGE) from None
    if len(raw) > IMAGE_BYTES:
        raise ValueError("그림 한 장은 4MB까지 첨부할 수 있습니다.")
    if header != f"data:{_format(raw, decode=True)};base64":
        raise ValueError(INVALID_IMAGE)
    return raw


def _ids(items):
    return {a["id"] for item in items for a in item.get("attachments", []) if a["type"] == "image"}


@functools.lru_cache(maxsize=4)
def _image_ids(local, version):
    # A board may open many pictures at once. Cache only their IDs, never the tables or bytes.
    return frozenset(_ids(_plans(local).values()))


def image(project, ident):
    path = _image_path(project, ident)
    calendar = project.local / "calendar.json"
    if osdep.unsafe_destination(calendar) or not path.is_file() or path.stat().st_size > IMAGE_BYTES:
        raise FileNotFoundError
    stat = calendar.stat()
    version = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    if ident not in _image_ids(project.local, version):
        raise FileNotFoundError
    with path.open("rb") as file:
        raw = file.read(IMAGE_BYTES + 1)
    if len(raw) > IMAGE_BYTES or hashlib.sha256(raw).hexdigest() != ident:
        raise FileNotFoundError
    return raw, _format(raw, decode=False)


def _validate_merges(rows, merges):
    """Keep merged cells inside the same rectangular TSV, without concealing any data."""
    height, width = len(rows), len(rows[0])
    if (not isinstance(merges, list) or len(merges) > height * width // 2
            or any(len(row) != width for row in rows)):
        raise ValueError("표의 병합 범위를 확인하세요.")
    covered = set()
    keys = ("row", "col", "rowspan", "colspan")
    for area in merges:
        if (not isinstance(area, dict) or set(area) != set(keys)
                or any(type(value) is not int for value in area.values())):
            raise ValueError("병합할 셀의 위치와 크기를 확인하세요.")
        row, col, down, across = (area[k] for k in keys)
        if not (0 <= row < row + down <= height and 0 <= col < col + across <= width and down * across > 1):
            raise ValueError("병합 범위가 표에 맞지 않습니다.")
        for r in range(row, row + down):
            for c in range(col, col + across):
                if (r, c) in covered or ((r, c) != (row, col) and rows[r][c]):
                    raise ValueError("병합 범위가 겹치거나 가려지는 셀에 내용이 있습니다.")
                covered.add((r, c))


def _attachments(given, project=None, previous=None, uploads=None):
    """Validate metadata on reads. On edits accept new bytes or a reference already on this note."""
    if not isinstance(given, list) or len(given) > 6:
        raise ValueError("포스트잇 하나에 그림과 표를 합쳐 6개까지 첨부할 수 있습니다.")
    result, chars, size = [], 0, 0
    for item in given:
        if not isinstance(item, dict) or item.get("type") not in ("image", "table"):
            raise ValueError("그림 또는 표를 확인하세요.")
        if item["type"] == "table":
            rows = item.get("rows")
            if set(item) - {"type", "rows", "merges"} or not isinstance(rows, list) or not 1 <= len(rows) <= 200:
                raise ValueError("표는 1~200행까지 첨부할 수 있습니다.")
            for row in rows:
                if not isinstance(row, list) or not 1 <= len(row) <= 30:
                    raise ValueError("표는 1~30열까지 첨부할 수 있습니다.")
                for cell in row:
                    _text(cell, 2000)
                    chars += len(cell)
                    if chars > 100_000:
                        raise ValueError("표의 전체 내용은 10만 자까지 첨부할 수 있습니다.")
            if "merges" in item:
                _validate_merges(rows, item["merges"])
            result.append(item)  # preserve spaces, leading zeroes and empty cells verbatim
            continue
        name = _text(item.get("name", "캡처"), 255)
        if not name or name in (".", "..") or re.search(r'[\\/:*?"<>|\x00-\x1f]', name):
            raise ValueError("그림 이름을 확인하세요.")
        if "data" in item and project is not None and not set(item) - {"type", "data", "name"}:
            raw = _decode(item["data"])
            ident = hashlib.sha256(raw).hexdigest()
            uploads[ident] = raw
            size += len(raw)
        else:
            ident = item.get("id")
            if set(item) - {"type", "id", "name"} or not isinstance(ident, str) or not IMAGE_ID.fullmatch(ident):
                raise ValueError(INVALID_IMAGE)
            if project is not None:
                if ident not in _ids([previous or {}]):
                    raise ValueError(INVALID_IMAGE)
                path = _image_path(project, ident)
                if not path.is_file() or path.stat().st_size > IMAGE_BYTES:
                    raise ValueError(INVALID_IMAGE)
                size += path.stat().st_size
        if size > IMAGE_TOTAL:
            raise ValueError("그림은 포스트잇 하나에 합계 8MB까지 첨부할 수 있습니다.")
        result.append({"type": "image", "id": ident, "name": name})
    return result


def _checked(item, project=None, previous=None, uploads=None):
    fields = {"id", "rev", "title", "memo", "kind", "status", "start", "end", "time", "color", "pinned", "attachments"}
    if not isinstance(item, dict) or set(item) - fields:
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
        if "attachments" in item:
            item = {**item, "attachments": _attachments(item["attachments"], project, previous, uploads)}
        elif previous and "attachments" in previous:
            item = {**item, "attachments": previous["attachments"]}
    elif "color" in item or "pinned" in item or "attachments" in item:
        raise ValueError("색상과 고정, 첨부는 포스트잇에서 사용할 수 있습니다.")
    undated = sticky and item.get("start") == item.get("end") == "" and not item.get("time")
    if not undated and day(item.get("start")) > day(item.get("end")):
        raise ValueError("종료일은 시작일과 같거나 이후여야 합니다.")
    clock = _text(item.get("time", ""), 5)
    if clock and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
        raise ValueError("시작 시간을 확인하세요.")
    return {**item, "title": title, "memo": _text(item.get("memo", ""), 1500), "time": clock}


def _plans(local):
    path = local / "calendar.json"
    if osdep.unsafe_destination(local) or osdep.unsafe_destination(path):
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


_IMAGE_LOCK = threading.Lock()
_READERS = {}
_PENDING_CLEANUP = {}


@contextlib.contextmanager
def keep_images(project):
    """A backup streams the pictures belonging to the calendar it saw while listing files.
    Delay only deletion until all readers and any ongoing save are done, never an edit."""
    key = project.local
    with _IMAGE_LOCK:
        _READERS[key] = _READERS.get(key, 0) + 1
    try:
        yield
    finally:
        with _IMAGE_LOCK:
            _READERS[key] -= 1
            if not _READERS[key]:
                del _READERS[key]
                keep = _PENDING_CLEANUP.pop(key, None)
                if keep is not None:
                    _cleanup(project, keep)


def _cleanup(project, keep):
    with contextlib.suppress(OSError):
        for path in _image_dir(project).iterdir():
            if IMAGE_ID.fullmatch(path.name) and path.name not in keep and not osdep.unsafe_destination(path):
                with contextlib.suppress(OSError):
                    path.unlink()


def change(project, data):
    items = _plans(project.local)
    before, uploads = _ids(items.values()), {}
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
        checked = _checked(data, project, items.get(key), uploads)
        if key in items and (items[key]["kind"] == "sticky") != (checked["kind"] == "sticky"):
            raise ValueError("포스트잇과 일정은 서로 바꿀 수 없습니다.")
        items.pop(key, None)
        result = items[key] = {**checked, "id": key, "rev": data.get("rev", 0) + 1}
    encoded = json.dumps(list(items.values()), ensure_ascii=False).encode()
    if len(encoded) > MAX_BYTES:
        raise ValueError("일정 저장 공간이 가득 찼습니다. 오래된 일정을 정리해 주세요.")
    project.local.mkdir(mode=0o700, exist_ok=True)
    with keep_images(project):
        # Commit the JSON only after all new files exist. A failed save leaves old references intact.
        created = []
        try:
            for ident, raw in uploads.items():
                path = _image_path(project, ident)
                path.parent.mkdir(mode=0o700, exist_ok=True)
                if not path.exists():
                    created.append(path)
                statlog._private(path, raw)
            statlog._private(project.local / "calendar.json", encoded)
        except OSError:
            for path in created:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
            raise
        if before or uploads:
            with _IMAGE_LOCK:
                _PENDING_CLEANUP[project.local] = _ids(items.values())
    return result


def notes(project):
    return {"entries": [e for e in reversed(_plans(project.local).values()) if e["kind"] == "sticky"]}


def read(project, start, end):
    first, last = day(start), day(end)
    if not 0 <= (last - first).days <= 366:
        raise ValueError("최대 1년 단위로 기간을 선택하세요.")
    entries = [e for e in _plans(project.local).values() if e["start"] <= end and e["end"] >= start]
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
