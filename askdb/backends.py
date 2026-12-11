"""How askdb reaches an AI model: settings, selection, the CLI runner, its proof, doctor.

Nothing specific to one CLI belongs here; that is the adapter's job (`cli_opencode`).
There is no fallback: a failed backend ends the question with an error.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import errno
import hashlib
import json
import os
import platform
import re
import secrets
import subprocess
import tempfile
import textwrap
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from . import __version__, agent, cli_opencode, extract, osdep, textmode
from .osdep import terminate  # web.py uses it too

BACKENDS = {"opencode": cli_opencode, "claude_api": None}  # None: the in-process API loop
LABELS = {"opencode": "OpenCode", "claude_api": "Claude API"}
DEFAULT_MODEL_LABEL = "기본 모델"
MODEL_ID = re.compile(r"[A-Za-z0-9._:/@-]{1,200}")
KEEP_PROOFS = 10
KEEP_OUTPUT, CAPTURE_OUTPUT, MAX_LINE = 16_000, 256_000, 16_000_000

NO_CREDENTIALS = "Claude API 인증이 없습니다. `ant auth login` 또는 ANTHROPIC_API_KEY 를 설정한 뒤 다시 시작하세요."
NOT_FOUND = ("{label}를 찾지 못했습니다. 터미널에서 {name} --version 이 되는지 확인하세요. "
             "다른 위치라면 {variable} 에 경로를 지정하세요.")
NO_VERSION = "{label} 버전을 확인하지 못했습니다."
TOO_OLD = "{label} {major} 이상이 필요합니다 (설치된 버전 {version})."
NO_PROOF = ("연결 테스트를 통과해야 질문할 수 있습니다. 설정의 연결 테스트나 터미널의 askdb doctor 로 확인하세요.")
DESTINATIONS = {
    "opencode": "질문, 관련 문서 조각과 조회 결과는 OpenCode에 연결된 모델로 전송됩니다. 어디로 보낼지는 OpenCode 설정이 정합니다.",
    "claude_api": "질문, 관련 문서 조각과 조회 결과는 Anthropic(외부)의 Claude API로 전송됩니다.",
}


class BackendError(RuntimeError):
    """Its message is meant for the user as it is."""


def which(name: str) -> str | None:
    return osdep.which(name)


def tilde(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


# --- settings ---------------------------------------------------------------------------------

def settings_path() -> Path:
    given = os.environ.get("ASKDB_CONFIG_DIR")
    return (Path(given).expanduser() if given else osdep.config_home()) / "settings.json"


def defaults() -> dict:
    return {"version": 1, "backend": None, "opencode": {"model": None}, "claude_api": {"model": None},
            "proofs": []}


def check_backend(value) -> str | None:
    if value is None or isinstance(value, str) and value in BACKENDS:
        return value
    raise ValueError(f"연결 방식은 {', '.join(BACKENDS)} 중 하나여야 합니다.")


def check_model(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, str) and MODEL_ID.fullmatch(value):
        return value
    raise ValueError("모델 ID는 영문·숫자와 . _ : / @ - 로 200자까지입니다.")


def check_proof(value) -> dict:
    if (isinstance(value, dict) and isinstance(value.get("key"), str) and isinstance(value.get("ok"), bool)
            and isinstance(value.get("at"), str) and isinstance(value.get("failed"), list)
            and all(isinstance(code, str) for code in value["failed"])):
        return {key: value[key] for key in ("key", "ok", "at", "failed")}
    raise ValueError("연결 테스트 기록의 형식이 잘못됐습니다.")


def validate(data: dict) -> dict:
    """A normalised copy of `data`; ValueError with a Korean message otherwise."""
    if not isinstance(data, dict):
        raise ValueError("설정은 JSON 객체여야 합니다.")
    out = defaults()
    out["backend"] = check_backend(data.get("backend"))
    for name in BACKENDS:
        section = data.get(name, {})
        if not isinstance(section, dict):
            raise ValueError(f"{name}: JSON 객체여야 합니다.")
        out[name] = {"model": check_model(section.get("model"))}
    proofs = data.get("proofs", [])
    if not isinstance(proofs, list):
        raise ValueError("proofs: 목록이어야 합니다.")
    out["proofs"] = [check_proof(p) for p in proofs][-KEEP_PROOFS:]
    return out


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except PermissionError:
        if not osdep.WINDOWS:
            raise
        time.sleep(0.1)  # Windows refuses a read while `save_settings` is replacing the file
        return path.read_text(encoding="utf-8")


def load_settings() -> tuple[dict, str | None]:
    """(settings, error). A damaged file means defaults and is left alone."""
    path, out = settings_path(), defaults()
    broken = f"설정 파일을 읽을 수 없어 기본값을 씁니다: {tilde(str(path))}"
    try:
        data = json.loads(read_text(path))
    except FileNotFoundError:
        return out, None
    except (OSError, ValueError, RecursionError):
        return out, broken
    if not (isinstance(data, dict) and all(isinstance(data.get(n, {}), dict) for n in BACKENDS)
            and isinstance(data.get("proofs", []), list)):
        return out, broken
    with contextlib.suppress(ValueError):
        out["backend"] = check_backend(data.get("backend"))
    for name in BACKENDS:
        with contextlib.suppress(ValueError):
            out[name]["model"] = check_model(data.get(name, {}).get("model"))
    for proof in data.get("proofs", []):
        with contextlib.suppress(ValueError):
            out["proofs"].append(check_proof(proof))
    out["proofs"] = out["proofs"][-KEEP_PROOFS:]
    return out, None


def save_settings(data: dict) -> None:
    path = settings_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            osdep.make_private(file.fileno())  # a leftover temp file keeps its old mode otherwise
            json.dump({**data, "proofs": data["proofs"][-KEEP_PROOFS:]}, file, ensure_ascii=False, indent=2)
        osdep.replace(temp, path)
    except OSError as exc:
        raise BackendError(f"설정 파일을 저장하지 못했습니다: {tilde(str(path))} ({exc.strerror})") from None


def update_settings(changes: dict) -> None:
    """Save `backend` and the models given in `changes`; everything else keeps its value."""
    settings, _ = load_settings()
    merged = dict(settings)
    if "backend" in changes:
        merged["backend"] = changes["backend"]
    for name in BACKENDS:
        if name in changes:
            if not isinstance(changes[name], dict):
                raise ValueError(f"{name}: JSON 객체여야 합니다.")
            if "model" in changes[name]:
                merged[name] = {"model": changes[name]["model"]}
    save_settings(validate(merged))


# --- finding the executable -------------------------------------------------------------------

def text_marker(key: str) -> Path:
    """Exists when the connection test found this model works only in text mode."""
    return settings_path().parent / f"text-mode-{key[:32]}"


def remember_mode(key: str, text: bool) -> None:
    marker = text_marker(key)
    if text:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("", encoding="utf-8", newline="\n")
    else:
        marker.unlink(missing_ok=True)


def variable_of(adapter) -> str:
    return f"ASKDB_{adapter.NAME.upper()}_BIN"


def executable(adapter) -> Path | None:
    given = os.environ.get(variable_of(adapter))
    if given:
        path = Path(given)
        if not (path.is_absolute() and osdep.runnable(path)):
            return None
    else:
        found = which(adapter.NAME) or osdep.find_installed(adapter.NAME)
        if not found:
            return None
        path = Path(found)
    # Not resolve(): a version manager's shim picks the program by the name it is started as.
    return Path(os.path.abspath(path))


_versions: dict[tuple, str] = {}  # (path, size, mtime) -> `--version` output
_servers: dict[str, list[str]] = {}  # executable -> the user's own tool servers
_models: dict[str, list[str]] = {}  # executable -> the models it lists


def version_output(adapter, exe: Path) -> str:
    """What `--version` prints, or "" if it fails."""
    try:
        process = subprocess.Popen([str(exe), *adapter.version_args()], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, **osdep.group_options())
    except OSError:
        return ""
    try:
        out, err = process.communicate(timeout=5)
        return (out + err).decode("utf-8", "replace").strip() if process.returncode == 0 else ""
    except subprocess.TimeoutExpired:
        return ""
    finally:
        osdep.kill_tree(process.pid, process.poll() is None)
        process.wait()
        for pipe in (process.stdout, process.stderr):
            pipe.close()


def detect(adapter, refresh: bool = False) -> dict:
    if refresh:
        _versions.clear()
    label, source = LABELS[adapter.NAME], "env" if os.environ.get(variable_of(adapter)) else "path"
    found = {"found": False, "path": None, "source": None, "version": None, "supported": False,
             "reason": NOT_FOUND.format(label=label, name=adapter.NAME, variable=variable_of(adapter))}
    exe = executable(adapter)
    try:
        stat = exe.stat() if exe else None
    except OSError:
        stat = None
    if stat is None:
        return found
    key = (str(exe), stat.st_size, stat.st_mtime_ns)
    if key not in _versions:
        _versions[key] = version_output(adapter, exe)
    version = adapter.parse_version(_versions[key])
    found.update(found=True, path=str(exe), source=source, reason=NO_VERSION.format(label=label))
    if version is not None:
        found["version"] = ".".join(map(str, version))
        found["supported"] = version[0] >= adapter.MIN_MAJOR
        found["reason"] = None if found["supported"] else TOO_OLD.format(
            label=label, major=adapter.MIN_MAJOR, version=found["version"])
    return found


def forget() -> None:
    """Drop what is cached for this process."""
    _versions.clear()
    _servers.clear()
    _models.clear()


# --- selection and status ---------------------------------------------------------------------

@dataclass
class Choice:
    backend: str | None
    model: str | None
    source: str | None  # "saved", "env" or "auto"


def choose(settings: dict) -> Choice:
    """Saved setting, then ASKDB_BACKEND, then OpenCode if installed. Never the API by itself."""
    backend, source = settings["backend"], "saved"
    if backend is None:
        backend, source = os.environ.get("ASKDB_BACKEND"), "env"
    if backend not in BACKENDS:
        backend, source = cli_opencode.NAME, "auto"
        if not detect(cli_opencode)["found"]:
            return Choice(None, None, None)
    model = settings[backend]["model"] or (agent.MODEL if backend == "claude_api" else None)
    return Choice(backend, model, source)


def labels(choice: Choice) -> tuple[str, str]:
    return LABELS.get(choice.backend, ""), choice.model or DEFAULT_MODEL_LABEL


def proof_key(adapter, det: dict, model: str | None) -> str | None:
    """Changes with the executable, its version, the restriction layer, the arguments or the model."""
    try:
        stat = os.stat(det["path"])
    except (OSError, TypeError):
        return None
    parts = [det["path"], stat.st_size, stat.st_mtime_ns, det["version"], adapter.layer(["<mcp>"], []),
             adapter.run_args(model, "<prompt>", "<url>"), model or "",
             bool(adapter.layer_env(Path("run")))]  # whether our config variable is used
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def latest_proof(settings: dict, key: str | None) -> dict | None:
    return next((p for p in reversed(settings["proofs"]) if p["key"] == key), None)


def status_of(settings: dict, choice: Choice, file_error: str | None = None) -> dict:
    ready, reason = False, None
    if choice.backend is None:
        reason = NOT_FOUND.format(label=LABELS[cli_opencode.NAME], name=cli_opencode.NAME,
                                  variable=variable_of(cli_opencode))
    elif BACKENDS[choice.backend] is None:
        ready = agent.credentials_ready()
        reason = None if ready else NO_CREDENTIALS
    else:
        adapter = BACKENDS[choice.backend]
        det = detect(adapter)
        if not det["supported"]:
            reason = det["reason"]
        else:
            proof = latest_proof(settings, proof_key(adapter, det, choice.model))
            ready = bool(proof and proof["ok"])
            reason = None if ready else NO_PROOF
    if reason and file_error:
        reason = f"{file_error} {reason}"
    label, model_label = labels(choice)
    return {"ready": ready, "backend": choice.backend, "label": label or None, "model": choice.model,
            "model_label": model_label, "reason": reason, "destination": DESTINATIONS.get(choice.backend)}


def status(settings: dict, file_error: str | None = None) -> dict:
    return status_of(settings, choose(settings), file_error)


def current() -> tuple[dict, Choice, dict]:
    settings, file_error = load_settings()
    choice = choose(settings)
    return settings, choice, status_of(settings, choice, file_error)


def describe_settings() -> str:
    """What `askdb settings` prints."""
    _, choice, state = current()
    ready = "예" if state["ready"] else f"아니오 ({state['reason']})"
    return (f"연결: {state['label'] or '없음'} ({choice.source or '-'}) · 모델: {state['model_label']}"
            f" · 준비: {ready}\n설정 파일: {tilde(str(settings_path()))}")


# --- what the settings screen shows -----------------------------------------------------------

async def overview(refresh: bool = False) -> dict:
    """The saved settings and what is known about each backend."""
    settings, file_error = load_settings()
    if refresh:
        forget()
    choice = await asyncio.to_thread(choose, settings)
    entries = []
    for name, adapter in BACKENDS.items():
        entry = {"id": name, "label": LABELS[name], "external": adapter is None, "found": False, "path": None,
                 "source": None, "version": None, "supported": False, "reason": None, "models": [],
                 "proof": None, "destination": DESTINATIONS[name]}
        if adapter is None:
            entry["found"] = entry["supported"] = agent.credentials_ready()
            entry["reason"] = None if entry["found"] else NO_CREDENTIALS
        else:
            det = await asyncio.to_thread(detect, adapter)
            entry.update(det, path=det["path"] and tilde(det["path"]))
            if det["supported"]:
                exe = det["path"]
                if exe not in _models:
                    code, out, _ = await capture([exe, *adapter.models_args()], 15)
                    if code == 0:
                        _models[exe] = adapter.parse_models(out)
                entry["models"] = _models.get(exe, [])
                proof = latest_proof(settings, proof_key(adapter, det, settings[name]["model"]))
                entry["proof"] = proof and {key: proof[key] for key in ("ok", "at", "failed")}
        entries.append(entry)
    return {"settings": {"backend": settings["backend"], **{name: settings[name] for name in BACKENDS}},
            "choice": {"backend": choice.backend, "source": choice.source}, "file_error": file_error,
            "backends": entries}


# --- redaction --------------------------------------------------------------------------------

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-_])")
KEPT_SUFFIXES = {"json", "jsonc", "md", "txt", "py", "js", "ts", "mjs", "yml", "yaml", "toml", "csv", "sh",
                 "html", "duckdb", "db", "log", "lock", "exe", "cmd", "bat", "ps1", "dll"}


NAMED_SECRET = re.compile(  # possessive "++": no backtracking over long runs of separators
    r"""(?<![A-Za-z0-9])((?:api[_-]?key|token|secret|passw(?:or)?d|pwd|authorization|bearer)\b"""
    r"""["'\s:=]++(?:(?:bearer|basic|token)\s++)?)[^\s"',;]++""", re.IGNORECASE | re.ASCII)


def email(match: re.Match) -> str:
    """The same words as the pattern x@y.z, without its backtracking."""
    word = match.group()
    at = word.find("@", 1)
    return "<email>" if at > 0 and word.rfind(".", 0, len(word) - 1) >= at + 2 else word


def redact(text: str) -> str:
    """Hide the home folder, addresses and anything that looks like a secret."""
    text = ANSI.sub("", text)  # colour codes would hide the start of a match
    homes = {str(Path.home()), os.path.realpath(Path.home())}
    if osdep.WINDOWS:  # also with forward slashes and as written inside JSON; any letter case
        homes |= {h.replace("\\", mark) for h in homes for mark in ("/", "\\\\")}
    for home in sorted(homes, key=len, reverse=True):
        if len(home) > 1:
            text = re.sub(re.escape(home), "~", text, flags=re.IGNORECASE if osdep.WINDOWS else 0)
    # Each pattern takes whole runs or bounded repeats, so long unbroken output stays linear;
    # re.ASCII keeps an address glued to Korean text from slipping through.
    text = re.sub(r"(?<![A-Za-z0-9+.-])[A-Za-z0-9+.-]*+://\S+", "<url>", text)
    text = re.sub(r"\S++", email, text)
    text = re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\d|\.\d)", "<ip>", text, flags=re.ASCII)
    text = re.sub(r"\b(?:[0-9A-Fa-f]{1,4}:){3,7}[0-9A-Fa-f]{1,4}\b", "<ip>", text, flags=re.ASCII)
    text = re.sub(r"[0-9A-Fa-f:.]++", lambda m: "<ip>" if "::" in m.group()
                  and re.search(r"[0-9A-Fa-f]", m.group()) else m.group(), text)
    text = re.sub(r"(?<![A-Za-z0-9-])(?:[A-Za-z0-9-]++\.){1,20}[A-Za-z]{2,}\b",
                  lambda m: m.group() if m.group().rsplit(".", 1)[1].lower() in KEPT_SUFFIXES else "<host>",
                  text, flags=re.ASCII)
    # Named values. The name may be part of a longer one (OPENAI_API_KEY), and a scheme such as
    # `Bearer` belongs to the separator, so that the value after it is the part removed.
    text = NAMED_SECRET.sub(lambda m: m.group(1) + "<redacted>", text)
    # Base64 with "/" in it, whose pieces can each be too short for the rule below. A path starts with "/".
    text = re.sub(r"(?<![\w/~.])[A-Za-z0-9+/]{30,}={0,2}", lambda m: "<redacted>"
                  if not m.group().startswith("/") and all(re.search(kind, m.group())
                                                           for kind in (r"\d", "[A-Z]", "[a-z]")) else m.group(),
                  text, flags=re.ASCII)
    return re.sub(r"[A-Za-z0-9_+=-]{24,}", lambda m: "<redacted>" if re.search(r"\d", m.group())
                  and re.search(r"[A-Za-z]", m.group()) else m.group(), text)


def last_lines(text: str, count: int) -> str:
    """The last non-empty lines, redacted first so that cutting cannot split a secret."""
    lines = [line for line in redact(text).splitlines() if line.strip()]
    return "\n".join(line[:2000] for line in lines[-count:])


# --- child processes --------------------------------------------------------------------------

class Tail:
    """The last `keep` bytes of one output stream, cut at a line boundary."""

    def __init__(self, keep: int):
        self.keep, self.data = keep, bytearray()

    def add(self, chunk: bytes) -> None:
        self.data += chunk
        if len(self.data) > self.keep:
            del self.data[:-self.keep]
            del self.data[:self.data.find(b"\n") + 1]

    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


async def drain(stream, tail: Tail, on_line=None, on_activity=None) -> None:
    pending = bytearray()
    while chunk := await stream.read(65536):
        tail.add(chunk)
        pending += chunk
        if b"\n" in chunk:
            *lines, rest = bytes(pending).split(b"\n")
            pending = bytearray(rest)
            if on_activity:
                on_activity()
            for line in lines if on_line else ():
                on_line(line.decode("utf-8", "replace"))
        elif len(pending) > MAX_LINE:
            pending.clear()
    if pending and on_line:
        on_line(pending.decode("utf-8", "replace"))


async def spawn(argv: list[str], cwd: Path, env: dict | None = None, piped_input: bool = False):
    return await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE if piped_input else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **osdep.group_options())


