"""The last resort for finding Claude Code: asking the person's own shells where `claude` is.

Used only when the usual search (PATH of this process and of the registry, App Paths, the installers'
folders) found nothing usable. **Not run on the real company PC yet.** Every command is a fixed argument
list written here: nothing a person typed, and nothing a shell printed, is ever passed to a shell. What
the shells print is only read as text for candidate paths; each candidate is then checked by the caller
(an existing regular file, a `.cmd` read without cmd.exe, `--version` started as an argument list and
saying "Claude Code") before it is used.

In order, on Windows: `claude --version` by its bare name (CreateProcess' own PATH lookup), `where.exe`,
`cmd.exe /d /c where`, PowerShell without and then with the person's profile (an alias or a function
defined there), PowerShell 7 the same way. On macOS/Linux: the bare name, then the login shell
(`$SHELL -i -l -c 'command -v claude'`). Each has a time limit and an output limit.

Pure apart from `run_capped`: the tests pass their own runner and checker.
"""
from __future__ import annotations

import codecs
import locale
import ntpath
import os
import re
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass, field

from . import osdep

NAME = "claude"
MAX_OUT = 64 * 1024  # bytes read of one answer; the rest is not read
MAX_CANDIDATES = 12  # paths tried of one answer
QUICK, SLOW = 8, 15  # seconds: a plain lookup; a shell that loads the person's profile
SHELLS = ("bash", "zsh", "sh", "dash", "ksh", "fish")  # login shells asked on macOS/Linux

# One fixed PowerShell script. Each command named claude: an alias is followed to what it names; a program
# or script gives its path; a function gives its body (on one line), whose paths are read as text.
PS_SCRIPT = ("$ErrorActionPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
             "foreach($c in @(Get-Command claude -All)){$t=$c;$n=0;"
             "while($t -and $t.CommandType -eq 'Alias' -and $n -lt 8){$t=$t.ResolvedCommand;$n++};"
             "if(-not $t){continue};$k=[string]$c.CommandType;"
             "if($t.CommandType -eq 'Function'){'FUNC|'+$k+'|'+($t.Definition -replace '[\\r\\n]+',' ')}"
             "elseif($t.Path){'PATH|'+$k+'|'+$t.Path}elseif($t.Source){'PATH|'+$k+'|'+$t.Source}}")

LABELS = {"direct": "claude 를 이름만으로 바로 실행", "where": "where.exe", "cmd": "cmd",
          "powershell": "PowerShell (프로필 없이)", "powershell_profile": "PowerShell (프로필 포함)",
          "pwsh": "PowerShell 7 (프로필 없이)", "pwsh_profile": "PowerShell 7 (프로필 포함)", "shell": "로그인 셸"}
# What the settings say of a saved path found this way (method key -> words).
FOUND_WORDS = {"direct": "이름만으로 실행해 찾음", "where": "where.exe 로 찾음", "cmd": "cmd에서 찾음",
               "powershell": "PowerShell에서 찾음", "powershell_profile": "PowerShell 프로필에서 찾음",
               "powershell_profile_alias": "PowerShell 프로필 별칭에서 찾음",
               "powershell_profile_function": "PowerShell 프로필 함수에서 찾음",
               "pwsh": "PowerShell 7에서 찾음", "pwsh_profile": "PowerShell 7 프로필에서 찾음",
               "pwsh_profile_alias": "PowerShell 7 프로필 별칭에서 찾음",
               "pwsh_profile_function": "PowerShell 7 프로필 함수에서 찾음",
               "shell": "로그인 셸에서 찾음", "shell_alias": "로그인 셸 별칭에서 찾음"}
NOTHING_WIN = "cmd/PowerShell에서 물어봤지만 claude를 찾지 못했습니다."
NOTHING_UNIX = "로그인 셸에서 물어봤지만 claude를 찾지 못했습니다."


@dataclass
class Reply:
    code: int | None = None
    out: bytes = b""
    timed_out: bool = False
    truncated: bool = False
    error: str | None = None  # could not be started


@dataclass
class Method:
    key: str
    argv: list[str]
    timeout: float
    kind: str  # "direct", "lines", "ps", "posix"
    cwd: str | None = None


@dataclass
class Report:
    methods: list[dict] = field(default_factory=list)  # {key, label, command, result, candidates: [{path, ok, why}]}
    found: dict | None = None  # {method, label, path}
    summary: str = ""


