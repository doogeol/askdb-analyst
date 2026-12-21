"""Pictures of the wiki (design wiki editor §7) and uploaded HTML documents (design wiki html), kept side by
side in `wiki/assets/`. Pictures are raster only, typed by content; both are named by content.

Everything here reads untrusted bytes: the header parsers check every slice before unpacking,
have hard loop caps, and answer None instead of raising."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import struct
import time
from pathlib import Path

from . import osdep, uploads, wiki, wiki_limits

KINDS = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
NAME = re.compile(r"[0-9a-f]{20}\.(png|jpg|gif|webp)")   # a picture, and only a picture
DOC = re.compile(r"[0-9a-f]{20}\.html")                   # an uploaded HTML document
STORED = re.compile(r"[0-9a-f]{20}\.(png|jpg|gif|webp|html)")   # anything the folder keeps
MAX_IMAGE = 10_000_000
MAX_DOC = 20_000_000
MAX_SIDE = 12_000
MAX_PIXELS = 50_000_000
MAX_TOTAL = 500_000_000
MAX_FILES = 5000
MAX_MARKERS = 10_000
MAX_FILL = 256
MAX_DRAFT_FILES, RECENT = 400, 24 * 3600  # drafts looked through; seconds a new picture is spared
MAX_READ = wiki_limits.CEILING  # of one page or trashed page searched for a picture's name: all of a note
MAX_TRASH_FILES = 20_000
RETIRED = "wiki-retired.json"  # in local/: originals the person asked to erase (design wiki image edit §5)
MAX_RETIRED, PENDING_DAYS, MAX_SHOWN = 500, 30, 50

SERVE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox; frame-ancestors 'none'",
    "Content-Disposition": "inline",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, max-age=86400, immutable",
}

# A document is the person's upload and is treated as hostile every time it is served (design wiki html §4).
DOC_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
                               "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox",
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-DNS-Prefetch-Control": "off",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Disposition": "inline",
    "Cache-Control": "no-store",
}
DOWNLOAD_HEADERS = {
    "Content-Type": "application/octet-stream",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}

NOT_HTML = "HTML 파일(.html, .htm)만 올릴 수 있습니다."
NOT_MHT = NOT_HTML + " (MHT 파일은 지원하지 않습니다.)"
DOC_TOO_LARGE = "HTML 파일이 너무 큽니다 (20 MB까지)."
DOC_GONE = "HTML 문서를 찾을 수 없습니다."
BROKEN_TEXT = "인코딩을 알 수 없어 일부 글자가 깨질 수 있습니다."
NOT_IMAGE = "그림 파일(PNG, JPG, GIF, WebP)만 넣을 수 있습니다."
BAD_IMAGE = "그림 파일을 읽을 수 없습니다."
TOO_LARGE = "그림이 너무 큽니다 (10 MB까지)."
FULL = "그림·HTML 저장 공간(500 MB)이 가득 찼습니다. 휴지통에서 쓰지 않는 그림·HTML을 정리하세요."
GONE = "그림을 찾을 수 없습니다."
TOO_MANY = "지우기를 기다리는 원본 그림이 너무 많습니다."


class AssetError(wiki.WikiError):
    """A refused picture: the status and code belong to the instance."""

    def __init__(self, status: int, code: str, text: str):
        super().__init__(text)
        self.status, self.code = status, code


# --- what the bytes are -------------------------------------------------------------------------

def sniff(head: bytes) -> str | None:
    """"png", "jpg", "gif" or "webp" by the first bytes (the rule of `uploads.media_matches`)."""
    head = bytes(head[:16])
    for ext in KINDS:
        if uploads.media_matches("." + ext, head):
            return ext
    return None


def _png(data: bytes):
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def _gif(data: bytes):
    if len(data) < 10 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    return struct.unpack("<HH", data[6:10])


SOF = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})


def _jpg(data: bytes):
    size, at = len(data), 2
    if data[:2] != b"\xff\xd8":
        return None
    for _ in range(MAX_MARKERS):
        if at >= size or data[at] != 0xFF:
            return None
        fill = 0
        while at < size and data[at] == 0xFF:  # fill bytes before a marker
            at += 1
            fill += 1
            if fill > MAX_FILL:
                return None
        if at >= size:
            return None
        marker = data[at]
        at += 1
        if marker == 0x00:
            return None
        if marker == 0x01 or 0xD0 <= marker <= 0xD9:  # no length
            continue
        if marker == 0xDA or at + 2 > size:  # the scan starts: no frame header came before it
            return None
        length = struct.unpack(">H", data[at:at + 2])[0]
        if length < 2:
            return None
        if marker in SOF:
            if length < 7 or at + 7 > size:
                return None
            height, width = struct.unpack(">HH", data[at + 3:at + 7])
            return width, height
        at += length
    return None


def _webp(data: bytes):
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    kind = data[12:16]
    if kind == b"VP8 ":
        if len(data) < 30 or data[20] & 1 or data[23:26] != b"\x9d\x01\x2a":
            return None
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    if kind == b"VP8L":
        if len(data) < 25 or data[20] != 0x2F:
            return None
        bits = struct.unpack("<I", data[21:25])[0]
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if kind == b"VP8X":
        if len(data) < 30:
            return None
        return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
    return None


def dimensions(data: bytes, ext: str) -> tuple[int, int] | None:
    """(width, height) from the header, or None for anything that cannot be read."""
    parse = {"png": _png, "jpg": _jpg, "gif": _gif, "webp": _webp}.get(ext)
    try:
        found = parse(bytes(data)) if parse else None
    except (struct.error, IndexError, ValueError, TypeError):
        return None
    if not found or found[0] <= 0 or found[1] <= 0:
        return None
    return int(found[0]), int(found[1])


# --- the folder -----------------------------------------------------------------------------------

def _folder(project, make: bool) -> Path | None:
    """`wiki/assets/` as a real folder; None when it is not there (and `make` is off)."""
    if make:
        wiki.folder_for(project, "index")
    elif not wiki.real_folder(project.wiki, project.root):
        return None
    folder = project.wiki / "assets"
    if make and not os.path.lexists(folder):
        folder.mkdir()
    if not wiki.real_folder(folder, project.wiki):
        if make and os.path.lexists(folder):
            raise wiki.WikiError("그림 폴더를 쓸 수 없습니다 (링크이거나 폴더가 아님): assets")
        return None
    return folder


def _entries(folder: Path | None) -> list[os.DirEntry]:
    """Real files of the folder whose names are those of a stored picture or document."""
    if folder is None:
        return []
    try:
        with os.scandir(folder) as scan:
            return [e for e in scan if STORED.fullmatch(e.name) and e.is_file(follow_symlinks=False)
                    and not e.is_symlink()]
    except OSError:
        return []


def _size(entry: os.DirEntry) -> int:
    try:
        return entry.stat(follow_symlinks=False).st_size
    except OSError:
        return 0


def usage(project) -> dict:
    entries = _entries(_folder(project, False))
    return {"count": len(entries), "bytes": sum(_size(e) for e in entries)}


def _write(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{secrets.token_hex(8)}.tmp")
    temporary.write_bytes(data)
    try:
        osdep.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def store(project, data: bytes) -> dict:
    """Keep one picture; its type comes from its bytes alone."""
    ext = sniff(data[:16])
    if ext is None:
        raise AssetError(415, "not_image", NOT_IMAGE)
    if len(data) > MAX_IMAGE:
        raise AssetError(413, "too_large", TOO_LARGE)
    size = dimensions(data, ext)
    if size is None:
        raise AssetError(400, "bad_image", BAD_IMAGE)
    if max(size) > MAX_SIDE or size[0] * size[1] > MAX_PIXELS:
        raise AssetError(413, "too_large", TOO_LARGE)
    name = f"{hashlib.sha256(data).hexdigest()[:20]}.{ext}"
    made = {"name": name, "type": KINDS[ext], "width": size[0], "height": size[1], "bytes": len(data)}
    with wiki.lock(project):
        folder = _folder(project, True)
        _unretire(project, name)  # put in again: it is wanted
        if any(e.name == name for e in _entries(folder)):
            return made
        have = usage(project)
        if have["count"] + 1 > MAX_FILES or have["bytes"] + len(data) > MAX_TOTAL:
            raise AssetError(409, "full", FULL)
        _write(folder / name, data)
    return made


def opened(project, name: str) -> tuple[bytes, str]:
    """The bytes and Content-Type of a stored picture. `name` is only compared with the listing."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise wiki.NotFound(GONE)
    for entry in _entries(_folder(project, False)):
        if entry.name != name:
            continue
        ext = name.rsplit(".", 1)[1]
        try:
            with open(entry.path, "rb") as file:
                data = file.read(MAX_IMAGE + 1)
        except OSError:
            break
        if len(data) <= MAX_IMAGE and sniff(data[:16]) == ext:
            return data, KINDS[ext]
        break
    raise wiki.NotFound(GONE)


