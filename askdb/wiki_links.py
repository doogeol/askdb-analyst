"""Links of the wiki: scan, name map, resolve, rewrite on rename/move, backlinks, search
(design wiki-editor §4.5, §5, §6.7). The functions up to `apply_retarget` are pure; the rest read the
project's pages under `wiki.lock`.

Offsets: `start`/`end` of every entry are positions in the text that was given to `scan` (front
matter included); `line` counts the lines of the body only (what the editor shows), from 1.
Every regex is bounded (no nested unbounded repeat) and the text is capped before it is scanned.
"""
from __future__ import annotations

import posixpath
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from . import osdep, wiki, wiki_limits
from .ingest import redact

MAX_TEXT = wiki_limits.CEILING  # characters scanned in one text: all of a note (no cap but the ceiling)
MAX_CACHE_TEXT = 64 * 1024 * 1024  # characters of folded text kept in the cache, all pages together
EXCERPT = 160
MAX_BACKLINK_PAGES, MAX_BACKLINK_EXCERPTS, MAX_RESULTS = 50, 3, 50

# Same opening and closing rules as `static/markdown.js` (FENCE / FENCE_END), on a line without "\r".
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*([\w+#.-]*)", re.ASCII)
FENCE_END = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
HEADING = re.compile(r"^ {0,3}(#{1,6})(?=[ \t]|$)")
TICKS = re.compile(r"`+")
# [[target]] [[target|label]] [[target#heading]] [[#heading]]; in a table row the bar is `\|`.
WIKILINK = re.compile(r"\[\[([^\[\]|\\#\r\n\x00]{0,200})(?:#([^\[\]|\\\r\n\x00]{0,200}))?"
                      r"(?:\\?\|([^\[\]\r\n\x00]{0,200}))?\]\]")
MDLINK = re.compile(r"(!?)\[([^\[\]\r\n\x00]{0,500})\]\(((?:[^()\s\x00]|\([^()\s\x00]{0,100}\)){1,500})"
                    r"(?:[ \t]+\"[^\"\r\n]{0,200}\")?\)")
TAG = re.compile(r"(?<!\S)#([^\W\d_][\w/-]{0,49})(?![\w/-])")
SCHEME = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]{0,30}:|//)")
WIDTH = re.compile(r"^(.*)\|(\d{1,5})$", re.S)
AUTO_SHA = re.compile(r"(?<![\w-])(auto_sha:[ \t]*)(['\"]?)[0-9a-fA-F]{64}\2(?![0-9A-Za-z])")
BAD_IN_TARGET = re.compile(r"[\[\]|\\#/\x00-\x1f\x7f]")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text))


def link_key(text: str) -> str:
    """NFC, all white space removed, lower case. `lower`, not `casefold`: the browser has only
    `toLowerCase`, and both sides must make the same keys."""
    return re.sub(r"\s+", "", nfc(text)).lower()


def fold(text: str) -> str:
    return nfc(text).lower()


# --- scan -------------------------------------------------------------------------------------

def _code_mask(chunk: str) -> str:
    """The text of one paragraph with its code spans replaced by NUL (newlines kept), as the
    renderer pairs backtick runs: the next run of the same length closes a span."""
    runs = [(m.start(), m.end()) for m in TICKS.finditer(chunk)]
    if len(runs) < 2:
        return chunk
    starts: dict[int, list[int]] = {}
    for begin, end in runs:
        starts.setdefault(end - begin, []).append(begin)
    nxt = dict.fromkeys(starts, 0)
    pieces, last, index = [], 0, 0
    while index < len(runs):
        begin, end = runs[index]
        size = end - begin
        found, at = starts[size], nxt[size]
        while at < len(found) and found[at] <= begin:
            at += 1
        nxt[size] = at
        if at == len(found):
            index += 1
            continue
        close = found[at] + size
        pieces.append(chunk[last:begin])
        pieces.append(re.sub(r"[^\n]", "\x00", chunk[begin:close]))
        last = close
        while index < len(runs) and runs[index][0] < close:
            index += 1
    pieces.append(chunk[last:])
    return "".join(pieces)


def _heading(line: str) -> tuple[int, str] | None:
    found = HEADING.match(line)
    if not found:
        return None
    content = line[found.end():].strip()
    end = len(content.rstrip("#"))
    if end < len(content) and (end == 0 or content[end - 1] in " \t"):
        content = content[:end].strip()
    return (len(found[1]), content[:200]) if content else None


def _relative(src: str) -> bool:
    """A destination that names a file of the wiki: no scheme, not `//`, not an in-page anchor."""
    return bool(src) and not SCHEME.match(src) and not src.startswith(("#", "/", "\\"))


