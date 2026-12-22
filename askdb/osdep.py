"""What differs between Windows and POSIX (macOS, Linux). Nothing else should ask `os.name`.

Tests simulate Windows by patching `WINDOWS`, so every branch reads it at call time.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import plistlib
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


def family() -> str:
    """The name a project bundle records for the PC it came from: windows, macos or linux."""
    return "windows" if WINDOWS else "macos" if macos() else "linux"


def claim_port(sock) -> None:
    """Windows lets another program bind a port that is in use (SO_REUSEADDR) and receive the
    requests, session cookie included; this forbids it. Call before `bind`."""
    if WINDOWS:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)


# --- processes --------------------------------------------------------------------------------

def dup_high(fd: int, lowest: int) -> int:
    """POSIX: a close-on-exec copy of `fd` numbered `lowest` or above (webrender puts pipe ends at 3 and 4)."""
    import fcntl

    return fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, lowest)


def group_options() -> dict:
    """Arguments for Popen / create_subprocess_exec so that the child's tree can be killed."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def background_options() -> dict:
    """Popen arguments for a helper that must not slow the person down (의미 검색's model): its own
    group, no window, and on Windows below-normal priority (POSIX lowers it with `os.nice` itself)."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def bundled_dir() -> Path | None:
    """Where the packaged app keeps its data files (PyInstaller's _internal); None when run from source."""
    if not frozen():
        return None
    return Path(getattr(sys, "_MEIPASS", None) or Path(sys.executable).parent)


def detached_options() -> dict:
    """Popen arguments for a program that outlives askdb and ignores its Ctrl+C (a browser)."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def hidden_options() -> dict:
    """Popen arguments for a helper the desktop app talks to over pipes: its own group, so that its
    tree can be ended, and on Windows no console window of its own."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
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
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, **hidden_options())


async def terminate(proc) -> None:
    """Stop the whole process tree of an asyncio child, grandchildren included."""
    if WINDOWS and getattr(proc, "protect_outlook", False):
        # A PST sync can have a reopened desktop application below it. End only the sync worker.
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
        await proc.wait()
        return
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


def executable() -> str:
    """The program that is running: the installed one, or Python."""
    return sys.executable


def program_dir() -> Path | None:
    """The packaged app's own folder (replaced at every upgrade); None when run from source."""
    return Path(sys.executable).parent.resolve() if frozen() else None


def self_command(executable: str | None = None) -> list[str]:
    """What starts askdb again; its arguments follow. The packaged executable is askdb
    itself and has no `-m`. `executable` stands in for the path where it is only shown."""
    return [executable or sys.executable, *([] if frozen() else ["-m", "askdb"])]


APP_NAME = "askdb-app"  # the windowed executable of the bundle, beside the console one


def child_env() -> dict:
    """The environment for an askdb started by this one: run from source, it must be this source."""
    if frozen():
        return dict(os.environ)
    here = str(Path(__file__).resolve().parent.parent)
    rest = os.environ.get("PYTHONPATH", "")
    return {**os.environ, "PYTHONPATH": here + (os.pathsep + rest if rest else "")}


def ssh_path() -> str | None:
    """The system's OpenSSH client; on Windows by full path, as `taskkill` is."""
    if WINDOWS:
        inbox = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "OpenSSH", "ssh.exe")
        return inbox if os.path.isfile(inbox) else which("ssh")
    if macos() and os.path.isfile("/usr/bin/ssh"):
        return "/usr/bin/ssh"
    return which("ssh")


