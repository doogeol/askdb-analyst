"""askdb on a server (design §3), with a fake `ssh` on this machine and a temporary "server" HOME.
No host is contacted."""
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from askdb import control, link, osdep, remote, web
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).parent / "fakes" / "fake_ssh.py"
posix = pytest.mark.skipif(os.name == "nt", reason="the server side runs on Linux and macOS")


# --- what ssh is asked, and what its failures mean (no process needed) ----------------------------

def test_the_ssh_command_asks_nothing_and_forwards_nothing_else():
    command = link.ssh_command("/usr/bin/ssh", "me@db01", 2222, link.DEFAULT_ASKDB, (18765, "/run/http.sock"))
    given = [command[i + 1] for i, word in enumerate(command) if word == "-o"]
    for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes", "ForwardAgent=no",
                   "ForwardX11=no", "PermitLocalCommand=no", "GatewayPorts=no", "RequestTTY=no"):
        assert option in given
    assert command[command.index("-L") + 1] == "127.0.0.1:18765:/run/http.sock"
    assert command[command.index("--"):] == ["--", "me@db01", ".local/bin/askdb", "remote", "attach", "--protocol", "1"]
    assert command[command.index("-p") + 1] == "2222"


def test_no_part_of_askdb_weakens_the_host_key_check():
    for path in (ROOT / "askdb").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "accept-new" not in text and "StrictHostKeyChecking=no" not in text, path.name
        assert not re.search(r"known_hosts.*(open|write|unlink)", text), path.name


def answers(hostname):
    def run(argv, **given):
        assert argv[1] == "-G" and argv[-2] == "--"
        return subprocess.CompletedProcess(argv, 0, f"user a\nhostname {hostname or argv[-1].rpartition('@')[2]}\n", "")
    return run


@pytest.mark.parametrize("host", ["github.com", "GitHub.com.", "gist.github.com", "git@github.com"])
def test_github_is_never_a_target(host):
    with pytest.raises(link.LinkError, match="github.com"):
        link.check_host(host, ssh="ssh", run=answers(None))


def test_an_alias_that_leads_to_github_is_refused():
    with pytest.raises(link.LinkError, match="github.com"):
        link.check_host("code", ssh="ssh", run=answers("ssh.github.com"))


@pytest.mark.parametrize("host", ["10.0.3.7", "db01", "me@host.corp.local", "analysis.internal", "192.168.0.2"])
def test_intranet_hosts_are_accepted(host):
    link.check_host(host, ssh="ssh", run=answers(None))


@pytest.mark.parametrize("host", ["-oProxyCommand=calc", "a b", "db;rm", "", "$(x)", "db\n-v"])
def test_a_name_that_is_not_a_host_is_refused_before_ssh_sees_it(host):
    def never(*args, **given):
        raise AssertionError("ssh was run")
    with pytest.raises(link.LinkError) as found:
        link.check_host(host, ssh="ssh", run=never)
    assert found.value.code == "host"


def test_a_config_ssh_cannot_read_stops_the_connection():
    failed = lambda argv, **given: subprocess.CompletedProcess(argv, 255, "", "bad config")
    with pytest.raises(link.LinkError) as found:
        link.check_host("db", ssh="ssh", run=failed)
    assert found.value.code == "config"


@pytest.mark.parametrize("stderr, status, code, again", [
    ("No ED25519 host key is known for db.\nHost key verification failed.", 255, "hostkey_unknown", False),
    ("REMOTE HOST IDENTIFICATION HAS CHANGED!\nHost key verification failed.", 255, "hostkey_changed", False),
    ("Permission denied (publickey).", 255, "auth", False),
    ("ssh: Could not resolve hostname db", 255, "unreachable", True),
    ("ssh: connect to host db port 22: Operation timed out", 255, "unreachable", True),
    ("client_loop: send disconnect: Broken pipe", 255, "unreachable", True),
    ("", 255, "unreachable", True),
    ("bash: .local/bin/askdb: No such file or directory", 127, "no_askdb", False),
    ("bash: .local/bin/askdb: Permission denied", 126, "no_askdb", False),
    ("askdb: error: invalid choice: 'remote'", 2, "too_old", False),
    ("open failed: administratively prohibited", 255, "forward", False),
    ("bind: Address already in use", 255, "port", False),
    ("something else", 1, "start", False)])
