"""Text read out of the HTML documents and pictures a note shows (design wiki more §1).

It lives in side files `local/wiki-text/<asset>.json`, never in the note: it is derived and can be
rebuilt. The asset name is its content hash, so a side file never goes stale. The text is masked
before it is stored and is only ever data: searched, and given to the model marked as attached text.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from . import wiki, wiki_assets, wiki_fs, wiki_links, wiki_ocr
from .config import Project
from .ingest import redact

MAX_CHARS, PER_ASSET, PER_PAGE = 200_000, 20_000, 60_000
SKIPPED = {"script", "style", "template", "noscript", "svg", "head"}
BLOCKS = {"address", "article", "aside", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "fieldset",
          "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
          "main", "nav", "ol", "p", "pre", "section", "table", "tbody", "tfoot", "thead", "tr", "ul"}
KINDS = {"html": "HTML 문서", "image": "그림"}


# A tokenizer of our own: the standard library's `HTMLParser` takes quadratic time on markup with
# many unclosed tags, and a time box cannot stop it inside one call. This one reads each character
# a fixed number of times.
COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
TAG = re.compile(r"(/?)([A-Za-z][A-Za-z0-9:-]*)(?=[\s/>]|\Z)")
NAMED = re.compile(r"""(?<![\w-])(?:alt|title)\s{0,9}=\s{0,9}(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)
RAW = {"script", "style"}
MAX_DEPTH = 200   # their content is not markup: only their own end tag closes them


def words_of(text: str) -> str:
    out, size, skip = [], 0, []
    for number, piece in enumerate(COMMENT.sub(" ", text).split("<")):
        if size >= 2 * MAX_CHARS:
            break
        found = TAG.match(piece) if number else None
        if skip and skip[-1] in RAW and not (found and found[1] and found[2].lower() == skip[-1]):
            continue
        if not number:
            rest = piece
        elif not found:
            if piece[:1] in ("!", "?"):   # a doctype or a processing instruction
                rest = piece.partition(">")[2]
            else:
                rest = "<" + piece
        else:
            body, closed, rest = piece[found.end():].partition(">")
            closing, tag = found[1], found[2].lower()
            if not closed:
                rest = ""   # a tag that never ends says nothing
            if closing:
                if tag in skip:
                    del skip[len(skip) - 1 - skip[::-1].index(tag)]
                elif tag in BLOCKS and not skip:
                    out.append("\n")
            else:
                if tag == "body":
                    skip = [t for t in skip if t != "head"]
                if tag in SKIPPED and not body.endswith("/"):
                    if len(skip) < MAX_DEPTH:   # deeper ones are skipped anyway; a list that long made it quadratic
                        skip.append(tag)
                elif not skip:
                    if tag in BLOCKS:
                        out.append("\n")
                    elif tag in ("td", "th"):
                        out.append(" ")
                    for value in NAMED.finditer(body[:5000]):
                        out.append(f" {html.unescape(value[1] or value[2] or value[3] or '')} ")
        if rest and not skip:
            out.append(html.unescape(rest))
            size += len(rest)
    return "".join(out)


def tidy(text: str) -> str:
    """NFC, no control characters, white space collapsed, no empty lines; capped."""
    lines = (" ".join(line.split()) for line in wiki.CONTROL.sub("", wiki.nfc(text)).split("\n"))
    return "\n".join(line for line in lines if line)[:MAX_CHARS]


def html_text(data: bytes) -> str:
    """The words of a document. Nothing is fetched and nothing is run."""
    return tidy(words_of(wiki_assets.decode_doc(data)[0]))


# --- side files -------------------------------------------------------------------------------

def folder(project: Project) -> Path:
    return project.local / "wiki-text"


def side(project: Project, name: str) -> Path:
    if not wiki_assets.STORED.fullmatch(name):
        raise wiki.WikiError("그림 이름이 올바르지 않습니다.")
    return folder(project) / f"{name}.json"


_records: dict[str, tuple[int, dict]] = {}   # side file -> (mtime_ns, record): a search reads many


def read(project: Project, name: str) -> dict | None:
    path = side(project, name)
    try:
        at = path.stat().st_mtime_ns
    except OSError:
        return None
    held = _records.get(str(path))
    if held is None or held[0] != at:
        if len(_records) >= 1000:
            _records.clear()
        record = wiki.read_json(path)
        ok = isinstance(record.get("text"), str) and isinstance(record.get("state"), str)
        held = _records[str(path)] = (at, record if ok else {})
    return held[1] or None


def write(project: Project, name: str, engine: str, text: str = "", state: str = "", why: str = "") -> dict:
    text = tidy(redact(tidy(text), keep_lines=True)[0])
    record = {"v": 1, "kind": "html" if name.endswith(".html") else "image", "engine": engine,
              "at": dt.datetime.now().isoformat(timespec="seconds"), "chars": len(text),
              "state": state or ("ok" if text else "empty"), "why": why[:300], "text": text}
    wiki_fs.write_private(side(project, name), json.dumps(record, ensure_ascii=False))
    _records.pop(str(side(project, name)), None)   # a clock too coarse to show the change
    return record


