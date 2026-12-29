"""Outlook data files (.pst/.ost), read incrementally.

A data file is tens of GB and only ever grows or changes in place, so it is not read again on every
sync like other files. What was read of it is kept in a store of its own (a DuckDB file under
`mailstore/` of the project: outside every folder a backup takes, one file per registered data
file, so no source ever sees another's mail). A sync:

1. reads the 564 bytes of the header. Outlook writes every change through new B-tree pages whose
   places are in the header: a header and a size that are the ones of the last complete walk mean
   nothing changed, and nothing else is read.
2. otherwise walks the folders. A folder whose counts and PidTagLocalCommitTimeMax (the time of the
   last change of a message in it) are the same as before is not opened. In the others only the
   header properties of each message are read (class, modification time, size, Internet message id)
   and compared with the state: new or changed mails are read whole and indexed, unchanged ones are
   left alone, and what was not met again is deleted with its chunks at the end, so deleted mail can
   no longer be found or answered from.
3. commits in batches. A cancelled or crashed walk keeps what it committed and the next sync goes on
   from there (the walk number stays until a walk completes).

A message is keyed by its node id. A compacted or repaired file may number its messages anew: an id
then holds another message (its Internet message id differs) and is read again; when many do, the
sync says so. Of an attachment only the name and size are kept; its data is never read.

The store holds the redacted text and chunks, cut exactly as any other document (ingest.split_document),
and every build copies them into the new warehouse with SQL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
from pathlib import Path

import duckdb

from . import ingest, mail, osdep, pst, pst_open
from .extract import Unreadable

FORMAT = 2  # Re-index cached PST and Outlook Live messages by delivery time.
HEADER_LINES = 8  # mail.compose with the archive folder row and the blank separator
STORE_DIR = "mailstore"
KINDS = {  # message classes of each kind of item (compared in lower case, as prefixes)
    "mail": ("ipm.note", "ipm.schedule.meeting", "report.", "ipm.post", "ipm.outlook.recall", "ipm.recall",
             "ipm.document", "ipm.sharing", "ipm.mailbox"),
    "calendar": ("ipm.appointment",),
    "contacts": ("ipm.contact", "ipm.distlist"),
    "tasks": ("ipm.task",),
    "notes": ("ipm.stickynote",),
}
FOLDER_KINDS = {"ipf.appointment": "calendar", "ipf.contact": "contacts", "ipf.task": "tasks",
                "ipf.stickynote": "notes", "ipf.journal": "journal"}
DEFAULT_KINDS = ("mail",)
MAX_DEPTH, MAX_FOLDERS = 64, 50_000
MAX_NAME = 200  # characters of a folder name
BATCH_ITEMS, BATCH_CHARS = 400, 8_000_000  # mails, and characters of their text, committed at once
RENUMBERED = 0.3  # share of changed ids holding another message that says the file was rebuilt
REPORT_EVERY = 0.5
# Throughput for the estimate before the first sync (bytes a second, low and high). Not measured on
# a real data file yet: `askdb pst-check` measures the header walk on the computer itself.
RATE = (8_000_000, 40_000_000)

# Property ids (MS-OXPROPS).
CLASS, SUBJECT, SENT, HEADERS = 0x001A, 0x0037, 0x0039, 0x007D
SENDER_NAME, SENDER_EMAIL, DISPLAY_CC, DISPLAY_TO = 0x0C1A, 0x0C1F, 0x0E03, 0x0E04
DELIVERED, SIZE, ATTACH_SIZE = 0x0E06, 0x0E08, 0x0E20
BODY, RTF, HTML, MESSAGE_ID = 0x1000, 0x1009, 0x1013, 0x1035
DISPLAY_NAME, CREATED, MODIFIED = 0x3001, 0x3007, 0x3008
CONTENT_COUNT, CONTENT_UNREAD, CONTAINER_CLASS = 0x3602, 0x3603, 0x3613
ATTACH_FILENAME, ATTACH_METHOD, ATTACH_LONG = 0x3704, 0x3705, 0x3707
INTERNET_CPID, CODEPAGE = 0x3FDE, 0x3FFD
IPM_SUBTREE = 0x35E0
SENDER_SMTP = 0x5D01
COMMIT_MAX, DELETED_TOTAL = 0x670A, 0x670B
PASSWORD = 0x67FF
HEAD_TAGS = (CLASS, MODIFIED, SIZE, MESSAGE_ID, CREATED)
FOLDER_TAGS = (DISPLAY_NAME, CONTAINER_CLASS, CONTENT_COUNT, CONTENT_UNREAD, COMMIT_MAX, DELETED_TOTAL, MODIFIED)
MAIL_TAGS = (SUBJECT, SENT, HEADERS, SENDER_NAME, SENDER_EMAIL, DISPLAY_CC, DISPLAY_TO, DELIVERED, SIZE, BODY, RTF,
             HTML, INTERNET_CPID, CODEPAGE, SENDER_SMTP)
ATTACH_TAGS = (ATTACH_LONG, ATTACH_FILENAME, DISPLAY_NAME, ATTACH_SIZE, ATTACH_METHOD)
UNICODE, STRING8, BINARY = 0x001F, 0x001E, 0x0102

PASSWORD_REASON = "암호가 걸린 Outlook 데이터 파일은 읽지 않습니다. Outlook에서 암호를 없애면 읽습니다"
WIP_REASON = "Windows 정보 보호(WIP)로 암호화된 파일이라 읽을 수 없습니다"
CRYPT_REASON = "알 수 없는 방식({})으로 암호화된 파일이라 읽을 수 없습니다"
RENUMBER_REASON = "데이터 파일이 다시 만들어져(압축·복구) 메일 번호가 바뀌었습니다. 바뀐 메일을 모두 다시 읽습니다"
CONFIG_REASON = "읽는 방식이나 설정이 바뀌어 메일을 모두 다시 읽습니다"
CORRUPT = "손상되어 읽지 못한 메일"
BAD_FOLDER = "읽지 못한 폴더(이전 내용 유지)"
# A big file is read by folders and a period the person picks (`mail_scope` of the source).
BIG_BYTES = pst_open.COPY_CEILING
DEFAULT_MONTHS = 12
BIG_NOTE = "이 파일은 {size}입니다. 전체를 읽으면 시간이 오래 걸립니다. 폴더와 기간을 고르세요"
TRASH_NAMES = {"deleted items", "지운 편지함", "junk email", "junk e-mail", "정크 메일", "정크 전자 메일"}
MAX_SCOPE_FOLDERS, MAX_MONTHS = 2000, 600
COPY_DIR = "mailcopy"  # the project's temp area for an explicit snapshot copy (pst_open.snapshot)


# --- what of a file is read ---------------------------------------------------------------------

def scope_of(raw) -> dict:
    """The `mail_scope` of a source, checked: {"folders": [paths] or None (all), "months": n or None,
    "since": "YYYY-MM-DD" or None, "skip_trash": bool}. Anything else is dropped."""
    raw = raw if isinstance(raw, dict) else {}
    folders = raw.get("folders")
    if isinstance(folders, list):
        folders = sorted({str(f).strip("/")[:400] for f in folders if isinstance(f, str) and f.strip("/")}
                         )[:MAX_SCOPE_FOLDERS]
    else:
        folders = None
    months = raw.get("months")
    months = months if type(months) is int and 1 <= months <= MAX_MONTHS else None
    since = raw.get("since")
    try:
        since = dt.date.fromisoformat(since).isoformat() if isinstance(since, str) and not months else None
    except ValueError:
        since = None
    return {"folders": folders, "months": months, "since": since, "skip_trash": raw.get("skip_trash") is True,
            **({"exact": True} if folders is not None and raw.get("exact") is True else {})}


def scope_key(scope: dict | None) -> str:
    """What changes whenever the scope does; "" for the whole file (so a file read whole before
    keeps its folder marks)."""
    scope = scope_of(scope)
    if scope == scope_of(None):
        return ""
    return json.dumps(scope, sort_keys=True, ensure_ascii=False)


def since_ticks(scope: dict | None, today: dt.date | None = None) -> int | None:
    """The first FILETIME of the period, or None for all time. `months` counts back from today, so
    the window moves; a mail that leaves it goes when its folder is walked again."""
    scope = scope_of(scope)
    today = today or dt.date.today()
    if scope["months"]:
        month = today.year * 12 + today.month - 1 - scope["months"]
        first = dt.date(month // 12, month % 12 + 1, 1)
    elif scope["since"]:
        first = dt.date.fromisoformat(scope["since"])
    else:
        return None
    # Match the local calendar dates used by Outlook Live and scheduled inbox summaries.
    start = dt.datetime(first.year, first.month, first.day).astimezone()
    return int((start - dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)).total_seconds()) * 10_000_000


def trash(path: str) -> bool:
    return path.split("/", 1)[0].strip().lower() in TRASH_NAMES


def in_scope(path: str, scope: dict | None) -> bool:
    scope = scope_of(scope)
    if scope["skip_trash"] and trash(path):
        return False
    if scope["folders"] is None:
        return True
    if scope.get("exact"):
        return path in scope["folders"]
    return any(path == f or path.startswith(f + "/") for f in scope["folders"])


def default_scope(size: int) -> dict | None:
    """What a big file reads when nothing was picked: the last 12 months, not 지운 편지함/정크."""
    return {"folders": None, "months": DEFAULT_MONTHS, "since": None, "skip_trash": True} if size > BIG_BYTES else None


# --- values -------------------------------------------------------------------------------------

def integer(prop) -> int | None:
    if not prop or not prop[1]:
        return None
    return int.from_bytes(prop[1][:8], "little")


def filetime(prop) -> str | None:
    ticks = integer(prop)
    if not ticks:
        return None
    try:
        return mail.local_time(dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(microseconds=ticks // 10))
    except (OverflowError, ValueError, OSError):
        return None


def charset(page: int | None) -> str | None:
    if not page or page > 0xFFFF:
        return None
    return "utf-8" if page == 65001 else f"cp{page}"


def text(prop, codepage: str | None, limit: int) -> tuple[str, bool]:
    """(the string, whether it was cut at `limit` bytes). A wrong type gives ""."""
    if not prop:
        return "", False
    kind, data = prop
    cut = len(data) > limit
    data = data[:limit]
    if kind == UNICODE:
        return data[:len(data) // 2 * 2].decode("utf-16-le", "replace").rstrip("\0"), cut
    if kind in (STRING8, BINARY):
        return mail.decoded(data, codepage).rstrip("\0"), cut
    return "", False


def short(prop, codepage: str | None) -> str:
    return " ".join(text(prop, codepage, 100_000)[0][:mail.MAX_HEADER].split())


def sized(count: int | None) -> str:
    if count is None:
        return ""
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if count >= size:
            return f"{count / size:.1f}{unit}"
    return f"{count}B"


def h64(*parts) -> int:
    return int.from_bytes(hashlib.sha1(json.dumps(parts, default=str).encode()).digest()[:8], "little", signed=True)


# --- compressed RTF (MS-OXRTFCP) and its text --------------------------------------------------

PREBUF = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript "
          b"\\fdecor MS Sans SerifSymbolArialTimes New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par "
          b"\\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")


def unrtf_compressed(data: bytes, limit: int) -> bytes:
    """The RTF of PidTagRtfCompressed, at most `limit` bytes; raises ValueError."""
    if len(data) < 16:
        raise ValueError("short")
    raw = int.from_bytes(data[4:8], "little")
    kind = data[8:12]
    if kind == b"MELA":
        return data[16:16 + min(raw, limit)]
    if kind != b"LZFu":
        raise ValueError("kind")
    window = bytearray(4096)
    window[:len(PREBUF)] = PREBUF
    at, out, i = len(PREBUF), bytearray(), 16
    wanted = min(raw, limit)
    while i < len(data) and len(out) < wanted:
        flags = data[i]
        i += 1
        for bit in range(8):
            if i >= len(data) or len(out) >= wanted:
                break
            if flags >> bit & 1:
                if i + 1 >= len(data):
                    return bytes(out)
                word = data[i] << 8 | data[i + 1]
                i += 2
                offset, length = word >> 4, (word & 0xF) + 2
                if offset == at:
                    return bytes(out)
                for k in range(length):
                    byte = window[(offset + k) % 4096]
                    out.append(byte)
                    window[at] = byte
                    at = (at + 1) % 4096
            else:
                out.append(data[i])
                window[at] = data[i]
                at = (at + 1) % 4096
                i += 1
    return bytes(out)


RTF_TOKEN = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}\r\n]+)|[\r\n]+",
                       re.DOTALL)
RTF_SKIP = {b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"object", b"header", b"footer",
            b"headerl", b"headerr", b"footerl", b"footerr", b"xmlnstbl", b"listtable", b"listoverridetable",
            b"rsidtbl", b"generator", b"themedata", b"colorschememapping", b"latentstyles", b"datastore",
            b"mmathPr", b"filetbl", b"revtbl", b"pgdsctbl"}


def rtf_text(rtf: bytes) -> tuple[str, bool]:
    """(the text, whether it is HTML carried in RTF (\\fromhtml1)). Bounded by the input."""
    html = b"\\fromhtml1" in rtf[:2000]
    page = re.search(rb"\\ansicpg(\d{1,5})", rtf[:4000])
    codepage = charset(int(page[1])) if page else "cp1252"
    out: list[str] = []
    pending = bytearray()
    stack: list[tuple[bool, bool, int]] = []
    skip, htmlrtf, uc, fallback = False, False, 1, 0
    star = False  # the group just opened with \*

    def flush() -> None:
        if pending:
            out.append(mail.decoded(bytes(pending), codepage))
            pending.clear()

    def emit(piece: str) -> None:
        flush()
        out.append(piece)

    for found in RTF_TOKEN.finditer(rtf):
        word, number, hexbyte, symbol, brace, plain = found.groups()
        if brace == b"{":
            stack.append((skip, htmlrtf, uc))
            star = False
            continue
        if brace == b"}":
            if stack:
                skip, htmlrtf, uc = stack.pop()
            flush()
            continue
        if fallback and (hexbyte or plain):  # the characters a \u stands for in other programs
            if plain:
                taken = min(fallback, len(plain))
                fallback -= taken
                plain = plain[taken:]
                if not plain:
                    continue
            else:
                fallback -= 1
                continue
        if word is not None:
            fallback = 0
            if word == b"htmltag" and html and star:
                skip, star = False, False
                continue
            if word in RTF_SKIP or star:
                skip, star = True, False
                continue
            if word == b"htmlrtf":
                htmlrtf = number != b"0"
                continue
            if word == b"uc" and number:
                uc = max(0, min(int(number), 10))
                continue
            if skip or (htmlrtf and html):
                continue
            if word == b"u" and number:
                value = int(number)
                emit(chr((value + 65536 if value < 0 else value) % 0x110000).replace("\0", ""))
                fallback = uc
            elif word in (b"par", b"line", b"sect", b"row") and not html:
                emit("\n")
            elif word == b"tab":
                emit("\t")
            elif word == b"cell" and not html:
                emit("\t")
            continue
        if symbol is not None:
            if symbol == b"*":
                star = True
                continue
            if skip or (htmlrtf and html):
                continue
            if symbol in b"\\{}":
                pending += symbol
            elif symbol == b"~":
                emit("\u00a0")
            elif symbol in b"\r\n" and not html:
                emit("\n")
            continue
        if skip or (htmlrtf and html):
            continue
        if hexbyte is not None:
            pending.append(int(hexbyte, 16))
        elif plain:
            pending += plain
        star = False
    flush()
    return "".join(out), html


# --- one message --------------------------------------------------------------------------------

def head(item, folder_id: int) -> tuple[int, int, str]:
    """(signature, identity, message class) from the few properties a walk reads of every message."""
    return head_dated(item, folder_id)[:3]


def head_dated(item, folder_id: int) -> tuple[int, int, str, int | None]:
    """head() and the message's time (delivered, else sent, else created) as FILETIME, in one read."""
    props = item.props(HEAD_TAGS + (DELIVERED, SENT))
    kind = text(props.get(CLASS), None, 512)[0].strip().lower()
    message_id = text(props.get(MESSAGE_ID), None, 2000)[0].strip()
    identity = h64("id", message_id) if message_id else h64("made", integer(props.get(CREATED)), kind)
    signature = h64(integer(props.get(MODIFIED)), integer(props.get(SIZE)), folder_id, identity, kind)
    when = integer(props.get(DELIVERED)) or integer(props.get(SENT)) or integer(props.get(CREATED))
    return signature, identity, kind, when


