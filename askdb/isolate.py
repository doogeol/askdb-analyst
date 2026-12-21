"""Office, PDF, Hancom and mail files are opened and parsed in a worker process of their own.

A document-security (DRM) driver can make opening a file block, a protected or damaged file can
make a parser hang or crash, and a security agent can hold every open. None of that may stop a
sync: the worker gets a short time to read the first bytes, then a time to read on and to parse,
and is killed and replaced when it overruns. The file is then listed with the reason and the sync
goes on. Text and code files never come here; they cost nothing extra.

One worker serves a whole sync, so a file costs a message there and back, not a process start.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import multiprocessing
import os
import re
import sys
import threading
import time
import types
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import extract, osdep

# Formats that are parsed by libraries or have headers a DRM wraps: checked and read in the worker.
OOXML = {".docx", ".docm", ".pptx", ".pptm", ".xlsx", ".xlsm"}
RISKY = OOXML | {".doc", ".xls", ".ppt", ".hwp", ".hwpx", ".pdf", ".msg", ".eml"}

# Kinds of reasons: what comes before the first ":" of a reason is its kind (ingest.reason_counts).
SECURED = "암호화/보안 문서"
HUNG = "읽는 중 응답 없음"
BUSY = "다른 프로그램이 사용 중"
CLOUD = "클라우드 전용 파일"
MISMATCH = "형식이 맞지 않음"
TOO_BIG = "너무 큼"
LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"
LFS_REASON = "Git LFS: 원본 대신 포인터만 있어 건너뜀 · 원본 파일을 따로 추가하세요"
FAILED = "읽다가 오류"
KINDS = (SECURED, HUNG, BUSY, CLOUD, MISMATCH, TOO_BIG, FAILED)
# What is told again without opening the file while it stays the same (Memory).
STICKY = (SECURED, HUNG, MISMATCH, FAILED)

HUNG_OPEN = HUNG + ": 파일을 여는 데 {seconds:g}초가 넘게 걸려 건너뜀 (보안·DRM 프로그램이 막는지 확인)"
HUNG_READ = HUNG + ": {seconds:g}초 동안 읽히지 않아 건너뜀 (보안·DRM 프로그램이 막는지 확인)"
HUNG_PARSE = HUNG + ": {seconds:g}초 안에 읽기를 끝내지 못해 건너뜀"
CRASHED = FAILED + ": 읽는 프로그램이 비정상 종료됨 (코드 {code})"
DENIED = SECURED + ": 접근이 거부됨 (권한이 없거나 보안 프로그램이 막음)"
LOCKED_BY_OTHER = BUSY + ": 다른 프로그램이 파일을 잠가 두었습니다 (닫은 뒤 다시 시도)"
CLOUD_ONLY = CLOUD + ": OneDrive 등의 온라인 전용 파일이라 열지 않음 ('항상 이 장치에 유지'로 바꾸면 가져옵니다)"
EMPTY = MISMATCH + ": 빈 파일 (0바이트)"
DAMAGED_ZIP = MISMATCH + ": 손상되었거나 잘린 파일 (압축 구조를 읽을 수 없음)"
NO_PARTS = SECURED + ": Office 구성 정보가 없음 (보안 프로그램이 감싼 파일일 수 있음)"
MEMORY_OUT = TOO_BIG + ": 읽는 데 메모리가 너무 많이 듦"

OPEN_TIMEOUT = 10.0  # seconds for the first bytes
START_TIMEOUT = 60.0  # for the worker to start (a virus scanner may look at it first)
PARSE_BASE, PARSE_PER_MB, PARSE_MAX = 90.0, 2.0, 900.0  # seconds to parse one file
MEMORY_LIMIT = 2 << 30  # bytes the worker may use (Windows; elsewhere the size limits must do)
TAIL = 65536
MOVED_EVERY = 0.5
ENABLED = True  # False: everything is done in this process (tests that patch parsers)

PDF_FILTER = re.compile(rb"/Filter\s*/([A-Za-z0-9_.#+-]{1,64})")
PDF_ENCRYPT_REF = re.compile(rb"/Encrypt\s+(\d{1,10})\s+(\d{1,5})\s+R")
PDF_ENCRYPT_DICT = re.compile(rb"/Encrypt\s*<<(.{0,4000}?)>>", re.S)
MAIN_PARTS = {".docx": "word/", ".docm": "word/", ".pptx": "ppt/", ".pptm": "ppt/", ".xlsx": "xl/", ".xlsm": "xl/"}
DATASPACES = "\x06DataSpaces".encode("utf-16-le")


def kind_of(reason: str) -> str:
    return str(reason).split(":", 1)[0].strip()


def sticky(reason: str) -> bool:
    return kind_of(reason) in STICKY and reason != DENIED


def parse_timeout(size: int, base: float | None = None) -> float:
    """Seconds one file may take to parse: more for a larger one, never unbounded."""
    base = PARSE_BASE if base is None else base
    return min(max(PARSE_MAX, base), base + size / 1_000_000 * PARSE_PER_MB)


# --- what an error or a header says ------------------------------------------------------------

CLOUD_ERRORS = set(range(358, 405)) | {1920}  # ERROR_CLOUD_FILE_*, ERROR_CANT_ACCESS_FILE
BUSY_ERRORS = {32, 33}  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
DENIED_ERRORS = {5, 1314}  # ERROR_ACCESS_DENIED, ERROR_PRIVILEGE_NOT_HELD
BLOCKED_ERRORS = {225, 226}  # ERROR_VIRUS_INFECTED, ERROR_VIRUS_DELETED


def os_reason(exc: OSError) -> str:
    """The reason for an error of opening or reading a file. Windows codes first: Python maps a
    sharing violation to the same errno as a denied access."""
    code = getattr(exc, "winerror", None)
    if code in BUSY_ERRORS:
        return LOCKED_BY_OTHER
    if code in CLOUD_ERRORS:
        return CLOUD + f": 클라우드에서 내려받아야 열 수 있음 (오류 {code})"
    if code in BLOCKED_ERRORS:
        return SECURED + f": 보안 프로그램이 파일을 막음 (오류 {code})"
    if code in DENIED_ERRORS or code is None and exc.errno in (errno.EACCES, errno.EPERM):
        return DENIED
    if exc.errno == errno.EBUSY or code is None and exc.errno == getattr(errno, "ETXTBSY", -1):
        return LOCKED_BY_OTHER
    if isinstance(exc, FileNotFoundError):
        return FAILED + ": 읽는 사이 파일이 사라짐"
    detail = exc.strerror or type(exc).__name__
    return f"{FAILED}: {detail}" + (f" (오류 {code})" if code else f" (errno {exc.errno})" if exc.errno else "")


def header_hint(head: bytes) -> str:
    """The first bytes as they would look in a text editor: tells one DRM product from another."""
    shown = "".join(chr(b) if 32 <= b < 127 else "." for b in head[:16])
    return f" · 머리글 {shown!r} ({head[:8].hex(' ')})"


def pdf_handler(path: Path, head: bytes, tail: bytes) -> str | None:
    """The name of the security handler of an encrypted PDF (Standard: a password; anything else:
    a DRM plug-in), "" when it is encrypted by a handler not found, None when it is not encrypted."""
    if b"/Encrypt" not in tail and b"/Encrypt" not in head:
        return None
    for part in (tail, head):
        if found := PDF_ENCRYPT_DICT.search(part):
            name = PDF_FILTER.search(found[1])
            return name[1].decode("ascii", "replace") if name else ""
    ref = PDF_ENCRYPT_REF.search(tail) or PDF_ENCRYPT_REF.search(head)
    if not ref:
        return ""
    mark = b"%d %d obj" % (int(ref[1]), int(ref[2]))
    carry = b""
    with open(path, "rb") as handle:  # the object may be anywhere; read in pieces up to the limit
        left = extract.MAX_BYTES
        while left > 0 and (piece := handle.read(1 << 20)):
            data = carry + piece
            at = data.find(mark)
            while at >= 0 and at > 0 and data[at - 1:at].isdigit():  # "12 0 obj" inside "112 0 obj"
                at = data.find(mark, at + 1)
            if at >= 0:
                rest = data[at:at + 4096]
                if len(rest) < 4096:
                    rest += handle.read(4096)
                name = PDF_FILTER.search(rest.split(b"endobj", 1)[0])
                return name[1].decode("ascii", "replace") if name else ""
            carry, left = data[-64:], left - len(piece)
    return ""


def judge(path: Path, ext: str, head: bytes, tail: bytes) -> str | None:
    """Why a file of a risky format is not to be parsed, from its first and last bytes; None: parse it.
    Nothing is decrypted."""
    if not head:
        return EMPTY
    if head.startswith(LFS_POINTER):
        return LFS_REASON
    if ext == ".pdf" and b"%PDF-" in head[:1029]:
        handler = pdf_handler(path, head, tail)
        if handler and handler != "Standard":  # Standard: an empty password opens print-protected files
            return f"{SECURED}: PDF 보안 프로그램(DRM)으로 잠김 · 처리기 {handler}"
    if ext in OOXML and head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if any(info.flag_bits & 1 for info in archive.infolist()):
                    return extract.ENCRYPTED
        except (zipfile.BadZipFile, EOFError, ValueError):
            return DAMAGED_ZIP
        if "[Content_Types].xml" not in names and not any(n.startswith(MAIN_PARTS[ext]) for n in names):
            return NO_PARTS
        return None
    if ext in OOXML and head.startswith(extract.OLE) and extract.holds(path, DATASPACES):
        return extract.ENCRYPTED  # an Office file encrypted with a password or a rights policy
    reason = extract.locked(path, ext, head)
    if reason and head and not head.startswith(extract.KNOWN):
        reason += header_hint(head)
    return reason


# --- the work, as done in the worker (or here) --------------------------------------------------

@dataclass
class Checked:
    reason: str | None = None
    sha: str | None = None


def check(path: Path, ext: str, digest: bool, send=lambda *_: None) -> Checked:
    """Open the file shared, for reading, read its first bytes ("opened" is sent then), the rest
    when a digest is wanted ("moved" every so often), then judge it."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(extract.PROBE)
            send(("opened",))
            sha = hashlib.sha256(head) if digest else None
            tail = head[-TAIL:]
            if digest:
                told = time.monotonic()
                while piece := handle.read(1 << 20):
                    sha.update(piece)
                    tail = (tail + piece)[-TAIL:]
                    if time.monotonic() - told >= MOVED_EVERY:
                        send(("moved",))
                        told = time.monotonic()
            elif ext == ".pdf" and len(head) == extract.PROBE:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(handle.tell() - TAIL, 0))
                tail = handle.read(TAIL)
        return Checked(judge(path, ext, head, tail), sha.hexdigest() if sha else None)
    except OSError as exc:
        return Checked(os_reason(exc))


