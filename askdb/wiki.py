"""The project's wiki: markdown pages under `<project>/wiki/` (design wiki §4-§6, design v07 §11).

The model never writes a file. Its words arrive here as data, are cleaned and redacted, and askdb
writes the pages itself, under names it builds. A page askdb may rewrite is one marked block that
is byte for byte what askdb wrote last, in a page that is still `draft` (or, with 바로 확정 on, a confirmed
page whose whole body is still what askdb wrote: `wiki_confirm.as_written`); everything else is a
person's. The wiki is not committed (`wiki/.gitignore` = `*`, design v07 D11).

Where design v07 / the reviewer differ from the older design: the scope chosen for a build is kept
in `local/wiki.json`, not in `project.yaml` (that would mark the warehouse stale); the drafts that
wait for a person are kept in `artifacts/wiki/pending.json`; a space in a title becomes `_` in the
file name (the example of wiki §4.1), so that links work in any markdown reader.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import duckdb
import yaml

from . import keywords, md, mindmap, osdep, wiki_limits
from . import statlog
from .config import Project
from .db import LOCKED
from .ingest import Loader, redact

SOURCE = "wiki"  # the implicit source of the pages
RESERVED_MESSAGE = ("이름이 wiki 인 자료가 이미 있습니다. 위키는 이 이름을 쓰므로, 그 자료를 지우고 "
                    "다른 이름으로 다시 추가하세요.")
FOLDERS = {"term": "terms", "rule": "rules", "topic": "topics", "source": "sources"}
KINDS = {folder: kind for kind, folder in FOLDERS.items()}
HEADINGS = {"term": "용어", "rule": "규칙", "topic": "주제", "source": "자료 개요", "note": "노트"}
ACTIONS = ("review", "unreview", "restore", "accept", "keep", "edit", "save", "props", "check")
TOP_RESERVED = {"terms", "rules", "topics", "sources", "assets", "index"}  # top-level names askdb uses
MAX_DEPTH = 3  # folder levels of people's folders below `wiki/`
MAX_ALIASES, MAX_ALIAS, MAX_TAGS, MAX_TAG = 10, 60, 20, 50
MAX_OWNER = 40
# Older excluded files stay out of searches until explicitly restored. No action creates this status.
STATUSES = ("draft", "reviewed", "rejected")
MARK = "<!-- askdb:auto:start"
START = (MARK + " 이 표시 사이는 askdb가 다시 씁니다. 여기를 고치면 그 뒤로 askdb는 이 문서를 "
         "덮어쓰지 않습니다. -->")
END = "<!-- askdb:auto:end -->"
MEMO = "## 메모\n(사람이 쓰는 곳. askdb는 표시 밖을 건드리지 않습니다.)\n"
PAGE_SIZE, MAX_FRONT = 2000, 8192
MAX_PAGES: int | None = None  # optional creation policy; existing pages must always stay discoverable
HEAD_BUDGET = 64 * 1024 * 1024
# No artificial cap on a note (wiki_limits): only the safety ceiling, and a limit the person may set.
# MAX_PAGE / MAX_EDIT stay as names for callers outside the wiki (agent.py compares a proposal with it).
MAX_PAGE = MAX_EDIT = wiki_limits.CEILING
ORDER = ("title", "kind", "status", "aliases", "updated", "owner", "review_days", "checked", "body", "built_from", "auto_sha", "sources",
         "guide", "guide_version", "guide_hash", "outline_item", "form", "guide_check", "guide_flags")  # the last seven: guided pages only
GUIDED = ("guide", "guide_hash", "outline_item", "form", "guide_check", "guide_flags")  # a change in one of these is worth a rewrite
DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"{port}{n}" for port in ("COM", "LPT") for n in range(1, 10))}
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
# Bounded repeats only: nothing here backtracks over a long text.
LINK = re.compile(r"!?\[([^\[\]\n]{0,500})\]\((?:[^()\n]|\([^()\n]{0,500}\)){0,2000}\)")
REFERENCE = re.compile(r"(?m)^[ \t]{0,3}\[[^\]\n]{1,100}\]:[ \t]{0,9}(?:[A-Za-z][\w+.-]{0,30}:|//|<)[^\n]*$")
TAG = re.compile(r"[A-Za-z/!?]")
HOW_TO = ("위키: 자료에서 정리한 용어·규칙·주제. 용어나 기준을 모르면 먼저 SELECT * FROM docs.wiki('검색어') "
          "LIMIT 5. status 가 reviewed 인 문서만 확정 지식이고, draft 는 AI 초안이므로 쓰면 가정으로 밝힌다. "
          "stale 이면 원본이 바뀐 것이다. 숫자 계산식은 agents.metrics 가 우선이다. 근거 원문은 "
          "agents.wiki_sources 로 찾는다. 그림·HTML 속 글자는 '첨부 글자'로 표시되며 틀릴 수 있다.")

_locks: dict[str, threading.RLock] = {}


class WikiError(RuntimeError):
    """Its message is meant for the user as it is."""
    status, code = 400, "bad_request"


class NotFound(WikiError):
    status, code = 404, "not_found"


class Conflict(WikiError):
    status, code = 409, "stale"


def lock(project: Project) -> threading.RLock:
    """One writer of a project's pages at a time: a build, a click and the index step."""
    return _locks.setdefault(str(project.root), threading.RLock())


# --- text from a model ------------------------------------------------------------------------

def clean(text) -> str:
    """A model-written field as it may enter a page: no control characters, images, links, tags,
    comments, rules (`---`), headings or markers, and no secret."""
    text = CONTROL.sub("", str(text or "").replace("\r\n", "\n").replace("\r", "\n"))
    kept, at = [], 0
    while (start := text.find("<!--", at)) >= 0:  # comments first: they may hold "<" and ">"
        end = text.find("-->", start + 4)
        kept.append(text[at:start])
        at = len(text) if end < 0 else end + 3
    pieces = ("".join(kept) + text[at:]).split("<")
    out = [pieces[0]]
    for piece in pieces[1:]:
        _, closed, after = piece.partition(">")
        out.append(after if closed and TAG.match(piece) else "<" + piece)
    text = "".join(out)
    text = LINK.sub(lambda m: m[1], text)
    text = REFERENCE.sub("", text)
    # What a removal may have joined together can no longer open a tag or a link.
    text = re.sub(r"<(?=[A-Za-z/!?])", "‹", text).replace("](", "] (")
    while "askdb:auto" in text:
        text = text.replace("askdb:auto", "")
    lines = [re.sub(r"^[ \t]{0,3}#{1,6}[ \t]*", "", line) for line in text.split("\n")]
    text = "\n".join(line for line in lines if not re.fullmatch(r"[ \t]*-{3,}[ \t]*", line))
    return redact(text.strip(), keep_lines=True)[0]


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def title_key(title: str) -> str:
    return re.sub(r"\s+", "", nfc(str(title)).casefold())


def file_name(title: str) -> str:
    name = re.sub(r"[^\w.()-]+", "_", nfc(str(title))).strip(". _")[:60].rstrip(". _")
    if name.split(".")[0].upper() in DEVICES:
        name = "_" + name[:59]
    return name or "문서"


def sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode("utf-8", "replace") if isinstance(data, str) else data).hexdigest()


def block_sha(block: str) -> str:
    """Of the marked block, so that a CRLF checkout is not taken for an edit."""
    return sha("\n".join(line.rstrip() for line in block.replace("\r\n", "\n").split("\n")).strip("\n"))


# --- paths and files --------------------------------------------------------------------------

def real_folder(folder: Path, parent: Path) -> bool:
    """A directory directly inside `parent`, not a link (or junction) to somewhere else."""
    try:
        return folder.is_dir() and not folder.is_symlink() and folder.resolve().parent == parent.resolve()
    except OSError:
        return False


def real_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def folder_for(project: Project, kind: str) -> Path:
    """`wiki/` or one of its kind folders, made if missing; refused if it is anything else."""
    wanted = [project.wiki] if kind == "index" else [project.wiki, project.wiki / FOLDERS[kind]]
    parent = project.root
    for folder in wanted:
        if not os.path.lexists(folder):
            folder.mkdir()
        if not real_folder(folder, parent):
            raise WikiError(f"위키 폴더를 쓸 수 없습니다 (링크이거나 폴더가 아님): {folder.name}")
        parent = folder
    ignore = project.wiki / ".gitignore"
    if not os.path.lexists(ignore):
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    return parent


PAGE_EXTS = (".md", ".mdx")   # a page is a file with one of these; `.mdx` is never run (docs/design-mdx.md D1)


def page_ext(name: str) -> str | None:
    """".md" or ".mdx" for the name of a page file (not hidden), else None."""
    if name.startswith("."):
        return None
    return next((ext for ext in PAGE_EXTS if name.endswith(ext) and len(name) > len(ext)), None)


def stem(rel: str) -> str:
    """The file name of `rel` without its page extension."""
    last = rel.rsplit("/", 1)[-1]
    ext = page_ext(last)
    return last[:-len(ext)] if ext else last


def page_type(rel: str) -> str:
    return "mdx" if rel.endswith(".mdx") else "md"


def reading_body(page) -> tuple[str, list]:
    """(the Markdown a reader takes from the page, the notes of lowering): the held body of an `.md`,
    the lowered one of an `.mdx` (the server never draws JSX, it lowers it: design D5)."""
    held = held_body(page)
    if page_type(page.rel) != "mdx":
        return held, []
    from . import mdx
    done = mdx.lower(mdx.parse(held))
    return done["markdown"], done["notes"]


def safe_target(project: Project, kind: str, name: str) -> Path:
    """Where a page may be written: the folder comes from the kind, `name` from `file_name`."""
    if name != "index" and (name != file_name(name) or Path(name).name != name):
        raise WikiError("문서 이름이 올바르지 않습니다.")
    target = folder_for(project, kind) / f"{name}.md"
    if os.path.lexists(target) and not real_file(target):
        raise WikiError(f"위키 문서가 일반 파일이 아닙니다: {target.name}")
    return target


def write_file(path: Path, data: str) -> None:
    temporary = path.with_name(f".{secrets.token_hex(8)}.tmp")
    temporary.write_bytes(data.encode("utf-8", "replace"))
    try:
        osdep.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if read_json(path) == data and path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, text)


def pending_path(project: Project) -> Path:
    return project.artifacts / "wiki" / "pending.json"


def load_pending(project: Project) -> dict:
    return {rel: item for rel, item in read_json(pending_path(project)).items() if isinstance(item, dict)}


def reserved(project: Project) -> bool:
    """Whether a source of the project already has the wiki's name."""
    return any(s["name"] == SOURCE for s in project.load()["sources"])


def newer(folder: Path, than: float) -> bool:
    """Whether a page was written after `than`: by a build, by hand or by `git pull`."""
    with contextlib.suppress(OSError):
        for _, path in _listing(folder):
            if path.stat().st_mtime > than:
                return True
    return False


# --- the page format --------------------------------------------------------------------------

def day(value) -> dt.date | None:
    """A front-matter date: `2026-12-14`, written bare or quoted."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        with contextlib.suppress(ValueError):
            return dt.date.fromisoformat(value)
    return None


@dataclass
class Page:
    rel: str  # "terms/x.md" or "index.md"
    path: Path
    raw: bytes
    meta: dict  # {} without valid front matter
    head: str  # the front matter with its `---` lines, as in the file
    before: str  # without markers: the whole body
    open: str  # the marker lines, as in the file
    block: str | None
    close: str
    after: str
    big: bool = False  # not wholly read: over the ceiling, or only the head of it (`partial`)
    mtime: float = 0.0
    partial: bool = False  # the listing read only the head of a long page: `whole` reads the rest
    size: int = 0  # bytes of the file when it was read

    @property
    def folder(self) -> str:
        """"index" for `index.md`, else the directory part of `rel` ("terms", "노트/영업")."""
        return "index" if self.rel == "index.md" else self.rel.rpartition("/")[0]

    @property
    def name(self) -> str:
        return stem(self.rel)

    @property
    def kind(self) -> str:
        given = self.meta.get("kind")
        if self.folder == "index":
            return "index"
        return given if isinstance(given, str) and given in FOLDERS else KINDS.get(self.rel.split("/")[0], "note")

    @property
    def owned(self) -> bool:
        """The marked block is exactly what askdb wrote."""
        return self.block is not None and not self.big and self.meta.get("auto_sha") == block_sha(self.block)

    @property
    def origin(self) -> str:
        return "ai" if self.owned else "human"

    @property
    def status(self) -> str:
        given = self.meta.get("status")
        return given if given in STATUSES else "draft"

    @property
    def title(self) -> str:
        given = self.meta.get("title")
        if not isinstance(given, (str, int)):
            heading = re.search(r"(?m)^#[ \t]+([^\n]{1,200})", self.before + (self.block or ""))
            given = keywords.strip(heading[1]) if heading else "목차" if self.folder == "index" else self.name
        return nfc(" ".join(CONTROL.sub("", str(given)).split()))[:200] or self.name

    @property
    def aliases(self) -> list[str]:
        given = self.meta.get("aliases")
        return [str(a) for a in given if isinstance(a, (str, int))] if isinstance(given, list) else []

    @property
    def tags(self) -> list[str]:
        given = self.meta.get("tags")
        return [str(a) for a in given if isinstance(a, (str, int))] if isinstance(given, list) else []

    @property
    def sources(self) -> list[dict]:
        given = self.meta.get("sources")
        return [{key: str(item.get(key) or "") for key in ("source", "path", "lines", "sha256")}
                for item in given if isinstance(item, dict)] if isinstance(given, list) else []

    @property
    def review_days(self) -> int | None:
        """The page's own review cycle in days, 0 for "never"; None without one (or a bad one)."""
        given = self.meta.get("review_days")
        return given if type(given) is int and (given == 0 or 7 <= given <= 1095) else None

    @property
    def owner(self) -> str:
        given = self.meta.get("owner")
        text = " ".join(CONTROL.sub("", given).split()) if isinstance(given, str) else ""
        return nfc(text) if len(text) <= MAX_OWNER else ""

    @property
    def checked(self) -> str:
        """The day of the last check, ISO; "" for none or one that is no real past date."""
        found = day(self.meta.get("checked"))
        return found.isoformat() if found and found <= dt.date.today() else ""

    @property
    def updated(self) -> str:
        given = self.meta.get("updated")
        return str(given) if isinstance(given, (str, dt.date)) else ""


