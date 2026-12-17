"""A minimal MCP client for ONE external server the person registered (stdio or HTTP).

askdb proxies the server's tools to the model through its own tool server; this module only speaks
the protocol. Everything a server sends is untrusted data: sizes are capped, nothing it sends is
interpreted, and it may never ask anything of askdb (sampling, roots, elicitation are refused).

Starting a stdio server runs a program on this PC, so it runs argv-only (never a shell), with a
minimal environment, in a private empty folder, in its own process group that is killed as a whole.
"""
from __future__ import annotations

import asyncio
import contextlib
import http.client
import itertools
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import weakref
from dataclasses import dataclass, field
from typing import AsyncIterator
from urllib.parse import urljoin, urlsplit

from . import __version__, osdep, waits
from .ext_text import clean_text, redact

PROTOCOL = "2025-06-18"
MAX_MESSAGE = 4 * 1024 * 1024
MAX_TOOLS = 500
SETUP_TIMEOUT = None  # a test's value; else 설정 › 답변 › 시간 제한 '외부 도구(MCP) 시작' (default none)
ESSENTIAL_ENV = ("PATH", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL",
                 "LC_CTYPE", "TZ")
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "cmd", "cmd.exe", "powershell",
                    "powershell.exe", "pwsh", "pwsh.exe", "busybox", "env"})

MAX_ARGS, MAX_ARG = 100, 4000
MAX_JUNK = 1024 * 1024        # non-JSON bytes a stdio server may print to stdout (logs) in all
STDERR_KEEP = 16 * 1024
CONNECT_TIMEOUT = 20.0


def setup_timeout() -> float | None:
    return SETUP_TIMEOUT if SETUP_TIMEOUT is not None else waits.get("ext_start")
GRACE, TERM_WAIT = 0.5, 2.0   # seconds after closing stdin, after SIGTERM
_BATCH_UNSAFE = re.compile(r'[&|<>^%"!()\r\n]')  # cmd.exe would read these in a .bat/.cmd's arguments
TOO_BIG = f"외부 도구가 너무 큰 응답을 보냈습니다 ({MAX_MESSAGE // (1024 * 1024)} MB 초과). 연결을 끊었습니다."
HTTPS_ONLY = "https 주소만 쓸 수 있습니다. 내부망이라면 '내부망 http 허용'을 켜세요."


class McpError(RuntimeError):
    """Korean message meant for the person, already redacted (no secrets, no home path)."""


@dataclass
class Launch:
    kind: str                      # "stdio" | "http"
    command: str = ""              # stdio: absolute path of the program (the caller resolves it)
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict, repr=False)  # ONLY the declared names
    cwd: str | None = None         # None -> a fresh private temp dir, removed on close
    url: str = ""                  # http
    transport: str = "auto"        # "auto" | "streamable" | "sse"
    headers: dict[str, str] = field(default_factory=dict, repr=False)  # values are secrets
    allow_http: bool = False
    secrets: list[str] = field(default_factory=list, repr=False)


@dataclass
class ServerInfo:
    name: str
    version: str
    protocol: str
    instructions: str


# --- checks ------------------------------------------------------------------------------------

def _program_name(path: str) -> str:
    name = os.path.basename(path).lower()
    return name[:-4] if name.endswith(".exe") else name