def measure(path: Path) -> tuple[int, str]:
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as handle:
        while piece := handle.read(1 << 20):
            digest.update(piece)
            size += len(piece)
    return size, digest.hexdigest()


def parse(kind: str, path: Path, tmp: Path | None = None, step=None):
    """What a loader needs from one file, read here. Raises extract.Unreadable."""
    if kind == "pdf_structure":
        from . import specstore

        raw = path.read_bytes()
        return (*specstore.structure(tmp, raw, path, step), len(raw), hashlib.sha256(raw).hexdigest())
    if kind == "document":  # .pdf .hwp .hwpx
        text, notes = extract.text_of(path, step) if step and path.suffix.lower() == ".pdf" else extract.text_of(path)
        return (text, notes, *measure(path))
    if kind == "mail":
        from . import mail

        if tmp is not None:  # (row, body, notes, pictures, size, sha); pictures are paths, never bytes
            return (*mail.read_with_pictures(path, Path(tmp)), *measure(path))
        return (*mail.read(path), *measure(path))
    if kind == "office":  # .docx .pptx
        from . import ingest

        return (ingest.office_text(path), *measure(path))
    if kind == "xlsx":
        return xlsx_sheets(path, tmp, step)
    if kind == "embedded":  # the pictures (as files in tmp) and tables inside a PDF / Office / ODF / HWPX file
        from . import doctables

        return doctables.embedded(path, Path(tmp))
    if kind == "thumbs":  # `path` is a job file (imgstore.make_thumbs): pictures are decoded here, not in the app
        from . import imgstore

        return imgstore.make_thumbs(path, tmp)
    if ":" in kind:  # "module:function", asked by this program only (tests give readers that hang or crash)
        import importlib

        module, name = kind.split(":", 1)
        return getattr(importlib.import_module(module), name)(path, tmp)
    raise ValueError(kind)


