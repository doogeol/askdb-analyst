"""What differs between Windows and POSIX (macOS, Linux). Nothing else should ask `os.name`.

Tests simulate Windows by patching `WINDOWS`, so every branch reads it at call time.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote as url_quote

WINDOWS = os.name == "nt"
SUFFIXES = (".exe", ".com", ".cmd", ".bat")  # what Windows can start
LONG_COMMAND = 206  # winerror: the command line is too long
MAX_PATH = 260  # Windows, unless long paths are switched on
LINK_TAGS = (0xA000000C, 0xA0000003)  # reparse points: symlink, mount point (junction)
ONLINE_ONLY = 0x00400000 | 0x00040000  # RECALL_ON_DATA_ACCESS, RECALL_ON_OPEN


def macos() -> bool:
    return not WINDOWS and sys.platform == "darwin"


def claim_port(sock) -> None:
    """Windows lets another program bind a port that is in use (SO_REUSEADDR) and receive the
    requests, session cookie included; this forbids it. Call before `bind`."""
    if WINDOWS:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)


# --- processes --------------------------------------------------------------------------------

def group_options() -> dict:
    """Arguments for Popen / create_subprocess_exec so that the child's tree can be killed."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def detached_options() -> dict:
    """Popen arguments for a program that outlives askdb and ignores its Ctrl+C (a browser)."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def kill_tree(pid: int, running: bool, force: bool = True) -> None:
    """Signal a child started with `group_options()` and everything below it.

    Windows has no process group to signal: `taskkill /T` walks the children of a live
    process, so there it can only act while the child is still `running`.
    """
    if not WINDOWS:
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
    elif running:
        # By full path: a bare name would also be searched for in the current folder.
        taskkill = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([taskkill, "/T", "/F", "/PID", str(pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)


async def terminate(proc) -> None:
    """Stop the whole process tree of an asyncio child, grandchildren included."""
    kill_tree(proc.pid, proc.returncode is None, force=False)
    try:
        await asyncio.wait_for(proc.wait(), 5)
    except asyncio.TimeoutError:
        pass
    finally:  # also when cancelled while waiting, and for children that outlived the parent
        kill_tree(proc.pid, proc.returncode is None)
        if WINDOWS and proc.returncode is None:  # taskkill itself failed
            with contextlib.suppress(OSError):
                proc.kill()


def bypass_proxy(env: dict) -> dict:
    """`env` with loopback added to the proxy exceptions, so that a request a child makes to
    this machine arrives here (the connection test listens for one) and not at a proxy."""
    hosts = [host.strip() for name in ("NO_PROXY", "no_proxy") for host in env.get(name, "").split(",")]
    value = ",".join(dict.fromkeys(host for host in [*hosts, "127.0.0.1", "localhost", "::1"] if host))
    # Windows variable names ignore case: two spellings would be one variable given twice.
    names = ("NO_PROXY",) if WINDOWS else ("NO_PROXY", "no_proxy")
    return {**{k: v for k, v in env.items() if k.upper() != "NO_PROXY"}, **{name: value for name in names}}


# --- the packaged executable (PyInstaller) ----------------------------------------------------

def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def self_command(executable: str | None = None) -> list[str]:
    """What starts askdb again; its arguments follow. The packaged executable is askdb
    itself and has no `-m`. `executable` stands in for the path where it is only shown."""
    return [executable or sys.executable, *([] if frozen() else ["-m", "askdb"])]


def prepare_frozen() -> None:
    """Undo what PyInstaller's start-up code does to the programs askdb starts (git, OpenCode,
    a browser): they must not load the libraries bundled here instead of their own."""
    if not frozen():
        return
    # An askdb started by this one (directly or through OpenCode) sets itself up from scratch.
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if WINDOWS:  # the DLL folder set at start-up is inherited by child processes
        import ctypes

        os.add_dll_directory(sys._MEIPASS)  # still searched here, but not inherited
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    elif "LD_LIBRARY_PATH" in os.environ:  # read by the loader when a process starts: only children
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            del os.environ["LD_LIBRARY_PATH"]
        else:
            os.environ["LD_LIBRARY_PATH"] = original


# --- executables ------------------------------------------------------------------------------

def which(name: str) -> str | None:
    if not WINDOWS:
        return shutil.which(name)
    # Only absolute folders on PATH: Windows would otherwise look in the current folder first.
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        for suffix in SUFFIXES if os.path.isabs(folder) else ():
            found = shutil.which(os.path.join(folder, name + suffix))
            if found:
                return found
    return None


def install_dirs() -> list[str]:
    """Where installers put command line tools. A program started by double-click may not
    have the PATH a terminal has."""
    home = os.path.expanduser("~")
    if WINDOWS:
        appdata, local = os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")
        roots = [os.path.join(appdata, "npm"), os.path.join(local, "Programs", "opencode"),
                 os.path.join(home, ".opencode", "bin"), os.path.join(home, "scoop", "shims")]
    else:
        roots = [os.path.join(home, *parts) for parts in
                 ((".opencode", "bin"), (".local", "bin"), (".npm-global", "bin"), (".bun", "bin"))]
        roots += ["/usr/local/bin", "/opt/homebrew/bin"]
    return [root for root in roots if os.path.isabs(root)]


def find_installed(name: str) -> str | None:
    for folder in install_dirs():
        for suffix in SUFFIXES if WINDOWS else ("",):
            found = shutil.which(os.path.join(folder, name + suffix))
            if found:
                return found
    return None


def runnable(path: Path) -> bool:
    if WINDOWS:
        return path.is_file() and path.suffix.lower() in SUFFIXES
    return path.is_file() and os.access(path, os.X_OK)


def is_batch(path: Path) -> bool:
    """A .cmd/.bat file (npm installs OpenCode as one) is run by cmd.exe.

    cmd.exe reads `& | < > ^ %` in arguments as commands and cuts at a line break, so
    free text must never be passed to it as an argument.
    """
    return WINDOWS and path.suffix.lower() in (".cmd", ".bat")


def quote(argument: str) -> str:
    """For a command the user pastes into a terminal."""
    if not WINDOWS:
        import shlex

        return shlex.quote(argument)
    return argument if re.fullmatch(r"[\w:\\/.\-]+", argument) else f'"{argument}"'


# --- showing the web page ---------------------------------------------------------------------

def has_display() -> bool:
    """Whether a graphical program can show a window here."""
    return WINDOWS or macos() or any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY"))


def has_desktop() -> bool:
    """Whether opening a browser is worth trying. Without a display Linux's `webbrowser` would
    start a text browser in this terminal and wait for it, unless BROWSER names what to use."""
    return has_display() or bool(os.environ.get("BROWSER"))


def app_browser() -> str | None:
    """Edge or Chrome, which can show a page as a window of its own (`--app`)."""
    if WINDOWS:
        roots = [os.environ.get(name, "") for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        found = [os.path.join(root, *parts) for parts in
                 (("Microsoft", "Edge", "Application", "msedge.exe"), ("Google", "Chrome", "Application", "chrome.exe"))
                 for root in roots if os.path.isabs(root)]
    elif macos():
        folders = ("/Applications", os.path.expanduser("~/Applications"))
        found = [os.path.join(folder, f"{name}.app", "Contents", "MacOS", name)
                 for name in ("Microsoft Edge", "Google Chrome") for folder in folders]
    else:
        names = ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
                 "chromium", "chromium-browser")
        return next(filter(None, map(which, names)), None) if has_display() else None
    return next((path for path in found if os.path.isfile(path)), None)


# --- files and the console --------------------------------------------------------------------

def config_home() -> Path:
    """The folder askdb keeps its per-user settings in."""
    if WINDOWS:
        base = os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "askdb"
    return Path.home() / ".config" / "askdb"


def data_home() -> Path:
    """Where the packaged app keeps the user's projects."""
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "askdb"
    if macos():
        return Path.home() / "Library" / "Application Support" / "askdb"
    base = os.environ.get("XDG_DATA_HOME", "")
    return (Path(base) if os.path.isabs(base) else Path.home() / ".local" / "share") / "askdb"