def wanted(kind: str, kinds) -> bool:
    if not kind:
        return "mail" in kinds
    return any(kind.startswith(prefix) for name in kinds for prefix in KINDS.get(name, ()))


def read_mail(item) -> tuple[dict, int | None]:
    """The message in mail.empty()'s shape, and its size. Every value is cut before it is decoded."""
    props = item.props(MAIL_TAGS)
    found = mail.empty()
    page = charset(integer(props.get(CODEPAGE)))
    transport = mail.headers(text(props.get(HEADERS), page, mail.MAX_HEADER_BYTES)[0].encode("utf-8", "replace"))
    found["subject"] = short(props.get(SUBJECT), page) or mail.words(str(transport.get("Subject", "")))
    name = short(props.get(SENDER_NAME), page)
    address = short(props.get(SENDER_SMTP), page) or short(props.get(SENDER_EMAIL), page)
    if address.startswith("/"):  # an Exchange directory name, not an address
        address = ""
    found["sender"] = (f"{name} <{address}>" if name and address and name != address else name or address
                       ) or mail.words(str(transport.get("From", "")))
    found["to"] = short(props.get(DISPLAY_TO), page) or mail.words(str(transport.get("To", "")))
    found["cc"] = short(props.get(DISPLAY_CC), page) or mail.words(str(transport.get("Cc", "")))
    found["date"] = (filetime(props.get(DELIVERED)) or filetime(props.get(SENT))
                     or mail.header_date(str(transport.get("Date", ""))))
    plain, cut = text(props.get(BODY), page, mail.MAX_BODY_BYTES)
    found["plain"] = plain
    if not plain.strip():
        html = props.get(HTML)
        if html:
            cut = len(html[1]) > mail.MAX_BODY_BYTES
            data = html[1][:mail.MAX_BODY_BYTES]
            if html[0] == UNICODE:
                found["html"], found["html_charset"] = text(html, None, mail.MAX_BODY_BYTES)[0].encode("utf-8"), "utf-8"
            else:
                found["html"], found["html_charset"] = data, charset(integer(props.get(INTERNET_CPID))) or page
        elif props.get(RTF):
            try:
                body, is_html = rtf_text(unrtf_compressed(props[RTF][1], mail.MAX_BODY_BYTES))
            except (ValueError, IndexError):
                found["notes"].append("본문이 서식(RTF)으로만 저장되어 읽지 못했습니다")
            else:
                if is_html:
                    found["html"], found["html_charset"] = body.encode("utf-8"), "utf-8"
                else:
                    found["plain"] = body
    if cut:
        found["notes"].append(mail.CUT)
    try:
        for attachment in item.attachments(mail.MAX_ATTACHMENTS + 1):
            got = attachment.props(ATTACH_TAGS)
            label = (short(got.get(ATTACH_LONG), page) or short(got.get(ATTACH_FILENAME), page)
                     or short(got.get(DISPLAY_NAME), page))[:200]
            size = sized(integer(got.get(ATTACH_SIZE)))
            if integer(got.get(ATTACH_METHOD)) == 5:  # a mail inside the mail
                label = f"{label or '첨부 메일'} (첨부된 메일)"
            mail.listed(found, f"{label or '이름 없는 첨부'}{f' ({size})' if size else ''}")
    except (OSError, ValueError) as exc:  # a broken attachment table: the mail itself is kept
        found["notes"].append(f"첨부 목록을 읽지 못했습니다: {str(exc)[:80]}")
    return found, integer(props.get(SIZE))


