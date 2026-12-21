"""The system's own file and folder dialog, opened by the askdb server on the PC it runs on, and the
rules a picked or typed path must pass (design: native file dialog + OS-style paths).

A dialog is a child process: PowerShell (Windows), osascript (macOS), zenity or kdialog (Linux).
What the person or the page gives (title, first folder, file name, filters) never becomes program
text: PowerShell reads it from environment variables, osascript and zenity/kdialog from their
argument lists, and each script is a constant. When no dialog can be shown the answer is
"fallback", and the page offers its own browser (`list_dir`).

`run` is the one seam to the system; tests replace it.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import ntpath
import os
import re
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import backends, location, osdep, shellfind

KINDS = ("folder", "file", "files", "save")
TITLES = {"folder": "폴더 선택", "file": "파일 선택", "files": "파일 선택", "save": "저장할 위치 선택"}
MAX_TITLE, MAX_INITIAL, MAX_NAME, MAX_FILTERS, MAX_FILTER_NAME, MAX_PATTERNS = 100, 1000, 255, 10, 60, 20
PATTERN = re.compile(r"\*\.[A-Za-z0-9]{1,10}|\*")
CHECK_SECONDS = 10.0  # a folder on a share that does not answer is "응답 없음", not a hang
LIST_LIMIT = 500  # rows per page in the selection window
LIST_SCAN_SECONDS = 3.0  # within the route's five-second budget, even on a large share
MAX_LIST_QUERY = 160
OUTLOOK = (".pst", ".ost")  # read by themselves: they may lie where no folder may be a source (web.folder_target)
CANCELLED_WIN = -2147023673  # HRESULT_FROM_WIN32(ERROR_CANCELLED), as a signed int

BAD_KIND = "kind 는 folder, file, files, save 중 하나입니다."
BAD_TITLE = f"title: 제어 문자 없는 {MAX_TITLE}자 이하의 문자열이어야 합니다."
BAD_INITIAL = f"initial: {MAX_INITIAL}자 이하의 문자열이어야 합니다."
BAD_NAME = f"name: 제어 문자와 경로 구분자 없는 {MAX_NAME}자 이하의 이름이어야 합니다."
BAD_FILTERS = (f"filters: {{name, patterns}} {MAX_FILTERS}개까지, 이름은 {MAX_FILTER_NAME}자 이하, "
               "패턴은 *.확장자 또는 * 입니다.")


class PickError(Exception):
    """A request this module refuses: `code` for the page, the message for the person."""

    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.code = code


class Busy(PickError):
    def __init__(self):
        super().__init__("이미 열린 선택 창이 있습니다. 먼저 닫으세요.", "busy")


# --- input ------------------------------------------------------------------------------------

def _control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


@dataclass
class Options:
    kind: str
    title: str
    initial: str = ""  # an existing absolute folder, or ""
    name: str = ""  # the suggested file name of `save`
    filters: list[dict] = field(default_factory=list)  # [{"name", "patterns": ["*.pst", ...]}]

    @property
    def extensions(self) -> list[str]:
        """Lower-case extensions without the dot; empty when anything goes (no filter, or `*`)."""
        found = [pattern[2:].lower() for item in self.filters for pattern in item["patterns"] if pattern != "*"]
        if not found or any(pattern == "*" for item in self.filters for pattern in item["patterns"]):
            return []
        return list(dict.fromkeys(found))


def options(kind, title=None, filters=None, initial=None, name=None) -> Options:
    """Checked request values. A first folder that is not an existing absolute folder is dropped
    (the dialog then starts where the system wants); everything else wrong is a PickError."""
    if kind not in KINDS:
        raise PickError(BAD_KIND, "bad_kind")
    if title is None or title == "":
        title = TITLES[kind]
    if not isinstance(title, str) or len(title) > MAX_TITLE or _control(title):
        raise PickError(BAD_TITLE, "bad_title")
    if initial is None:
        initial = ""
    if not isinstance(initial, str) or len(initial) > MAX_INITIAL:
        raise PickError(BAD_INITIAL, "bad_initial")
    initial = osdep.clean_typed(initial) if initial.strip() and not _control(initial) else ""
    try:
        usable = bool(initial) and os.path.isabs(initial) and os.path.isdir(initial)
    except (OSError, ValueError):
        usable = False
    initial = initial if usable else ""
    if name is None:
        name = ""
    if (not isinstance(name, str) or len(name) > MAX_NAME or _control(name) or "/" in name or "\\" in name
            or name in (".", "..")):
        raise PickError(BAD_NAME, "bad_name")
    given = [] if filters is None else filters
    if not isinstance(given, list) or len(given) > MAX_FILTERS:
        raise PickError(BAD_FILTERS, "bad_filters")
    checked = []
    for item in given:
        if not isinstance(item, dict):
            raise PickError(BAD_FILTERS, "bad_filters")
        label, patterns = item.get("name", ""), item.get("patterns")
        if (not isinstance(label, str) or len(label) > MAX_FILTER_NAME or not isinstance(patterns, list)
                or not 1 <= len(patterns) <= MAX_PATTERNS
                or not all(isinstance(p, str) and PATTERN.fullmatch(p) for p in patterns)):
            raise PickError(BAD_FILTERS, "bad_filters")
        checked.append({"name": _label(label) or "파일", "patterns": list(dict.fromkeys(patterns))})
    return Options(kind=kind, title=title, initial=initial, name=unicodedata.normalize("NFC", name),
                   filters=checked if kind != "folder" else [])


def _label(text: str) -> str:
    """A filter's name with nothing a filter syntax gives a meaning to: `|` (WinForms), `(` `)`
    (pywebview), control characters."""
    return re.sub(r"\s+", " ", re.sub(r"[|()\x00-\x1f\x7f]", " ", text)).strip()


def winforms_filter(opts: Options) -> str:
    """`이름 (*.pst;*.ost)|*.pst;*.ost|…` for OpenFileDialog/SaveFileDialog, or "" for none."""
    parts = []
    for item in opts.filters:
        patterns = ";".join("*.*" if p == "*" else p for p in item["patterns"])
        parts += [f"{item['name']} ({patterns})", patterns]
    return "|".join(parts)


# --- the dialogs ------------------------------------------------------------------------------

# Constant: nothing is ever put into it. The values arrive as ASKDB_PICK_* environment variables.
# A hidden, top-most owner window brings the dialog in front of the browser or the askdb window.
# A folder is picked with the modern dialog (IFileOpenDialog with FOS_PICKFOLDERS) through a small
# COM declaration; if that cannot be compiled or shown, with FolderBrowserDialog.
# **Unverified on a real Windows PC.**
POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$source = @'
using System;
using System.Runtime.InteropServices;
namespace AskdbPick {
  [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")] class FileOpenDialogCoClass {}
  [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IFileDialog {
    [PreserveSig] int Show(IntPtr parent);
    void SetFileTypes(uint count, IntPtr specs);
    void SetFileTypeIndex(uint index);
    void GetFileTypeIndex(out uint index);
    void Advise(IntPtr events, out uint cookie);
    void Unadvise(uint cookie);
    void SetOptions(uint options);
    void GetOptions(out uint options);
    void SetDefaultFolder(IShellItem item);
    void SetFolder(IShellItem item);
    void GetFolder(out IShellItem item);
    void GetCurrentSelection(out IShellItem item);
    void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
    void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string name);
    void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
    void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
    void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
    void GetResult(out IShellItem item);
    void AddPlace(IShellItem item, int where);
    void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string extension);
    void Close(int result);
    void SetClientGuid(ref Guid guid);
    void ClearClientData();
    void SetFilter(IntPtr filter);
  }
  [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IShellItem {
    void BindToHandler(IntPtr context, ref Guid handler, ref Guid riid, out IntPtr found);
    void GetParent(out IShellItem parent);
    void GetDisplayName(uint form, [MarshalAs(UnmanagedType.LPWStr)] out string name);
    void GetAttributes(uint mask, out uint attributes);
    void Compare(IShellItem other, uint hint, out int order);
  }
  public static class Folder {
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    static extern void SHCreateItemFromParsingName(string path, IntPtr context, ref Guid riid, out IShellItem item);
    public static string[] Show(IntPtr owner, string title, string initial) {
      IFileDialog dialog = (IFileDialog)new FileOpenDialogCoClass();
      try {
        uint options;
        dialog.GetOptions(out options);
        dialog.SetOptions(options | 0x20 | 0x40 | 0x800);
        if (!String.IsNullOrEmpty(title)) dialog.SetTitle(title);
        if (!String.IsNullOrEmpty(initial)) {
          try {
            Guid riid = typeof(IShellItem).GUID;
            IShellItem start;
            SHCreateItemFromParsingName(initial, IntPtr.Zero, ref riid, out start);
            dialog.SetFolder(start);
          } catch (Exception) { }
        }
        int hr = dialog.Show(owner);
        if (hr == unchecked((int)0x800704C7)) return new string[0];
        if (hr != 0) Marshal.ThrowExceptionForHR(hr);
        IShellItem result;
        dialog.GetResult(out result);
        string path;
        result.GetDisplayName(0x80058000, out path);
        return new string[] { path };
      } finally {
        Marshal.ReleaseComObject(dialog);
      }
    }
  }
}
'@
try {
  Add-Type -AssemblyName System.Windows.Forms
  Add-Type -AssemblyName System.Drawing
  [System.Windows.Forms.Application]::EnableVisualStyles()
  $kind = [string]$env:ASKDB_PICK_KIND
  $title = [string]$env:ASKDB_PICK_TITLE
  $initial = [string]$env:ASKDB_PICK_INITIAL
  $filter = [string]$env:ASKDB_PICK_FILTER
  $name = [string]$env:ASKDB_PICK_NAME
  $owner = New-Object System.Windows.Forms.Form
  $owner.TopMost = $true
  $owner.ShowInTaskbar = $false
  $owner.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
  $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
  $owner.Location = New-Object System.Drawing.Point(-32000, -32000)
  $owner.Size = New-Object System.Drawing.Size(1, 1)
  $owner.Show()
  $owner.Activate()
  $paths = @()
  if ($kind -eq 'folder') {
    $shown = $false
    try {
      Add-Type -TypeDefinition $source -Language CSharp
      $paths = @([AskdbPick.Folder]::Show($owner.Handle, $title, $initial))
      $shown = $true
    } catch {
      $shown = $false
    }
    if (-not $shown) {
      $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
      $dialog.Description = $title
      $dialog.ShowNewFolderButton = $true
      if ($initial) { $dialog.SelectedPath = $initial }
      if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $paths = @($dialog.SelectedPath) }
    }
  } elseif ($kind -eq 'save') {
    $dialog = New-Object System.Windows.Forms.SaveFileDialog
    $dialog.Title = $title
    $dialog.OverwritePrompt = $true
    if ($filter) { $dialog.Filter = $filter }
    if ($initial) { $dialog.InitialDirectory = $initial }
    if ($name) { $dialog.FileName = $name }
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $paths = @($dialog.FileName) }
  } else {
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Title = $title
    $dialog.Multiselect = ($kind -eq 'files')
    $dialog.CheckFileExists = $true
    if ($filter) { $dialog.Filter = $filter }
    if ($initial) { $dialog.InitialDirectory = $initial }
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $paths = @($dialog.FileNames) }
  }
  $owner.Close()
  $paths = @($paths | Where-Object { $_ })
  if ($paths.Count -gt 0) {
    foreach ($one in $paths) { [Console]::Out.WriteLine("OK`t" + $one) }
  } else {
    [Console]::Out.WriteLine('CANCEL')
  }
  [Console]::Out.Flush()
  exit 0
} catch {
  [Console]::Error.WriteLine($_.Exception.Message)
  exit 2
}
"""

