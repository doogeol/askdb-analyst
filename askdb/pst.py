"""The one place that calls libpff (the `pypff` module of libpff-python, LGPL-3.0-or-later).

Everything else (mailbox.py) sees plain objects: a folder or a message gives its id and the raw
bytes of the properties asked for, as (value type, bytes). What those bytes mean, how they are
decoded and bounded, is decided there, so that tests can stand in for this module with a fake.

The file is opened read only by pst_open.open_read (Python's open, then on Windows a CreateFileW
that lets others read, write and delete) and handed to libpff as a file object: nothing here writes,
locks or copies the file. libpff reads only the pages it needs, so memory does not grow with the
size of the file (a 20 GB file is never read whole).
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from . import pst_open

HEADER_BYTES = 564  # a Unicode header; an ANSI one is 512
# bCryptMethod: at 461 in an ANSI header, at 513 in a Unicode one.
CRYPT = {0x00: "none", 0x01: "compressible", 0x02: "high", 0x10: "wip"}
LOCKED = pst_open.SHARING
MISSING = ("Outlook 데이터 파일(.pst/.ost)을 읽는 구성 요소(libpff-python)가 없습니다. "
           "askdb 실행 파일에는 들어 있습니다. 개발 환경이면 pip install libpff-python")


Blocked, Locked, Denied = pst_open.Blocked, pst_open.Locked, pst_open.Denied  # Denied is a Locked too


class Unreadable(Exception):
    """The file cannot be read as an Outlook data file; the message says why."""


def version() -> str | None:
    try:
        import pypff
    except ImportError:
        return None
    return str(pypff.get_version())


def notices() -> list[dict]:
    """The licence notice of the library and its full texts, for 설정 › 화면 › 오픈 소스 라이선스."""
    here = Path(__file__).parent
    found = [{"name": "libpff-python", "text": (here / "NOTICE-libpff.txt").read_text(encoding="utf-8")}]
    for name in ("COPYING.LESSER", "COPYING"):
        text = None
        try:
            from importlib.metadata import distribution

            text = distribution("libpff-python").read_text(f"licenses/{name}")
        except Exception:  # not installed, or a frozen app without its metadata: the bundled copy
            pass
        bundled = Path(getattr(sys, "_MEIPASS", here.parent)) / "licenses" / "libpff-python" / name
        if not text and bundled.is_file():
            text = bundled.read_text(encoding="utf-8", errors="replace")
        if text:
            found.append({"name": f"libpff-python: {name}", "text": text})
    design = here / "NOTICE-diagram-design.txt"   # the look of the diagrams (MIT)
    if design.is_file():
        found.append({"name": "diagram-design (MIT)", "text": design.read_text(encoding="utf-8")})
    return found


def open_shared(path: Path):
    """The file for reading (pst_open.open_read), or Locked/Denied with the reason in Korean."""
    return pst_open.open_read(path).handle


def header(path: Path) -> dict:
    """What the first bytes say, read without libpff: the format, the encryption, and `token`, a hash
    of the header. Outlook writes every change through new B-tree pages whose places are in the header,
    so a file whose header and size are the same holds the same mail."""
    opened = pst_open.open_read(path)
    with opened.handle as handle:
        head = handle.read(HEADER_BYTES)
        info = os.fstat(handle.fileno())
        size = info.st_size
    if len(head) < 512 or head[:4] != b"!BDN":
        raise Unreadable("Outlook 데이터 파일(.pst/.ost) 형식이 아닙니다")
    client = head[8:10]
    ver = int.from_bytes(head[10:12], "little")
    if ver in (14, 15):
        kind, crypt = "ansi", head[461]
    elif ver >= 23 and len(head) >= HEADER_BYTES:
        kind, crypt = ("4k" if ver >= 36 else "unicode"), head[513]
    else:
        raise Unreadable(f"알 수 없는 Outlook 데이터 파일 버전입니다({ver})")
    return {"kind": kind, "ost": client == b"SO", "version": ver, "crypt": CRYPT.get(crypt, f"0x{crypt:02x}"),
            "size": size, "mtime": info.st_mtime_ns, "token": hashlib.sha256(head).hexdigest(), "live": opened.live}


class Node:
    """A folder or a message (or an attachment) of libpff: its id and properties."""

    def __init__(self, item):
        self.item = item

    @property
    def id(self) -> int:
        return int(self.item.get_identifier())

    def props(self, tags) -> dict[int, tuple[int, bytes]]:
        """{property id: (value type, bytes)} of those of `tags` that are there."""
        found: dict[int, tuple[int, bytes]] = {}
        if not self.item.get_number_of_record_sets():
            return found
        record = self.item.get_record_set(0)
        for tag in tags:
            entry = record.get_entry_by_type(tag)
            if entry is not None:
                found[tag] = (int(entry.get_value_type()), entry.get_data() or b"")
        return found


class Folder(Node):
    def folders(self):
        """The folders below, each opened when it is reached."""
        for index in range(self.item.get_number_of_sub_folders()):
            yield Folder(self.item.get_sub_folder(index))

    def count(self) -> int:
        return int(self.item.get_number_of_sub_messages())

    def message(self, index: int) -> "Message":
        return Message(self.item.get_sub_message(index))


class Message(Node):
    def attachments(self, most: int):
        """At most `most` attachments, as nodes: their names and sizes are read, never their data."""
        for index in range(min(most, int(self.item.get_number_of_attachments()))):
            yield Node(self.item.get_attachment(index))

    def attachment_count(self) -> int:
        return int(self.item.get_number_of_attachments())


class Archive:
    """An opened .pst/.ost. `close()` lets the file go."""

    def __init__(self, path: Path):
        try:
            import pypff
        except ImportError:
            raise Unreadable(MISSING) from None
        opened = pst_open.open_read(path)
        self.handle, self.live = opened.handle, opened.live
        self.file = pypff.file()
        try:
            self.file.open_file_object(self.handle)
        except (OSError, ValueError) as exc:
            self.handle.close()
            raise Unreadable(f"Outlook 데이터 파일을 열지 못했습니다: {str(exc).split('. ')[0][:150]}") from None

    def store(self) -> Node | None:
        found = self.file.get_message_store()
        return None if found is None else Node(found)

    def root(self) -> Folder:
        return Folder(self.file.get_root_folder())

    def close(self) -> None:
        try:
            self.file.close()
        except (OSError, ValueError):
            pass
        self.handle.close()


def open_archive(path: Path) -> Archive:
    return Archive(path)
