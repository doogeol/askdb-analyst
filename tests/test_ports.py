"""Ports never collide, a second start finds the first, and opening askdb from another PC (real
ip:port) is off by default and needs the access key."""
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from askdb import lanaccess, netaddr, ports, share, web

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "t" * 43


def taken_port() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock


# --- choosing a port ------------------------------------------------------------------------------

def test_a_busy_preferred_port_is_passed_over_and_its_holder_is_left_alone():
    with taken_port() as other:
        busy = other.getsockname()[1]
        with ports.bind("127.0.0.1", busy) as mine:
            got = mine.getsockname()[1]
            assert got != busy and got != 0
        with web.listen(busy) as mine:
            assert mine.getsockname()[1] != busy
        assert other.getsockname()[1] == busy  # still listening: never taken over
        other.settimeout(0.1)
        with socket.create_connection(("127.0.0.1", busy)):
            pass


def test_a_whole_busy_range_falls_back_to_a_port_the_system_picks(monkeypatch):
    with taken_port() as a:
        busy = a.getsockname()[1]
        with ports.bind("127.0.0.1", busy, scan=0) as mine:  # only the preferred one, then port 0
            assert mine.getsockname()[1] not in (0, busy)
        with ports.bind("127.0.0.1", busy, taken={busy}) as mine:
            assert mine.getsockname()[1] != busy


def test_an_address_that_is_not_this_pcs_is_an_error_not_a_scan():
    with pytest.raises(OSError):
        ports.bind("192.0.2.123", 0)  # TEST-NET-1: never this PC's


def test_preferred_port_order(tmp_path):
    folder = tmp_path / "ws"
    assert ports.preferred(folder, None) == ports.WEB
    assert ports.preferred(folder, 9100) == 9100 and ports.preferred(folder, 0) == 0
    ports.remember(folder, 9200)
    assert ports.preferred(folder, None) == 9200, "the folder keeps its port: browser storage follows the address"
    assert ports.preferred(tmp_path / "other", None) == ports.WEB
    assert ports.preferred(folder, 80) == 9200, "a port below 1024 is never asked for"


# --- the runtime file -----------------------------------------------------------------------------

def test_runtime_file_is_private_atomic_and_removed_only_by_its_writer(tmp_path):
    folder = tmp_path / "ws"
    path = ports.write_runtime(folder, 9123, "secret-a")
    data = json.loads(path.read_text("utf-8"))
    assert data["pid"] == os.getpid() and data["port"] == 9123 and data["urls"] == ["http://127.0.0.1:9123/"]
    assert path.parent == ports.run_dir() and not list(path.parent.glob(".*.tmp"))
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0
    ports.remove_runtime(folder, os.getpid() + 1)
    assert path.exists(), "another run's file is not removed"
    ports.remove_runtime(folder, os.getpid())
    assert not path.exists()
    assert ports.key(tmp_path / "ws") == ports.key(str(tmp_path) + os.sep + "ws" + os.sep)


def test_a_stale_runtime_file_is_removed_and_nothing_is_opened(tmp_path):
    folder = tmp_path / "ws"
    with taken_port() as dead:  # something listens there that is not askdb: it is never trusted
        port = dead.getsockname()[1]
        ports.write_runtime(folder, port, "secret")
        dead.settimeout(0.1)
        assert ports.hello(port, "secret", timeout=0.5) is None
    assert ports.running(folder) is None and ports.read_runtime(folder) is None
    path = ports.runtime_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", "utf-8")
    assert ports.running(folder) is None