def scan(text: str) -> dict:
    """{"links", "images", "tags", "headings"} of the body (front matter, fenced code and inline
    code skipped). `links` holds wikilinks (`kind` "wiki": target, heading, label, tstart/tend of
    the target) and relative `.md` links (`kind` "md": src, label, sstart/send of the destination);
    `images` holds relative image sources (src, alt, width, sstart/send)."""
    text = str(text)[:MAX_TEXT]
    _, head, body = wiki.split_front(text)
    out: dict = {"links": [], "images": [], "tags": [], "headings": []}
    fence: tuple[str, int] | None = None
    chunk: list[tuple[int, int, str]] = []  # (line number, offset, line) of one paragraph

    def flush() -> None:
        if not chunk:
            return
        masked = _code_mask("\n".join(line for _, _, line in chunk)).split("\n")
        for (number, offset, _), line in zip(chunk, masked):
            _scan_line(out, number, offset, line)
        chunk.clear()

    offset = len(head)
    for number, raw in enumerate(body.split("\n"), 1):
        start, offset = offset, offset + len(raw) + 1
        line = raw[:-1] if raw.endswith("\r") else raw
        if fence:
            end = FENCE_END.match(line)
            if end and end[1][0] == fence[0] and len(end[1]) >= fence[1]:
                fence = None
            continue
        opening = FENCE.match(line)
        if opening:
            flush()
            fence = (opening[1][0], len(opening[1]))
            continue
        if not line.strip():
            flush()
            continue
        title = _heading(line)
        if title:
            out["headings"].append({"level": title[0], "text": title[1], "line": number, "start": start})
        chunk.append((number, start, line))
    flush()
    return out


def _scan_line(out: dict, number: int, offset: int, line: str) -> None:
    spans = []
    for found in WIKILINK.finditer(line):
        target, heading, label = found[1], found[2], found[3]
        if not target.strip() and not (heading or "").strip():
            continue
        lead = len(target) - len(target.lstrip())
        tstart = offset + found.start(1) + lead
        out["links"].append({
            "kind": "wiki", "target": target.strip(), "heading": (heading or "").strip(),
            "label": (label or "").strip() or None, "line": number,
            "start": offset + found.start(), "end": offset + found.end(),
            "tstart": tstart, "tend": tstart + len(target.strip())})
        spans.append(found.span())
    for found in MDLINK.finditer(line):
        src = found[3]
        if not _relative(src):
            continue
        entry = {"line": number, "start": offset + found.start(), "end": offset + found.end(),
                 "src": src, "sstart": offset + found.start(3), "send": offset + found.end(3)}
        spans.append(found.span())
        if found[1]:
            alt, width = found[2], None
            sized = WIDTH.match(alt)
            if sized:
                alt, width = sized[1], int(sized[2])
            out["images"].append({**entry, "alt": alt, "width": width})
        elif _is_page(_path_of(src)):
            out["links"].append({**entry, "kind": "md", "label": found[2]})
    for found in TAG.finditer(line):
        if any(a <= found.start() < b for a, b in spans):
            continue
        out["tags"].append({"name": found[1], "line": number,
                            "start": offset + found.start(), "end": offset + found.end()})
    out["links"].sort(key=lambda item: item["start"])
    out["images"].sort(key=lambda item: item["start"])


def _path_of(src: str) -> str:
    """The file part of a destination: no `#fragment`, no `?query`."""
    return re.split(r"[#?]", src, maxsplit=1)[0]


# --- names ------------------------------------------------------------------------------------

def _is_page(path: str) -> bool:
    """A path that names a page: it ends in `.md` or `.mdx` (design mdx D1)."""
    return path.lower().endswith((".md", ".mdx"))


def _noext(rel: str) -> str:
    low = rel.lower()
    return rel[:-4] if low.endswith(".mdx") else rel[:-3] if low.endswith(".md") else rel


def _stem(rel: str) -> str:
    return posixpath.basename(_noext(rel)) if rel.endswith((".md", ".mdx")) else posixpath.basename(rel)


