"""Outlook .msg (olefile) and .eml (standard library) mails.

A mail can be hundreds of MB of attachments, so it is never read whole: a .eml is walked line by
line and only the text parts are kept; a .msg only opens the streams it needs, after their sizes.
Of an attachment only the name is stored: its data is never loaded, except for `read_with_pictures`,
which streams the pictures (image/* or a picture file name) into generated files of a given folder,
capped per picture, per count and per mail.
Every input is hostile: depth, parts, headers, sizes, text and time are all bounded.
"""
from __future__ import annotations

import binascii
import codecs
import datetime as dt
import email.message
import email.utils
import re
from pathlib import Path

from . import extract
from .extract import Unreadable

FORMATS = {".msg", ".eml"}
ARCHIVES = {".pst", ".ost"}
# A data file inside a folder source is not read with it: its first sync can take an hour. It is
# registered by itself (자료 추가 › 폴더, the path of the file), and then read incrementally (mailbox.py).
ARCHIVE_REASON = ("Outlook 데이터 파일(.pst/.ost)은 폴더와 함께 읽지 않습니다. "
                  "자료 추가 › 폴더에 이 파일의 경로를 적어 따로 등록하세요")
UPLOAD_REASON = ("Outlook 데이터 파일(.pst/.ost)은 올리지 않습니다(복사하지 않음). "
                 "자료 추가 › 폴더에 이 파일의 경로를 적어 등록하세요")
MAX_BYTES = 1_000_000_000  # the mail file; olefile slows down sharply above this
MAX_ATTACHMENTS, MAX_PARTS, MAX_DEPTH = 100, 500, 20
MAX_BODY, MAX_CHARS = 200_000, 500_000  # characters of the body; of the whole document
MAX_BODY_BYTES = 5_000_000  # encoded body kept
MAX_HEADER_BYTES, MAX_HEADER = 256_000, 4000  # one header block; one header value
CUT = "본문 잘림"
MAX_PICTURE_BYTES = 20_000_000  # one picture kept by read_with_pictures
MAX_PICTURES = 50  # pictures kept of one mail
MAX_PICTURE_TOTAL = 100_000_000  # bytes of the pictures kept of one mail
PICTURE_NAMES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".svg", ".emf", ".wmf")
NOTE_PICTURE_SIZE = "메일 그림 일부만: 크기 한도"
NOTE_PICTURE_COUNT = f"메일 그림 일부만: {MAX_PICTURES}개 한도"
ENCODED = re.compile(r"=\?([^?\s]{1,40})\?([bBqQ])\?([^?]*)\?=")
SLOW_CODECS = {"punycode", "idna"}  # decoding takes time growing with the square of the length
CODECS = {"ks_c_5601-1987": "cp949", "ks_c_5601": "cp949", "euc-kr": "cp949", "us-ascii": "utf-8"}


def decoded(raw: bytes, charset: str | None) -> str:
    from .ingest import decode_text  # ingest imports this module

    if charset:
        name = charset.split("*")[0].strip().lower()
        try:
            if codecs.lookup(CODECS.get(name, name)).name in SLOW_CODECS:  # a mail names it to stall the sync
                raise LookupError(name)
            return raw.decode(CODECS.get(name, name)).removeprefix("﻿")
        except (LookupError, ValueError):
            pass
    return decode_text(raw)[0]


def unbase64(data: bytes) -> bytes:
    """Bytes of possibly broken or cut base64; what follows the first padding is dropped."""
    data = re.sub(rb"[^A-Za-z0-9+/=]", b"", data).split(b"=")[0]
    data = data[:len(data) - (len(data) % 4 == 1)]
    return binascii.a2b_base64(data + b"=" * (-len(data) % 4))


def words(value: str) -> str:
    """A header value with its RFC 2047 words decoded. Neighbours of one charset are joined first:
    a character may be split between them."""
    out: list = []  # str, or [charset, bytes]
    at = 0
    for found in ENCODED.finditer(value):
        between = value[at:found.start()]
        if between.strip() or not out:
            out.append(between)
        charset, kind, text = found[1].lower(), found[2].lower(), found[3].encode("utf-8", "replace")
        raw = unbase64(text) if kind == "b" else binascii.a2b_qp(text, header=True)
        if out and isinstance(out[-1], list) and out[-1][0] == charset:
            out[-1][1] += raw
        else:
            out.append([charset, raw])
        at = found.end()
    out.append(value[at:])
    return "".join(p if isinstance(p, str) else decoded(p[1], p[0]) for p in out).strip()


