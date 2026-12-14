"""askdb on the person's own Linux account (docs/design-desktop-app.md §3): a daemon that listens on
a Unix socket in a folder only that account can enter (no TCP port: on a server every account can
reach 127.0.0.1), its control socket, and the `askdb remote` commands. `attach` is what the desktop
app runs over ssh: it starts the daemon when there is none and relays the control protocol."""
from __future__ import annotations

import contextlib
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import control, osdep

TMP_ROOT = "/tmp"  # where the run folder goes when the home folder cannot hold a socket
SOCKET_PATH_LIMIT = 100  # sun_path holds 104 (macOS) or 108 (Linux) bytes
LOG_LIMIT = 1 << 20
IDLE_MINUTES = 10.0  # without a window, a browser or a job for this long, the daemon ends
START_SECONDS = 20.0
NOT_HERE = "askdb remote 는 리눅스 서버(와 macOS)에서만 씁니다."
NOT_RUNNING = "이 계정에서 실행 중인 askdb가 없습니다."
UNSAFE = "소켓 폴더를 안전하게 만들 수 없습니다: {path} (다른 사용자의 것이거나 링크입니다)"


# --- the run folder ----------------------------------------------------------------------------

def _private(folder: Path) -> bool:
    """A real folder of this account that nobody else can enter; made so when it is ours."""
    with contextlib.suppress(FileExistsError):
        folder.mkdir(mode=0o700, parents=True)
    found = os.lstat(folder)
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid():
        return False
    if stat.S_IMODE(found.st_mode) != 0o700:
        os.chmod(folder, 0o700)
    return True


def _holds_sockets(folder: Path) -> bool:
    """Some network file systems refuse to make a socket."""
    probe = folder / f"p{os.getpid()}.sock"
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind(str(probe))
    except OSError:
        return False
    finally:
        sock.close()
        with contextlib.suppress(OSError):
            probe.unlink()
    return True


def run_folder() -> Path:
    """`~/.local/state/askdb/run`, or `/tmp/askdb-<uid>` where the home folder cannot serve."""
    home = Path.home() / ".local" / "state" / "askdb" / "run"
    if len(os.fsencode(home / "http.sock")) <= SOCKET_PATH_LIMIT:
        with contextlib.suppress(OSError):
            if _private(home) and _holds_sockets(home):
                return home
    fallback = Path(TMP_ROOT) / f"askdb-{os.getuid()}"
    found = None
    with contextlib.suppress(FileNotFoundError):
        found = os.lstat(fallback)
    # In a shared folder only one made by us with our mode is used: nothing there is "fixed" into one.
    if found is not None and not (stat.S_ISDIR(found.st_mode) and found.st_uid == os.getuid()
                                  and stat.S_IMODE(found.st_mode) == 0o700):
        raise SystemExit(UNSAFE.format(path=fallback))
    try:
        if not _private(fallback):
            raise SystemExit(UNSAFE.format(path=fallback))
    except OSError as exc:
        raise SystemExit(UNSAFE.format(path=fallback)) from exc
    return fallback


# --- the daemon --------------------------------------------------------------------------------

class Daemon(control.Control):
    def __init__(self, folder: Path, idle_minutes: float = IDLE_MINUTES):
        super().__init__(socket_path=str(folder / "http.sock"), remote=socket.gethostname())
        self.folder, self.idle = folder, idle_minutes * 60
        self.listener: socket.socket | None = None

    def start(self) -> None:
        from .web import listen_unix

        self.listener = listen_unix(str(self.folder / "ctl.sock"))
        threading.Thread(target=self._accept, name="askdb-control", daemon=True).start()
        threading.Thread(target=self._watch, name="askdb-idle", daemon=True).start()

    def fail(self, code: str, message: str) -> None:
        """Why it did not start, for the `attach` that is waiting."""
        path = self.folder / "error.json"
        path.unlink(missing_ok=True)
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(control.encode({"error": code, "message": message}))

    def _accept(self) -> None:
        while True:
            try:
                found, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(found,), daemon=True).start()

    def _serve(self, found: socket.socket) -> None:
        with found, found.makefile("r", encoding="utf-8", errors="replace") as lines:
            def write(text: str) -> None:
                found.sendall(text.encode("ascii"))
            control.pump(self, lines, write)

    def idle_for(self) -> float:
        return time.monotonic() - self.seen

    def _watch(self) -> None:
        while not self.stopping:
            time.sleep(max(0.1, min(5.0, self.idle / 4)))
            if self.keep or self.clients or self.idle_for() < self.idle or not self.wait_ready(0):
                continue
            try:
                if self._running_jobs():
                    self.touch()  # a job: the time starts again when it is over
                    continue
                self._loop.call_soon_threadsafe(self.shutdown)
            except RuntimeError:  # the loop is gone
                return

    def _running_jobs(self) -> bool:
        import asyncio

        async def look():
            return self.busy()
        return bool(asyncio.run_coroutine_threadsafe(look(), self._loop).result(30))


