"""Finding a vendor's CLI on Windows, and starting an npm `.cmd` shim without cmd.exe.

**Nothing here was run on a real Windows PC.** The folders are where the installers are documented
or known to put the program; the shim shapes are those `cmd-shim` (npm, nvm-windows, fnm, Volta's
package images) writes. Everything is tested with files that stand in for them.

Why not run the `.cmd`: cmd.exe reads `& | < > ^ %` and line breaks in arguments as commands, so an
argument list cannot be passed through it safely (the "BatBadBut" class of bugs). A shim is read as
text instead, and only when every one of its lines is one that `cmd-shim` writes is the program it
names started directly: `node.exe cli.js ...` or the package's own `.exe`, with an argument list.
The program must be a real file inside the folder the shim is in (the npm prefix); `node.exe` comes
from that folder too, or else from an absolute folder on PATH. Anything else is refused, with the
reason in Korean and how to name the `.exe` instead.

Pure functions of an environment mapping and a home folder: the tests pass their own.
"""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field

MAX_SHIM = 4096  # bytes: a cmd-shim file is a few hundred
RUNNABLE = (".exe",)  # started as they are
SHIMS = (".cmd", ".bat")  # read, never started


@dataclass
class Found:
    """`launch` is the argument list that starts the program (no shell); `program` is the file whose
    size and time say which build it is (cli.js, or the .exe). `origin` says where it was found."""
    program: str | None = None
    launch: list[str] = field(default_factory=list)
    origin: str = ""
    shim: str | None = None
    reason: str | None = None  # why nothing could be started, in Korean
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, why)
    searched: list[str] = field(default_factory=list)  # the places looked at, when nothing was chosen
    desktop: list[str] = field(default_factory=list)  # the desktop app's own files (never started)


ORIGINS = {"env": "환경 변수로 지정한 파일", "saved": "설정에서 지정한 실행 파일", "path": "PATH 에서 찾은 파일",
           "apppaths": "App Paths 레지스트리에 등록된 파일", "desktop": "Claude 데스크톱 앱에 들어 있는 Claude Code",
           "native": "공식 설치 프로그램 위치",
           "programs": "사용자 프로그램 폴더", "winget": "winget 설치 위치", "npm": "npm 전역 설치",
           "volta": "Volta 설치", "fnm": "fnm 설치", "nvm": "nvm-windows 설치", "scoop": "scoop 설치"}

NOT_A_SHIM = ("{path} 는 npm이 만든 실행 파일(.cmd)이 아니거나 모르는 형식입니다. 보안상 .cmd/.bat 파일은 "
              "cmd.exe로 실행하지 않습니다.")
OUTSIDE = "{path} 가 가리키는 프로그램이 같은 설치 폴더 밖에 있거나 실제 파일이 아닙니다."
NO_NODE = "{path} 는 node.exe가 필요하지만 같은 폴더나 PATH 에서 node.exe를 찾지 못했습니다."
HOW = ("해결: 터미널에서 `where.exe {name}` 로 {name}.exe 위치를 찾거나, 공식 설치 프로그램({name}.exe)으로 설치한 뒤 "
       "환경 변수 {variable} 에 {name}.exe 의 전체 경로를 지정하고 askdb를 다시 시작하세요.")