def check_command(command: str, args: list[str]) -> str:
    """Validate a stdio launch and return the absolute program path.

    A shell as the program would turn the arguments into a script, so shells (and `env`, which
    starts anything) are refused; the arguments themselves are passed as they are, never parsed."""
    if not isinstance(command, str) or not command.strip() or "\x00" in command or "\n" in command:
        raise ValueError("실행할 프로그램을 적으세요.")
    command = command.strip()
    seps = [os.sep] + ([os.altsep] if os.altsep else [])
    if os.path.isabs(command):
        path = command
    elif any(sep in command for sep in seps):
        raise ValueError("실행 프로그램은 전체 경로(예: /usr/local/bin/npx)나 프로그램 이름만 쓸 수 있습니다.")
    else:
        found = shutil.which(command)
        if not found or not os.path.isabs(found):
            raise ValueError(f"프로그램을 찾을 수 없습니다: {command}")
        path = found
    if not os.path.isfile(path):
        raise ValueError(f"실행 파일이 없습니다: {os.path.basename(path)}")
    for name in {_program_name(path), _program_name(os.path.realpath(path))}:
        if name in SHELLS or name + ".exe" in SHELLS:
            raise ValueError(f"셸은 실행 명령으로 쓸 수 없습니다 ({name}). 프로그램을 직접 적으세요.")
    if not isinstance(args, (list, tuple)) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("실행 인자는 문자열 목록이어야 합니다.")
    if len(args) > MAX_ARGS:
        raise ValueError(f"실행 인자가 너무 많습니다 ({MAX_ARGS}개 초과).")
    for arg in args:
        if len(arg) > MAX_ARG:
            raise ValueError(f"실행 인자가 너무 깁니다 ({MAX_ARG}자 초과).")
        if "\x00" in arg or "\n" in arg or "\r" in arg:
            raise ValueError("실행 인자에 줄바꿈이나 NUL 문자를 쓸 수 없습니다.")
    # Windows runs a .bat/.cmd (npx.cmd) through cmd.exe, which re-parses its arguments.
    if osdep.WINDOWS and path.lower().endswith((".bat", ".cmd")) and any(_BATCH_UNSAFE.search(a) for a in args):
        raise ValueError("배치 파일(.cmd/.bat)로 실행할 때는 인자에 & | < > ^ % \" ! ( ) 를 쓸 수 없습니다.")
    return path


def child_env(declared: dict[str, str], temp: str) -> dict[str, str]:
    """The child's whole environment: the few names a program needs to start at all, a private
    temporary folder, and what the person declared. Nothing else of askdb's environment (API keys,
    proxy passwords, tokens) reaches a server."""
    env: dict[str, str] = {}
    seen: set[str] = set()
    for name in ESSENTIAL_ENV:
        key = name.upper() if osdep.WINDOWS else name  # Windows names ignore case: no duplicates
        if key in seen:
            continue
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
            seen.add(key)
    for name in ("TMP", "TEMP", "TMPDIR"):
        env[name] = temp
    # MCP over stdio is UTF-8 JSON. A Python server on Windows would read and write its pipes in the ANSI code
    # page (cp1252, cp949) and turn Korean into mojibake: the declared values below may still override these.
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for name, value in declared.items():
        if isinstance(name, str) and isinstance(value, str) and name and "=" not in name and "\x00" not in name + value:
            env[name] = value
    return env


def _check_url(launch: Launch) -> tuple[str, str, int, str]:
    """(scheme, host, port, path+query) of the registered address. Purely by its text: a refused
    address is refused before any lookup or connection."""
    from .website import _loopback

    url = (launch.url or "").strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise McpError("외부 도구 주소를 읽을 수 없습니다.") from None
    scheme, host = parts.scheme.lower(), parts.hostname
    if scheme not in ("http", "https") or not host or re.search(r"[\s\x00-\x1f]", url):
        raise McpError("외부 도구 주소는 http:// 또는 https:// 로 시작해야 합니다.")
    if parts.username is not None or parts.password is not None:
        raise McpError("주소에 아이디·비밀번호를 넣을 수 없습니다. 헤더로 적으세요.")
    if scheme == "http" and not (_loopback(host) or launch.allow_http):
        raise McpError(HTTPS_ONLY)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return scheme, host, port or (443 if scheme == "https" else 80), path


# --- the protocol, shared by both transports ---------------------------------------------------