def scan_page(rel: str, text: str) -> dict:
    """`scan` of the page `rel`: an `.mdx` page is scanned through `mdx.mask`, which keeps every position and
    line but blanks the JSX noise (tags, attribute syntax, imports, expression braces), so that the links
    in it are found where they are written and rewritten in place. A pictures of `<Image src>` is listed too."""
    if not rel.endswith(".mdx"):
        return scan(text)
    from . import mdx
    text = str(text)[:MAX_TEXT]
    _, head, body = wiki.split_front(text)
    masked = mdx.mask(body)
    found = scan(head + masked)
    offset = len(head)
    for tag in IMAGE_TAG.finditer(body):   # JSX syntax only: a `<Image` in code stays code (mask left it)
        if masked[tag.start()] != "<" and (src := IMAGE_SRC.search(tag[0])):
            start = offset + tag.start() + src.start(2)
            if _relative(src[2]):
                found["images"].append({
                    "line": body.count("\n", 0, tag.start()) + 1, "start": offset + tag.start(),
                    "end": offset + tag.end(), "src": src[2], "sstart": start, "send": start + len(src[2]),
                    "alt": "", "width": None})
    found["images"].sort(key=lambda item: item["start"])
    return found


IMAGE_TAG = re.compile(r"<Image\b[^<>]{0,2000}>")
IMAGE_SRC = re.compile(r"""\bsrc=(["'])([^"'\n]{1,500})\1""")


def _map(given) -> dict:
    return given[0] if isinstance(given, tuple) else given


def _both(given) -> dict:
    """{key of a path form: [rel, ...]} for pages that differ only in their extension (`names` keeps it)."""
    return getattr(_map(given), "both", {})


def _ambiguous(given) -> set:
    return set(given[1]) if isinstance(given, tuple) else set()


class _Names(dict):
    """The key -> rel map of `names`, and which keys two pages (`x.md`, `x.mdx`) claim as a path form."""
    def __init__(self):
        super().__init__()
        self.both: dict[str, list[str]] = {}


def names(pages) -> tuple[dict[str, str], list[str]]:
    """(key -> rel, ambiguous keys), design §5.2. First writer wins, pages in `rel` order, a
    rejected page left out: (1) the path form `folder/stem` of every page, (2) titles, (3) aliases,
    (4) file stems. `ambiguous` = keys that more than one page wanted in steps 2-4."""
    shown = sorted((p for p in pages if p.status != "rejected"), key=lambda p: p.rel)
    found: dict[str, str] = _Names()
    wanted: dict[str, set] = {}
    for page in shown:
        key = link_key(_noext(page.rel))
        found.setdefault(key, page.rel)
        found.both.setdefault(key, []).append(page.rel)

    def want(text, rel):
        key = link_key(text)
        if key:
            wanted.setdefault(key, set()).add(rel)
            found.setdefault(key, rel)

    for page in shown:
        want(page.title, page.rel)
    for page in shown:
        for alias in page.aliases:
            want(alias, page.rel)
    for page in shown:
        want(_stem(page.rel), page.rel)
    return found, sorted(key for key, rels in wanted.items() if len(rels) > 1)


def _by_name(target: str, given) -> str | None:
    """A wikilink target: with `/` a path form only, else a title, alias or stem."""
    found = _map(given)
    key = link_key(_noext(target) if "/" in target else target)
    rel = found.get(key)
    if rel is None:
        return None
    if "/" in target and link_key(_noext(rel)) != key:  # a title that holds a slash is no path
        return None
    return rel


def _by_path(src: str, origin_rel: str, given) -> str | None:
    """A relative markdown link, from the folder of `origin_rel`; None if it leaves `wiki/`."""
    path = unquote(_path_of(src))
    if not path or path.startswith("/") or "\\" in path or "\x00" in path:
        return None
    joined = nfc(posixpath.normpath(posixpath.join(posixpath.dirname(origin_rel), path)))
    if joined == ".." or joined.startswith("../") or not _is_page(joined):
        return None
    rel = _map(given).get(link_key(_noext(joined)))
    if rel is None or link_key(_noext(rel)) != link_key(_noext(joined)):
        return None
    if link_key(rel) != link_key(joined):   # `x.md` and `x.mdx` side by side: the one that was written
        other = next((r for r in _both(given).get(link_key(_noext(joined)), ()) if link_key(r) == link_key(joined)), None)
        return other or rel   # the other extension is tried when the written one is not there
    return rel


def resolve(target: str, origin_rel: str, names) -> str | None:
    """The `rel` a link points at, or None (broken). A target that ends in `.md` is a relative
    link and is read from the folder of `origin_rel`; any other is a wikilink target."""
    target = str(target).strip()
    if _is_page(_path_of(target)):
        return _by_path(target, origin_rel, names)
    return _by_name(target, names)


# --- rewrite on rename / move -----------------------------------------------------------------

def _usable(title: str, owner: str, known) -> bool:
    """Whether `[[title]]` would reach the page `owner` and no other."""
    if not title or title != title.strip() or len(title) > 200 or BAD_IN_TARGET.search(title):
        return False
    key = link_key(title)
    return key not in _ambiguous(known) and _map(known).get(key, owner) == owner