# --- HTML documents (design wiki html) -----------------------------------------------------------

CHARSET = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]{1,40})", re.I)
LABELS = {
    **dict.fromkeys(("utf-8", "utf8"), "utf-8"),
    **dict.fromkeys(("euc-kr", "cp949", "ms949", "windows-949", "x-windows-949", "ks_c_5601-1987",
                     "ks_c_5601-1989", "ksc5601", "ksc_5601", "korean", "iso-ir-149"), "cp949"),
    **dict.fromkeys(("windows-1252", "iso-8859-1", "latin1", "us-ascii"), "cp1252"),
    **{name: name for name in ("shift_jis", "euc-jp", "gbk", "gb2312", "gb18030", "big5")},
}
SHOWN_ENCODING = {"utf-8": "UTF-8", "utf-8-sig": "UTF-8", "cp949": "EUC-KR(CP949)", "cp1252": "Windows-1252",
                  "utf-16": "UTF-16"}
TAGLIKE = re.compile(r"<[A-Za-z!]")
# References that will not show: only for the upload's message, never for safety.
OUTSIDE = (re.compile(r"""(?i)(?<=[\s"'/])(?:src|poster|background)\s*=\s*["']?(?![\s"']|data:|#)"""),
           re.compile(r"(?i)<link\b[^<>]{0,500}?stylesheet"))