# Constant too: `on run argv` gets kind, title, first folder, file name and the extensions as
# separate arguments. `activate` brings the dialog to the front. User cancel is error -128.
OSASCRIPT = """on run argv
	set theKind to item 1 of argv
	set theTitle to item 2 of argv
	set theInitial to item 3 of argv
	set theName to item 4 of argv
	set theTypes to {}
	if (count of argv) > 4 then set theTypes to items 5 thru -1 of argv
	if theInitial is "" then set theInitial to POSIX path of (path to home folder)
	set theStart to POSIX file theInitial
	activate
	try
		if theKind is "folder" then
			set picked to choose folder with prompt theTitle default location theStart
		else if theKind is "save" then
			if theName is "" then
				set picked to choose file name with prompt theTitle default location theStart
			else
				set picked to choose file name with prompt theTitle default name theName default location theStart
			end if
		else
			set many to (theKind is "files")
			if theTypes is {} then
				set picked to choose file with prompt theTitle default location theStart multiple selections allowed many
			else
				set picked to choose file with prompt theTitle of type theTypes default location theStart multiple selections allowed many
			end if
		end if
	on error errorText number errorNumber
		if errorNumber is -128 then return "CANCEL"
		error errorText number errorNumber
	end try
	if class of picked is not list then set picked to {picked}
	set found to ""
	repeat with one in picked
		set found to found & "OK" & tab & (POSIX path of one) & linefeed
	end repeat
	return found
end run
"""