def _climb(origin_rel: str, rel: str) -> str:
    return "../" * origin_rel.count("/") + rel


def _relpath(rel: str, folder: str) -> str:
    """`rel` seen from `folder` (both below `wiki/`; "" is the root)."""
    return posixpath.relpath("/" + rel, "/" + folder) if folder else rel


def _plan(texts: dict[str, str], moved: dict[str, str], renamed: dict | None, names_before
          ) -> dict[str, tuple[str, int]]:
    """{old rel: (new text, number of links changed)} for the texts that change."""
    renamed = {nfc(old): (new[0], new[1]) for old, new in (renamed or {}).items()}
    moved = {nfc(old): nfc(new) for old, new in moved.items()}
    known = _map(names_before)
    titles, aliases = {}, {}
    for rel in {*renamed, *moved}:  # what the title / alias / stem roles of a link are compared with
        if rel in texts:
            page = wiki.parse_page(rel, Path(rel), texts[rel].encode("utf-8", "replace"))
            titles[rel] = renamed[rel][0] if rel in renamed else page.title
            aliases[rel] = {link_key(alias) for alias in page.aliases}

    def new_name(link: dict, page: str) -> str | None:
        target, new_rel = link["target"], moved.get(page, page)
        path_form = _noext(new_rel)
        if "/" in target:
            return path_form if new_rel != page else None
        key = link_key(target)
        if page in renamed and key == link_key(renamed[page][0]):
            title = renamed[page][1]
            return title if _usable(title, page, known) else path_form
        if key == link_key(titles.get(page, "")) or key in aliases.get(page, ()):
            return None  # a moved page keeps its title; an alias still resolves
        if _stem(new_rel) != _stem(page):  # the link named the file, and the file got a new name
            title = renamed[page][1] if page in renamed else titles.get(page, "")
            return title if _usable(title, page, known) else path_form
        return None

    def new_path(src: str, rel: str, new_rel: str) -> str | None:
        path = _path_of(src)
        decoded = unquote(path)
        if not decoded or decoded.startswith("/") or "\\" in decoded:
            return None
        there = nfc(posixpath.normpath(posixpath.join(posixpath.dirname(rel), decoded)))
        if there == ".." or there.startswith("../"):
            return None
        now = moved.get(there, there)
        if posixpath.dirname(new_rel) == posixpath.dirname(rel) and now == there:
            return None  # neither the page nor the target went anywhere
        if decoded == _climb(rel, there):  # written the way a build writes them: up to the root
            fresh = _climb(new_rel, now)
        else:
            fresh = _relpath(now, posixpath.dirname(new_rel))
        return None if fresh == decoded else fresh

    done: dict[str, tuple[str, int]] = {}
    for rel, text in texts.items():
        new_rel, found, edits = moved.get(nfc(rel), rel), None, []
        found = scan_page(new_rel, text)
        for link in found["links"]:
            if link["kind"] == "wiki":
                page = _by_name(link["target"], known) if link["target"] else None
                if page is None or (page not in moved and page not in renamed):
                    continue
                fresh = new_name(link, page)
                if fresh is not None and fresh != link["target"]:
                    edits.append((link["tstart"], link["tend"], fresh))
            else:
                fresh = new_path(link["src"], rel, new_rel)
                if fresh is not None:
                    edits.append((link["sstart"], link["sstart"] + len(_path_of(link["src"])), fresh))
        for image in found["images"]:
            fresh = new_path(image["src"], rel, new_rel)
            if fresh is not None:
                edits.append((image["sstart"], image["sstart"] + len(_path_of(image["src"])), fresh))
        if not edits:
            continue
        out = text
        for start, end, fresh in sorted(edits, reverse=True):
            out = out[:start] + fresh + out[end:]
        if out != text:
            done[rel] = (out, len(edits))
    return done


def retarget(texts: dict[str, str], moved: dict[str, str], renamed: dict | None,
             names_before) -> dict[str, str]:
    """Pure. `texts`: {OLD rel: text} of every page. `moved`: {old rel: new rel}, one entry per
    page (a folder move lists its pages; a rename of a page that gets a new file name lists the
    file too). `renamed`: {old rel: (old title, new title)}. `names_before`: `names(...)` (or only
    its map) of the pages as they were. Returns {old rel: new text} of the texts that change only.
    Outside front matter, fenced code and code spans: (a) wikilinks of a renamed or moved page, (b)
    relative links and images that point at a moved page, (c) every relative link and image inside
    a moved page. All other bytes, CRLF included, stay."""
    return {rel: text for rel, (text, _) in _plan(texts, moved, renamed, names_before).items()}