def make_private(handle: int) -> None:
    """Owner-only mode on an open file. Windows relies on the profile folder's permissions."""
    if not WINDOWS:
        os.fchmod(handle, 0o600)


def utf8_output() -> None:
    """A redirected stream on Windows uses the ANSI code page, which cannot hold all of our text.

    Elsewhere the locale's encoding is the user's choice; a character it lacks becomes "?"
    instead of ending the command.
    """
    # The packaged executable ignores PYTHONIOENCODING, which web.py sets for the sync it reads.
    utf8 = WINDOWS or frozen() and os.environ.get("PYTHONIOENCODING", "").lower() == "utf-8"
    options = {"encoding": "utf-8", "errors": "replace"} if utf8 else {"errors": "replace"}
    for stream in (sys.stdout, sys.stderr) if utf8 else (sys.stdout,):  # stderr never raises
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.reconfigure(**options)


# --- source folders ---------------------------------------------------------------------------

def is_link(path) -> bool:
    """A symlink, or on Windows also a junction, which `os.walk` would follow. A cloud
    placeholder (OneDrive) is a reparse point too, but it is the file itself."""
    if not WINDOWS:
        return os.path.islink(path)
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) in LINK_TAGS
    except OSError:
        return True  # what cannot be looked at is not walked


def online_only(path) -> bool:
    """A cloud placeholder whose content opening it would download."""
    if not WINDOWS:
        return False
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & ONLINE_ONLY)
    except OSError:
        return False