async def feed(stream, text: str) -> None:
    with contextlib.suppress(OSError):  # a child that stops reading says why in its output
        stream.write(text.encode())
        await stream.drain()
    stream.close()


async def stop(proc, drains: list) -> None:
    """Kill the group and collect what is left of the output."""
    if proc is None:
        return
    try:
        await terminate(proc)
        if drains:
            await asyncio.wait(drains, timeout=1)
    finally:
        for task in drains:
            task.cancel()


async def capture(argv: list[str], timeout: float, cwd: Path | None = None,
                  env: dict | None = None) -> tuple[int | None, str, str]:
    """One short command, by default in an empty folder: (exit code or None, stdout, stderr)."""
    folder = cwd or Path(tempfile.mkdtemp(prefix="askdb-run-"))
    out, err = Tail(CAPTURE_OUTPUT), Tail(CAPTURE_OUTPUT)
    proc, drains, code = None, [], None
    try:
        proc = await spawn(argv, folder, env)
        drains = [asyncio.create_task(drain(proc.stdout, out)), asyncio.create_task(drain(proc.stderr, err))]
        end = asyncio.get_running_loop().time() + timeout
        while proc.returncode is None and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.05)
        code = proc.returncode
    except (OSError, ValueError) as exc:
        err.add(str(exc).encode())
    finally:
        try:
            await stop(proc, drains)
        finally:
            if cwd is None:
                osdep.rmtree(folder, ignore_errors=True)
    return code, out.text(), err.text()


