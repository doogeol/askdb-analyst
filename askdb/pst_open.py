"""Opening an Outlook data file (.pst/.ost) for reading while Outlook may have it open.

The order (`open_read`):

1. Python's `open(path, "rb")`. On Windows it asks for read access and lets others read and write.
2. On Windows, when that is refused (5 access denied, 32 sharing violation, 33 lock violation),
   `CreateFileW` with read access and every share flag (read, write and delete), the `\\\\?\\` prefix
   for long paths, and FILE_FLAG_BACKUP_SEMANTICS only when the person's token already holds
   SeBackupPrivilege enabled (nothing here enables or asks for a privilege).
3. When that is refused too, a `Blocked` error whose message says the cause in Korean (never the
   English text of the OS error) and whose `detail` names the Windows error number and the path as Windows
   writes it.

Whether Outlook writes the file while it is read is told by `writer_present` (a second open that
lets others only read fails with a sharing violation while someone holds it for writing): the
sync then says that the newest mail may be missing.

When Outlook opened the file without letting anyone read (what Outlook usually does with a .pst it
has open), no way of opening works: the file can be read after Outlook is closed, from an exported
copy, or through Outlook itself (outlook_live.py).

A point-in-time copy (`snapshot`) is never made by itself: a data file is often tens of GB. It is
an explicit option of a source, only for files up to COPY_CEILING, after a free-space check, and it
uses the same shared open, so it never reads what the open above could not; it gives a consistent
picture of a file Outlook is writing (the header is compared before and after, and the copy made
again once when it changed).

The Windows calls go through `WinApi`; tests stand in for it (`win=`) and for `open` (`opener=`).
The real `WinApi` has only ever run in these tests' place on macOS: it is unverified on Windows.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
from pathlib import Path

from . import osdep

HEADER_BYTES = 564
COPY_CEILING = 2 << 30  # bytes: a copy is never offered above this
COPY_CHUNK = 4 << 20
COPY_MARGIN = 256 << 20  # bytes left free on the disk after a copy

ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION = 5, 32, 33
REFUSED = (ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION)
GENERIC_READ = 0x80000000
FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # read, write, delete
FILE_SHARE_READ = 0x1
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
ONLINE_ONLY = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS

SHARING = ("Outlook이 이 파일을 독점해서 열고 있습니다. Outlook을 종료하거나, Outlook에서 파일 › 열기 및 내보내기로 "
           "데이터 파일을 다른 이름으로 내보낸 사본(.pst)을 자료로 추가하세요")
ACCESS = ("Windows 권한으로 읽을 수 없습니다 (파일 속성 › 보안, 읽기 전용 보관 위치, "
          "파일이 OneDrive 온라인 전용인지 확인)")
ONLINE = ("파일이 아직 PC에 내려받아지지 않았습니다 (OneDrive 온라인 전용 파일). "
          "파일 탐색기에서 이 파일을 '항상 이 장치에 유지'로 바꾼 뒤 다시 동기화하세요")
NO_PERMISSION = "이 파일을 읽을 권한이 없습니다 (파일의 소유자와 읽기 권한을 확인하세요)"
SKIPPED = "잠겨 있어 이번에는 건너뜀 (다음 동기화에서 다시 시도)"
LIVE = "열려 있던 파일에서 읽음 (Outlook이 쓰는 중이라 일부 최신 메일이 빠질 수 있음)"
COPY_TOO_BIG = "사본은 {ceiling} 이하의 파일만 만듭니다 (이 파일은 {size})"
COPY_NO_SPACE = "사본을 만들 공간이 없습니다 (필요 {need}, 남은 공간 {free})"
COPY_UNSTEADY = "Outlook이 계속 쓰는 중이라 일관된 사본을 만들지 못했습니다. 다음 동기화에서 다시 시도합니다"
COPY_CANCELLED = "사본 만들기를 취소했습니다"
COPY_INSIDE_PROGRAM = "사본은 프로그램 폴더 안에 만들지 않습니다"


class Blocked(Exception):
    """The file cannot be opened now. `str()` is the Korean reason; `code` the OS error number,
    `path` the path as the OS writes it, `detail` both in one line for a details expander."""

    def __init__(self, message: str, code: int | None = None, path: str = "", windows: bool = False):
        super().__init__(message)
        self.code, self.path = code, path
        number = "" if code is None else (f"Windows 오류 {code}" if windows else f"오류 번호 {code}")
        self.detail = " · ".join(part for part in (number, path) if part)


class Locked(Blocked):
    """Another program (Outlook) holds the file: transient, tried again at the next sync."""


class Denied(Locked):
    """A permission or a placeholder keeps it out. A Locked too, so that whatever was read before
    stays and the next sync tries again (a permission can be fixed, a placeholder downloaded)."""


class CopyRefused(Exception):
    """A snapshot copy was not made; the message says why."""


def shown_path(path, windows: bool) -> str:
    """The path as the OS writes it, without the long-path prefix."""
    text = str(path)
    if windows:
        if text.startswith("\\\\?\\UNC\\"):
            text = "\\\\" + text[8:]
        elif text.startswith("\\\\?\\"):
            text = text[4:]
        return text.replace("/", "\\")
    return text


def long_path(path) -> str:
    r"""The `\\?\` form CreateFileW needs past 260 characters (absolute paths only)."""
    text = os.path.abspath(str(path)) if not str(path).startswith("\\\\") else str(path)
    text = text.replace("/", "\\")
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


class WinApi:
    """The Windows calls, through ctypes. Each raises OSError with `winerror` set when refused."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.kernel.CreateFileW.restype = wintypes.HANDLE
        self.kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.GetFileAttributesW.restype = wintypes.DWORD
        self.kernel.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
        self.invalid = wintypes.HANDLE(-1).value

    def _create(self, path: str, share: int, flags: int) -> int:
        handle = self.kernel.CreateFileW(long_path(path), GENERIC_READ, share, None, OPEN_EXISTING, flags, None)
        if handle in (None, self.invalid):
            code = self.ctypes.get_last_error()
            exc = OSError(errno.EACCES, self.ctypes.FormatError(code).strip(), str(path))
            exc.winerror = code  # type: ignore[attr-defined]
            raise exc
        return handle

    def open_shared(self, path: str, backup: bool):
        """A read-only file object of a handle that lets others read, write and delete."""
        flags = FILE_ATTRIBUTE_NORMAL | (FILE_FLAG_BACKUP_SEMANTICS if backup else 0)
        handle = self._create(path, FILE_SHARE_ALL, flags)
        try:
            fd = osdep.fd_of_handle(handle)
        except OSError:
            self.kernel.CloseHandle(handle)
            raise
        return os.fdopen(fd, "rb")

    def writer_present(self, path: str) -> bool:
        """Whether someone holds the file for writing: an open that lets others only read fails."""
        try:
            handle = self._create(path, FILE_SHARE_READ, FILE_ATTRIBUTE_NORMAL)
        except OSError as exc:
            return getattr(exc, "winerror", None) == ERROR_SHARING_VIOLATION
        self.kernel.CloseHandle(handle)
        return False

    def attributes(self, path: str) -> int:
        found = self.kernel.GetFileAttributesW(long_path(path))
        return 0 if found == 0xFFFFFFFF else int(found)

    def backup_privilege(self) -> bool:
        """Whether SeBackupPrivilege is held AND already enabled in this process' token. Never
        enables it: an administrator's token holds it disabled, and then it is not used."""
        try:
            import ctypes
            from ctypes import wintypes

            advapi = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
            token = wintypes.HANDLE()
            if not advapi.OpenProcessToken(self.kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # QUERY
                return False
            try:
                luid = ctypes.c_ulonglong()
                if not advapi.LookupPrivilegeValueW(None, "SeBackupPrivilege", ctypes.byref(luid)):
                    return False

                class Set(ctypes.Structure):
                    _fields_ = [("count", wintypes.DWORD), ("control", wintypes.DWORD),
                                ("luid", ctypes.c_ulonglong), ("attributes", wintypes.DWORD)]

                wanted = Set(1, 1, luid.value, 0)  # PRIVILEGE_SET_ALL_NECESSARY
                result = wintypes.BOOL()
                if not advapi.PrivilegeCheck(token, ctypes.byref(wanted), ctypes.byref(result)):
                    return False
                return bool(result.value)  # true only when present and enabled
            finally:
                self.kernel.CloseHandle(token)
        except (AttributeError, OSError, ValueError):
            return False


_api: WinApi | None = None


def win_api() -> WinApi | None:
    global _api
    if not osdep.WINDOWS:
        return None
    if _api is None:
        _api = WinApi()
    return _api


def _code(exc: OSError) -> int | None:
    return getattr(exc, "winerror", None)


def explain(exc: OSError, path, win=None, windows: bool | None = None) -> Blocked:
    """The Korean reason of a refused open, by cause."""
    windows = osdep.WINDOWS if windows is None else windows
    shown = shown_path(path, windows)
    code = _code(exc) if windows else exc.errno
    if windows and code in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION):
        return Locked(SHARING, code, shown, True)
    if windows:
        attributes = 0
        if win is not None:
            try:
                attributes = win.attributes(str(path))
            except OSError:
                attributes = 0
        if attributes & ONLINE_ONLY:
            return Denied(ONLINE, code, shown, True)
        return Denied(ACCESS, code, shown, True)
    return Denied(NO_PERMISSION, code, shown, False)


class Opened:
    """What `open_read` gives: `handle` (a binary file object), `how` ("open" or "shared"), and
    `live`, whether another program holds the file for writing while it is read."""

    def __init__(self, handle, how: str, live: bool):
        self.handle, self.how, self.live = handle, how, live


def open_read(path, opener=open, win=None, windows: bool | None = None) -> Opened:
    """The layered open (see the module). Raises Blocked (Locked or Denied), or OSError for a file
    that is not there or another failure that is not about permission."""
    windows = osdep.WINDOWS if windows is None else windows
    if windows and win is None:
        win = win_api()
    try:
        handle = opener(path, "rb")
    except PermissionError as exc:
        if not windows or _code(exc) not in REFUSED or win is None:
            raise explain(exc, path, win, windows) from None
        first = exc
    else:
        live = False
        if windows and win is not None:
            try:
                live = win.writer_present(str(path))
            except OSError:
                live = False
        return Opened(handle, "open", live)
    try:
        backup = bool(win.backup_privilege())
    except OSError:
        backup = False
    try:
        handle = win.open_shared(str(path), backup)
    except OSError as exc:
        if _code(exc) in REFUSED or isinstance(exc, PermissionError):
            raise explain(exc, path, win, windows) from None
        raise explain(first, path, win, windows) from None
    return Opened(handle, "shared", True)


def header_token(handle) -> str:
    handle.seek(0)
    return hashlib.sha256(handle.read(HEADER_BYTES)).hexdigest()


def sized(count: int) -> str:
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if count >= size:
            return f"{count / size:.1f}{unit}"
    return f"{count}B"


def copy_allowed(size: int) -> bool:
    return 0 < size <= COPY_CEILING


def snapshot(path, dest: Path, opener=open, win=None, windows: bool | None = None, progress=None,
             cancelled=None, free=None) -> Path:
    """A point-in-time copy of a data file in `dest` (a file of the project's temp area), made only
    when asked for. Up to COPY_CEILING bytes, after a free-space check; read with `open_read`;
    the header is compared before and after, and the copy made once more if it changed. Raises
    CopyRefused (nothing left behind) or Blocked. The caller deletes the copy after the sync."""
    dest = Path(dest)
    program = osdep.program_dir()
    if program is not None:
        try:
            if dest.resolve().is_relative_to(Path(program).resolve()):
                raise CopyRefused(COPY_INSIDE_PROGRAM)
        except (OSError, ValueError):
            pass
    opened = open_read(path, opener, win, windows)
    try:
        size = os.fstat(opened.handle.fileno()).st_size
        if not copy_allowed(size):
            raise CopyRefused(COPY_TOO_BIG.format(ceiling=sized(COPY_CEILING), size=sized(size)))
        dest.parent.mkdir(parents=True, exist_ok=True)
        available = (free or (lambda folder: shutil.disk_usage(folder).free))(dest.parent)
        if available < size + COPY_MARGIN:
            raise CopyRefused(COPY_NO_SPACE.format(need=sized(size + COPY_MARGIN), free=sized(available)))
        for attempt in range(2):
            before = header_token(opened.handle)
            opened.handle.seek(0)
            done = 0
            try:
                with open(dest, "wb") as out:
                    while True:
                        if cancelled and cancelled():
                            raise CopyRefused(COPY_CANCELLED)
                        block = opened.handle.read(COPY_CHUNK)
                        if not block:
                            break
                        out.write(block)
                        done += len(block)
                        if progress:
                            progress(done, size)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            if header_token(opened.handle) == before:
                return dest
        dest.unlink(missing_ok=True)
        raise CopyRefused(COPY_UNSTEADY)
    finally:
        opened.handle.close()