def headers(block: bytes) -> email.message.Message:
    """Read by hand, so that each value is cut before the library parses its parameters."""
    from .ingest import decode_text

    fields: list[list[str]] = []
    for line in decode_text(block)[0].split("\n"):
        line = line.rstrip("\r")
        if line[:1] in (" ", "\t"):
            if fields and len(fields[-1][1]) < MAX_HEADER:
                fields[-1][1] += " " + line.strip()
        else:
            name, found, value = line.partition(":")
            if found and len(fields) < 200:
                fields.append([name.strip(), value.strip()])
    message = email.message.Message()
    for name, value in fields:
        message[name] = value[:MAX_HEADER]
    return message


def local_time(when: dt.datetime) -> str:
    return when.astimezone().replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")


def header_date(value: str) -> str | None:
    try:
        when = email.utils.parsedate_to_datetime(value)
        return local_time(when) if when.tzinfo else when.isoformat(sep=" ", timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError, IndexError):
        return None


def empty() -> dict:
    return {"subject": "", "sender": "", "to": "", "cc": "", "date": None, "plain": "", "html": b"",
            "html_charset": None, "attachments": [], "notes": []}


def listed(mail: dict, name: str) -> None:
    if len(mail["attachments"]) >= MAX_ATTACHMENTS:
        note = f"첨부가 {MAX_ATTACHMENTS}개를 넘어 나머지는 적지 않았습니다"
        if note not in mail["notes"]:
            mail["notes"].append(note)
        return
    mail["attachments"].append(name)


# --- pictures (read_with_pictures only) ----------------------------------------------------------

def is_picture(kind: str, name: str) -> bool:
    return kind.lower().startswith("image/") or name.lower().endswith(PICTURE_NAMES)


class Pictures:
    """The pictures of one mail, written to generated names (`m<n>.bin`) in `folder`, never the
    attachment's own name. A picture over a cap is dropped (its file deleted) and noted once."""

    def __init__(self, folder: Path, notes: list[str]):
        self.folder, self.notes = Path(folder), notes
        self.kept: list[dict] = []  # {"file", "name", "inline", "cid"}
        self.total, self.made = 0, 0

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def open(self, name: str, inline: bool, cid: str) -> "PictureFile | None":
        if len(self.kept) >= MAX_PICTURES:
            self.note(NOTE_PICTURE_COUNT)
            return None
        if self.total >= MAX_PICTURE_TOTAL:
            self.note(NOTE_PICTURE_SIZE)
            return None
        if not self.made:
            self.folder.mkdir(exist_ok=True)  # most messages need no temporary files
        self.made += 1
        return PictureFile(self, self.folder / f"m{self.made}.bin", name, inline, cid)


class PictureFile:
    def __init__(self, owner: Pictures, file: Path, name: str, inline: bool, cid: str):
        self.owner, self.file, self.name, self.inline, self.cid = owner, file, name, inline, cid
        self.handle = file.open("xb")
        self.size, self.dropped = 0, False

    def write(self, data: bytes) -> bool:
        """False once the picture passed a cap (the file is then gone)."""
        if self.dropped:
            return False
        if (self.size + len(data) > MAX_PICTURE_BYTES
                or self.owner.total + self.size + len(data) > MAX_PICTURE_TOTAL):
            self.drop()
            self.owner.note(NOTE_PICTURE_SIZE)
            return False
        if data:
            self.handle.write(data)
            self.size += len(data)
        return True

    def drop(self) -> None:
        if not self.handle.closed:
            self.handle.close()
        self.file.unlink(missing_ok=True)
        self.dropped = True

    def close(self) -> None:
        if self.dropped:
            return
        self.handle.close()
        if not self.size:
            self.file.unlink(missing_ok=True)
            self.dropped = True
            return
        self.owner.total += self.size
        self.owner.kept.append({"file": str(self.file), "name": self.name, "inline": self.inline,
                                "cid": self.cid})