def xlsx_sheets(path: Path, tmp: Path, step=None) -> list[tuple[str, list[str], str, int]]:
    """(sheet title, columns, NDJSON file of its rows, how many) of every sheet with a header row."""
    import openpyxl

    from .ingest import jsonable

    found = []
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for number, sheet in enumerate(book.worksheets):
            rows = sheet.iter_rows(values_only=True)
            header = next(rows, None)
            if not header:
                continue
            columns: list[str] = []
            for i, cell in enumerate(header):
                name = str(cell).strip() if cell is not None else f"column_{i + 1}"
                columns.append(name if name not in columns else f"{name}_{i + 1}")
            out, count = Path(tmp) / f"sheet-{os.getpid()}-{number}.ndjson", 0
            with out.open("w", encoding="utf-8", newline="\n") as handle:
                for row_no, row in enumerate(rows, 1):
                    if step and (row_no == 1 or row_no % 1000 == 0):
                        step(f"시트 {number + 1}/{len(book.worksheets)} · {row_no:,}행")
                    if any(v is not None for v in row):
                        handle.write(json.dumps(dict(zip(columns, row)), ensure_ascii=False, default=jsonable) + "\n")
                        count += 1
            found.append((sheet.title, columns, str(out), count))
    finally:
        book.close()
    return found