def split_front(text: str) -> tuple[dict, str, str]:
    """(front matter, its text, the body)."""
    lines = text.split("\n")
    if lines[0].lstrip("﻿").rstrip() != "---":
        return {}, "", text
    size = 0
    for number in range(1, len(lines)):
        if lines[number].rstrip() == "---":
            head = "\n".join(lines[:number + 1]) + ("\n" if number + 1 < len(lines) else "")
            try:
                meta = yaml.safe_load("\n".join(lines[1:number]))
            except Exception:  # YAMLError, a date that is none, nesting
                break
            return (meta, head, text[len(head):]) if isinstance(meta, dict) else ({}, "", text)
        size += len(lines[number].encode("utf-8", "replace")) + 1
        if size > MAX_FRONT:
            break
    return {}, "", text


def split_block(body: str) -> tuple[str, str, str | None, str, str]:
    """(before, start line, block, end line, after); block None without both marker lines."""
    lines = body.split("\n")
    lines = [line + "\n" for line in lines[:-1]] + [lines[-1]]
    start = next((i for i, line in enumerate(lines) if line.startswith(MARK)), None)
    if start is not None:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].rstrip() == END), None)
        if end is not None:
            return ("".join(lines[:start]), lines[start], "".join(lines[start + 1:end]), lines[end],
                    "".join(lines[end + 1:]))
    return body, "", None, "", ""


def parse_page(rel: str, path: Path, raw: bytes, big: bool = False) -> Page:
    meta, head, body = split_front(raw.decode("utf-8", "replace"))
    return Page(rel, path, raw, meta, head, *split_block(body), big=big)


def read_page(rel: str, path: Path, most: int | None = None) -> Page:
    """The page, read whole up to the safety ceiling. `most`: read at most that many bytes (the listing);
    a longer page is then `partial` (and `big`: nothing may be written from what was read)."""
    most = MAX_PAGE if most is None else most
    with path.open("rb") as file:
        info = os.fstat(file.fileno())
        raw = file.read(most + 1)
    cut = len(raw) > most
    if cut:
        raw = raw[:most]
    page = parse_page(rel, path, raw, cut)
    page.mtime, page.size, page.partial = info.st_mtime, info.st_size, cut and most < MAX_PAGE
    return page


def whole(page: Page) -> Page:
    """`page` with all its text: the listing's head of a long page is read again in full."""
    return read_page(page.rel, page.path) if page.partial else page


def _pages_in(folder: Path, prefix: str) -> list[tuple[str, Path]]:
    return [(f"{prefix}{nfc(p.name)}", p) for p in sorted(folder.iterdir())
            if page_ext(p.name) and not (page_ext(p.name) == ".mdx" and prefix[:-1] in FOLDERS.values())
            and real_file(p)]


def _people(folder: Path, prefix: str, level: int):
    """A person's folder: its pages, then its folders (sorted by name), at most MAX_DEPTH deep."""
    try:  # a person's folder may go away or be unreadable: it is skipped
        found = sorted(_pages_in(folder, prefix), key=lambda item: nfc(item[1].name))
        inside = sorted((p for p in folder.iterdir() if not p.name.startswith(".")), key=lambda p: nfc(p.name))
    except OSError:
        return
    yield from found
    if level < MAX_DEPTH:
        for sub in inside:
            if real_folder(sub, folder):
                yield from _people(sub, f"{prefix}{nfc(sub.name)}/", level + 1)


def _walk(root: Path):
    if real_file(root / "index.md"):
        yield "index.md", root / "index.md"
    for folder in FOLDERS.values():
        if real_folder(root / folder, root):
            yield from _pages_in(root / folder, f"{folder}/")
    for top in sorted((p for p in root.iterdir() if not p.name.startswith(".")), key=lambda p: nfc(p.name)):
        name = nfc(top.name).casefold()
        if (name not in TOP_RESERVED and name.split(".")[0].upper() not in DEVICES
                and real_folder(top, root)):
            yield from _people(top, f"{nfc(top.name)}/", 1)


def _listing(root: Path) -> list[tuple[str, Path]]:
    """(rel, path) of `index.md` and every page, in stable order: the four kind folders as ever
    (flat), then people's folders by name. Links of any kind are left out. Nothing is read."""
    if not real_folder(root, root.parent):
        return []
    return list(_walk(root))


def pages(project: Project, full: bool = False) -> list[Page]:
    """`index.md`, the four kind folders and people's folders. Links of any kind are left out.
    Only the first `wiki_limits.LIST_HEAD` bytes of a long page are read (`partial`) unless `full`:
    a listing never holds every body of a large wiki at once."""
    return list(iter_pages(project, full, bounded=True))


def iter_pages(project: Project, full: bool = False, *, bounded: bool = False):
    """Read one page at a time. Materialized lists keep just a prefix after their shared text budget.
    The full front matter still fits. A partial page remains read-only until reloaded by whole()."""
    remaining = HEAD_BUDGET
    for rel, path in _listing(project.wiki):
        with contextlib.suppress(OSError):
            size = wiki_limits.LIST_HEAD
            if bounded:
                size = min(size, max(2 * MAX_FRONT, remaining))
            page = read_page(rel, path, None if full else size)
            remaining -= len(page.raw)
            yield page


def identities(existing: list[Page]) -> dict[tuple, Page]:
    """(kind, name) -> page, by title and by the aliases a person added. Titles go first."""
    found: dict[tuple, Page] = {}
    for page in existing:
        found.setdefault((page.kind, title_key(page.title)), page)
    for page in existing:
        for alias in page.aliases:
            found.setdefault((page.kind, title_key(alias)), page)
    return found