def test_the_hello_answers_only_this_pc_with_the_secret(tmp_path):
    app = web.create_app(tmp_path / "ws", 8000, TOKEN, launch="the-secret")
    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        good = c.get(ports.HELLO_PATH, headers={ports.HELLO_HEADER: "the-secret"})
        assert good.status_code == 200 and good.json()["pid"] == os.getpid() and good.json()["askdb"] is True
        assert good.json()["version"] == web.__version__
        ticket = good.json()["ticket"]
        assert c.get(ports.HELLO_PATH, headers={ports.HELLO_HEADER: "wrong"}).status_code == 404
        assert c.get(ports.HELLO_PATH).status_code == 404
        signed = c.get(f"/?ticket={ticket}", follow_redirects=False)
        assert signed.status_code == 303 and "askdb_8000" in signed.headers["set-cookie"]


@pytest.mark.parametrize("version", [None, "0.8.14.5"])
def test_second_start_never_silently_opens_an_older_server(tmp_path, monkeypatch, version):
    folder = tmp_path / "ws"
    ports.write_runtime(folder, 9123, "secret")
    answer = {"askdb": True, "pid": os.getpid(), "ticket": "one-use"}
    if version is not None:
        answer["version"] = version
    monkeypatch.setattr(ports, "hello", lambda port, secret: answer)
    monkeypatch.setattr(web, "open_ui", lambda *args: pytest.fail("opened the old server"))
    with pytest.raises(SystemExit) as stopped:
        web.reopen_running(web.location.Place(folder, "cli", "ok", None), True, "app")
    assert web.__version__ in str(stopped.value) and "저장" in str(stopped.value)
    assert ports.read_runtime(folder)["pid"] == os.getpid()


def test_two_instances_side_by_side_and_a_second_start_reopens_the_first(short):
    """Real processes: two storage folders on one preferred port that a third program holds."""
    env = {**os.environ, "ASKDB_CONFIG_DIR": str(short / "cfg"), "PYTHONPATH": str(ROOT),
           "ASKDB_EMBED_MODEL": "off", "PYTHONIOENCODING": "utf-8", "NO_PROXY": "*"}
    procs = []

    def start(name: str, port: int):
        (short / name).mkdir(exist_ok=True)
        proc = subprocess.Popen([sys.executable, "-m", "askdb", "web", str(short / name), "--no-open", "--port", str(port)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=str(short))
        procs.append(proc)
        return proc

    def address(proc) -> tuple[int, str]:
        seen = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            line = proc.stdout.readline().decode("utf-8", "replace")
            if not line and proc.poll() is not None:
                break
            seen.append(line)
            found = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            if found:
                return int(found[1]), "".join(seen)
        raise AssertionError("no address: " + "".join(seen))

    with taken_port() as other:
        busy = other.getsockname()[1]
        try:
            a, b = start("a", busy), start("b", busy)
            (pa, said_a), (pb, said_b) = address(a), address(b)
            assert busy not in (pa, pb) and pa != pb
            assert f"포트 {busy}번은 다른 프로그램이 쓰고 있어" in said_a + said_b
            c = start("a", busy)  # the same folder again: the running one is opened, nothing new starts
            out = c.communicate(timeout=60)[0].decode("utf-8", "replace")
            assert c.returncode == 0 and "이미 실행 중인 askdb" in out and f"127.0.0.1:{pa}/" in out, out
            assert ports.key(short / "a") != ports.key(short / "b")
            assert other.getsockname()[1] == busy
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
            for proc in procs:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(20)
                if proc.stdout:
                    proc.stdout.close()


# --- opening from another PC ------------------------------------------------------------------------

LAN_IP, PORT = "10.1.2.3", 8765
LAN = f"http://{LAN_IP}:{PORT}"
HERE = f"http://127.0.0.1:{PORT}"


def gate(key="k" * 32):
    return lanaccess.Gate(key, {f"{LAN_IP}:{PORT}"}, [f"{LAN}/"], LAN_IP, PORT)


def test_access_from_other_pcs_is_off_by_default(tmp_path):
    assert lanaccess.settings() == {"enabled": False, "address": None, "key": None}
    sock, closed = web.lan_socket(PORT, None)
    assert sock is None and not closed.on
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=LAN) as c:
        assert c.get("/").status_code == 400, "the real ip:port is not even an allowed Host"
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=HERE) as c:
        assert c.post("/remote/enter", json={"key": "x"}, headers={"Origin": HERE}).status_code == 404


