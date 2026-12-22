"""Dashboards as files (design-dashboard-tree §1): `dashboards/<folders>/<name>.dash.json`.

A dashboard is one JSON file with a stable `id`; its `sha` is that of the file bytes, and every change
carries the sha the person saw. Names and folders follow the wiki's rules (`wiki_fs` helpers are imported,
never edited); a path from a request reaches the disk only through a listing (`locate_folder`, `find`).
SQL enters a file only from a stored answer or a reviewed AI proposal, never from a request. Every write
holds `lock(project)` and replaces the file whole.
"""
from __future__ import annotations

import base64
import contextlib
import copy
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import boards, chats, dash_layout, dash_templates, dashboard, osdep, relpics, wiki, wiki_assets, wiki_fs
from . import statlog
from .config import Project

FOLDER, EXT, ASSETS, TRASH = "dashboards", ".dash.json", "assets", ".trash"
VERSION = 2
MAX_DASH, MAX_FOLDERS, MAX_CARDS, MAX_APPS, MAX_FILE = 200, 200, 24, 6, 256 * 1024
MAX_TITLE, MAX_TEXT, MAX_NOTE, MAX_DEPTH, MAX_OPS, MAX_DRAFT = 120, 20_000, 2000, 3, 200, 400_000
MAX_DIAGRAM, DIAGRAM_LANGS = 12_000, ("diagram", "mermaid", "wave", "mindmap")
WIDTHS = (3, 4, 6, 8, 12)
DASH_ID = re.compile(r"b[0-9a-f]{10}")
CARD_ID = re.compile(r"d[0-9a-f]{10}")
ASSET = re.compile(r"[0-9a-f]{20}\.(?:html|png|jpg|gif|webp)")
ASSET_IN_TEXT = re.compile(r"(?<![0-9a-f])[0-9a-f]{20}\.(?:html|png|jpg|gif|webp)")
URL = re.compile(r"(?:https?://[^\s\x00-\x1f]{1,2000}|#/[^\s\x00-\x1f]{1,500})")
PICTURES = {"image/png": ("png", b"\x89PNG\r\n\x1a\n"), "image/jpeg": ("jpg", b"\xff\xd8\xff"),
            "image/gif": ("gif", b"GIF8"), "image/webp": ("webp", b"RIFF")}
MEDIA = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f]')
SIZES = {"number": (3, 1), "chart": (6, 3), "table": (12, 4), "app": (12, 5), "text": (12, 1), "link": (3, 1),
         "image": (6, 3), "wiki": (6, 4), "diagram": (12, 4), "snap": (12, 4), "svg": (6, 3),
         "pictures": (12, 3)}
TYPES = ("query", "text", "link", "image", "wiki", "app", "slot", "diagram", "snap", "svg", "pictures")
MAX_SNAP_ROWS, MAX_SNAP_COLUMNS, MAX_SVG = 200, 64, 60_000
STALE_DRAFT = "저장하지 않은 변경이 있습니다. 먼저 저장하거나 버리세요."
OPS: dict = {}  # name -> function(ctx, doc, op); P4 registers "app.*" here

_locks: dict[str, threading.RLock] = {}


def lock(project: Project) -> threading.RLock:
    return _locks.setdefault(str(project.root), threading.RLock())


def error(status: int, code: str, text: str):
    return wiki_fs.error(status, code, text)


class Changed(wiki.WikiError):
    """The file is not the one the person saw: the page asks for its present form."""
    status, code = 409, "changed"

    def __init__(self, ident: str | None):
        super().__init__("다른 곳에서 바뀌었습니다.")
        self.ident = ident


def bad(text: str):
    return error(400, "bad_request", text)


# --- places and names ---------------------------------------------------------------------------

def root(project: Project, make: bool = False) -> Path:
    path = project.root / FOLDER
    if make and not os.path.lexists(path):
        path.mkdir()
    return path


def moved(project: Project) -> bool:
    """Whether the dashboards have a folder: from then on the old board routes are closed."""
    return root(project).is_dir()


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def sha_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def stem_of(title: str) -> str:
    """The file name a dashboard of this title gets (spaces stay; what Windows refuses goes)."""
    name = " ".join(BAD.sub(" ", wiki.nfc(str(title))).split()).strip(". ")[:60].rstrip(". ")
    name = name or "대시보드"
    if name.split(".")[0].upper() in wiki.DEVICES:
        name = "_" + name
    return name


def folder_name(typed, top: bool) -> str:
    """A folder name as typed; what could not be a name is refused, not cleaned."""
    name = wiki.nfc(typed).strip() if isinstance(typed, str) else ""
    if not name or name in (".", "..") or BAD.search(name):
        raise error(400, "bad_name", wiki_fs.TEXT["bad_name"])
    if name.startswith(".") or name.split(".")[0].upper() in wiki.DEVICES or top and name.casefold() == ASSETS:
        raise error(400, "reserved", wiki_fs.TEXT["reserved"])
    if len(name) > 60 or name != name.rstrip(". "):
        raise error(400, "bad_name", wiki_fs.TEXT["bad_name"])
    return name


def segments(rel) -> list[str]:
    text = wiki.nfc(rel).strip("/") if isinstance(rel, str) else None
    if text is None or len(text) > 400:
        raise error(400, "bad_name", wiki_fs.TEXT["bad_name"])
    return text.split("/") if text else []


def fits(project: Project, rel: str) -> None:
    if wiki_fs.units(rel) > wiki_fs.MAX_REL or len(str(root(project))) + 1 + len(rel) > wiki_fs.MAX_ABS:
        raise error(400, "too_long", wiki_fs.TEXT["too_long"])


def locate_folder(project: Project, rel) -> tuple[Path, str]:
    """(the folder, its NFC path); every segment must be in the listing of the one above."""
    current, names = root(project), []
    for segment in segments(rel):
        if not wiki_fs.plain(segment) or (not names and segment.casefold() == ASSETS):
            raise wiki_fs.missing("folder")
        found = wiki_fs.entry(current, segment) if current.is_dir() else None
        if found is None or not wiki.real_folder(found, current):
            raise wiki_fs.missing("folder")
        current = found
        names.append(wiki.nfc(found.name))
    if len(names) > MAX_DEPTH:
        raise error(400, "too_deep", wiki_fs.TEXT["too_deep"])
    return current, "/".join(names)


def reach(project: Project, rel) -> tuple[Path, str]:
    """The folder `rel`, each missing level made (3 levels, 200 folders). Caller holds the lock."""
    parts = segments(rel)
    if len(parts) > MAX_DEPTH:
        raise error(400, "too_deep", wiki_fs.TEXT["too_deep"])
    current, names = root(project, make=True), []
    for number, segment in enumerate(parts):
        found = wiki_fs.entry(current, segment)
        if found is not None:
            if not wiki.real_folder(found, current):
                raise error(409, "exists", wiki_fs.TEXT["exists"])
            current, name = found, wiki.nfc(found.name)
        else:
            name = folder_name(segment, top=not number)
            if len(scan(project)[0]) >= MAX_FOLDERS:
                raise error(409, "full", wiki_fs.TEXT["folders"])
            fits(project, "/".join([*names, name]))
            wiki_fs.free(current, name)
            with wiki_fs.writing():
                current = current / name
                current.mkdir()
        names.append(name)
    return current, "/".join(names)


# --- reading and checking a file ------------------------------------------------------------------

def _need(condition) -> None:
    if not condition:
        raise ValueError("bad dashboard file")