def open_terminal(argv: list[str], folder, popen=subprocess.Popen) -> bool:
    """The system's terminal running `argv`, where the person answers its questions themselves."""
    try:
        if WINDOWS:
            # by full path: a bare name would also be searched for in the current folder
            shell = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "cmd.exe")
            popen([shell, "/k", *argv], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010))
            return True
        import shlex

        line = " ".join(shlex.quote(part) for part in argv)
        if macos():  # a .command file opens in Terminal: no automation permission is asked for
            script = Path(folder) / "connect.command"
            script.unlink(missing_ok=True)
            handle = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
                out.write(f"#!/bin/sh\nexec {line}\n")
            popen(["/usr/bin/open", str(script)], **detached_options())
            return True
        terminal = which("x-terminal-emulator") or which("gnome-terminal")
        if not terminal:
            return False
        popen([terminal, "-e", line], **detached_options())
        return True
    except OSError:
        return False


def is_app_executable() -> bool:
    return frozen() and Path(sys.executable).stem.lower() == APP_NAME


def server_command() -> list[str]:
    """What the desktop app starts to get an askdb server: the console executable, also when the
    app itself (which has no console) is the one running."""
    if is_app_executable():
        return [str(Path(sys.executable).with_name("askdb.exe" if WINDOWS else "askdb"))]
    return self_command()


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


def find_in_user_bin(name: str) -> str | None:
    """`%USERPROFILE%\\.local\\bin`, where some vendors' installers put the .exe on Windows; elsewhere
    `install_dirs` has the folder already."""
    if not WINDOWS:
        return None
    return shutil.which(os.path.join(os.path.expanduser("~"), ".local", "bin", name + ".exe"))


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


WEBVIEW2_MINIMUM = (86, 0, 622, 0)  # what pywebview needs; older ones would mean Internet Explorer
WEBVIEW2_KEYS = ("{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}", "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",
                 "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}", "{65C35B14-6C1D-4122-AC46-7148CC9D6497}")


def registry_values(hive: str, key: str, name: str) -> list[str]:
    """The value `name` of `key` in the 32-bit and 64-bit views of the registry (Windows)."""
    import winreg

    found = []
    for path in (key, key.replace("SOFTWARE\\", "SOFTWARE\\WOW6432Node\\", 1)):
        with contextlib.suppress(OSError):
            with winreg.OpenKey(getattr(winreg, hive), path) as handle:
                found.append(str(winreg.QueryValueEx(handle, name)[0]))
    return found


