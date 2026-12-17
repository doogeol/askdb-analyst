"""What this project gives to other PCs (design agent §5, §8.1): 묶음, grants and the item table, kept in
`local/peer/shares.json`, and the exact bytes of each item.

An item id (`i` + 16 hex, random) stands for one path and is what a peer sees: it is looked up in this table,
built from the wiki's listing, never joined into a path. Drafts of the editor, `wiki/.trash`, `local/`,
`subscribed/`, `index.md`, rejected pages and pages marked `from_peer` are never items. A note leaves as masked
markdown, a picture by its hash name, a report as a masked data snapshot of its latest xlsx.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import io
import json
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass

from . import reports, share, wiki, wiki_assets, wiki_fs, wiki_share
from .boards import BoardError
from .config import Project
from .ingest import redact

KINDS = ("wiki_folder", "wiki_note", "report")
DASH_KINDS = ("dashboard", "dash_folder")
RAW_ITEM_KINDS, RAW_LEVEL = ("source_doc", "table"), 2  # peer_raw: read-only, never above 구독
NO_DASH = "대시보드는 아직 공유할 수 없습니다. 대시보드 기능이 합쳐진 뒤에 씁니다."
MAX_SHARES, MAX_ITEMS, MAX_NAME, MAX_GRANTS = 50, 50, 60, 500
MAX_NOTE, MAX_ITEM = 2_000_000, 20_000_000
MAX_GONE = 2000
SAMPLE_BYTES = MAX_NOTE  # of the sample shown by 미리보기
MAX_SHEETS, MAX_ROWS, MAX_COLUMNS, MAX_CELL = 20, 5000, 100, 2000
LEVELS = {0: "없음", 1: "보기", 2: "구독", 3: "제안", 4: "편집"}
EXPIRY = {**share.CHOICES, "90d": 90 * 86400}
EXPIRY_LABELS = {"1h": "1시간", "8h": "8시간", "1d": "1일", "3d": "3일", "7d": "7일", "30d": "30일",
                 "90d": "90일", "none": "무기한"}
SHARE_ID = re.compile(r"h[0-9a-f]{10}")
ITEM_ID = re.compile(r"i[0-9a-f]{16}")

_LINK = re.compile(r"(!?)\[([^\[\]\n]{0,500})\]\(((?:[^()\n]|\([^()\n]{0,500}\)){0,2000})\)")
_EVIDENCE_LINE = re.compile(r"\s*(?:(\d{1,4})\.|[-*])\s+(.*)")
_RANGE = re.compile(r"(\d+(?:~\d+)?)행(.*)$")


class SharingError(wiki.WikiError):
    """A refusal: a sentence for the screen, a status and a code."""

    def __init__(self, text: str, status: int = 400, code: str = "bad_request"):
        super().__init__(text)
        self.status, self.code = status, code


def dash_available() -> bool:
    return importlib.util.find_spec("askdb.dash_fs") is not None


# --- the book of one project ------------------------------------------------------------------------

def path(project: Project):
    return project.local / "peer" / "shares.json"


def load(project: Project) -> dict:
    """{"shares", "grants", "items"}. A damaged file is refused, never replaced."""
    try:
        data = json.loads(path(project).read_text(encoding="utf-8"))
        assert isinstance(data["shares"], list) and isinstance(data["grants"], list)
        assert isinstance(data["items"], dict)
    except FileNotFoundError:
        return {"version": 1, "shares": [], "grants": [], "items": {}}
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RecursionError):
        raise SharingError("공유 목록(local/peer/shares.json)을 읽을 수 없습니다.", 409, "damaged") from None
    return data


def save(project: Project, book: dict) -> None:
    wiki.write_json(path(project), book)


def find(book: dict, sid: str) -> dict:
    found = next((s for s in book["shares"] if s["id"] == sid), None)
    if found is None:
        raise SharingError("묶음을 찾을 수 없습니다.", 404, "not_found")
    return found


# --- what a 묶음 may hold -----------------------------------------------------------------------------

def _ref(project: Project, item) -> dict:
    """The checked {"kind", "ref"} of one item as typed."""
    if not isinstance(item, dict) or not isinstance(item.get("ref"), str) or len(item["ref"]) > 400:
        raise SharingError("묶음에 담을 것을 고르세요.")
    kind, ref = item.get("kind"), wiki.nfc(item["ref"])
    if kind in DASH_KINDS:
        if not dash_available():
            raise SharingError(NO_DASH, 400, "no_dashboards")
        raise SharingError(NO_DASH, 400, "no_dashboards")
    if kind not in KINDS:
        raise SharingError("묶음에 담을 수 없는 종류입니다.")
    try:
        if kind == "wiki_folder":
            if not ref or not wiki_fs.locate(project, ref, "folder"):
                raise SharingError("위키 전체는 한 번에 공유할 수 없습니다. 폴더를 고르세요.")
        elif kind == "wiki_note":
            if ref == "index.md":
                raise SharingError("목차는 공유하지 않습니다.")
            wiki_fs.locate(project, ref, "page")
        else:
            reports.find(project, ref)
    except SharingError:
        raise
    except (wiki.WikiError, BoardError):
        raise SharingError("고른 항목을 찾을 수 없습니다.", 404, "not_found") from None
    return {"kind": kind, "ref": ref}


def _checked(project: Project, data: dict, old: dict | None = None) -> dict:
    given = {**(old or {}), **data}
    name = " ".join(wiki.CONTROL.sub("", str(given.get("name") or "")).split())[:MAX_NAME]
    if not name:
        raise SharingError("묶음 이름을 적어 주세요.")
    items = given.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise SharingError(f"묶음에는 1~{MAX_ITEMS}개를 담습니다.")
    if "items" in data or old is None:
        items = [_ref(project, item) for item in items]
        items = [dict(t) for t in dict.fromkeys(tuple(item.items()) for item in items)]
    ai, hide = given.get("ai", "deny"), given.get("hide_sources", False)
    if ai not in ("allow", "deny"):
        raise SharingError("ai 는 allow 또는 deny 입니다.")
    if not isinstance(hide, bool):
        raise SharingError("hide_sources 는 true 또는 false 입니다.")
    return {"name": name, "items": items, "ai": ai, "hide_sources": hide, "raw": (old or {}).get("raw", [])}


def create(project: Project, data: dict) -> dict:
    with wiki.lock(project):
        book = load(project)
        if len(book["shares"]) >= MAX_SHARES:
            raise SharingError(f"묶음은 {MAX_SHARES}개까지입니다.", 409, "full")
        made = {"id": "h" + secrets.token_hex(5), **_checked(project, data)}
        book["shares"].append(made)
        save(project, book)
    return made


def change(project: Project, sid: str, data: dict) -> dict:
    with wiki.lock(project):
        book = load(project)
        old = find(book, sid)
        made = {**old, **_checked(project, data, old)}
        book["shares"] = [made if s["id"] == sid else s for s in book["shares"]]
        save(project, book)
    return made


def delete(project: Project, sid: str) -> None:
    with wiki.lock(project):
        book = load(project)
        find(book, sid)
        book["shares"] = [s for s in book["shares"] if s["id"] != sid]
        book["grants"] = [g for g in book["grants"] if g["share"] != sid]
        save(project, book)
        from . import peer_raw

        peer_raw.drop_files(project, sid)


def view_share(project: Project, made: dict) -> dict:
    """A 묶음 for the screen: each item with its title and whether it still exists."""
    items = []
    for item in made["items"]:
        title, ok = item["ref"], False
        try:
            if item["kind"] == "wiki_folder":
                wiki_fs.locate(project, item["ref"], "folder")
                ok = True
            elif item["kind"] == "wiki_note":
                title = redact(wiki.read_page(item["ref"], wiki_fs.locate(project, item["ref"], "page")).title)[0]
                ok = True
            elif item["kind"] == "report":
                title = redact(reports.find(project, item["ref"])["title"])[0]
                ok = report_bytes(project, item["ref"]) is not None
        except (wiki.WikiError, BoardError, OSError):
            pass
        items.append({**item, "title": title, "ok": ok})
    from . import peer_raw
    return {"id": made["id"], "name": made["name"], "items": items, "ai": made["ai"],
            "hide_sources": made["hide_sources"], "raw": peer_raw.view(project, made)}


def pick(project: Project) -> dict:
    notes = [rel for rel, _ in wiki._listing(project.wiki) if rel != "index.md"]
    try:
        found = [{"ref": item["id"], "title": redact(item["title"])[0]} for item in reports.load(project)]
    except BoardError:
        found = []
    return {"wiki_folders": [f["path"] for f in wiki_fs.tree(project)], "wiki_notes": notes, "reports": found,
            "dashboards": [], "dash_folders": []}


# --- grants -----------------------------------------------------------------------------------------

def expiry_of(value, now: float) -> float | None:
    """A grant's end from "1d" .. "90d", "none" (no end), an absolute epoch or null."""
    if value in (None, "none"):
        return None
    if isinstance(value, str) and value in EXPIRY:
        if now == float("inf"):
            raise SharingError(share.CLOCK_UNSURE, 409, "clock")
        return now + EXPIRY[value]
    if type(value) in (int, float) and now + share.MIN_SECONDS <= value <= now + share.MAX_SECONDS:
        return float(value)
    raise SharingError("기한을 확인하세요.")