def remove(project: Project, name: str) -> None:
    side(project, name).unlink(missing_ok=True)


def assets(project: Project) -> set[str]:
    return {entry.name for entry in wiki_assets._entries(wiki_assets._folder(project, False))}


def sweep(project: Project) -> None:
    """Side files of assets that are gone."""
    try:
        files = [p for p in folder(project).iterdir() if p.name.endswith(".json")]
    except OSError:
        return
    held = assets(project)
    for file in files:
        if file.name[:-5] not in held:
            file.unlink(missing_ok=True)


def extract_html(project: Project, name: str) -> dict | None:
    try:
        data = wiki_assets.opened_doc(project, name)
        return write(project, name, "html", html_text(data))
    except (wiki.WikiError, OSError):
        return None


# --- what a page shows ------------------------------------------------------------------------

def refs(rel: str, scanned: dict) -> list[tuple[str, str, int]]:
    """(asset name, alt, line of the embed) of every stored file the page shows, each once."""
    out: dict[str, tuple[str, str, int]] = {}
    for image in scanned["images"]:
        path = unquote(re.split(r"[#?]", image["src"], maxsplit=1)[0])
        parts = posixpath.normpath(posixpath.join(posixpath.dirname(rel), path)).split("/")
        if len(parts) == 2 and parts[0] == "assets" and wiki_assets.STORED.fullmatch(parts[1]):
            out.setdefault(parts[1], (parts[1], image.get("alt") or "", image["line"]))
    return list(out.values())


def shown(project: Project, rel: str, scanned: dict) -> list[tuple[str, str, int, dict]]:
    """The page's files that have words: (name, alt, line, record). A document that was stored
    before its text was read is read now; pictures are left to the reader of pictures."""
    out = []
    for name, alt, line in refs(rel, scanned):
        record = read(project, name)
        if record is None and name.endswith(".html"):
            record = extract_html(project, name)
        if record and record["state"] == "ok" and record["text"]:
            out.append((name, alt, line, record))
    return out


def attached(project: Project, page: wiki.Page) -> str:
    """What the warehouse gets after the page's own text, each part marked as attached words."""
    out, total = [], 0
    scanned = wiki_links.scan_page(page.rel, page.raw.decode("utf-8", "replace"))
    for name, alt, _, record in shown(project, page.rel, scanned):
        text = record["text"][:min(PER_ASSET, PER_PAGE - total)]
        if not text:
            break
        total += len(text)
        label = " ".join(redact(wiki.CONTROL.sub("", alt))[0].split())[:100]
        out.append(f'\n\n[첨부 글자: {KINDS["html" if name.endswith(".html") else "image"]} "{label}"] '
                   f"(자동으로 읽은 글자라 틀릴 수 있음)\n{text}")
    return "".join(out)


# --- pictures (design wiki more §1.3) -----------------------------------------------------------

BATCH = 20


def pictures(project: Project) -> list[str]:
    return sorted(name for name in assets(project) if not name.endswith(".html"))


def pending(project: Project, engine: str) -> list[str]:
    """Pictures with no record, or one that failed with another engine. A failure is not retried."""
    out = []
    for name in pictures(project):
        record = read(project, name)
        if record is None or record["state"] == "failed" and record.get("engine") != engine:
            out.append(name)
    return out


def readable(project: Project, name: str) -> Path:
    """The stored file of a listed picture whose first bytes are what its name says."""
    wiki_assets.opened(project, name)   # raises for anything else
    return project.wiki / "assets" / name


def read_batch(project: Project, engine, names: list[str]) -> dict:
    """Reads these pictures and keeps what was found: {"read": n, "failed": n, "words": n}."""
    paths = {}
    for name in names[:BATCH]:
        try:
            paths[readable(project, name)] = name
        except (wiki.WikiError, OSError):
            write(project, name, engine.name, state="failed", why="열 수 없는 파일입니다.")
    out = {"read": 0, "failed": 0, "words": 0}
    if not paths:
        return out
    try:
        results = engine.read(list(paths))
    except wiki_ocr.Failed as exc:
        results = {path: exc for path in paths}
    for path, name in paths.items():
        found = results.get(path, wiki_ocr.Failed("no reply"))
        if isinstance(found, str):
            record = write(project, name, engine.name, found)
            out["read"] += 1
            out["words"] += bool(record["text"])
        else:
            write(project, name, engine.name, state="failed", why=str(found))
            out["failed"] += 1
    return out


def status(project: Project) -> dict:
    engine, why = wiki_ocr.pick()
    total = done = waiting = failed = 0
    for name in pictures(project):
        total += 1
        state = (read(project, name) or {}).get("state")
        if state == "failed":
            failed += 1
        elif state:
            done += 1
        else:
            waiting += 1
    return {"engine": {"name": engine.name if engine else None, "label": engine.label if engine else "",
                       "available": engine is not None, "why": why},
            "total": total, "done": done, "failed": failed,
            "pending": waiting if engine else 0, "skipped": 0 if engine else waiting}