def limit_memory(limit: int) -> None:
    """Windows: put this process in a job that may not use more than `limit` bytes; an allocation
    over it fails with MemoryError. Elsewhere nothing: the size limits of the readers hold."""
    if not osdep.WINDOWS:
        return
    try:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Counters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("r", "w", "o", "rb", "wb", "ob")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Counters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            return
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.ProcessMemoryLimit = limit
        if kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # Extended limits
            kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
    except Exception:  # an older Windows or a job that forbids it: run without the limit
        pass


def serve(conn, memory: int = MEMORY_LIMIT) -> None:
    """The worker: one request at a time until the pipe closes or the parent is gone."""
    limit_memory(memory)
    parent = multiprocessing.parent_process()

    def orphaned() -> None:  # a parser that never returns must not outlive the sync
        while parent is None or parent.is_alive():
            time.sleep(2)
        os._exit(0)

    threading.Thread(target=orphaned, daemon=True).start()
    conn.send(("ready",))
    while True:
        try:
            request = conn.recv()
        except (EOFError, OSError):
            return
        kind, args = request
        try:
            if kind == "check":
                conn.send(("ok", check(*args, send=conn.send)))
            else:
                told = float("-inf")

                def progress(text):
                    nonlocal told
                    now = time.monotonic()
                    if now - told >= MOVED_EVERY:
                        conn.send(("step", text))
                        told = now

                conn.send(("ok", parse(kind, *args, step=progress)))
        except extract.Unreadable as exc:
            conn.send(("unreadable", str(exc)))
        except MemoryError:
            conn.send(("unreadable", MEMORY_OUT))
        except Exception as exc:
            conn.send(("error", f"{type(exc).__name__}: {exc}"[:240]))


# --- the side of the sync ----------------------------------------------------------------------

_SPAWN_LOCK = threading.Lock()