class Client:
    """One connection to one server. Use `async with connect(launch) as client:`."""

    def __init__(self, launch: Launch):
        self.launch = launch
        self.info = ServerInfo("", "", "", "")
        self.tools_changed = False
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._failure: McpError | None = None
        self._closed = False
        self._tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        extra = [v for v in list(launch.secrets) + list(launch.headers.values()) if isinstance(v, str)]
        extra += [part for v in extra for part in v.split() if part != v]  # "Bearer <token>"
        self._secrets = extra

    # -- public

    async def list_tools(self) -> list[dict]:
        """Every tool the server offers (raw dicts), following pagination, at most MAX_TOOLS.
        Listing again makes the list current, so `tools_changed` is cleared first."""
        self.tools_changed = False
        tools: list[dict] = []
        cursor, seen = None, set()
        while len(tools) < MAX_TOOLS:
            result = await self._request("tools/list", {"cursor": cursor} if cursor else {}, setup_timeout())
            page = result.get("tools") if isinstance(result, dict) else None
            if not isinstance(page, list):
                raise McpError("외부 도구가 도구 목록을 알 수 없는 형식으로 보냈습니다.")
            tools += [tool for tool in page if isinstance(tool, dict) and isinstance(tool.get("name"), str)]
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in seen or len(seen) > MAX_TOOLS:
                break
            seen.add(cursor)
        return tools[:MAX_TOOLS]

    async def call_tool(self, name: str, arguments: dict) -> dict:
        """The server's raw result. No time limit: the caller decides how long to wait (cancelling
        is fine, the context manager kills the server)."""
        result = await self._request("tools/call", {"name": name, "arguments": arguments}, None)
        if not isinstance(result, dict):
            raise McpError("외부 도구가 결과를 알 수 없는 형식으로 보냈습니다.")
        return result

    def stderr_tail(self) -> str:
        return ""

    async def close(self) -> None:
        self._closed = True
        self._fail(McpError("외부 도구 연결을 닫았습니다."))
        for task in list(self._tasks):
            task.cancel()

    # -- internals

    def _redact(self, text: str) -> str:
        return redact(text, self._secrets)

    def _error(self, text: str) -> McpError:
        return McpError(self._redact(text))

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # never "exception was never retrieved"

    def _fail(self, error: McpError) -> None:
        """No more answers will come: every waiting request gets `error`."""
        if self._failure is None:
            self._failure = error
        for future in self._pending.values():
            if not future.done():
                future.set_exception(self._failure)

    async def _send(self, message: dict) -> None:
        raise NotImplementedError

    async def _request(self, method: str, params: dict, timeout: float | None):
        if self._failure:
            raise self._failure
        loop = asyncio.get_running_loop()
        ident = next(self._ids)
        future = loop.create_future()
        self._pending[ident] = future

        async def exchange():
            await self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
            if not future.done():
                await asyncio.sleep(0)  # answers a reader thread handed over just before
            if not future.done() and self._answers_inline():
                raise McpError("외부 도구가 응답 없이 연결을 끝냈습니다.")
            return await future

        try:
            return await (asyncio.wait_for(exchange(), timeout) if timeout else exchange())
        except asyncio.TimeoutError:
            raise McpError(f"{waits.message('ext_start', timeout)} ({method})") from None
        finally:
            self._pending.pop(ident, None)
            if future.done() and not future.cancelled():
                future.exception()  # retrieved: a failure nobody awaited is no warning
            else:
                future.cancel()

    def _answers_inline(self) -> bool:
        """True when the answer to a request comes back with the request itself (streamable HTTP)."""
        return False

    async def _notify(self, method: str, params: dict | None = None) -> None:
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self._send(message)

    def _dispatch(self, message) -> None:
        """One message from the server. Runs on the event loop."""
        if isinstance(message, list):  # a batch (older protocol versions)
            for item in message[:1000]:
                self._dispatch(item)
            return
        if not isinstance(message, dict):
            return
        method, ident = message.get("method"), message.get("id")
        valid_id = isinstance(ident, (int, str)) and not isinstance(ident, bool)
        if isinstance(method, str):
            if not valid_id or "id" not in message:  # a notification
                if method == "notifications/tools/list_changed":
                    self.tools_changed = True
                return
            # A request from the server: askdb never lets a server use the model, read roots or ask
            # the person anything.
            if method == "ping":
                reply = {"jsonrpc": "2.0", "id": ident, "result": {}}
            else:
                reply = {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "not supported"}}
            if not self._closed:
                self._spawn(self._send_quietly(reply))
            return
        if not valid_id:
            return
        future = self._pending.get(ident)
        if future is None or future.done():
            return
        if "error" in message:
            error = message["error"] if isinstance(message["error"], dict) else {}
            code = error.get("code")
            text = clean_text(error.get("message"), 300, keep_lines=False) or "알 수 없는 오류"
            shown = f" (코드 {code})" if isinstance(code, int) and not isinstance(code, bool) else ""
            future.set_exception(self._error(f"외부 도구가 오류를 돌려주었습니다: {text}{shown}"))
        else:
            future.set_result(message.get("result"))

    async def _send_quietly(self, message: dict) -> None:
        with contextlib.suppress(McpError, OSError):
            await self._send(message)

    async def _initialize(self) -> None:
        result = await self._request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "askdb", "version": __version__}}, setup_timeout())
        if not isinstance(result, dict):
            raise McpError("외부 도구가 MCP 서버처럼 응답하지 않았습니다.")
        protocol = result.get("protocolVersion")
        if not isinstance(protocol, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", protocol):
            raise McpError("외부 도구가 MCP 프로토콜 버전을 알리지 않았습니다.")
        server = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
        self.info = ServerInfo(
            name=clean_text(server.get("name"), 200, keep_lines=False),
            version=clean_text(server.get("version"), 200, keep_lines=False),
            protocol=protocol,
            instructions=clean_text(result.get("instructions"), 2000))
        self._negotiated(protocol)
        await self._notify("notifications/initialized")

    def _negotiated(self, protocol: str) -> None:
        pass

    async def _start(self) -> None:
        raise NotImplementedError


# --- stdio -------------------------------------------------------------------------------------

class _Ring:
    """The last bytes of a stream, never more than `keep`."""

    def __init__(self, keep: int):
        self.keep, self.data = keep, bytearray()

    def add(self, chunk: bytes) -> None:
        self.data += chunk
        if len(self.data) > self.keep:
            del self.data[:-self.keep]

    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


def _kill_group(pid: int, running: bool, force: bool = True) -> None:
    """Signal the child's whole process tree (it was started in its own session/group)."""
    osdep.kill_tree(pid, running, force)


class _StdioClient(Client):
    """A server started as a child process, speaking newline-delimited JSON-RPC on stdin/stdout.

    Limits applied: the message and junk caps below, a 16 KB stderr ring, a minimal environment, a
    private working folder, and a kill of the whole process tree on close. No rlimits: setting them
    needs preexec_fn, which is unsafe in askdb's threaded web server."""

    def __init__(self, launch: Launch):
        super().__init__(launch)
        self._proc: asyncio.subprocess.Process | None = None
        self._temp: str | None = None
        self._stderr = _Ring(STDERR_KEEP)
        self._write_lock = asyncio.Lock()
        self._reader: asyncio.Task | None = None
        self._drainer: asyncio.Task | None = None
        self._finalizer = None

    async def _start(self) -> None:
        launch = self.launch
        program = check_command(launch.command, launch.args)
        self._temp = tempfile.mkdtemp(prefix="askdb-mcp-")  # 0700
        cwd = launch.cwd or self._temp
        options = osdep.hidden_options()  # its own group (a tree that can be ended), no window
        try:
            self._proc = await asyncio.create_subprocess_exec(
                program, *launch.args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env=child_env(launch.env, self._temp), cwd=cwd,
                limit=MAX_MESSAGE + 1, **options)
        except OSError as exc:
            raise self._error(f"외부 도구를 실행하지 못했습니다 ({type(exc).__name__}).") from None
        # If askdb ends without closing (crash, forgotten client), the tree still goes.
        self._finalizer = weakref.finalize(self, _kill_group, self._proc.pid, True)
        self._drainer = asyncio.ensure_future(self._drain())
        self._reader = asyncio.ensure_future(self._read())
        await self._initialize()

    def stderr_tail(self) -> str:
        from .backends import redact as aggressive

        return aggressive(self._redact(self._stderr.text()))

    def _short_tail(self) -> str:
        lines = [line for line in self.stderr_tail().splitlines() if line.strip()]
        text = "\n".join(lines[-5:])[-500:]
        return f" 오류 출력: {text}" if text else ""

    async def _drain(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            while chunk := await self._proc.stderr.read(65536):
                self._stderr.add(chunk)

    async def _read(self) -> None:
        junk = 0
        stdout = self._proc.stdout
        try:
            while True:
                try:
                    line = await stdout.readuntil(b"\n")
                except asyncio.IncompleteReadError as exc:
                    line = exc.partial
                    if not line.strip():
                        break
                except asyncio.LimitOverrunError:
                    self._fail(McpError(TOO_BIG))
                    await self._kill_now()
                    return
                if len(line) > MAX_MESSAGE:
                    self._fail(McpError(TOO_BIG))
                    await self._kill_now()
                    return
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    message = None
                if isinstance(message, (dict, list)):
                    self._dispatch(message)
                else:  # a log line on stdout: tolerated, within a budget
                    junk += len(line)
                    if junk > MAX_JUNK:
                        self._fail(McpError("외부 도구가 표준 출력에 MCP가 아닌 내용을 너무 많이 썼습니다. 연결을 끊었습니다."))
                        await self._kill_now()
                        return
                if stdout.at_eof():
                    break
        except (OSError, ValueError):
            pass
        if self._closed:
            return
        # The server went away while askdb may still be waiting.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(self._drainer), 1)
        code = None
        with contextlib.suppress(asyncio.TimeoutError):
            code = await asyncio.wait_for(self._proc.wait(), 1)
        shown = f" (종료 코드 {code})" if code is not None else ""
        self._fail(McpError(f"외부 도구가 종료되었습니다{shown}.{self._short_tail()}"))

    async def _kill_now(self) -> None:
        proc = self._proc
        if proc is not None:
            await asyncio.to_thread(_kill_group, proc.pid, proc.returncode is None)

    async def _send(self, message: dict) -> None:
        if self._failure:
            raise self._failure
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            async with self._write_lock:
                self._proc.stdin.write(data)
                await self._proc.stdin.drain()
        except (OSError, RuntimeError, AttributeError):
            if self._failure:
                raise self._failure from None
            raise McpError(f"외부 도구에 보내지 못했습니다 (프로그램이 종료됨).{self._short_tail()}") from None

    async def close(self) -> None:
        if self._closed:
            return
        await super().close()
        proc = self._proc
        try:
            if proc is not None:
                await self._stop(proc)
        except asyncio.CancelledError:
            if proc is not None:  # cancelled while stopping: still no survivor
                _kill_group(proc.pid, proc.returncode is None)
            raise
        finally:
            for task in (self._reader, self._drainer):
                if task:
                    task.cancel()
            if proc is not None and proc.returncode is not None and self._finalizer:
                self._finalizer.detach()
            transport = getattr(proc, "_transport", None)
            if transport is not None and proc.returncode is not None:
                with contextlib.suppress(Exception):  # its pipes, before the loop goes away
                    transport.close()
            if self._temp:
                with contextlib.suppress(OSError):
                    osdep.rmtree(self._temp, ignore_errors=True)

    async def _stop(self, proc) -> None:
        """Close stdin (the polite MCP shutdown), then end the whole tree."""
        with contextlib.suppress(OSError, RuntimeError, AttributeError):
            proc.stdin.close()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), GRACE)
        if osdep.WINDOWS:  # taskkill /T only reaches the tree while the leader still runs
            if proc.returncode is None:
                await asyncio.to_thread(_kill_group, proc.pid, True)
        else:
            _kill_group(proc.pid, True, force=False)  # also grandchildren of a leader that left
            if proc.returncode is None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(proc.wait(), TERM_WAIT)
            _kill_group(proc.pid, True)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), 5)
        if proc.returncode is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), 2)