def webview2_version() -> str | None:
    """The installed Edge WebView2 runtime, new enough to be used; None without one."""
    for key in WEBVIEW2_KEYS:
        for hive in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE"):
            for value in registry_values(hive, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{key}", "pv"):
                with contextlib.suppress(ValueError):
                    if tuple(int(part) for part in value.split(".")) >= WEBVIEW2_MINIMUM:
                        return value
    return None


def reveal_argv(path, kind: str | None = None, select: bool = True) -> list[str]:
    """What shows `path` in the file manager: with `select`, its folder with it selected; else the
    folder `path` itself. An argument list, never a shell string."""
    kind = kind or os_kind()
    text = str(path)
    if kind == "windows":
        import ntpath

        explorer = ntpath.join(os.environ.get("SystemRoot") or r"C:\Windows", "explorer.exe")
        shown = display_path(text, "windows")
        return [explorer, "/select,", shown] if select else [explorer, shown]
    if kind == "mac":
        return ["/usr/bin/open", "-R", text] if select else ["/usr/bin/open", text]
    return ["xdg-open", (os.path.dirname(text) or "/") if select else text]


def reveal(path: str) -> None:
    """Show a file the person has saved in the file manager."""
    with contextlib.suppress(OSError):
        subprocess.Popen(reveal_argv(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **detached_options())


# --- paths as the person's system writes them (the pickers, design: native file dialog) -------------
#
# Pure: `kind` names the system ("windows", "mac", "linux"), so that every rule can be tried on any
# machine. tests/display_path_cases.json fixes `display_path`; static/app.js mirrors it.

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{port}{n}" for port in ("COM", "LPT") for n in range(1, 10))}
_WIN_DRIVE = re.compile(r"[A-Za-z]:")


def os_kind() -> str:
    return "windows" if WINDOWS else "mac" if macos() else "linux"


def display_path(path, kind: str | None = None, home=None, tilde: bool = False) -> str:
    """`path` as this kind of system shows it: Windows backslashes without the `\\\\?\\` prefix, no
    doubled or trailing separator (but a root keeps its own), and on macOS/Linux `~` for the home
    folder when `tilde` and `home` are given. Case and Unicode form are kept."""
    if path is None:
        return ""
    kind = kind or os_kind()
    text = str(path)
    if not text:
        return ""
    if kind == "windows":
        text = text.replace("/", "\\")
        if text[:8].upper() == "\\\\?\\UNC\\":
            text = "\\\\" + text[8:]
        elif text.startswith("\\\\?\\"):
            text = text[4:]
        unc = text.startswith("\\\\")
        text = ("\\\\" if unc else "") + re.sub(r"\\+", r"\\", text[2:] if unc else text)
        if _WIN_DRIVE.fullmatch(text) or _WIN_DRIVE.fullmatch(text.rstrip("\\")):
            return text[:2] + "\\"
        trimmed = text.rstrip("\\")
        return trimmed if trimmed and trimmed != "\\" else text[:2] if unc else "\\"
    text = re.sub(r"/+", "/", text)
    text = text.rstrip("/") or ("/" if text.startswith("/") else text)
    if tilde and home:
        base = re.sub(r"/+", "/", str(home)).rstrip("/")
        if base and (text == base or text.startswith(base + "/")):
            return "~" + text[len(base):]
    return text


def clean_typed(text, kind: str | None = None) -> str:
    """A typed or pasted path in its canonical form: spaces and one pair of quotes around it gone, `~`
    expanded (macOS/Linux), NFC, then `display_path`."""
    import unicodedata

    kind = kind or os_kind()
    value = str(text or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    if kind != "windows" and (value == "~" or value.startswith("~/")):
        value = str(Path.home()) + value[1:]
    return display_path(unicodedata.normalize("NFC", value), kind)


def path_key(path, kind: str | None = None) -> str:
    """What two spellings of one path share: NFC, and on Windows also case folded."""
    import unicodedata

    kind = kind or os_kind()
    key = unicodedata.normalize("NFC", display_path(path, kind))
    return key.casefold() if kind == "windows" else key


def windows_name_problem(name: str) -> str | None:
    """Why Windows cannot have a file or folder of this name: "reserved" (CON, NUL.txt, COM1 …) or
    "trailing" (ends with a dot or a space); None when it can."""
    if name in ("", ".", ".."):
        return None
    if name.split(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED:
        return "reserved"
    if name.endswith((".", " ")):
        return "trailing"
    return None


def windows_name_problems(path) -> list[tuple[str, str]]:
    """(code, name) for each part of a Windows path that Windows refuses; the drive or share is not a name."""
    text = display_path(path, "windows")
    parts = text.split("\\")
    if text.startswith("\\\\"):
        parts = parts[4:]  # "", "", server, share
    elif _WIN_DRIVE.match(text):
        parts = parts[1:]
    return [(code, part) for part in parts if (code := windows_name_problem(part))]


# --- starting at sign-in (the desktop app; off unless the person turns it on) -------------------
#
# Two seams reach the system, and tests replace both: the folder of the person's launch agents and
# the registry's Run key. Nothing asks a running service to load anything (no launchctl, no login
# item API): the file or the value alone takes effect at the next sign-in.

LAUNCH_LABEL = "com.askdb.app"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "askdb"


def launch_agents_folder() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def run_key(action: str, value: str | None = None) -> str | None:
    """"get", "set" or "delete" the value `askdb` of HKCU's Run key."""
    import winreg

    access = winreg.KEY_QUERY_VALUE if action == "get" else winreg.KEY_SET_VALUE
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access) as key:
            if action == "get":
                return str(winreg.QueryValueEx(key, RUN_VALUE)[0])
            if action == "set":
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, value)
            else:
                winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError:
        pass
    return None


def browser_can_stand_in() -> bool:
    """Where the app may show askdb in the browser when it can make no window: Windows, where
    WebView2 can be missing and the windowed program has no terminal to say so in."""
    return WINDOWS


def login_start_possible() -> bool:
    """Only the installed app: run from source there is no program that stays where it is."""
    return frozen() and (WINDOWS or macos())


def login_start_stored() -> str | None:
    """The program that starts at sign-in now, or None."""
    if WINDOWS:
        found = run_key("get")
        return found.rsplit(" --login", 1)[0].strip('"') if found else None
    try:
        return str(plistlib.loads((launch_agents_folder() / f"{LAUNCH_LABEL}.plist").read_bytes())
                   ["ProgramArguments"][0])
    except (OSError, ValueError, KeyError, IndexError, plistlib.InvalidFileException):
        return None


def set_login_start(on: bool, executable: str) -> None:
    """Write or remove the one value (Windows) or the one file (macOS). Raises OSError."""
    if WINDOWS:
        run_key("set" if on else "delete", f'"{executable}" --login' if on else None)
        return
    folder = launch_agents_folder()
    path = folder / f"{LAUNCH_LABEL}.plist"
    if not on:
        path.unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    fresh = path.with_suffix(".tmp")
    fresh.write_bytes(plistlib.dumps({"Label": LAUNCH_LABEL, "ProgramArguments": [executable, "--login"],
                                      "RunAtLoad": True}))
    os.replace(fresh, path)


# --- a native question, for when there is no window to ask it in ----------------------------------

def ask_box(text: str, title: str = "askdb", question: bool = True) -> bool:
    """A system message box; with `question`, 예/아니요 (True for 예). Windows only: elsewhere the
    text goes to the terminal and the answer is no."""
    if not WINDOWS:
        print(text, flush=True)
        return False
    import ctypes

    kind = (0x4 if question else 0x0) | 0x40  # MB_YESNO or MB_OK, MB_ICONINFORMATION
    return ctypes.windll.user32.MessageBoxW(None, text, title, kind) == 6  # IDYES


# --- files and the console --------------------------------------------------------------------

def config_home() -> Path:
    """The folder askdb keeps its per-user settings in (the account folder: settings, vault, ui.json).
    Fixed per account: never the current folder, the program's folder or its version. macOS keeps
    `~/.config/askdb`, the place every release so far has used: `data_home` (the projects) is
    `~/Library/Application Support/askdb`, and the settings must not be a folder above the projects."""
    if WINDOWS:
        base = os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "askdb"
    if not macos():
        base = os.environ.get("XDG_CONFIG_HOME", "")
        if os.path.isabs(base):
            return Path(base) / "askdb"
    return Path.home() / ".config" / "askdb"


def legacy_config_homes() -> list[Path]:
    """Settings folders an earlier askdb used by default that `config_home` no longer names."""
    plain = Path.home() / ".config" / "askdb"
    return [] if WINDOWS or plain == config_home() else [plain]


def data_home() -> Path:
    """Where askdb keeps the user's projects by default (`<this>/projects`), whatever folder it was
    started in: `ASKDB_HOME` when it is a whole path, else the system's per-user data folder."""
    given = os.environ.get("ASKDB_HOME", "").strip()
    if given and os.path.isabs(os.path.expanduser(given)):
        return Path(os.path.expanduser(given))
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "askdb"
    if macos():
        return Path.home() / "Library" / "Application Support" / "askdb"
    base = os.environ.get("XDG_DATA_HOME", "")
    return (Path(base) if os.path.isabs(base) else Path.home() / ".local" / "share") / "askdb"


def change_time_ns(path: Path, info: os.stat_result) -> int | None:
    """When the file was last changed, by a clock no ordinary program sets back. POSIX: ctime.
    Windows: ctime is the time of creation there, so NTFS's ChangeTime is asked for. None where
    there is none (FAT and exFAT keep none): then an unchanged stat proves nothing."""
    if not WINDOWS:
        return info.st_ctime_ns
    try:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):  # FILE_BASIC_INFO
            _fields_ = [("creation", ctypes.c_int64), ("access", ctypes.c_int64), ("write", ctypes.c_int64),
                        ("change", ctypes.c_int64), ("attributes", wintypes.DWORD)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                        wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        # FILE_READ_ATTRIBUTES, shared with everyone, OPEN_EXISTING: the content is not opened.
        handle = kernel.CreateFileW(os.path.abspath(path), 0x80, 7, None, 3, 0x02000000, None)
        if handle == wintypes.HANDLE(-1).value:
            return None
        try:
            basic = Basic()
            if not kernel.GetFileInformationByHandleEx(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic)):
                return None
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None
    if basic.change <= 0:
        return None
    return (basic.change - 116_444_736_000_000_000) * 100  # 100 ns since 1601 -> ns since 1970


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


def unsafe_destination(path) -> bool:
    """Allow a new file or directory. Reject links, junctions and unreadable existing paths.

    is_link deliberately treats lstat failures on Windows as unsafe for traversal.
    A destination, unlike an entry found while walking, need not exist yet.
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return is_link(path)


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
    return f"읽다가 오류: {type(exc).__name__}: {exc}"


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


def handle_of_fd(fd: int) -> int:
    """Borrow the Windows handle owned by a C file descriptor, for an explicit child handle list."""
    import msvcrt

    return msvcrt.get_osfhandle(fd)


def fd_of_handle(handle: int) -> int:
    """A read-only C file descriptor that owns a Windows file handle (pst_open's shared open)."""
    import msvcrt

    return msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))


