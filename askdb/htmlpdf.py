"""A PDF that was converted to HTML, read like the PDF (docs/design-spec-images.md §1, piece 2).

No model, no network. What it does, in order:
  1. `strip`/`read_mhtml`: a streaming byte scan moves every base64 image out of the file into hash-named
     files (through a `Sink`) before any parser sees the page; fonts are dropped. Limits: 1 GB of file,
     20 MB per picture, 5,000 pictures.
  2. `detect`: which converter wrote it (pdf2htmlEX, poppler, Acrobat, Word, LibreOffice, a viewer-style
     page-picture-plus-text-layer, MHTML), from its markers.
  3. Coordinates (pdf2htmlEX, poppler, LibreOffice, viewer, generic) or flow (Acrobat, Word) become the
     same `specparse.Line` lists a PDF gives, and `specparse.structure` does the rest: sections, tables,
     steps, figure captions, with a PDF page per chunk. Flow HTML has no pages (page 0, no `## N쪽`).
  4. `judge`: text that is a picture, a glyph-mapped font or garbage is said so, in Korean, and is not indexed.
  5. Pictures: where each is used (page, box, caption), and for a page background the region of a figure
     caption to cut (`crop`, in picture pixels; the cutting itself is imgtools' job).
  6. Pairing with the PDF it came from, so the text is indexed once.

Nothing here was run on real converter output: the fixtures in tests/test_htmlpdf.py are written from the
converters' documented markup. A remote picture address is never fetched.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import quopri
import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from . import specparse
from .specparse import Line

BLOCK = 1 << 20
MAX_FILE = 1 << 30
MAX_PICTURE = 20 << 20
MAX_PICTURES = 5000
MAX_PAGES = 5000
MAX_STRIPPED = 256 << 20
MAX_NODES = 3_000_000
PUA = re.compile("[-\U000f0000-\U000ffffd]")
EXT = {"png": "png", "jpeg": "jpg", "jpg": "jpg", "pjpeg": "jpg", "gif": "gif", "webp": "webp", "bmp": "bmp",
       "tiff": "tif", "svg+xml": "svg", "x-ms-bmp": "bmp"}
MESSAGES = {
    "text_is_image": "이 HTML은 글자가 그림입니다. 글자 인식(OCR)으로 읽어야 하니 원본 PDF를 같이 등록하세요.",
    "glyph_mapped": "이 HTML의 글자는 글꼴 속 암호라 읽을 수 없습니다. 원본 PDF를 같이 등록하세요.",
    "garbled": "글자가 깨져 있을 수 있습니다. 원본 PDF를 같이 등록하세요.",
    "hidden_layer": "변환기가 인식한 글자입니다(틀릴 수 있음).",
}


@dataclass
class Limits:
    file: int = MAX_FILE
    picture: int = MAX_PICTURE
    pictures: int = MAX_PICTURES
    pages: int = MAX_PAGES
    block: int = BLOCK


class Capped(Exception):
    pass


# --- the hand-off of pictures (thin stub; piece 1's store takes the same two calls) -----------------

class DirSink:
    """Hash-named picture files in one folder. `commit` moves a finished temporary file in (a second
    copy of the same bytes is dropped); `head` reads the start of a stored picture."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.ext: dict[str, str] = {}

    def tmp(self) -> Path:
        return self.folder / f".tmp-{os.getpid()}-{len(self.ext)}-{os.urandom(4).hex()}"

    def commit(self, tmp: Path, sha: str, ext: str) -> None:
        target = self.folder / f"{sha}.{ext}"
        if target.exists():
            tmp.unlink(missing_ok=True)
        else:
            os.replace(tmp, target)
        self.ext[sha] = ext

    def head(self, sha: str, n: int = 65536) -> bytes:
        with open(self.folder / f"{sha}.{self.ext[sha]}", "rb") as f:
            return f.read(n)

    def add_bytes(self, data: bytes, ext: str) -> str:
        sha = hashlib.sha256(data).hexdigest()
        tmp = self.tmp()
        tmp.write_bytes(data)
        self.commit(tmp, sha, ext)
        return sha


def magic(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:2] == b"BM":
        return "bmp"
    if head[:4] in (b"II*\0", b"MM\0*"):
        return "tif"
    return None