class Base64Stream:
    """Base64 decoded piece by piece with `unbase64`'s rules: what follows the first padding is dropped."""

    def __init__(self):
        self.carry, self.done = b"", False

    def feed(self, line: bytes) -> bytes:
        if self.done:
            return b""
        clean = re.sub(rb"[^A-Za-z0-9+/=]", b"", line)
        if b"=" in clean:
            clean, self.done = clean.split(b"=")[0], True
        data = self.carry + clean
        if self.done:
            self.carry = b""
            return unbase64(data)
        cut = len(data) - len(data) % 4
        self.carry = data[cut:]
        return binascii.a2b_base64(data[:cut]) if cut else b""

    def end(self) -> bytes:
        data, self.carry = self.carry, b""
        return unbase64(data) if data and not self.done else b""


def content_id(value: str) -> str:
    return value.strip().strip("<>").strip()[:500]


# --- .eml ---------------------------------------------------------------------------------------

class Part:
    """The leaf part being read. Only the bytes of a text body are kept."""

    def __init__(self, mail: dict, head: email.message.Message, pictures: Pictures | None = None):
        kind = head.get_content_type()
        try:
            name = words(str(head.get_filename() or ""))[:200]
        except Exception:  # a broken RFC 2231 parameter
            name = ""
        attached = head.get_content_disposition() == "attachment" or bool(name) or not kind.startswith("text/")
        self.encoding = str(head.get("Content-Transfer-Encoding", "")).strip().lower()
        try:
            self.charset = head.get_content_charset()
        except Exception:
            self.charset = None
        self.kind, self.size, self.data, self.cut = None, 0, [], False
        if not attached and kind in ("text/plain", "text/html"):
            self.kind = kind[5:]
        elif attached and (name or head.get_content_disposition() == "attachment"
                           or kind.startswith(("message/", "application/"))):
            listed(mail, name or ("첨부 메일.eml" if kind == "message/rfc822" else "이름 없는 첨부"))
        self.picture: PictureFile | None = None
        if pictures is not None and self.kind is None and is_picture(kind, name):
            cid = content_id(str(head.get("Content-ID", "")))
            self.picture = pictures.open(name, head.get_content_disposition() == "inline", cid)
            self.b64 = Base64Stream() if self.encoding == "base64" else None
            self.pending, self.cut_line = b"", b""  # the line end held back (the last is the boundary's)

    def add(self, line: bytes) -> None:
        if self.picture is not None:
            self.add_picture(line)
            return
        if self.kind is None:
            return
        self.size += len(line)
        if self.size > MAX_BODY_BYTES:
            self.cut = True
        else:
            self.data.append(line)

    def add_picture(self, line: bytes) -> None:
        """Decoded into the picture's file as it comes: the part is never held whole."""
        picture = self.picture
        if self.b64 is not None:
            data = self.b64.feed(line)
        elif self.encoding == "quoted-printable":
            self.cut_line += line
            if not line.endswith(b"\n") and len(self.cut_line) < (1 << 20):
                return  # a line cut by readline: an escape may be split
            body = self.cut_line.rstrip(b"\r\n")
            data = self.pending + binascii.a2b_qp(body)
            self.pending = b"" if body.endswith(b"=") else self.cut_line[len(body):]  # a soft break: none
            self.cut_line = b""
        else:  # the line end before the boundary belongs to the boundary
            body = line.rstrip(b"\r\n")
            data, self.pending = self.pending + body, line[len(body):]
        if not picture.write(data):
            self.picture = None

    def close_picture(self) -> None:
        picture, self.picture = self.picture, None
        if self.b64 is not None:
            tail = self.b64.end()
        elif self.encoding == "quoted-printable":
            tail = self.pending + binascii.a2b_qp(self.cut_line.rstrip(b"\r\n")) if self.cut_line else b""
        else:
            tail = b""
        if picture.write(tail):
            picture.close()

    def bytes_(self) -> bytes:
        raw = b"".join(self.data)
        if self.encoding == "base64":
            return unbase64(raw)
        if self.encoding == "quoted-printable":
            return binascii.a2b_qp(raw)
        return raw.removesuffix(b"\n").removesuffix(b"\r")

    def close(self, mail: dict) -> None:
        if self.picture is not None:
            self.close_picture()
        if not self.kind:
            return
        if self.cut:
            mail["notes"].append(CUT)
        if self.kind == "plain" and len(mail["plain"]) <= MAX_BODY:
            mail["plain"] += decoded(self.bytes_(), self.charset) + "\n"
        elif self.kind == "html" and not mail["html"]:
            mail["html"], mail["html_charset"] = self.bytes_(), self.charset