def unlock(file) -> None:
    if WINDOWS:
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


# --- where a folder lives (storage location checks) -------------------------------------------

REMOTE_FS = ("nfs", "cifs", "smb", "fuse.sshfs", "9p")  # file systems that are a network share
REMOVABLE_ROOTS = ("/Volumes", "/media", "/run/media", "/mnt")  # where POSIX mounts a disk that can be pulled


def windows_paths() -> bool:
    """Whether the 260-character path limit applies. A function, so that tests can simulate
    Windows for the length rules alone."""
    return WINDOWS


def has_modes() -> bool:
    """Whether a file's permission bits mean anything here (Windows reports 0666 for all)."""
    return not WINDOWS


def system_roots_os() -> list[Path]:
    """Folders of the operating system, which may never hold user data. Not checked for existence."""
    if WINDOWS:
        names = [os.environ.get(name, "") for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")]
        return [Path(name) for name in names if os.path.isabs(name)]
    return [Path(name) for name in ("/etc", "/bin", "/sbin", "/usr", "/System", "/Library", "/private/etc",
                                    "/private/var", "/dev", "/proc", "/sys", "/boot")]


def others_can_read(path) -> bool:
    """Whether another user of this PC may be able to read an existing folder: POSIX group or
    others have read permission; Windows, anything outside the user's profile."""
    if WINDOWS:
        try:
            return not Path(path).resolve().is_relative_to(Path.home().resolve())
        except (OSError, ValueError):
            return True
    try:
        return bool(os.stat(path).st_mode & (stat.S_IRGRP | stat.S_IROTH))
    except OSError:
        return False


def mount_type(path) -> str | None:
    """Linux: the file-system type of the longest mount point above `path` (/proc/mounts)."""
    best, kind, text = "", None, str(path)
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as mounts:
            for line in mounts:
                parts = line.split()
                if len(parts) < 3:
                    continue
                point = parts[1].replace("\\040", " ")
                if (text == point or text.startswith(point.rstrip("/") + "/")) and len(point) > len(best):
                    best, kind = point, parts[2]
    except OSError:
        return None
    return kind


def volume_kind(path) -> str | None:
    """"remote" (network share), "removable" (a disk that can be pulled), "fixed", or None when
    this system cannot tell. Windows asks `GetDriveTypeW`; Linux reads /proc/mounts; macOS
    looks at /Volumes and the local flag of the file system. Only a hint for a warning."""
    path = Path(path)
    text = str(path)
    if WINDOWS:
        if text.startswith("\\\\"):
            return "remote"
        import ctypes

        try:
            kind = ctypes.windll.kernel32.GetDriveTypeW((path.drive or text[:2]) + "\\")
        except (AttributeError, OSError):
            return None
        return {2: "removable", 3: "fixed", 4: "remote"}.get(kind)
    fs = mount_type(path) if sys.platform.startswith("linux") else None
    if fs and fs.startswith(REMOTE_FS):
        return "remote"
    if any(text == root or text.startswith(root + "/") for root in REMOVABLE_ROOTS):
        local = getattr(os, "ST_LOCAL", None)  # not defined by every Python: then it is not decided
        if local is not None and macos():
            try:
                if not os.statvfs(path).f_flag & local:
                    return "remote"
            except OSError:
                pass
        return "removable"
    return None


# --- copying a folder without being led elsewhere (the move, design §4.3) --------------------

def open_nofollow(path) -> int:
    """Open an existing file for reading; a link in the last place is refused (OSError).

    POSIX: `O_NOFOLLOW`. Windows has none: a link is refused beforehand, and after opening the
    handle must be the file `lstat` sees (same index and volume). **Unverified on Windows.**
    """
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if not WINDOWS:
        return os.open(path, flags | os.O_NOFOLLOW)
    if is_link(path):
        raise OSError(errno.ELOOP, "바로 가기(링크)입니다", str(path))
    fd = os.open(path, flags)
    try:
        opened, seen = os.fstat(fd), os.lstat(path)
        if opened.st_ino and seen.st_ino and (opened.st_ino, opened.st_dev) != (seen.st_ino, seen.st_dev):
            raise OSError(errno.ELOOP, "열려는 사이에 바뀐 파일입니다", str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd


def fsync_dir(path) -> None:
    """Make the entries of a folder (a new or renamed file) durable. POSIX only, and best effort:
    some file systems refuse it. Windows has no such call."""
    if WINDOWS:
        return
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def create_exclusive(path, mode: int) -> int:
    """Create a new file for writing; FileExistsError if anything is there, a link included."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.open(path, flags, mode)


# --- the folder browser (design §5) -----------------------------------------------------------

HIDDEN_ATTRIBUTES = 0x2 | 0x4  # FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_SYSTEM


def hidden(entry) -> bool:
    """A `DirEntry` that Windows marks hidden or system. POSIX has no such attribute (dot names are the caller's rule)."""
    if not WINDOWS:
        return False
    try:
        return bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & HIDDEN_ATTRIBUTES)
    except OSError:
        return True  # what cannot be looked at is not offered


def known_folder(folder_id: str) -> Path | None:
    """The current user's Windows shell folder, including a redirected location."""
    if not WINDOWS:
        return None
    import ctypes
    import uuid

    ole = ctypes.windll.ole32
    result = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if result not in (0, 1, -2147417850):  # RPC_E_CHANGED_MODE: the thread already has COM
        return None
    name = ctypes.c_void_p()
    try:
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(folder_id).bytes_le)
        # KF_FLAG_DONT_VERIFY lets the shortcut appear even when a redirected share is offline.
        found = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0x4000, None, ctypes.byref(name))
        return Path(ctypes.wstring_at(name)) if found == 0 and name.value else None
    finally:
        if name.value:
            ole.CoTaskMemFree(name)
        if result in (0, 1):
            ole.CoUninitialize()