def test_how_ssh_ended_becomes_words(stderr, status, code, again):
    found, message, retry = link.classify(stderr, status, "db")
    assert (found, retry) == (code, again) and message


def test_the_guard_accepts_only_the_tunnel_ports_it_was_told_of(tmp_path):
    daemon = control.Control(socket_path="/unused", remote="server-1")
    app = web.create_app(tmp_path, 0, "token", daemon)
    with TestClient(app, base_url="http://127.0.0.1:18765", follow_redirects=False) as c:
        assert c.get("/").status_code == 400  # no `front` yet
        daemon.front.add(18765)
        assert c.get("/?token=token").status_code == 303
        assert c.get("/api/status").json()["remote"] == "server-1"
        assert f"askdb_{daemon.instance}" in c.cookies
        assert c.get("/", headers={"Host": "127.0.0.1:1"}).status_code == 400
        assert c.post("/api/projects", json={"name": "a"}, headers={"Origin": "http://127.0.0.1:1"}).status_code == 403


# --- the run folder -----------------------------------------------------------------------------

@posix
def test_the_run_folder_is_private(short, monkeypatch):
    monkeypatch.setenv("HOME", str(short))
    folder = remote.run_folder()
    assert folder == short / ".local" / "state" / "askdb" / "run" and stat.S_IMODE(folder.stat().st_mode) == 0o700
    folder.chmod(0o755)
    assert stat.S_IMODE(remote.run_folder().stat().st_mode) == 0o700


@posix
def test_a_home_too_deep_for_a_socket_uses_tmp_and_trusts_only_its_own_folder(short, monkeypatch):
    monkeypatch.setenv("HOME", str(short / ("x" * 90)))
    monkeypatch.setattr(remote, "TMP_ROOT", str(short))
    folder = remote.run_folder()
    assert folder == short / f"askdb-{os.getuid()}" and stat.S_IMODE(folder.stat().st_mode) == 0o700
    folder.chmod(0o777)  # someone could have made it for us to use
    with pytest.raises(SystemExit):
        remote.run_folder()
    folder.rmdir()
    (short / "elsewhere").mkdir(mode=0o700)
    folder.symlink_to(short / "elsewhere")
    with pytest.raises(SystemExit):
        remote.run_folder()


# --- the daemon and the tunnel, end to end ------------------------------------------------------

class Server:
    """The "server": a HOME of its own, and the fake ssh that leads to it."""

    def __init__(self, root: Path, monkeypatch):
        self.home, self.fake = root / "s", root / "f"
        for folder in (self.home, self.fake, self.home / "ws", root / "pc"):
            folder.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "PYTHONPATH": str(ROOT),
                    "ASKDB_CONFIG_DIR": str(self.home / "cfg"), "ASKDB_DATA_DIR": str(self.home / "ws")}
        (self.fake / "server.json").write_text(json.dumps(self.env))
        self.ssh = root / "pc" / "ssh"
        self.ssh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        self.ssh.chmod(0o755)
        monkeypatch.setenv("FAKE_SSH", str(self.fake))
        monkeypatch.setenv("PATH", f"{root / 'pc'}{os.pathsep}{os.environ['PATH']}")
        self.run = self.home / ".local" / "state" / "askdb" / "run"

    def mode(self, name: str) -> None:
        (self.fake / "mode").write_text(name)

    def calls(self) -> list:
        return [json.loads(line) for line in (self.fake / "calls.jsonl").read_text().splitlines()]

    def kill_tunnel(self) -> None:
        for pid in map(int, (self.fake / "pids").read_text().splitlines()[-1].split()):
            with pytest.MonkeyPatch.context():
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def command(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "askdb", "remote", *args], capture_output=True, text=True, encoding="utf-8",
                              env=self.env, timeout=60)

    def daemon_pid(self) -> int:
        return int((self.run / "daemon.lock").read_text().split()[0])


@pytest.fixture
def server(short, monkeypatch):
    found = Server(short, monkeypatch)
    yield found
    if (found.run / "daemon.lock").exists():
        found.command("stop", "--force")
        try:
            os.kill(found.daemon_pid(), signal.SIGKILL)
        except (ProcessLookupError, IndexError, ValueError):
            pass