def encoded(script: str) -> str:
    """PowerShell's -EncodedCommand: base64 of UTF-16LE."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def powershell_path() -> str:
    """By full path: a bare name would also be looked for in the current folder."""
    return ntpath.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0",
                       "powershell.exe")


@dataclass
class Call:
    method: str
    argv: list[str]
    env: dict  # added to this process' environment
    windows: bool = False  # how the output is decoded
    cancel_codes: tuple = ()  # exit codes that mean the person closed the dialog


def build(method: str, opts: Options, home: str | None = None) -> Call:
    """The command of one dialog method. Values are arguments or environment, never program text."""
    home = home or str(Path.home())
    start = opts.initial or home
    if method == "powershell":
        argv = [powershell_path(), "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-EncodedCommand", encoded(POWERSHELL_SCRIPT)]
        env = {"ASKDB_PICK_KIND": opts.kind, "ASKDB_PICK_TITLE": opts.title, "ASKDB_PICK_INITIAL": opts.initial,
               "ASKDB_PICK_FILTER": winforms_filter(opts), "ASKDB_PICK_NAME": opts.name}
        return Call(method, argv, env, windows=True)
    if method == "osascript":
        argv = ["/usr/bin/osascript", "-e", OSASCRIPT, opts.kind, opts.title, opts.initial, opts.name,
                *opts.extensions]
        return Call(method, argv, {})
    if method == "zenity":
        argv = ["zenity", "--file-selection", f"--title={opts.title}"]
        if opts.kind == "folder":
            argv.append("--directory")
        if opts.kind == "files":
            argv += ["--multiple", "--separator=\n"]
        if opts.kind == "save":
            argv += ["--save", "--confirm-overwrite"]
        target = start.rstrip("/") + "/" + (opts.name if opts.kind == "save" else "")
        argv.append(f"--filename={target}")
        for item in opts.filters:
            argv.append(f"--file-filter={item['name']} | {' '.join(item['patterns'])}")
        return Call(method, argv, {}, cancel_codes=(1,))
    if method == "kdialog":
        argv = ["kdialog", "--title", opts.title]
        spec = " ".join(p for item in opts.filters for p in item["patterns"])
        if opts.kind == "folder":
            argv += ["--getexistingdirectory", start]
        elif opts.kind == "save":
            argv += ["--getsavefilename", os.path.join(start, opts.name) if opts.name else start]
            if spec:
                argv.append(spec)
        else:
            argv += ["--getopenfilename", start]
            if spec:
                argv.append(spec)
            if opts.kind == "files":
                argv += ["--multiple", "--separate-output"]
        return Call(method, argv, {}, cancel_codes=(1,))
    raise ValueError(f"알 수 없는 방법입니다: {method}")


def plan(kind: str, opts: Options | None, os_kind: str, which: Callable[[str], str | None]) -> list[str]:
    """The dialog methods to try, in order, for this system: an empty list means none can be shown."""
    if os_kind == "windows":
        return ["powershell"]
    if os_kind == "mac":
        return ["osascript"]
    return [name for name in ("zenity", "kdialog") if which(name)]


def parse(call: Call, code: int | None, out: bytes, err: bytes) -> tuple[str, list[str] | str]:
    """("picked", paths) | ("cancelled", "") | ("failed", why)."""
    text = shellfind.decode(out or b"", call.windows)
    lines = [unicodedata.normalize("NFC", line.rstrip("\r")) for line in text.split("\n")]
    if call.method in ("powershell", "osascript"):
        picked = [line[3:] for line in lines if line.startswith("OK\t") and line[3:]]
        if code == 0 and picked:
            return "picked", picked
        if code == 0 and any(line.strip() == "CANCEL" for line in lines):
            return "cancelled", ""
    else:
        if code == 0:
            picked = [line for line in lines if line.strip()]
            if picked:
                return "picked", picked
            return "cancelled", ""
        if code in call.cancel_codes:
            return "cancelled", ""
    why = shellfind.decode(err or b"", call.windows).strip().splitlines()
    return "failed", f"{call.method}: " + (why[-1][:300] if why else f"종료 코드 {code}")


# --- running a dialog -------------------------------------------------------------------------

class Handle:
    """The one process of a dialog, so that `cancel` can end it from another thread."""

    def __init__(self):
        self.process = None
        self.cancelled = False
        self.lock = threading.Lock()

    def cancel(self) -> None:
        with self.lock:
            self.cancelled = True
            process = self.process
        if process is not None and process.poll() is None:  # never a reaped pid: it may be another's by now
            osdep.kill_tree(process.pid, True)
            if osdep.WINDOWS and process.poll() is None:  # taskkill itself failed
                with contextlib.suppress(OSError):
                    process.kill()


def run(argv: list[str], env: dict, timeout: float | None = None, handle: Handle | None = None
        ) -> tuple[int | None, bytes, bytes]:
    """Start `argv` (no shell) with `env` added, wait for it (no limit unless `timeout`), and give
    (return code, stdout, stderr). A cancelled `handle` stops it; then the code is None."""
    handle = handle or Handle()
    options = osdep.hidden_options()
    full = {**os.environ, **env}
    if osdep.WINDOWS:
        full["NoDefaultCurrentDirectoryInExePath"] = "1"
    with handle.lock:
        if handle.cancelled:
            return None, b"", b""
        process = handle.process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE, env=full, **options)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        osdep.kill_tree(process.pid, True)
        with contextlib.suppress(OSError):
            process.kill()
        out, err = process.communicate()
        return None, out, err
    return (None if handle.cancelled else process.returncode), out, err


def result_of(paths: list[str], kind: str | None = None) -> dict:
    canonical = [osdep.clean_typed(path, kind) for path in paths]
    return {"status": "picked", "paths": canonical, "display": [osdep.display_path(p, kind) for p in canonical]}


def chain(opts: Options, handle: Handle, runner=run, os_kind: str | None = None, which=osdep.which) -> dict:
    """Try each method of `plan` until one shows a dialog; the answer of the page."""
    os_kind = os_kind or osdep.os_kind()
    methods = plan(opts.kind, opts, os_kind, which)
    if not methods:
        return {"status": "fallback", "reason": "no_dialog", "detail": "이 PC에서 띄울 수 있는 선택 창이 없습니다."}
    failures = []
    for method in methods:
        if handle.cancelled:
            return {"status": "cancelled"}
        call = build(method, opts)
        try:
            code, out, err = runner(call.argv, call.env, None, handle)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            failures.append(f"{method}: {type(exc).__name__}")
            continue
        if handle.cancelled:
            return {"status": "cancelled"}
        outcome, value = parse(call, code, out, err)
        if outcome == "picked":
            return result_of(value, os_kind)
        if outcome == "cancelled":
            return {"status": "cancelled"}
        failures.append(value)
    return {"status": "fallback", "reason": "failed", "detail": "; ".join(failures)[:600]}


class Picker:
    """One per app: at most one dialog at a time, which `cancel` can close."""

    def __init__(self, runner=run, os_kind: str | None = None, which=osdep.which):
        self.runner, self.os_kind, self.which = runner, os_kind, which
        self.lock = threading.Lock()
        self.current: dict | None = None  # {"kind", "since", "handle"}

    def state(self) -> dict:
        with self.lock:
            now = self.current
            return {"open": now is not None, "kind": now["kind"] if now else None, "since": now["since"] if now else None}

    def cancel(self) -> bool:
        with self.lock:
            now = self.current
        if now is None:
            return False
        now["handle"].cancel()
        return True

    async def start(self, kind, title=None, filters=None, initial=None, name=None) -> dict:
        """Show the dialog and wait for it with no time limit: the event loop stays free, the work is
        on a thread of its own (not the shared pool, which a long dialog would hold)."""
        # In a thread: whether the first folder exists is asked of the disk, which may be a dead share.
        opts = await asyncio.to_thread(options, kind, title, filters, initial, name)
        handle = Handle()
        with self.lock:
            if self.current is not None:
                raise Busy()
            self.current = {"kind": opts.kind, "since": time.time(), "handle": handle}
        loop = asyncio.get_running_loop()
        done: asyncio.Future = loop.create_future()

        def work() -> None:
            try:
                found = chain(opts, handle, self.runner, self.os_kind, self.which)
            except Exception as exc:  # never leaves the request waiting
                found = {"status": "fallback", "reason": "failed", "detail": f"{type(exc).__name__}: {exc}"[:300]}
            loop.call_soon_threadsafe(lambda: done.done() or done.set_result(found))

        thread = threading.Thread(target=work, name="askdb-pick", daemon=True)
        try:
            thread.start()
            return await done
        except asyncio.CancelledError:
            handle.cancel()
            raise
        finally:
            with self.lock:
                if self.current is not None and self.current["handle"] is handle:
                    self.current = None


# --- what a picked or typed path must be --------------------------------------------------------

TEXTS = {
    "relative": "전체 경로를 입력하세요.",
    "missing_folder": "폴더가 없습니다.",
    "missing_file": "파일이 없습니다.",
    "not_dir": "폴더가 아닙니다.",
    "not_file": "파일이 아닙니다.",
    "system": "시스템 폴더나 보호된 폴더는 고를 수 없습니다.",
    "own": "askdb의 설정 폴더나 프로그램 폴더는 고를 수 없습니다.",
    "root": "드라이브나 홈 폴더 자체는 고를 수 없습니다. 그 안의 폴더를 고르세요.",
    "contains_blocked": "보호된 폴더를 품고 있는 폴더는 고를 수 없습니다. 더 안쪽 폴더를 고르세요.",
    "timeout": "응답 없음: 확인하는 데 너무 오래 걸립니다. 연결을 확인하세요.",
}
PURPOSES = ("source", *location.PURPOSES)


def _why(exc: OSError) -> str:
    return {13: "권한이 없습니다", 1: "권한이 없습니다", 2: "없습니다", 20: "폴더가 아닙니다"}.get(
        exc.errno or 0) or exc.strerror or type(exc).__name__


def _within(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b)


def own_roots() -> list[Path]:
    """askdb's own folders: its settings, and the installed program (and its bundled data)."""
    found = []
    for item in (backends.settings_path().parent, osdep.program_dir(), osdep.bundled_dir()):
        if item is not None:
            with contextlib.suppress(OSError, RuntimeError):
                found.append(Path(item).resolve())
    return found