def dims(head: bytes) -> tuple[int, int] | None:
    """(width, height) of a PNG, GIF, BMP or JPEG from its first bytes."""
    kind = magic(head)
    try:
        if kind == "png":
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if kind == "gif":
            return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
        if kind == "bmp":
            return int.from_bytes(head[18:22], "little"), abs(int.from_bytes(head[22:26], "little", signed=True))
        if kind == "jpg":
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    i += 1
                    continue
                marker = head[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(head[i + 7:i + 9], "big"), int.from_bytes(head[i + 5:i + 7], "big")
                i += 2 + int.from_bytes(head[i + 2:i + 4], "big")
    except Exception:
        return None
    return None


# --- 1. the streaming scan --------------------------------------------------------------------------

DATA_HEAD = re.compile(rb"data:([A-Za-z0-9.+/-]{1,80})((?:;[A-Za-z0-9=._+ -]{1,80}){0,5}),", re.I)
NOT_B64 = re.compile(rb"[^A-Za-z0-9+/=\s]")
HOLD = 400


@dataclass
class Picture:
    sha: str
    ext: str
    size: int
    mime: str


@dataclass
class Stripped:
    data: bytes
    pictures: dict[str, Picture] = field(default_factory=dict)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (why, mime)
    fonts: int = 0
    notes: list[str] = field(default_factory=list)
    locations: dict[str, str] = field(default_factory=dict)  # MHTML Content-Location / cid -> sha
    mhtml: bool = False


class _Writer:
    """One base64 value decoded as it streams: hash and file, or only counted once over the limit."""

    def __init__(self, sink, limit: int, keep: bool):
        self.sink, self.limit = sink, limit
        self.hash = hashlib.sha256() if keep else None
        self.size, self.rest, self.over = 0, b"", False
        self.tmp = sink.tmp() if keep else None
        self.file = open(self.tmp, "wb") if keep else None
        self.head = b""

    def feed(self, chunk: bytes) -> None:
        chunk = self.rest + chunk.translate(None, b" \t\r\n")
        cut = len(chunk) // 4 * 4
        chunk, self.rest = chunk[:cut], chunk[cut:]
        if chunk:
            try:
                raw = base64.b64decode(chunk)
            except (binascii.Error, ValueError):
                raw = b""
            self.size += len(raw)
            if self.size > self.limit:
                self.over = True
            if self.file and not self.over:
                if len(self.head) < 65536:
                    self.head += raw[:65536 - len(self.head)]
                self.hash.update(raw)
                self.file.write(raw)
            elif self.file:
                self.abort()

    def abort(self) -> None:
        if self.file:
            self.file.close()
            Path(self.tmp).unlink(missing_ok=True)
            self.file = None

    def finish(self) -> str | None:
        if self.rest:
            self.feed(b"=" * (-len(self.rest) % 4))
        if not self.file or self.over:
            self.abort()
            return None
        self.file.close()
        self.file = None
        if not self.size:
            Path(self.tmp).unlink(missing_ok=True)
            return None
        return self.hash.hexdigest()


class _Strip:
    def __init__(self, sink, limits: Limits):
        self.sink, self.limits = sink, limits
        self.out = bytearray()
        self.result = Stripped(b"")
        self.buf = b""
        self.writer: _Writer | None = None
        self.mime, self.kind, self.font = "", "", False

    def feed(self, block: bytes, last: bool = False) -> None:
        self.buf += block
        while True:
            if self.writer:
                match = NOT_B64.search(self.buf)
                end = match.start() if match else len(self.buf)
                self.writer.feed(self.buf[:end])
                self.buf = self.buf[end:]
                if match or last:
                    self.close_value()
                    continue
                return
            match = DATA_HEAD.search(self.buf)
            if match:
                self.out += self.buf[:match.start()]
                params = match[2].lower()
                if b"base64" in params:
                    self.open_value(match[1].decode("ascii").lower())
                    self.buf = self.buf[match.end():]
                else:
                    self.out += match[0]
                    self.buf = self.buf[match.end():]
                continue
            keep = max(len(self.buf) - HOLD, 0)
            at = self.buf.rfind(b"data:", keep)
            if at >= 0:
                keep = at
            if last:
                keep = len(self.buf)
            self.out += self.buf[:keep]
            self.buf = self.buf[keep:]
            if len(self.out) > MAX_STRIPPED:
                raise Capped("HTML이 너무 큽니다(그림을 뺀 뒤에도 256MB 초과)")
            return

    def open_value(self, mime: str) -> None:
        self.mime = mime
        kind = mime.split("/")[-1]
        is_image = mime.startswith("image/")
        self.font = mime.startswith(("font/", "application/font", "application/x-font", "application/vnd.ms-fontobject"))
        if self.font or not is_image:
            self.result.fonts += self.font
            self.writer = _Writer(self.sink, 0, False)
            self.kind = ""
            return
        keep = is_image and len(self.result.pictures) + len(self.result.skipped) < self.limits.pictures
        if is_image and not keep:
            self.result.skipped.append(("too_many", mime))
        self.writer = _Writer(self.sink, self.limits.picture, keep)
        self.kind = kind

    def close_value(self) -> None:
        writer, self.writer = self.writer, None
        mime = self.mime
        if not mime.startswith("image/"):
            self.out += b"askdb-font:" if self.font else b"askdb-skip:other"
            return
        if writer.file is None and not writer.hash:
            self.out += b"askdb-skip:too_many"
            return
        sha = writer.finish()
        if sha is None:
            if writer.over:
                self.result.skipped.append(("too_big", mime))
                self.out += b"askdb-skip:too_big"
            else:
                self.out += b"askdb-skip:empty"
            return
        ext = magic(writer.head) or EXT.get(self.kind, "bin")
        self.sink.commit(Path(writer.tmp), sha, ext)
        self.result.pictures.setdefault(sha, Picture(sha, ext, writer.size, mime))
        self.out += f"askdb-img:{sha}".encode()


def strip(path: Path, sink, limits: Limits | None = None, check=None) -> Stripped:
    """The file with every base64 picture moved to the sink and every font dropped. A file over the
    limit is read to the limit only (a note says so)."""
    limits = limits or Limits()
    scan = _Strip(sink, limits)
    read = 0
    with open(path, "rb") as f:
        while True:
            if check:
                check()
            block = f.read(limits.block)
            if not block:
                break
            read += len(block)
            if read > limits.file:
                scan.result.notes.append("파일이 1GB를 넘어 앞부분만 읽었습니다")
                break
            scan.feed(block)
    scan.feed(b"", last=True)
    scan.result.data = bytes(scan.out)
    return scan.result


# MHTML ----------------------------------------------------------------------------------------------

def _headers(lines: list[bytes]) -> dict[str, str]:
    out, key = {}, None
    for raw in lines:
        text = raw.decode("latin-1").rstrip("\r\n")
        if text[:1] in " \t" and key:
            out[key] += " " + text.strip()
        elif ":" in text:
            key, _, value = text.partition(":")
            key = key.strip().lower()
            out[key] = value.strip()
    return out


def _param(value: str, name: str) -> str | None:
    found = re.search(rf'{name}\s*=\s*"?([^";]+)"?', value, re.I)
    return found[1].strip() if found else None


def read_mhtml(path: Path, sink, limits: Limits | None = None, check=None) -> Stripped:
    """The main HTML part of a .mht with its picture parts moved to the sink (streamed line by line)."""
    limits = limits or Limits()
    result = Stripped(b"", mhtml=True)
    html = bytearray()
    with open(path, "rb") as f:
        top: list[bytes] = []
        while True:
            line = f.readline(65536)
            if not line or not line.strip():
                break
            top.append(line)
        head = _headers(top)
        boundary = _param(head.get("content-type", ""), "boundary")
        if not boundary:
            result.notes.append("MHTML 경계를 찾지 못했습니다")
            return result
        mark, endmark = b"--" + boundary.encode(), b"--" + boundary.encode() + b"--"
        line = f.readline(1 << 20)
        total = 0
        while line:
            if check:
                check()
            if line.rstrip(b"\r\n") != mark:
                line = f.readline(1 << 20)
                continue
            part = []
            while True:
                line = f.readline(65536)
                if not line or not line.strip():
                    break
                part.append(line)
            ph = _headers(part)
            ctype = ph.get("content-type", "text/plain").split(";")[0].strip().lower()
            enc = ph.get("content-transfer-encoding", "7bit").strip().lower()
            where = ph.get("content-location", "").strip()
            cid = ph.get("content-id", "").strip().strip("<>")
            image = ctype.startswith("image/")
            main = ctype in ("text/html", "application/xhtml+xml") and not html
            writer = None
            if image and enc == "base64" and len(result.pictures) < limits.pictures:
                writer = _Writer(sink, limits.picture, True)
            body = bytearray()
            line = f.readline(1 << 20)
            while line:
                stripped = line.rstrip(b"\r\n")
                if stripped == mark or stripped == endmark:
                    break
                total += len(line)
                if total > limits.file:
                    result.notes.append("파일이 1GB를 넘어 앞부분만 읽었습니다")
                    line = b""
                    break
                if writer:
                    writer.feed(stripped)
                elif main:
                    body += line
                    if len(body) > MAX_STRIPPED:
                        raise Capped("HTML이 너무 큽니다")
                line = f.readline(1 << 20)
            if writer:
                sha = writer.finish()
                if sha:
                    ext = magic(writer.head) or EXT.get(ctype.split("/")[-1], "bin")
                    sink.commit(Path(writer.tmp), sha, ext)
                    result.pictures.setdefault(sha, Picture(sha, ext, writer.size, ctype))
                    for key in (where, f"cid:{cid}" if cid else ""):
                        if key:
                            result.locations[key] = sha
                elif writer.over:
                    result.skipped.append(("too_big", ctype))
            elif image:
                result.skipped.append(("too_many", ctype))
            elif main:
                raw = bytes(body)
                if enc == "quoted-printable":
                    raw = quopri.decodestring(raw)
                elif enc == "base64":
                    raw = base64.b64decode(raw.translate(None, b" \t\r\n"), validate=False)
                charset = _param(ph.get("content-type", ""), "charset") or "utf-8"
                try:
                    raw.decode(charset)
                except (LookupError, UnicodeError):
                    charset = "utf-8"
                html += raw.decode(charset, "replace").encode("utf-8")
                result.locations.setdefault("", where)
            if line.rstrip(b"\r\n") == endmark:
                break
    result.data = bytes(html)
    return result


# --- 2. the tree and the style -----------------------------------------------------------------------

VOID = {"br", "img", "hr", "meta", "link", "input", "col", "base", "area", "wbr", "source", "param"}


class N:
    __slots__ = ("tag", "attrs", "kids", "parent", "classes")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent
        self.classes = tuple(attrs.get("class", "").split())


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = N("#root", {}, None)
        self.stack = [self.root]
        self.css: list[str] = []
        self.count = 0
        self.style = False

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > MAX_NODES:
            raise Capped("요소가 너무 많습니다")
        node = N(tag, {k: v or "" for k, v in attrs}, self.stack[-1])
        self.stack[-1].kids.append(node)
        self.style = tag == "style"
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and len(self.stack) > 1:
            self.stack.pop()

    def handle_endtag(self, tag):
        self.style = False
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if self.style:
            self.css.append(data)
        elif self.stack[-1].tag not in ("script", "style"):
            self.stack[-1].kids.append(data)


def parse_tree(html: str) -> _Tree:
    tree = _Tree()
    try:
        tree.feed(html + "\n")  # never close(): quadratic on hostile input
    except Capped:
        raise
    except Exception:
        pass
    return tree


def _strip_at(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, i = [], 0
    while True:
        at = css.find("@", i)
        if at < 0:
            out.append(css[i:])
            break
        out.append(css[i:at])
        brace, semi = css.find("{", at), css.find(";", at)
        if brace < 0 or 0 <= semi < brace:
            i = (semi if semi >= 0 else len(css)) + 1
            continue
        depth, j = 1, brace + 1
        while j < len(css) and depth:
            depth += (css[j] == "{") - (css[j] == "}")
            j += 1
        i = j
    return "".join(out)


UNIT = re.compile(r"^\s*(-?\d*\.?\d+)\s*(px|pt|em|%)?")


def px(value: str | None) -> float | None:
    found = UNIT.match(value or "")
    if not found or found[2] in ("em", "%"):
        return None
    number = float(found[1])
    return number * 4 / 3 if found[2] == "pt" else number


def _decls(text: str) -> dict[str, str]:
    out = {}
    for part in text.split(";"):
        key, _, value = part.partition(":")
        if value:
            out[key.strip().lower()] = value.strip()
    return out


class Style:
    def __init__(self, css_text: str):
        self.rules: dict[str, dict[str, str]] = {}
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", _strip_at(css_text)):
            decl = _decls(body)
            for sel in selectors.split(","):
                found = re.fullmatch(r"\s*(?:[a-z0-9]*)([.#])((?:[\w-]|\\.)+)\s*", sel)
                if found:
                    self.rules.setdefault(found[1] + found[2].replace("\\", ""), {}).update(decl)
        self.cache: dict = {}

    def of(self, node: N) -> dict[str, str]:
        key = (node.classes, node.attrs.get("id", ""), node.attrs.get("style", ""))
        got = self.cache.get(key)
        if got is None:
            got = {}
            for c in node.classes:
                got.update(self.rules.get("." + c, {}))
            if key[1]:
                got.update(self.rules.get("#" + key[1], {}))
            got.update(_decls(key[2]))
            self.cache[key] = got
        return got


def walk(node: N):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(k for k in reversed(n.kids) if isinstance(k, N))


def text_of(node: N, style: Style | None = None, fs: float = 12.0) -> tuple[str, bool]:
    """The words of an element (line breaks as \\n, wide spacer spans as one space) and whether it is bold."""
    parts: list[tuple[str, bool]] = []

    def go(n: N, bold: bool, size: float):
        st = style.of(n) if style else {}
        weight = st.get("font-weight", "")
        bold = bold or n.tag in ("b", "strong") or weight == "bold" or (weight.isdigit() and int(weight) >= 600)
        size = px(st.get("font-size")) or size
        if n.tag == "br":
            parts.append(("\n", bold))
            return
        if n.tag in ("script", "style"):
            return
        if "_" in n.classes and not any(isinstance(k, str) and k.strip() for k in n.kids):
            width = px(st.get("width")) or px(st.get("margin-left")) or 0
            parts.append((" " if width > 0.25 * size else "", bold))
            return
        for k in n.kids:
            if isinstance(k, str):
                parts.append((k.replace("\xa0", " "), bold))
            else:
                go(k, bold, size)

    go(node, False, fs)
    text = "".join(p for p, _ in parts)
    letters = sum(len(p.strip()) for p, _ in parts) or 1
    bold = sum(len(p.strip()) for p, b in parts if b) >= 0.8 * letters
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(lines).strip("\n"), bold


# --- 3. which converter ------------------------------------------------------------------------------

def detect(head: str) -> str:
    low = head.lower()
    gen = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', head, re.I)
    gen = (gen[1].lower() if gen else "")
    if "pdf2htmlex" in low[:20000] or 'id="page-container"' in low or re.search(r'class="pf[ "]', low) and "bi" in low:
        return "pdf2htmlex"
    if "pdftohtml" in low[:20000] or re.search(r'id="page\d+-div"', low):
        return "poppler"
    if "libreoffice" in gen or "openoffice" in gen:
        return "libreoffice"
    if "urn:schemas-microsoft-com:office:word" in low or "ms word" in gen or "microsoft word" in gen:
        return "word"
    if "acrobat" in gen or "adobe pdf" in gen:
        return "acrobat"
    if "pagearea" in low or re.search(r'<(?:div|section)[^>]+class="[^"]*\bpage\b', low) and "<img" in low:
        return "viewer"
    return "generic"


COORDINATE = {"pdf2htmlex", "poppler", "libreoffice", "viewer"}
LABEL = re.compile(r"^(?:[ivxlcdm]{1,6}|\d{1,4}(?:-\d{1,4})?|[A-Z]-\d{1,4})$", re.I)


@dataclass
class ImgRef:
    src: str
    alt: str = ""
    x: float = 0.0  # px, from the page's top left
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    caption: str = ""
    anchor: int = -1  # flow: the number of lines before it


@dataclass
class RawPage:
    number: int
    width: float
    height: float
    scale: float
    lines: list[Line] = field(default_factory=list)
    images: list[ImgRef] = field(default_factory=list)
    hidden: int = 0
    chars: int = 0
    pua: int = 0
    label: str = ""


def _scale(w: float, h: float) -> float:
    if w and h:
        ratio = w / h
        if abs(ratio - 8.5 / 11) < 0.02:
            return 612 / w
        if abs(ratio - 210 / 297) < 0.02:
            return 595.3 / w
    return 0.75


def _rows(pieces, number: int) -> list[Line]:
    """pieces (x, y up, text, size, bold) -> lines, as specparse._page_lines does."""
    pieces.sort(key=lambda p: (-p[1], p[0]))
    rows: list[list] = []
    for piece in pieces:
        if rows and abs(rows[-1][0] - piece[1]) <= max(2.0, 0.3 * piece[3]):
            rows[-1][1].append(piece)
        else:
            rows.append([piece[1], [piece]])
    lines = []
    for y, row in rows:
        row.sort(key=lambda p: p[0])
        spans: list[list] = []
        for x, _, text, size, bold in row:
            if spans:
                last = spans[-1]
                end = last[0] + last[4] * 0.5 * last[2]
                if x - end < last[2] * 1.0:
                    last[1] = f"{last[1]} {text}"
                    last[4] += len(text) + 1
                    last[3] = last[3] and bold
                    continue
            spans.append([x, text, size, bold, len(text)])
        lines.append(Line(number, y, [s[:4] for s in spans]))
    return lines


def _hidden(st: dict[str, str]) -> bool:
    color = st.get("color", "").replace(" ", "").lower()
    return st.get("opacity", "") in ("0", "0.0") or color == "transparent" or color.endswith(",0)")


def _page_nodes(root: N, style: Style, kind: str) -> list[N]:
    if kind == "pdf2htmlex":
        return [n for n in walk(root) if "pf" in n.classes]
    if kind == "poppler":
        return [n for n in walk(root) if re.fullmatch(r"page\d+-div", n.attrs.get("id", ""))]
    found = []
    for n in walk(root):
        if n.tag in ("script", "style", "head"):
            continue
        tokens = " ".join(n.classes).lower()
        if (re.search(r"\bpagearea\b|\bpage\b|(?:^|\s)pg\d*\b", tokens) or n.attrs.get("title") == "page"
                or re.fullmatch(r"page[-_]?\d+", n.attrs.get("id", ""))):
            if not any(p is n for p in found):
                found.append(n)
    outer = [n for n in found if not any(a in found for a in _ancestors(n))]
    return outer


def _ancestors(n: N):
    while n.parent:
        n = n.parent
        yield n


def _coordinate_pages(tree: _Tree, style: Style, kind: str) -> list[RawPage]:
    nodes = _page_nodes(tree.root, style, kind)
    pages = []
    for number, page in enumerate(nodes[:MAX_PAGES], 1):
        st = style.of(page)
        w, h = px(st.get("width")), px(st.get("height"))
        for k in page.kids:  # pdf2htmlEX: the size may sit on .pc
            if isinstance(k, N) and (not w or not h):
                ks = style.of(k)
                w, h = w or px(ks.get("width")), h or px(ks.get("height"))
        w, h = w or px(page.attrs.get("width")) or 892.0, h or px(page.attrs.get("height")) or 1262.0
        s = _scale(w, h)
        raw = RawPage(number, w, h, s)
        pieces = []
        stack = [(k, False, 12.0, 0.0, 0.0) for k in reversed(page.kids) if isinstance(k, N)]
        while stack:
            n, hide, fs, ox, oy = stack.pop()
            if n.tag in ("script", "style"):
                continue
            st = style.of(n)
            hide = hide or _hidden(st)
            fs = px(st.get("font-size")) or fs
            left, top, bottom = px(st.get("left")), px(st.get("top")), px(st.get("bottom"))
            absolute = st.get("position") == "absolute"
            if n.tag == "img":
                src = n.attrs.get("src", "")
                iw = px(st.get("width")) or px(n.attrs.get("width")) or 0.0
                ih = px(st.get("height")) or px(n.attrs.get("height")) or 0.0
                x = (left or 0.0) + ox
                y = (h - (bottom or 0.0) - ih) if bottom is not None and top is None else (top or 0.0) + oy
                raw.images.append(ImgRef(src, n.attrs.get("alt", ""), x, y, iw, ih))
                continue
            pos = left is not None or top is not None or bottom is not None
            if pos and (absolute or kind in ("poppler", "pdf2htmlex")) and n.tag not in ("html", "body") \
                    and not any(isinstance(k, N) and "_" not in k.classes and any(
                        v is not None for v in (px(style.of(k).get(a)) for a in ("left", "top", "bottom")))
                        for k in n.kids):
                text, bold = text_of(n, style, fs)
                if text.strip():
                    raw.chars += len("".join(text.split()))
                    raw.pua += len(PUA.findall(text))
                    if hide:
                        raw.hidden += 1
                    x = (left or 0.0) + ox
                    for k, part in enumerate(text.split("\n")):
                        if not part.strip():
                            continue
                        if bottom is not None and top is None:
                            up = bottom - k * fs * 1.2
                        else:
                            up = h - ((top or 0.0) + oy) - fs * 0.85 - k * fs * 1.2
                        pieces.append((x * s, up * s, part.strip(), fs * s, bold))
                    continue
            nox = ox + (left or 0.0) if pos and bottom is None else ox
            noy = oy + (top or 0.0) if pos and bottom is None else oy
            stack.extend((k, hide, fs, nox, noy) for k in reversed(n.kids) if isinstance(k, N))
        raw.lines = _rows(pieces, number)
        raw.label = _label(raw)
        pages.append(raw)
    return pages


def _label(page: RawPage) -> str:
    height = page.height * page.scale
    cands = [ln for ln in page.lines if len(ln.spans) == 1 and LABEL.match(ln.text)
             and (ln.y < height * specparse.BAND or ln.y > height * (1 - specparse.BAND))]
    cands.sort(key=lambda ln: ln.y)
    return cands[0].text if cands else ""


def _outline(root: N, page_ids: dict[str, int]) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    box = next((n for n in walk(root) if n.attrs.get("id") == "outline"), None)
    if box is None:
        return out

    def go(n: N, depth: int) -> None:
        for k in n.kids:
            if not isinstance(k, N):
                continue
            if k.tag == "a":
                title = " ".join("".join(t for t in _strs(k)).split())
                page = page_ids.get(k.attrs.get("href", "").lstrip("#"))
                if title and page is not None:
                    out.append((title, page, depth))
            else:
                go(k, depth + (k.tag == "ul"))

    go(box, -1)
    return out


def _strs(n: N):
    for k in n.kids:
        if isinstance(k, str):
            yield k
        else:
            yield from _strs(k)


# flow ----------------------------------------------------------------------------------------------

HEADING_SIZE = {"h1": 20.0, "h2": 16.0, "h3": 14.0, "h4": 12.0, "h5": 11.0, "h6": 11.0}
COLUMN_X = 140.0


def _expand(table: N) -> list[list[tuple[str, bool]]]:
    """A <table> as a full grid: merged cells repeat their text (colspan, rowspan)."""
    grid: list[list[tuple[str, bool]]] = []
    carry: dict[tuple[int, int], tuple[str, bool]] = {}
    rows = [n for n in walk(table) if n.tag == "tr"][:5000]
    for r, tr in enumerate(rows):
        row: list[tuple[str, bool]] = []
        c = 0
        for cell in (k for k in tr.kids if isinstance(k, N) and k.tag in ("td", "th")):
            while (r, c) in carry:
                row.append(carry.pop((r, c)))
                c += 1
            text, _ = text_of(cell)
            item = (" ".join(text.split()), cell.tag == "th")
            try:
                cs, rs = max(int(cell.attrs.get("colspan", 1) or 1), 1), max(int(cell.attrs.get("rowspan", 1) or 1), 1)
            except ValueError:
                cs = rs = 1
            for dc in range(min(cs, 40)):
                row.append(item)
                for dr in range(1, min(rs, 200)):
                    carry[(r + dr, c + dc)] = item
            c += min(cs, 40)
        while (r, c) in carry:
            row.append(carry.pop((r, c)))
            c += 1
        grid.append(row)
    return [g for g in grid if g]


class _Flow:
    def __init__(self, style: Style):
        self.style, self.lines, self.images, self.outline = style, [], [], []
        self.real: list[tuple[int, int]] = []  # (first, last) index into lines of a real table
        self.y = 1_000_000.0

    def add(self, spans, size=10.0, bold=False) -> None:
        self.y -= 14
        self.lines.append(Line(0, self.y, spans if spans and isinstance(spans[0], list) else [[72.0, spans, size, bold]]))

    def run(self, node: N) -> None:
        for k in node.kids:
            if isinstance(k, N):
                self.block(k)

    def block(self, n: N) -> None:
        tag = n.tag
        if tag in ("script", "style", "head", "title", "nav") or n.attrs.get("id") == "outline":
            return
        if tag in HEADING_SIZE:
            text, _ = text_of(n, self.style)
            text = " ".join(text.split())
            if text:
                self.outline.append((text, len(self.lines), int(tag[1]) - 1))
                self.add(text, HEADING_SIZE[tag], True)
            return
        if tag == "table":
            self.table(n)
            return
        if tag == "img":
            self.images.append(ImgRef(n.attrs.get("src", ""), n.attrs.get("alt", ""), anchor=len(self.lines)))
            return
        if tag in ("ol", "ul"):
            number = 0
            for li in (k for k in n.kids if isinstance(k, N) and k.tag == "li"):
                number += 1
                text, bold = text_of(li, self.style)
                for k, part in enumerate(filter(None, (x.strip() for x in text.split("\n")))):
                    self.add(f"{number}. {part}" if tag == "ol" and k == 0 else part, 10.0, bold)
                self.sub_images(li)
            return
        if tag in ("figure",):
            self.run(n)
            return
        direct = any(isinstance(k, str) and k.strip() for k in n.kids) or any(
            isinstance(k, N) and k.tag in ("span", "b", "i", "a", "strong", "em", "u", "font", "br", "sup", "sub")
            for k in n.kids)
        has_block = any(isinstance(k, N) and k.tag in ("div", "p", "table", "ul", "ol", "h1", "h2", "h3", "h4", "h5",
                                                       "h6", "figure", "section", "article", "img", "pre")
                        for k in n.kids)
        if direct and not has_block or tag in ("p", "figcaption", "pre", "caption", "li"):
            text, bold = text_of(n, self.style)
            size = 10.0
            for part in filter(None, (x.strip() for x in text.split("\n"))):
                self.add(part, size, bold)
            self.sub_images(n)
            return
        self.run(n)

    def sub_images(self, n: N) -> None:
        for k in n.kids:
            if isinstance(k, N):
                if k.tag == "img":
                    self.images.append(ImgRef(k.attrs.get("src", ""), k.attrs.get("alt", ""), anchor=len(self.lines)))
                else:
                    self.sub_images(k)

    def table(self, n: N) -> None:
        cap = next((k for k in walk(n) if k.tag == "caption"), None)
        if cap is not None:
            text, _ = text_of(cap, self.style)
            if text.strip():
                self.add(" ".join(text.split()), 10.0, False)
        grid = _expand(n)
        if not grid:
            return
        first = len(self.lines)
        for row in grid:
            spans = [[72.0 + k * COLUMN_X, text, 10.0, th] for k, (text, th) in enumerate(row) if text]
            if spans:
                self.add(spans)
        self.real.append((first, len(self.lines) - 1))


def _flow_pages(tree: _Tree, style: Style):
    body = next((n for n in walk(tree.root) if n.tag == "body"), tree.root)
    flow = _Flow(style)
    flow.run(body)
    return flow


# --- 4. the verdict ------------------------------------------------------------------------------------

ORDINARY = re.compile(r"^(?:[A-Za-z]{2,}[.,;:)]?|\(?\d[\d.,:%/-]*\)?|[가-힣]+[.,;:)]?|[A-Za-z]\d+[A-Za-z0-9_]*)$")


@dataclass
class Verdict:
    kind: str
    message: str


def judge(pages: list[RawPage], covering: set[int], tokens: list[str], flow_pictures: int = 0) -> Verdict | None:
    chars = sum(p.chars for p in pages)
    if chars and sum(p.pua for p in pages) > 0.2 * chars:
        return Verdict("glyph_mapped", MESSAGES["glyph_mapped"])
    if covering:
        poor = [p for p in pages if p.chars < 40 and p.number in covering]
        if len(poor) >= 0.7 * len(pages):
            return Verdict("text_is_image", MESSAGES["text_is_image"])
    elif flow_pictures >= 3 and chars < 40 * flow_pictures:
        return Verdict("text_is_image", MESSAGES["text_is_image"])
    if len(tokens) >= 200:
        good = sum(bool(ORDINARY.match(t)) for t in tokens)
        if good < 0.4 * len(tokens):
            return Verdict("garbled", MESSAGES["garbled"])
    return None


# --- 5. pictures ----------------------------------------------------------------------------------------

@dataclass
class Use:
    sha: str | None
    page: int | None  # PDF page; None in a flow document
    bbox: list[float]  # fractions of the page [x0, y0, x1, y1], top left origin; [] when unknown
    shape: str  # picture | page_background | page_raster
    why: str = ""  # why there is no sha (remote, too_big ...)
    src: str = ""
    label: str = ""  # "3-5" of a Figure caption
    caption: str = ""
    labels: str = ""  # the HTML words inside the figure's region
    labels_separate: bool = False  # the words are not in the picture (background pictures)
    crop: list[int] = field(default_factory=list)  # pixels [x0, y0, x1, y1] of the picture to cut
    origin: str = "html"


UNSAFE = re.compile(r"^(?:[a-zA-Z]:|\\\\|/|\\)")
SKIPPED = {"other", "too_many", "too_big", "empty"}  # the reasons `_Writer` writes as `askdb-skip:`


class Resolver:
    def __init__(self, root: Path | None, folder: Path | None, sink, stripped: Stripped, listed, limits: Limits):
        self.root = Path(root).resolve() if root else None
        self.folder, self.sink, self.stripped, self.listed, self.limits = folder, sink, stripped, listed, limits
        self.cache: dict[str, tuple[str | None, str]] = {}
        self.count = 0

    def __call__(self, src: str) -> tuple[str | None, str]:
        """(sha, "") or (None, why): remote | unsafe | outside | missing | unlisted | not_image | too_big | too_many."""
        # The scanner's own placeholders only: a page that writes `askdb-img:<hash>` itself names no picture of its own.
        if src.startswith("askdb-img:") and src[10:] in self.stripped.pictures:
            return src[10:], ""
        if src.startswith("askdb-skip:") and src[11:] in SKIPPED:
            return None, src[11:]
        if src in self.cache:
            return self.cache[src]
        got = self.resolve(src)
        self.cache[src] = got
        return got

    def resolve(self, src: str) -> tuple[str | None, str]:
        loc = self.stripped.locations
        if src in loc:
            return loc[src], ""
        base = src.split("#")[0].split("?")[0]
        for key, sha in loc.items():
            if key and (key == base or key.rsplit("/", 1)[-1] == unquote(base).rsplit("/", 1)[-1] and base):
                return sha, ""
        raw = unquote(base.strip())
        if not raw:
            return None, "missing"
        if "\0" in raw or "\0" in base:
            return None, "unsafe"
        if raw.startswith("//") or re.match(r"^(?:https?|ftp):", raw, re.I):
            return None, "remote"
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw) and not re.match(r"^[a-zA-Z]:[\\/]", raw):
            return None, "unsafe"  # file:, data:, javascript: ...
        if UNSAFE.match(raw) or self.root is None or self.folder is None:
            return None, "unsafe"
        try:
            path = (self.folder / raw.replace("\\", "/")).resolve()
            rel = path.relative_to(self.root)
        except (OSError, ValueError, RuntimeError):
            return None, "outside"
        if not path.is_file():
            return None, "missing"
        if self.listed is not None and rel.as_posix() not in self.listed:
            return None, "unlisted"
        if self.count >= self.limits.pictures:
            return None, "too_many"
        try:
            size = path.stat().st_size
            if size > self.limits.picture:
                return None, "too_big"
            data = path.read_bytes()
        except OSError:
            return None, "missing"
        kind = magic(data[:32])
        if not kind:
            return None, "not_image"
        self.count += 1
        sha = self.sink.add_bytes(data, kind)
        self.stripped.pictures.setdefault(sha, Picture(sha, kind, size, f"image/{kind}"))
        return sha, ""


def _size_of(sha: str | None, sink) -> tuple[int, int] | None:
    if not sha:
        return None
    try:
        return dims(sink.head(sha))
    except Exception:
        return None


# --- the whole read -------------------------------------------------------------------------------------

@dataclass
class Result:
    converter: str
    parsed: specparse.Parsed | None
    uses: list[Use]
    pages: int
    verdict: Verdict | None = None
    notes: list[str] = field(default_factory=list)
    info: str = ""  # one line: what it was read as
    indexed: bool = True  # False for the HTML of a pair: only its pictures are used
    skipped: list[tuple[str, str]] = field(default_factory=list)
    pictures: dict[str, Picture] = field(default_factory=dict)
    fingerprint: set = field(default_factory=set)
    flow: bool = False


def sniff(head: bytes) -> bool:
    """A cheap look at the first bytes: does this local page need the converted-HTML reader at all?"""
    return detect(head[:300_000].decode("utf-8", "ignore")) != "generic" or b"position:absolute" in head[:300_000]


def read(path: Path, root: Path | None = None, *, sink=None, limits: Limits | None = None, check=None,
         listed=None, indexed: bool = True) -> Result | None:
    """Read a local .html/.htm/.mht(ml). None: an ordinary page (the caller reads it as it always has)."""
    from . import website

    limits = limits or Limits()
    path = Path(path)
    sink = sink or DirSink(Path(os.environ.get("TMPDIR", "/tmp")) / "askdb-img")
    mht = path.suffix.lower() in (".mht", ".mhtml")
    stripped = read_mhtml(path, sink, limits, check) if mht else strip(path, sink, limits, check)
    html, _ = website._decode(stripped.data, None)
    tree = parse_tree(html)
    style = Style("\n".join(tree.css))
    kind = detect(html[:300_000])
    resolve = Resolver(root, path.parent, sink, stripped, listed, limits)
    notes = list(stripped.notes)
    if stripped.fonts:
        notes.append(f"글꼴 {stripped.fonts}개는 읽지 않고 버렸습니다")
    if kind == "generic":
        total = sum(len("".join(t.split())) for t in _strs(tree.root))
        absolute = sum(len("".join(t.split())) for n in walk(tree.root) if style.of(n).get("position") == "absolute"
                       for t in _strs(n))
        kind = "viewer" if total and absolute >= 0.6 * total else "generic"
        if kind == "generic":
            return None
    if kind in ("acrobat", "word") or (kind not in COORDINATE):
        return _read_flow(tree, style, kind, resolve, stripped, notes, indexed, sink)
    pages = _coordinate_pages(tree, style, kind)
    if not pages:
        return None
    return _read_coordinate(tree, style, kind, pages, resolve, stripped, notes, indexed, sink)


def _tokens(lines: list[Line]) -> list[str]:
    return [t for ln in lines for t in ln.text.split()]


def _read_coordinate(tree, style, kind, pages, resolve, stripped, notes, indexed, sink) -> Result:
    page_ids = {n.attrs.get("id", ""): i for i, n in enumerate(_page_nodes(tree.root, style, kind))}
    if kind == "pdf2htmlex":  # the id is the page number in hex: both ways of naming a page work
        page_ids.update({f"pf{i + 1:x}": i for i in range(len(pages))})
    outline = _outline(tree.root, page_ids)
    uses: list[Use] = []
    covering: set[int] = set()
    for page in pages:
        for img in page.images:
            sha, why = resolve(img.src)
            full = bool(img.w and img.h and img.w >= 0.85 * page.width and img.h >= 0.85 * page.height)
            if full:
                covering.add(page.number)
                shape = "page_background" if page.chars >= 40 else "page_raster"
            else:
                shape = "picture"
            box = [round(img.x / page.width, 4), round(img.y / page.height, 4),
                   round((img.x + img.w) / page.width, 4), round((img.y + img.h) / page.height, 4)] if img.w else []
            uses.append(Use(sha, page.number, box, shape, why, "" if sha else img.src[:200], labels_separate=full and page.chars >= 40))
    judged = judge(pages, covering, _tokens([ln for p in pages for ln in p.lines]))
    hidden = sum(p.hidden for p in pages)
    lines_count = sum(len(p.lines) for p in pages) or 1
    if judged is None and covering and hidden >= 0.3 * lines_count:
        judged = Verdict("hidden_layer", MESSAGES["hidden_layer"])
    info = f"{kind} 형식 · {len(pages)}쪽 · 좌표 복원"
    parsed = None
    if judged and judged.kind != "hidden_layer":
        notes.append(judged.message)
    else:
        if judged:
            notes.append(judged.message)
        heights = [p.height * p.scale for p in pages]
        labels = [p.label or str(p.number) for p in pages]
        if not outline and len(pages) < specparse.MIN_PAGES:
            parsed = None
        else:
            parsed = specparse.structure([p.lines for p in pages], heights, outline, labels, notes)
        _attach_regions(parsed, pages, uses, sink)
    if parsed is None and not (judged and judged.kind != "hidden_layer"):
        notes.append("구조를 찾지 못했습니다")
    return Result(kind, parsed, uses, len(pages), judged, notes, info, indexed, stripped.skipped, stripped.pictures,
                  fingerprint_of_parsed(parsed) if parsed else _fingerprint(p.lines for p in pages[:10]))


def _attach_regions(parsed, pages, uses, sink) -> None:
    """A figure caption fixes the region of a background picture to cut; its HTML words are `labels`."""
    if not parsed:
        return
    by_page = {p.number: p for p in pages}
    for fig in parsed.figures:
        page = by_page.get(fig.page)
        if not page or not fig.bbox:
            continue
        bg = next((u for u in uses if u.page == fig.page and u.shape in ("page_background", "page_raster") and u.sha), None)
        wpt, hpt = page.width * page.scale, page.height * page.scale
        x0, ymin, x1, ytop = fig.bbox
        box = [max(x0 / wpt - 0.015, 0.0), max(1 - ytop / hpt - 0.015, 0.0),
               min(x1 / wpt + 0.015, 1.0), min(1 - ymin / hpt + 0.015, 1.0)]
        crop = []
        if bg:
            size = _size_of(bg.sha, sink)
            if size:
                crop = [int(box[0] * size[0]), int(box[1] * size[1]), int(box[2] * size[0] + 0.5), int(box[3] * size[1] + 0.5)]
        uses.append(Use(bg.sha if bg else None, fig.page, [round(v, 4) for v in box],
                        bg.shape if bg else "region", "" if bg else "no_picture", "", fig.label, fig.caption,
                        fig.labels, bool(bg and bg.shape == "page_background"), crop))


def _read_flow(tree, style, kind, resolve, stripped, notes, indexed, sink) -> Result | None:
    flow = _flow_pages(tree, style)
    if not flow.lines:
        return None
    uses = []
    caption_at = {}
    for img in flow.images:
        sha, why = resolve(img.src)
        around = [flow.lines[i].text for i in (img.anchor, img.anchor - 1, img.anchor + 1) if 0 <= i < len(flow.lines)]
        found = next((m for t in around if (m := specparse.FIGURE_CAPTION.match(t))), None)
        label, caption = (found[1], found[2].strip()) if found else ("", img.alt)
        uses.append(Use(sha, None, [], "picture", why, "" if sha else img.src[:200], label, caption))
        caption_at[len(uses) - 1] = label
    chars = sum(len("".join(ln.text.split())) for ln in flow.lines)
    fake = RawPage(0, 0, 0, 1, flow.lines, [], 0, chars, sum(len(PUA.findall(ln.text)) for ln in flow.lines))
    judged = judge([fake], set(), _tokens(flow.lines), len(flow.images))
    parsed, info = None, f"{kind} 형식 · 쪽 없음 · 흐름 복원"
    if judged:
        notes.append(judged.message)
    else:
        outline = [(t, 0, d) for t, _, d in flow.outline]
        parsed = specparse.structure([flow.lines], [1e9], outline, ["1"], notes, paged=False)
    if parsed:
        _retag_tables(parsed, flow)
        for use in uses:
            fig = next((f for f in parsed.figures if use.label and f.label == use.label), None)
            if fig and use.sha and fig.image_sha is None:
                fig.image_sha = use.sha
                fig.form = "raster"
    elif not judged:
        return None  # no headings: an ordinary page for the caller
    return Result(kind, parsed, uses, 0, judged, notes, info, indexed, stripped.skipped, stripped.pictures,
                  fingerprint_of_parsed(parsed) if parsed else _fingerprint([flow.lines[:400]]), flow=True)


def _retag_tables(parsed, flow: _Flow) -> None:
    """Rows that came from a real <table> make a table of method 'html' (the cells are the author's)."""
    real = {" ".join(flow.lines[i].text.split()) for a, b in flow.real for i in range(a, b + 1)}
    for table in parsed.tables:
        last = parsed.lines[table.line_to - 1] if 0 < table.line_to <= len(parsed.lines) else ""
        if " ".join(last.split()) in real:
            table.method = "html"


# --- 6. pairs ----------------------------------------------------------------------------------------------

def _words(lines) -> list[str]:
    out = []
    for ln in lines:
        out += re.findall(r"[0-9A-Za-z가-힣_]+", ln.text.lower() if hasattr(ln, "text") else str(ln).lower())
    return out


def _fingerprint(page_lines) -> set:
    """5-word shingles of the first pages (the same words from a PDF or its HTML)."""
    words = [w for lines in page_lines for w in _words(lines)]
    return {" ".join(words[i:i + 5]) for i in range(0, max(len(words) - 4, 0))}


def fingerprint_of_parsed(parsed: specparse.Parsed, pages: int = 10) -> set:
    marks = [m for m in parsed.pages if m[0] <= pages]
    end = next((m[2] for m in parsed.pages if m[0] > pages), len(parsed.lines) + 1)
    lines = [ln for ln in parsed.lines[:max(end - 1, 0)] if not specparse.PAGE_MARK.match(ln)] if marks else parsed.lines[:400]
    return _fingerprint([lines])


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


@dataclass
class Pair:
    pdf: str
    html: str
    how: str  # name | content
    score: float


def _stem(rel: str) -> str:
    p = Path(rel)
    if p.name.lower() in ("index.html", "index.htm") and p.parent.name:
        return p.parent.name.lower()
    return p.stem.lower()


def pair_up(pdfs: dict[str, dict], htmls: dict[str, dict], threshold: float = 0.8) -> list[Pair]:
    """Which converted HTML belongs to which PDF, within one registered folder. `pdfs`/`htmls` map a
    relative path to {"pages": int|None, "fingerprint": set|None}. A name pair needs the same page
    count (when both are known); a content pair needs the same page count and a shingle Jaccard of at
    least 0.8. A HTML joins at most one PDF."""
    out: list[Pair] = []
    used: set[str] = set()
    same = lambda a, b: a.get("pages") is None or b.get("pages") is None or a["pages"] == b["pages"]  # noqa: E731
    by_stem: dict[str, list[str]] = {}
    for rel in pdfs:
        by_stem.setdefault(_stem(rel), []).append(rel)
    for html, hinfo in sorted(htmls.items()):
        owners = by_stem.get(_stem(html), [])
        owners = [o for o in owners if same(pdfs[o], hinfo) and o not in {p.pdf for p in out}]
        if len(owners) == 1:
            out.append(Pair(owners[0], html, "name", 1.0))
            used.add(html)
    paired = {p.pdf for p in out}
    for html, hinfo in sorted(htmls.items()):
        if html in used or not hinfo.get("fingerprint") or hinfo.get("pages") is None:
            continue
        best = max(((jaccard(info["fingerprint"], hinfo["fingerprint"]), rel) for rel, info in pdfs.items()
                    if rel not in paired and info.get("fingerprint") and same(info, hinfo)
                    and info.get("pages") is not None), default=(0.0, ""))
        if best[0] >= threshold:
            out.append(Pair(best[1], html, "content", round(best[0], 3)))
            paired.add(best[1])
    return out


def skip_note(pair: Pair) -> str:
    return f"{Path(pair.pdf).name} 의 변환본: 그림만 사용"


def attach_figures(pdf: specparse.Parsed, uses: list[Use], page_height: float = 792.0) -> list[tuple[Use, int]]:
    """(use, index into pdf.figures) for the pictures of a paired HTML: the caption number on the same
    page, else the caption nearest by vertical position; a page with no figure caption leaves it out."""
    out = []
    for use in uses:
        if use.page is None or not use.sha:
            continue
        here = [(i, f) for i, f in enumerate(pdf.figures) if f.page == use.page]
        if not here:
            continue
        pick = next((i for i, f in here if use.label and f.label == use.label), None)
        if pick is None and use.bbox:
            mid = (use.bbox[1] + use.bbox[3]) / 2
            ranked = [(abs(1 - (f.bbox[1] + f.bbox[3]) / 2 / page_height - mid) if f.bbox else 9, i) for i, f in here]
            pick = min(ranked)[1]
        if pick is not None:
            out.append((use, pick))
    return out


# --- the pictures of an ordinary page (not a converted PDF) ------------------------------------------

MAX_PAGE_PICTURES = 300  # listed of one ordinary page
MAX_SVG = 2_000_000  # bytes of the markup of one inline <svg>
SVG_SKIP = {"script", "foreignobject", "style"}  # never written back (style: url() loads)
# HTMLParser lower-cases names; SVG's camelCase ones are put back so the markup still draws.
SVG_CASE = {n.lower(): n for n in (
    "viewBox preserveAspectRatio gradientUnits gradientTransform patternUnits patternContentUnits "
    "patternTransform clipPathUnits maskUnits maskContentUnits markerUnits markerWidth markerHeight refX refY "
    "textLength lengthAdjust startOffset stdDeviation baseFrequency numOctaves stitchTiles kernelMatrix "
    "primitiveUnits filterUnits pathLength spreadMethod tableValues xChannelSelector yChannelSelector "
    "linearGradient radialGradient clipPath textPath feGaussianBlur feOffset feBlend feColorMatrix "
    "feComposite feFlood feMerge feMergeNode feMorphology feTurbulence feDropShadow feImage feTile "
    "animateTransform animateMotion").split()}


def svg_markup(node: N, cap: int | None = None) -> bytes | None:
    """The markup of an inline <svg> subtree (tags, attributes, text), without <script>, <foreignObject>,
    <style>, on* attributes and javascript: addresses; None past `cap` bytes. Only ever stored as text."""
    from html import escape

    cap = MAX_SVG if cap is None else cap
    out: list[str] = []
    size = 0

    def put(text: str) -> bool:
        nonlocal size
        size += len(text.encode("utf-8", "replace"))
        out.append(text)
        return size <= cap

    stack: list = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, tuple):  # the end tag
            if not put(f"</{item[0]}>"):
                return None
            continue
        if isinstance(item, str):
            if not put(escape(item, quote=False)):
                return None
            continue
        if item.tag in SVG_SKIP or not re.fullmatch(r"[a-z][a-z0-9:._-]{0,80}", item.tag):
            continue
        tag = SVG_CASE.get(item.tag, item.tag)
        attrs = []
        for key, value in item.attrs.items():
            if key.startswith("on") or not re.fullmatch(r"[a-z_][a-z0-9:._-]{0,80}", key):
                continue
            if re.match(r"\s*(?:javascript|vbscript|data:text/html)", re.sub(r"[\x00-\x20]", "", value), re.I):
                continue
            attrs.append(f' {SVG_CASE.get(key, key)}="{escape(value, quote=True)}"')
        if item is node and "xmlns" not in item.attrs:
            attrs.insert(0, ' xmlns="http://www.w3.org/2000/svg"')
        if not put(f"<{tag}{''.join(attrs)}>"):
            return None
        stack.append((tag,))
        stack.extend(reversed(item.kids))
    return "".join(out).encode("utf-8", "replace")


