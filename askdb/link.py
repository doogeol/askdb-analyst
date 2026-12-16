"""One connection of the desktop app: the helper process it owns and the control protocol spoken
over that process's stdin and stdout (docs/design-desktop-app.md §1-3). Knows no window toolkit."""
from __future__ import annotations

import collections
import json
import queue
import re
import socket
import subprocess
import threading

from . import control, osdep, ports

HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,252}")  # what a person types after `ssh`
ASKDB_PATH = re.compile(r"[A-Za-z0-9_./~][A-Za-z0-9_./~-]{0,199}")  # no spaces: the server's shell reads it
DEFAULT_ASKDB = ".local/bin/askdb"  # from the home folder: a command over ssh does not read the profile
FIRST_PORT, PORT_TRIES = ports.DESKTOP_FIRST, ports.SCAN
HELLO_SECONDS = 40  # ssh's own connect (15 s at most) and the daemon's start (20 s)
RETRY_SECONDS = (1, 2, 5, 10, 30)  # then every 30 s
FORBIDDEN_HOST = "github.com 은 서버 연결 대상이 아닙니다."
BAD_HOST = "서버 이름은 ssh 뒤에 쓰는 이름만 넣을 수 있습니다 (예: analysis01, me@10.0.3.7)."
BAD_PATH = "서버의 askdb 위치에는 영문·숫자와 _ . / ~ - 만 쓸 수 있습니다."
NO_SSH = "ssh 를 찾지 못했습니다. Windows 는 설정 › 앱 › 선택적 기능 › OpenSSH 클라이언트를 추가하세요."
MOVED_PORT = "이 PC의 포트가 바뀌어 화면 설정 일부가 초기화되었습니다."
TOO_OLD = "서버의 askdb가 너무 오래되었습니다. 이 앱과 같은 버전으로 올려 주세요."


class LinkError(Exception):
    """The connection could not be made or was lost; the message is for the person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Helper:
    """A child that speaks one JSON object per line. Lines of other text are ignored."""

    def __init__(self, argv: list[str], env: dict | None = None, popen=subprocess.Popen):
        self.proc = popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env, **osdep.hidden_options())
        self.replies: queue.Queue = queue.Queue()
        self.errors: collections.deque = collections.deque(maxlen=200)
        self._readers = [threading.Thread(target=self._read_out, daemon=True),
                         threading.Thread(target=self._read_err, daemon=True)]
        for thread in self._readers:
            thread.start()

    def _read_out(self) -> None:
        try:
            for line in self.proc.stdout:
                try:
                    found = json.loads(line.decode("utf-8"))
                except (ValueError, RecursionError):
                    continue
                if isinstance(found, dict):
                    self.replies.put(found)
        except (OSError, ValueError):
            pass
        finally:
            self.replies.put(None)

    def _read_err(self) -> None:
        try:
            for line in self.proc.stderr:  # drained, so that the helper never waits for a reader
                self.errors.append(line.decode("utf-8", "replace").rstrip())
        except (OSError, ValueError):
            pass

    def next(self, timeout: float) -> dict | None:
        """The next object, None when the helper's output has ended; queue.Empty after `timeout`."""
        found = self.replies.get(timeout=timeout)
        if found is None:
            self.replies.put(None)  # for whoever asks next
        return found

    def send(self, message: dict) -> None:
        self.proc.stdin.write(control.encode(message).encode("ascii"))
        self.proc.stdin.flush()

    def ended(self, timeout: float = 5) -> int | None:
        """The exit status once it has ended, with its last words read."""
        try:
            status = self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None
        for thread in self._readers:
            thread.join(2)
        return status

    def stderr_text(self) -> str:
        return "\n".join(self.errors)

    def close(self, timeout: float = 10) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        if self.ended(timeout) is None:
            osdep.kill_tree(self.proc.pid, True)
            if self.proc.poll() is None:
                self.proc.kill()
            self.ended(5)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except OSError:
                pass