def serve_daemon(idle_minutes: float = IDLE_MINUTES) -> None:
    """`askdb remote serve`: one per account; a second one leaves at once."""
    from . import web

    os.umask(0o077)  # sockets, the log and whatever is made while running: this account's only
    folder = run_folder()
    lock = os.fdopen(os.open(folder / "daemon.lock", os.O_RDWR | os.O_CREAT, 0o600), "r+b")
    try:
        osdep.lock(lock)
    except BlockingIOError:
        lock.close()
        return
    lock.truncate(0)
    lock.write(f"{os.getpid()}\n".encode())
    lock.flush()
    for name in ("http.sock", "ctl.sock", "error.json"):  # only the holder of the lock removes them
        (folder / name).unlink(missing_ok=True)
    daemon = Daemon(folder, idle_minutes)
    try:
        web.serve(None, open_browser=False, control=daemon)
    finally:
        if daemon.listener is not None:
            daemon.listener.close()
        for name in ("http.sock", "ctl.sock"):
            (folder / name).unlink(missing_ok=True)
        osdep.unlock(lock)
        lock.close()


# --- talking to it ------------------------------------------------------------------------------

def dial(folder: Path) -> socket.socket | None:
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.connect(str(folder / "ctl.sock"))
    except OSError:
        sock.close()
        return None
    return sock


def _log(folder: Path) -> int:
    path = folder / "remote.log"
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_LIMIT:
            os.replace(path, folder / "remote.log.1")
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)


def spawn(folder: Path, idle_minutes: float = IDLE_MINUTES) -> subprocess.Popen:
    """A daemon that outlives this ssh session: a session of its own, nothing of ssh's held open."""
    log = _log(folder)
    try:
        return subprocess.Popen(
            [*osdep.self_command(), "remote", "serve", "--idle-exit", str(idle_minutes)], stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, env=osdep.child_env(), **osdep.detached_options())
    finally:
        os.close(log)


def _failure(folder: Path) -> dict:
    try:
        return json.loads((folder / "error.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"error": "start", "message": f"서버의 askdb를 시작하지 못했습니다. 서버의 {folder / 'remote.log'} 를 확인하세요."}


def connect_or_start(folder: Path) -> tuple[socket.socket | None, bool]:
    """(the control socket, whether a daemon was started for it)."""
    found = dial(folder)
    if found is not None:
        return found, False
    (folder / "error.json").unlink(missing_ok=True)
    child = spawn(folder)
    end = time.monotonic() + START_SECONDS
    while time.monotonic() < end:
        found = dial(folder)
        if found is not None:
            return found, True
        if child.poll() not in (None, 0):  # 0: another daemon holds the lock and is still starting
            break
        time.sleep(0.05)
    return None, True


def attach(stdin=None, stdout=None) -> int:
    """Relay the control protocol between this process's stdio and the daemon, starting one when
    there is none. When stdin ends (ssh is gone) this leaves and the daemon stays."""
    stdin, stdout = stdin or sys.stdin.buffer, stdout or sys.stdout.buffer
    folder = run_folder()
    sock, started = connect_or_start(folder)
    if sock is None:
        stdout.write(control.encode(_failure(folder)).encode("ascii"))
        stdout.flush()
        return 1

    def upward() -> None:
        try:
            for line in iter(stdin.readline, b""):
                sock.sendall(line)
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_WR)
    threading.Thread(target=upward, daemon=True).start()
    with sock, sock.makefile("rb") as replies:
        first = True
        for line in replies:
            if first:  # the hello: whether this caller started the daemon
                hello = json.loads(line)
                line = control.encode({**hello, "started": started}).encode("ascii")
                first = False
            try:
                stdout.write(line)
                stdout.flush()
            except OSError:
                break
    return 0


class Caller:
    """One conversation with the running daemon, for the commands typed on the server."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lines = sock.makefile("r", encoding="utf-8")
        self.hello = json.loads(self.lines.readline())

    def request(self, message: dict) -> dict:
        self.sock.sendall(control.encode(message).encode("ascii"))
        return json.loads(self.lines.readline())

    def close(self) -> None:
        self.lines.close()
        self.sock.close()


def command(args) -> int:
    """`askdb remote <action>`."""
    if osdep.WINDOWS:
        sys.exit(NOT_HERE)
    if args.action == "serve":
        serve_daemon(args.idle_exit)
        return 0
    if args.action == "attach":
        return attach()
    sock = dial(run_folder())
    if sock is None:
        if args.action == "stop":
            print(NOT_RUNNING)
            return 0
        if args.action == "status":
            print(NOT_RUNNING)
            return 1
        sock, _ = connect_or_start(run_folder())  # a ticket: started for it
        if sock is None:
            sys.exit(_failure(run_folder()).get("message"))
    caller = Caller(sock)
    try:
        if args.action == "status":
            found = caller.request({"op": "status"})
            print(f"실행 중 (askdb {caller.hello['version']}) · 저장 위치: {caller.hello['data']}")
            print("작업: " + (", ".join(found["text"]) or "없음"))
        elif args.action == "stop":
            found = caller.request({"op": "stop", "force": args.force})
            if not found.get("stopped"):
                sys.exit(", ".join(found.get("text", [])) + " 중입니다. 끝난 뒤 다시 하거나 --force 를 붙이세요.")
            print("askdb를 껐습니다.")
        else:
            caller.request({"op": "front", "port": args.front})
            ticket = caller.request({"op": "ticket"})["ticket"]
            print(f"PC 에서: ssh -N -L 127.0.0.1:{args.front}:{caller.hello['socket']} <이 서버>\n"
                  f"그리고 1분 안에 브라우저에서: http://127.0.0.1:{args.front}/?ticket={ticket}")
    finally:
        caller.close()
    return 0