def test_a_request_from_another_pc_needs_the_key(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate(), launch="s")
    with TestClient(app, base_url=LAN, follow_redirects=False) as c:
        assert c.get("/api/status").status_code == 401
        assert c.get("/static/app.js").status_code == 401
        first = c.get("/")
        assert first.status_code == 303 and first.headers["location"] == "/remote"
        assert c.get("/remote").status_code == 200 and c.get("/static/remote.js").status_code == 200
        assert c.get(ports.HELLO_PATH, headers={ports.HELLO_HEADER: "s"}).status_code == 403
        bad = c.post("/remote/enter", json={"key": "nope"}, headers={"Origin": LAN})
        assert bad.status_code == 403 and "set-cookie" not in bad.headers
        assert c.post("/remote/enter", json={"key": "k" * 32}).status_code == 403, "no Origin: refused"
        assert c.post("/remote/enter", json={"key": "k" * 32},
                      headers={"Origin": "http://evil.example"}).status_code == 403
        good = c.post("/remote/enter", json={"key": "k" * 32}, headers={"Origin": LAN})
        cookie = good.headers["set-cookie"]
        assert good.status_code == 200 and "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
        assert c.get("/api/status").status_code == 200
        assert c.put("/api/access", json={"enabled": False}, headers={"Origin": LAN}).status_code == 403
        assert c.get("/api/access").json()["open_urls"] == [], "the key is shown only on this PC"
    again = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate(), launch="s")
    with TestClient(again, base_url=HERE) as c:  # this PC itself is not asked for the key
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        assert c.get("/api/status").status_code == 200
        assert c.get("/api/access").json()["open_urls"] == [f"{LAN}/remote#{'k' * 32}"]