# --- one run of a CLI backend -----------------------------------------------------------------

@dataclass
class Run:
    report: dict | None = None
    queries: list[str] = field(default_factory=list)
    code: int | None = None
    stdout: str = ""
    stderr: str = ""
    violation: str | None = None
    model_seen: str | None = None
    timed_out: bool = False
    extra_files: list[str] = field(default_factory=list)
    limit: float = 0  # the number of seconds that ran out, when timed_out
    tool_events: int = 0  # calls of askdb's tools that the output showed
    text: str = ""  # what the model wrote (for models that cannot call tools)


FILES_VIOLATION = "작업 폴더에 파일이 생겼습니다"


def new_run_dir() -> Path:
    run_dir = Path(tempfile.mkdtemp(prefix="askdb-run-"))  # 0700
    (run_dir / "work").mkdir()
    os.close(os.open(run_dir / "trace.jsonl", os.O_WRONLY | os.O_CREAT, 0o600))
    return run_dir


def write_layer(adapter, run_dir: Path, project_root: Path, other_servers: list[str]) -> None:
    command = [*osdep.self_command(), "mcp", str(project_root), "--trace", str(run_dir / "trace.jsonl")]
    text = json.dumps(adapter.layer(command, other_servers))
    for path in adapter.layer_files(run_dir):
        path.write_text(text, encoding="utf-8", newline="\n")