def clean_name(value: str, most: int = 60) -> str:
    value = " ".join(ingest.redact(value[:500])[0].split()).replace("/", "／").replace("\\", "＼")
    return value[:most] or "(이름 없음)"


# --- the store ----------------------------------------------------------------------------------

def key_of(source: str, rel: str) -> str:
    return (hashlib.sha256(source.encode()).hexdigest()[:12] + "-"
            + hashlib.sha256(f"{source}\0{rel}".encode()).hexdigest()[:16])


def store_paths(folder: Path, source: str, rel: str) -> tuple[Path, Path]:
    """(the store, its summary) of one data file of one source."""
    key = key_of(source, rel)
    return folder / f"{key}.duckdb", folder / f"{key}.json"


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k VARCHAR, v VARCHAR);
CREATE TABLE IF NOT EXISTS folders (id BIGINT, fp BIGINT, path VARCHAR, kind VARCHAR, items BIGINT, seen BIGINT);
CREATE TABLE IF NOT EXISTS items (id BIGINT, folder_id BIGINT, sig BIGINT, ident BIGINT, seen BIGINT, failed BOOLEAN,
  path VARCHAR, bytes BIGINT, lines BIGINT, sha VARCHAR, has_key BOOLEAN, notes VARCHAR[], date VARCHAR,
  subject VARCHAR, sender VARCHAR, recipients VARCHAR, cc VARCHAR, attachments VARCHAR, folder VARCHAR);