def run_capped(argv: list[str], timeout: float, cwd: str | None = None, env: dict | None = None,
               cap: int = MAX_OUT) -> Reply:
    """Start `argv` (no shell), read at most `cap` bytes of its output, stop it at `timeout`."""
    options = osdep.group_options()
    if osdep.WINDOWS:
        # CreateProcess looks for a bare name in this process' current folder (not the child's `cwd`) unless
        # this variable is set: a claude.exe left in the folder askdb was started from is never run.
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
        options["creationflags"] = options.get("creationflags", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   cwd=cwd, env=env, **options)
    except (OSError, ValueError) as exc:
        return Reply(error=type(exc).__name__)
    chunks: list[bytes] = []
    size = [0]

    def read() -> None:
        while size[0] <= cap:
            chunk = process.stdout.read1(4096) if hasattr(process.stdout, "read1") else process.stdout.read(4096)
            if not chunk:
                return
            chunks.append(chunk)
            size[0] += len(chunk)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    timed_out = reader.is_alive()
    try:
        if timed_out or size[0] > cap:
            osdep.kill_tree(process.pid, True)
        try:
            code = process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            code = None
    finally:
        reader.join(1)
        process.stdout.close()
    data = b"".join(chunks)
    return Reply(code=None if timed_out else code, out=data[:cap], timed_out=timed_out, truncated=len(data) > cap)


def code_pages(windows: bool) -> list[str]:
    """The code pages a program of this PC may print in, as codec names: on Windows the console's output
    page (when there is a console), the OEM page (where.exe and cmd write in it when not to a console) and
    the ANSI page; then this process' preferred encoding. Duplicates dropped."""
    pages: list[str] = []
    if windows:
        try:
            import ctypes
            kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
            pages += [f"cp{n}" for n in (kernel.GetConsoleOutputCP(), kernel.GetOEMCP(), kernel.GetACP()) if n]
        except (AttributeError, OSError, ImportError):
            pages += ["oem", "mbcs"]
    pages.append(locale.getpreferredencoding(False))
    known = []
    for page in dict.fromkeys(p for p in pages if p and p.lower() not in ("cp65001", "utf-8", "utf8")):
        try:
            codecs.lookup(page)
        except LookupError:
            if page not in ("oem", "mbcs"):  # Windows-only codecs: looked up where they exist
                continue
        known.append(page)
    return known


def _rank(page: str) -> int:
    # A single-byte page (cp437, cp1252) decodes any bytes, so it would turn a cp949 name into other letters
    # without failing: the multi-byte pages, which refuse what is not theirs, are tried first. "oem" and
    # "mbcs" are whatever this PC's OEM/ANSI page is (cp437 on an English Windows), so they come after the
    # pages known to be multi-byte and before the ones known to be single-byte.
    name = page.lower().replace("-", "").replace("_", "")
    if name in {"cp932", "cp936", "cp949", "cp950", "cp1361", "gbk", "big5", "eucjp", "euckr", "shiftjis"}:
        return 0
    return 1 if name in ("oem", "mbcs") else 2