def _with_auto_sha(text: str, old: wiki.Page) -> str:
    """`text` (a rewritten page that askdb owned) with `auto_sha` of its new block."""
    page = wiki.parse_page(old.rel, old.path, text.encode("utf-8", "replace"))
    if page.block is None:
        return text
    fresh = wiki.block_sha(page.block)
    if page.meta.get("auto_sha") == fresh:
        return text
    _, head, rest = wiki.split_front(text)
    found = AUTO_SHA.search(head)
    if found:  # only that line: the front matter stays byte for byte
        candidate = head[:found.start()] + found[1] + found[2] + fresh + found[2] + head[found.end():] + rest
        check = wiki.parse_page(old.rel, old.path, candidate.encode("utf-8", "replace"))
        if check.meta.get("auto_sha") == fresh and check.block == page.block:
            return candidate
    return wiki.rewrite(page, {**page.meta, "auto_sha": fresh})


def apply_retarget(project, moved: dict[str, str], renamed: dict | None = None, dry: bool = False) -> dict:
    """Rewrite the links of every page of the project (see `retarget`). Not pure: under
    `wiki.lock`; each changed page is written atomically, one by one; a failed write is in `failed`
    and nothing is rolled back. May be called BEFORE the move (`dry`: nothing is written) or AFTER it
    (the files already at their new rels, a renamed page already titled): a page is found at
    `moved[old]` if that exists, else at `old`. A page askdb owned keeps its `auto_sha` (recomputed
    for the new block); the status is never touched. Returns
    {"changed": [{path (the new rel), title, count}], "failed": [path]}."""
    renamed = {nfc(old): value for old, value in (renamed or {}).items()}
    moved = {nfc(old): nfc(new) for old, new in moved.items()}
    inverse = {new: old for old, new in moved.items()}
    changed, failed = [], []
    with wiki.lock(project):
        texts, found, lossy, before = {}, {}, set(), []
        for page in wiki.pages(project):
            page = wiki.whole(page)
            old = inverse.get(page.rel, page.rel)
            old_page = wiki.parse_page(old, page.path, page.raw, page.big)
            if old in renamed:
                old_page.meta = {**old_page.meta, "title": renamed[old][0]}
            before.append(old_page)
            if page.big:
                continue
            try:
                texts[old] = page.raw.decode("utf-8")
            except UnicodeDecodeError:
                texts[old], _ = page.raw.decode("utf-8", "replace"), lossy.add(old)
            found[old] = page
        plan = _plan(texts, moved, renamed, names(before))
        for old in sorted(plan, key=lambda rel: moved.get(rel, rel)):
            text, count = plan[old]
            page, rel = found[old], moved.get(old, old)
            if old in lossy:  # its bytes are not text: writing would change more than links
                failed.append(page.rel)
                continue
            if page.owned:
                text = _with_auto_sha(text, page)
            changed.append({"path": rel, "title": renamed[old][1] if old in renamed else page.title,
                            "count": count})
            if dry:
                continue
            try:
                wiki.write_file(page.path, text)
            except OSError:
                failed.append(page.rel)
                changed.pop()
    return {"changed": changed, "failed": failed}


# --- cache, backlinks, search -----------------------------------------------------------------

@dataclass
class _Entry:
    key: tuple
    rel: str
    path: Path
    title: str
    tags: list[str]
    aliases: list[str]
    status: str
    kind: str
    scan: dict
    folded: str | None  # the body in NFC and lower case; None when the cache is over its size


_cache: dict[str, dict[str, _Entry]] = {}


def clear_cache(project=None) -> None:
    if project is None:
        _cache.clear()
    else:
        with wiki.lock(project):
            _cache.pop(str(project.root), None)


def _body(page: wiki.Page, masked: bool = True) -> str:
    """The body; of an `.mdx` page with its JSX noise blanked (`mdx.mask`), unless `masked` is False."""
    body = page.raw.decode("utf-8", "replace")[len(page.head):MAX_TEXT]
    if masked and page.rel.endswith(".mdx"):
        from . import mdx
        return mdx.mask(body)
    return body