def eml(path: Path, check, pictures: Pictures | None = None) -> dict:
    mail = empty()
    boundaries: list[bytes] = []
    block: list[bytes] | None = []  # header lines being collected
    block_size, part, parts, top = 0, None, 0, True

    def begin_body() -> None:
        nonlocal block, part, top
        head = headers(b"".join(block))
        block = None
        if top:
            top = False
            for key, name in (("subject", "Subject"), ("sender", "From"), ("to", "To"), ("cc", "Cc")):
                mail[key] = words(str(head.get(name, "")))
            mail["date"] = header_date(str(head.get("Date", "")))
        boundary = head.get_boundary() if head.get_content_maintype() == "multipart" else None
        if boundary:
            if len(boundaries) < MAX_DEPTH:
                boundaries.append(b"--" + boundary[:200].encode("utf-8", "replace"))
            else:
                mail["notes"].append("너무 깊이 겹친 부분은 읽지 않았습니다")
        else:
            part = Part(mail, head, pictures)

    try:
        with path.open("rb") as handle:
            number, at_start = 0, True
            while line := handle.readline(1 << 16):
                number += 1
                if not number % 2000:
                    check()
                starts, at_start = at_start, line.endswith(b"\n")
                if starts and boundaries and line.startswith(b"--"):
                    marker = line.rstrip()
                    level = next((i for i in range(len(boundaries) - 1, -1, -1)
                                  if marker in (boundaries[i], boundaries[i] + b"--")), None)
                    if level is not None:
                        if part:
                            part.close(mail)
                            part = None
                        if marker == boundaries[level]:
                            del boundaries[level + 1:]
                            parts += 1
                            if parts > MAX_PARTS:
                                mail["notes"].append(f"{MAX_PARTS}개 부분까지만 읽었습니다")
                                block = None
                                break
                            block, block_size = [], 0
                        else:
                            del boundaries[level:]
                            block = None  # the epilogue
                        continue
                if block is not None:
                    if starts and line in (b"\n", b"\r\n"):
                        begin_body()
                    elif block_size < MAX_HEADER_BYTES:
                        block.append(line)
                        block_size += len(line)
                elif part:
                    part.add(line)
        if block is not None and top:  # headers only
            begin_body()
        if part:
            part.close(mail)
    except Unreadable as exc:  # the deadline: keep what was read
        mail["notes"].append(str(exc))
    finally:
        if part is not None and getattr(part, "picture", None) is not None:  # cut short: not kept
            part.picture.drop()
    if not any((mail["subject"], mail["sender"], mail["to"], mail["date"])):
        raise Unreadable("메일(.eml) 형식이 아닙니다")
    return mail


# --- .msg ---------------------------------------------------------------------------------------