def drives() -> list[str]:
    """Windows drive roots (`C:\\`): `os.listdrives` (3.12) or `GetLogicalDrives`."""
    if not WINDOWS:
        return []
    if hasattr(os, "listdrives"):
        return list(os.listdrives())
    import ctypes

    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        return []
    return [f"{chr(65 + index)}:\\" for index in range(26) if mask >> index & 1]


def list_roots() -> list[dict]:
    """Where the folder browser may start, as `{"path", "label"}`: home, the drives (Windows) or `/`
    and the mounted disks (/Volumes, /media/<user>, /run/media/<user>, /mnt)."""
    found = [{"path": str(Path.home()), "label": "홈"}]
    if WINDOWS:
        return found + [{"path": drive, "label": drive} for drive in drives()]
    found.append({"path": "/", "label": "/"})
    try:
        import getpass

        user = getpass.getuser()
    except (ImportError, KeyError, OSError):
        user = os.environ.get("USER", "")
    for base in filter(None, ["/Volumes", f"/media/{user}" if user else "", f"/run/media/{user}" if user else "", "/mnt"]):
        with contextlib.suppress(OSError):
            with os.scandir(base) as entries:
                names = sorted(entry.name for entry in entries if entry.is_dir() and not entry.name.startswith("."))
            found += [{"path": f"{base}/{name}", "label": name} for name in names]
    return found