def decode_doc(data: bytes) -> tuple[str, str, str | None]:
    """(text, encoding, note): the BOM, the declared charset, UTF-8, CP949, then UTF-8 with replacement."""
    if data.startswith(b"\xef\xbb\xbf"):
        tries = ["utf-8-sig"]
    elif data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        tries = ["utf-16"]
    else:
        declared = CHARSET.search(data[:4096])
        label = LABELS.get(declared[1].decode("ascii").lower()) if declared else None
        tries = [label] if label else []
    for codec in [*tries, "utf-8", "cp949"]:
        try:
            return data.decode(codec).removeprefix("\ufeff"), SHOWN_ENCODING.get(codec, codec.upper()), None
        except (UnicodeError, LookupError):
            continue
    return data.decode("utf-8", "replace").removeprefix("\ufeff"), "UTF-8", BROKEN_TEXT


def store_doc(project, data: bytes) -> dict:
    """Keep one HTML file, as UTF-8. The checks are for a clear message; safety is in how it is served."""
    if len(data) > MAX_DOC:
        raise AssetError(413, "too_large", DOC_TOO_LARGE)
    head = data[:2048]
    if head.lstrip().startswith(b"MIME-Version:") or b"Content-Type: multipart/related" in head:
        raise AssetError(415, "not_html", NOT_MHT)
    if sniff(data[:16]) or data.startswith((b"PK\x03\x04", b"%PDF-")):
        raise AssetError(415, "not_html", NOT_HTML)
    text, encoding, note = decode_doc(data)
    if "\x00" in text or not TAGLIKE.search(text[:65536]):
        raise AssetError(415, "not_html", NOT_HTML)
    stored = text.encode("utf-8", "replace")
    if len(stored) > 2 * MAX_DOC:
        raise AssetError(413, "too_large", DOC_TOO_LARGE)
    outside = 0
    for pattern in OUTSIDE:
        for _ in pattern.finditer(text):
            outside += 1
            if outside >= 999:
                break
    name = f"{hashlib.sha256(stored).hexdigest()[:20]}.html"
    made = {"name": name, "bytes": len(stored), "encoding": encoding, "note": note, "outside": min(outside, 999)}
    with wiki.lock(project):
        folder = _folder(project, True)
        if any(e.name == name for e in _entries(folder)):
            return made
        have = usage(project)
        if have["count"] + 1 > MAX_FILES or have["bytes"] + len(stored) > MAX_TOTAL:
            raise AssetError(409, "full", FULL)
        _write(folder / name, stored)
    return made