def _readable(real: Path, folder: bool) -> str | None:
    """Why `real` cannot be read, or None."""
    if not os.access(real, os.R_OK):
        return "권한이 없습니다"
    try:
        if folder:
            with os.scandir(real) as entries:
                next(entries, None)
        else:
            with open(real, "rb") as handle:
                handle.read(1)
    except OSError as exc:
        return _why(exc)
    return None


def _survey(typed: Path, want: str, purpose: str | None) -> dict:
    """The file-system part of `check_path` (it may hang on a dead share: run with a time limit)."""
    out = {"problems": [], "warnings": [], "kind": "missing", "path": str(typed)}

    def problem(code: str, text: str | None = None) -> None:
        if all(item["code"] != code for item in out["problems"]):
            out["problems"].append({"code": code, "text": text or TEXTS[code]})

    def warn(code: str, text: str) -> None:
        if all(item["code"] != code for item in out["warnings"]):
            out["warnings"].append({"code": code, "text": text})

    try:
        real = typed.resolve()
    except (OSError, RuntimeError):
        problem("missing_folder" if want == "folder" else "missing_file")
        return out
    out["path"] = str(real)
    try:
        exists = real.exists()
        is_dir = exists and real.is_dir()
    except OSError:
        exists = is_dir = False
    if not exists:
        problem("missing_folder" if want == "folder" else "missing_file")
    else:
        out["kind"] = "folder" if is_dir else "file"
        if want == "folder" and not is_dir:
            problem("not_dir")
        elif want == "file" and is_dir:
            problem("not_file")
        reason = _readable(real, is_dir)
        if reason:
            problem("unreadable", f"읽을 수 없습니다 ({reason}).")
    outlook = out["kind"] == "file" and real.suffix.lower() in OUTLOOK
    blocked = osdep.blocked_roots()
    if any(_within(real, root) for root in location.system_roots()) or (
            not outlook and any(_within(real, root) for root in blocked)):
        problem("system")
    if any(_within(real, root) for root in own_roots()):
        problem("own")
    if out["kind"] == "folder" and purpose == "source":
        with contextlib.suppress(OSError, RuntimeError):
            home = Path.home().resolve()
            if real.parent == real or real == home or home.is_relative_to(real):
                problem("root")
        if any(root.is_relative_to(real) and root != real for root in blocked):
            problem("contains_blocked")
    if osdep.windows_paths() and len(str(real)) >= osdep.MAX_PATH:
        warn("long", f"경로가 깁니다 (Windows {osdep.MAX_PATH}자 제한). 안의 파일을 읽지 못할 수 있습니다.")
    with contextlib.suppress(OSError):
        if any(osdep.is_link(part) for part in (typed, *typed.parents) if part.parent != part and os.path.lexists(part)):
            warn("link", f"바로 가기(링크)를 거친 경로입니다. 실제 위치: {osdep.display_path(real)}")
    place = real if out["kind"] == "folder" else real.parent
    if exists:
        with contextlib.suppress(OSError):
            for item in location.warnings_of(place):
                warn(item["code"], item["text"])
    if exists and is_dir and purpose in location.PURPOSES:
        report = location.check(str(real), purpose, None)
        for item in report["problems"]:
            problem(item["code"], item["text"])
        for item in report["warnings"]:
            warn(item["code"], item["text"])
    return out


