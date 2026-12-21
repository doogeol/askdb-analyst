"""Plain text of document files: .pdf (pypdf), .hwp (olefile), .hwpx and the XML of Office files.

Every input is treated as hostile: reads are bounded, parsing is linear, nothing is unpacked to
disk and nothing inside a file is run. pypdf and olefile are optional and imported only when used.
"""
from __future__ import annotations

import codecs
import html
import importlib
import logging
import re
import sys
import time
import zipfile
import zlib
from array import array
from contextlib import contextmanager, nullcontext
from importlib.util import find_spec
from pathlib import Path

FORMATS = {".pdf", ".hwp", ".hwpx"}
PACKAGES = {".pdf": ("pypdf", "PDF를 읽으려면 pypdf 패키지가 필요합니다 (설치 승인 필요)"),
            ".hwp": ("olefile", "한글(.hwp)을 읽으려면 olefile 패키지가 필요합니다 (설치 승인 필요)")}
MAX_BYTES = 50_000_000  # unpacked from one file
MAX_CHARS = 5_000_000  # text kept per document
MAX_ENTRIES, MAX_SECTIONS, MAX_PAGES, MAX_DEPTH = 10_000, 1000, 2000, 20
TIMEOUT = 60.0  # seconds per file, checked between pages, sections and paragraphs
CUT = "본문 잘림"
ENCRYPTED = "암호화/보안 문서: DRM 또는 비밀번호로 잠겨 건너뜀"
LOCKED = LOCKED_PDF = LOCKED_HWP = ENCRYPTED
NOT_HWP = "한글(hwp) 형식이 아닙니다"
TAG = re.compile(r"(/?)(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)")
UNMAPPED = re.compile(r"[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f-�]")


class Unreadable(Exception):
    """str() is the Korean reason shown to the user."""


def available() -> dict[str, bool]:
    return {suffix[1:]: find_spec(module) is not None for suffix, (module, _) in PACKAGES.items()}


def deadline():
    """A check to call between units of work; no signals or threads, so it works on every OS."""
    end = time.monotonic() + TIMEOUT

    def check(*_) -> None:
        if time.monotonic() > end:
            raise Unreadable(f"시간 초과({TIMEOUT:g}초)")

    return check


OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# First bytes of other well known formats: a file renamed from one of these is not an encrypted one.
KNOWN = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", OLE, b"%PDF", b"MZ", b"\x7fELF", b"\x89PNG",
         b"\xff\xd8\xff", b"GIF8", b"\x1f\x8b")
BOMS = (b"\xff\xfe", b"\xfe\xff")
ZIP_BASED = {".docx", ".docm", ".pptx", ".pptm", ".xlsx", ".xlsm", ".hwpx"}
LEGACY = {".doc", ".xls", ".ppt", ".hwp", ".msg"}
SQLITE = {".sqlite", ".sqlite3", ".db"}
PACKAGE_MARK = "EncryptedPackage".encode("utf-16-le")
PROBE = 65536
TEXTUAL: set[str] = set()  # filled by ingest, which knows the text extensions


def binary(head: bytes) -> bool:
    """Bytes that are no text in UTF-8, UTF-16 or CP949. A few stray bytes are not enough."""
    if head.startswith(BOMS):
        return False
    if b"\0" in head:
        return True
    for encoding in ("utf-8", "cp949"):
        try:
            codecs.getincrementaldecoder(encoding)().decode(head)  # a character cut at the end is fine
            return False
        except UnicodeDecodeError:
            pass
    text = head.decode("utf-8", "replace")
    odd = sum(c == "\ufffd" or c < " " and c not in "\t\n\r\f\x1b" for c in text)
    return odd > max(8, len(text) * 0.1)


def holds(path: Path, mark: bytes) -> bool:
    """Whether the first MAX_BYTES of a file contain `mark`."""
    tail, left = b"", MAX_BYTES
    with path.open("rb") as handle:
        while left > 0 and (piece := handle.read(1 << 20)):
            if mark in tail + piece:
                return True
            tail, left = piece[-len(mark):], left - len(piece)
    return False