def opened_doc(project, name: str) -> bytes:
    """The stored bytes of a document. `name` is only compared with the listing."""
    if isinstance(name, str) and DOC.fullmatch(name):
        for entry in _entries(_folder(project, False)):
            if entry.name != name:
                continue
            try:
                with open(entry.path, "rb") as file:
                    data = file.read(2 * MAX_DOC + 1)
            except OSError:
                break
            if len(data) <= 2 * MAX_DOC:
                return data
            break
    raise wiki.NotFound(DOC_GONE)


# What the response's own policy does not cover is taken out of the text, by blunt textual rules: tag and
# attribute names are never entity-decoded and the encoding is fixed by the header, so a name that is not in
# these characters cannot exist, whatever state a parser is in.
# `link` (DNS prefetch, preconnect), `meta` (refresh) and `base` elements.
ELEMENTS = re.compile(r"(?i)<(link|meta|base)(?=[\s/>])")
# Attributes that name an address or can set one: nothing left in the document can be followed, opened in a
# new tab, or run as a nested document. Kept: `#fragment` and pictures written into the file itself.
_AFTER, _EQUALS = r"""(?<=[\s/"':])""", r"(?=\s*=)"
# ... unless the value starts so. Only HTML's own white space here, not `\s`: a browser keeps U+3000 or U+00A0 in an
# address (`"\u3000#x"` is a path, not a fragment), so with `\s` such an address would be kept and could be followed.
# One run of it on each side of the quote: two runs side by side (`\s*["']?\s*`) are tried at every split when the
# value does not match, and a file with one long run of spaces after `src=` took the server minutes to serve.
_WS = r"[\t\n\f\r ]*"
_TO = r"""(?!%s=%s(?:["']%s)?(?:%%s))""" % (_WS, _WS, _WS)
ADDRESSES = tuple(re.compile(_AFTER + names + _EQUALS + kept, re.I) for names, kept in (
    ("href", _TO % r"#|data:image/(?:png|jpe?g|gif|webp)[;,]"),
    ("(?:src|poster|background|data)", _TO % "data:"),
    ("(?:srcset|imagesrcset|srcdoc|attributeName|ping|action|formaction)", "")))


def _broken(found) -> str:
    """A soft hyphen: no longer that name, and text that only shows the word looks the same."""
    return found[0][0] + "\u00ad" + found[0][1:]


TRAILER = '<style>a:not([href^="#"]),area{pointer-events:none!important;cursor:default!important}</style>'


def defuse(text: str) -> str:
    text = ELEMENTS.sub(r"<x-\1", text.replace("\x00", "\ufffd"))
    for pattern in ADDRESSES:
        text = pattern.sub(_broken, text)
    return text


def doc_page(data: bytes) -> bytes:
    """What the frame is given for the stored bytes."""
    text = defuse(data.decode("utf-8", "replace").removeprefix("\ufeff"))
    start = text[:65536].lower()
    if "<!doctype" not in start and "<html" not in start:
        text = "<!doctype html>" + text
    return (text + TRAILER).encode("utf-8", "replace")