@contextlib.contextmanager
def plain_main():
    """While the worker is started: it must not import this program's main module, which a
    script without a `__main__` guard would run again in it (a second sync)."""
    main = sys.modules.get("__main__")
    sys.modules["__main__"] = types.ModuleType("__main__")
    try:
        yield
    finally:
        sys.modules["__main__"] = main


class Reader:
    """Asks the worker, and stands in for it in this process when `isolated` is False or the worker
    cannot be started at all. `step(text)` is told what is done now ("확인", "읽기")."""

    def __init__(self, stall: float, isolated: bool = True, step=None, open_timeout: float | None = None):
        self.stall, self.isolated, self.step = stall, isolated and ENABLED, step or (lambda _: None)
        self.open_timeout = OPEN_TIMEOUT if open_timeout is None else open_timeout
        self.proc = self.conn = None
        self.started = 0  # workers started; more than one: one was killed

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        if self.proc is not None:
            self.proc.join(1)
            if self.proc.is_alive():
                self.proc.kill()
                self.proc.join(1)
        self.proc = self.conn = None

    def _kill(self) -> None:
        if self.proc is not None:
            try:
                self.proc.kill()  # killed outright: also one stuck in a read
            except Exception:
                pass
            self.proc.join(2)  # one stuck in the kernel may linger; it is not waited for
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.proc = self.conn = None

    def _start(self) -> bool:
        if self.proc is not None and self.proc.is_alive():
            return True
        self._kill()
        try:
            context = multiprocessing.get_context("spawn")
            mine, theirs = context.Pipe()
            proc = context.Process(target=serve, args=(theirs,), name="askdb-reader", daemon=True)
            with _SPAWN_LOCK, plain_main():  # __main__ is process-wide even for separate readers
                proc.start()
            theirs.close()
            self.proc, self.conn = proc, mine
            if not mine.poll(START_TIMEOUT) or mine.recv() != ("ready",):
                raise OSError("no answer")
        except Exception as exc:
            print(f"문서 읽기 작업자를 시작하지 못해 이 프로세스에서 읽습니다: {type(exc).__name__}: {exc}",
                  file=sys.stderr, flush=True)
            self._kill()
            self.isolated = False
            return False
        self.started += 1
        return True

    def _ask(self, kind: str, args: tuple, first: float, then: float, hung_first: str, hung_then: str):
        self.conn.send((kind, args))
        limit, reason = first, hung_first
        # A progress message never extends a parser's absolute deadline.
        end = time.monotonic() + first if kind != "check" else None
        while True:
            left = end - time.monotonic() if end is not None else limit
            if left <= 0 or not self.conn.poll(left):
                self._kill()
                raise extract.Unreadable(reason.format(seconds=limit))
            try:
                message = self.conn.recv()
            except (EOFError, OSError):
                if self.proc is not None:
                    self.proc.join(2)
                code = self.proc.exitcode if self.proc is not None else None
                self._kill()
                raise extract.Unreadable(CRASHED.format(code=code)) from None
            tag = message[0]
            if tag == "opened":
                limit, reason = then, hung_then
                self.step("읽기")
            elif tag == "step":
                self.step(message[1])
            elif tag == "moved":
                continue
            elif tag == "ok":
                return message[1]
            elif tag == "unreadable":
                raise extract.Unreadable(message[1])
            else:
                raise extract.Unreadable(f"{FAILED}: {message[1]}")

    def check(self, path: Path, ext: str, digest: bool) -> Checked:
        """The verdict on a file before it is parsed; never raises."""
        self.step("열기")
        if online_only(path):
            return Checked(CLOUD_ONLY)
        if not self.isolated or not self._start():
            return check(path, ext, digest)
        try:
            return self._ask("check", (path, ext, digest), self.open_timeout, self.stall, HUNG_OPEN, HUNG_READ)
        except extract.Unreadable as exc:
            return Checked(str(exc))

    def parse(self, kind: str, path: Path, size: int, tmp: Path | None = None, base: float | None = None):
        """`parse` in the worker within `parse_timeout`; raises extract.Unreadable. In this process
        the readers' own errors pass unchanged, as before the worker."""
        self.step("읽기")
        if not self.isolated or not self._start():
            return parse(kind, path, tmp, step=self.step)
        seconds = parse_timeout(size, base)
        return self._ask(kind, (path, tmp), seconds, seconds, HUNG_PARSE, HUNG_PARSE)