CREATE TABLE IF NOT EXISTS chunks (id BIGINT, seq INTEGER, start_line BIGINT, end_line BIGINT, content VARCHAR);
"""
ITEM_KINDS = ("BIGINT", "BIGINT", "BIGINT", "BIGINT", "BIGINT", "BOOLEAN", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR",
              "BOOLEAN", "VARCHAR[]", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR")
CHUNK_KINDS = ("BIGINT", "INTEGER", "BIGINT", "BIGINT", "VARCHAR")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path), config={"memory_limit": "256MB", "threads": 2})
        self.con.execute(SCHEMA)
        self.meta = {k: json.loads(v) for k, v in self.con.execute("SELECT k, v FROM meta").fetchall()}

    def set(self, **values) -> None:
        """Inside the caller's transaction."""
        for k, v in values.items():
            self.meta[k] = v
            self.con.execute("DELETE FROM meta WHERE k = ?", [k])
            self.con.execute("INSERT INTO meta VALUES (?, ?)", [k, json.dumps(v, ensure_ascii=False)])

    def commit(self, work) -> None:
        self.con.execute("BEGIN")
        try:
            work()
            self.set(generation=self.meta.get("generation", 0) + 1)
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    def close(self) -> None:
        self.con.close()


def ids_sql(column: str = "id") -> str:
    return f"{column} IN (SELECT unnest(?::BIGINT[]))"


# --- a sync -------------------------------------------------------------------------------------

def config_of(kinds) -> str:
    return hashlib.sha256(json.dumps([FORMAT, sorted(kinds), ingest.CHUNK_LINES, ingest.CHUNK_CHARS,
                                      ingest.SECRET_PATTERNS, mail.MAX_BODY, mail.MAX_CHARS, mail.MAX_BODY_BYTES,
                                      mail.MAX_ATTACHMENTS]).encode()).hexdigest()