def legacy_locked(path: Path, suffix: str) -> bool:
    """Password protection that a .doc, .xls or .ppt records inside itself."""
    try:
        import olefile

        with olefile.OleFileIO(str(path)) as ole:
            if suffix == ".doc" and ole.exists("WordDocument"):
                head = ole.openstream("WordDocument").read(12)
                return len(head) == 12 and bool(head[11] & 1)  # fEncrypted of the FIB
            if suffix == ".ppt":
                return ole.exists("EncryptedSummary")
            if suffix == ".xls" and ole.exists("Workbook"):
                data, at = ole.openstream("Workbook").read(PROBE), 0
                for _ in range(100):  # FILEPASS is among the first records
                    if data[at:at + 2] == b"\x2f\x00":
                        return True
                    at += 4 + int.from_bytes(data[at + 2:at + 4], "little")
    except Exception:  # no olefile, or damaged: the reader of the file reports it
        pass
    return False


def locked(path: Path, suffix: str, head: bytes | None = None) -> str | None:
    """ENCRYPTED when a file of this extension is encrypted (DRM or password), judged before any
    parsing. Company DRM headers are not known, so the main rule is that the first bytes do not
    fit the extension. Nothing is ever decrypted. `head`: the first PROBE bytes, already read."""
    if head is None:
        with path.open("rb") as handle:
            head = handle.read(PROBE)
    head = head[:PROBE]
    if not head:
        return None
    if suffix in ZIP_BASED:
        if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            try:
                with zipfile.ZipFile(path) as archive:
                    return ENCRYPTED if any(i.flag_bits & 1 for i in archive.infolist()) else None
            except Exception:  # damaged: its reader says so
                return None
        if head.startswith(OLE):  # an encrypted Office file, or an old one under a new name
            return ENCRYPTED if holds(path, PACKAGE_MARK) else None
        return None if head.startswith(KNOWN) else ENCRYPTED
    if suffix in LEGACY:
        if head.startswith(OLE):
            return ENCRYPTED if holds(path, PACKAGE_MARK) or legacy_locked(path, suffix) else None
        # Old extensions often hold text: HTML or XML exports, RTF, HWP 3.
        plain = head.startswith((*KNOWN, b"{\\rtf", b"HWP Document File")) or not binary(head)
        return None if plain else ENCRYPTED
    if suffix == ".pdf":
        return None if b"%PDF-" in head[:1029] or head.startswith(KNOWN) else ENCRYPTED
    if suffix == ".parquet":
        return None if head.startswith((b"PAR1", *KNOWN)) else ENCRYPTED
    if suffix in SQLITE:
        return None if head.startswith((b"SQLite format 3\0", *KNOWN)) else ENCRYPTED
    return ENCRYPTED if suffix in TEXTUAL and not head.startswith(KNOWN) and binary(head) else None


def tags(xml: str):
    """(closing, local_name, self_closing, text_after) per tag. Linear: one split, one anchored match per piece."""
    for piece in xml.split("<")[1:]:
        tag, found, text = piece.partition(">")
        if not found:
            return  # unterminated tag: stop
        m = TAG.match(tag)
        if m:  # comments, <?xml …?>, <!…> are skipped
            yield m[1] == "/", m[2], tag.endswith("/"), text


def office_lines(xml: str) -> list[str]:
    """Text of w:t / a:t runs; </…:p> ends a line; tab -> \t, br/cr -> \n; entities unescaped."""
    lines, line, inside = [], [], False
    for closing, name, empty, text in tags(xml):
        if name == "t":
            inside = not closing and not empty
        elif not closing and name == "tab":
            line.append("\t")
        elif not closing and name in ("br", "cr"):
            line.append("\n")
        elif closing and name == "p":
            lines.append(html.unescape("".join(line)))
            line = []
        if inside:
            line.append(text)
    if line:
        lines.append(html.unescape("".join(line)))
    return lines