def dump_front(meta: dict) -> str:
    data = {key: meta[key] for key in ORDER if key in meta}
    data.update((key, value) for key, value in meta.items() if key not in data)
    while True:
        inner = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=None, width=4000)
        if len(inner.encode("utf-8", "replace")) < MAX_FRONT - 100 or not data.get("sources"):
            return f"---\n{inner}---\n"
        data["sources"] = data["sources"][:len(data["sources"]) // 2]  # askdb must be able to read it back


def new_page_text(meta: dict, block: str) -> str:
    return f"{dump_front(meta)}{START}\n{block}{END}\n\n{MEMO}"


def rewrite(page: Page, meta: dict, block: str | None = None, body: str | None = None) -> str:
    """The page with new front matter and, if given, a new block (or a whole new body). What is
    outside the markers stays as it is."""
    newline = "\r\n" if b"\r\n" in page.raw else "\n"

    def lines(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\n", newline)

    head = lines(dump_front(meta))
    if body is not None:
        return head + lines(body)
    if block is None:
        return head + page.before + page.open + (page.block or "") + page.close + page.after
    if page.block is None:  # a page written by hand: the draft goes above what the person wrote
        return head + lines(f"{START}\n{block}{END}\n\n") + page.before
    return head + page.before + page.open + lines(block) + page.close + page.after


def untouched_outside(page: Page) -> bool:
    return (not page.before.strip() and not page.aliases
            and page.after.replace("\r\n", "\n").strip() in ("", MEMO.strip()))


def is_stale(page: Page, pending: dict) -> bool:
    item = pending.get(page.rel)
    if not item or page.status == "rejected":
        return False
    return bool(item.get("orphan")) or item.get("key") != page.meta.get("built_from")


# --- pages from notes -------------------------------------------------------------------------

def plan_pages(notes: list[dict], existing: list[Page]) -> list[dict]:
    """Group notes into pages. A note joins an existing page whose title or alias is its name.
    "관련" = up to 8 other pages that share a part with this one."""
    names = identities(existing)
    groups: dict[tuple, dict] = {}
    for note in sorted(notes, key=lambda n: (n["source"], n["path"], n["from"], n["key"])):
        key = (note["kind"], title_key(note["name"]))
        page = names.get(key)
        title = page.title if page else note["name"]
        spec = groups.setdefault((note["kind"], title_key(title)),
                                 {"kind": note["kind"], "title": title, "notes": [], "related": []})
        spec["notes"].append(note)
    sharing: dict = {}
    for key, spec in groups.items():
        for note in spec["notes"]:
            sharing.setdefault(note["part"], set()).add(key)
    for key, spec in groups.items():
        near = set().union(*(sharing[note["part"]] for note in spec["notes"])) - {key}
        spec["related"] = sorted(near, key=lambda k: (groups[k]["title"], k))[:8]
    return [groups[key] for key in sorted(groups, key=lambda k: (k[0], groups[k]["title"]))]


def label(title: str) -> str:
    return title.replace("[", "(").replace("]", ")")


def target_of(origin_rel: str, rel: str) -> str:
    return "../" * origin_rel.count("/") + rel


def write_pages(project: Project, specs: list[dict], complete: bool, unread: set,
                today: str | None = None, guide: str | None = None, finalize=None) -> dict:
    """Apply the table of wiki §4.3. A spec is {kind, title, key, body, sources, tentative,
    block(link) -> str}; `link((kind, title_key))` gives a markdown link or None. `complete`: every
    part in scope was read, so a page no note leads to really lost its source. `unread` holds
    (source, path) of documents with parts not read: their pages are not rewritten.
    A guided spec also holds `meta` (the guide keys of its front matter); `guide` is the id of the guide this build
    follows: only pages written under it (or, without a guide, pages with none) may be taken for orphans.
    `finalize(meta)` is the last word on the front matter of a page written now."""
    today = today or dt.date.today().isoformat()
    final = finalize or (lambda meta: meta)
    from . import wiki_confirm   # it builds on this module
    auto = wiki_confirm.auto_on()
    counts = {"new": 0, "updated": 0, "unchanged": 0, "waiting": 0, "removed": 0}
    with lock(project):
        existing = pages(project)
        known, pending = identities(existing), load_pending(project)
        taken = {folder: {stem(p.rel).casefold() for p in existing if p.folder == folder}
                 for folder in FOLDERS.values()}
        total, matched, planned = len(existing), set(), []
        for spec in specs:
            identity = (spec["kind"], title_key(spec["title"]))
            page = known.get(identity)
            if page is not None and page.rel in matched or any(identity == other for other, *_ in planned):
                continue
            if page is None:
                if MAX_PAGES is not None and total >= MAX_PAGES:
                    counts["over_max"] = counts.get("over_max", 0) + 1  # told, only when it happens
                    continue
                folder, base = FOLDERS[spec["kind"]], file_name(spec["title"])
                name, number = base, 2
                while name.casefold() in taken[folder] or any(
                        os.path.lexists(project.wiki / folder / f"{name}{ext}") for ext in PAGE_EXTS):
                    name, number = f"{base}-{number}", number + 1
                taken[folder].add(name.casefold())
                total += 1
                rel = f"{folder}/{name}.md"
            else:
                rel = page.rel
            matched.add(rel)
            planned.append((identity, spec, page, rel))
        links = {identity: (spec["title"], rel) for identity, spec, page, rel in planned
                 if page is None or page.status != "rejected"}
        for page in existing:
            if page.kind != "index" and page.status != "rejected":
                links.setdefault((page.kind, title_key(page.title)), (page.title, page.rel))

        for identity, spec, page, rel in planned:
            def link(wanted, origin=rel):
                found = links.get(wanted)
                return f"[{label(found[0])}]({target_of(origin, found[1])})" if found else None

            if page is not None and page.partial:
                page = whole(page)
            block = spec["block"](link)
            # A new page is confirmed at once when the person chose so (wiki_confirm); a page that exists keeps its status.
            meta = {"title": spec["title"], "kind": spec["kind"], "status": "reviewed" if auto else "draft",
                    "aliases": [], "updated": today, "body": spec["body"], "built_from": spec["key"],
                    "auto_sha": block_sha(block), "sources": spec["sources"]}
            extra = spec.get("meta") or {}
            meta.update(extra)
            if page is None:
                meta = final(meta)
                safe_target(project, spec["kind"], stem(rel))
                write_file(project.wiki / rel, wiki_confirm.stamped(new_page_text(meta, block)))
                statlog.emit(project, "wiki.new", name=rel, a="auto")
                counts["new"] += 1
                continue
            if page.status == "rejected":
                continue
            held = {(item["source"], item["path"]) for item in page.sources}
            if spec["tentative"] or (page.kind != "source" and held & unread):  # not read far enough
                counts["unchanged"] += 1
            elif page.owned and (page.status == "draft" or auto and wiki_confirm.as_written(page)):
                pending.pop(rel, None)
                if block_sha(block) == block_sha(page.block) and not (
                        extra and any(page.meta.get(key) != extra.get(key) for key in GUIDED)):
                    counts["unchanged"] += 1
                    continue
                meta.pop("aliases")
                meta["status"] = page.status
                merged = {**page.meta, **meta}
                if extra and "outline_item" not in extra:  # no longer a page of the outline
                    merged.pop("outline_item", None)
                write_file(page.path, wiki_confirm.stamped(rewrite(page, final(merged), block), page))
                statlog.emit(project, "wiki.save", name=rel, a="auto")
                counts["updated"] += 1
            elif (not page.big and page.meta.get("built_from") != spec["key"]
                  and (page.block is None or block_sha(block) != block_sha(page.block))):  # something to offer
                pending[rel] = {"key": spec["key"], "block": block, "sources": spec["sources"],
                                "body": spec["body"]}
                if extra:  # what `accept` puts into the front matter, and why the page waits
                    pending[rel]["meta"] = extra
                    if page.meta.get("guide_hash") != extra.get("guide_hash"):
                        pending[rel]["reason"] = "guide"
                counts["waiting"] += 1
            else:
                pending.pop(rel, None)
                counts["unchanged"] += 1

        for page in existing:
            if page.rel in matched or page.kind == "index" or not page.meta.get("built_from"):
                continue
            if page.kind != "source" and (page.meta.get("guide") or None) != guide:  # another guide's page
                continue
            if page.status == "rejected" or not complete or {(s["source"], s["path"])
                                                           for s in page.sources} & unread:
                continue
            if page.owned and page.status == "draft" and untouched_outside(page):
                page.path.unlink(missing_ok=True)
                pending.pop(page.rel, None)
                counts["removed"] += 1
            else:
                pending[page.rel] = {"orphan": True}
        present = {p.rel for p in pages(project)}
        write_json(pending_path(project), {rel: item for rel, item in pending.items() if rel in present})
    return counts


STATUS_WORDS = {"reviewed": "확정", "draft": "AI 초안"}


def write_index(project: Project, *, existing_only: bool = False) -> bool:
    """`index.md`: every page by kind with its status. Returns whether a file changed."""
    with lock(project):
        existing, pending = pages(project), load_pending(project)
        index = next((p for p in existing if p.rel == "index.md"), None)
        shown = [p for p in existing if p.kind != "index" and p.status != "rejected"]
        if index is None and (existing_only or not shown):
            return False
        lines = ["# 목차"]
        for kind, heading in HEADINGS.items():
            group = sorted((p for p in shown if p.kind == kind), key=lambda p: (p.title, p.rel))
            if group:
                lines += ["", f"## {heading}"]
            for page in group:
                word = (("가이드 바뀜" if pending[page.rel].get("reason") == "guide" else "원본 바뀜")
                        if is_stale(page, pending) else
                        "작성 중" if page.kind == "note" and page.status == "draft" else
                        "직접 쓴 문서" if page.status == "draft" and page.origin == "human" else
                        STATUS_WORDS[page.status])
                lines.append(f"- [{label(page.title)}]({page.rel}) · {word}")
        block = "\n".join(lines) + "\n"
        meta = {"title": "목차", "kind": "index", "status": "draft", "updated": dt.date.today().isoformat(),
                "auto_sha": block_sha(block)}
        if index is None:
            write_file(safe_target(project, "index", "index"), new_page_text(meta, block))
        elif index.owned and index.status == "draft" and block_sha(index.block) != block_sha(block):
            write_file(safe_target(project, "index", "index"), rewrite(index, {**index.meta, **meta}, block))
        else:
            return False
        return True


# --- the warehouse ----------------------------------------------------------------------------

def listed(project: Project):
    """The pages that go into the warehouse, one at a time: a long page is read whole only for its turn."""
    for page in iter_pages(project):
        if page.status != "rejected":
            page = whole(page)
            if not page.big:
                yield page


def schema(con) -> None:
    """The wiki's tables and `docs.wiki`, for a warehouse built before there were any."""
    from .model import sql_file  # model imports this module

    if con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'agents' "
                   "AND table_name = 'wiki_pages'").fetchone()[0]:
        return
    for name in ("agents_schema.sql", "search.sql"):
        for statement in duckdb.extract_statements(sql_file(name)):
            if re.search(r"CREATE (TABLE agents\.wiki_|MACRO docs\.wiki)", statement.query):
                con.execute(statement.query)


def load(con, project: Project, first_chunk_id: int, held: dict | None = None) -> int:
    """Put the pages into `docs.files` / `docs.chunks` (numbered after `first_chunk_id`) and the
    `agents.wiki_*` tables. The caller indexes the chunks. Returns the number of pages.
    `held`: {path: sha256} of the pages the warehouse already has; one with the same hash keeps its
    chunks, and those of changed and vanished pages are removed."""
    schema(con)
    held = dict(held or {})

    def drop(rel: str) -> None:
        con.execute("DELETE FROM docs.terms WHERE chunk_id IN (SELECT chunk_id FROM docs.chunks "
                    "WHERE source = 'wiki' AND path = ?)", [rel])
        for table in ("docs.chunks", "docs.files"):
            con.execute(f"DELETE FROM {table} WHERE source = 'wiki' AND path = ?", [rel])

    if reserved(project):
        for rel in held:
            drop(rel)
        return 0
    with lock(project):
        found, pending, count = listed(project), load_pending(project), 0
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            loader = Loader(con, Path(tmp))
            loader.chunk_id = first_chunk_id
            for page in found:
                count += 1
                after = "" if page.after.replace("\r\n", "\n").strip() == MEMO.strip() else page.after
                text = page.before + (page.block or "") + after
                if page_type(page.rel) == "mdx":   # the words of the page, not its tags (design Q1)
                    from . import mdx
                    text = mdx.to_md(text)["markdown"]
                raw, attached = indexed(project, page)
                before = held.pop(page.rel, None)
                if before != sha(raw):
                    if before is not None:
                        drop(page.rel)
                    # the words alone: a keyword marker {{k:…}} is never searched or embedded
                    loader.store_document(SOURCE, page.rel, ".md", raw, mindmap.unindexed(md.unmarked(text)) + attached)
                con.execute("INSERT INTO agents.wiki_pages VALUES (?,?,?,?,?,?,?)", [
                    page.rel, redact(page.title)[0], page.kind,
                    "reviewed" if page.status == "reviewed" else "draft", page.origin,
                    is_stale(page, pending), page.updated])
                for item in page.sources:
                    con.execute("INSERT INTO agents.wiki_sources VALUES (?,?,?,?)",
                                [page.rel, *(redact(item[key])[0] for key in ("source", "path", "lines"))])
        for rel in held:
            drop(rel)
    return count


def indexed(project: Project, page: Page) -> tuple[bytes, str]:
    """(what `docs.files` hashes, the words of the page's attachments): the two sides that must
    agree, `load` and `in_step`. Without attached words the bytes are the file's own."""
    from . import wiki_text   # it builds on this module
    # most pages show no file: they are not scanned
    attached = wiki_text.attached(project, page) if b"assets/" in page.raw else ""
    return (page.raw + b"\0" + sha(attached).encode() if attached else page.raw), attached


def outdated(project: Project) -> bool:
    """A sync is due anyway: swapping the warehouse would hide that."""
    built = project.warehouse.stat().st_mtime
    return any(p.exists() and p.stat().st_mtime > built for p in (project.config_path, project.overrides))


def in_step(project: Project) -> bool:
    """Whether the warehouse already holds exactly these pages."""
    if newer(project.wiki, project.warehouse.stat().st_mtime):
        return False
    pending = load_pending(project)
    wanted = {(p.rel, sha(indexed(project, p)[0]), is_stale(p, pending), "reviewed" if p.status == "reviewed" else "draft")
              for p in listed(project)}
    try:
        con = duckdb.connect(str(project.warehouse), read_only=True, config=LOCKED)
        try:
            held = set(con.execute(
                "SELECT p.path, f.sha256, p.stale, p.status FROM agents.wiki_pages p JOIN docs.files f "
                "ON f.source = 'wiki' AND f.path = p.path").fetchall())
        finally:
            con.close()
    except duckdb.Error:  # no tables yet, or a query holds the file with other settings
        return False
    return held == wanted


def change(con, project: Project) -> None:
    from .model import index_chunks

    schema(con)
    held = dict(con.execute("SELECT path, sha256 FROM docs.files WHERE source = 'wiki'").fetchall())
    con.execute("DELETE FROM agents.wiki_pages")
    con.execute("DELETE FROM agents.wiki_sources")
    last = con.execute("SELECT coalesce(max(chunk_id), 0) FROM docs.chunks").fetchone()[0]
    count = load(con, project, last, held)
    index_chunks(con, last)
    con.execute("DELETE FROM agents.root WHERE section = 'how_to' AND content = ?", [HOW_TO])
    if count:  # after the other "how_to" rows, where a full build puts it
        ord = con.execute("SELECT coalesce(max(ord), -1) + 1 FROM agents.root WHERE section = 'how_to'"
                          ).fetchone()[0]
        con.execute("UPDATE agents.root SET ord = ord + 1 WHERE ord >= ?", [ord])
        con.execute("INSERT INTO agents.root VALUES (?, 'how_to', ?)", [ord, HOW_TO])


def index(project: Project) -> bool:
    """Bring the warehouse up to date with the pages, if nothing else is due. Returns whether the
    warehouse was replaced. `model.Busy` while a sync runs."""
    from . import model

    with lock(project):
        if reserved(project) or not project.warehouse.is_file() or outdated(project) or in_step(project):
            return False
        model.patch(project, lambda con: change(con, project))
        return True


def stamp(project: Project) -> tuple:
    """What tells that a page, or the list of pages, was touched since it was last looked at. Stats
    only; `ctime` moves even when a tool puts the old modification time back."""
    found = []
    for rel, path in [*_listing(project.wiki), ("", pending_path(project))]:
        with contextlib.suppress(OSError):
            info = path.stat()
            found.append((rel, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(found)


def catch_up(project: Project, seen: dict) -> bool:
    """Bring in pages changed outside the app (Notepad, `git pull`): only the changed ones are
    indexed again. `seen` remembers, per caller, the stamp that is already in the warehouse.
    Returns whether the warehouse was replaced. `model.Busy` while a sync runs."""
    now = stamp(project)
    if seen.get(project.root) == now:
        return False
    if not project.warehouse.is_file() or outdated(project):  # a sync is due and reads the pages
        return False
    done = index(project)
    seen[project.root] = now
    return done


def catch_up_quietly(project: Project, seen: dict) -> None:
    """`catch_up` before a question: a warehouse that cannot be changed now stays as it is."""
    try:
        catch_up(project, seen)
    except Exception as exc:  # Busy, or a page that cannot be read
        print(f"위키의 바뀐 페이지를 아직 반영하지 못했습니다: {exc}", file=sys.stderr)


# --- what a person does with a page -----------------------------------------------------------

def find(project: Project, folder: str, name: str | None = None) -> Page:
    """With `name` (the command line): `folder` is a kind folder and `name` a page in it. Without:
    `folder` is the whole `rel` ("노트/영업/x", with or without ".md"). Compared with the listing,
    never joined into a path."""
    if name is None:
        rel = nfc(folder)
        rel = "index.md" if rel in ("index.md", "index/index.md") else rel
    else:
        name = nfc(name)  # the screen sends the file name, the CLI may not
        rel = "index.md" if (folder, name) == ("index", "index") else f"{folder}/{name}"
    wanted = [rel] if page_ext(rel.rsplit("/", 1)[-1]) else [rel + ext for ext in PAGE_EXTS]
    wanted = ["index.md" if want == "index/index.md" else want for want in wanted]
    for want in wanted:   # an address without an extension means `.md`, then `.mdx`
        for found, path in _listing(project.wiki):
            if found == want:
                with contextlib.suppress(OSError):
                    return read_page(want, path)
    raise NotFound("문서를 찾을 수 없습니다.")


HTML_EMBED = re.compile(rb"\]\((?:\.\./){0,4}assets/[0-9a-f]{20}\.html\)")   # a note that shows an HTML document


def summary(page: Page, pending: dict, cycle: int = 0) -> dict:
    """`cycle`: the project's default review cycle in days (design wiki more §4)."""
    from . import wiki_due
    due = wiki_due.due(page, cycle)
    return {"owner": redact(page.owner)[0], "review_days": page.review_days, "checked": page.checked,
            "due": due.isoformat() if due else None,
            "path": page.rel, "type": page_type(page.rel), "title": page.title, "kind": page.kind, "status": page.status,
            "origin": page.origin, "stale": is_stale(page, pending),
            "body": page.meta.get("body") if page.meta.get("body") in ("composed", "listed") else None,
            "updated": page.updated, "sources": len(page.sources),
            "folder": "" if page.rel == "index.md" else page.folder, "aliases": page.aliases,
            "tags": page.tags, "built": bool(page.meta.get("built_from")), "changed": float(page.mtime),
            # written by a model (wiki_confirm.is_ai_draft): what 초안 모두 확정 counts
            "ai": page.owned or page.meta.get("origin") == "ai" or bool(page.meta.get("ai_created")),
            "html": bool(HTML_EMBED.search(page.raw)), "mindmap": mindmap.has_map(page.raw),
            "bytes": page.size or len(page.raw)}


def detail(project: Project, folder: str, name: str | None = None) -> dict:
    page, pending = find(project, folder, name), load_pending(project)
    stale = is_stale(page, pending)
    from . import wiki_due
    return {**summary(page, pending, wiki_due.options(project)["review_days"]), "sha": sha(page.raw),
            "text": redact(page.raw.decode("utf-8", "replace"), keep_lines=True)[0],
            "sources": [{key: item[key] for key in ("source", "path", "lines")} for item in page.sources],
            "proposed": pending[page.rel].get("block") if stale else None,
            # 위키에 보내기 (wiki_send): the conversation the note was made from, for the head's way back
            "from_chat": page.meta["from_chat"] if isinstance(page.meta.get("from_chat"), str)
            and re.fullmatch(r"c[0-9a-f]{10}", page.meta["from_chat"]) else None}


def word_list(values, most: int, size: int, tags: bool = False) -> list[str]:
    """Aliases or tags from a person: control characters out, white space collapsed, empties and
    repeats (case folded) dropped. A tag loses a leading `#` and has letters, digits, `_`, `/`, `-`."""
    what = "tags" if tags else "aliases"
    if not isinstance(values, list) or len(values) > 10 * most or not all(isinstance(v, str) for v in values):
        raise WikiError(f"{what}: 문자열 목록이어야 합니다.")
    out, seen = [], set()
    for value in values:
        word = " ".join(CONTROL.sub("", value[:1000]).split())
        word = word.lstrip("#") if tags else word
        if not word or word.casefold() in seen:
            continue
        if len(word) > size or (tags and not re.fullmatch(r"(?:\w|[/-])+", word)):
            raise WikiError(f"{what}: 항목은 1~{size}자이고 " + ("글자, 숫자, _, /, - 만 쓸 수 있습니다."
                                                           if tags else "비어 있으면 안 됩니다."))
        seen.add(word.casefold())
        out.append(word)
    if len(out) > most:
        raise WikiError(f"{what}: {most}개까지 쓸 수 있습니다.")
    return out


def review_props(meta: dict, given: dict) -> None:
    """`owner`, `review_days`, `checked` as a person gave them; an empty value removes the key."""
    if "owner" in given:
        owner = given["owner"]
        if owner is not None and not isinstance(owner, str):
            raise WikiError("owner: 문자열이어야 합니다.")
        owner = nfc(" ".join(CONTROL.sub("", owner or "").split()))
        if len(owner) > MAX_OWNER:
            raise WikiError(f"담당자는 {MAX_OWNER}자까지입니다.")
        meta["owner"] = owner
    if "review_days" in given:
        days = given["review_days"]
        if days is not None and not (type(days) is int and (days == 0 or 7 <= days <= 1095)):
            raise WikiError("점검 주기는 0(없음) 또는 7~1095일이어야 합니다.")
        meta["review_days"] = days
    if "checked" in given:
        found = day(given["checked"]) if given["checked"] else None
        if given["checked"] and (found is None or found > dt.date.today()):
            raise WikiError("점검한 날은 오늘이거나 지난 날짜(YYYY-MM-DD)여야 합니다.")
        meta["checked"] = found.isoformat() if found else None
    for key in ("owner", "review_days", "checked"):
        if meta.get(key) in ("", None):
            meta.pop(key, None)


class TooLarge(WikiError):
    status, code = 413, "too_large"


def check_size(text: str, what: str = "노트") -> None:
    """Refuses a text over the person's limit or the safety ceiling, with a message that says so."""
    why = wiki_limits.too_large(text, what)
    if why:
        raise TooLarge(why)


def saved_body(text) -> str:
    """The body a `save` writes, or why it cannot be written. No cap but `check_size`."""
    if not isinstance(text, str):
        raise WikiError("text: 문자열이어야 합니다.")
    check_size(text)
    cleaned = CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    if not cleaned.strip():
        raise WikiError("text: 빈 문서는 저장할 수 없습니다.")
    if split_front(cleaned)[0]:
        raise WikiError("본문 맨 앞에 문서 정보(---) 블록을 넣을 수 없습니다.")
    return cleaned.rstrip("\n") + "\n"


def held_body(page: Page) -> str:
    """The page's body as `saved_body` writes one."""
    held = page.before + page.open + (page.block or "") + page.close + page.after
    held = held[1:] if held.startswith("\ufeff") else held  # the editor is never given the mark of a UTF-8 file
    return CONTROL.sub("", held.replace("\r\n", "\n").replace("\r", "\n")).rstrip("\n") + "\n"


MASK = "[REDACTED]"  # what `redact` puts where a secret was
SEEN_PAGES, SEEN_BODIES = 100, 4
# Bodies with a secret that a save has replaced, per page file, the newest last: undoing a deleted
# line after its save brings back only the mask, and this is where its secret is found again.
_seen: dict[str, list[str]] = {}
_seen_lock = threading.Lock()


def masked_lines(text: str) -> tuple[list[str], list[str]]:
    """The lines of `text`, and the same lines as the editor is shown them."""
    old, shown = text.split("\n"), redact(text, keep_lines=True)[0].split("\n")
    if len(shown) != len(old):  # a masked block spans lines differently: the lines one by one
        shown = [redact(line)[0] for line in old]
    return old, shown


def secrets_of(masked: str, line: str) -> list[str] | None:
    """What each mask of `masked` stands for in `line`, in order; None if it cannot be told."""
    parts = masked.split(MASK)
    if not 2 <= len(parts) <= 9 or len(line) > 10_000:
        return None
    found = re.fullmatch("(.*?)".join(map(re.escape, parts)), line, re.S)
    return list(found.groups()) if found else None


def filled(line: str, masked: str, old: str) -> str | None:
    """`line` (typed from `masked`) with the secrets of `old` in place of its masks."""
    values = secrets_of(masked, old)
    pieces = line.split(MASK)
    if values is None or len(pieces) - 1 != len(values):
        return None
    return "".join(piece + value for piece, value in zip(pieces, values)) + pieces[-1]


def remember(page: Page, held: str) -> None:
    with _seen_lock:
        bodies = [b for b in _seen.pop(str(page.path), []) if b != held][-(SEEN_BODIES - 1):] + [held]
        _seen[str(page.path)] = bodies
        while len(_seen) > SEEN_PAGES:
            _seen.pop(next(iter(_seen)))


def aligned(new: list[str], left: list[int], old: list[str], shown: list[str]) -> list[int]:
    """Lines still masked that stand where `shown` has them, among the same neighbours, take the
    lines of `old` (an undo, a restored version). Returns the lines still masked."""
    wanted = set(left)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, shown, new, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(j2 - j1):
                if j1 + k in wanted and shown[i1 + k] != old[i1 + k]:
                    new[j1 + k] = old[i1 + k]
                    wanted.discard(j1 + k)
    return [j for j in left if j in wanted]


def exact(new: list[str], left: list[int], pairs: list[tuple[str, str]]) -> list[int]:
    """A line shown exactly as a masked line takes that line (each once while there are others).
    Returns the lines still masked."""
    used: set[int] = set()
    rest = []
    for j in left:
        same = [k for k, (m, _) in enumerate(pairs) if m == new[j]]
        if same:
            k = next((k for k in same if k not in used), same[0])
            used.add(k)
            new[j] = pairs[k][1]
        else:
            rest.append(j)
    return rest


def unmasked(page: Page, body: str, project: Project | None = None, version: str | None = None) -> str:
    """The editor was given the page with secrets masked (`detail`). A line that comes back as it was
    shown is written as the file has it, so that a save never puts the mask over the secret: a line
    left as it was, moved, brought back by an undo or an earlier version, edited around its mask, or
    copied. A line whose secret cannot be told is written as typed."""
    held = held_body(page)
    old, shown = masked_lines(held)
    pairs = [(m, o) for o, m in zip(old, shown) if o != m]
    if pairs:  # before the lines with it may be deleted by this save
        remember(page, held)
    typed = body.split("\n")
    new = list(typed)
    left = [j for j, line in enumerate(new) if MASK in line]
    if not left:
        return body
    taken, near, done = set(), {}, set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, shown, new, autojunk=False).get_opcodes():
        if tag == "equal":  # as it was
            new[j1:j2] = old[i1:i2]
            taken.update(range(i1, i2))
            done.update(range(j1, j2))
        elif tag == "replace" and i2 - i1 == j2 - j1:  # a typed line -> the line it replaced
            near.update({j1 + k: i1 + k for k in range(j2 - j1)})
    left = [j for j in left if j not in done]  # a mask of askdb's own words, kept as it was, is no secret
    # moved: a secret line of the page that no line kept as it was
    left = exact(new, left, [(shown[i], old[i]) for i in range(len(old)) if i not in taken and shown[i] != old[i]])
    if left and project is not None:  # an undo, or an earlier version
        for text in earlier(project, page, version):
            if not left:
                break
            if text != held:
                left = aligned(new, left, *masked_lines(text))
    for j in list(left):  # edited around its mask
        i = near.get(j)
        if i is not None and shown[i] != old[i] and (put := filled(new[j], shown[i], old[i])) is not None:
            new[j] = put
            left.remove(j)
    left = exact(new, left, pairs)  # a copy of a line that is still there
    for j in left:  # edited around its mask, moved too: the first line that began the same
        head = new[j].split(MASK, 1)[0]
        for m, o in pairs:
            if m.split(MASK, 1)[0] == head and (put := filled(new[j], m, o)) is not None:
                new[j] = put
                break
    return "\n".join(new)


def earlier(project: Project, page: Page, version: str | None):
    """Earlier bodies of the page: the version being restored, those this process saw replaced
    (newest first), those of the page's history (newest first). Read only when needed."""
    from . import wiki_history  # it imports this module

    if version:
        with contextlib.suppress(WikiError, OSError):
            yield wiki_history.raw_body(project, page.rel, version)
    with _seen_lock:
        seen = list(reversed(_seen.get(str(page.path), [])))
    yield from seen
    with contextlib.suppress(OSError):
        yield from wiki_history.raw_bodies(project, page.rel)


def same_body(page: Page, body: str) -> bool:
    """Whether the page already holds this body (line ends and trailing breaks aside)."""
    return held_body(page) == body


def save_page(project: Project, folder: str, given: str | None, text, *, name: str | None = None,
              ai: bool = False, force: bool = False, restore: bool = False, first: bool = False,
              version: str | None = None, request: bool = False) -> dict:
    """The body of a page, as typed (design wiki autosave §6.1). Returns {"sha", "listed", "changed"}:
    `changed` is False when the page already holds the body (nothing is written), `listed` when
    something `index.md` or the list shows has changed. The block stays askdb's only while it is byte
    for byte what askdb wrote (`Page.owned`): `auto_sha` is kept, so that an undone keystroke gives the
    page back. `ai`, `force`, `restore`, `first` say why the text before it is kept as a version."""
    from . import wiki_assets, wiki_history  # they import this module

    with lock(project):
        page = find(project, folder, name)
        if page.kind == "index":
            raise WikiError("목차는 askdb가 만듭니다.")
        if given is None:
            raise WikiError("sha: 문서의 sha 가 필요합니다.")
        if given != sha(page.raw):
            raise Conflict("그 사이 문서가 바뀌었습니다. 다시 불러오세요.")
        if page.big:
            raise WikiError("문서가 너무 커서 여기서는 바꿀 수 없습니다. 편집기에서 고치세요.")
        body = unmasked(page, saved_body(text), project, version if restore else None)
        demote = ai and page.status == "reviewed"  # a model's words are not what a person approved
        if same_body(page, body) and not demote:
            return {"sha": sha(page.raw), "listed": False, "changed": False}
        meta = dict(page.meta) or {"title": page.title, "kind": page.kind}
        if not page.meta and page.kind == "note":
            meta.pop("kind")
        meta["updated"] = dt.date.today().isoformat()
        if demote:
            meta["status"] = "draft"
        written = rewrite(page, meta, None, body)
        why = ("request" if request else "ai" if ai else "overwrite" if force else "restore" if restore
               else "session" if first and page.status == "reviewed" else "edit")
        try:
            wiki_history.keep(project, page, why)
        except OSError:
            if why != "edit":  # the text about to be replaced must exist somewhere else first
                raise
        write_file(page.path, written)
        with contextlib.suppress(OSError):
            wiki_assets.page_saved(project, page.rel, page.raw, written.encode("utf-8", "replace"))
        statlog.emit(project, "wiki.save", name=page.rel, a="job" if ai else "me", w=why)
        after = parse_page(page.rel, page.path, written.encode("utf-8", "replace"))
        listed = (not page.meta or (page.title, page.kind, page.status, page.origin)
                  != (after.title, after.kind, after.status, after.origin))
        if listed:
            write_index(project)
        return {"sha": sha(written), "listed": listed, "changed": True}


def act(project: Project, folder: str, name: str | None, action: str, given: str | None,
        text: str | None = None, aliases=None, tags=None, review: dict | None = None) -> str:
    """One action of a person on one page (`folder`/`name` as for `find`). `given` is the sha of
    the page the person saw; None (the command line) does not check. Returns the sha of the page."""
    if action not in ACTIONS:
        raise WikiError(f"action 은 {', '.join(ACTIONS)} 중 하나입니다.")
    if action == "save":
        return save_page(project, folder, given, text, name=name)["sha"]
    with lock(project):
        page, pending = find(project, folder, name), load_pending(project)
        if page.kind == "index":
            raise WikiError("목차는 askdb가 만듭니다.")
        if action == "props" and given is None:
            raise WikiError("sha: 문서의 sha 가 필요합니다.")
        if given is not None and given != sha(page.raw):
            raise Conflict("그 사이 문서가 바뀌었습니다. 다시 불러오세요.")
        if page.big:
            raise WikiError("문서가 너무 커서 여기서는 바꿀 수 없습니다. 편집기에서 고치세요.")
        meta = dict(page.meta) or {"title": page.title, "kind": page.kind}
        if not page.meta and page.kind == "note":
            meta.pop("kind")  # a note has no kind of its own in its front matter
        block = body = None
        item = pending.get(page.rel) or {}
        if action in ("accept", "keep"):
            if not item.get("key"):
                raise Conflict("새 초안이 없습니다. 다시 불러오세요.")
            meta["built_from"] = item["key"]
            if action == "accept":
                block = str(item.get("block") or "")
                meta.update(status="draft", auto_sha=block_sha(block), updated=dt.date.today().isoformat(),
                            body=item.get("body"), sources=item.get("sources") or [])
                meta.update(item.get("meta") or {})  # a guided draft brings its guide keys
        elif action == "edit":
            if not isinstance(text, str) or not text.strip():
                raise WikiError("text: 빈 문서는 저장할 수 없습니다.")
            check_size(text)
            body = CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).rstrip("\n") + "\n"
            meta.pop("auto_sha", None)  # from now on a person's page
        elif action == "props":
            if aliases is not None:
                meta["aliases"] = word_list(aliases, MAX_ALIASES, MAX_ALIAS)
            if tags is not None:
                if listed_tags := word_list(tags, MAX_TAGS, MAX_TAG, tags=True):
                    meta["tags"] = listed_tags
                else:
                    meta.pop("tags", None)
            review_props(meta, review or {})
        elif action == "check":
            meta["checked"] = dt.date.today().isoformat()
        else:
            meta["status"] = "reviewed" if action == "review" else "draft"
        written = rewrite(page, meta, block, body)
        write_file(page.path, written)
        if action in ("accept", "keep"):
            pending.pop(page.rel, None)
            write_json(pending_path(project), pending)
        write_index(project)
        kind = "wiki.check" if action == "check" else "wiki.save" if action in ("props", "edit") else "wiki.status"
        statlog.emit(project, kind, name=page.rel, w=action)
        return sha(written)