def _text(value, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit


def _rows(value) -> bool:
    """Columns and rows of a snapshot (dash_objects caps them; this keeps a hand-edited file in bounds)."""
    return (isinstance(value, dict) and isinstance(value.get("columns"), list) and len(value["columns"]) <= MAX_SNAP_COLUMNS
            and all(isinstance(c, str) for c in value["columns"]) and isinstance(value.get("rows"), list)
            and len(value["rows"]) <= MAX_SNAP_ROWS and all(isinstance(r, list) for r in value["rows"]))


def check_doc(doc) -> None:
    """ValueError unless `doc` is a dashboard this code can keep. An unknown card type passes untouched."""
    _need(isinstance(doc, dict) and doc.get("version") == VERSION and isinstance(doc.get("id"), str)
          and DASH_ID.fullmatch(doc["id"]) and _text(doc.get("title"), MAX_TITLE) and doc["title"].strip()
          and isinstance(doc.get("created"), str) and _text(doc.get("note", ""), MAX_NOTE)
          and isinstance(doc.get("cards"), list) and len(doc["cards"]) <= MAX_CARDS)
    seen, apps = set(), 0
    for card in doc["cards"]:
        _need(isinstance(card, dict) and isinstance(card.get("id"), str) and CARD_ID.fullmatch(card["id"])
              and card["id"] not in seen and isinstance(card.get("type"), str))
        seen.add(card["id"])
        kind = card["type"]
        if kind not in TYPES:
            continue
        _need(card.get("w") in WIDTHS and type(card.get("h")) is int and 1 <= card["h"] <= 6)
        if kind == "query":
            _need(_text(card.get("title"), dashboard.MAX_TITLE) and card.get("view") in dashboard.VIEWS
                  and _text(card.get("sql"), 20_000) and (card["view"] != "chart" or isinstance(card.get("chart"), dict))
                  and ("snapshot" not in card or _rows(card["snapshot"])))
        elif kind == "snap":
            _need(_text(card.get("title"), 200) and card.get("view") in dashboard.VIEWS and _rows(card)
                  and (card["view"] != "chart" or isinstance(card.get("chart"), dict)))
        elif kind == "svg":
            _need(_text(card.get("title"), 200) and _text(card.get("source"), MAX_SVG))
        elif kind == "pictures":  # related pictures of an answer, kept with the card (never SQL)
            _need(_text(card.get("title"), 200) and relpics.gallery_ok(card) and "sql" not in card
                  and all("sql" not in item for item in card["items"]))
        elif kind == "text":
            _need(_text(card.get("text"), MAX_TEXT))
        elif kind == "link":
            _need(_text(card.get("title"), 200) and isinstance(card.get("url"), str) and URL.fullmatch(card["url"]))
        elif kind == "image":
            _need(isinstance(card.get("asset"), str) and ASSET.fullmatch(card["asset"]) and _text(card.get("alt", ""), 300))
        elif kind == "wiki":
            _need(_text(card.get("path"), 400))
        elif kind == "diagram":  # the drawing's source text only (never SQL); the page draws it
            _need(_text(card.get("title"), 200) and _text(card.get("source"), MAX_DIAGRAM) and card["source"].strip()
                  and card.get("lang", "diagram") in DIAGRAM_LANGS and "sql" not in card)
        elif kind == "app":
            apps += 1
            _need(_text(card.get("title"), 200) and _text(card.get("current"), 60)
                  and isinstance(card.get("versions", []), list))
        elif kind == "slot":
            _need(card.get("want") in ("number", "chart", "table", "app") and _text(card.get("hint", ""), 200))
    _need(apps <= MAX_APPS)


def dump(doc: dict) -> bytes:
    return (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode("utf-8", "replace")


def read_file(file: Path) -> tuple[bytes, dict]:
    """(bytes, document); ValueError when it is too big, does not parse or breaks a limit."""
    if file.stat().st_size > MAX_FILE:
        raise ValueError("too big")
    raw = file.read_bytes()
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as exc:
        raise ValueError("unreadable") from exc
    check_doc(doc)
    return raw, doc


def _is_file(item: os.DirEntry) -> bool:
    return item.is_file(follow_symlinks=False) and not osdep.is_link(Path(item.path))


def scan(project: Project) -> tuple[list[dict], list[dict]]:
    """(folders, dashboards) in the order of a tree. A file that does not read is listed as damaged."""
    folders, found = [], []
    top = root(project)

    def walk(folder: Path, rel: str, depth: int) -> None:
        if depth > MAX_DEPTH or len(found) > 2000:
            return
        with os.scandir(folder) as listing:
            items = sorted(listing, key=lambda item: wiki.nfc(item.name))
        for item in items:
            name = wiki.nfc(item.name)
            if name.startswith(".") or (not rel and name.casefold() == ASSETS):
                continue
            path = Path(item.path)
            here = f"{rel}/{name}" if rel else name
            if item.is_dir(follow_symlinks=False) and wiki.real_folder(path, folder):
                if depth < MAX_DEPTH:
                    folders.append({"path": here, "name": name, "depth": depth + 1, "count": 0})
                    walk(path, here, depth + 1)
            elif name.endswith(EXT) and _is_file(item):
                found.append(_entry(path, here, rel, name))

    if top.is_dir():
        walk(top, "", 0)
    for folder in folders:
        folder["count"] = sum(d["folder"] == folder["path"] or d["folder"].startswith(folder["path"] + "/")
                              for d in found)
    return folders, found


def _entry(path: Path, rel: str, folder: str, name: str) -> dict:
    stem = name[: -len(EXT)]
    try:
        raw, doc = read_file(path)
    except (OSError, ValueError):
        return {"id": None, "path": rel, "folder": folder, "name": stem, "title": stem, "cards": 0, "sha": None,
                "damaged": True, "updated": None, "_file": path, "_doc": None, "_raw": None}
    try:
        updated = dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
    except OSError:
        updated = None
    return {"id": doc["id"], "path": rel, "folder": folder, "name": stem, "title": doc["title"],
            "cards": len(doc["cards"]), "sha": sha_of(raw), "damaged": False, "updated": updated,
            "_file": path, "_doc": doc, "_raw": raw}


def public(entry: dict) -> dict:
    return {key: value for key, value in entry.items() if not key.startswith("_")}


def listing(project: Project) -> dict:
    folders, found = scan(project)
    from . import dash_templates as templates
    return {"folders": folders, "dashboards": [public(e) for e in found], "trash": len(trash_items(project)),
            "max": MAX_DASH, "templates": templates.listing(), "notice": None}


def find(project: Project, ident=None, path=None) -> dict:
    """The entry of one dashboard, by id or by path; 404 when there is none."""
    if isinstance(ident, str):
        for e in scan(project)[1]:
            if e["id"] == ident:
                return e
        raise wiki_fs.missing("page")
    if isinstance(path, str) and path.endswith(EXT):
        folder_rel, _, name = wiki.nfc(path).rpartition("/")
        folder, rel = locate_folder(project, folder_rel)
        file = wiki_fs.entry(folder, name) if folder.is_dir() else None
        if file is None or not file.is_file() or osdep.is_link(file):
            raise wiki_fs.missing("page")
        return _entry(file, f"{rel}/{wiki.nfc(file.name)}" if rel else wiki.nfc(file.name), rel, wiki.nfc(file.name))
    raise wiki_fs.missing("page")


def has_draft(project: Project, ident) -> bool:
    return isinstance(ident, str) and draft_file(project, ident).is_file()


def checked(entry: dict, sha, strict: bool = False) -> None:
    if entry["damaged"]:
        return
    if sha is None and strict:
        raise bad("sha: 보고 있던 파일의 sha 를 보내야 합니다.")
    if sha is not None and sha != entry["sha"]:
        raise Changed(entry["id"])


def _cards_of(doc: dict) -> list[dict]:
    return [{"id": c["id"], "w": c.get("w"), "h": c.get("h")} for c in doc["cards"]]


def _store(doc: dict, view: dict) -> None:
    """The settled layout into the document: the block, the cards in reading order, and for the previous
    app each card's legacy size (an unknown type without a valid pair keeps what it has)."""
    by_id = {c["id"]: c for c in doc["cards"]}
    doc["cards"] = [by_id[i] for i in view["order"]]
    for cid, (w, h) in view["legacy"].items():
        card = by_id[cid]
        if dash_layout.legacy_pair(card):
            card.update(w=w, h=h)
    doc["layout"] = {"version": 1, "cols": dash_layout.COLS, "compact": view["compact"], "order": view["order"],
                     "items": view["items"]}


def settle_doc(doc: dict) -> None:
    """In place and idempotent: the `layout` block is made whole whatever the file held (design-dash-grid §2.8)."""
    _store(doc, dash_layout.settle(_cards_of(doc), doc.get("layout")))


def write_entry(file: Path, doc: dict) -> str:
    settle_doc(doc)
    data = dump(doc)
    if len(data) > MAX_FILE:
        raise error(400, "too_long", "대시보드가 너무 큽니다(256KB). 카드를 줄이세요.")
    with wiki_fs.writing():
        wiki.write_file(file, data.decode("utf-8", "replace"))
    return sha_of(data)


def new_doc(title: str, cards: list[dict]) -> dict:
    return {"version": VERSION, "id": f"b{secrets.token_hex(5)}", "title": title, "created": now(), "note": "",
            "cards": cards, "layout": {"version": 1, "cols": 12, "compact": True, "order": [], "items": {}}}


def unique_stem(folder: Path, stem: str) -> str:
    taken = wiki_fs.names_in(folder)
    name, number = stem, 1
    while f"{name}{EXT}".casefold() in taken:
        number += 1
        name = f"{stem} ({number})"
    return name


def count_dashboards(project: Project) -> int:
    return len(scan(project)[1])


# --- making ---------------------------------------------------------------------------------------

def create(project: Project, folder, title, template=None, cards: list[dict] | None = None) -> dict:
    title = wiki_fs.title_of(title)
    with lock(project):
        if cards is None:
            cards = dash_templates.cards(template, title)
            if cards is None:
                raise bad("없는 템플릿입니다.")
        if count_dashboards(project) >= MAX_DASH:
            raise error(409, "full", f"대시보드가 {MAX_DASH}개여서 더 만들 수 없습니다.")
        parent, rel = reach(project, folder)
        stem = unique_stem(parent, stem_of(title))
        fits(project, f"{rel}/{stem}{EXT}" if rel else stem + EXT)
        doc = new_doc(title, cards)
        check_doc(doc)
        sha = write_entry(parent / (stem + EXT), doc)
        statlog.emit(project, "dash.new", o=doc["id"], n={"cards": len(cards)})
        return {"id": doc["id"], "path": f"{rel}/{stem}{EXT}" if rel else stem + EXT, "sha": sha}


def new_folder(project: Project, parent, name) -> str:
    name = folder_name(name, top=not segments(parent))
    with lock(project):
        folder, rel = reach(project, parent)
        if len(segments(rel)) >= MAX_DEPTH:
            raise error(400, "too_deep", wiki_fs.TEXT["too_deep"])
        if len(scan(project)[0]) >= MAX_FOLDERS:
            raise error(409, "full", wiki_fs.TEXT["folders"])
        full = f"{rel}/{name}" if rel else name
        fits(project, full)
        wiki_fs.free(folder, name)
        with wiki_fs.writing():
            (folder / name).mkdir()
        return full


def duplicate(project: Project, ident) -> dict:
    with lock(project):
        entry = find(project, ident)
        if entry["damaged"]:
            raise error(409, "damaged", "손상된 대시보드는 복제할 수 없습니다.")
        if count_dashboards(project) >= MAX_DASH:
            raise error(409, "full", f"대시보드가 {MAX_DASH}개여서 더 만들 수 없습니다.")
        doc = copy.deepcopy(entry["_doc"])
        doc.update(id=f"b{secrets.token_hex(5)}", title=f"{doc['title']} (복사)"[:MAX_TITLE], created=now())
        renamed = {}
        for card in doc["cards"]:
            renamed[card["id"]] = card["id"] = f"d{secrets.token_hex(5)}"
        for card in doc["cards"]:  # an app's bound cards are the copies (agreements stay with the old ids)
            if card.get("type") == "app" and isinstance(card.get("data"), list):
                card["data"] = [renamed[i] for i in card["data"] if i in renamed]
        layout = doc.get("layout")
        if isinstance(layout, dict):  # the rects follow their cards
            if isinstance(layout.get("items"), dict):
                layout["items"] = {renamed.get(k, k): v for k, v in layout["items"].items()}
            if isinstance(layout.get("order"), list):
                layout["order"] = [renamed.get(i, i) for i in layout["order"]]
        parent = entry["_file"].parent
        stem = unique_stem(parent, stem_of(doc["title"]))
        rel = f"{entry['folder']}/{stem}{EXT}" if entry["folder"] else stem + EXT
        fits(project, rel)
        return {"id": doc["id"], "path": rel, "sha": write_entry(parent / (stem + EXT), doc)}


# --- rename and move -----------------------------------------------------------------------------

def _folder_entries(project: Project, rel: str) -> list[dict]:
    return [e for e in scan(project)[1] if e["folder"] == rel or e["folder"].startswith(rel + "/")]


def _refuse_drafts(project: Project, entries: list[dict]) -> None:
    if any(has_draft(project, e["id"]) for e in entries):
        raise error(409, "draft", STALE_DRAFT)


def rename(project: Project, type: str, ident=None, path=None, new=None, sha=None, dry: bool = False,
           strict: bool = False) -> dict:
    with lock(project):
        if type == "dashboard":
            entry = find(project, ident, path)
            checked(entry, sha, strict)
            title = wiki_fs.title_of(new)
            if has_draft(project, entry["id"]):
                raise error(409, "draft", STALE_DRAFT)
            if dry:
                return {}
            file, parent = entry["_file"], entry["_file"].parent
            stem = stem_of(title)
            target = file
            if stem.casefold() != entry["name"].casefold() or stem != entry["name"]:
                wiki_fs.free(parent, stem + EXT, own=file)
                target = parent / (stem + EXT)
                fits(project, f"{entry['folder']}/{stem}{EXT}" if entry["folder"] else stem + EXT)
            doc, out = entry["_doc"], None
            if not entry["damaged"]:
                doc = copy.deepcopy(doc)
                doc["title"] = title
            if target != file:
                wiki_fs.put(file, target)
            if not entry["damaged"]:
                try:
                    out = write_entry(target, doc)
                except BaseException:
                    if target != file:
                        wiki_fs.put(target, file)
                    raise
            rel = f"{entry['folder']}/{target.name}" if entry["folder"] else target.name
            return {"path": rel, "id": entry["id"], "sha": out}
        if type != "folder":
            raise bad("type 은 dashboard, folder 중 하나입니다.")
        folder, rel = locate_folder(project, path)
        if not rel:
            raise error(400, "system", wiki_fs.TEXT["folder"])
        inside = _folder_entries(project, rel)
        if dry:
            return {"dashboards": len(inside)}
        name = folder_name(new, top="/" not in rel)
        _refuse_drafts(project, inside)
        parent_rel = rel.rpartition("/")[0]
        full = f"{parent_rel}/{name}" if parent_rel else name
        fits(project, full)
        longest = max((wiki_fs.units(f"{full}/{e['path'][len(rel) + 1:]}") for e in inside), default=0)
        if longest > wiki_fs.MAX_REL:
            raise error(400, "too_long", wiki_fs.TEXT["too_long"])
        if name != folder.name:
            wiki_fs.free(folder.parent, name, own=folder)
            wiki_fs.put(folder, folder.parent / name)
        return {"path": full}


def move(project: Project, type: str, ident=None, path=None, to="", sha=None, dry: bool = False,
         strict: bool = False) -> dict:
    with lock(project):
        target, target_rel = locate_folder(project, to)
        if type == "dashboard":
            entry = find(project, ident, path)
            checked(entry, sha, strict)
            if has_draft(project, entry["id"]):
                raise error(409, "draft", STALE_DRAFT)
            file = entry["_file"]
            rel = f"{target_rel}/{file.name}" if target_rel else file.name
            fits(project, rel)
            if dry:
                return {}
            if target != file.parent:
                wiki_fs.free(target, file.name)
                wiki_fs.put(file, target / file.name)
            return {"path": rel, "id": entry["id"], "sha": entry["sha"]}
        if type != "folder":
            raise bad("type 은 dashboard, folder 중 하나입니다.")
        folder, rel = locate_folder(project, path)
        if not rel:
            raise error(400, "system", wiki_fs.TEXT["folder"])
        if target_rel == rel or target_rel.startswith(rel + "/"):
            raise error(409, "target", wiki_fs.TEXT["target"])
        inside = _folder_entries(project, rel)
        _, _, levels, longest = wiki_fs.survey(folder)
        full = f"{target_rel}/{folder.name}" if target_rel else folder.name
        if len(segments(target_rel)) + levels > MAX_DEPTH:
            raise error(400, "too_deep", wiki_fs.TEXT["too_deep"])
        fits(project, full)
        if wiki_fs.units(full) + longest > wiki_fs.MAX_REL + 1:
            raise error(400, "too_long", wiki_fs.TEXT["too_long"])
        if dry:
            return {"dashboards": len(inside)}
        _refuse_drafts(project, inside)
        if target != folder.parent:
            wiki_fs.free(target, folder.name)
            wiki_fs.put(folder, target / folder.name)
        return {"path": full}


# --- the trash ------------------------------------------------------------------------------------

def trash_folder(project: Project, make: bool = False) -> Path | None:
    folder = root(project) / TRASH
    if not os.path.lexists(folder):
        if not make:
            return None
        root(project, make=True)
        folder.mkdir()
    if not wiki.real_folder(folder, root(project)):
        raise error(409, "locked", "휴지통을 쓸 수 없습니다.")
    return folder


def delete(project: Project, type: str, ident=None, path=None, sha=None, dry: bool = False,
           strict: bool = False) -> dict:
    """Into `.trash/<id>/payload/`; nothing is removed for good."""
    with lock(project):
        if type == "dashboard":
            entry = find(project, ident, path)
            checked(entry, sha, strict)
            inside, file, rel, title = [entry], entry["_file"], entry["path"], entry["title"]
        elif type == "folder":
            file, rel = locate_folder(project, path)
            if not rel:
                raise error(400, "system", wiki_fs.TEXT["folder"])
            inside, title = _folder_entries(project, rel), file.name
        else:
            raise bad("type 은 dashboard, folder 중 하나입니다.")
        cards = sum(e["cards"] for e in inside)
        if dry:
            return {"dashboards": len(inside), "cards": cards}
        _refuse_drafts(project, [e for e in inside if e["id"]])
        identifier = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        with wiki_fs.writing():
            item = trash_folder(project, make=True) / identifier
            item.mkdir()
            try:
                info = {"version": 1, "rel": rel, "type": type, "title": title, "deleted_at": now(),
                        "dashboards": len(inside), "cards": cards}
                wiki.write_file(item / "item.json", json.dumps(info, ensure_ascii=False))
                (item / "payload").mkdir()
                osdep.replace(file, item / "payload" / file.name)
            except BaseException:
                osdep.rmtree(item, ignore_errors=True)
                raise
        return {"trash": identifier}


def trash_items(project: Project) -> list[tuple[str, Path]]:
    folder = trash_folder(project)
    if folder is None:
        return []
    with os.scandir(folder) as found:
        return sorted(((i.name, Path(i.path)) for i in found if wiki_fs.TRASH_ID.fullmatch(i.name)
                       and wiki.real_folder(Path(i.path), folder)), reverse=True)


def _info(item: Path) -> dict:
    try:
        data = json.loads((item / "item.json").read_text(encoding="utf-8"))
        assert isinstance(data, dict) and data.get("type") in ("dashboard", "folder") and isinstance(data.get("rel"), str)
        return data
    except (OSError, ValueError, AssertionError):
        return {"type": "dashboard", "rel": "", "title": item.name, "deleted_at": None, "dashboards": 0, "cards": 0}


def trash(project: Project) -> dict:
    items = []
    for identifier, item in trash_items(project):
        info = _info(item)
        items.append({"id": identifier, "type": info["type"], "title": str(info.get("title") or "")[:200],
                      "rel": str(info["rel"])[:400], "deleted_at": info.get("deleted_at"),
                      "dashboards": info.get("dashboards") if type(info.get("dashboards")) is int else 0})
    return {"items": items, "unused": [{"asset": n, "bytes": s} for n, s in unused_assets(project)]}


def _payload(item: Path) -> Path:
    folder = item / "payload"
    with os.scandir(folder) as found:
        children = [Path(c.path) for c in found]
    if len(children) != 1:
        raise error(404, "not_found", "휴지통 항목을 찾을 수 없습니다.")
    return children[0]


def restore(project: Project, identifier) -> dict:
    with lock(project):
        found = dict(trash_items(project)).get(identifier) if isinstance(identifier, str) else None
        if found is None:
            raise error(404, "not_found", "휴지통 항목을 찾을 수 없습니다.")
        info, payload = _info(found), _payload(found)
        if info["type"] == "dashboard" and count_dashboards(project) >= MAX_DASH:
            raise error(409, "full", f"대시보드가 {MAX_DASH}개여서 더 만들 수 없습니다.")
        parent_rel = wiki.nfc(info["rel"]).rpartition("/")[0]
        try:
            folder, rel = reach(project, parent_rel)
        except wiki.WikiError:
            folder, rel = reach(project, "")
        name = wiki.nfc(payload.name)
        if name.casefold() in wiki_fs.names_in(folder):
            stem, ext = (name[: -len(EXT)], EXT) if name.endswith(EXT) else (name, "")
            number = 1
            while name.casefold() in wiki_fs.names_in(folder):
                name = f"{stem} (복원{'' if number == 1 else ' ' + str(number)}){ext}"
                number += 1
        full = f"{rel}/{name}" if rel else name
        fits(project, full)
        wiki_fs.put(payload, folder / name)
        osdep.rmtree(found, ignore_errors=True)
        out = {"path": full}
        if info["type"] == "dashboard":
            with contextlib.suppress(OSError, ValueError):
                out["id"] = read_file(folder / name)[1]["id"]
        return out


def purge(project: Project, identifier=None) -> None:
    with lock(project):
        if identifier is None:
            for _, item in trash_items(project):
                osdep.rmtree(item, ignore_errors=True)
            for name, _ in unused_assets(project):
                (root(project) / ASSETS / name).unlink(missing_ok=True)
            return
        if isinstance(identifier, str) and ASSET.fullmatch(identifier):
            if identifier not in dict(unused_assets(project)):
                raise error(409, "used", "이 파일은 쓰고 있어서 지울 수 없습니다.")
            (root(project) / ASSETS / identifier).unlink(missing_ok=True)
            return
        found = dict(trash_items(project)).get(identifier) if isinstance(identifier, str) else None
        if found is None:
            raise error(404, "not_found", "휴지통 항목을 찾을 수 없습니다.")
        osdep.rmtree(found, ignore_errors=True)


# --- pictures and app sources ---------------------------------------------------------------------

def referenced(project: Project) -> set[str]:
    """Every asset name any dashboard (also in the trash) or draft mentions."""
    names: set[str] = set()
    top = root(project)
    if top.is_dir():
        for here, dirs, files in os.walk(top):
            if Path(here) == top and ASSETS in dirs:
                dirs.remove(ASSETS)
            for file in files:
                if file.endswith(EXT):
                    with contextlib.suppress(OSError):
                        names.update(ASSET_IN_TEXT.findall(Path(here, file).read_text(encoding="utf-8", errors="replace")))
    drafts = drafts_folder(project)
    if drafts.is_dir():
        for file in drafts.glob("*.json"):
            with contextlib.suppress(OSError):
                names.update(ASSET_IN_TEXT.findall(file.read_text(encoding="utf-8", errors="replace")))
    return names


def unused_assets(project: Project) -> list[tuple[str, int]]:
    folder = root(project) / ASSETS
    if not folder.is_dir():
        return []
    used = referenced(project)
    out = []
    with os.scandir(folder) as found:
        for item in sorted(found, key=lambda i: i.name):
            if ASSET.fullmatch(item.name) and item.name not in used and _is_file(item):
                out.append((item.name, item.stat().st_size))
    return out


def sniff(data: bytes) -> str | None:
    """The media type of a picture by its first bytes."""
    for media, (ext, magic) in PICTURES.items():
        if data.startswith(magic) and (ext != "webp" or data[8:12] == b"WEBP") and (ext != "gif" or data[4:6] in (b"7a", b"9a")):
            return media
    return None


def put_asset(project: Project, data: bytes, html: bool = False) -> str:
    """Store a picture (told by its bytes) or an app page by the hash of its bytes; the same bytes are the same name."""
    media = "text/html" if html else sniff(data)
    if media == "text/html":
        from . import htmlapp
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = data.decode("cp949")
            except UnicodeDecodeError:
                raise bad("HTML 파일을 읽을 수 없습니다. UTF-8 로 저장해 올려 주세요.") from None
        data, ext = text.encode("utf-8"), "html"
        if not data.strip() or len(data) > htmlapp.MAX_APP:
            raise error(400, "too_long", f"앱은 {htmlapp.MAX_APP // 1024}KB까지입니다.")
    else:
        kind = PICTURES.get(media)
        if kind is None:
            raise bad("그림(png, jpg, gif, webp)이나 HTML 파일만 올릴 수 있습니다.")
        ext = kind[0]
        if len(data) > wiki_assets.MAX_IMAGE:
            raise error(400, "too_long", "그림이 너무 큽니다.")
    name = f"{hashlib.sha256(data).hexdigest()[:20]}.{ext}"
    with lock(project):
        folder = root(project, make=True) / ASSETS
        if not os.path.lexists(folder):
            folder.mkdir()
        if not wiki.real_folder(folder, root(project)):
            raise error(409, "locked", wiki_fs.TEXT["locked"])
        target = folder / name
        if not target.is_file():
            if len(list(folder.iterdir())) >= 2000:
                raise error(409, "full", "파일이 너무 많습니다. 쓰지 않는 파일을 지우세요.")
            temporary = folder / f".{secrets.token_hex(8)}.tmp"
            try:
                temporary.write_bytes(data)
                osdep.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
    return name


def asset_file(project: Project, name) -> Path | None:
    if not (isinstance(name, str) and ASSET.fullmatch(name)):
        return None
    file = root(project) / ASSETS / name
    return file if file.is_file() and not osdep.is_link(file) else None


# --- drafts -----------------------------------------------------------------------------------------

def drafts_folder(project: Project) -> Path:
    return project.local / "dash-drafts"


def draft_file(project: Project, ident: str) -> Path:
    return drafts_folder(project) / f"{ident}.json"


def draft_put(project: Project, ident, sha, ops) -> dict:
    if not (isinstance(sha, str) and isinstance(ops, list) and len(ops) <= MAX_OPS
            and all(isinstance(op, dict) for op in ops)):
        raise bad("sha 와 ops(200개까지)가 필요합니다.")
    with lock(project):
        find(project, ident)  # 404 for one that does not exist: the id is never joined into a path before it is known
        at = now()
        text = json.dumps({"version": 1, "id": ident, "sha": sha, "ops": ops, "saved_at": at}, ensure_ascii=False)
        if len(text) > MAX_DRAFT:
            raise error(400, "too_long", "저장하지 않은 변경이 너무 큽니다.")
        folder = drafts_folder(project)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        chats._write(draft_file(project, ident), text + "\n")
        return {"saved_at": at}


def draft_get(project: Project, ident) -> dict:
    entry = find(project, ident)
    try:
        data = json.loads(draft_file(project, entry["id"]).read_text(encoding="utf-8"))
        assert isinstance(data, dict) and isinstance(data.get("ops"), list)
    except (OSError, ValueError, AssertionError):
        raise error(404, "not_found", "저장하지 않은 변경이 없습니다.") from None
    return {"sha": data.get("sha"), "ops": data["ops"], "saved_at": data.get("saved_at"),
            "stale": data.get("sha") != entry["sha"]}


def draft_delete(project: Project, ident) -> None:
    entry = find(project, ident)
    with lock(project):
        draft_file(project, entry["id"]).unlink(missing_ok=True)


# --- the page ---------------------------------------------------------------------------------------

def scrub(value):
    """A copy without any key named sql, at any depth: nothing of a stored query reaches the page."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k != "sql"}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def card_view(project: Project, card: dict) -> dict:
    if card.get("type") == "query":
        shown = dashboard.view(project, card)
        shown.update({key: card[key] for key in ("snapshot", "as_of", "data_at") if key in card})
        return scrub(shown)
    return scrub(card)


def page(project: Project, entry: dict) -> dict:
    if entry["damaged"]:
        raise error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
    doc = {**entry["_doc"], "cards": [dict(c) for c in entry["_doc"]["cards"]]}
    settle_doc(doc)  # in memory only: the file is not rewritten by a read
    return {"id": doc["id"], "path": entry["path"], "folder": entry["folder"], "title": doc["title"],
            "note": doc.get("note", ""), "created": doc["created"], "sha": entry["sha"], "max": MAX_CARDS,
            "warehouse": dashboard.warehouse_key(project) is not None,
            "synced_at": _data_time(project), "busy": False, "draft": has_draft(project, doc["id"]),
            "cards": [card_view(project, c) for c in doc["cards"]],
            "layout": {"cols": 12, "row": dash_layout.ROW, "gap": dash_layout.GAP, "compact": doc["layout"]["compact"],
                       "items": doc["layout"]["items"]}}


def _data_time(project: Project):
    from . import basis
    return basis.data_time(project)


def query_cards(entry: dict, only: str | None = None) -> list[dict]:
    return [c for c in entry["_doc"]["cards"] if c.get("type") == "query" and (only is None or c["id"] == only)]


def cards_of(project: Project, ident) -> list[dict]:
    """The query cards of a dashboard, as a report runs them (it needs their SQL)."""
    return query_cards(find(project, ident))


# --- changing a dashboard ----------------------------------------------------------------------------

def _card(doc: dict, cid, kinds: tuple = ()) -> dict:
    found = next((c for c in doc["cards"] if c["id"] == cid), None) if isinstance(cid, str) else None
    if found is None or (kinds and found["type"] not in kinds):
        raise error(404, "not_found", "카드를 찾을 수 없습니다.")
    return found


def _add(doc: dict, card: dict) -> dict:
    if len(doc["cards"]) >= MAX_CARDS:
        raise error(409, "full", f"카드는 {MAX_CARDS}장까지입니다. 쓰지 않는 카드를 떼세요.")
    card = {"id": f"d{secrets.token_hex(5)}", **card}
    doc["cards"].append(card)
    return card


def _size(kind: str, op: dict) -> dict:
    w, h = SIZES[kind]
    return {"w": op.get("w", w), "h": op.get("h", h)}


def _put(doc: dict, op: dict, kind: str, **fields) -> None:
    """A new card of `kind`, or the changed fields of the card `op["id"]`."""
    if "id" in op:
        card = _card(doc, op["id"], (kind,))
        card.update(fields)
        if "w" in op or "h" in op:
            card.update(w=op.get("w", card["w"]), h=op.get("h", card["h"]))
    else:
        _add(doc, {"type": kind, **_size(kind, op), **fields})


def _op_title(ctx, doc, op):
    doc["title"] = wiki_fs.title_of(op.get("title"))


def _op_note(ctx, doc, op):
    if not _text(op.get("note"), MAX_NOTE):
        raise bad(f"메모는 {MAX_NOTE}자까지입니다.")
    doc["note"] = op["note"]


def _op_order(ctx, doc, op):
    order, by_id = op.get("order"), {c["id"]: c for c in doc["cards"]}
    if not (isinstance(order, list) and all(isinstance(i, str) for i in order) and sorted(order) == sorted(by_id)):
        raise error(409, "changed", "카드 목록이 바뀌었습니다. 새로 고친 뒤 다시 하세요.")
    doc["cards"] = [by_id[i] for i in order]


def _op_size(ctx, doc, op):
    card = _card(doc, op.get("id"))
    w, h = op.get("w", card.get("w")), op.get("h", card.get("h"))
    if w not in WIDTHS or type(w) is not int or type(h) is not int or not 1 <= h <= 6:
        raise bad("너비는 3·4·6·8·12, 높이는 1~6 입니다.")
    card.update(w=w, h=h)


def _op_layout(ctx, doc, op):
    items, flag = op.get("items"), op.get("compact")
    if not (isinstance(items, dict) and sorted(items) == sorted(c["id"] for c in doc["cards"])):
        raise error(409, "changed", "카드 목록이 바뀌었습니다. 새로 고친 뒤 다시 하세요.")
    for rect in items.values():
        if not (isinstance(rect, list) and len(rect) == 4 and all(type(n) is int for n in rect)
                and dash_layout.valid({"": rect})):
            raise bad("카드의 자리나 크기가 올바르지 않습니다.")
    if flag is not None and type(flag) is not bool:
        raise bad("compact: 참이나 거짓이어야 합니다.")
    if not dash_layout.valid(items):
        raise bad("카드가 서로 겹칩니다.")
    if flag is None:
        flag = dash_layout.settle(_cards_of(doc), doc.get("layout"))["compact"]
    block = {"version": 1, "cols": dash_layout.COLS, "compact": flag, "items": items}
    _store(doc, dash_layout.settle(_cards_of(doc), block, trust=True))


def _op_remove(ctx, doc, op):
    card = _card(doc, op.get("id"))
    doc["cards"].remove(card)
    ctx["removed"].append(card["id"])


def _op_card(ctx, doc, op):
    card = _card(doc, op.get("id"))
    name = dashboard.title_of(op.get("title"))
    if not name:
        raise bad("이름을 적어 주세요.")
    if card["type"] in ("text", "image", "wiki", "slot"):
        raise bad("이 카드에는 이름이 없습니다.")
    card["title"] = name


def _op_text(ctx, doc, op):
    if not _text(op.get("text"), MAX_TEXT):
        raise bad(f"글은 {MAX_TEXT:,}자까지입니다.")
    _put(doc, op, "text", text=op["text"])


def _op_link(ctx, doc, op):
    title, url = dashboard.title_of(op.get("title")), op.get("url")
    if not title or not (isinstance(url, str) and URL.fullmatch(url)):
        raise bad("이름과 주소(https://, http://, #/ 로 시작)가 필요합니다.")
    _put(doc, op, "link", title=title, url=url)


def _op_image(ctx, doc, op):
    asset, alt = op.get("asset"), op.get("alt", "")
    if not (isinstance(asset, str) and ASSET.fullmatch(asset) and not asset.endswith(".html") and _text(alt, 300)):
        raise bad("올린 그림의 이름이 필요합니다.")
    if asset_file(ctx["project"], asset) is None:
        raise error(404, "not_found", "그림을 찾을 수 없습니다.")
    _put(doc, op, "image", asset=asset, alt=alt)


def _op_wiki(ctx, doc, op):
    path = op.get("path")
    parts = wiki.nfc(path).split("/") if isinstance(path, str) else []
    if not (parts and len(path) <= 400 and all(wiki_fs.plain(p) for p in parts)):
        raise bad("위키 문서의 경로가 필요합니다.")
    _put(doc, op, "wiki", path=wiki.nfc(path))


def _op_diagram(ctx, doc, op):
    source, lang = op.get("source"), op.get("lang", "diagram")
    title = dashboard.title_of(op.get("title")) or "다이어그램"
    if not (_text(source, MAX_DIAGRAM) and source.strip()):
        raise bad(f"그림 원문이 필요합니다(최대 {MAX_DIAGRAM:,}자).")
    if lang not in DIAGRAM_LANGS:
        raise bad("lang 은 diagram, mermaid, wave 또는 mindmap 입니다.")
    _put(doc, op, "diagram", title=title, source=source.replace("\r\n", "\n"), lang=lang)


def _op_slot(ctx, doc, op):
    want = op.get("want")
    if want not in ("number", "chart", "table", "app") or not _text(op.get("hint", ""), 200):
        raise bad("want 는 number, chart, table, app 중 하나입니다.")
    _add(doc, {"type": "slot", **_size(want if want != "app" else "app", op), "want": want, "hint": op.get("hint", "")})


def query_card(entry: dict, chat: str, view, title, size: dict | None = None, column_index=None) -> dict:
    """A query card from a stored answer; BoardError becomes a 400 with its words."""
    try:
        kept = dashboard.definition(entry, view, column_index)
    except boards.BoardError as exc:
        raise error(exc.status, exc.code, exc.message) from None
    name = (dashboard.title_of(title) or dashboard.title_of((kept.get("chart") or {}).get("title"))
            or dashboard.title_of(entry.get("question")) or "제목 없음")
    w, h = SIZES[view]
    return {"type": "query", "title": name, **(size or {"w": w, "h": h}), "view": view, **kept,
            "from": {"chat": chat, "entry": str(entry.get("id"))}, "saved": None,
            "question": str(entry.get("question") or "")[:boards.MAX_QUESTION], "created": chats._now()}


def _op_fill(ctx, doc, op):
    slot = _card(doc, op.get("id"), ("slot",))
    entry = op.get("_entry")
    if not isinstance(entry, dict):  # the page names an answer; the server resolved it before
        raise error(404, "not_found", "답을 찾을 수 없습니다.")
    view = op.get("view")
    if slot["want"] in ("number", "chart", "table") and view != slot["want"]:
        raise bad(f"이 칸에는 {slot['want']} 보기가 들어갑니다.")
    card = query_card(entry, str(op.get("chat")), view, op.get("title"), {"w": slot["w"], "h": slot["h"]},
                      op.get("column_index"))
    at = doc["cards"].index(slot)
    doc["cards"][at] = {"id": slot["id"], **card}


OPS.update({"title": _op_title, "note": _op_note, "order": _op_order, "size": _op_size, "layout": _op_layout, "remove": _op_remove,
            "card": _op_card, "text": _op_text, "link": _op_link, "image": _op_image, "wiki": _op_wiki,
            "slot": _op_slot, "fill": _op_fill, "diagram": _op_diagram})


def apply(project: Project, doc: dict, ops: list) -> dict:
    """The document after `ops`, or an error and nothing changed. `ctx["removed"]` lists dropped cards."""
    if not (isinstance(ops, list) and 0 < len(ops) <= MAX_OPS):
        raise bad("ops: 1~200개의 변경이 필요합니다.")
    work, ctx, made = copy.deepcopy(doc), {"project": project, "removed": []}, []
    for number, op in enumerate(ops):
        name = op.get("op") if isinstance(op, dict) else None
        function = OPS.get(name) if isinstance(name, str) else None
        if function is None:
            raise bad(f"알 수 없는 변경입니다: {str(name)[:40]}")
        before = {c["id"] for c in work["cards"]}
        function(ctx, work, op)
        made += [{"op": number, "id": c["id"]} for c in work["cards"] if c["id"] not in before]
    settle_doc(work)
    try:
        check_doc(work)
    except ValueError:
        raise bad("이 변경으로는 대시보드가 한도를 넘거나 올바르지 않습니다.") from None
    work["_removed"], work["_made"] = ctx["removed"], made
    return work


def patch(project: Project, ident, sha, ops, strict: bool = True) -> dict:
    with lock(project):
        entry = find(project, ident)
        checked(entry, sha, strict)
        if entry["damaged"]:
            raise error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
        work = apply(project, entry["_doc"], ops)
        removed, made = work.pop("_removed"), work.pop("_made")
        new = write_entry(entry["_file"], work)
        statlog.emit(project, "dash.save", o=ident, n={"cards": len(work["cards"])})
        for cid in removed:
            dashboard.cache_path(project, cid).unlink(missing_ok=True)
        draft_file(project, work["id"]).unlink(missing_ok=True)
        entry.update(_doc=work, _raw=dump(work), sha=new, title=work["title"], cards=len(work["cards"]), _made=made)
        return entry


def move_card(project: Project, ident, cid, to, sha, to_sha=None) -> tuple[dict, dict]:
    """A card (SQL, cache and all) to the end of another dashboard: both files change or neither does.
    The sha of each file the person saw is checked (`Changed` names the one that moved); a dashboard with an
    unsaved draft is refused as a rename is. Returns (source entry, target entry)."""
    if ident == to:
        raise bad("같은 대시보드입니다.")
    with lock(project):
        source, target = find(project, ident), find(project, to)
        checked(source, sha, True)
        checked(target, to_sha)
        for entry in (source, target):
            if entry["damaged"]:
                raise error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
        if has_draft(project, source["id"]) or has_draft(project, target["id"]):
            raise error(409, "draft", STALE_DRAFT)
        a, b = copy.deepcopy(source["_doc"]), copy.deepcopy(target["_doc"])
        card = _card(a, cid)
        if card["type"] == "app":
            raise error(409, "unsupported", "앱 카드는 아직 옮길 수 없습니다.")
        a["cards"].remove(card)
        b["cards"].append(card)
        try:
            check_doc(b)
        except ValueError:
            raise error(409, "full", f"옮길 대시보드가 가득 찼습니다(카드 {MAX_CARDS}장).") from None
        new_b = write_entry(target["_file"], b)  # the target first: a failure leaves the card in both, never in none
        new_a = write_entry(source["_file"], a)
        source.update(_doc=a, _raw=dump(a), sha=new_a, cards=len(a["cards"]))
        target.update(_doc=b, _raw=dump(b), sha=new_b, cards=len(b["cards"]))
        return source, target


def pin(project: Project, ident, sha, entry: dict, chat: str, view, title,
        column_index=None) -> tuple[dict, dict]:
    """(the new card, the dashboard entry): the answer's SQL goes into the file from the stored entry."""
    with lock(project):
        found = find(project, ident)
        checked(found, sha)
        if found["damaged"]:
            raise error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
        doc = copy.deepcopy(found["_doc"])
        card = _add(doc, query_card(entry, chat, view, title, column_index=column_index))
        check_doc(doc)
        new = write_entry(found["_file"], doc)
        found.update(_doc=doc, sha=new, cards=len(doc["cards"]))
        return card, found


def pin_pictures(project: Project, ident, sha, title: str, items: list[dict], source: dict,
                 question: str) -> tuple[dict, dict]:
    """A gallery of an answer's related pictures on the dashboard `ident`; with none named, on the one changed
    last, and on a new "대시보드" when there is none. Returns (the card, {id, title} of the dashboard)."""
    fields = {"type": "pictures", "title": title, "w": SIZES["pictures"][0], "h": SIZES["pictures"][1],
              "items": items, "from": source, "question": question, "created": chats._now()}
    with lock(project):
        if ident is None:
            usable = [e for e in scan(project)[1] if not e["damaged"]]
            if not usable:
                card = {"id": f"d{secrets.token_hex(5)}", **fields}
                made = create(project, "", "대시보드", cards=[card])
                return card, {"id": made["id"], "title": "대시보드"}
            ident = max(usable, key=lambda e: e["_file"].stat().st_mtime_ns)["id"]
        found = find(project, ident)
        checked(found, sha)
        if found["damaged"]:
            raise error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
        doc = copy.deepcopy(found["_doc"])
        card = _add(doc, fields)
        check_doc(doc)
        write_entry(found["_file"], doc)
        return card, {"id": doc["id"], "title": doc["title"]}


# --- search -------------------------------------------------------------------------------------------

def search(project: Project, query) -> list[dict]:
    words = str(query or "").casefold().split()[:8]
    if not words:
        return []
    hits = []

    def match(text) -> bool:
        low = str(text).casefold()
        return all(w in low for w in words)

    for e in scan(project)[1]:
        if e["damaged"]:
            continue
        doc = e["_doc"]
        if match(doc["title"]):
            hits.append({"id": e["id"], "path": e["path"], "title": doc["title"], "kind": "dashboard",
                         "snippet": doc["title"]})
        for card in doc["cards"]:
            kind, text = ("text", card.get("text")) if card["type"] == "text" else ("card", card.get("title"))
            if text and match(text):
                hits.append({"id": e["id"], "path": e["path"], "title": doc["title"], "kind": kind,
                             "card": card["id"], "snippet": " ".join(str(text).split())[:120]})
        if len(hits) >= 50:
            break
    return hits[:50]


# --- exports ---------------------------------------------------------------------------------------------

FROM_PEER = ("다른 PC에서 구독한 내용을 담은 카드({title})가 있어 내보내거나 공유 링크를 만들 수 없습니다. "
             "그 카드를 빼고 다시 시도하세요.")


def peer_check(project: Project, shown: list[dict]) -> None:
    """Refuse (409 from_peer) a page with a wiki card of a marked note or an app pinned from an answer that rests
    on another PC's text: such content never leaves as the person's own (§8.2)."""
    from . import wiki_ai  # late: wiki_ai imports half the package
    marks = wiki_ai.peer_marks(project)
    store = None
    for card in shown:
        kind, title = card.get("type", "query"), str(card.get("title") or "")[:40]
        hit = kind == "wiki" and str(card.get("path") or "") in marks
        origin = card.get("from") if isinstance(card.get("from"), dict) else {}
        cid = origin.get("chat")
        if not hit and kind == "app" and isinstance(cid, str) and chats.ID.fullmatch(cid):
            try:
                store = store or chats.ChatStore(project)
                entries = store.entries(cid)
            except (OSError, ValueError, chats.ChatError):
                continue
            for entry in entries:
                if wiki_ai.tainted(entry, marks) is not None:
                    hit = True
                    break
                if entry.get("id") == origin.get("entry"):
                    break
        if hit:
            raise error(409, "from_peer", FROM_PEER.format(title=title))


def export_cards(project: Project, shown: list[dict]) -> list[dict]:
    """Page cards made ready for a file: pictures as data, wiki pages as their Markdown, a diagram as its
    source and language, an app as its source (never its linked rows). Slots are left out; a link keeps its
    title only. Nothing of SQL or an address; a wiki card's path stays only to find its pictures."""
    peer_check(project, shown)
    out, budget = [], relpics.Budget()
    for card in shown:
        kind = card.get("type", "query")
        if kind == "slot":
            continue
        card = dict(card)
        if kind == "query" and card.get("state") != "ok" and isinstance(card.get("snapshot"), dict):
            kept = card["snapshot"]  # what the person kept in the card, said to be of its own time
            card.update(state="ok", result={k: kept.get(k) for k in ("columns", "rows", "truncated")},
                        synced_at=kept.get("data_at") or kept.get("at"), ran_at=kept.get("at"))
            if card.get("view") != "table":
                card["view"] = "table"
        elif kind == "snap":
            card.update(type="query", state="ok", result={k: card.get(k) for k in ("columns", "rows", "truncated")},
                        synced_at=card.get("data_at") or card.get("as_of"), ran_at=card.get("as_of"))
            if card.get("view") == "number" and not isinstance(card.get("number"), dict):
                card["view"] = "table"
        if kind == "link":
            card.pop("url", None)
        elif kind == "image":
            file = asset_file(project, card.get("asset"))
            if file is not None and file.stat().st_size <= 5_000_000:
                media = MEDIA.get(file.suffix[1:], "image/png")
                card["src"] = f"data:{media};base64," + base64.b64encode(file.read_bytes()).decode("ascii")
            card.pop("asset", None)
        elif kind == "wiki":
            card["rel"] = str(card.get("path") or "")  # its pictures are read from its folder, never said
            card["body"] = _wiki_text(project, card.pop("path", ""))
        elif kind == "pictures":
            card["items"] = _picture_items(project, card, budget)
            card.pop("from", None)
        elif kind == "diagram":  # drawn in the page (its source and language kept)
            card["source"] = str(card.get("source") or "")
            card["lang"] = card.get("lang") if card.get("lang") in DIAGRAM_LANGS else "diagram"
        elif kind == "app":
            file = asset_file(project, card.get("current"))
            card["source"] = file.read_text(encoding="utf-8", errors="replace") if file else ""
        out.append(card)
    return out


def _picture_items(project: Project, card: dict, budget) -> list[dict]:
    """The items of a gallery card for a file: each one's words, and as `src` the thumbnail kept for the answer
    it came from (`relpics.embedded`: its own checks and caps; never a sensitive one, nothing from outside)."""
    origin = card.get("from") if isinstance(card.get("from"), dict) else {}
    cid, eid = origin.get("chat"), origin.get("entry")
    wanted = {i["id"]: i for i in card.get("items") or []}
    data = {}
    if isinstance(cid, str) and chats.ID.fullmatch(cid):
        try:
            entry = next((e for e in chats.ChatStore(project).entries(cid) if e.get("id") == eid), None)
            if entry is not None:
                kept = [i for i in relpics.stored(entry) if i["id"] in wanted and not wanted[i["id"]].get("sensitive")]
                data = relpics.embedded(project, cid, {**entry, relpics.RELATED: kept}, budget).get("_relpics_data") or {}
        except (OSError, ValueError, chats.ChatError):  # the conversation is gone: the words stay
            pass
    out = []
    for key, item in wanted.items():
        kept = {"kind": "table" if item.get("kind") == "table" else "image", "words": relpics.line_of(item),
                "caption": str(item.get("caption") or item.get("alt") or "")[:200],
                "sensitive": bool(item.get("sensitive"))}
        if key in data:
            kept["src"] = data[key]
        out.append(kept)
    return out


def _wiki_text(project: Project, path) -> str:
    try:
        file = wiki_fs.locate(project, path, "page")
        text = file.read_text(encoding="utf-8", errors="replace")
    except (wiki.WikiError, OSError):
        return "문서를 찾을 수 없습니다."
    if text.startswith("---"):
        text = text.split("\n---", 1)[-1].lstrip("-\n")
    if wiki.page_type(file.name) == "mdx":   # the card shows the lowered text, never JSX (design-mdx D5)
        from . import mdx
        text = mdx.to_md(text)["markdown"]
    return text[:4000]


# --- migration (design §1.1) ---------------------------------------------------------------------------------

def pending(project: Project) -> bool:
    return (boards.folder(project) / dashboard.FILE).is_file()


def _legacy_card(card: dict) -> dict:
    if card.get("view") == relpics.CARD_VIEW:  # a gallery of related pictures: nothing to compute
        w, h = SIZES["pictures"]
        out = {"id": card["id"], "type": "pictures", "title": card["title"], "w": w, "h": h, "items": card["items"],
               "from": card["from"], "question": str(card.get("question") or "")}
        if isinstance(card.get("created"), str):
            out["created"] = card["created"]
        return out
    out = {"id": card["id"], "type": "query", "title": card["title"], "w": 12 if card["w"] >= 2 else 6,
           "h": {"chart": 3, "table": 4, "number": 1}[card["view"]], "view": card["view"], "sql": card["sql"]}
    for key in ("chart", "column", "column_index", "column_names"):
        if key in card:
            out[key] = card[key]
    out.update({"from": card.get("from"), "saved": None, "question": card.get("question", "")})
    if isinstance(card.get("created"), str):
        out["created"] = card["created"]
    return out


def migrate(project: Project) -> str | None:
    """Move `boards/dashboard.json` into the tree. None when done or nothing to do; the old file's
    message when it is damaged (nothing is changed then). Safe to run again after any crash."""
    with lock(project):
        old = boards.folder(project) / dashboard.FILE
        if not old.is_file():
            return None
        try:
            cards = dashboard.load_cards(project)
        except boards.BoardError as exc:
            return exc.message
        ids = [c["id"] for c in cards]
        top = root(project, make=True)
        made, name, number = None, "대시보드", 1
        while made is None:
            existing = wiki_fs.entry(top, name + EXT)
            if existing is None:  # step 2
                created = min((c["created"] for c in cards if isinstance(c.get("created"), str)), default=now())
                doc = {**new_doc("대시보드", [_legacy_card(c) for c in cards]), "created": created}
                check_doc(doc)
                write_entry(top / (name + EXT), doc)
                made = doc["id"]
            else:
                try:
                    found = read_file(existing)[1]
                    if [c["id"] for c in found["cards"]] == ids:
                        made = found["id"]
                except (OSError, ValueError):
                    pass
            if made is None:
                number += 1
                name = "대시보드 (이전)" if number == 2 else f"대시보드 (이전 {number - 1})"
        _reports(project, made)  # step 3
        target = boards.folder(project) / "dashboard.v1.json"  # step 4
        if os.path.lexists(target):
            target = target.with_name(f"dashboard.v1-{time.strftime('%Y%m%d-%H%M%S')}.json")
        osdep.replace(old, target)
        return None


def _reports(project: Project, ident: str) -> None:
    from . import reports
    try:
        items = reports.load(project)
    except boards.BoardError:
        return  # a damaged file is left alone
    if any("dashboard" not in item for item in items):
        reports._store(project, [{**item, "dashboard": item.get("dashboard", ident)} for item in items])