def _entries(project) -> list[_Entry]:
    """Keep the scan and listing fields, not the raw pages. Call under `wiki.lock`."""
    cache = _cache.setdefault(str(project.root), {})
    out = []
    for rel, path in wiki._listing(project.wiki):
        try:
            info = path.stat()
            changed = osdep.change_time_ns(path, info)
            key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, changed)
            entry = cache.get(rel)
            if entry is None or entry.key != key or changed is None:
                page = wiki.read_page(rel, path)
                text = page.raw.decode("utf-8", "replace")
                entry = cache[rel] = _Entry(key, rel, path, page.title, page.tags, page.aliases, page.status,
                                           page.kind, scan_page(rel, text), fold(_body(page)))
            out.append(entry)
        except OSError:
            continue
    for gone in set(cache) - {page.rel for page in out}:
        del cache[gone]
    total = sum(len(entry.folded) for entry in out if entry.folded is not None)
    if total > MAX_CACHE_TEXT:
        for entry in sorted(out, key=lambda item: -len(item.folded or "")):
            total -= len(entry.folded or "")
            entry.folded = None
            if total <= MAX_CACHE_TEXT:
                break
    return out


def _window(line: str, start: int, end: int) -> tuple[str, int, int]:
    """At most EXCERPT characters of `line` around [start, end), and the span inside them."""
    if len(line) <= EXCERPT:
        return line, start, end
    size = end - start
    first = start if size >= EXCERPT else start - (EXCERPT - size) // 2
    first = max(0, min(first, len(line) - EXCERPT))
    return (line[first:first + EXCERPT], max(0, start - first), min(EXCERPT, end - first))


def _excerpt(line: str, start: int, end: int) -> dict:
    """The line around [start, end), redacted like `wiki.detail`; `start`/`end` mark the same
    words in the redacted text (0, 0 if a secret overlaps them so that they cannot be told)."""
    line = line.rstrip("\r")
    end = min(end, start + 300)
    first = max(0, start - 300)
    piece = line[first:end + 300]
    start, end = start - first, end - first
    whole, before, after = (redact(piece)[0], redact(piece[:start])[0], redact(piece[end:])[0])
    if whole.startswith(before) and whole.endswith(after) and len(before) + len(after) <= len(whole):
        start, end = len(before), len(whole) - len(after)
    else:
        start = end = 0
    text, start, end = _window(whole, start, end)
    return {"text": text, "start": start, "end": end}


def backlinks(project, rel: str) -> list[dict]:
    """The pages whose wikilinks or relative links resolve to `rel`: [{path, title, excerpts:
    [{line, text, start, end}]}], up to 50 pages with 3 excerpts each, by title."""
    with wiki.lock(project):
        entries = _entries(project)
        known = names(entries)
        found = []
        for page in entries:
            if page.rel == rel or page.status == "rejected" or page.kind == "index":
                continue
            raw = None  # read (whole) only for a page that links here
            excerpts, lines = [], set()
            for link in page.scan["links"]:
                if link["kind"] == "wiki":
                    there = _by_name(link["target"], known) if link["target"] else None
                else:
                    there = _by_path(link["src"], page.rel, known)
                if there != rel or link["line"] in lines or len(excerpts) == MAX_BACKLINK_EXCERPTS:
                    continue
                lines.add(link["line"])
                if raw is None:
                    try:
                        raw = wiki.read_page(page.rel, page.path).raw.decode("utf-8", "replace")[:MAX_TEXT]
                    except OSError:
                        break
                first = raw.rfind("\n", 0, link["start"]) + 1
                last = raw.find("\n", link["end"])
                last = len(raw) if last < 0 else last
                excerpts.append({"line": link["line"], **_excerpt(
                    raw[first:last], link["start"] - first, link["end"] - first)})
            if excerpts:
                found.append({"path": page.rel, "title": redact(page.title)[0], "excerpts": [
                    {"line": item["line"], "text": item["text"], "start": item["start"], "end": item["end"]}
                    for item in excerpts]})
        found.sort(key=lambda item: (item["title"], item["path"]))
        return found[:MAX_BACKLINK_PAGES]