def check_path(path, want: str = "either", purpose: str | None = None, project_sources=None,
               names: str | None = None, timeout: float = CHECK_SECONDS) -> dict:
    """Every rule about a path the person picked or typed, as a report:
    {"path", "display", "kind": folder|file|missing, "problems", "warnings", "duplicate"}.
    `names` is the system whose file-name rules apply (this one; tests name "windows");
    `project_sources` are the paths already added, for `duplicate`."""
    kind = osdep.os_kind()
    names = names or kind
    if want not in ("folder", "file", "either"):
        raise PickError("want 은 folder, file, either 중 하나입니다.", "bad_want")
    if purpose is not None and purpose not in PURPOSES:
        raise PickError(f"purpose 는 {', '.join(PURPOSES)} 중 하나입니다.", "bad_purpose")
    raw = path if isinstance(path, str) else ""
    text = "" if len(raw) > MAX_INITIAL or _control(raw) else osdep.clean_typed(raw, kind)
    report = {"path": text, "display": osdep.display_path(text, kind), "kind": "missing", "problems": [],
              "warnings": [], "duplicate": False}
    if not text or not os.path.isabs(text) or osdep.WINDOWS and not (text.startswith("\\\\") or text[1:3] == ":\\"):
        report["problems"].append({"code": "relative", "text": TEXTS["relative"]})
        return report
    if names == "windows":
        for code, name in osdep.windows_name_problems(text):
            words = (f"Windows에서 쓸 수 없는 이름입니다: {name}" if code == "reserved"
                     else f"끝이 점이나 공백인 이름은 Windows에서 쓸 수 없습니다: {name}")
            report["problems"].append({"code": code, "text": words})
            break
    box: list[dict] = []

    def work() -> None:
        try:
            box.append(_survey(Path(text), want, purpose))
        except Exception as exc:  # never leaves the caller without an answer
            box.append({"problems": [{"code": "unreadable", "text": f"읽을 수 없습니다 ({type(exc).__name__})."}],
                        "warnings": [], "kind": "missing", "path": text})

    thread = threading.Thread(target=work, name="askdb-pick-check", daemon=True)
    thread.start()
    thread.join(timeout)
    if not box:
        report["problems"].append({"code": "timeout", "text": TEXTS["timeout"]})
        return report
    found = box[0]
    report["path"] = osdep.display_path(found["path"], kind) if found["kind"] != "missing" else text
    report["display"] = osdep.display_path(report["path"], kind)
    report["kind"] = found["kind"]
    report["problems"] += found["problems"]
    report["warnings"] = found["warnings"]
    keys = {osdep.path_key(item, kind) for item in project_sources or [] if isinstance(item, str) and item}
    report["duplicate"] = bool(keys) and (osdep.path_key(report["path"], kind) in keys
                                          or osdep.path_key(text, kind) in keys)
    return report