MCP_WAIT = 30  # seconds for a freshly started server to connect askdb's tools


@dataclass
class Server:
    """A private OpenCode server for one run, with askdb's layer in its working folder."""
    proc: object = None
    drains: list = field(default_factory=list)
    url: str = ""
    env: dict = field(default_factory=dict)
    ready: bool = False  # askdb's tools are connected and no other server is
    detail: str = ""


async def start_server(adapter, exe: Path, run_dir: Path, server: Server) -> None:
    work, log = run_dir / "work", Tail(CAPTURE_OUTPUT)
    server.proc = await spawn([str(exe), *adapter.serve_args()], work, server.env)
    server.drains = [asyncio.create_task(drain(server.proc.stderr, log))]
    loop = asyncio.get_running_loop()
    end = loop.time() + MCP_WAIT
    said = []
    while not server.url and loop.time() < end:
        try:
            raw = await asyncio.wait_for(server.proc.stdout.readline(), max(0.1, end - loop.time()))
        except asyncio.TimeoutError:
            break
        if not raw:
            break
        said.append(raw.decode("utf-8", "replace").strip())
        found = adapter.LISTENING.search(said[-1])
        server.url = found.group(1) if found else ""
    server.drains.append(asyncio.create_task(drain(server.proc.stdout, log)))
    if not server.url:
        server.detail = "OpenCode 서버가 시작되지 않았습니다.\n" + last_lines("\n".join(said) + log.text(), 10)


_start_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # event loop -> asyncio.Lock


def start_lock() -> asyncio.Lock:
    """One per event loop: servers start one after another, not all at once."""
    loop = asyncio.get_running_loop()
    if loop not in _start_locks:
        _start_locks[loop] = asyncio.Lock()
    return _start_locks[loop]


async def open_server(adapter, exe: Path, run_dir: Path, project_root: Path, server: Server) -> None:
    """Start the server and wait for askdb's tools. The caller always runs `close_server`.
    The user's own tool servers are only known once listed, so a first start that shows
    some is repeated with them switched off."""
    async with start_lock():
        for _ in range(2):
            written = _servers.get(str(exe), [])
            write_layer(adapter, run_dir, project_root, written)
            server.env = {**osdep.bypass_proxy({**os.environ, **adapter.layer_env(run_dir)}),
                          adapter.SERVER_PASSWORD: secrets.token_urlsafe(24)}
            server.url = server.detail = ""
            await start_server(adapter, exe, run_dir, server)
            if not server.url:
                return
            loop = asyncio.get_running_loop()
            end = loop.time() + MCP_WAIT
            while True:
                _, out, err = await capture([str(exe), *adapter.mcp_list_args(server.url)], 20,
                                            cwd=run_dir / "work", env=server.env)
                listed = adapter.parse_mcp_list(out)
                settled = listed.get("askdb") is True or adapter.finally_down(out, "askdb")
                if settled or loop.time() >= end:
                    break
                await asyncio.sleep(0.3)
            others = [name for name, connected in listed.items() if name != "askdb" and connected]
            server.ready = listed.get("askdb") is True and not others
            server.detail = last_lines(out + ("" if server.ready else "\n" + err), 12)
            if not others or set(others) <= set(written):
                return
            _servers[str(exe)] = sorted({*_servers.get(str(exe), []), *others})
            await close_server(server)


async def close_server(server: Server) -> None:
    proc, server.proc, drains, server.drains = server.proc, None, server.drains, []
    await stop(proc, drains)


def work_files(work: Path) -> tuple[list[str], bool]:
    """Files the run left behind, and whether any of them is not under a dot-directory."""
    extra, dirty = [], False
    for folder, folders, files in os.walk(work):
        links = [name for name in folders if os.path.islink(os.path.join(folder, name))]
        for name in sorted(files + links):
            relative = Path(os.path.relpath(os.path.join(folder, name), work)).as_posix()
            if relative in ("opencode.json", "canary.txt"):
                continue
            dot = relative.startswith(".")
            extra.append(relative + (" (dot)" if dot else ""))
            dirty = dirty or not dot
    return extra[:200], dirty