def fetch(url, cookie=None):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"Cookie": cookie} if cookie else {}), timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def signed_in(one) -> str:
    status, headers, _ = fetch(one.ticket_url())
    assert status == 303
    return headers["set-cookie"].split(";")[0]


def entry(**more) -> dict:
    return {"id": "s1", "kind": "ssh", "label": "분석서버", "host": "db", **more}


def wait_for(condition, seconds=40):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    assert condition()


@posix
def test_a_first_connection_takes_two_steps_and_the_next_one(server):
    saved = []
    one = link.SshLink(entry(), save=lambda found: saved.append(dict(found)), ssh=str(server.ssh))
    hello = one.connect()
    try:
        assert hello["socket"] == str(server.run / "http.sock") and hello["started"] is False  # the probe started it
        assert one.entry["local_port"] == one.port >= link.FIRST_PORT and saved[-1]["socket"] == hello["socket"]
        cookie = signed_in(one)
        assert cookie.startswith(f"askdb_{hello['instance']}=")
        status, _, body = fetch(one.base + "/api/status", cookie)
        assert status == 200 and json.loads(body)["remote"] == socket.gethostname()
        assert stat.S_IMODE(server.run.stat().st_mode) == 0o700
        for name in ("http.sock", "ctl.sock", "remote.log"):
            assert stat.S_IMODE((server.run / name).stat().st_mode) == 0o600, name
        log = (server.run / "remote.log").read_text()
        assert cookie.split("=")[1] not in log and "token=" not in log and "ticket=" not in log
        for call in server.calls():
            assert cookie.split("=")[1] not in json.dumps(call) and "ticket" not in json.dumps(call)
        # step one without a forward, then the forward (again on another port if this one was taken)
        forwards = ["-L" in call["argv"] for call in server.calls() if "-G" not in call["argv"]]
        assert forwards[0] is False and len(forwards) >= 2 and all(forwards[1:])
        pid = server.daemon_pid()
    finally:
        one.close()
    os.kill(pid, 0)  # the daemon stays when the tunnel closes
    before = len(server.calls())
    again = link.SshLink(dict(one.entry), ssh=str(server.ssh))
    assert again.connect()["instance"] == hello["instance"] and again.port == one.port
    assert len(server.calls()) == before + 2 and server.daemon_pid() == pid  # `-G` and one ssh
    again.close()


@posix
def test_a_busy_local_port_is_passed_by_and_the_person_is_told(server):
    said = []
    server.mode("busy 18799")
    one = link.SshLink(entry(local_port=18799), on_event=lambda name, **given: said.append((name, given)),
                       ssh=str(server.ssh))
    one.connect()
    try:
        assert one.port != 18799 and one.entry["local_port"] == one.port
        assert said == [("notice", {"message": link.MOVED_PORT})]
    finally:
        one.close()


@posix
def test_a_dropped_tunnel_comes_back_and_a_new_daemon_is_noticed(server):
    events, waits = [], []
    one = link.SshLink(entry(), on_event=lambda name, **given: events.append((name, given)), ssh=str(server.ssh))
    one.wait = lambda seconds: waits.append(seconds) or time.sleep(0.05)
    one.connect()
    try:
        first, cookie = one.instance, signed_in(one)
        server.kill_tunnel()
        wait_for(lambda: ("restored", {"changed": False}) in events)
        assert fetch(one.base + "/api/status", cookie)[0] == 200  # same daemon: the page goes on

        events.clear()
        waits.clear()  # count from this drop, even if the polling thread sees a seventh retry
        server.mode("unresolved")
        server.kill_tunnel()
        wait_for(lambda: len([e for e in events if e[0] == "dropped"]) >= 6)
        assert waits[:5] == [1, 2, 5, 10, 30] and "닿지 않습니다" in events[-1][1]["message"]
        os.kill(server.daemon_pid(), signal.SIGKILL)  # the server restarted meanwhile
        server.mode("ok")
        wait_for(lambda: ("restored", {"changed": True}) in events)
        assert one.instance != first and fetch(one.base + "/api/status", cookie)[0] == 401
        assert fetch(one.base + "/api/status", signed_in(one))[0] == 200
    finally:
        one.close()


