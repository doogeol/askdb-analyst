"""The control protocol between the desktop app (or `askdb remote`) and a running askdb server
(docs/design-desktop-app.md §2): JSON, one object per line. The session token never travels here;
a caller gets one-use tickets. `Control` answers one message on the server's event loop, whatever
thread asks; `pump` carries the lines of one caller."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import secrets
import sys
import threading
import time

from . import __version__

PROTOCOL = 1
BAD_REQUEST = "askdb가 알 수 없는 요청입니다. 앱과 askdb의 버전을 확인하세요."


class Control:
    def __init__(self, socket_path: str | None = None, remote: str | None = None):
        self.instance = secrets.token_hex(8)  # changes when the server process changes
        self.socket_path = socket_path  # None: the server listens on a loopback TCP port
        self.remote = remote  # the server's host name, when askdb runs as a daemon for another PC
        self.front: set[int] = set()  # local ports of tunnels whose Host and Origin are accepted
        self.port: int | None = None
        self.data = ""
        self.started = True  # False: this caller joined a server that was already running
        self.keep = False  # stay although no window is open
        self.clients = 0
        self.seen = time.monotonic()  # the last request of a browser, window or caller
        self.stopping = False
        self.server = None  # the uvicorn server, set by `web.serve`
        self._app = self._loop = None
        self._ready = threading.Event()

    def touch(self) -> None:
        self.seen = time.monotonic()

    def attach(self, app, loop) -> None:
        """An app is being served (again after the storage location changed)."""
        self._app, self._loop = app, loop
        self._ready.set()

    def detach(self) -> None:
        self._ready.clear()

    def wait_ready(self, timeout: float = 120.0) -> bool:
        return self._ready.wait(timeout)

    def hello(self) -> dict:
        return {"hello": 1, "protocol": PROTOCOL, "version": __version__, "instance": self.instance,
                "data": self.data, "started": self.started,
                **({"socket": self.socket_path} if self.socket_path else {"port": self.port})}

    def busy(self) -> list[dict]:
        return self._app.state.activity()

    async def _answer(self, message: dict) -> dict:
        op = message.get("op")
        if op == "front":
            port = message.get("port")
            if type(port) is not int or not 0 < port < 65536:
                return {"error": "protocol", "message": BAD_REQUEST}
            self.front.add(port)
            return {"front": port}
        if op == "ticket":
            return {"ticket": self._app.state.new_ticket()}
        if op == "keep":
            self.keep = message.get("on") is True
            return {"keep": self.keep}
        found = self.busy() if op in ("status", "stop") else []
        kind = next((item["kind"] for item in found if item["kind"] == "sync"), found[0]["kind"] if found else None)
        if op == "status":
            return {"busy": kind, "text": [item["text"] for item in found], "clients": self.clients}
        if op == "stop":
            if found and message.get("force") is not True:
                return {"busy": kind, "text": [item["text"] for item in found]}
            self.stopping = True
            self._loop.call_later(0.1, self.shutdown)  # the reply leaves first
            return {"stopped": True}
        return {"error": "protocol", "message": BAD_REQUEST}

    def shutdown(self) -> None:
        self.stopping = True
        if self.server is not None:
            self.server.should_exit = True

    def handle(self, message: dict) -> dict:
        """Answer one message; called from a thread that is not the event loop's."""
        self.touch()
        if not self.wait_ready(30):
            return {"error": "unavailable", "message": "askdb가 아직 준비되지 않았습니다."}
        future = asyncio.run_coroutine_threadsafe(self._answer(message), self._loop)
        try:
            return future.result(30)
        except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError, RuntimeError):
            future.cancel()
            return {"error": "unavailable", "message": "askdb가 응답하지 않습니다."}


def local_child(control) -> bool:
    """Whether this server is this PC's own: `askdb web` (no control), or the desktop app's child
    (`Stdio`) on a loopback TCP port, which behaves like `askdb web`. Not the daemon that serves another
    PC (`remote`) nor a tunnel's Unix socket (`socket_path`): a link or an address made there would name
    the server's PC, not the one the person sits at."""
    return control is None or not (getattr(control, "remote", None) or getattr(control, "socket_path", None))


def encode(message: dict) -> str:
    return json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"


def pump(control: Control, lines, write) -> None:
    """One caller: the hello first, then an answer per line, until it hangs up."""
    if not control.wait_ready():
        return
    control.clients += 1
    try:
        write(encode(control.hello()))
        for line in lines:
            try:
                message = json.loads(line)
                assert isinstance(message, dict)
            except (ValueError, AssertionError, RecursionError):
                write(encode({"error": "protocol", "message": BAD_REQUEST}))
                continue
            reply = control.handle(message)
            write(encode(reply))
            if reply.get("stopped"):
                return
    except (OSError, ValueError):  # the caller went away in the middle of a line
        pass
    finally:
        control.clients -= 1
        control.touch()


def stdio():
    """(lines in, write out) on the real stdin and stdout, which nothing else may use afterwards:
    what askdb prints goes to stderr, and its children get an empty stdin."""
    sys.stdout.flush()
    inbound = os.fdopen(os.dup(0), "r", encoding="utf-8", errors="replace")
    outbound = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def write(text: str) -> None:
        outbound.write(text)
        outbound.flush()
    return inbound, write


class Stdio(Control):
    """`askdb web --control-stdio`: the caller owns this server, which ends when the caller does."""

    def __init__(self):
        super().__init__()
        self.lines, self.write = stdio()

    def start(self) -> None:
        def run() -> None:
            pump(self, self.lines, self.write)
            if self.wait_ready(30) and self._loop is not None:  # stopped, or the caller is gone
                self._loop.call_soon_threadsafe(self.shutdown)
        threading.Thread(target=run, name="askdb-control", daemon=True).start()

    def fail(self, code: str, message: str) -> None:
        self.write(encode({"error": code, "message": message}))