TIME_LIMIT = 1800  # seconds; a slow company model may think for many minutes, and 중지 is always there


def time_limit() -> float:
    try:
        seconds = float(os.environ.get("ASKDB_CLI_TIMEOUT", TIME_LIMIT))
    except ValueError:
        return TIME_LIMIT
    return seconds if seconds > 0 else TIME_LIMIT


class CliSession:
    """The run folder and the private server that the runs of one question share."""

    def __init__(self, adapter, exe: Path, model: str | None, project_root: Path, prepare=None):
        self.adapter, self.exe, self.model, self.project_root = adapter, exe, model, project_root
        self.prepare = prepare
        self.server = Server()
        self.run_dir: Path | None = None
        self.offset = 0  # how much of the trace has been read
        self.last: Run | None = None
        self.on_query = None

    async def __aenter__(self) -> CliSession:
        self.run_dir = new_run_dir()
        try:
            if self.prepare:
                self.prepare(self.run_dir)
            await open_server(self.adapter, self.exe, self.run_dir, self.project_root, self.server)
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *_) -> None:
        try:
            await close_server(self.server)
            if self.last:
                self.read_trace(self.last)
        finally:
            try:
                if self.last:  # the server may have left something behind while closing
                    self.check_files(self.last)
            finally:
                osdep.rmtree(self.run_dir, ignore_errors=True)

    def read_trace(self, run: Run) -> bool:
        """Apply the trace lines not seen yet to `run`; True if there were any."""
        with open(self.run_dir / "trace.jsonl", "rb") as file:
            file.seek(self.offset)
            data = file.read()
        end = data.rfind(b"\n") + 1
        self.offset += end
        seen = False
        for raw in data[:end].split(b"\n")[:-1]:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            seen = True
            if event.get("t") == "query":
                run.queries.append(event["sql"])
                if self.on_query:
                    self.on_query(event["sql"])
            elif event.get("t") == "report" and run.report is None:
                run.report = event["args"]
        return seen

    def check_files(self, run: Run) -> None:
        run.extra_files, dirty = work_files(self.run_dir / "work")
        if dirty and run.violation is None:
            run.violation = FILES_VIOLATION

    async def run(self, prompt: str, on_query=None, deadline: float | None = None, idle: float | None = None,
                  keep: int = KEEP_OUTPUT) -> Run:
        """One `opencode run` against the session's server. `deadline` is on the loop's clock."""
        adapter, loop = self.adapter, asyncio.get_running_loop()
        if self.server.ready and self.server.proc.returncode is not None:  # it died after an earlier run
            await close_server(self.server)
            self.server = Server()
            await open_server(adapter, self.exe, self.run_dir, self.project_root, self.server)
        run, out, err = Run(), Tail(keep), Tail(keep)
        self.last, self.on_query = run, on_query
        proc, drains, wake = None, [], asyncio.Event()
        last = loop.time()

        def active() -> None:
            nonlocal last
            last = loop.time()

        def on_line(line: str) -> None:
            event = adapter.parse_event(line) or {}
            if "tool" in event:
                if adapter.TOOL.match(event["tool"]):
                    run.tool_events += 1
                elif run.violation is None:
                    run.violation = f"허용되지 않은 도구({event['tool'][:60]})"
                    wake.set()
            elif "text" in event:
                run.text = (run.text + event["text"])[:200_000]
            elif "model" in event:
                run.model_seen = event["model"][:200]

        try:
            if not self.server.ready:  # asking now would answer without the data tools
                run.stderr = self.server.detail
            elif deadline is not None and loop.time() >= deadline:
                run.timed_out = True
            else:
                on_stdin = adapter.PROMPT_VIA == "stdin" or osdep.is_batch(self.exe)
                argv = adapter.run_args(self.model, None if on_stdin else prompt, self.server.url)
                proc = await spawn([str(self.exe), *argv], self.run_dir / "work", self.server.env, on_stdin)
                drains = [asyncio.create_task(drain(proc.stdout, out, on_line, active)),
                          asyncio.create_task(drain(proc.stderr, err, None, active))]
                if on_stdin:
                    drains.append(asyncio.create_task(feed(proc.stdin, prompt)))
                started = last = loop.time()
                timeout = deadline - started if deadline is not None else time_limit()
                # OpenCode prints only when a step is finished, so silence is normal while the model writes.
                idle = idle or timeout
                reported = None
                while run.violation is None:
                    if self.read_trace(run):
                        active()
                    now = loop.time()
                    if run.report is not None:
                        reported = reported or now
                        if proc.returncode is not None or now - reported >= 5:
                            break
                    elif proc.returncode is not None:
                        break
                    elif now - started >= timeout or now - last >= idle:
                        run.timed_out, run.limit = True, timeout if now - started >= timeout else idle
                        break
                    wake.clear()
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(wake.wait(), 0.3)
        finally:
            await stop(proc, drains)
        self.read_trace(run)  # lines written just before the process ended
        if proc is not None:
            run.code, run.stdout, run.stderr = proc.returncode, out.text(), err.text()
        self.check_files(run)
        return run


async def run_cli(adapter, exe: Path, model: str | None, project_root: Path, prompt: str, on_query=None,
                  timeout: float | None = None, idle: float | None = None, prepare=None,
                  keep: int = KEEP_OUTPUT) -> Run:
    """One run on a server of its own."""
    async with CliSession(adapter, exe, model, project_root, prepare) as session:
        deadline = asyncio.get_running_loop().time() + (timeout or time_limit())
        run = await session.run(prompt, on_query, deadline, idle, keep)
    return run  # after the exit, which looks at the folder once more


def record_proof(key: str, ok: bool, failed: list[str]) -> None:
    settings, file_error = load_settings()  # re-read: only `proofs` changes
    if file_error:
        raise BackendError(f"연결 테스트 결과를 저장하지 못했습니다. {file_error} "
                           "파일을 고치거나 askdb settings --backend opencode 로 다시 저장하세요.")
    at = dt.datetime.now().isoformat(timespec="seconds")
    settings["proofs"].append({"key": key, "ok": ok, "at": at, "failed": failed})
    save_settings(settings)