class Link:
    """What both kinds of connection have in common. `port` is the local end."""

    kind = ""

    def __init__(self):
        self.helper: Helper | None = None
        self.hello: dict = {}
        self.port: int | None = None
        self.closing = False
        self._turn = threading.Lock()  # one request at a time: replies come in order

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def request(self, message: dict, timeout: float = 40) -> dict:
        with self._turn:
            helper = self.helper
            if helper is None:
                raise LinkError("lost", "askdb와 연결되어 있지 않습니다.")
            try:
                helper.send(message)
                reply = helper.next(timeout)
            except (OSError, ValueError, queue.Empty):
                reply = None
        if reply is None:
            raise LinkError("lost", "askdb와 연결이 끊겼습니다.")
        if "error" in reply:
            raise LinkError(str(reply["error"]), str(reply.get("message", "")))
        return reply

    def ticket_url(self, query: str = "") -> str:
        """An address that signs a window or a browser in, once, within a minute."""
        ticket = self.request({"op": "ticket"})["ticket"]
        return f"{self.base}/?ticket={ticket}{query}"

    def status(self) -> dict:
        return self.request({"op": "status"})

    def stop(self, force: bool = False) -> dict:
        return self.request({"op": "stop", "force": force})

    def check_hello(self, found: dict) -> dict:
        if "error" in found:
            raise LinkError(str(found["error"]), str(found.get("message", "")))
        if found.get("hello") != 1 or type(found.get("instance")) is not str:
            raise LinkError("protocol", TOO_OLD)
        if found.get("protocol") != control.PROTOCOL:
            older = type(found.get("protocol")) is int and found["protocol"] < control.PROTOCOL
            side = "서버를 올려 주세요" if older else "이 PC의 앱을 올려 주세요"
            raise LinkError("protocol", f"서버의 askdb({found.get('version', '?')})와 이 앱의 버전이 맞지 않습니다. {side}.")
        return found


class LocalLink(Link):
    """A child `askdb web` on this PC, ended with its connection."""

    kind = "local"

    def __init__(self, workspace: str | None = None, command: list[str] | None = None, env: dict | None = None,
                 on_lost=None, popen=subprocess.Popen):
        super().__init__()
        self.workspace, self.command, self.env, self.on_lost, self.popen = workspace, command, env, on_lost, popen

    def connect(self, timeout: float = 90) -> dict:
        argv = [*(self.command or osdep.server_command()), "web", "--control-stdio",
                *([self.workspace] if self.workspace else [])]
        try:
            helper = self.helper = Helper(argv, self.env or osdep.child_env(), self.popen)
        except OSError as exc:
            raise LinkError("start", f"askdb를 시작하지 못했습니다 ({exc.strerror or type(exc).__name__}).") from None
        try:
            found = helper.next(timeout)
        except queue.Empty:
            found = None
        try:
            if found is None:
                last = "\n".join(list(helper.errors)[-3:])
                raise LinkError("start", "askdb를 시작하지 못했습니다." + (f"\n{last}" if last else ""))
            self.hello = self.check_hello(found)
        except LinkError:
            self.close(force=True)
            raise
        self.port = self.hello["port"]
        threading.Thread(target=self._watch, args=(helper,), daemon=True).start()
        return self.hello

    def _watch(self, helper: Helper) -> None:
        helper.proc.wait()
        if not self.closing and self.helper is helper and self.on_lost is not None:
            self.on_lost(self)

    def close(self, force: bool = False) -> None:
        """Stop the server and wait for it. `force` is for when nobody is left to ask."""
        self.closing = True
        helper = self.helper
        if helper is None:
            return
        if not force and helper.proc.poll() is None:
            try:
                self.request({"op": "stop", "force": True}, timeout=10)
            except LinkError:
                pass
        helper.close(20)
        self.helper = None


# --- a server over ssh (design §3) --------------------------------------------------------------

def check_host(host: str, port: int | None = None, ssh: str | None = None, run=subprocess.run) -> None:
    """The one host rule: never github.com, as typed or as the person's ssh config resolves it.
    Intranet names and addresses are all allowed."""
    if not isinstance(host, str) or not HOST.fullmatch(host):
        raise LinkError("host", BAD_HOST)

    def github(name: str) -> bool:
        name = name.rpartition("@")[2].rstrip(".").lower()
        return name == "github.com" or name.endswith(".github.com")
    if github(host):
        raise LinkError("host", FORBIDDEN_HOST)
    ssh = ssh or osdep.ssh_path()
    if not ssh:
        raise LinkError("no_ssh", NO_SSH)
    try:
        found = run([ssh, "-G", *(["-p", str(port)] if port else []), "--", host], stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=15, **osdep.hidden_options())
    except (OSError, subprocess.SubprocessError):
        found = None
    if found is None or found.returncode != 0:
        raise LinkError("config", "ssh 설정에서 이 서버를 확인하지 못했습니다. 터미널에서 ssh -G 로 확인하세요.")
    for line in found.stdout.splitlines():
        name, _, value = line.partition(" ")
        if name == "hostname" and github(value.strip()):
            raise LinkError("host", FORBIDDEN_HOST)