def _figure_caption(n: N) -> str:
    for up in _ancestors(n):
        if up.tag == "figure":
            cap = next((k for k in walk(up) if k.tag == "figcaption"), None)
            return " ".join("".join(_strs(cap)).split()) if cap is not None else ""
    return ""


def page_pictures(path: Path, root: Path, sink, limits: Limits | None = None, listed=None,
                  most: int = MAX_PAGE_PICTURES) -> list[Use]:
    """The pictures an ordinary local .html/.htm shows: base64 `data:` pictures and files beside it inside
    `root` (the registered folder), and inline `<svg>` elements (their markup, see `svg_markup`). Each `Use`
    has its caption: the `<figcaption>` of its `<figure>`, else its alt/title (an svg: its <title>, else
    aria-label), with the heading it stands under. A remote address is never fetched (why='remote')."""
    from . import website

    limits = limits or Limits()
    stripped = strip(Path(path), sink, limits)
    html, _ = website._decode(stripped.data, None)
    tree = parse_tree(html)
    resolve = Resolver(root, Path(path).parent, sink, stripped, listed, limits)
    uses: list[Use] = []
    heading = ""
    for n in walk(tree.root):
        if n.tag in HEADING_SIZE:
            heading = " ".join("".join(_strs(n)).split())[:200]
            continue
        if n.tag not in ("img", "svg") or len(uses) >= most:
            continue
        if n.tag == "svg":  # inline markup: stored as text with its own sha, never drawn here
            if any(up.tag == "svg" for up in _ancestors(n)):
                continue  # inside an <svg> already listed
            data = svg_markup(n)
            sha, why, src = (sink.add_bytes(data, "svg"), "", "") if data else (None, "too_big", "<svg>")
            title = next((k for k in walk(n) if k.tag == "title"), None)
            alt = " ".join(("".join(_strs(title)) if title is not None else "").split()) \
                or " ".join(n.attrs.get("aria-label", "").split())
        else:
            src = n.attrs.get("src", "") or n.attrs.get("data-src", "")
            sha, why = resolve(src.strip())
            alt = " ".join((n.attrs.get("alt") or n.attrs.get("title") or "").split())
        caption = _figure_caption(n)
        found = re.match(r"^\s*(?:Figure|Fig\.?|그림)\s*([0-9]+(?:[-.][0-9]+)*)", caption or alt, re.I)
        text = " — ".join(p for p in (heading, caption or alt) if p)[:500]
        uses.append(Use(sha, None, [], "picture", why, "" if sha else src[:200], found[1] if found else "", text))
    return uses