def search(project, q: str, limit: int = MAX_RESULTS) -> dict:
    """{"results": [{path, title, where, line, excerpt}], "more": bool}. `q` is 2-100 characters
    after strip (anything else finds nothing), NFC, case-insensitive substring; `#tag` is tag
    equality. Title matches first, then tags, the body, the words of shown documents and pictures; a page appears once, with its best."""
    q = nfc(str(q)).strip()
    limit = max(1, min(int(limit), MAX_RESULTS))
    if not 2 <= len(q) <= 100:
        return {"results": [], "more": False}
    wanted = fold(q)
    tag = wanted[1:] if wanted.startswith("#") else None
    found: dict[str, list] = {"title": [], "tag": [], "body": [], "html": [], "image": []}
    from . import wiki_text   # it builds on this module
    body_files = {}
    with wiki.lock(project):
        for page in _entries(project):
            if page.status == "rejected" or page.kind == "index":
                continue
            title = redact(page.title)[0]
            row = {"path": page.rel, "title": title}
            names_of = [(fold(name.lstrip("#")), name.lstrip("#")) for name in page.tags]
            names_of += [(fold(item["name"]), item["name"]) for item in page.scan["tags"]]
            if tag is not None:
                if any(folded == tag for folded, _ in names_of):
                    shown = next(name for folded, name in names_of if folded == tag)
                    found["tag"].append({**row, "where": "tag", "line": 0, "excerpt": "#" + redact(shown)[0]})
                continue
            if wanted in fold(page.title):
                found["title"].append({**row, "where": "title", "line": 0, "excerpt": title})
                continue
            match = next((name for folded, name in names_of if wanted in folded), None)
            if match is not None:
                found["tag"].append({**row, "where": "tag", "line": 0, "excerpt": "#" + redact(match)[0]})
                continue
            folded = page.folded
            if folded is None:
                try:
                    folded = fold(_body(wiki.read_page(page.rel, page.path)))
                except OSError:
                    continue
            at = folded.find(wanted)
            if at >= 0:
                body_files[page.rel] = page.path
                found["body"].append({**row, "where": "body", "line": folded.count("\n", 0, at) + 1})
                continue
            attached = sorted(wiki_text.shown(project, page.rel, page.scan), key=lambda item: item[3]["kind"] != "html")
            for name, _, line_at, record in attached:
                line = next((text for text in record["text"].split("\n") if wanted in fold(text)), None)
                if line is not None:
                    inside = max(0, fold(line).find(wanted))
                    kind = "html" if record["kind"] == "html" else "image"
                    found[kind].append({**row, "where": kind, "asset": name, "line": line_at,
                                        "excerpt": _excerpt(line, inside, inside + len(wanted))["text"]})
                    break
        # Only reopen the original text for body excerpts the screen will display.
        ordered = []
        for group in ("title", "tag", "body", "html", "image"):
            if len(ordered) >= limit:
                break
            for row in sorted(found[group], key=lambda item: (item["title"], item["path"])):
                if group == "body":
                    try:
                        page = wiki.read_page(row["path"], body_files[row["path"]])
                    except OSError:
                        continue
                    row["excerpt"] = _body_excerpt(page, row["line"], wanted)
                ordered.append(row)
                if len(ordered) >= limit:
                    break
        return {"results": ordered, "more": sum(map(len, found.values())) > limit}


def _body_excerpt(page: wiki.Page, number: int, wanted: str) -> str:
    body = nfc(_body(page, False))
    start = 0
    for _ in range(number - 1):  # one line, not a list of every line of a long page
        after = body.find("\n", start)
        if after < 0:
            return ""
        start = after + 1
    end = body.find("\n", start)
    line = body[start:end if end >= 0 else len(body)]
    inside = max(0, fold(line).find(wanted))
    return _excerpt(line, inside, inside + len(wanted))["text"]


MAX_MEANING = 5  # pages the search adds that only 의미 검색 found


def by_meaning(project, q: str, found: dict) -> dict:
    """`found` (what `search` returned) with up to MAX_MEANING pages of close meaning that it does not
    hold yet, as "where": "meaning" after the rest. Nothing changes without the model or its vectors."""
    from . import vectors

    q = nfc(str(q)).strip()
    if not 2 <= len(q) <= 100 or q.startswith("#"):
        return found
    hits = vectors.similar(project, q, [wiki.SOURCE], limit=20)
    if not hits:
        return found
    held = {item["path"] for item in found["results"]}
    # A query may have taken a while. Verify the hits against the current, link-free
    # listing without reopening every page or trusting a path supplied by the index.
    candidates = {hit["path"] for hit in hits} - held
    if not candidates:
        return found
    shown = {}
    with wiki.lock(project):
        for rel, path in wiki._listing(project.wiki):
            if rel in candidates:
                try:
                    page = wiki.read_page(rel, path, most=wiki_limits.LIST_HEAD)
                except OSError:
                    continue
                if page.status != "rejected" and page.kind != "index":
                    shown[rel] = page.title
    added = []
    for hit in hits:
        rel = hit["path"]
        if rel not in shown or rel in held or len(added) == MAX_MEANING:
            continue
        held.add(rel)
        line = next((text for text in hit["content"].split("\n") if text.strip()), "")
        added.append({"path": rel, "title": redact(shown[rel])[0], "where": "meaning",
                      "line": hit["start_line"], "excerpt": _excerpt(line, 0, 0)["text"]})
    return {**found, "results": found["results"] + added}