class Walk:
    """One sync of one data file. `report(event)` gets progress events (see `ingest`)."""

    def __init__(self, store: Store, archive, rel: str, kinds, walk: int, full: bool, report, label: str,
                 scope: dict | None = None, cancelled=None):
        self.store, self.archive, self.rel, self.kinds, self.walk, self.full = store, archive, rel, kinds, walk, full
        self.report, self.label = report, label
        self.scope, self.key, self.since = scope_of(scope), scope_key(scope), since_ticks(scope)
        self.cancelled = cancelled
        self.batches: list[int] = []  # rows of each commit: memory stays bounded by BATCH_ITEMS/BATCH_CHARS
        self.counts = {"folders": 0, "mails": 0, "new": 0, "modified": 0, "deleted": 0, "corrupt": 0,
                       "renumbered": 0, "compared": 0, "skipped_folders": 0, "walked": 0, "resumed_folders": 0,
                       "out_of_scope": 0}
        self.header_seconds = self.read_seconds = 0.0
        self.rows: list[tuple] = []
        self.chunks: list[tuple] = []
        self.seen: list[int] = []
        self.chars = 0
        self.reported = 0.0
        self.notes: list[str] = []

    # The folder tree, depth first and bounded; a folder that cannot be opened is left out with a note.
    def folders(self) -> list[tuple]:
        root = self.archive.root()
        subtree = None
        found = self.archive.store()
        if found is not None:
            entry = found.props((IPM_SUBTREE,)).get(IPM_SUBTREE)
            if entry and len(entry[1]) >= 24:
                subtree = int.from_bytes(entry[1][20:24], "little")
        listed: list[tuple] = []
        stack = [(root, [], 0)]
        while stack:
            folder, names, depth = stack.pop()
            try:
                children = list(folder.folders())
            except (OSError, ValueError, AttributeError):
                self.notes.append("하위 폴더를 읽지 못한 폴더가 있습니다")
                continue
            for child in reversed(children):
                if len(listed) >= MAX_FOLDERS:
                    self.notes.append(f"폴더가 {MAX_FOLDERS:,}개를 넘어 나머지는 읽지 않았습니다")
                    return listed
                try:
                    props = child.props(FOLDER_TAGS)
                    ident = child.id
                except (OSError, ValueError):
                    self.notes.append("열지 못한 폴더가 있습니다")
                    continue
                name = clean_name(text(props.get(DISPLAY_NAME), None, 4000)[0], MAX_NAME)
                path = names if ident == subtree else [*names, name]
                container = text(props.get(CONTAINER_CLASS), None, 512)[0].strip().lower()
                kind = next((k for prefix, k in FOLDER_KINDS.items() if container.startswith(prefix)), "mail")
                marks = [integer(props.get(tag)) for tag in (CONTENT_COUNT, CONTENT_UNREAD, COMMIT_MAX, DELETED_TOTAL, MODIFIED)]
                # Without the time of the last change inside, a folder is always opened.
                key = getattr(self, "key", "")  # diagnose() makes a Walk without __init__
                fp = (h64(marks, key) if key else h64(marks)) if marks[2] is not None else None
                listed.append((ident, fp, "/".join(path) or "최상위", kind, child))
                if depth + 1 < MAX_DEPTH:
                    stack.append((child, path, depth + 1))
                else:
                    self.notes.append(f"{MAX_DEPTH}단계보다 깊은 폴더는 읽지 않았습니다")
        return listed

    def tell(self, done: int, total: int, folder: str, now: bool = False) -> None:
        if not self.report or (not now and time.monotonic() - self.reported < REPORT_EVERY):
            return
        self.reported = time.monotonic()
        self.report({"stage": "load", "source": self.label, "done": done, "total": total, "unit": "folder",
                     "new": self.counts["new"] + self.counts["modified"]})
        self.report({"stage": "item", "name": ingest.shown_name(
            f"폴더 {done:,}/{total:,} · 메일 {self.counts['new'] + self.counts['modified']:,}건 새로"
            + (f" · {folder}" if folder else ""))})

    def flush(self) -> None:
        rows, chunks, seen = self.rows, self.chunks, self.seen
        if not (rows or seen):
            return
        self.rows, self.chunks, self.seen, self.chars = [], [], [], 0
        self.batches.append(len(rows))
        con = self.store.con

        def work() -> None:
            ids = [row[0] for row in rows]
            if ids:
                con.execute(f"DELETE FROM chunks WHERE {ids_sql()}", [ids])
                con.execute(f"DELETE FROM items WHERE {ids_sql()}", [ids])
                ingest.insert_rows(con, "items", ITEM_KINDS, rows)
                ingest.insert_rows(con, "chunks", CHUNK_KINDS, chunks)
            if seen:
                con.execute(f"UPDATE items SET seen = ? WHERE {ids_sql()}", [self.walk, seen])

        self.store.commit(work)

    def add(self, item, ident: int, folder_id: int, signature: int, identity: int, folder: str) -> None:
        began = time.monotonic()
        try:
            found, size = read_mail(item)
            row, body, notes = mail.compose(found, folder)
        except Exception:  # one broken mail never fails the sync
            self.counts["corrupt"] += 1
            self.rows.append((ident, folder_id, signature, identity, self.walk, True, None, None, None, None, None,
                              None, None, None, None, None, None, None, folder))
            return
        finally:
            self.read_seconds += time.monotonic() - began
        lines, has_key, redacted, pieces = ingest.split_document(body, wrap_after=HEADER_LINES)
        if redacted:
            notes.append("비밀값 가림")
        date = (row["date"] or "")[:10]
        path = f"{self.rel}/{folder}/{date + ' ' if date else ''}{clean_name(row['subject'], 50)} #{ident}"
        self.rows.append((ident, folder_id, signature, identity, self.walk, False, path, size or len(body.encode()),
                          lines, hashlib.sha256(body.encode("utf-8", "replace")).hexdigest(), has_key,
                          sorted(set(notes)), row["date"], row["subject"], row["sender"],
                          row["recipients"], row["cc"], row["attachments"], folder))
        self.chunks += [(ident, n, start, end, content) for n, (start, end, content) in enumerate(pieces)]
        self.chars += len(body)

    def folder(self, number: int, total: int, ident: int, fp, path: str, kind: str, node) -> None:
        con = self.store.con
        self.tell(number, total, path)
        if self.cancelled and self.cancelled():
            raise Cancelled()
        was = con.execute("SELECT fp, seen FROM folders WHERE id = ?", [ident]).fetchone()
        if kind != "mail" and kind not in self.kinds:
            return  # its items (if a setting took them in before) are not met again, and go
        if not in_scope(path, self.scope):
            self.counts["out_of_scope"] += 1
            return  # the same: what was read of it before goes
        # Finished in this same walk before it was interrupted (a fresh walk has a new number).
        resumed = bool(was and was[1] == self.walk)
        if resumed or not self.full and fp is not None and was and was[0] == fp:
            self.counts["resumed_folders" if resumed else "skipped_folders"] += 1
            self.counts["mails"] += con.execute("SELECT count(*) FROM items WHERE folder_id = ? AND NOT failed",
                                                [ident]).fetchone()[0]
            self.store.commit(lambda: (con.execute("UPDATE items SET seen = ? WHERE folder_id = ?", [self.walk, ident]),
                                       con.execute("UPDATE folders SET seen = ? WHERE id = ?", [self.walk, ident])))
            return
        state = {row[0]: row[1:] for row in con.execute(
            "SELECT id, sig, ident, failed FROM items WHERE folder_id = ?", [ident]).fetchall()}
        try:
            count = node.count()
        except Exception:
            self.notes.append(BAD_FOLDER)
            self.store.commit(lambda: con.execute("UPDATE items SET seen = ? WHERE folder_id = ?", [self.walk, ident]))
            return
        for index in range(count):
            began = time.monotonic()
            try:
                item = node.message(index)
                item_id = item.id
            except Exception:
                self.counts["corrupt"] += 1
                continue
            try:
                signature, identity, cls, when = head_dated(item, ident)
            except Exception:  # what was read of it before stays
                self.counts["corrupt"] += 1
                if item_id in state:
                    self.seen.append(item_id)
                continue
            finally:
                self.header_seconds += time.monotonic() - began
            self.counts["walked"] += 1
            if not wanted(cls, self.kinds) or self.since and when and when < self.since:
                continue
            old = state.get(item_id)
            if old and old[0] == signature and not self.full:
                self.seen.append(item_id)
                if old[2]:
                    self.counts["corrupt"] += 1
                else:
                    self.counts["mails"] += 1
            else:
                if old:
                    self.counts["compared"] += 1
                    self.counts["renumbered"] += old[1] != identity
                    self.counts["modified"] += 1
                else:
                    self.counts["new"] += 1
                self.add(item, item_id, ident, signature, identity, path)
                if not self.rows[-1][5]:
                    self.counts["mails"] += 1
            if len(self.rows) >= BATCH_ITEMS or self.chars >= BATCH_CHARS or len(self.seen) >= 50_000:
                self.flush()
            if index % 200 == 0:
                self.tell(number, total, path)
        self.flush()
        self.store.commit(lambda: (con.execute("DELETE FROM folders WHERE id = ?", [ident]),
                                   con.execute("INSERT INTO folders VALUES (?, ?, ?, ?, ?, ?)",
                                               [ident, fp, path, kind, count, self.walk])))

    def run(self) -> None:
        listed = self.folders()
        self.counts["folders"] = len(listed)
        for number, (ident, fp, path, kind, node) in enumerate(listed, 1):
            self.folder(number, len(listed), ident, fp, path, kind, node)
        self.tell(len(listed), len(listed), "", True)


