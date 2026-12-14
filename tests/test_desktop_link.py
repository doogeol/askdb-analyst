"""The control channel and the desktop app's local connection (docs/design-desktop-app.md §2)."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from askdb import control, link, osdep

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def env(tmp_path, short, monkeypatch):
    """A child askdb of this source tree that touches nothing of the person's."""
    home = tmp_path / "home"
    home.mkdir()
    (short / "ws").mkdir()  # a named folder that is not there is "missing": the setup screen, no lock
    return {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(ROOT),
            "ASKDB_DATA_DIR": str(short / "ws")}


COMMAND = [sys.executable, "-m", "askdb"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, cookie=None, headers=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    request = urllib.request.Request(url, headers={**(headers or {}), **({"Cookie": cookie} if cookie else {})})
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


@pytest.fixture
def local(env):
    one = link.LocalLink(command=COMMAND, env=env)
    yield one
    one.close()


def test_a_ticket_signs_in_once_and_the_token_is_never_said(local):
    hello = local.connect()
    assert hello["protocol"] == control.PROTOCOL and hello["started"] is True and hello["port"] == local.port
    assert re.fullmatch(r"[0-9a-f]{16}", hello["instance"])
    address = local.ticket_url()
    status, headers, _ = fetch(address)
    assert status == 303 and headers["location"] == "/"
    cookie = headers["set-cookie"].split(";")[0]
    token = cookie.split("=", 1)[1]
    assert cookie.startswith(f"askdb_{local.port}=") and fetch(address)[0] == 403
    status, _, body = fetch(local.base + "/api/status", cookie)
    assert status == 200 and "remote" not in json.loads(body)
    seen = local.helper.stderr_text()
    assert token not in seen and "token=" not in seen and "ticket=" not in seen


def test_front_status_and_an_unknown_request(local):
    local.connect()
    assert local.request({"op": "front", "port": 40000}) == {"front": 40000}
    assert local.status() == {"busy": None, "text": [], "clients": 1}
    for bad in ({"op": "front", "port": "1"}, {"op": "nothing"}):
        with pytest.raises(link.LinkError) as found:
            local.request(bad)
        assert found.value.code == "protocol"


def test_stop_ends_the_server(local):
    local.connect()
    proc = local.helper.proc
    assert local.stop() == {"stopped": True}
    assert proc.wait(20) == 0


def test_the_server_ends_when_its_caller_is_gone(env):
    proc = subprocess.Popen([*COMMAND, "web", "--control-stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env)
    try:
        hello = json.loads(proc.stdout.readline())
        proc.stdin.close()
        assert proc.wait(30) == 0
        assert proc.stdout.read() == b""  # the protocol is all that stdout ever carried
        assert b"token=" not in proc.stderr.read() and hello["hello"] == 1
    finally:
        proc.kill()
        proc.wait(10)
        proc.stdout.close()
        proc.stderr.close()


def test_a_data_folder_in_use_is_said_in_the_apps_words(local, env):
    local.connect()
    second = link.LocalLink(command=COMMAND, env=env)
    with pytest.raises(link.LinkError) as found:
        second.connect()
    assert found.value.code == "held" and str(local.port) in found.value.message


def test_a_server_that_dies_is_noticed(env):
    lost = []
    one = link.LocalLink(command=COMMAND, env=env, on_lost=lost.append)
    one.connect()
    one.helper.proc.kill()
    for _ in range(100):
        if lost:
            break
        time.sleep(0.05)
    assert lost == [one]
    with pytest.raises(link.LinkError):
        one.status()
    one.close()


def test_a_program_that_is_not_askdb(env):
    one = link.LocalLink(command=[sys.executable, "-c", "import sys; sys.exit('nothing here')"], env=env)
    with pytest.raises(link.LinkError) as found:
        one.connect(timeout=30)
    assert found.value.code == "start" and "nothing here" in found.value.message


@pytest.mark.parametrize("hello, code, words", [
    ({"error": "held", "message": "쓰는 중"}, "held", "쓰는 중"),
    ({"hello": 1, "protocol": control.PROTOCOL + 1, "instance": "a", "version": "9"}, "protocol", "이 PC의 앱"),
    ({"hello": 1, "protocol": control.PROTOCOL - 1, "instance": "a", "version": "0"}, "protocol", "서버를 올려"),
    ({"something": 1}, "protocol", "너무 오래")])
def test_a_hello_that_is_not_accepted(hello, code, words):
    with pytest.raises(link.LinkError) as found:
        link.LocalLink().check_hello(hello)
    assert found.value.code == code and words in found.value.message


def test_the_windowed_executable_starts_the_console_one(monkeypatch):
    monkeypatch.setattr(osdep, "frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(Path("/opt/askdb/askdb-app")))
    assert Path(osdep.server_command()[0]).name in ("askdb", "askdb.exe")
    monkeypatch.setattr(sys, "executable", str(Path("/opt/askdb/askdb")))
    assert osdep.server_command() == [str(Path("/opt/askdb/askdb"))]


def test_the_webview2_runtime_is_asked_of_the_registry(monkeypatch):
    values = {}
    monkeypatch.setattr(osdep, "registry_values", lambda hive, key, name: values.get(hive, []))
    assert osdep.webview2_version() is None
    values["HKEY_LOCAL_MACHINE"] = ["0.0.0.0"]
    assert osdep.webview2_version() is None
    values["HKEY_CURRENT_USER"] = ["131.0.2903.70"]
    assert osdep.webview2_version() == "131.0.2903.70"