def live(grant: dict, now: float) -> bool:
    """A grant that holds now. A clock that is not believed (`now` inf) ends every grant."""
    end = grant.get("expires")
    return grant.get("level", 0) >= 1 and now != float("inf") and (end is None or end > now)


def effective(grant: dict, item: str, now: float) -> int:
    """The level of one item: the lowest that applies."""
    if not live(grant, now):
        return 0
    lowered = grant.get("max_level_items", {}).get(item)
    return grant["level"] if type(lowered) is not int else max(0, min(grant["level"], lowered))


def effective_item(grant: dict, item: "Item", now: float) -> int:
    """`effective`, with a raw item lowered to 구독: nothing is proposed or written there."""
    level = effective(grant, item.id, now)
    return min(level, RAW_LEVEL) if item.kind in RAW_ITEM_KINDS else level


def set_grant(project: Project, peer: str, sid: str, level: int, expires: float | None, by: str = "me") -> dict:
    """Level 0 ends the grant; its record stays, so the peer is told 공유가 끝났습니다 (403)."""
    if type(level) is not int or level not in LEVELS:
        raise SharingError("권한은 0~4 중 하나입니다.")
    with wiki.lock(project):
        book = load(project)
        find(book, sid)
        old = next((g for g in book["grants"] if g["peer"] == peer and g["share"] == sid), None)
        if old is None and level == 0:
            return {}
        if old is None and len(book["grants"]) >= MAX_GRANTS:
            raise SharingError("권한이 너무 많습니다.", 409, "full")
        made = {"peer": peer, "share": sid, "level": level, "expires": None if level == 0 else expires,
                "by": by, "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "max_level_items": old.get("max_level_items", {}) if old else {}}
        book["grants"] = [g for g in book["grants"] if g is not old] + [made]
        save(project, book)
    return made


def revoke_peer(project: Project, peer: str) -> list[str]:
    """Every grant of `peer` to level 0; the share ids it held."""
    with wiki.lock(project):
        book = load(project)
        held = [g["share"] for g in book["grants"] if g["peer"] == peer and g["level"] > 0]
        if held:
            for grant in book["grants"]:
                if grant["peer"] == peer:
                    grant.update(level=0, expires=None)
            save(project, book)
    return held


def view_grant(grant: dict) -> dict:
    end = grant.get("expires")
    return {"peer": grant["peer"], "share": grant["share"], "level": grant["level"],
            "word": LEVELS.get(grant["level"], ""), "at": grant.get("at"),
            "expires": None if end is None else iso(end)}


def iso(moment: float) -> str:
    return dt.datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


# --- the bytes of an item ---------------------------------------------------------------------------

def evidence_line(line: str, number: int) -> tuple[str | None, int]:
    """One line of a 근거 section as a shared note has it (None: dropped) and the number it counted to."""
    if not line.strip():
        return line, number
    if match := _EVIDENCE_LINE.fullmatch(line):
        number = int(match[1]) if match[1] else number + 1
        text = f"{number}. 자료 {number}"
        if spot := _RANGE.search(match[2]):
            tail = spot[2] if spot[2].startswith((":", " (")) else ""
            text += f" {spot[1]}행{tail}"
        return text, number
    return None, number


def _hide_evidence(lines: list[str]) -> list[str]:
    """Every 근거 section with the file names replaced by numbers; any other line in it is dropped."""
    out, rest = [], lines
    while found := wiki_share.evidence_range(rest):
        start, end = found
        out += rest[:start + 1]
        number = 0
        for line in rest[start + 1:end]:
            text, number = evidence_line(line, number)
            if text is not None:
                out.append(text)
        rest = rest[end:]
    return out + rest


def _links(line: str, rel: str, retired: set[str], pictures: dict) -> str:
    """One line: stored pictures point at `assets/<name>` (and are noted), other local paths become words."""
    def one(match) -> str:
        image, label, url = match[1], match[2], match[3].strip()
        if not image:
            return match[0] if wiki_share.ADDRESS.match(url) else label
        if wiki_share._stored(rel, url, wiki_assets.DOC):
            return wiki_share.DOC_LINE
        name = wiki_share._stored(rel, url.split("|")[0], wiki_assets.NAME)
        if name is None:
            return match[0] if wiki_share.ADDRESS.match(url) else f"[그림: {label}]"
        if name in retired:
            return wiki_share.RETIRED_WORDS
        pictures[name] = True
        return f"![{label}](assets/{name})"

    return _LINK.sub(one, line)


def note_bytes(project: Project, rel: str, hide_sources: bool) -> tuple[bytes, str, list[str], str] | None:
    """(bytes, title, picture names, changed) of a shared note, or None when it may not be an item."""
    try:
        file = wiki_fs.locate(project, rel, "page")
        page = wiki.read_page(rel, file)
        if page.big or page.meta.get("from_peer") or page.meta.get("status") == "rejected":
            return None
        body = wiki_share._body(page)  # refuses front matter that cannot be read
        retired = wiki_share._retired(project)
    except (wiki.WikiError, OSError):
        return None
    lines = wiki_share._without_hint("\n".join(wiki.masked_lines(body)[1]).split("\n"))
    if hide_sources:
        lines = _hide_evidence(lines)
    text, _ = wiki_share._without_links("\n".join(lines))
    if hide_sources:
        names = [s["name"] for s in project.load().get("sources", []) if isinstance(s, dict) and s.get("name")]
        if names:
            text = re.sub(r"`(?:%s)/[^`\n]*`" % "|".join(map(re.escape, names)), "`자료`", text)
    pictures: dict = {}
    text = "\n".join(_links(line, rel, retired, pictures) for line in text.split("\n"))
    title = redact(page.title)[0]
    meta = {"title": title, "status": page.status}
    if page.updated:
        meta["updated"] = page.updated
    data = (wiki.dump_front(meta) + text).encode("utf-8", "replace")
    if len(data) > MAX_NOTE:
        return None
    return data, title, list(pictures), page.updated or iso(page.mtime)


def picture_bytes(project: Project, name: str) -> bytes | None:
    try:
        if name in wiki_share._retired(project):
            return None
        return wiki_assets.opened(project, name)[0]
    except (wiki.WikiError, OSError):
        return None


def _cell(value):
    if isinstance(value, str):
        return redact(value[:MAX_CELL])[0]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return str(value)[:MAX_CELL]


def report_bytes(project: Project, rid: str) -> tuple[bytes, str, str] | None:
    """(bytes, title, made at) of the latest run of a report that has a workbook: its sheets as masked
    data. No query is run and no page with a script leaves."""
    from openpyxl import load_workbook

    try:
        item = reports.find(project, rid)
        history = reports.read_state(project).get(rid, {}).get("history", [])
        run = next((r for r in reversed(history) if isinstance(r, dict) and "report.xlsx" in r.get("files", [])), None)
        if run is None:
            return None
        file = reports.file_path(project, rid, run["stamp"], "report.xlsx")
        if file.stat().st_size > MAX_ITEM:
            return None
        book = load_workbook(io.BytesIO(file.read_bytes()), read_only=True, data_only=True)
        sheets = []
        for sheet in book.worksheets[:MAX_SHEETS]:
            rows = [[_cell(v) for v in row[:MAX_COLUMNS]]
                    for row, _ in zip(sheet.iter_rows(values_only=True), range(MAX_ROWS))]
            sheets.append({"name": redact(sheet.title)[0], "rows": rows})
        book.close()
    except (BoardError, OSError, ValueError, KeyError):
        return None
    title = redact(item["title"])[0]
    data = json.dumps({"title": title, "kind": "report", "at": run.get("at"), "sheets": sheets},
                      ensure_ascii=False).encode("utf-8", "replace")
    return (data, title, run.get("at") or "") if len(data) <= MAX_ITEM else None


# --- the items of one 묶음 ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Item:
    id: str
    kind: str  # "note" | "picture" | "report" | "source_doc" | "table"
    title: str
    path: str  # the display path inside the share: text only
    ref: str  # the wiki page, the picture name or the report id
    sha: str
    size: int
    changed: str


class Cache:
    """Masked bytes of notes already built, so that a manifest and the items after it read each page once."""
    MOST = 40_000_000

    def __init__(self):
        self.entries: OrderedDict = OrderedDict()
        self.held = 0

    def note(self, project: Project, rel: str, file, hide: bool):
        try:
            stamp = file.stat()
        except OSError:
            return None
        key = (str(project.root), rel, hide, stamp.st_mtime_ns, stamp.st_size,
               _marker(project.local / wiki_assets.RETIRED))
        if key in self.entries:
            self.entries.move_to_end(key)
            return self.entries[key]
        made = note_bytes(project, rel, hide)
        self.entries[key] = made
        self.held += len(made[0]) if made else 0
        while self.entries and self.held > self.MOST:
            old = self.entries.popitem(last=False)[1]
            self.held -= len(old[0]) if old else 0
        return made


def _marker(file) -> int:
    try:
        return file.stat().st_mtime_ns
    except OSError:
        return 0


def _sources(project: Project, made: dict):
    """(kind, ref, display path) of the notes and reports a 묶음 covers, from the listings."""
    listing = None
    for item in made["items"]:
        kind, ref = item.get("kind"), item.get("ref")
        if kind == "report":
            yield "report", ref, f"reports/{ref}.json"
            continue
        if kind not in ("wiki_folder", "wiki_note"):
            continue
        listing = listing if listing is not None else wiki._listing(project.wiki)
        for rel, file in listing:
            if rel == "index.md":
                continue
            if kind == "wiki_note" and rel == ref:
                yield "note", rel, rel.rsplit("/", 1)[-1]
            elif kind == "wiki_folder" and rel.startswith(ref + "/"):
                yield "note", rel, f"{ref.rsplit('/', 1)[-1]}/{rel[len(ref) + 1:]}"


def build_items(project: Project, sid: str, cache: Cache) -> list[Item]:
    """Every item of a 묶음 as it stands now, with ids from the table (new paths get new ids, kept)."""
    with wiki.lock(project):
        book = load(project)
        made = find(book, sid)
        files = dict(wiki._listing(project.wiki))
        found: dict = {}  # key -> (kind, title, path, ref, bytes, changed)
        pictures: dict = {}
        for kind, ref, shown in _sources(project, made):
            if kind == "report":
                got = report_bytes(project, ref)
                if got:
                    found[f"report:{ref}"] = ("report", got[1], shown, ref, got[0], got[2])
                continue
            got = cache.note(project, ref, files[ref], made["hide_sources"])
            if got:
                found[f"note:{ref}"] = ("note", got[1], shown, ref, got[0], got[3])
                pictures.update(dict.fromkeys(got[2]))
        for name in pictures:
            data = picture_bytes(project, name)
            if data is not None:
                found[f"picture:{name}"] = ("picture", name, f"assets/{name}", name, data, "")
        from . import peer_raw

        found = {key: (kind, title, shown, ref, hashlib.sha256(data).hexdigest(), len(data), changed)
                 for key, (kind, title, shown, ref, data, changed) in found.items()}
        found.update(peer_raw.entries(project, sid, made))
        table = book["items"]
        new = [key for key in found if key not in table]
        for key in new:
            table[key] = "i" + secrets.token_hex(8)
        if new:
            save(project, book)
    return [Item(table[key], *fields) for key, fields in found.items()]


def item_data(project: Project, sid: str, item: Item, cache: Cache) -> bytes | None:
    """The bytes of one item as the manifest described it."""
    made = find(load(project), sid)
    if item.kind == "note":
        files = dict(wiki._listing(project.wiki))
        got = cache.note(project, item.ref, files[item.ref], made["hide_sources"]) if item.ref in files else None
        return got[0] if got else None
    if item.kind == "picture":
        return picture_bytes(project, item.ref)
    if item.kind in RAW_ITEM_KINDS:
        from . import peer_raw

        return peer_raw.data(project, sid, made, item.ref)
    got = report_bytes(project, item.ref)
    return got[0] if got else None


def gone(project: Project, sid: str, present: list[str]) -> list[str]:
    """The ids this share listed before and no longer does (tombstones), `present` being what it lists now."""
    with wiki.lock(project):
        book = load(project)
        made = find(book, sid)
        seen, now_ = set(made.get("seen", [])), set(present)
        removed = [i for i in made.get("gone", []) if i not in now_]
        removed = (removed + [i for i in seen - now_ if i not in removed])[-MAX_GONE:]
        if seen != now_ or removed != made.get("gone", []):
            made.update(seen=sorted(now_), gone=removed)
            save(project, book)
    return removed


def preview(project: Project, sid: str) -> dict:
    """§8.1: the items and the exact bytes of one of them."""
    items = sorted(build_items(project, sid, Cache()), key=lambda i: (i.kind != "note", i.path))
    sample = {"title": "", "text": ""}
    first = next((i for i in items if i.kind != "picture"), None)
    if first is not None:
        data = item_data(project, sid, first, Cache()) or b""
        sample = {"title": first.title, "text": data[:SAMPLE_BYTES].decode("utf-8", "replace")}
    return {"items": [{"title": i.title, "kind": i.kind, "size": i.size} for i in items], "sample": sample}


def now(clock: share.Clock | None) -> float:
    return clock.now() if clock is not None else time.time()