class Cancelled(Exception):
    """The sync was cancelled between folders: what was committed stays, the next sync goes on."""


def summary_of(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_summary(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")
        osdep.replace(temp, path)
    except OSError:
        pass


def kept_reason(exc: Exception) -> tuple[str, str, list[str]]:
    """(state, the reason on the source, the notes) of a file that cannot be opened now."""
    if isinstance(exc, pst.Denied):
        return "denied", str(exc), [str(exc)]
    return "locked", f"{pst_open.SKIPPED} · {exc}", [str(exc), pst_open.SKIPPED]


def os_reason(exc: OSError, path: Path) -> str:
    """A Korean reason of an OSError that is not about permission (those are pst_open.Blocked)."""
    if isinstance(exc, FileNotFoundError):
        return "파일을 찾을 수 없습니다 (옮겨졌거나 이름이 바뀌었는지 확인하세요)"
    if osdep.WINDOWS and len(str(path)) >= 260:
        return osdep.describe(exc, path)
    code = getattr(exc, "winerror", None) or exc.errno
    return f"파일을 읽지 못했습니다{f' (오류 번호 {code})' if code else ''}"


def clear_copies(folder: Path) -> None:
    """Remove the snapshot copies a killed sync left beside the stores (`folder`): each is plain mail."""
    place = folder.parent / COPY_DIR
    if not place.is_dir() or osdep.is_link(place):
        return
    for path in place.iterdir():
        try:
            path.unlink()
        except OSError:
            pass  # still open elsewhere: the next sync tries again


def sync(folder: Path, source: str, rel: str, path: Path, kinds=DEFAULT_KINDS, report=None,
         opener=None, read_header=None, scope=None, copy: bool = False, cancelled=None) -> dict:
    """Bring the store of one data file up to date. Returns {"load": whether the store is to be copied
    into the warehouse, "notes": reasons for the list of what was left out, "token": what changes
    whenever the store does, "summary": the counts shown on the source}.

    `scope`: the `mail_scope` of the source (folders and period; scope_of); None reads the whole
    file, except that a file over BIG_BYTES then reads default_scope(). `copy`: read a snapshot copy
    (pst_open.snapshot) of a file another program writes, when it is at most COPY_CEILING; never
    otherwise. A file that cannot be opened now (Locked, Denied) keeps what was read before and is
    tried again at the next sync: it is never remembered as unreadable."""
    opener = opener or pst.open_archive
    read_header = read_header or pst.header
    store_path, summary_path = store_paths(folder, source, rel)
    kinds = tuple(kinds or DEFAULT_KINDS)
    config = config_of(kinds)
    summary = {"file": rel, "path": str(path), "state": "unchanged", "reason": None,
               "checked_at": dt.datetime.now().isoformat(timespec="seconds"), **(summary_of(summary_path) or {})}
    summary.update(checked_at=dt.datetime.now().isoformat(timespec="seconds"), reason=None, detail=None, live=False)

    def kept(state: str, reason: str, notes: list[str] | None = None, detail: str | None = None) -> dict:
        """Not read now: what was read before is still answered from."""
        summary.update(state=state, reason=reason, detail=detail)
        write_summary(summary_path, summary)
        token = summary.get("generation")
        return {"load": store_path.is_file(), "notes": notes or [reason], "token": token, "summary": summary}

    def blocked(exc: Exception) -> dict:
        state, reason, notes = kept_reason(exc)
        return kept(state, reason, notes, getattr(exc, "detail", None) or None)

    try:
        found = read_header(path)
    except pst.Locked as exc:
        return blocked(exc)
    except pst.Unreadable as exc:
        return dropped(store_path, summary_path, summary, str(exc))
    except OSError as exc:
        return kept("failed", os_reason(exc, path)[:250])
    if found["crypt"] == "wip":
        return dropped(store_path, summary_path, summary, WIP_REASON)
    if found["crypt"] not in ("none", "compressible", "high"):
        return dropped(store_path, summary_path, summary, CRYPT_REASON.format(found["crypt"]))
    if scope is None:
        scope = default_scope(found["size"])
    key = scope_key(scope)
    try:
        store = Store(store_path)
    except duckdb.Error:  # damaged, or written by a DuckDB this one cannot read: read the file again
        remove_store(store_path)
        store = Store(store_path)
    snapshot = None
    try:
        meta = store.meta
        if (meta.get("complete") and meta.get("token") == found["token"] and meta.get("size") == found["size"]
                and meta.get("mtime") == found.get("mtime") and meta.get("config") == config
                and meta.get("scope", "") == key):
            summary.update(state="unchanged", bytes=found["size"], generation=meta.get("generation"))
            write_summary(summary_path, summary)
            return {"load": True, "notes": notes_of(store), "token": meta.get("generation"), "summary": summary}
        reading, live = path, bool(found.get("live"))
        if copy and live and pst_open.copy_allowed(found["size"]):
            snapshot = folder.parent / COPY_DIR / f"{key_of(source, rel)}{path.suffix.lower()}"

            def copied(done: int, total: int) -> None:
                if report:
                    report({"stage": "item", "name": f"사본 만드는 중 · {sized(done)} / {sized(total)}"})

            try:
                reading = pst_open.snapshot(path, snapshot, progress=copied, cancelled=cancelled)
                found = read_header(reading)  # what the copy holds is what the store says it read
                live = False
            except pst_open.CopyRefused as exc:
                store.close()
                store = None
                return kept("locked", f"{pst_open.SKIPPED} · {exc}", [str(exc), pst_open.SKIPPED])
            except pst.Locked as exc:
                store.close()
                store = None
                return blocked(exc)
        try:
            archive = opener(reading)
        except pst.Locked as exc:
            store.close()
            store = None
            return blocked(exc)
        except pst.Unreadable as exc:
            store.close()
            store = None
            return dropped(store_path, summary_path, summary, str(exc))
        live = live or bool(getattr(archive, "live", False))
        try:
            protected = archive.store()
            if protected is not None and integer(protected.props((PASSWORD,)).get(PASSWORD)):
                archive.close()
                store.close()
                store = None
                return dropped(store_path, summary_path, summary, PASSWORD_REASON)
            # Resume only folders indexed with this format. A cancelled rebuild must still
            # re-read unchanged items in the remaining folders on the next sync.
            changed = meta.get("config") not in (None, config)
            full = changed or meta.get("rebuilding", False)
            reasons = [CONFIG_REASON] if full else []
            resume = meta.get("walking") and not changed
            walk = meta.get("walk", 0) if resume else meta.get("walk", 0) + 1
            store.commit(lambda: store.set(walk=walk, walking=True, complete=False, config=config, rebuilding=full))
            began = time.monotonic()
            run = Walk(store, archive, rel, kinds, walk, full, report, source, scope, cancelled)
            try:
                run.run()
            except Cancelled:
                return kept("cancelled", "동기화를 취소했습니다. 다음 동기화에서 이어서 읽습니다")
        finally:
            archive.close()
        counts = run.counts
        con = store.con

        def finish() -> None:
            gone = con.execute("SELECT count(*) FROM items WHERE seen < ? AND NOT failed", [walk]).fetchone()[0]
            counts["deleted"] = gone
            con.execute("DELETE FROM chunks WHERE id IN (SELECT id FROM items WHERE seen < ?)", [walk])
            con.execute("DELETE FROM items WHERE seen < ?", [walk])
            con.execute("DELETE FROM folders WHERE seen < ?", [walk])
            store.set(walking=False, rebuilding=False, complete=True, token=found["token"], size=found["size"],
                      mtime=found.get("mtime"), scope=key, notes=run.notes + reasons,
                      renumbered=counts["renumbered"])

        store.commit(finish)
        if counts["compared"] >= 20 and counts["renumbered"] / counts["compared"] >= RENUMBERED:
            reasons.append(RENUMBER_REASON)
            store.commit(lambda: store.set(notes=run.notes + reasons))
        seconds = time.monotonic() - began
        shown = reasons + ([pst_open.LIVE] if live else [])
        summary.update(state="synced", reason=" · ".join(shown) or None, bytes=found["size"], live=live,
                       synced_at=dt.datetime.now().isoformat(timespec="seconds"), seconds=round(seconds, 1),
                       header_seconds=round(run.header_seconds, 2), read_seconds=round(run.read_seconds, 2),
                       generation=store.meta.get("generation"), format=found["kind"], ost=found["ost"],
                       scope=scope_of(scope) if key else None,
                       **{k: counts[k] for k in ("folders", "mails", "new", "modified", "deleted", "corrupt",
                                                 "walked", "skipped_folders", "resumed_folders", "out_of_scope")})
        write_summary(summary_path, summary)
        if report and shown:
            for reason in shown:
                report({"stage": "log", "message": f"{rel}: {reason}"})
        notes = notes_of(store) + ([pst_open.LIVE] if live else [])
        return {"load": True, "notes": notes, "token": store.meta.get("generation"), "summary": summary}
    finally:
        if store is not None:
            store.close()
        if snapshot is not None:
            try:
                snapshot.unlink(missing_ok=True)
            except OSError:
                pass


def dropped(store_path: Path, summary_path: Path, summary: dict, reason: str) -> dict:
    """The file cannot (or may not) be read: nothing of it stays answerable."""
    remove_store(store_path)
    summary.update(state="refused", reason=reason, mails=0, folders=0)
    write_summary(summary_path, summary)
    return {"load": False, "notes": [reason], "token": None, "summary": summary}


def remove_store(store_path: Path) -> None:
    for extra in ("", ".wal"):
        try:
            Path(str(store_path) + extra).unlink()
        except FileNotFoundError:
            pass


def notes_of(store: Store) -> list[str]:
    """The reasons of the list of what was left out: counts, never one row a mail."""
    con = store.con
    out = list(store.meta.get("notes") or [])
    corrupt = con.execute("SELECT count(*) FROM items WHERE failed").fetchone()[0]
    if corrupt:
        out.append(f"{CORRUPT} {corrupt:,}통")
    for reason, count in con.execute(
            "SELECT note, count(*) FROM (SELECT unnest(notes) AS note FROM items WHERE NOT failed) "
            "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 20").fetchall():
        out.append(f"{reason} ({count:,}통)")
    return list(dict.fromkeys(out))


# --- into the warehouse -------------------------------------------------------------------------

def load(con, loader, source: str, rel: str, store_path: Path) -> int:
    """Copy the documents, chunks and mail list of one store into the warehouse being built.
    Returns the number of mails."""
    alias = f"mailbox_{hashlib.sha256(str(store_path).encode()).hexdigest()[:12]}"
    con.execute(f"ATTACH {ingest.lit(str(store_path))} AS {alias} (READ_ONLY)")
    try:
        mails = con.execute(f"SELECT count(*) FROM {alias}.items WHERE NOT failed").fetchone()[0]
        con.execute("BEGIN")
        try:
            con.execute(f"INSERT INTO docs.files SELECT ?, path, '.pst', bytes, lines, sha, has_key "
                        f"FROM {alias}.items WHERE NOT failed", [source])
            first = loader.chunk_id
            added = con.execute(
                f"INSERT INTO docs.chunks SELECT ? + row_number() OVER (ORDER BY i.path, c.seq), ?, i.path, "
                f"c.start_line, c.end_line, c.content FROM {alias}.chunks c JOIN {alias}.items i USING (id) "
                f"WHERE NOT i.failed", [first, source]).fetchone()[0]
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
        loader.chunk_id = first + added
        if mails:
            loader.from_query(loader.name(source, ingest.data_stem(rel), "mails"), source, f"{rel} (메일 목록)",
                              f"SELECT path, try_cast(date AS TIMESTAMP) AS date, subject, sender, recipients, cc, "
                              f"attachments, folder FROM {alias}.items WHERE NOT failed ORDER BY date, path",
                              limited=False)
        return mails
    finally:
        con.execute(f"DETACH {alias}")


def prune(folder: Path, keep: set[str], live: set[str], failed: set[str]) -> None:
    """Delete the stores no source has any more. `keep`: keys read by this build; `live`: names of
    the sources configured; `failed`: sources that could not be read (their stores stay)."""
    if not folder.is_dir():
        return
    held = {hashlib.sha256(name.encode()).hexdigest()[:12] for name in live}
    spared = {hashlib.sha256(name.encode()).hexdigest()[:12] for name in failed}
    for path in folder.iterdir():
        key = path.name.split(".", 1)[0]
        owner = key.split("-", 1)[0]
        if key in keep or owner in spared:
            continue
        if owner not in held or key not in keep:
            try:
                path.unlink()
            except OSError:
                pass


def forget(folder: Path, source: str) -> None:
    """A removed source: its stores go now, not at the next sync."""
    if not folder.is_dir():
        return
    owner = hashlib.sha256(source.encode()).hexdigest()[:12]
    for path in folder.iterdir():
        if path.name.startswith(owner + "-"):
            try:
                path.unlink()
            except OSError:
                pass


SCAN_FOLDERS = 2000  # folders listed for the picker


def folder_scan(path: Path, opener=None) -> dict:
    """The folders of a data file with their counts, for picking what to read: no message is opened
    (each folder's count is a property of the folder). {"folders": [{"path", "count", "kind", "trash"}],
    "total": mails in all of them, "more": whether the list was cut}."""
    archive = (opener or pst.open_archive)(path)
    try:
        walk = Walk.__new__(Walk)
        walk.archive, walk.notes = archive, []
        listed, total = [], 0
        for ident, fp, folder_path, kind, node in walk.folders():
            if kind != "mail":
                continue
            try:
                count = node.count()
            except (OSError, ValueError):
                count = None
            total += count or 0
            if len(listed) < SCAN_FOLDERS:
                listed.append({"path": folder_path, "count": count, "kind": kind, "trash": trash(folder_path)})
        return {"folders": listed, "total": total, "more": len(listed) >= SCAN_FOLDERS}
    finally:
        archive.close()


def scoped_estimate(size: int, scan: dict, scope: dict | None) -> dict:
    """Mails in the picked folders and the time of a first sync, in proportion to the file's size.
    The period is not counted (that needs every mail's date): it only makes it shorter."""
    picked = sum(f["count"] or 0 for f in scan["folders"] if in_scope(f["path"], scope))
    share = picked / scan["total"] if scan["total"] else 1.0
    return {"mails": picked, "seconds": estimate(int(size * share))}


def estimate(size: int) -> list[int]:
    """[low, high] seconds of a first sync of `size` bytes."""
    return [max(1, round(size / RATE[1])), max(1, round(size / RATE[0]))]


# --- diagnostics (askdb pst-check) --------------------------------------------------------------

def diagnose(path: Path, names: bool = False, limit: int = 200_000, out=print, opener=None) -> int:
    """Lines that help with a data file on another computer, without any mail content: the
    library's version, the format, and for each folder its count and how long its headers took."""
    out(f"askdb pst-check · libpff-python {pst.version() or '없음'}")
    try:
        found = pst.header(path)
    except (pst.Locked, pst.Unreadable) as exc:
        out(f"헤더: 읽지 못함 ({exc}{' · ' + exc.detail if getattr(exc, 'detail', '') else ''})")
        return 1
    except OSError as exc:
        out(f"헤더: 읽지 못함 ({os_reason(exc, path)})")
        return 1
    out(f"파일: {sized(found['size'])} · 형식 {found['kind']}{' (OST)' if found['ost'] else ''} (버전 {found['version']}) "
        f"· 암호화 {found['crypt']}")
    low, high = estimate(found["size"])
    out(f"첫 동기화 예상: {low // 60}~{high // 60 + 1}분 (실측 전 추정)")
    try:
        archive = (opener or pst.open_archive)(path)
    except (pst.Locked, pst.Unreadable) as exc:
        out(f"열기: 실패 ({exc})")
        return 1
    try:
        protected = archive.store()
        if protected is not None and integer(protected.props((PASSWORD,)).get(PASSWORD)):
            out("암호: 걸려 있음 (askdb는 읽지 않습니다)")
        walk = Walk.__new__(Walk)
        walk.archive, walk.notes = archive, []
        listed = walk.folders()
        total, seconds, broken, marked = 0, 0.0, 0, 0
        out(f"폴더 {len(listed):,}개 (번호 · 깊이 · 종류 · 메일 수 · 머리글 읽기 초{' · 이름' if names else ''})")
        for number, (ident, fp, folder_path, kind, node) in enumerate(listed, 1):
            marked += fp is not None
            began = time.monotonic()
            try:
                count = node.count()
            except (OSError, ValueError):
                out(f"  {number} · {folder_path.count('/') + 1} · {kind} · 열지 못함")
                continue
            for index in range(count):
                if total >= limit:
                    break
                try:
                    head(node.message(index), ident)
                except (OSError, ValueError, AttributeError):
                    broken += 1
                total += 1
            spent = time.monotonic() - began
            seconds += spent
            out(f"  {number} · {folder_path.count('/') + 1} · {kind} · {count:,} · {spent:.2f}"
                + (f" · {folder_path}" if names else ""))
        out(f"합계: 메일 {total:,}통 · 손상 {broken:,} · 머리글 읽기 {seconds:.1f}초"
            + (f" · 10만 통당 {seconds / total * 100_000:.0f}초" if total else ""))
        out(f"변경 표시(PidTagLocalCommitTimeMax)가 있는 폴더: {marked:,}/{len(listed):,} "
            "(있으면 바뀌지 않은 폴더는 다음 동기화에서 열지 않습니다)")
        for note in dict.fromkeys(walk.notes):
            out(f"참고: {note}")
    finally:
        archive.close()
    return 0