# --- what is still in use -------------------------------------------------------------------------

def _named(name: str) -> bytes:
    """What a text must hold to name a picture: the 20 letters of its hash. Markdown may write the dot before the
    extension as `\\.` and still show the picture; a letter or digit cannot be escaped."""
    return name.split(".", 1)[0].encode("ascii")


def _text(path) -> bytes:
    try:
        with open(path, "rb") as file:
            return file.read(MAX_READ)
    except OSError:
        return b""


def _mentions(project) -> bytes | None:
    """Every page and every trashed page as bytes; None when the trash is too big to look through."""
    blobs = [_text(page.path) for page in wiki.pages(project)]
    trash, seen = project.wiki / ".trash", 0
    if os.path.lexists(trash) and not osdep.is_link(trash):
        for here, folders, names in os.walk(trash):
            folders[:] = [f for f in folders if not osdep.is_link(os.path.join(here, f))]
            for file in names:
                path = os.path.join(here, file)
                if file.lower().endswith((".md", ".mdx")) and not osdep.is_link(path):
                    seen += 1
                    if seen > MAX_TRASH_FILES:
                        return None
                    blobs.append(_text(path))
    return b"\n".join(blobs)


def _drafts(project) -> list[bytes]:
    """The unsaved texts of local/wiki-drafts (bounded): a name written there is still wanted."""
    folder, out = project.local / "wiki-drafts", []
    if not folder.is_dir() or folder.is_symlink():
        return out
    try:
        with os.scandir(folder) as scan:
            for e in scan:
                if e.name.endswith(".json") and e.is_file(follow_symlinks=False) and len(out) < MAX_DRAFT_FILES:
                    out.append(_text(e.path))
    except OSError:
        pass
    return out


def _recent(entry: os.DirEntry) -> bool:
    try:
        return time.time() - entry.stat(follow_symlinks=False).st_mtime < RECENT
    except OSError:
        return True


def unused(project) -> list[str]:
    """Pictures and documents no page and no trashed page mentions by name (any mention keeps one)."""
    with wiki.lock(project):
        names = sorted(e.name for e in _entries(_folder(project, False)) if not _recent(e))
        if not names:
            return []
        text = _mentions(project)
        if text is None:
            return []
        text += b"\n" + b"\n".join(_drafts(project))  # drafts hold names as JSON text: ascii names survive
        return [n for n in names if _named(n) not in text]


def unused_summary(project) -> dict:
    """{"count", "bytes"} of the pictures `unused` names."""
    names = set(unused(project))
    entries = [e for e in _entries(_folder(project, False)) if e.name in names]
    return {"count": len(entries), "bytes": sum(_size(e) for e in entries)}


# --- erasing an original (design wiki image edit §5) ------------------------------------------------
#
# The one permanent delete of a picture. A person asks for it when an edited picture replaces the
# original on a page. It happens only once (a) that page, as saved, holds the new picture and not the
# old one (`armed`), and (b) no page, trashed page or draft mentions the old name any more. Whatever
# cannot be read counts as mentioning it. Versions in `local/wiki-history/` are text only: they do
# not keep the picture, and one brought back shows it as a broken picture.

def retired(project) -> list[dict]:
    """The list as stored, read as untrusted: anything that is not an item of it is left out."""
    data = wiki.read_json(project.local / RETIRED)
    items = data.get("items") if data.get("version") == 1 else None
    out = []
    for item in items[:MAX_RETIRED] if isinstance(items, list) else []:
        if (isinstance(item, dict) and all(isinstance(item.get(k), str) for k in ("name", "by", "path", "at"))
                and NAME.fullmatch(item["name"]) and NAME.fullmatch(item["by"]) and item["name"] != item["by"]):
            out.append({k: item[k] for k in ("name", "by", "path", "at")} | {"armed": item.get("armed") is True})
    return out