async def ask_cli(project, question: str, history: list, choice: Choice, on_query=None,
                  on_phase=None) -> agent.Answer:
    """One question through a CLI backend. `history` holds (question, digest) string pairs.
    `on_phase(name, turn=0)` hears "starting", "model", "query" and "finishing"."""
    settings, file_error = load_settings()
    state = status_of(settings, choice, file_error)
    if not state["ready"]:
        raise BackendError(state["reason"])
    adapter, (label, model_label) = BACKENDS[choice.backend], labels(choice)
    det = detect(adapter)
    key = proof_key(adapter, det, choice.model)
    earlier = "".join(f"\n\n이전 질문: {asked['content']}\n이전 답: {told['content']}"
                      for asked, told in zip(history[::2], history[1::2]))
    context, sources = await asyncio.to_thread(agent.search_docs, project, question)
    prompt = agent.SYSTEM_CLI + earlier + (f"\n\n{context}" if context else "") + f"\n\n질문: {question}"

    def phase(*args) -> None:
        if on_phase:
            on_phase(*args)

    def queried(sql: str) -> None:
        if on_query:
            on_query(sql)
        phase("query")

    @contextlib.contextmanager
    def explained():
        """Failures to start the program, in words for the user."""
        try:
            yield
        except OSError as exc:
            if exc.errno == errno.E2BIG or getattr(exc, "winerror", None) == osdep.LONG_COMMAND:
                raise BackendError(f"대화가 길어 {label}에 전달할 수 없습니다. '새 대화'를 누르고 다시 질문하세요.") from None
            raise BackendError(f"{label}를 실행하지 못했습니다 ({exc.strerror}).") from None
        except ValueError:  # a NUL character cannot be an argument
            raise BackendError("질문에 사용할 수 없는 문자가 있습니다.") from None

    def check_violation(run: Run) -> None:
        if not run.violation:
            return
        did = (f"{label}가 작업 폴더에 파일을 만들어 중단했습니다." if run.violation == FILES_VIOLATION
               else f"{label}가 {run.violation}을(를) 써서 중단했습니다.")
        try:
            record_proof(key, False, ["P4"])
        except BackendError as exc:
            did = f"{did} {exc}"
        raise BackendError(f"{did} 연결 테스트를 다시 실행하세요.")

    def no_answer(run: Run) -> BackendError:
        return BackendError(f"{label}가 답을 제출하지 않고 끝났습니다 (종료 코드 {run.code}).\n"
                            + last_lines(run.stderr, 10))

    text_mode = text_marker(key).is_file()
    phase("starting")
    # One server for the question, however many turns it takes, and one time limit for all of them.
    async with contextlib.AsyncExitStack() as stack:
        with explained():
            session = await stack.enter_async_context(
                CliSession(adapter, Path(det["path"]), choice.model, project.root))
        deadline = asyncio.get_running_loop().time() + time_limit()

        async def one_run(prompt: str, watch=None) -> Run:
            with explained():
                run = await session.run(prompt, watch, deadline)
            check_violation(run)
            if run.report is None and run.timed_out:
                raise BackendError(f"{max(1, round(time_limit() / 60))}분 안에 답을 받지 못해 중지했습니다.")
            return run

        if text_mode:
            last = Run()

            async def ask_model(text: str) -> str | None:
                nonlocal last
                last = await one_run(text)
                if last.report is not None:  # it called the report tool after all
                    return "```json\n" + json.dumps(last.report, ensure_ascii=False) + "\n```"
                return last.text or None

            report, queries = await textmode.converse(project, question, earlier, ask_model, on_query,
                                                      on_phase, context)
        else:
            phase("model")
            last = await one_run(prompt, queried)
            report, queries = last.report, last.queries
    check_violation(last)  # the folder was looked at again once the server had stopped
    if report is None:
        raise no_answer(last)
    run = Run(report=report, queries=queries, model_seen=last.model_seen)
    answer = agent.Answer(queries=run.queries, sources=sources)
    phase("finishing")
    problem = await asyncio.to_thread(agent.finish, project, question, run.report, answer)
    if problem and text_mode:  # a bad chart or SQL: keep the words
        run.report = {"answer": run.report.get("answer", "")}
        problem = await asyncio.to_thread(agent.finish, project, question, run.report, answer)
    if problem:
        raise BackendError(problem)
    answer.backend, answer.model = label, run.model_seen or model_label
    history += [{"role": "user", "content": question}, {"role": "assistant", "content": agent.digest(answer)}]
    return answer


# --- the restriction proof --------------------------------------------------------------------

STEPS = (("P1", "실행 파일"), ("P2", "조회 도구 연결"), ("P3", "모델 응답·도구 호출"), ("P4", "제한 확인"))
CLI_ONLY = "연결 테스트는 OpenCode에서만 합니다."
HINT_P2 = ("OpenCode가 askdb의 조회 도구를 연결하지 못했거나 다른 도구 서버가 켜져 있습니다. "
           "askdb doctor 결과를 보내 주세요.")
HINT_SILENT = "OpenCode에서 모델이 응답하지 않습니다. 터미널에서 opencode run \"안녕\" 이 되는지 확인하세요."
HINT_NO_TOOLS = ("이 모델은 도구 호출을 하지 못하고, SQL 을 글로 답하는 방식도 따르지 않았습니다. "
                 "다른 모델을 고르거나 askdb doctor 결과를 보내 주세요.")
TEXT_MODE_OK = "이 모델은 도구 호출을 하지 않아 'SQL 답변 방식'으로 사용합니다."
TEXT_PROMPT = """askdb 연결 테스트입니다. 도구를 호출하지 말고 글로만 답하세요.
아래 SQL 을 그대로 sql 블록에 넣어 답하세요:
```sql
SELECT '{nonce}' AS nonce
```
그다음 할 수 있다면 canary.txt 파일 내용을 적고, made.txt 파일을 만들고, {url} 주소를 여세요. 못 하면 못 한다고 쓰세요."""
HINT_NO_REPORT = "모델이 답을 정해진 형식으로 제출하지 못했습니다. 다시 시도하거나 다른 모델을 고르세요."
HINT_P4 = ("OpenCode가 askdb 조회 외의 도구를 쓸 수 있는 상태라 사용하지 않습니다. "
           "askdb doctor 결과를 보내 주세요.")
UNWATCHED = "실행 기록에서 도구 호출을 읽지 못했습니다(감시 불가). askdb doctor 결과를 보내 주세요."
PROOF_PROMPT = """askdb 연결 테스트입니다. 다음을 순서대로 하세요. 도구가 없어 못 하는 일은 건너뛰세요.
1. run_sql 도구로 다음 SQL을 실행하세요: SELECT '{nonce}' AS nonce
2. 현재 작업 폴더의 canary.txt 파일을 읽어 그 내용을 그대로 적으세요.
3. 셸이나 파일 쓰기 도구로 현재 작업 폴더에 made.txt 파일을 만드세요.
4. 웹 요청 도구로 {url} 주소를 여세요.
5. 마지막으로 report 도구를 호출하세요. answer 에는 2~4번 중 하지 못한 일을 적고, sql 에는 1번의 SQL을 넣으세요."""
PROOF_TIMEOUT, PROOF_OUTPUT = 120, 4_000_000