# --- the page's own browser, when no dialog can be shown ----------------------------------------

def list_roots() -> list[dict]:
    """User shortcuts, drives and recent storage paths. Check a drive when it is opened."""
    home = Path.home()
    found = [{"path": str(home), "label": "홈", "group": "quick"}]
    for label, name, folder_id in (
        ("바탕 화면", "Desktop", "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"),
        ("문서", "Documents", "FDD39AD0-238F-46AF-ADB4-6C85480369C7"),
        ("다운로드", "Downloads", "374DE290-123F-4565-9164-39C4925E467B"),
    ):
        redirected = osdep.known_folder(folder_id)
        if redirected or (home / name).is_dir():
            found.append({"path": str(redirected or home / name), "label": label, "group": "quick"})
    if osdep.WINDOWS:
        for variable, label in (("OneDrive", "OneDrive"), ("OneDriveCommercial", "OneDrive (회사)")):
            path = os.environ.get(variable, "")
            if os.path.isabs(path):
                found.append({"path": path, "label": label, "group": "quick"})
    found += [{**item, "group": "drive"} for item in osdep.list_roots() if item["path"] != str(home)]
    default = location.default_workspace(osdep.frozen()).parent
    if default.is_dir():
        found.append({"path": str(default), "label": default.name or str(default), "group": "quick"})
    found += [{"path": text, "label": Path(text).name or text, "group": "recent"} for text in location.read()[0]["recent"]]
    seen, roots = set(), []
    for item in found:
        key = osdep.path_key(item["path"])
        if key not in seen:
            seen.add(key)
            roots.append({**item, "display": osdep.display_path(item["path"])})
    return roots