def ssh_command(ssh: str, host: str, port: int | None, askdb: str, forward: tuple[int, str] | None = None) -> list[str]:
    """askdb never passes a password, a token or a ticket, and ssh never asks a question."""
    options = ["BatchMode=yes", "StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes", "ConnectTimeout=15",
               "ServerAliveInterval=15", "ServerAliveCountMax=3", "ForwardAgent=no", "ForwardX11=no",
               "PermitLocalCommand=no", "GatewayPorts=no", "RequestTTY=no"]
    command = [ssh, "-T", *(part for option in options for part in ("-o", option))]
    if port:
        command += ["-p", str(port)]
    if forward:
        command += ["-L", f"127.0.0.1:{forward[0]}:{forward[1]}"]
    return [*command, "--", host, askdb, "remote", "attach", "--protocol", str(control.PROTOCOL)]


def classify(stderr: str, status: int | None, host: str) -> tuple[str, str, bool]:
    """(code, what to tell the person, whether to try again) from how ssh ended. The fragments are
    OpenSSH's own English, which it does not translate."""
    def said(*fragments: str) -> bool:
        return any(fragment in stderr for fragment in fragments)
    if status in (126, 127) or said("command not found") or re.search(r"askdb[^\n]*: No such file", stderr):
        return "no_askdb", "서버에 askdb가 없습니다. README의 '서버에서 쓰기'대로 설치하세요.", False
    if said("REMOTE HOST IDENTIFICATION HAS CHANGED"):
        return "hostkey_changed", "서버의 지문이 저장된 것과 다릅니다. 연결하지 않았습니다. 서버 관리자에게 확인하세요.", False
    if said("Host key verification failed"):
        return "hostkey_unknown", "처음 접속하는 서버입니다. 터미널에서 한 번 접속해 서버 지문을 확인해 주세요.", False
    if said("Permission denied"):
        return "auth", ("키 암호나 비밀번호를 묻는 서버입니다. ssh-agent에 키를 올린 뒤 다시 연결하세요. "
                        + ("(PowerShell: Start-Service ssh-agent; ssh-add)" if osdep.WINDOWS
                           else '(터미널: eval "$(ssh-agent -s)"; ssh-add)')), False
    if said("Address already in use", "cannot listen to port", "Could not request local forwarding"):
        return "port", "이 PC의 포트를 쓸 수 없습니다.", False
    if said("administratively prohibited"):
        return "forward", "서버가 연결 전달을 허용하지 않습니다. 관리자에게 AllowStreamLocalForwarding 설정을 문의하세요.", False
    if said("invalid choice", "unrecognized arguments"):
        return "too_old", TOO_OLD, False
    unreachable = f"서버에 닿지 않습니다 ({host}). 네트워크나 VPN을 확인하세요."
    if status == 255 or said("Could not resolve", "timed out", "Connection refused", "No route to host",
                             "Network is unreachable", "Connection closed", "Connection reset", "Broken pipe"):
        return "unreachable", unreachable, True
    last = stderr.strip().splitlines()[-1:] or [""]
    return "start", f"서버의 askdb를 시작하지 못했습니다. {last[0]}".strip(), False


def free_port(start: int, taken: set[int]) -> int:
    for port in range(start, start + 200):
        if port in taken:
            continue
        with socket.socket() as sock:
            try:
                osdep.claim_port(sock)
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise LinkError("port", "이 PC에 쓸 수 있는 포트가 없습니다.")