# --- the link graph (design wiki more §3) -----------------------------------------------------

MAX_NODES, MAX_EDGES, MAX_GHOSTS, MAX_ORPHANS = 400, 2000, 100, 200


def graph(project, center: str | None = None, depth: int = 1, missing: bool = False, detail: bool = False) -> dict:
    """{nodes, edges, orphans, cut}. Edges are the links `backlinks` counts (picture embeds are
    none, self links are left out). With `center`: its neighbourhood, `depth` 1 or 2 both ways."""
    with wiki.lock(project):
        entries = _entries(project)
        known = names(entries)
        shown = {page.rel: page for page in entries if page.status != "rejected" and page.kind != "index"}
        hidden = {link_key(text) for page in entries if page.rel not in shown
                  for text in (page.title, _stem(page.rel))}
        edges: dict[tuple[str, str], int] = {}
        ghosts: dict[str, str] = {}
        linked: set[str] = set()   # has any link in or out; a link to a missing note is not one
        for page in entries:
            if page.rel not in shown:
                continue
            for link in page.scan["links"]:
                if link["kind"] == "wiki":
                    there = _by_name(link["target"], known) if link["target"] else None
                else:
                    there = _by_path(link["src"], page.rel, known)
                if there is None:
                    target = " ".join(str(link.get("target") or "").split())
                    key = link_key(target)
                    if not (missing and link["kind"] == "wiki" and key and key not in hidden):
                        continue
                    there = "?" + key
                    if there not in ghosts:
                        if len(ghosts) >= MAX_GHOSTS:
                            continue
                        ghosts[there] = target
                elif there == page.rel or there not in shown:
                    continue
                else:
                    linked.update((page.rel, there))
                edges[page.rel, there] = edges.get((page.rel, there), 0) + 1
        orphans = sorted(({"id": rel, "title": redact(page.title)[0]} for rel, page in shown.items()
                          if rel not in linked), key=lambda o: (o["title"], o["id"]))

    out_links: dict[str, set] = {}
    in_links: dict[str, set] = {}
    for a, b in edges:
        out_links.setdefault(a, set()).add(b)
        in_links.setdefault(b, set()).add(a)
    wanted = [*shown, *ghosts]
    level: dict[str, int] = {}
    if center is not None:
        center = nfc(center)
        if center not in shown:
            raise wiki.NotFound("문서를 찾을 수 없습니다.")
        level, ring = {center: 0}, [center]
        for step in range(1, 1 + max(1, min(int(depth), 2))):
            ring = [n for near in ring for n in sorted(out_links.get(near, set()) | in_links.get(near, set()))
                    if n not in level and not level.setdefault(n, step) < 0]
        wanted = list(level)
    degree = {n: len(out_links.get(n, ())) + len(in_links.get(n, ())) for n in wanted}
    cut = len(wanted) > MAX_NODES
    # Keep the force drawing bounded, but let the analysis use the original adjacency lists.
    network = {}
    if detail:
        scope = set(wanted[:6000])
        links = []
        clipped = len(scope) < len(wanted)
        for (a, b), count in edges.items():
            if a in scope and b in scope:
                if len(links) >= 30000:
                    clipped = True
                    break
                links.append((a, b, count))
        network = {"network": {"nodes": [(n, redact(shown[n].title if n in shown else ghosts[n])[0], n in ghosts)
                                          for n in sorted(scope)], "edges": links, "cut": clipped}}
    if cut:
        wanted = sorted(wanted, key=lambda n: (n != center, -degree[n], n))[:MAX_NODES]
    kept = set(wanted)
    lines = [{"from": a, "to": b, "count": count} for (a, b), count in sorted(edges.items())
             if a in kept and b in kept]
    cut = cut or len(lines) > MAX_EDGES
    nodes = []
    for n in sorted(wanted):
        page = shown.get(n)
        node = ({"id": n, "title": redact(page.title)[0], "kind": page.kind, "status": page.status,
                 "folder": page.rel.split("/")[0] if "/" in page.rel else ""} if page else
                {"id": n, "title": redact(ghosts[n])[0], "kind": "missing", "status": "", "folder": "", "missing": True})
        node.update(links_out=len(out_links.get(n, ())), links_in=len(in_links.get(n, ())))
        if center is not None:
            node["level"] = level[n]
        nodes.append(node)
    return {"nodes": nodes, "edges": lines[:MAX_EDGES], "orphans": orphans[:MAX_ORPHANS], "cut": cut,
            "orphan_count": len(orphans), **network,
            "missing_count": sum(count for (_, b), count in edges.items() if b in ghosts)}