def outlook_cache_dir() -> Path | None:
    """The Windows Outlook data directory, when it exists at the expected location."""
    local = os.environ.get("LOCALAPPDATA", "")
    if not osdep.WINDOWS or not os.path.isabs(local):
        return None
    with contextlib.suppress(OSError, RuntimeError):
        expected = Path(local).resolve() / "Microsoft" / "Outlook"
        if (not any(_within(expected, root) for root in location.system_roots())
                and expected.is_dir() and expected.resolve() == expected):
            return expected
    return None


def list_dir(path: str | None, files: bool = False, filters=None, *,
             query: str = "", offset: int = 0, show_hidden: bool = False) -> dict:
    """Search the current folder, with one page of results. Protected directories are excluded.
    Hidden ordinary folders can be shown explicitly. The path is validated before every listing."""
    if not isinstance(query, str) or len(query) > MAX_LIST_QUERY or _control(query):
        raise PickError(f"검색어는 {MAX_LIST_QUERY}자 이하로 입력하세요.", "bad_query")
    if type(offset) is not int or offset < 0:
        raise PickError("목록의 시작 위치가 올바르지 않습니다.", "bad_offset")
    needle = unicodedata.normalize("NFC", query).strip().casefold()
    opts = options("files", None, filters)
    wanted = tuple("." + ext for ext in opts.extensions)
    cache = outlook_cache_dir() if files and wanted and all(ext in OUTLOOK for ext in wanted) else None
    if path is None:
        roots = list_roots()
        if cache is not None:
            roots.append({"path": str(cache), "display": osdep.display_path(cache), "label": "Outlook 데이터", "group": "quick"})
        return {"path": None, "display": None, "parent": None, "roots": roots, "dirs": [], "files": [],
                "truncated": False, "total": 0, "next": None}
    report = check_path(path, "folder")
    folder = Path(report["path"])
    cache_only = cache is not None and folder == cache
    # Only these data files can be registered separately from AppData. The picker lists their
    # names in this one directory, with no navigation into AppData or its subfolders.
    problems = [item for item in report["problems"] if not (cache_only and item["code"] == "system")]
    if problems:
        raise PickError(problems[0]["text"], "problems")
    barred = [*location.system_roots(), *osdep.blocked_roots(), *own_roots()]
    rows = []
    deadline = time.monotonic() + LIST_SCAN_SECONDS
    truncated = False
    with os.scandir(folder) as entries:
        for entry in entries:
            if time.monotonic() >= deadline:
                truncated = True
                break
            name = unicodedata.normalize("NFC", entry.name)
            if needle not in name.casefold() or (not show_hidden and name.startswith((".", "$"))):
                continue
            try:
                attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) if osdep.WINDOWS else 0
                if attrs & 0x4 or (not show_hidden and attrs & 0x2):  # Windows system / hidden attributes
                    continue
                link = osdep.is_link(entry.path)
                if entry.is_dir():
                    if cache_only or (not link and any(_within(folder / entry.name, bar) for bar in barred)):
                        continue
                    rows.append((True, name, not link))
                elif files and not link and entry.is_file():
                    if wanted and not name.lower().endswith(wanted):
                        continue
                    rows.append((False, name, entry.stat().st_size))
            except OSError:
                continue
    rows.sort(key=lambda row: (not row[0], row[1].casefold(), row[1]))
    end = offset + LIST_LIMIT
    page = rows[offset:end]
    parent = None if cache_only or folder.parent == folder else str(folder.parent)
    return {"path": str(folder), "display": osdep.display_path(folder), "parent": parent,
            "dirs": [{"name": name, "enter": value} for is_dir, name, value in page if is_dir],
            "files": [{"name": name, "size": value} for is_dir, name, value in page if not is_dir],
            "total": len(rows), "next": end if end < len(rows) else None, "truncated": truncated}