# --- HTTP --------------------------------------------------------------------------------------

class _Status(Exception):
    """A non-2xx answer: decides the fallback to legacy SSE before it becomes an McpError."""

    def __init__(self, status: int, jsonrpc: bool):
        super().__init__(status)
        self.status, self.jsonrpc = status, jsonrpc


class _HttpClient(Client):
    """Streamable HTTP or legacy SSE, with blocking http.client in worker threads.

    Connections go through website's address checks and proxy settings, and never follow a
    redirect: the registered address is the only one contacted."""

    def __init__(self, launch: Launch):
        super().__init__(launch)
        self._scheme, self._host, self._port, self._path = _check_url(launch)
        for name, value in launch.headers.items():
            if (not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                    or not isinstance(value, str) or re.search(r"[\r\n\x00]", value)):
                raise McpError("헤더 이름이나 값에 쓸 수 없는 문자가 있습니다.")
        self._mode = launch.transport if launch.transport in ("streamable", "sse") else "auto"
        self._network: str | None = None
        self._tls = None
        self._session: str | None = None
        self._protocol: str | None = None
        self._open: set[http.client.HTTPConnection] = set()
        self._lock = threading.Lock()
        self._endpoint: str | None = None
        self._stream_thread: threading.Thread | None = None

    # -- connections (run in worker threads)

    def _connection(self, timeout: float | None, closing: bool = False) -> http.client.HTTPConnection:
        from . import website

        if self._closed and not closing:
            raise McpError("외부 도구 연결을 닫았습니다.")
        context = None
        if self._scheme == "https":
            if self._tls is None:
                self._tls = website.tls_context()
            context = self._tls
        host, port = self._host, self._port
        try:
            if website._loopback(host):
                ips = website.lookup(host, port) if host.rstrip(".").endswith("localhost") else [host.strip("[]")]
                ips = [ip for ip in ips if website._loopback(ip)]
                if not ips:
                    raise McpError("이 컴퓨터 주소를 찾을 수 없습니다.")
                conn = website.Pinned(host, port, ips[0], context)
            else:
                if self._network is None:
                    self._network = website.probe(host, port, self._scheme)
                proxy = website.proxy_for(self._scheme, host, port) if self._network == "public" else None
                if proxy is not None:
                    conn = website.Tunneled(host, port, proxy, context)
                else:
                    conn = website.Pinned(host, port, website.addresses(host, port, self._network)[0], context)
            conn.connect()
        except McpError:
            raise
        except (website.Unresolvable, website.ProxyError, RuntimeError) as exc:
            raise self._error(f"외부 도구 서버에 연결하지 못했습니다: {exc}") from None
        except (ssl.SSLError, ssl.CertificateError) as exc:
            raise self._error(f"외부 도구 서버의 인증서를 확인하지 못했습니다 ({type(exc).__name__}).") from None
        except (OSError, http.client.HTTPException) as exc:
            raise self._error(f"외부 도구 서버에 연결하지 못했습니다 ({type(exc).__name__}).") from None
        # http.client drops conn.sock once a response will close the connection; the socket is kept
        # here so that close() can still interrupt a thread reading it.
        conn.held = conn.sock
        conn.held.settimeout(timeout)
        with self._lock:
            self._open.add(conn)
            if self._closed and not closing:
                self._abort(conn)
        return conn

    def _release(self, conn) -> None:
        with self._lock:
            self._open.discard(conn)
        with contextlib.suppress(Exception):
            conn.close()
        with contextlib.suppress(Exception):
            conn.held.close()

    def _headers(self, accept: str) -> dict:
        headers = {"Accept": accept, "User-Agent": f"askdb/{__version__}", **self.launch.headers}
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        return headers

    def _check_status(self, response: http.client.HTTPResponse) -> None:
        status = response.status
        if 200 <= status < 300:
            return
        if 300 <= status < 400:
            raise McpError(f"외부 도구 서버가 다른 주소로 보내려 했습니다 (HTTP {status}). 등록한 주소를 확인하세요.")
        if status in (401, 403):
            raise McpError(f"인증이 거절되었습니다 (HTTP {status}). 헤더의 토큰을 확인하세요.")
        body = b""
        with contextlib.suppress(Exception):
            body = response.read(65536)
        jsonrpc = False
        with contextlib.suppress(ValueError, RecursionError):
            parsed = json.loads(body)
            jsonrpc = isinstance(parsed, dict) and parsed.get("jsonrpc") == "2.0"
        raise _Status(status, jsonrpc)

    def _read_body(self, response) -> bytes:
        length = response.getheader("Content-Length")
        if length and length.strip().isdigit() and int(length) > MAX_MESSAGE:
            raise McpError(TOO_BIG)
        body = response.read(MAX_MESSAGE + 1)
        if len(body) > MAX_MESSAGE:
            raise McpError(TOO_BIG)
        return body

    def _events(self, response):
        """(event, data) of a text/event-stream, each line and event capped."""
        event, data, size = "message", [], 0
        while True:
            line = response.readline(MAX_MESSAGE + 2)
            if not line:
                return
            if len(line) > MAX_MESSAGE and not line.endswith(b"\n"):
                raise McpError(TOO_BIG)
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                if data:
                    yield event, "\n".join(data)
                event, data, size = "message", [], 0
                continue
            if text.startswith(":"):
                continue
            name, _, value = text.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if name == "event":
                event = value or "message"
            elif name == "data":
                size += len(value) + 1
                if size > MAX_MESSAGE:
                    raise McpError(TOO_BIG)
                data.append(value)

    def _hand_over(self, message) -> None:
        """From a worker thread to the event loop."""
        with contextlib.suppress(RuntimeError):  # the loop is gone: nobody waits any more
            self._loop.call_soon_threadsafe(self._dispatch, message)

    @staticmethod
    def _parse(text) -> object:
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            return None

    # -- streamable HTTP

    def _post_streamable(self, message: dict, timeout: float | None) -> None:
        conn = self._connection(timeout)
        try:
            body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers = {**self._headers("application/json, text/event-stream"), "Content-Type": "application/json"}
            conn.request("POST", self._path, body=body, headers=headers)
            response = conn.getresponse()
            if response.status == 404 and self._session:
                raise McpError("외부 도구 서버의 세션이 끝났습니다. 다시 연결하세요.")
            self._check_status(response)
            if message.get("method") == "initialize":
                session = response.getheader("Mcp-Session-Id")
                if session is not None:
                    if not re.fullmatch(r"[\x21-\x7e]{1,1024}", session):
                        raise McpError("외부 도구 서버가 잘못된 세션 번호를 보냈습니다.")
                    self._session = session
            if "id" not in message or "method" not in message:
                return  # a notification or our reply: 202, nothing to read
            ctype = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype == "text/event-stream":
                for _, data in self._events(response):
                    parsed = self._parse(data)
                    if parsed is None:
                        continue
                    self._hand_over(parsed)
                    if self._answers(parsed, message["id"]):
                        return
            elif ctype == "application/json":
                parsed = self._parse(self._read_body(response))
                if parsed is None:
                    raise McpError("외부 도구 서버가 JSON이 아닌 응답을 보냈습니다.")
                self._hand_over(parsed)
            else:
                raise McpError("외부 도구 서버가 알 수 없는 형식으로 응답했습니다.")
        except (OSError, http.client.HTTPException) as exc:
            if self._closed:
                raise McpError("외부 도구 연결을 닫았습니다.") from None
            raise McpError(f"외부 도구 서버와의 연결이 끊겼습니다 ({type(exc).__name__}).") from None
        finally:
            self._release(conn)

    @staticmethod
    def _answers(parsed, ident) -> bool:
        items = parsed if isinstance(parsed, list) else [parsed]
        return any(isinstance(item, dict) and item.get("id") == ident and "method" not in item for item in items)

    def _answers_inline(self) -> bool:
        return self._mode != "sse"

    # -- legacy SSE

    def _open_stream(self) -> asyncio.Future:
        """GET the event stream and read it on a daemon thread until it ends."""
        conn = self._connection(setup_timeout())
        try:
            conn.request("GET", self._path, headers=self._headers("text/event-stream"))
            response = conn.getresponse()
            self._check_status(response)
            ctype = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "text/event-stream":
                raise McpError("외부 도구 서버가 SSE 스트림을 열지 않았습니다.")
        except BaseException:
            self._release(conn)
            raise
        endpoint = self._loop.create_future()

        def settle(value) -> None:
            if not endpoint.done():
                (endpoint.set_exception if isinstance(value, BaseException) else endpoint.set_result)(value)

        def reader() -> None:
            failure: McpError = McpError("외부 도구 서버와의 연결이 끊겼습니다.")
            try:
                for event, data in self._events(response):
                    if event == "endpoint":
                        if self._endpoint is None:
                            target = self._same_origin(data.strip())
                            self._endpoint = target
                            conn.held.settimeout(None)  # the stream may idle between answers
                            self._loop.call_soon_threadsafe(settle, target)
                    elif event == "message":
                        parsed = self._parse(data)
                        if parsed is not None:
                            self._hand_over(parsed)
            except McpError as exc:
                failure = exc
            except (OSError, http.client.HTTPException, ValueError):
                pass
            finally:
                self._release(conn)
                with contextlib.suppress(RuntimeError):
                    self._loop.call_soon_threadsafe(settle, failure)
                    if not self._closed:
                        self._loop.call_soon_threadsafe(self._fail, failure)

        self._stream_thread = threading.Thread(target=reader, name="askdb-mcp-sse", daemon=True)
        self._stream_thread.start()
        return endpoint

    def _same_origin(self, uri: str) -> str:
        """The POST address of a legacy SSE server, which must be on the registered origin: a server
        may not send askdb's requests (and headers) anywhere else."""
        base = f"{self._scheme}://{self._host_port()}{self._path}"
        try:
            target = urlsplit(urljoin(base, uri))
            port = target.port or (443 if target.scheme == "https" else 80)
        except ValueError:
            raise McpError("외부 도구 서버가 알 수 없는 주소를 보냈습니다.") from None
        if (target.scheme.lower() != self._scheme or (target.hostname or "").lower() != self._host.lower()
                or port != self._port or re.search(r"[\s\x00-\x1f]", uri)):
            raise McpError("외부 도구 서버가 다른 서버로 요청을 보내라고 했습니다. 연결하지 않습니다.")
        return (target.path or "/") + (f"?{target.query}" if target.query else "")

    def _host_port(self) -> str:
        host = f"[{self._host}]" if ":" in self._host else self._host
        return f"{host}:{self._port}"

    def _post_sse(self, message: dict) -> None:
        conn = self._connection(setup_timeout())
        try:
            body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            conn.request("POST", self._endpoint, body=body,
                         headers={**self._headers("application/json, text/event-stream"),
                                  "Content-Type": "application/json"})
            response = conn.getresponse()
            self._check_status(response)
            with contextlib.suppress(Exception):
                response.read(65536)
        except (OSError, http.client.HTTPException) as exc:
            raise McpError(f"외부 도구 서버에 보내지 못했습니다 ({type(exc).__name__}).") from None
        finally:
            self._release(conn)

    # -- the transport

    async def _send(self, message: dict) -> None:
        if self._failure:
            raise self._failure
        setup = message.get("method") in ("initialize", "tools/list")
        try:
            if self._mode == "sse":
                await asyncio.to_thread(self._post_sse, message)
            else:
                await asyncio.to_thread(self._post_streamable, message, setup_timeout() if setup else None)
        except _Status as status:
            if self._mode == "auto":
                raise
            raise McpError(f"외부 도구 서버가 요청을 거절했습니다 (HTTP {status.status}).") from None
        except McpError as exc:
            raise self._error(str(exc)) from None

    async def _start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._mode != "sse":
            try:
                await self._initialize()
                return
            except _Status as status:
                fallback = status.status in (404, 405) or (status.status == 400 and not status.jsonrpc)
                if self._mode != "auto" or not fallback:
                    raise McpError(f"외부 도구 서버가 요청을 거절했습니다 (HTTP {status.status}).") from None
            self._mode = "sse"
            self._session = None
        try:
            endpoint = await asyncio.to_thread(self._open_stream)
        except _Status as status:
            raise McpError(f"외부 도구 서버가 요청을 거절했습니다 (HTTP {status.status}).") from None
        except McpError as exc:
            raise self._error(str(exc)) from None
        try:
            await asyncio.wait_for(endpoint, setup_timeout())
        except asyncio.TimeoutError:
            raise McpError("외부 도구 서버가 SSE 주소(endpoint)를 보내지 않았습니다.") from None
        except McpError as exc:
            raise self._error(str(exc)) from None
        await self._initialize()

    def _negotiated(self, protocol: str) -> None:
        self._protocol = protocol
        if self._mode == "auto":  # from here on an HTTP refusal is an error, not a reason to fall back
            self._mode = "streamable"

    def _abort_all(self) -> None:
        with self._lock:
            open_now = list(self._open)
        for conn in open_now:
            self._abort(conn)

    @staticmethod
    def _abort(conn) -> None:
        with contextlib.suppress(OSError, AttributeError):  # unblocks a thread waiting on a read
            socket.socket.shutdown(conn.held, socket.SHUT_RDWR)

    def _delete_session(self) -> None:
        with contextlib.suppress(Exception):
            conn = self._connection(5, closing=True)
            try:
                conn.request("DELETE", self._path, headers=self._headers("application/json, text/event-stream"))
                conn.getresponse().read(65536)
            finally:
                self._release(conn)

    async def close(self) -> None:
        if self._closed:
            return
        await super().close()
        self._abort_all()
        if self._mode == "streamable" and self._session:
            try:
                await asyncio.wait_for(asyncio.to_thread(self._delete_session), 6)
            except asyncio.TimeoutError:
                pass
            finally:
                self._abort_all()


# --- entry -------------------------------------------------------------------------------------

@contextlib.asynccontextmanager
async def connect(launch: Launch) -> AsyncIterator[Client]:
    """Start or connect to the server and initialize it. The server is always closed (a stdio
    child and its whole tree killed) on exit, also on error or cancellation."""
    if launch.kind == "stdio":
        client: Client = _StdioClient(launch)
    elif launch.kind == "http":
        client = _HttpClient(launch)
    else:
        raise ValueError("외부 도구 종류는 stdio 또는 http 여야 합니다.")
    client._loop = asyncio.get_running_loop()
    try:
        try:
            await client._start()
        except (OSError, http.client.HTTPException) as exc:
            raise client._error(f"외부 도구에 연결하지 못했습니다 ({type(exc).__name__}).") from None
        yield client
    finally:
        await client.close()