def open_zip(path: Path) -> zipfile.ZipFile:
    archive = zipfile.ZipFile(path)
    if len(archive.infolist()) > MAX_ENTRIES:
        archive.close()
        raise Unreadable("압축 파일 안의 항목이 너무 많습니다")
    return archive


def zip_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, budget: int) -> bytes:
    """At most budget + 1 bytes of a member (the extra byte tells the caller it was cut)."""
    if info.flag_bits & 1:
        raise Unreadable(LOCKED)
    # zipfile cannot bound the memory used while expanding bzip2 or lzma.
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise Unreadable("지원하지 않는 압축 방식입니다")
    with archive.open(info) as member:
        return member.read(budget + 1)


def hwpx_lines(xml: str, check) -> list[str]:
    """One line per paragraph; a table row is `cell | cell`, a nested table folds into its cell."""
    lines: list[str] = []
    para: list[str] = []
    tables: list[tuple[list, list, list]] = []  # (cells of the row, paragraphs of the cell, rows)
    inside, deeper = False, 0

    def end_paragraph() -> None:
        check()
        text = "".join(para).strip()
        para.clear()
        if text:
            (tables[-1][1] if tables else lines).append(text)

    def end_cell() -> None:
        end_paragraph()
        cells, cell, _ = tables[-1]
        cells.append(" / ".join(cell))
        cell.clear()

    def end_row() -> None:
        cells, _, rows = tables[-1]
        if cells:
            (rows if len(tables) > 1 else lines).append(" | ".join(cells))
            cells.clear()

    def end_table() -> None:
        end_paragraph()
        if tables[-1][1]:  # cut off inside a cell
            end_cell()
        end_row()
        rows = tables.pop()[2]
        if tables and rows:
            tables[-1][1].append(" ; ".join(rows))

    for closing, name, empty, text in tags(xml):
        if name == "t":
            inside = not closing and not empty
        elif name == "tab" and not closing:
            para.append("\t")
        elif name == "lineBreak" and not closing:
            para.append(" ")
        elif name == "p" and closing:
            end_paragraph()
        elif name == "tbl" and not empty:
            if closing and deeper:
                deeper -= 1
            elif closing and tables:
                end_table()
            elif not closing and len(tables) >= MAX_DEPTH:
                deeper += 1
            elif not closing:
                end_paragraph()
                tables.append(([], [], []))
        elif name == "tc" and closing and tables and not deeper:
            end_cell()
        elif name == "tr" and closing and tables and not deeper:
            end_row()
        if inside and text:
            para.append(html.unescape(text))
    while tables:
        end_table()
    end_paragraph()
    return lines


def hwpx_text(path: Path, check) -> tuple[str, list[str]]:
    with open_zip(path) as archive:
        entries = archive.infolist()
        sections = sorted(((int(found[1]), info) for info in entries
                           if (found := re.fullmatch(r"Contents/section([0-9]{1,9})\.xml", info.filename))),
                          key=lambda section: section[0])
        if not sections or sections[0][0] != 0:
            raise Unreadable("HWPX 형식이 아닙니다")
        if any(info.flag_bits & 1 for info in entries) or any(
                info.filename == "META-INF/manifest.xml"
                and b"encryption-data" in zip_member(archive, info, MAX_BYTES) for info in entries):
            raise Unreadable(LOCKED)
        lines: list[str] = []
        notes = [f"{MAX_SECTIONS}개 구역까지만 읽었습니다"] if len(sections) > MAX_SECTIONS else []
        left, chars = MAX_BYTES, 0
        for _, info in sections[:MAX_SECTIONS]:
            check()
            if left <= 0 or chars > MAX_CHARS:
                notes.append(CUT)
                break
            data = zip_member(archive, info, left)
            if len(data) > left:
                notes.append(CUT)
            xml = data[:left].decode("utf-8-sig", "replace").lstrip()
            left -= len(data)
            if not xml.startswith("<"):
                raise Unreadable(LOCKED)
            found = hwpx_lines(xml, check)
            chars += sum(map(len, found))
            lines += found
    return "\n".join(lines), notes