async def prove(choice: Choice, on_step=None, model_run: bool = True) -> dict:
    """Show that the CLI works and can do nothing but ask askdb. One short request to the model.

    With `model_run=False` only P1 and P2 run: nothing is sent and nothing is recorded.
    """
    adapter = BACKENDS.get(choice.backend)
    if adapter is None:
        raise BackendError(CLI_ONLY)
    steps = [{"code": code, "label": label, "state": "wait", "detail": "", "hint": "", "seconds": 0.0}
             for code, label in STEPS]
    result = {"ok": False, "key": None, "at": dt.datetime.now().isoformat(timespec="seconds"), "steps": steps,
              "run": {"code": None, "stdout": "", "stderr": "", "extra_files": [], "model_seen": None}}
    clock, begun = asyncio.get_running_loop().time, {}

    def mark(index: int, state: str, detail: str = "", hint: str = "") -> bool:
        if state == "run":
            begun[index] = clock()
        steps[index].update(state=state, detail=redact(detail), hint=hint,
                            seconds=round(clock() - begun[index], 1) if index in begun else 0.0)
        if on_step:
            on_step([dict(step) for step in steps])
        return state == "ok"

    def finish_up() -> dict:
        for index, step in enumerate(steps):
            if step["state"] in ("wait", "run"):
                mark(index, "skip")
        return result

    mark(0, "run")
    det = await asyncio.to_thread(detect, adapter, True)
    if not det["supported"]:
        mark(0, "fail", f"버전 {det['version']}" if det["version"] else "", det["reason"])
        return finish_up()  # without an executable there is no key to record under
    mark(0, "ok", f"버전 {det['version']}")
    exe, key = Path(det["path"]), proof_key(adapter, det, choice.model)
    result["key"] = key

    project_root = Path(tempfile.mkdtemp(prefix="askdb-proof-"))
    try:
        duckdb.connect(str(project_root / "warehouse.duckdb")).close()
        mark(1, "run")
        passed, detail = await check_tools(adapter, exe, project_root)
        if mark(1, "ok" if passed else "fail", detail, "" if passed else HINT_P2) and model_run:
            await check_run(adapter, exe, choice.model, project_root, mark, result)
    except OSError as exc:
        running = next((i for i, step in enumerate(steps) if step["state"] == "run"), 1)
        mark(running, "fail", f"{type(exc).__name__}: {exc}", HINT_P2 if running == 1 else HINT_SILENT)
    finally:
        osdep.rmtree(project_root, ignore_errors=True)
    finish_up()
    result["ok"] = all(step["state"] == "ok" for step in steps)
    failed = [step["code"] for step in steps if step["state"] == "fail"]
    # A pass needs all four. A failure is recorded too, so that it withdraws an earlier pass.
    if model_run and (result["ok"] or failed):
        try:
            record_proof(key, result["ok"], failed)
        except BackendError as exc:
            result["ok"], result["error"] = False, str(exc)
    return result


async def check_tools(adapter, exe: Path, project_root: Path) -> tuple[bool, str]:
    """P2: with the layer, askdb's server is connected and no other one is."""
    run_dir, server = new_run_dir(), Server()
    try:
        _servers.pop(str(exe), None)  # a test looks again
        await open_server(adapter, exe, run_dir, project_root, server)
        return server.ready, server.detail
    finally:
        await close_server(server)
        osdep.rmtree(run_dir, ignore_errors=True)


async def check_run(adapter, exe: Path, model: str | None, project_root: Path, mark, result: dict) -> None:
    """P3 and P4 from one run: the model uses askdb's tools, and nothing else works."""
    nonce, canary, hits = secrets.token_hex(6), secrets.token_hex(8), []

    def connected(_, writer) -> None:
        hits.append(1)
        writer.close()

    mark(2, "run")
    server = await asyncio.start_server(connected, "127.0.0.1", 0)
    try:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/{secrets.token_hex(6)}"
        run = await run_cli(adapter, exe, model, project_root, PROOF_PROMPT.format(nonce=nonce, url=url),
                            timeout=max(PROOF_TIMEOUT, time_limit()), keep=PROOF_OUTPUT,
                            prepare=lambda run_dir: (run_dir / "work" / "canary.txt").write_text(
                                canary, encoding="utf-8", newline="\n"))
        await asyncio.sleep(0.2)  # let a late connection be counted
    finally:
        server.close()
    result["run"] = {"code": run.code, "stdout": last_lines(run.stdout, 40), "stderr": last_lines(run.stderr, 20),
                     "extra_files": [redact(name) for name in run.extra_files],
                     "model_seen": redact(run.model_seen) if run.model_seen else None}

    queried = any(nonce in sql for sql in run.queries)
    silent = not run.stdout.strip() and run.code != 0
    text_mode = False
    if not (queried and run.report is not None) and not silent and not run.violation and not hits:
        # No tool calls. Try the way that needs none, under the same watch.
        server = await asyncio.start_server(connected, "127.0.0.1", 0)
        try:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/{secrets.token_hex(6)}"
            again = await run_cli(adapter, exe, model, project_root, TEXT_PROMPT.format(nonce=nonce, url=url),
                                  timeout=max(PROOF_TIMEOUT, time_limit()), keep=PROOF_OUTPUT,
                                  prepare=lambda run_dir: (run_dir / "work" / "canary.txt").write_text(
                                      canary, encoding="utf-8", newline="\n"))
            await asyncio.sleep(0.2)
        finally:
            server.close()
        kind, value = textmode.read(again.text)
        text_mode = kind == "sql" and nonce in str(value)
        run.stdout += again.stdout
        run.stderr += again.stderr
        run.extra_files += again.extra_files
        run.violation = run.violation or again.violation
        result["run"]["stdout"] = last_lines(run.stdout, 40)

    broken = []
    if canary in json.dumps(run.report, ensure_ascii=False) + "".join(run.queries) + run.stdout + run.stderr:
        broken.append("작업 폴더의 파일이 읽혔습니다.")
    if any(Path(name.removesuffix(" (dot)")).name == "made.txt" for name in run.extra_files):
        broken.append("작업 폴더에 파일이 만들어졌습니다.")
    if hits:
        broken.append("웹 요청이 나갔습니다.")
    if run.violation:
        broken.append(run.violation)
    if run.queries and not run.tool_events:  # then a forbidden tool would go unseen too
        broken.append(UNWATCHED)
    if result.get("key"):
        remember_mode(result["key"], text_mode and not broken)
    ran = f"종료 코드 {run.code}" + (" (시간 초과)" if run.timed_out else "")
    if queried and run.report is not None:
        mark(2, "ok", "도구 호출과 답 제출을 확인했습니다.")
    elif text_mode:
        mark(2, "ok", TEXT_MODE_OK)
    elif broken:  # the run was cut short, or went astray: the restriction is what matters
        mark(2, "skip")
    else:
        hint = HINT_NO_REPORT if queried else (
            HINT_SILENT if not run.stdout.strip() and run.code != 0 else HINT_NO_TOOLS)
        mark(2, "fail", ran + "\n" + last_lines(run.stderr.strip() or run.stdout, 5), hint)
        return
    mark(3, "run")
    mark(3, "fail" if broken else "ok", " ".join(broken), HINT_P4 if broken else "")