def test_wrong_keys_are_throttled(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    with TestClient(app, base_url=LAN) as c:
        codes = [c.post("/remote/enter", json={"key": f"bad{i}"}, headers={"Origin": LAN}).status_code
                 for i in range(lanaccess.FAILS + 1)]
        assert codes[:-1] == [403] * lanaccess.FAILS and codes[-1] == 429
        assert c.post("/remote/enter", json={"key": "k" * 32}, headers={"Origin": LAN}).status_code == 429


def test_host_allow_list_takes_the_real_ip_port_and_nothing_else(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    with TestClient(app, base_url=LAN) as c:  # signed in as another PC is (its own session, not the local one)
        assert c.post("/remote/enter", json={"key": "k" * 32}, headers={"Origin": LAN}).status_code == 200
        assert c.get("/api/status").status_code == 200
        for host in ("evil.example", f"evil.example:{PORT}", f"{LAN_IP}:{PORT + 1}", f"10.9.9.9:{PORT}", LAN_IP):
            assert c.get("/api/status", headers={"Host": host}).status_code == 400, host
        assert c.post("/api/projects", json={"name": "x"}, headers={"Origin": f"http://{LAN_IP}:{PORT + 1}"}).status_code == 403
        assert c.post("/api/projects", json={"name": "x"}, headers={"Origin": LAN}).status_code == 201


REBINDING = ["evil.example", f"evil.example:{PORT}", f"127.0.0.1.nip.io:{PORT}", f"localhost.evil.example:{PORT}", "attacker.com",
             f"{LAN_IP}:{PORT + 1}", f"127.0.0.1:{PORT + 1}", LAN_IP, f"[::1]:{PORT}", f"[fe80::1%25eth0]:{PORT}", f"[fe80::1%eth0]:{PORT}",
             f"0.0.0.0:{PORT}", f"{LAN_IP}:{PORT}@evil.example", f"evil.example:{PORT}, {LAN_IP}:{PORT}", f" {LAN_IP}:{PORT}", ""]


def test_the_main_app_takes_only_127_0_0_1_localhost_and_its_real_address_as_a_host(tmp_path):
    app = web.create_app(tmp_path / "ws", PORT, TOKEN, lan=gate())
    with TestClient(app, base_url=LAN) as c:
        assert c.post("/remote/enter", json={"key": "k" * 32}, headers={"Origin": LAN}).status_code == 200
        for host in (f"{LAN_IP}:{PORT}", f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            assert c.get("/api/status", headers={"Host": host}).status_code != 400, host
        for host in REBINDING:
            assert c.get("/api/status", headers={"Host": host}).status_code == 400, host
    with TestClient(web.create_app(tmp_path / "ws", PORT, TOKEN), base_url=HERE) as c:  # access from other PCs off
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        assert c.get("/api/status").status_code == 200
        for host in (f"{LAN_IP}:{PORT}", *REBINDING):
            assert c.get("/api/status", headers={"Host": host}).status_code == 400, host


def test_csp_and_cors_follow_the_chosen_port(tmp_path):
    for port in (8123, 9456):
        here = f"http://127.0.0.1:{port}"
        with TestClient(web.create_app(tmp_path / f"ws{port}", port, TOKEN), base_url=here) as c:
            c.cookies.set(f"askdb_{port}", TOKEN)
            answer = c.get("/api/status", headers={"Origin": here})
            assert answer.status_code == 200
            csp = answer.headers["content-security-policy"]
            assert "'self'" in csp and not re.search(r":\d{2,5}", csp), "the policy names no port"
            assert "access-control-allow-origin" not in answer.headers, "never readable cross-origin"
            other = port + 1
            assert c.post("/api/projects", json={"name": "x"},
                          headers={"Origin": f"http://127.0.0.1:{other}"}).status_code == 403
            assert c.get("/api/status", headers={"Host": f"127.0.0.1:{other}"}).status_code == 400


def test_the_address_chosen_for_other_pcs(monkeypatch):
    table = netaddr.classify([
        {"ip": "172.24.0.1", "name": "vEthernet (WSL)", "up": True, "gateway": False},
        {"ip": "172.20.5.9", "name": "이더넷", "up": True, "gateway": True},
        {"ip": "169.254.169.254", "name": "이더넷 2", "up": True, "gateway": False},
        {"ip": "10.8.0.2", "name": "OpenVPN TAP-Windows6", "up": True, "gateway": False},
    ])
    usable = {item["ip"] for item in table if item["usable"]}
    assert "169.254.169.254" not in usable and "172.20.5.9" in usable and "172.24.0.1" in usable
    virtual = next(item for item in table if item["ip"] == "172.24.0.1")
    assert virtual["group"] == "virtual" and virtual["warning"]
    monkeypatch.setattr(lanaccess, "typed_host", lambda: None)
    assert lanaccess.choose({"address": None}, table) == "172.20.5.9", "172.x is an ordinary LAN, WSL is not chosen"
    assert lanaccess.choose({"address": "172.24.0.1"}, table) == "172.24.0.1", "unless the person picks it"
    assert lanaccess.choose({"address": "169.254.169.254"}, table) == "172.20.5.9"
    assert lanaccess.choose({"address": lanaccess.ALL}, table) == lanaccess.ALL
    monkeypatch.setattr(lanaccess, "typed_host", lambda: "10.8.0.2")
    assert lanaccess.choose({"address": None}, table) == "10.8.0.2", "the personal IP typed for share links"
    assert lanaccess.shown_addresses(lanaccess.ALL, table)[0] == "172.20.5.9"


def test_open_socket_binds_the_chosen_address_on_the_same_port_when_free(monkeypatch):
    monkeypatch.setattr(lanaccess, "typed_host", lambda: None)
    found = [{"ip": "127.0.0.1", "usable": True, "recommended": True}]  # stands in for a real adapter
    with taken_port() as local:
        port = local.getsockname()[1]
        sock, opened = lanaccess.open_socket({"enabled": True, "address": None, "key": "k" * 32}, port, found)
        try:
            real = sock.getsockname()[1]
            assert sock.getsockname()[0] == "127.0.0.1" and real != port, "the local socket keeps its port"
            assert opened.on and opened.hosts == {f"127.0.0.1:{real}"} and opened.urls == [f"http://127.0.0.1:{real}/"]
        finally:
            sock.close()
    sock, closed = lanaccess.open_socket({"enabled": False}, port, found)
    assert sock is None and not closed.on
    sock, none = lanaccess.open_socket({"enabled": True, "address": None, "key": "k" * 32}, port, [])
    assert sock is None and none.problem


def test_the_access_settings_api(tmp_path, monkeypatch):
    table = [{"ip": "10.1.2.3", "usable": True, "recommended": True, "label": "개인 PC 주소", "group": "personal"}]
    monkeypatch.setattr(netaddr, "candidates", lambda fresh=False: table)
    with TestClient(web.create_app(tmp_path / "ws", 8321, TOKEN), base_url="http://127.0.0.1:8321") as c:
        c.cookies.set("askdb_8321", TOKEN)
        post = {"Origin": "http://127.0.0.1:8321"}
        view = c.get("/api/access").json()
        assert view["local_url"] == "http://127.0.0.1:8321/" and view["port"] == 8321
        assert not view["enabled"] and not view["running"] and view["from_here"]
        assert c.put("/api/access", json={"enabled": True}, headers=post).status_code == 400, "consent first"
        assert c.put("/api/access", json={"address": "169.254.169.254"}, headers=post).status_code == 400
        assert c.put("/api/access", json={"address": "8.8.8.8"}, headers=post).status_code == 400
        on = c.put("/api/access", json={"enabled": True, "consent": True}, headers=post).json()
        assert on["enabled"] and on["pending"] and not on["running"], "applies at the next start"
        saved = lanaccess.settings()
        assert saved["enabled"] and len(saved["key"]) >= 16
        if os.name != "nt":
            assert lanaccess.path().stat().st_mode & 0o077 == 0
        assert c.put("/api/access", json={"address": "all"}, headers=post).json()["address"] == "all"
        assert c.post("/api/access/key", json={}, headers=post).status_code == 200
        assert lanaccess.settings()["key"] != saved["key"]


def test_the_remote_daemon_and_a_tunnel_never_listen_elsewhere(tmp_path):
    from askdb import control

    sock, closed = web.lan_socket(PORT, control.Control(remote="server"))
    assert sock is None and not closed.on
    sock, closed = web.lan_socket(PORT, control.Control(socket_path="/tmp/askdb-x.sock"))
    assert sock is None and not closed.on, "a tunnel's Unix socket is not this PC's own server either (the desktop child on a loopback port is: tests/test_share_modes.py)"


# --- no port number is written anywhere else -----------------------------------------------------------

def test_no_hard_coded_port_remains():
    numbers = {str(ports.WEB), str(ports.SHARE), str(ports.DESKTOP_FIRST), "8893"}
    pattern = re.compile(r"(?<![\d.])(" + "|".join(numbers) + r")(?!\d)")
    files = [*ROOT.joinpath("askdb").rglob("*.py"), *ROOT.joinpath("askdb", "static").rglob("*.js"),
             *ROOT.joinpath("askdb", "static").rglob("*.html"), *ROOT.joinpath("exe").glob("*.py"),
             *ROOT.joinpath("exe").glob("*.spec")]
    strays = [f"{path.relative_to(ROOT)}:{n}" for path in files if path.name != "ports.py"
              for n, line in enumerate(path.read_text("utf-8", "replace").splitlines(), 1) if pattern.search(line)]
    assert strays == []
    assert share.PORT == ports.SHARE