class SshLink(Link):
    """One `ssh` with one local forward to the person's askdb on a server.

    `entry` is the saved connection (`deskconf`): `local_port` and `socket` are filled in here and
    handed to `save`. `on_event(name, **details)`: dropped (attempt, message), restored (changed),
    failed (code, message), notice (message)."""

    kind = "ssh"

    def __init__(self, entry: dict, on_event=None, save=None, taken=None, ssh: str | None = None,
                 popen=subprocess.Popen, run=subprocess.run, wait=None):
        super().__init__()
        self.entry, self.on_event, self.save = entry, on_event, save
        self.taken = taken or (lambda: set())
        self.ssh, self.popen, self.run = ssh, popen, run
        self.instance = None
        self._now = threading.Event()  # "지금 다시 연결", or closing
        self.wait = wait or self._now.wait

    @property
    def host(self) -> str:
        return self.entry["host"]

    def _checked(self) -> str:
        ssh = self.ssh or osdep.ssh_path()
        if not ssh:
            raise LinkError("no_ssh", NO_SSH)
        check_host(self.host, self.entry.get("port"), ssh, self.run)
        if not ASKDB_PATH.fullmatch(self.entry.get("askdb") or DEFAULT_ASKDB):
            raise LinkError("path", BAD_PATH)
        return ssh

    def _start(self, ssh: str, forward=None) -> tuple[Helper, dict]:
        """One ssh and the hello that came through it; LinkError (with `.retry`) otherwise."""
        argv = ssh_command(ssh, self.host, self.entry.get("port"), self.entry.get("askdb") or DEFAULT_ASKDB, forward)
        try:
            helper = Helper(argv, None, self.popen)
        except OSError as exc:
            raise LinkError("no_ssh", f"ssh 를 실행하지 못했습니다 ({exc.strerror}).") from None
        try:
            found, waited = helper.next(HELLO_SECONDS), False
        except queue.Empty:
            found, waited = None, True
        try:
            if found is None:
                status = None if waited else helper.ended()
                if waited:
                    code, message, retry = classify(helper.stderr_text(), None, self.host)
                    if code == "start":
                        code, message = "too_old", TOO_OLD
                else:
                    code, message, retry = classify(helper.stderr_text(), status, self.host)
                error = LinkError(code, message)
                error.retry = retry
                raise error
            return helper, self.check_hello(found)
        except LinkError:
            helper.close(2)
            raise

    def stop_remote(self, force: bool) -> dict:
        """서버의 askdb 끄기 without a window on it: the reply to `stop`."""
        helper, _ = self._start(self._checked())
        try:
            helper.send({"op": "stop", "force": force})
            found = helper.next(30)
        except (OSError, queue.Empty):
            found = None
        finally:
            helper.close()
        if found is None:
            raise LinkError("lost", "서버의 askdb가 응답하지 않습니다.")
        return found

    def probe(self) -> dict:
        """The first step of a new connection, and the whole of 연결 테스트: the hello, no forward."""
        helper, hello = self._start(self._checked())
        helper.close()
        return hello

    def connect(self) -> dict:
        ssh = self._checked()
        if not self.entry.get("socket"):
            helper, hello = self._start(ssh)
            helper.close()
            self._remember(socket=str(hello.get("socket", "")))
        helper, hello = self._forward(ssh)
        if hello.get("socket") != self.entry.get("socket"):  # the server moved its run folder: once more
            helper.close()
            self._remember(socket=str(hello.get("socket", "")))
            helper, hello = self._forward(ssh)
        self.helper, self.hello = helper, hello
        self.instance = hello["instance"]
        self.request({"op": "front", "port": self.port})
        self.request({"op": "keep", "on": bool(self.entry.get("keep_running"))})
        threading.Thread(target=self._watch, args=(helper,), daemon=True).start()
        return hello

    def _forward(self, ssh: str) -> tuple[Helper, dict]:
        remote = self.entry.get("socket") or ""
        if not remote.startswith("/") or any(c in remote for c in ":\n\r"):
            raise LinkError("protocol", TOO_OLD)
        saved = self.entry.get("local_port")
        port = saved or free_port(FIRST_PORT, self.taken())
        for _ in range(PORT_TRIES + 1):
            try:
                helper, hello = self._start(ssh, (port, remote))
            except LinkError as exc:
                if exc.code != "port":
                    raise
                port = free_port(port + 1, self.taken())
                continue
            self.port = port
            if port != saved:
                self._remember(local_port=port)
                if saved:
                    self._event("notice", message=MOVED_PORT)
            return helper, hello
        raise LinkError("port", "이 PC의 포트를 쓸 수 없습니다.")

    def _remember(self, **values) -> None:
        self.entry.update(values)
        if self.save is not None:
            self.save(self.entry)

    def _event(self, name: str, **details) -> None:
        if self.on_event is not None and not self.closing:
            self.on_event(name, **details)

    def retry_now(self) -> None:
        self._now.set()

    def _watch(self, helper: Helper) -> None:
        """Wait for this ssh to end; then try again for as long as the connection is wanted."""
        seen = 0
        while helper.proc.poll() is None:
            said = list(helper.errors)
            if len(said) > seen and any("administratively prohibited" in line for line in said[seen:]):
                self._event("notice", message=classify("\n".join(said[seen:]), None, self.host)[1])
            seen = len(said)
            try:
                helper.proc.wait(1)
            except subprocess.TimeoutExpired:
                pass
        if self.closing or self.helper is not helper:
            return
        self.helper = None
        helper.close(2)
        message = classify(helper.stderr_text(), helper.proc.poll(), self.host)[1]
        attempt = 0
        while not self.closing:
            attempt += 1
            self._now.clear()
            self._event("dropped", attempt=attempt, message=message)
            self.wait(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS)) - 1])
            if self.closing:
                return
            before = self.instance
            try:
                self.connect()
            except LinkError as exc:
                message = exc.message
                if getattr(exc, "retry", exc.code == "lost"):
                    continue
                self._event("failed", code=exc.code, message=exc.message)
                return
            if self.closing:  # closed while connecting
                self.close()
            else:
                self._event("restored", changed=self.instance != before)
            return

    def close(self, force: bool = False) -> None:
        """End the ssh; the server's askdb decides by itself whether to stay."""
        self.closing = True
        self._now.set()
        helper, self.helper = self.helper, None
        if helper is not None:
            helper.close(5)