def decode(data: bytes, windows: bool) -> str:
    """UTF-8 when it is; else the console's code page (cp949 on a Korean Windows); never fails."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    pages = sorted(code_pages(windows), key=_rank)  # stable: same order otherwise
    for page in pages:
        try:
            return data.decode(page)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def shown(argv: list[str], windows: bool) -> str:
    return subprocess.list2cmdline(argv) if windows else shlex.join(argv)


def methods(windows: bool, env: dict) -> list[Method]:
    """The fixed commands, in order."""
    if windows:
        root = env.get("SystemRoot") or env.get("windir") or r"C:\Windows"
        system = ntpath.join(root, "System32")
        ps = ntpath.join(system, "WindowsPowerShell", "v1.0", "powershell.exe")
        out = [Method("direct", [NAME, "--version"], QUICK, "direct", root),
               Method("where", [ntpath.join(system, "where.exe"), NAME], QUICK, "lines", root),
               Method("cmd", [ntpath.join(system, "cmd.exe"), "/d", "/c", f"where {NAME}"], QUICK, "lines", root),
               Method("powershell", [ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", PS_SCRIPT], SLOW, "ps", root),
               Method("powershell_profile", [ps, "-NoLogo", "-NonInteractive", "-Command", PS_SCRIPT], SLOW, "ps", root)]
        pwsh = ntpath.join(env.get("ProgramFiles") or r"C:\Program Files", "PowerShell", "7", "pwsh.exe")
        if os.path.isfile(pwsh):
            out += [Method("pwsh", [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", PS_SCRIPT], SLOW, "ps", root),
                    Method("pwsh_profile", [pwsh, "-NoLogo", "-NonInteractive", "-Command", PS_SCRIPT], SLOW, "ps", root)]
        return out
    out = [Method("direct", [NAME, "--version"], QUICK, "direct", None)]
    shell = env.get("SHELL") or ""
    if os.path.isabs(shell) and os.path.basename(shell) in SHELLS and os.path.isfile(shell):
        out.append(Method("shell", [shell, "-i", "-l", "-c", f"command -v {NAME}"], SLOW, "posix", None))
    return out


_ABS_WIN = re.compile(r"[A-Za-z]:[\\/][^\"'|<>\r\n\t]*|\\\\[^\\/\"'|<>\r\n\t]+[\\/][^\"'|<>\r\n\t]*")


def is_abs(path: str) -> bool:
    return ntpath.isabs(path) and bool(re.match(r"[A-Za-z]:[\\/]|\\\\", path)) or path.startswith("/")


def clean(path: str) -> str | None:
    """A path as printed, normalised; None when it is not one absolute path of reasonable length."""
    path = path.strip().strip('"').strip("'").strip()
    if not path or len(path) > 1000 or re.search(r"[\x00-\x1f]", path) or not is_abs(path):
        return None
    return ntpath.normpath(path) if re.match(r"[A-Za-z]:[\\/]|\\\\", path) else os.path.normpath(path)


def expand(text: str, env: dict, home: str) -> str:
    """$env:NAME, $HOME and a leading ~ of a PowerShell function body, as text (nothing runs)."""
    text = re.sub(r"\$env:(\w+)", lambda m: env.get(m.group(1)) or env.get(m.group(1).upper()) or m.group(0), text,
                  flags=re.IGNORECASE)
    text = re.sub(r"\$HOME\b", lambda m: home, text, flags=re.IGNORECASE)
    return re.sub(r"(?<![\w$])~(?=[\\/])", lambda m: home, text)


def body_paths(body: str, env: dict, home: str) -> list[str]:
    """Paths a function body names: quoted strings and bare absolute paths, programs and scripts only."""
    body = expand(body, env, home)
    found = [a or b for a, b in re.findall(r'"([^"]+)"|\'([^\']+)\'', body)]
    found += re.findall(r"(?<![\"'\w])(?:[A-Za-z]:[\\/]|\\\\)[^\s\"'|;&<>(){}]+", body)
    found += re.findall(r"(?<![\"'\w:])/[^\s\"'|;&<>(){}]+", body)
    return [p for p in found if re.search(r"(?i)\.(exe|cmd|bat|ps1|js|mjs|cjs)$|[\\/]claude$", p.strip())]


def candidates(method: Method, text: str, env: dict, home: str) -> tuple[list[tuple[str, str]], list[str]]:
    """((path, how) of the answer, notes). `how` is "", "alias" or "function"."""
    found, notes = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if method.kind == "lines":
            found.append((line, ""))
        elif method.kind == "ps":
            parts = line.split("|", 2)
            if len(parts) != 3 or parts[0] not in ("PATH", "FUNC"):
                continue  # what a profile prints besides
            how = "alias" if parts[1] == "Alias" else "function" if parts[1] == "Function" or parts[0] == "FUNC" else ""
            if parts[0] == "PATH":
                found.append((parts[2], how))
            else:
                paths = body_paths(parts[2], env, home)
                if not paths:
                    notes.append("claude 함수가 경로가 아닌 다른 명령을 부릅니다. 어떤 파일인지 알 수 없어 쓰지 않습니다.")
                found += [(p, "function") for p in paths]
        elif method.kind == "posix":
            if line.startswith("/"):
                found.append((line, ""))
            elif line.startswith(("alias ", f"{NAME}=")) or "aliased to" in line:
                found += [(p, "alias") for p in re.findall(r"(?<![\w])/[^\s'\"]+", line)]
            elif line == NAME:
                notes.append("셸에 claude 함수가 정의되어 있습니다. 어떤 파일인지 알 수 없어 쓰지 않습니다.")
    out, seen = [], set()
    for path, how in found:
        cleaned = clean(path)
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            out.append((cleaned, how))
    return out[:MAX_CANDIDATES], notes


def bare_places(windows: bool, env: dict) -> list[str]:
    """Where a start by the bare name found the program: the folders CreateProcess looks in (not the
    current folder: it was started in the Windows folder), or `which` elsewhere."""
    if windows:
        root = env.get("SystemRoot") or r"C:\Windows"
        folders = [os.path.dirname(osdep.executable()), ntpath.join(root, "System32"), root]
        folders += [f.strip().strip('"') for f in (env.get("PATH") or "").split(";")]
        return [ntpath.join(f, NAME + ".exe") for f in folders if f and ntpath.isabs(f)
                and os.path.isfile(ntpath.join(f, NAME + ".exe"))][:MAX_CANDIDATES]
    found = shutil.which(NAME, path=env.get("PATH"))
    return [found] if found else []


def discover(*, windows: bool, env: dict, home: str, check, run=None, child_env: dict | None = None,
             mark: str = "Claude Code", exists=os.path.isfile) -> Report:
    """Ask each shell in turn until one names a file that `check(path)` accepts: `check` returns
    (ok, why, saved path). `run(argv, timeout, cwd, env)` -> Reply starts a command (tests pass a fake)."""
    run = run or (lambda argv, timeout, cwd, environ: run_capped(argv, timeout, cwd, environ))
    report = Report()
    for method in methods(windows, env):
        if report.found:
            break
        if method.key.endswith("_profile") and any(m["key"] == method.key[:-len("_profile")] and m["candidates"]
                                                   for m in report.methods):
            continue  # the profile is loaded only when the plain shell named nothing
        entry = {"key": method.key, "label": LABELS[method.key], "command": shown(method.argv, windows),
                 "result": "", "candidates": []}
        report.methods.append(entry)
        if method.kind != "direct" and not exists(method.argv[0]):
            entry["result"] = "실행할 수 없습니다(프로그램 파일이 없음)."
            continue
        reply = run(method.argv, method.timeout, method.cwd, child_env)
        text = decode(reply.out, windows)
        if reply.error:
            entry["result"] = "실행되지 않았습니다(이 프로그램의 PATH에서 claude를 찾지 못함)." if method.kind == "direct" \
                else f"실행할 수 없습니다({reply.error})."
            continue
        if reply.timed_out:
            entry["result"] = f"{int(method.timeout)}초 안에 답하지 않아 멈췄습니다."
            if not text.strip():
                continue
        if method.kind == "direct":
            if mark not in text:
                entry["result"] = "실행됐지만 Claude Code가 아닌 프로그램이 답했습니다." if text.strip() \
                    else "실행됐지만 버전을 알려 주지 않았습니다."
                continue
            paths = [(p, "") for p in bare_places(windows, env)]
            notes = [] if paths else ["Claude Code가 답했지만 어느 파일인지 찾지 못했습니다."]
        else:
            paths, notes = candidates(method, text, env, home)
        if reply.truncated:
            notes.append("출력이 너무 길어 앞부분만 읽었습니다.")
        for path, how in paths:
            ok, why, saved = check(path)
            entry["candidates"].append({"path": path, "ok": ok, "why": why})
            if ok:
                key = f"{method.key}_{how}" if how and f"{method.key}_{how}" in FOUND_WORDS else method.key
                report.found = {"method": key, "label": FOUND_WORDS[key], "path": saved}
                break
        if report.found:
            entry["result"] = "찾았습니다."
        elif entry["candidates"]:
            entry["result"] = "후보를 찾았지만 쓸 수 있는 것이 없습니다."
        elif not entry["result"]:
            entry["result"] = "찾지 못했습니다."
        if notes:
            entry["result"] += " " + " ".join(notes)
    if report.found:
        report.summary = f"{report.found['label']}: {report.found['path']}"
    else:
        report.summary = (NOTHING_WIN if windows else NOTHING_UNIX) + " 실행한 명령: " + \
            " / ".join(m["command"] for m in report.methods)
    return report