def _keep_retired(project, items: list[dict]) -> None:
    from .wiki_fs import write_private  # wiki_fs imports this module

    write_private(project.local / RETIRED, json.dumps({"version": 1, "items": items}, ensure_ascii=False))


def _unretire(project, name: str) -> None:
    items = retired(project)
    if any(i["name"] == name for i in items):
        _keep_retired(project, [i for i in items if i["name"] != name])


def cancel(project, name: str) -> dict:
    """The person keeps the original after all."""
    with wiki.lock(project):
        _unretire(project, name)
    return {}


def _replaced(project, item: dict) -> bool:
    """Whether the page the person edited holds the new picture, and not the old one, in its file."""
    try:
        raw = wiki.find(project, item["path"]).raw
    except (wiki.WikiError, OSError):
        return False
    return _named(item["by"]) in raw and _named(item["name"]) not in raw


def retire(project, name, by, path) -> None:
    """Remember that `name` is to be erased: `by` has taken its place on the page `path`."""
    with wiki.lock(project):
        held = {e.name for e in _entries(_folder(project, False))}
        if not (isinstance(name, str) and isinstance(by, str) and name in held and by in held
                and NAME.fullmatch(name) and NAME.fullmatch(by)):   # pictures only: a document is never erased so
            raise wiki.NotFound(GONE)
        if name == by:
            raise wiki.WikiError("by: 원본과 다른 그림이어야 합니다.")
        page = wiki.find(project, path)
        items = [i for i in retired(project) if i["name"] != name]
        for item in items:  # an edit of an edit: the older original waits for the newest picture
            if item["by"] == name and item["path"] == page.rel and not item["armed"]:
                item["by"] = by
        if len(items) >= MAX_RETIRED:
            raise AssetError(409, "full", TOO_MANY)
        made = {"name": name, "by": by, "path": page.rel, "at": dt.datetime.now().isoformat(timespec="seconds")}
        _keep_retired(project, [*items, made | {"armed": _replaced(project, made)}])


def page_saved(project, rel: str, before: bytes, after: bytes) -> None:
    """A save that has the old picture in the page it was taken from (an undo), or brings it into a
    page that did not have it, takes the wish to erase it back."""
    items = retired(project)
    kept = [i for i in items if not (_named(i["name"]) in after
                                     and (rel == i["path"] or _named(i["name"]) not in before))]
    if len(kept) != len(items):
        _keep_retired(project, kept)


def page_moved(project, old: str, new: str, folder: bool) -> None:
    items, changed = retired(project), False
    for item in items:
        if item["path"] == old or folder and item["path"].startswith(old + "/"):
            item["path"], changed = new + item["path"][len(old):], True
    if changed:
        _keep_retired(project, items)


def _whole(path) -> bytes | None:
    """The bytes of a file, or None when it cannot be read whole."""
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_READ + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_READ else None


def _references(project) -> list[tuple[str, str, bytes | None]]:
    """(kind, path, bytes) of everything that can name a picture: every markdown file below `wiki/`
    ("page", or "trash"), listed or not, and every draft. None for bytes: it could not be read."""
    out: list[tuple[str, str, bytes | None]] = []
    if not wiki.real_folder(project.wiki, project.root):
        return [("page", "", None)]

    def unread(error: OSError) -> None:
        out.append(("page", "", None))

    for here, folders, names in os.walk(project.wiki, onerror=unread):
        folders[:] = sorted(f for f in folders if not osdep.is_link(os.path.join(here, f)))
        for file in sorted(names):
            path = os.path.join(here, file)
            if not file.lower().endswith((".md", ".mdx")) or osdep.is_link(path):
                continue
            rel = Path(path).relative_to(project.wiki).as_posix()
            kind = "trash" if rel.startswith(".trash/") else "page"
            out.append((kind, wiki.nfc(rel), _whole(path)))
    drafts = project.local / "wiki-drafts"
    if os.path.lexists(drafts):
        try:
            with os.scandir(drafts) as scan:
                for entry in scan:
                    if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
                        data = _whole(entry.path)
                        rel = wiki.read_json(Path(entry.path)).get("rel")
                        out.append(("draft", rel if isinstance(rel, str) else "", data))
        except OSError:
            out.append(("draft", "", None))
    return out


