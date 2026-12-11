"""What differs between Windows and POSIX (macOS, Linux). Nothing else should ask `os.name`.

Tests simulate Windows by patching `WINDOWS`, so every branch reads it at call time.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

WINDOWS = os.name == "nt"
SUFFIXES = (".exe", ".com", ".cmd", ".bat")  # what Windows can start
LONG_COMMAND = 206  # winerror: the command line is too long


# --- processes --------------------------------------------------------------------------------

def group_options() -> dict:
    """Arguments for Popen / create_subprocess_exec so that the child's tree can be killed."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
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


# --- files and the console --------------------------------------------------------------------

def config_home() -> Path:
    """The folder askdb keeps its per-user settings in."""
    if WINDOWS:
        base = os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "askdb"
    return Path.home() / ".config" / "askdb"


def make_private(handle: int) -> None:
    """Owner-only mode on an open file. Windows relies on the profile folder's permissions."""
    if not WINDOWS:
        os.fchmod(handle, 0o600)


def utf8_output() -> None:
    """A redirected stream on Windows uses the ANSI code page, which cannot hold all of our text."""
    if WINDOWS:
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(AttributeError, OSError, ValueError):
                stream.reconfigure(encoding="utf-8", errors="replace")