def pathext(env: dict) -> list[str]:
    """The suffixes Windows tries, in its order; only those askdb knows how to handle."""
    listed = [s.strip().lower() for s in (env.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if s.strip()]
    return [s for s in listed if s in RUNNABLE + SHIMS]


def _is_file(path: str) -> bool:
    return bool(path) and os.path.isfile(path)


def on_path(name: str, env: dict) -> list[str]:
    """Every match on PATH in the order a terminal tries them; relative folders are skipped (Windows
    would otherwise look in the current folder)."""
    found = []
    for folder in (env.get("PATH") or "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        for suffix in pathext(env):
            candidate = os.path.join(folder, name + suffix)
            if _is_file(candidate):
                found.append(candidate)
    return found


def _newest(pattern: str) -> list[str]:
    def key(path: str):
        return [int(n) for n in re.findall(r"\d+", path)]
    return sorted(glob.glob(pattern), key=key, reverse=True)


def known_places(name: str, env: dict, home: str) -> list[tuple[str, str]]:
    """(path, origin) of the places installers use, most specific first. Nothing is started."""
    local, roaming = env.get("LOCALAPPDATA") or "", env.get("APPDATA") or ""
    places: list[tuple[str, str]] = [(os.path.join(home, ".local", "bin", name + ".exe"), "native")]
    if local:
        places += [(os.path.join(local, "Programs", folder, name + ".exe"), "programs")
                   for folder in ("claude-code", "ClaudeCode")]
        places.append((os.path.join(local, "Microsoft", "WinGet", "Links", name + ".exe"), "winget"))
        places += [(p, "winget") for p in _newest(os.path.join(glob.escape(local), "Microsoft", "WinGet", "Packages",
                                                                "Anthropic.ClaudeCode*", name + ".exe"))]
    if roaming:
        places += [(os.path.join(roaming, "npm", name + s), "npm") for s in (".exe", ".cmd")]
    volta = env.get("VOLTA_HOME") or (local and os.path.join(local, "Volta"))
    if volta:
        places += [(os.path.join(volta, "bin", name + s), "volta") for s in (".exe", ".cmd")]
        image = os.path.join(volta, "tools", "image", "packages", "@anthropic-ai", "claude-code")
        places.append((os.path.join(image, name + ".cmd"), "volta"))
    fnm = env.get("FNM_DIR") or (roaming and os.path.join(roaming, "fnm"))
    if fnm:
        places.append((os.path.join(fnm, "aliases", "default", name + ".cmd"), "fnm"))
        places += [(p, "fnm") for p in _newest(os.path.join(glob.escape(fnm), "node-versions", "*", "installation",
                                                             name + ".cmd"))]
    if env.get("NVM_SYMLINK"):
        places.append((os.path.join(env["NVM_SYMLINK"], name + ".cmd"), "nvm"))
    if env.get("NVM_HOME"):
        places += [(p, "nvm") for p in _newest(os.path.join(glob.escape(env["NVM_HOME"]), "v*", name + ".cmd"))]
    if env.get("ProgramFiles"):
        places.append((os.path.join(env["ProgramFiles"], "nodejs", name + ".cmd"), "npm"))
    places.append((os.path.join(home, "scoop", "shims", name + ".exe"), "scoop"))
    places += [(p, "desktop") for p in desktop_bundles(name, env)]
    return [(p, origin) for p, origin in places if os.path.isabs(p)]


# --- the Claude desktop app and the Claude Code it carries ------------------------------------------------

def _version_key(path: str):
    match = re.search(r"[\\/](\d+)\.(\d+)\.(\d+)[\\/]", path)
    return tuple(map(int, match.groups())) if match else (0, 0, 0)


def desktop_bundles(name: str, env: dict) -> list[str]:
    """The Claude Code programs the Claude desktop app keeps for itself, newest version first: on macOS
    `~/Library/Application Support/Claude/claude-code/<version>/<hash>/claude.app/Contents/MacOS/claude`
    (seen); on Windows assumed to be the same tree under %APPDATA%\\Claude (and the MSIX package's copy)."""
    roots = []
    if env.get("APPDATA"):
        roots.append(os.path.join(env["APPDATA"], "Claude", "claude-code"))
    if env.get("LOCALAPPDATA"):
        roots += glob.glob(os.path.join(glob.escape(env["LOCALAPPDATA"]), "Packages", "Claude_*", "LocalCache",
                                        "Roaming", "Claude", "claude-code"))
    found = []
    for root in roots:
        for depth in ("*", os.path.join("*", "*"), os.path.join("*", "*", "*")):
            found += glob.glob(os.path.join(glob.escape(root), depth, name + ".exe"))
    return sorted(dict.fromkeys(found), key=_version_key, reverse=True)


def desktop_apps(env: dict) -> list[str]:
    """Where the Claude desktop app (a window program, never started by askdb) is installed."""
    local = env.get("LOCALAPPDATA") or ""
    patterns = [os.path.join(local, "AnthropicClaude", "claude.exe"), os.path.join(local, "AnthropicClaude", "app-*", "claude.exe"),
                os.path.join(local, "Programs", "Claude", "Claude.exe"), os.path.join(local, "Programs", "claude", "claude.exe"),
                os.path.join(local, "Microsoft", "WindowsApps", "claude.exe"),
                os.path.join(env.get("ProgramFiles") or "", "WindowsApps", "Claude_*", "app", "claude.exe")] if local else []
    found = []
    for pattern in patterns:
        if os.path.isabs(pattern):
            head, tail = os.path.split(pattern)
            found += glob.glob(os.path.join(glob.escape(head) if "*" not in head else head, tail))
    return sorted(dict.fromkeys(found))


def desktop_app(path: str) -> bool:
    """Whether `path` is the desktop app itself (an Electron window program), by where it sits: its folder
    holds the app's resources, or it is a Store alias or package. Such a file is never started."""
    lowered = os.path.abspath(path).replace("\\", "/").lower()
    if "/claude-code/" in lowered and "/anthropicclaude/" not in lowered:
        return False
    if "/windowsapps/" in lowered or "/anthropicclaude/" in lowered:
        return True
    folder = os.path.dirname(os.path.abspath(path))
    return (os.path.isfile(os.path.join(folder, "resources", "app.asar")) or os.path.isfile(os.path.join(folder, "Update.exe"))
            or os.path.isfile(os.path.join(os.path.dirname(folder), "Update.exe"))
            or bool(glob.glob(os.path.join(glob.escape(folder), "*.pak"))))


DESKTOP_ONLY = ("Claude 데스크톱 앱만 찾았고 명령줄 도구(Claude Code)는 없습니다. 방법 1: 명령줄 도구를 설치하세요 "
                "(PowerShell: irm https://claude.ai/install.ps1 | iex). 방법 2: 데스크톱 앱에 들어 있는 Claude Code를 쓰려면 "
                "%APPDATA%\\Claude\\claude-code 아래의 claude.exe 경로를 설정 › AI 연결 › 실행 파일 경로에 넣으세요. "
                "데스크톱 앱(Claude.exe) 자체는 실행하지 않습니다.")
NOT_FOUND = ("Claude Code 명령줄 도구를 찾지 못했습니다. 터미널에서 `where.exe claude` 로 나오는 claude.exe 경로를 "
             "설정 › AI 연결 › 실행 파일 경로에 넣으세요(바로 가기로 실행한 askdb는 터미널과 PATH가 다를 수 있습니다). "
             "찾아본 위치는 아래 목록에 있습니다.")


# --- what the registry adds (Windows only; the tests pass their own) -------------------------------------

def registry_path() -> str:
    """The PATH the person and the PC keep in the registry, variables expanded: an askdb started from
    Explorer may have an older PATH than a terminal opened since."""
    try:
        import winreg
    except ImportError:
        return ""
    parts = []
    for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as handle:
                value, _ = winreg.QueryValueEx(handle, "Path")
                parts.append(os.path.expandvars(str(value)))
        except OSError:
            continue
    return os.pathsep.join(parts)


def app_paths(name: str) -> list[str]:
    """`App Paths\\<name>.exe` (what Win+R and `start` use, `where` does not)."""
    try:
        import winreg
    except ImportError:
        return []
    found = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{name}.exe") as handle:
                value, _ = winreg.QueryValueEx(handle, "")
                found.append(os.path.expandvars(str(value)).strip('"'))
        except OSError:
            continue
    return found


# --- reading an npm shim -----------------------------------------------------------------------

# Every line `cmd-shim` writes (its current form and the one before), with the target captured.
# Spaces are free between words; nothing else is.
_TARGET = r'"%(?:dp0%|~dp0)\\(?P<target>[^"%&|<>^\r\n]+)"'
_LINES = [re.compile(p, re.IGNORECASE) for p in (
    r"@?ECHO off", r"GOTO start", r":find_dp0", r"SET dp0=%~dp0", r"EXIT /b", r":start", r"@?SETLOCAL",
    r"CALL :find_dp0", r'@?IF EXIST "%(?:dp0%|~dp0)\\node\.exe" \(', r'SET "_prog=%dp0%\\node\.exe"', r"\) ELSE \(",
    r'SET "_prog=node"', r"@?SET PATHEXT=%PATHEXT:;\.JS;=;%", r"\)",
)]
_RUN = [re.compile(p, re.IGNORECASE) for p in (
    # current: through node, or the target itself when it has no `#!` line
    r'endLocal & goto #_undefined_# 2>NUL \|\| title %COMSPEC% & "%_prog%" ' + _TARGET + r" %\*",
    _TARGET + r" %\*",
    # the form before: node beside the shim, or node from PATH
    r'"%~dp0\\node\.exe" ' + _TARGET + r" %\*",
    r"node " + _TARGET + r" %\*",
)]


def read_shim(text: str) -> tuple[str | None, str]:
    """(the target, relative to the shim's folder, with forward slashes; or None, why not)."""
    targets = set()
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        if any(p.fullmatch(line) for p in _LINES):
            continue
        run = next((m for p in _RUN if (m := p.fullmatch(line))), None)
        if run is None:
            return None, "unknown line"
        targets.add(run.group("target"))
    if len(targets) != 1:
        return None, "no single target"
    target = targets.pop().replace("\\", "/")
    parts = [p for p in target.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or ":" in p for p in parts):
        return None, "target leaves the folder"
    return "/".join(parts), ""


def inside(folder: str, path: str) -> bool:
    """Whether `path`, links followed, is a real file inside `folder`, links followed."""
    try:
        real_folder, real = os.path.realpath(folder), os.path.realpath(path)
        return os.path.isfile(real) and os.path.commonpath([real_folder, real]) == real_folder
    except ValueError:  # another drive
        return False


def node_for(folder: str, env: dict) -> str | None:
    beside = os.path.join(folder, "node.exe")
    if _is_file(beside):
        return beside
    for found in on_path("node", {**env, "PATHEXT": ".EXE"}):
        return found
    return None


def resolve_shim(path: str, env: dict, variable: str) -> Found:
    """What a `.cmd`/`.bat` shim would start, as an argument list; or the reason it is refused."""
    how = HOW.format(variable=variable, name=os.path.splitext(os.path.basename(path))[0].lower())
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_SHIM + 1)
    except OSError:
        return Found(shim=path, reason=NOT_A_SHIM.format(path=path) + " " + how)
    text = data.decode("utf-8", "replace") if len(data) <= MAX_SHIM else ""
    target, _ = read_shim(text)
    if target is None:
        return Found(shim=path, reason=NOT_A_SHIM.format(path=path) + " " + how)
    folder = os.path.dirname(os.path.abspath(path))
    program = os.path.join(folder, *target.split("/"))
    if not inside(folder, program):
        return Found(shim=path, reason=OUTSIDE.format(path=path) + " " + how)
    suffix = os.path.splitext(program)[1].lower()
    if suffix == ".exe":
        return Found(program=program, launch=[program], shim=path)
    if suffix in (".js", ".mjs", ".cjs"):
        native = os.path.join(os.path.dirname(program), "bin", "claude.exe")  # what newer packages ship
        if inside(folder, native):
            return Found(program=native, launch=[native], shim=path)
        node = node_for(folder, env)
        if node is None:
            return Found(shim=path, reason=NO_NODE.format(path=path) + " " + how)
        return Found(program=program, launch=[node, program], shim=path)
    return Found(shim=path, reason=NOT_A_SHIM.format(path=path) + " " + how)


@dataclass
class Search:
    """Every place looked at, in order: `items` the files found there (each started directly, or refused
    with why), `searched` the places as written (for the message), `desktop` the desktop app's files."""
    items: list[Found] = field(default_factory=list)
    searched: list[str] = field(default_factory=list)
    desktop: list[str] = field(default_factory=list)


def search(name: str, env: dict, home: str, variable: str, extra_path: str = "", registered=(),
           through_cmd: bool = False) -> Search:
    """All candidates in the order a terminal and then the installers use. Nothing is started here."""
    out = Search()
    folders = [f.strip().strip('"') for f in f"{env.get('PATH') or ''}{os.pathsep}{extra_path}".split(os.pathsep)]
    folders = list(dict.fromkeys(f for f in folders if f and os.path.isabs(f)))
    out.searched += [os.path.join(f, name + "(" + "|".join(pathext(env)) + ")") for f in folders]
    places = [(p, "path") for p in on_path(name, {**env, "PATH": os.pathsep.join(folders)})]
    places += [(p, "apppaths") for p in registered]
    known = known_places(name, env, home)
    out.searched += [p for p, _ in known]
    if env.get("APPDATA"):
        out.searched.append(os.path.join(env["APPDATA"], "Claude", "claude-code", "<버전>", "…", name + ".exe"))
    seen = set()
    for path, origin in places + known:
        key = os.path.normcase(os.path.abspath(path))
        if key in seen or not _is_file(path):
            continue
        seen.add(key)
        if desktop_app(path):
            out.desktop.append(path)
            continue
        out.items.append(_one(path, origin, env, variable, through_cmd))
    out.desktop += [p for p in desktop_apps(env) if os.path.normcase(os.path.abspath(p)) not in seen]
    return out


def locate(name: str, env: dict, home: str, variable: str, extra_path: str = "", registered=(),
           through_cmd: bool = False) -> Found:
    """The first place whose program can be started without cmd.exe; `skipped` lists the others before it.
    (backends also checks that each one's `--version` says it is the CLI, and goes on to the next if not.)"""
    given = env.get(variable)
    if given:
        if not os.path.isabs(given) or not _is_file(given):
            return Found(origin="env", reason=f"{variable} 에 지정한 파일이 없거나 전체 경로가 아닙니다: {given}")
        if desktop_app(given):
            return Found(origin="env", reason=f"{given} 는 Claude 데스크톱 앱입니다. 명령줄 도구(claude.exe)의 경로를 지정하세요.")
        return _one(given, "env", env, variable, through_cmd)
    found = search(name, env, home, variable, extra_path, registered, through_cmd)
    skipped = []
    for item in found.items:
        if item.program:
            item.skipped = skipped
            return item
        skipped.append((item.shim or "", item.reason or ""))
    reason = skipped[0][1] if skipped else DESKTOP_ONLY if found.desktop else NOT_FOUND
    return Found(reason=reason, skipped=skipped)


# --- a shim that cannot be read: through cmd.exe, only with arguments it cannot misread -------------------
# docs/claude-always-run.md. cmd.exe reads % ^ & | < > ! " and line breaks; askdb's arguments never hold
# user text (the question goes on stdin), so a run whose every argument is free of them is safe to pass.
# `call` keeps /s from stripping the quotes of a path with spaces.
CMD_BAD = re.compile(r'[%^&|<>!"\r\n]')
CMD_UNSAFE_WORDS = ("Claude Code가 .cmd 파일로만 실행되는데, 넘길 인자({arg})에 cmd.exe가 명령으로 읽는 글자가 있어 실행하지 "
                    "않습니다. 해결: 설정 › AI 연결 › 실행 파일 경로에 claude.exe 의 전체 경로를 넣으세요.")


def cmd_launch(path: str, env: dict) -> list[str]:
    comspec = env.get("ComSpec") or env.get("COMSPEC") or os.path.join(env.get("SystemRoot") or r"C:\Windows",
                                                                       "System32", "cmd.exe")
    return [comspec, "/d", "/s", "/c", "call", os.path.abspath(path)]


def via_cmd(launch: list[str]) -> bool:
    return len(launch) == 6 and launch[1:5] == ["/d", "/s", "/c", "call"]


def cmd_unsafe(args: list[str]) -> str | None:
    """The first argument cmd.exe could read as a command, or None when all are plain."""
    return next((arg for arg in args if CMD_BAD.search(arg)), None)


def _one(path: str, origin: str, env: dict, variable: str, through_cmd: bool = False) -> Found:
    suffix = os.path.splitext(path)[1].lower()
    if suffix in RUNNABLE:
        return Found(program=os.path.abspath(path), launch=[os.path.abspath(path)], origin=origin)
    if suffix in SHIMS:
        found = resolve_shim(path, env, variable)
        found.origin = origin
        if found.program is None and through_cmd and not cmd_unsafe([path]):
            # always-run: a shim of a shape askdb does not know is started through cmd.exe (see above)
            return Found(program=os.path.abspath(path), launch=cmd_launch(path, env), origin=origin, shim=path)
        return found
    name = os.path.splitext(os.path.basename(path))[0].lower()
    return Found(origin=origin, reason=f"실행 파일(.exe)이 아닙니다: {path} " + HOW.format(variable=variable, name=name))