def blocked_roots() -> list[Path]:
    """Folders that may never become a source, nor anything inside them. Existing ones only."""
    names = ["~/.ssh", "~/.aws", "~/.gnupg", "~/.config", "~/.azure", "~/.kube", "~/.docker"]
    if WINDOWS:
        names.append("~/AppData")
        names += [os.environ[name] for name in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "SystemRoot",
                                                 "ProgramFiles", "ProgramFiles(x86)") if os.environ.get(name)]
    else:
        names += ["~/Library", "/etc", "/System", "/Library", "/private/etc"]
    return [path.resolve() for path in (Path(name).expanduser() for name in names) if path.exists()]


def same(a, b) -> bool:
    """Whether two existing paths are one folder, however they are spelled."""
    x, y = os.stat(a), os.stat(b)
    if x.st_ino and x.st_dev and y.st_ino and y.st_dev:
        return os.path.samestat(x, y)
    # Some network shares and FAT drives report 0, which would make every folder equal.
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def sqlite_uri(path) -> str:
    """A read-only URI. `immutable` creates nothing beside the user's file, but ignores a
    -wal file, so it is dropped when one holds data: newest rows matter more."""
    text = path.as_posix()
    if WINDOWS and path.drive and not text.startswith("//"):
        uri = "file:///" + path.drive + url_quote(text[len(path.drive):], safe="/")
    else:  # a network share becomes file:////server/share: SQLite wants an empty authority
        uri = "file://" + url_quote(text, safe="/")
    try:
        pending = os.path.getsize(f"{path}-wal") > 0
    except OSError:
        pending = False
    return uri + ("?mode=ro" if pending else "?mode=ro&immutable=1")


def describe(exc: BaseException, path) -> str:
    """Why one file was not read."""
    if WINDOWS and len(str(path)) >= MAX_PATH:
        return "경로가 너무 깁니다 (Windows 260자 제한). README의 '긴 경로' 설정을 참고하세요."
    return f"읽기 실패: {type(exc).__name__}: {exc}"


# --- replacing and removing what others may hold open -----------------------------------------

def replace(src, dst, wait: float = 2.0) -> None:
    """`os.replace`. Windows refuses while anyone (a query, a scanner) holds `dst` or a file
    under `src` open, so there it is tried again for up to `wait` seconds."""
    if not WINDOWS:
        os.replace(src, dst)
        return
    end, pauses = time.monotonic() + wait, [0.05, 0.1, 0.2]
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            left = end - time.monotonic()
            if left <= 0:
                raise
            time.sleep(min(pauses.pop(0) if pauses else 0.5, left))


def rmtree(path, ignore_errors: bool = False) -> None:
    """Remove a folder and everything in it, read-only files included. A missing path is fine."""
    end = time.monotonic() + 2
    while True:
        failed: list[BaseException] = []

        def retry(function, name, error) -> None:
            error = error[1] if isinstance(error, tuple) else error  # 3.11 passes exc_info
            if isinstance(error, FileNotFoundError):
                return
            if function in (os.unlink, os.remove, os.rmdir) and not os.path.islink(name):
                try:  # git pack files are read-only, which Windows will not delete
                    os.chmod(name, os.lstat(name).st_mode | stat.S_IWRITE)
                    function(name)
                    return
                except OSError as exc:
                    error = exc
            failed.append(error)

        shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": retry})
        if not failed:
            return
        if not (WINDOWS and isinstance(failed[0], PermissionError) and time.monotonic() < end):
            break
        time.sleep(0.1)
    if not ignore_errors:
        raise failed[0]


# --- locking one file across processes --------------------------------------------------------

def lock(file) -> None:
    """Exclusive, non-blocking lock on an open file; BlockingIOError if another handle holds it.

    Closing the file releases it, but call `unlock` first: Windows frees a closed file's lock
    only when it gets around to it.
    """
    if WINDOWS:
        import msvcrt

        file.seek(0)  # the lock covers one byte from here, whether or not the file is that long
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK):
                raise BlockingIOError(exc.errno, exc.strerror) from None
            raise
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock(file) -> None:
    if WINDOWS:
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
