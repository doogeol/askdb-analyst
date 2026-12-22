"""Which port askdb listens on, and how a second start finds the first.

Every port number askdb prefers is written here and nowhere else (a test greps for strays). A
preferred port is only a wish: when another program (or another askdb: a second project, another
Windows user on the same PC, an RDP session) holds it, the next free one in a short range is taken,
and when the whole range is busy the system picks one (port 0). askdb never stops a program that
holds a port and never talks to one it did not start.

The port a running askdb chose is written to a small file in this account's settings folder
(`run/<key>.json`, private, replaced atomically), with a secret made for that run. A second start
for the same storage folder reads it, asks `GET /_askdb/hello` on loopback with the secret, and,
when the running askdb answers with its own process id, opens that one's address instead of failing.
A file whose askdb does not answer is stale and is removed.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import osdep

WEB = 8765            # `askdb web` and the desktop app's own server
SHARE = 8780          # the link-sharing listener (설정 › 공유)
PEER = 8790           # the PC-to-PC listener (에이전트 › 내 작업 공유)
HUB = 8791            # the optional hub (중계 서버, `askdb hub serve`)
DESKTOP_FIRST = 18765  # local ends of the desktop app's ssh forwards
SCAN = 20             # ports tried after the preferred one before asking the system
HELLO_PATH = "/_askdb/hello"
HELLO_HEADER = "x-askdb-launch"
HELLO_SECONDS = 3


def valid(value) -> bool:
    return type(value) is int and 1024 <= value <= 65535


def bind(address: str, preferred: int | None, scan: int = SCAN, reuse: bool = False,
         taken: set[int] | None = None) -> socket.socket:
    """A listening TCP socket on `address`: the preferred port if free, else the next free of the
    `scan` after it, else one the system picks. Raises OSError only when the address itself cannot
    be bound (it is not this PC's any more). `reuse`: let a port just closed open again (not Windows,
    where SO_REUSEADDR would let another program take the port too)."""
    tries: list[int] = []
    if valid(preferred):
        tries = [port for port in range(preferred, min(preferred + scan, 65535) + 1)]
    tries = [port for port in tries if port not in (taken or set())] + [0]
    last: OSError | None = None
    for port in tries:
        sock = socket.socket(socket.AF_INET)
        try:
            osdep.claim_port(sock)
            if reuse and not osdep.WINDOWS:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((address, port))
            sock.listen(128)
            return sock
        except (OSError, OverflowError) as exc:
            sock.close()
            last = exc if isinstance(exc, OSError) else OSError(str(exc))
            if isinstance(exc, OSError) and exc.errno in ADDRESS_GONE:
                raise
    raise last or OSError("no port")


# EADDRNOTAVAIL (Linux 99, macOS 49, Windows WSAEADDRNOTAVAIL 10049): the address is not this PC's.
ADDRESS_GONE = {99, 49, 10049}


# --- the runtime file -----------------------------------------------------------------------------

def run_dir() -> Path:
    from . import backends

    return backends.settings_path().with_name("run")


def key(folder) -> str:
    """One name per storage folder, the same however the path is spelt on this PC."""
    text = os.path.normcase(os.path.abspath(str(folder)))
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:20]


def runtime_path(folder) -> Path:
    return run_dir() / f"{key(folder)}.json"


def _write(path: Path, data: dict) -> None:
    from .wiki_fs import write_private

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(path, json.dumps(data, ensure_ascii=False))


def write_runtime(folder, port: int, secret: str, urls: list[str] | None = None) -> Path:
    path = runtime_path(folder)
    _write(path, {"version": 1, "pid": os.getpid(), "port": port, "secret": secret, "folder": str(folder),
                  "started": time.time(), "urls": urls or [f"http://127.0.0.1:{port}/"]})
    remember(folder, port)
    return path


def read_runtime(folder) -> dict | None:
    try:
        data = json.loads(runtime_path(folder).read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not valid(data.get("port")) or not isinstance(data.get("secret"), str) \
            or type(data.get("pid")) is not int:
        return None
    return data


def remove_runtime(folder, pid: int | None = None) -> None:
    """Remove the file; with `pid`, only when that process wrote it (never another run's)."""
    path = runtime_path(folder)
    if pid is not None:
        found = read_runtime(folder)
        if found is not None and found["pid"] != pid:
            return
    with contextlib.suppress(OSError):
        path.unlink()


def new_secret() -> str:
    return secrets.token_urlsafe(32)


# --- the port a folder had last time (so its browser storage stays with it) ----------------------

def _ports_path() -> Path:
    return run_dir() / "ports.json"


def remembered(folder) -> int | None:
    try:
        data = json.loads(_ports_path().read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    value = data.get(key(folder)) if isinstance(data, dict) else None
    return value if valid(value) else None


def remember(folder, port: int) -> None:
    if not valid(port):
        return
    try:
        data = json.loads(_ports_path().read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if data.get(key(folder)) == port:
        return
    data[key(folder)] = port
    if len(data) > 200:  # oldest first out: dicts keep insertion order
        data = dict(list(data.items())[-200:])
    with contextlib.suppress(OSError):
        _write(_ports_path(), data)


def preferred(folder, given: int | None) -> int:
    """The port to try first: the one typed (`--port`), else this folder's last one, else WEB."""
    if given == 0 or valid(given):  # 0: the system picks (tests)
        return given
    return (remembered(folder) if folder is not None else None) or WEB


# --- a second start ---------------------------------------------------------------------------------

def hello(port: int, secret: str, timeout: float = HELLO_SECONDS) -> dict | None:
    """Ask the askdb on `127.0.0.1:port` to prove it is the one that wrote the file. Its answer
    (pid, a one-use ticket), or None when nothing, or something else, answers."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}{HELLO_PATH}", headers={HELLO_HEADER: secret})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            data = json.loads(response.read(4096).decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if not isinstance(data, dict) or data.get("askdb") is not True or type(data.get("pid")) is not int:
        return None
    return data


def running(folder) -> dict | None:
    """The askdb already serving `folder` for this account, checked; None (and the stale file
    removed) when there is none. The first releases did not report a version."""
    found = read_runtime(folder)
    if found is None:
        return None
    answer = hello(found["port"], found["secret"])
    if answer is None or answer["pid"] != found["pid"]:
        remove_runtime(folder, found["pid"])
        return None
    url = f"http://127.0.0.1:{found['port']}/"
    ticket = answer.get("ticket")
    return {"port": found["port"], "pid": found["pid"], "url": url, "version": answer.get("version"),
            "open": f"{url}?ticket={ticket}" if isinstance(ticket, str) and ticket else url}