def hwp_paragraph(raw: bytes) -> str:
    """Text of one HWPTAG_PARA_TEXT record: UTF-16LE code units with embedded controls."""
    units, out = array("H", raw[:len(raw) // 2 * 2]), array("H")
    if sys.byteorder == "big":
        units.byteswap()
    at = 0
    while at < len(units):
        unit = units[at]
        if unit >= 32:
            out.append(unit)
        elif unit in (10, 13):
            out.append(10)
        elif unit in (30, 31):
            out.append(32)
        elif not (unit == 0 or 24 <= unit <= 29):  # a control that occupies 8 units
            if unit == 9:
                out.append(9)
            at += 7
        at += 1
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes().decode("utf-16-le", "replace")


def hwp_paragraphs(data: bytes, check):
    at, end = 0, len(data)
    while at + 4 <= end:
        check()
        header = int.from_bytes(data[at:at + 4], "little")
        at += 4
        size = header >> 20
        if size == 0xFFF:  # the real size follows
            if at + 4 > end:
                return
            size = int.from_bytes(data[at:at + 4], "little")
            at += 4
        if size > end - at:
            return
        if header & 0x3FF == 67:  # HWPTAG_PARA_TEXT
            yield hwp_paragraph(data[at:at + size]).rstrip("\n")
        at += size


def hwp_text(path: Path, check) -> tuple[str, list[str]]:
    import olefile

    if not olefile.isOleFile(str(path)):
        raise Unreadable(NOT_HWP)
    ole = olefile.OleFileIO(str(path))
    try:
        header = ole.openstream("FileHeader").read(256) if ole.exists("FileHeader") else b""
        if len(header) < 40 or not header.startswith(b"HWP Document File") or header[35] != 5:
            raise Unreadable(NOT_HWP)
        flags = int.from_bytes(header[36:40], "little")
        if flags & (1 << 1 | 1 << 4 | 1 << 8 | 1 << 10):  # password, DRM, certificate
            raise Unreadable(LOCKED_HWP)
        if flags & 1 << 2:  # 배포용: the body is encrypted, only the preview is plain
            if not ole.exists("PrvText"):
                raise Unreadable(LOCKED_HWP)
            preview = ole.openstream("PrvText").read(MAX_BYTES).decode("utf-16-le", "replace")
            return preview.replace("\r\n", "\n"), [
                "배포용 문서라 앞부분 미리보기만 읽었습니다. 한글에서 일반 문서나 PDF로 저장하면 전체를 읽습니다."]
        lines: list[str] = []
        notes: list[str] = []
        left, packed, chars = MAX_BYTES, 0, 0
        for number in range(MAX_SECTIONS + 1):
            name = f"BodyText/Section{number}"
            if not ole.exists(name):
                break
            check()
            if number == MAX_SECTIONS:
                notes.append(f"{MAX_SECTIONS}개 구역까지만 읽었습니다")
                break
            if left <= 0 or packed > MAX_BYTES or chars > MAX_CHARS:
                notes.append(CUT)
                break
            data = ole.openstream(name).read(MAX_BYTES + 1)
            packed += len(data)
            if flags & 1:  # raw deflate; `left` is above 0, as 0 would mean unlimited
                inflater = zlib.decompressobj(-15)
                data = inflater.decompress(data, left)
                cut = len(data) >= left and not inflater.eof
            else:
                data, cut = data[:left], len(data) > left
            if cut:
                notes.append(CUT)
            left -= len(data)
            for line in hwp_paragraphs(data, check):
                if line.strip():
                    lines.append(line)
                    chars += len(line)
        if not ole.exists("BodyText/Section0"):
            raise Unreadable(NOT_HWP)
        return "\n".join(lines), notes
    finally:
        ole.close()


@contextmanager
def pdf_reader(path: Path):
    """An open pypdf reader under the limits every PDF read here keeps: bounded decompression, no
    external program. Raises Unreadable for a locked file. The one place a PdfReader is made."""
    import pypdf

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # broken files warn once per object
    limits = getattr(pypdf, "apply_configuration", None)
    names = ("zlib", "lzw", "run_length", "array_based_stream", "jbig2", "brotli")
    with limits(jbig2dec_binary=None,  # never run an external program
                **{f"{name}_maximum_output_length": MAX_BYTES for name in names}
                ) if limits else nullcontext():
        try:
            reader = pypdf.PdfReader(path, strict=False)
            if reader.is_encrypted and not reader.decrypt(""):  # "" opens print-restricted files
                raise Unreadable(LOCKED_PDF)
            len(reader.pages)
        except Exception as exc:  # AES without `cryptography`, or a password after all
            if type(exc).__name__ in ("DependencyError", "FileNotDecryptedError", "WrongPasswordError",
                                      "NotImplementedError"):  # the last: a handler other than Standard (DRM)
                raise Unreadable(LOCKED_PDF) from None
            raise
        yield reader


def pdf_text(path: Path, check, step=None) -> tuple[str, list[str]]:
    with pdf_reader(path) as reader:
        total = len(reader.pages)
        if not total:
            raise Unreadable("페이지가 없는 PDF입니다")
        parts: list[str] = []
        read = images = failed = chars = letters = unmapped = 0
        for number in range(1, min(total, MAX_PAGES) + 1):
            check()
            if chars > MAX_CHARS:
                break
            if step:
                step(f"본문 {number}/{total}쪽")
            read += 1
            try:  # the visitor lets the deadline stop a page with a huge number of operators
                text = reader.pages[number - 1].extract_text(visitor_operand_before=check) or ""
            except Unreadable:
                raise
            except Exception:
                failed += 1
                continue
            solid = len("".join(text.split()))
            images += solid < 10
            letters += solid
            unmapped += len(UNMAPPED.findall(text))
            if solid:
                parts.append(f"## {number}쪽\n{text}")
                chars += len(parts[-1])
    if images + failed == read:
        raise Unreadable("PDF의 글자를 읽지 못했습니다" if failed else
                         "스캔한(이미지) PDF라 글자가 없습니다. 글자 인식(OCR)은 지원하지 않습니다")
    if unmapped > letters * 0.3:
        raise Unreadable("글자 정보가 없는 글꼴이라 읽을 수 없습니다")
    notes = []
    if images:
        notes.append(f"{read}쪽 중 {images}쪽은 글자가 없습니다(이미지)")
    if failed:
        notes.append(f"{read}쪽 중 {failed}쪽은 읽지 못했습니다")
    if total > MAX_PAGES:
        notes.append(f"{MAX_PAGES}쪽까지만 읽었습니다")
    if read < min(total, MAX_PAGES):
        notes.append(CUT)
    return "\n".join(parts), notes


def text_of(path: Path, step=None) -> tuple[str, list[str]]:
    """(text, notes) of a .pdf, .hwp or .hwpx file; raises Unreadable."""
    suffix = path.suffix.lower()
    if suffix in PACKAGES:
        module, missing = PACKAGES[suffix]
        try:
            importlib.import_module(module)
        except ImportError:
            raise Unreadable(missing) from None
    reader = {".pdf": pdf_text, ".hwp": hwp_text, ".hwpx": hwpx_text}[suffix]
    text, notes = reader(path, deadline(), step) if step and suffix == ".pdf" else reader(path, deadline())
    # Pair up surrogates and replace lone ones: the database only takes valid Unicode.
    text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").replace("\0", "")
    if len(text) > MAX_CHARS:
        text, notes = text[:MAX_CHARS], [*notes, CUT]
    return text, list(dict.fromkeys(notes))