def _holders(references, name: str, skip: str = "") -> dict:
    wanted = _named(name)
    found = {"page": [], "trash": [], "draft": []}
    for kind, rel, data in references:
        if (data is None or wanted in data) and not (skip and rel == skip and kind != "trash"):
            found[kind].append(rel)
    return found


def uses(project, name, skip: str = "") -> dict:
    """Where a picture is named, apart from the page `skip` and its own draft."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise wiki.NotFound(GONE)
    with wiki.lock(project):
        found = _holders(_references(project), name, wiki.nfc(skip))
        titles = {page.rel: page.title for page in wiki.pages(project)}
    pages = [{"path": rel, "title": titles.get(rel) or rel or "읽을 수 없는 문서"} for rel in found["page"]]
    return {"pages": pages[:MAX_SHOWN], "more": max(0, len(pages) - MAX_SHOWN), "trash": len(found["trash"]),
            "drafts": len(found["draft"])}


def _copies(project, name: str) -> list[Path]:
    """The files that hold the picture: in `assets/`, and in the trash's items of swept pictures."""
    out = [Path(e.path) for e in _entries(_folder(project, False)) if e.name == name]
    trash = project.wiki / ".trash"
    if not wiki.real_folder(trash, project.wiki):
        return out
    with os.scandir(trash) as items:
        for item in items:
            payload = Path(item.path) / "payload"
            if not item.is_dir(follow_symlinks=False) or not wiki.real_folder(payload, Path(item.path)):
                continue
            file = payload / name
            if wiki.real_file(file):
                out.append(file)
    return out


def reap(project) -> dict:
    """Erases every retired original that nothing names any more. Returns {"erased": [name],
    "held": [{"name", "pages", "more", "trash", "drafts"}], "waiting": [name]}."""
    with wiki.lock(project):
        items = retired(project)
        out: dict = {"erased": [], "held": [], "waiting": []}
        if not items:
            return out
        references, titles = None, {}
        horizon = (dt.datetime.now() - dt.timedelta(days=PENDING_DAYS)).isoformat(timespec="seconds")
        kept = []
        for item in items:
            name = item["name"]
            copies = _copies(project, name)
            if not copies:
                continue  # already gone
            item["armed"] = item["armed"] or _replaced(project, item)
            if not item["armed"]:  # the change was never saved: nothing is erased, and it is not kept for ever
                if item["at"] >= horizon:
                    kept.append(item)
                    out["waiting"].append(name)
                continue
            if references is None:  # read once, and only when there is something to erase
                references = _references(project)
                titles = {page.rel: page.title for page in wiki.pages(project)}
            found = _holders(references, name)
            if any(found.values()):
                kept.append(item)
                pages = [{"path": rel, "title": titles.get(rel) or rel or "읽을 수 없는 문서"} for rel in found["page"]]
                out["held"].append({"name": name, "pages": pages[:MAX_SHOWN], "more": max(0, len(pages) - MAX_SHOWN),
                                    "trash": len(found["trash"]), "drafts": len(found["draft"])})
                continue
            from . import share  # it builds on this module
            try:
                for file in copies:  # a link to a snapshot that embeds it ends first
                    share.forget_picture(project, file.read_bytes())
                for file in copies:
                    file.unlink(missing_ok=True)
                from . import wiki_text   # it builds on this module
                wiki_text.remove(project, name)
                out["erased"].append(name)
            except OSError:  # in use (Windows): tried again at the next save
                kept.append(item)
                out["held"].append({"name": name, "pages": [], "more": 0, "trash": 0, "drafts": 0})
        _keep_retired(project, kept)
        return out