def msg(path: Path, check, pictures: Pictures | None = None) -> dict:
    try:
        import olefile
    except ImportError:
        raise Unreadable("Outlook 메일(.msg)을 읽으려면 olefile 패키지가 필요합니다 (설치 승인 필요)") from None
    if not olefile.isOleFile(str(path)):
        raise Unreadable("Outlook 메일(.msg) 형식이 아닙니다")
    ole = olefile.OleFileIO(str(path))
    try:
        mail = empty()

        def fixed(prefix: str, skip: int) -> dict[int, bytes]:
            name = f"{prefix}__properties_version1.0"
            if not ole.exists(name) or ole.get_size(name) > 1_000_000:
                return {}
            data = ole.openstream(name).read()
            return {int.from_bytes(data[at:at + 4], "little"): data[at + 8:at + 16]
                    for at in range(skip, len(data) - 15, 16)}

        def stream(name: str, limit: int = MAX_BODY_BYTES) -> bytes | None:
            """The stream, or None when it is absent or larger than `limit` (which is noted)."""
            if not ole.exists(name):
                return None
            if ole.get_size(name) > limit:
                mail["notes"].append(CUT)
                return None
            return ole.openstream(name).read()

        top = fixed("", 32)
        if not ole.exists("__properties_version1.0"):
            raise Unreadable("Outlook 메일(.msg) 형식이 아닙니다")

        def number(tag: int) -> int:
            return int.from_bytes(top.get(tag, b"")[:4], "little")

        def charset(page: int) -> str | None:
            return "utf-8" if page == 65001 else f"cp{page}" if page else None

        ansi = charset(number(0x3FFD0003))

        def string(prop: str, prefix: str = "", limit: int = MAX_BODY_BYTES) -> str:
            raw = stream(f"{prefix}__substg1.0_{prop}001F", limit)
            if raw is not None:
                return raw.decode("utf-16-le", "replace").rstrip("\0")
            raw = stream(f"{prefix}__substg1.0_{prop}001E", limit)
            return "" if raw is None else decoded(raw, ansi).rstrip("\0")

        def short(prop: str) -> str:
            return string(prop, limit=100_000)[:MAX_HEADER]

        transport = headers(string("007D", limit=MAX_HEADER_BYTES).encode("utf-8", "replace"))
        mail["subject"] = short("0037")
        name, address = short("0C1A"), short("5D01") or short("0C1F")
        if address.startswith("/"):  # an Exchange directory name, not an address
            address = ""
        mail["sender"] = (f"{name} <{address}>" if name and address and name != address else name or address
                          ) or words(str(transport.get("From", "")))
        mail["to"] = short("0E04") or words(str(transport.get("To", "")))
        mail["cc"] = short("0E03") or words(str(transport.get("Cc", "")))
        for tag in (0x00390040, 0x0E060040):  # sent, delivered: FILETIME
            ticks = int.from_bytes(top.get(tag, b""), "little")
            if ticks:
                try:
                    mail["date"] = local_time(dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)
                                              + dt.timedelta(microseconds=ticks // 10))
                    break
                except (OverflowError, ValueError, OSError):
                    pass
        mail["date"] = mail["date"] or header_date(str(transport.get("Date", "")))
        mail["plain"] = string("1000")
        if not mail["plain"].strip():
            mail["html"] = stream("__substg1.0_10130102") or string("1013").encode("utf-8")
            mail["html_charset"] = charset(number(0x3FDE0003))
            if not mail["html"] and ole.exists("__substg1.0_10090102"):
                mail["notes"].append("본문이 서식(RTF)으로만 저장되어 읽지 못했습니다")
        storages = sorted(entry[0] for entry in ole.listdir(streams=False, storages=True)
                          if len(entry) == 1 and entry[0].startswith("__attach_version1.0_"))
        try:
            for storage in storages[:MAX_ATTACHMENTS + 1]:
                check()
                at = f"{storage}/"
                filename = (string("3707", at, 10_000) or string("3704", at, 10_000)
                            or string("3001", at, 10_000))[:200]
                if ole.exists(f"{at}__substg1.0_3701000D"):  # a mail inside the mail
                    listed(mail, f"{filename or '첨부 메일'} (첨부된 메일)")
                else:
                    listed(mail, filename or "이름 없는 첨부")
                    if pictures is not None:
                        msg_picture(ole, at, filename, string, pictures, check)
        except Unreadable as exc:
            mail["notes"].append(str(exc))
        if pictures is not None and pictures.kept and not mail["html"]:  # cid references only
            name = "__substg1.0_10130102"
            if ole.exists(name) and ole.get_size(name) <= MAX_BODY_BYTES:
                mail["html_refs"] = ole.openstream(name).read()
        return mail
    finally:
        ole.close()


def msg_picture(ole, at: str, filename: str, string, pictures: Pictures, check) -> None:
    """The data of one attachment storage of a .msg, if it is a picture, copied in pieces."""
    data = f"{at}__substg1.0_37010102"
    if not ole.exists(data) or not is_picture(string("370E", at, 10_000)[:200], filename):
        return
    if ole.get_size(data) > MAX_PICTURE_BYTES:
        pictures.note(NOTE_PICTURE_SIZE)
        return
    picture = pictures.open(filename, False, content_id(string("3712", at, 10_000)))
    if picture is None:
        return
    try:
        source = ole.openstream(data)
        while piece := source.read(1 << 20):
            check()
            if not picture.write(piece):
                return
    except BaseException:
        picture.drop()
        raise
    picture.close()


# --- the document -------------------------------------------------------------------------------

def read(path: Path) -> tuple[dict, str, list[str]]:
    """(row of the mail list, text of the document, notes) of a .msg or .eml; raises Unreadable."""
    if path.stat().st_size > MAX_BYTES:
        raise Unreadable(f"크기 초과(메일 {MAX_BYTES // 1_000_000}MB까지)")
    check = extract.deadline()
    return compose((msg if path.suffix.lower() == ".msg" else eml)(path, check))


def read_with_pictures(path: Path, folder: Path) -> tuple[dict, str, list[str], list[dict]]:
    """`read(path)` plus the pictures attached to or embedded in the mail, each streamed into a file
    with a generated name inside `folder`: [{"file": absolute path, "name": attachment name or '',
    "caption": "<subject> — <name>", "inline": referenced by cid: from the HTML body or inline}].
    Raises Unreadable (no file is then left behind)."""
    if path.stat().st_size > MAX_BYTES:
        raise Unreadable(f"크기 초과(메일 {MAX_BYTES // 1_000_000}MB까지)")
    check = extract.deadline()
    notes: list[str] = []
    pictures = Pictures(Path(folder), notes)
    try:
        found = (msg if path.suffix.lower() == ".msg" else eml)(path, check, pictures)
    except BaseException:
        for kept in pictures.kept:
            Path(kept["file"]).unlink(missing_ok=True)
        raise
    found["notes"].extend(n for n in notes if n not in found["notes"])
    html = (found["html"] or found.get("html_refs") or b"").lower()
    row, body, notes_out = compose(found)
    subject = " ".join(found["subject"].split())[:200]
    out = []
    for kept in pictures.kept:
        name = " ".join(kept["name"].split())[:200]
        cid = kept["cid"].lower().encode("utf-8", "replace")
        inline = kept["inline"] or bool(cid and b"cid:" + cid in html)
        caption = " — ".join(p for p in (subject, name) if p)
        out.append({"file": str(Path(kept["file"]).resolve()), "name": name, "caption": caption, "inline": inline})
    return row, body, notes_out, out


def compose(mail: dict, folder: str | None = None) -> tuple[dict, str, list[str]]:
    """(row of the mail list, text of the document, notes) of a mail read into `empty()`'s shape.
    `folder`: where it lies in an Outlook data file (.pst/.ost), a line of the text and the row."""
    notes = mail["notes"]
    body = mail["plain"].replace("\r\n", "\n").strip()
    if not body and mail["html"]:
        from .wiki_text import html_text

        raw = mail["html"]
        if mail["html_charset"]:
            raw = decoded(raw, mail["html_charset"]).encode("utf-8")
            raw = b"\xef\xbb\xbf" + raw  # over whatever charset the page declares
        body = html_text(raw)
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY]
        notes.append(CUT)
    line = {key: " ".join(mail[key].split()) for key in ("subject", "sender", "to", "cc")}
    names = ", ".join(" ".join(n.split()) for n in mail["attachments"])
    parts = [f"제목: {line['subject']}", f"보낸 사람: {line['sender']}", f"받는 사람: {line['to']}",
             f"참조: {line['cc']}", f"날짜: {mail['date'] or ''}", f"첨부: {names}", "", body]
    if folder is not None:
        parts.insert(0, f"폴더: {' '.join(folder.split())}")
    if CUT in notes:
        parts.append("(본문이 잘렸습니다)")
    text = "\n".join(parts)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + "\n(본문이 잘렸습니다)"
        notes.append(CUT)
    row = {"date": mail["date"], "subject": line["subject"], "sender": line["sender"],
           "recipients": line["to"], "cc": line["cc"], "attachments": names}
    if folder is not None:
        row["folder"] = " ".join(folder.split())

    def clean(value):  # the database only takes valid Unicode
        if value is None:
            return None
        return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").replace("\0", "")

    return {k: clean(v) for k, v in row.items()}, clean(text), list(dict.fromkeys(notes))