@posix
def test_a_refusal_after_a_drop_is_not_retried(server):
    events = []
    one = link.SshLink(entry(), on_event=lambda name, **given: events.append((name, given)), ssh=str(server.ssh))
    one.wait = lambda seconds: None
    one.connect()
    try:
        server.mode("changed_host")
        server.kill_tunnel()
        wait_for(lambda: any(name == "failed" for name, _ in events))
        time.sleep(0.3)
        assert [name for name, _ in events] == ["dropped", "failed"] and events[-1][1]["code"] == "hostkey_changed"
    finally:
        one.close()


@posix
@pytest.mark.parametrize("mode, code", [("unknown_host", "hostkey_unknown"), ("changed_host", "hostkey_changed"),
                                        ("denied", "auth"), ("unresolved", "unreachable"),
                                        ("no_askdb", "no_askdb"), ("old", "too_old")])
def test_a_connection_that_cannot_be_made_says_why(server, mode, code):
    server.mode(mode)
    with pytest.raises(link.LinkError) as found:
        link.SshLink(entry(), ssh=str(server.ssh)).connect()
    assert found.value.code == code


@posix
def test_a_data_folder_the_server_already_uses(server):
    holder = subprocess.Popen([sys.executable, "-m", "askdb", "web", "--control-stdio"], env=server.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        json.loads(holder.stdout.readline())
        with pytest.raises(link.LinkError) as found:
            link.SshLink(entry(), ssh=str(server.ssh)).probe()
        assert found.value.code == "held"
    finally:
        holder.stdin.close()
        holder.wait(30)
        holder.stdout.close()


@posix
def test_the_commands_on_the_server(server):
    assert server.command("status").returncode == 1
    one = link.SshLink(entry(), ssh=str(server.ssh))
    one.probe()
    found = server.command("status")
    assert found.returncode == 0 and str(server.home / "ws") in found.stdout and "작업: 없음" in found.stdout
    printed = server.command("ticket", "--front", "18999").stdout
    assert f"127.0.0.1:18999:{server.run / 'http.sock'}" in printed
    assert re.search(r"http://127\.0\.0\.1:18999/\?ticket=[\w-]{32,}", printed) and "token=" not in printed
    pid = server.daemon_pid()
    assert server.command("stop").returncode == 0
    wait_for(lambda: not (server.run / "ctl.sock").exists())
    wait_for(lambda: not alive(pid))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # Nothing from ps: a zombie that was reaped since the signal above. It is gone, not running.
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True).stdout.strip()[:1]
    return stat not in (b"", b"Z")


@posix
def test_set_data_writes_the_setting_the_screen_writes(server):
    env = {k: v for k, v in server.env.items() if k != "ASKDB_DATA_DIR"}
    chosen = server.home / "chosen"
    done = subprocess.run([sys.executable, "-m", "askdb", "remote", "set-data", str(chosen)], env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=60, input="y\n")
    assert done.returncode == 0, done.stderr + done.stdout
    saved = json.loads((server.home / "cfg" / "location.json").read_text())
    assert Path(saved["workspace"]).name == "chosen"


def daemon(server, idle: float):
    return subprocess.Popen([sys.executable, "-m", "askdb", "remote", "serve", "--idle-exit", str(idle)],
                            env=server.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


@posix
def test_the_daemon_ends_when_idle_unless_asked_to_stay(server):
    first = daemon(server, 0.03)  # 1.8 seconds
    assert first.wait(40) == 0 and not (server.run / "ctl.sock").exists()
    second = daemon(server, 0.03)
    try:
        wait_for(lambda: (server.run / "ctl.sock").exists())
        sock = remote.dial(server.run)
        caller = remote.Caller(sock)
        assert caller.request({"op": "keep", "on": True}) == {"keep": True}
        caller.close()
        time.sleep(4)
        assert second.poll() is None
        third = daemon(server, 10)  # a second daemon for the account leaves at once
        assert third.wait(30) == 0 and second.poll() is None
    finally:
        second.kill()
        second.wait(10)