def online_only(path, lstat=os.lstat, windows: bool | None = None) -> bool:
    """A cloud placeholder (OneDrive, SharePoint) whose content opening it would download:
    RECALL_ON_DATA_ACCESS, RECALL_ON_OPEN or OFFLINE. It is never opened."""
    if not (osdep.WINDOWS if windows is None else windows):
        return False
    try:
        return bool(getattr(lstat(path), "st_file_attributes", 0) & (0x00400000 | 0x00040000 | 0x00001000))
    except OSError:
        return False


# --- files known to be unreadable --------------------------------------------------------------

MEMORY_FILE = "unreadable-files.json"  # in project.local


def stamp(path: Path, info: os.stat_result) -> list:
    """What changes when the file is written: size, mtime and the change time (NTFS ChangeTime on
    Windows, ctime elsewhere)."""
    return [info.st_size, info.st_mtime_ns, osdep.change_time_ns(path, info)]


class Memory:
    """Files that could not be read, by source and path, with the stamp they had and the version of
    their reader (readers.py): one that is still the same is not opened again (a protected file
    would cost its time-out on every sync). `forget` (다시 시도), any change to the file and a new
    version of its reader bring it back. Every note of the failed read is kept, so a sync that
    does not open the file tells the same as the one that did."""

    def __init__(self, file: Path):
        self.file = file
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            files = dict(data.get("files", {})) if data.get("version") in (1, 2) else {}
        except (OSError, ValueError, AttributeError):
            files = {}
        # version 1: [stamp, reason]; its reader version is taken as today's at the next meeting
        self.files = {k: v if len(v) == 4 else [v[0], v[1], [v[1]], None]
                      for k, v in files.items() if isinstance(v, list) and len(v) in (2, 4)}
        self.seen: set[str] = set()

    @staticmethod
    def key(source: str, rel: str) -> str:
        return json.dumps([source, rel], ensure_ascii=False)

    def known(self, source: str, rel: str, now: list, reader: str | None = None) -> list[str] | None:
        """The notes of the failed read, while the file and its reader are what they were."""
        key = self.key(source, rel)
        found = self.files.get(key)
        if not found or found[0] != now or (reader is not None and found[3] not in (None, reader)):
            return None
        self.seen.add(key)
        if found[3] is None and reader is not None:
            found[3] = reader
            self.save()
        return list(found[2]) or [found[1]]

    def remember(self, source: str, rel: str, now: list, reason: str, notes: list[str] | None = None,
                 reader: str | None = None) -> None:
        key = self.key(source, rel)
        self.seen.add(key)
        entry = [now, reason, list(notes or [reason]), reader]
        if self.files.get(key) != entry:
            self.files[key] = entry
            self.save()  # at once: a sync stopped later must not open it again

    def keep_seen(self, source: str) -> None:
        """After a whole source was read: what it did not meet again is gone or readable now."""
        stale = [k for k in self.files if json.loads(k)[0] == source and k not in self.seen]
        for key in stale:
            del self.files[key]
        if stale:
            self.save()

    def forget(self, source: str | None = None, path: str | None = None, kind: str | None = None) -> int:
        gone = [k for k, entry in self.files.items()
                if (source is None or json.loads(k)[0] == source) and (path is None or json.loads(k)[1] == path)
                and (kind is None or kind_of(entry[1]) == kind)]
        for key in gone:
            del self.files[key]
        if gone:
            self.save()
        return len(gone)

    def save(self) -> None:
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            part = self.file.with_name(self.file.name + ".part")
            part.write_text(json.dumps({"version": 2, "files": self.files}, ensure_ascii=False), encoding="utf-8",
                            newline="\n")
            os.replace(part, self.file)
        except OSError:  # not remembered: the file is only tried again next time
            pass