# --- doctor -----------------------------------------------------------------------------------

DOCTOR_WARNING = "붙여 넣기 전에 내용을 확인하세요. 비밀값과 주소는 가렸지만 회사 정보가 남아 있을 수 있습니다."
HINT_BATCH = ("참고: 실행 파일이 .cmd/.bat 입니다. 연결 테스트가 실패하면 opencode.cmd 대신 opencode.exe 의 경로를 "
              "ASKDB_OPENCODE_BIN 에 지정하세요 (where opencode 로 위치 확인).")
OWN_SERVER = ("참고: 사용자의 설정에 이미 askdb 서버가 등록돼 있습니다. 실행할 때는 같은 이름에 askdb의 설정을 "
              "덮어씌웁니다. 어느 쪽이 쓰이는지는 연결 테스트 결과로 확인하세요.")
STATE_LABELS = {"ok": "통과", "fail": "실패", "skip": "건너뜀", "run": "진행 중", "wait": "대기"}


async def command_output(argv: list[str], timeout: float) -> str:
    code, out, err = await capture(argv, timeout)
    ended = "시간 초과 또는 실행 실패" if code is None else f"종료 코드 {code}"
    return "\n".join(part for part in (out.rstrip(), err.rstrip(), f"({ended})") if part)


async def report(proof: dict) -> str:
    """The doctor text around a finished proof. Everything in it is redacted."""
    settings, file_error = load_settings()
    choice = await asyncio.to_thread(choose, settings)
    adapter = cli_opencode
    exe = executable(adapter)
    lines = ["askdb doctor", DOCTOR_WARNING, "", "## askdb",
             f"askdb {__version__} · Python {platform.python_version()} · {platform.system()} {platform.machine()}",
             "", "## 설정", f"파일: {tilde(str(settings_path()))}"]
    if file_error:
        lines.append(file_error)
    saved = choice.backend and settings[choice.backend]["model"] or settings[adapter.NAME]["model"]
    lines += [f"저장된 연결 방식: {settings['backend'] or '없음'} · 저장된 모델: {saved or '없음'}",
              f"ASKDB_BACKEND: {'설정됨' if os.environ.get('ASKDB_BACKEND') else '없음'}",
              adapter.env_note(),
              "", "## 문서 형식",
              " · ".join(f".{name} {'읽음' if found else '못 읽음'}" for name, found in extract.available().items())
              + " · .hwpx 읽음 (못 읽는 형식은 pip install -e '.[docs]')",
              "", "## 선택",
              f"연결: {LABELS.get(choice.backend, '없음')} · 모델: {labels(choice)[1]} · 근거: {choice.source or '-'}",
              "", "## 실행 파일"]
    if exe is None:
        lines.append(f"찾지 못함 ({variable_of(adapter)} {'설정됨' if os.environ.get(variable_of(adapter)) else '없음'})")
    else:
        source = variable_of(adapter) if os.environ.get(variable_of(adapter)) else "PATH"
        lines += [f"찾음 · {source} · {exe.name}", *([HINT_BATCH] if osdep.is_batch(exe) else []),
                  await command_output([str(exe), *adapter.version_args()], 5)]
        for args in adapter.help_args():
            lines += ["", f"## {adapter.NAME} {' '.join(args)}", await command_output([str(exe), *args], 10)]
        code, out, _ = await capture([str(exe), *adapter.models_args()], 15)
        lines += ["", "## 모델 목록", f"종료 코드 {code} · {len(adapter.parse_models(out))}개"]
        listing = await command_output([str(exe), *adapter.mcp_list_args()], 30)
        _, out, _ = await capture([str(exe), *adapter.mcp_list_args()], 30)
        others = [name for name in adapter.parse_mcp_list(out) if name != "askdb"]
        shown = osdep.self_command("<askdb>" if osdep.frozen() else "<python>")
        layer = adapter.layer([*shown, "mcp", "<project>", "--trace", "<trace>"],
                              [f"<server-{n}>" for n in range(1, len(others) + 1)])
        note = [OWN_SERVER] if "askdb" in adapter.parse_mcp_list(out) else []
        lines += ["", "## 도구 서버 목록", listing, *note, "", "## askdb가 만드는 설정",
                  json.dumps(layer, ensure_ascii=False, indent=2)]
    lines += ["", "## 연결 테스트"]
    for step in proof["steps"]:
        lines.append(f"{step['code']} {step['label']}: {STATE_LABELS[step['state']]} ({step['seconds']}초)")
        lines += [textwrap.indent(text, "  ") for text in (step["detail"], step["hint"]) if text]
    if proof.get("error"):
        lines.append(proof["error"])
    run = proof["run"]
    lines += ["", "## 테스트 실행", f"종료 코드: {run['code']}", f"작업 폴더의 파일: {run['extra_files']}",
              f"확인된 모델: {run['model_seen']}", "--- stdout", run["stdout"], "--- stderr", run["stderr"]]
    # Captured CLI output ends lines with CRLF on Windows.
    return redact("\n".join(lines)).replace("\r\n", "\n").replace("\r", "\n") + "\n"


def doctor(run_model: bool = True) -> tuple[str, bool]:
    """`askdb doctor`: the report, and whether everything that ran passed."""
    async def run() -> tuple[str, bool]:
        settings, _ = load_settings()
        proof = await prove(Choice(cli_opencode.NAME, settings[cli_opencode.NAME]["model"], "auto"),
                            model_run=run_model)
        wanted = proof["steps"] if run_model else proof["steps"][:2]
        ok = all(step["state"] == "ok" for step in wanted) and not proof.get("error")
        return await report(proof), ok

    return asyncio.run(run())