# --- a lock file held while a process works ----------------------------------------------------------

def try_lock(handle) -> bool:
    """Take the lock of an open file without waiting; the system drops it when the process ends."""
    try:
        if WINDOWS:
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock(handle) -> None:
    with contextlib.suppress(OSError):
        if WINDOWS:
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def physical_cores() -> int:
    """The processor's physical cores where that can be told cheaply (macOS, Linux), else half of the
    logical ones (Windows: most PCs run two threads a core). At least 1."""
    logical = os.cpu_count() or 1
    with contextlib.suppress(Exception):
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.physicalcpu"], capture_output=True, text=True, timeout=3).stdout
            return max(1, int(out.strip()))
        if sys.platform.startswith("linux"):
            cores = set(re.findall(r"physical id\s*:\s*(\d+)[\s\S]*?core id\s*:\s*(\d+)",
                                   Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")))
            if cores:
                return len(cores)
    return max(1, logical // 2 if logical >= 4 else logical)


def peak_rss_mb() -> float | None:
    """The most memory (resident set) this process has held, in MB; None where it cannot be told."""
    with contextlib.suppress(Exception):
        if WINDOWS:
            return _windows_memory()[1]
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)  # bytes on macOS, KB elsewhere
    return None


def rss_mb() -> float | None:
    """The memory (resident set) this process holds now, in MB; None where it cannot be told."""
    with contextlib.suppress(Exception):
        if WINDOWS:
            return _windows_memory()[0]
        statm = Path("/proc/self/statm")
        if statm.is_file():
            return round(int(statm.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576, 1)
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, timeout=3).stdout
        return round(int(out.strip()) / 1024, 1)
    return None


def _windows_memory() -> tuple[float, float]:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]

    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE  # the pseudo handle -1: not cut to a 32-bit int on x64
    try:  # kernel32 has it as K32GetProcessMemoryInfo since Windows 7; psapi.dll keeps the old name
        info = kernel32.K32GetProcessMemoryInfo
    except AttributeError:
        info = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    info.restype = wintypes.BOOL
    if not info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo")
    return round(counters.WorkingSetSize / 1048576, 1), round(counters.PeakWorkingSetSize / 1048576, 1)


def on_battery() -> bool:
    """Whether the PC runs on its battery now (자동 업데이트 of 의미 검색 waits then). Raises when it cannot tell."""
    if WINDOWS:
        import ctypes

        class Power(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                        ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                        ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]

        power = Power()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power)):
            return False
        return power.ACLineStatus == 0
    if sys.platform == "darwin":
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3).stdout
        return "'Battery Power'" in out
    supplies = Path("/sys/class/power_supply")
    mains = [p for p in supplies.glob("*") if (p / "type").is_file() and (p / "type").read_text().strip() == "Mains"]
    return bool(mains) and all((p / "online").read_text().strip() == "0" for p in mains if (p / "online").is_file())
