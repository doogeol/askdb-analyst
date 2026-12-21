"""Starting the browser and saying why it could not be driven (askdb/webrender.py): Windows-shaped fakes.

A small /bin/sh script stands in for Edge (it logs its arguments and then exits, hangs, or writes the
DevToolsActivePort file of a Windows start) and a thread plays the browser's loopback DevTools port. Nothing
here needs a real browser except the last tests, which are skipped on a PC that has none to drive.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from askdb import osdep, webrender

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for the browser")

PLAIN = "[1:1:1216/101010.1:FATAL:zygote_host_impl_linux.cc(128)] No usable sandbox!"


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch):
    """Failed starts are remembered (`_RECENT`) and the start wait is read from a file: neither may leak."""
    monkeypatch.setattr(webrender, "_RECENT", {})
    monkeypatch.setattr(webrender, "_GOOD", {})
    monkeypatch.setattr(webrender, "_settings", lambda: {})
    monkeypatch.setattr(webrender, "POLICY_READER", None)


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setattr(webrender, "_SWEPT", [True])
    monkeypatch.setattr(webrender, "installed", lambda: [])
    monkeypatch.setenv("ASKDB_RENDER_TRANSPORT", "port")
    return folder


@pytest.fixture
def wait(monkeypatch):
    """The start wait of the test; `wait.value = 4` changes it."""
    state = type("Wait", (), {"value": 3.0})()
    monkeypatch.setattr(webrender, "start_seconds", lambda: float(state.value))
    return state


@pytest.fixture
def target(monkeypatch):
    """render() needs no DNS: the page is a fixed host that is never contacted."""
    monkeypatch.setattr(webrender, "plan", lambda url, network, extra=(), cdns=webrender.CDNS:
                        webrender.Plan(("http", "site.test", 9)))
    return "http://site.test:9/docs/"


def the_plan():
    return webrender.Plan(("http", "site.test", 9))


class Fake:
    """A script standing in for the browser: every start appends its arguments to `log`."""

    def __init__(self, tmp_path, body, version="159.0.1", name="Microsoft Edge"):
        folder = tmp_path / "bin"
        folder.mkdir(exist_ok=True)
        self.log = tmp_path / "starts.log"
        self.script = folder / "msedge"
        self.script.write_text('#!/bin/sh\nfor a in "$@"; do case $a in --user-data-dir=*) dir=${a#*=};; esac; done\n'
                               f'echo "$*" >> "{self.log}"\nn=$(wc -l < "{self.log}")\n{body}\n', encoding="utf-8")
        self.script.chmod(0o755)
        self.browser = webrender.Browser(str(self.script), name, version)

    @property
    def starts(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def running(self) -> list[str]:
        for _ in range(30):
            out = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, encoding="utf-8").stdout
            found = [line for line in out.splitlines() if str(self.script) in line]
            if not found:
                return []
            time.sleep(0.1)
        return found


def exits(code=7, line=PLAIN) -> str:
    return f"echo '{line}' >&2\nexit {code}"


def listens(port: int, after: float = 0.3, late: float | None = None) -> str:
    """Writes the DevToolsActivePort file of a Windows start `after` seconds in (`late` on the first start) and stays."""
    delay = after if late is None else f"$([ $n -le 1 ] && echo {late} || echo {after})"
    return (f'sleep {delay}\nprintf "%s\\n/devtools/browser/x\\n" {port} > "$dir/DevToolsActivePort"\nsleep 60')


def leftovers(folder: Path) -> list[str]:
    return [p.name for p in folder.glob(webrender.PREFIX + "*")]


class DevTools:
    """The browser's loopback port: answers the handshake (101, or a 403 as Chromium refuses an Origin) and
    replies to every protocol request with an empty result. Records the head of each connection."""

    def __init__(self, mode="ok"):
        self.mode, self.heads = mode, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def close(self):
        self.sock.close()

    def accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            text = head.decode("latin-1")
            self.heads.append(text)
            if self.mode == "403" or (self.mode == "origin" and "\r\nOrigin: http://127.0.0.1\r\n" not in text):
                body = (b"Rejected an incoming WebSocket connection from the http://127.0.0.1 origin. "
                        b"Use --remote-allow-origins=http://127.0.0.1 to allow connections from this origin.")
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/html\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\n\r\n" + body)
                return
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: x\r\n\r\n")
            while True:
                first, second = self.exact(conn, 2)
                size = second & 0x7F
                if size == 126:
                    size = int.from_bytes(self.exact(conn, 2), "big")
                mask = self.exact(conn, 4)
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self.exact(conn, size)))
                if first & 0x0F == 8:
                    return
                number = json.loads(payload).get("id")
                reply = json.dumps({"id": number, "result": {"product": "Fake/1", "userAgent": "Fake"}}).encode()
                conn.sendall(bytes([0x81, len(reply)]) + reply)
        except (OSError, ValueError):
            pass
        finally:
            conn.close()

    @staticmethod
    def exact(conn, n):
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise OSError("closed")
            data += chunk
        return data


@pytest.fixture
def devtools():
    made = []

    def make(mode="ok"):
        made.append(DevTools(mode))
        return made[-1]

    yield make
    for one in made:
        one.close()


# --- a. the browser exits at once ------------------------------------------------------------------

@pytest.mark.parametrize("version, headless", [("131.0.1", True), ("159.0.1", False)])
def test_a_browser_that_exits_at_once_is_tried_in_every_variant(tmp_path, scratch, wait, target, version, headless):
    fake = Fake(tmp_path, exits(), version)
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render(target, "private", browser=fake.browser)
    said = str(caught.value)
    assert said.startswith(f"Microsoft Edge {version.split('.')[0]} 브라우저를 화면 없이 열어 제어하지 못해")
    assert "종료 코드 7" in said and "No usable sandbox!" in said and "FATAL" not in said
    titles = ["기본 설정", "새 프로필로 다시", "--disable-gpu 없이"] + (["예전 headless 방식"] if headless else [])
    assert [said.index(t) for t in titles] == sorted(said.index(t) for t in titles)
    assert ("예전 headless 방식" in said) is headless and "Origin 허용" not in said
    starts = fake.starts
    assert len(starts) == len(titles) and not any("--dump-dom" in line for line in starts)
    assert sum("--disable-gpu" not in line for line in starts) == 1  # only the gpu variant drops it
    assert any("--headless=old" in line for line in starts) is headless
    assert all("--remote-debugging-port=0" in line for line in starts)
    assert leftovers(scratch) == [] and fake.running() == []


# --- b. it runs but never writes the port file --------------------------------------------------------

def test_a_browser_that_never_writes_the_port_file(tmp_path, scratch, wait, target):
    wait.value = 2
    fake = Fake(tmp_path, "sleep 60")
    began = time.monotonic()
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render(target, "private", browser=fake.browser)
    took = time.monotonic() - began
    said = str(caught.value)
    assert "DevToolsActivePort" in said and "기다리는 시간" in said
    assert "기본 설정" in said and "새 프로필로 다시" in said and "--disable-gpu 없이" not in said
    assert len(fake.starts) == 2
    assert 3.5 <= took < 7.5, took  # about twice the wait, not more
    assert leftovers(scratch) == [] and fake.running() == []


# --- c. the port appears late --------------------------------------------------------------------------

def test_the_port_file_within_the_wait(tmp_path, scratch, wait, devtools):
    server = devtools()
    fake = Fake(tmp_path, listens(server.port, after=1))
    attempt, run, channel, session = webrender._try(fake.browser, the_plan(), "port", "base",
                                                    time.monotonic() + 10, 3.0)
    try:
        assert attempt.kind == "ok" and session is not None
        assert 0.8 <= attempt.port_after < 2.5
    finally:
        channel.close()
        run.close()
    assert leftovers(scratch) == [] and fake.running() == []


def test_the_port_file_after_the_wait_then_a_fresh_start_is_in_time(tmp_path, scratch, wait, devtools):
    server = devtools()
    fake = Fake(tmp_path, listens(server.port, after=1, late=5))
    attempts = []
    started = webrender._start(fake.browser, the_plan(), "port", time.monotonic() + 12, attempts)
    assert started is not None
    run, channel, session = started
    try:
        assert [a.kind for a in attempts] == ["no port", "ok"]
        assert [a.variant for a in attempts] == ["base", "fresh"]
        assert attempts[0].port_after is None and 0.8 <= attempts[1].port_after < 2.5
        assert webrender._GOOD[fake.browser.path] == "fresh"
    finally:
        channel.close()
        run.close()
    assert len(fake.starts) == 2 and leftovers(scratch) == []


# --- d. the handshake is refused ------------------------------------------------------------------------

def test_a_refused_handshake_tries_the_origin_variant(tmp_path, scratch, wait, devtools):
    server = devtools("origin")
    fake = Fake(tmp_path, listens(server.port, after=0.3))
    attempts = []
    started = webrender._start(fake.browser, the_plan(), "port", time.monotonic() + 12, attempts)
    assert started is not None
    run, channel, session = started
    try:
        assert [(a.variant, a.kind) for a in attempts] == [("base", "handshake"), ("origin", "ok")]
        assert "403" in attempts[0].handshake and "Rejected an incoming WebSocket connection" in attempts[0].handshake
        starts = fake.starts
        assert "--remote-allow-origins" not in starts[0]
        assert "--remote-allow-origins=http://127.0.0.1" in starts[1].split()
        assert "\r\nOrigin:" not in server.heads[0] and "\r\nOrigin: http://127.0.0.1\r\n" in server.heads[1]
    finally:
        channel.close()
        run.close()


def test_a_handshake_other_than_403_tries_nothing_more(tmp_path, scratch, wait, devtools):
    server = devtools("403")
    fake = Fake(tmp_path, listens(server.port, after=0.2))
    attempts = []
    assert webrender._start(fake.browser, the_plan(), "port", time.monotonic() + 12, attempts) is None
    assert [(a.variant, a.kind) for a in attempts] == [("base", "handshake"), ("origin", "handshake")]  # 403 both times
    assert leftovers(scratch) == []


# --- e. policies ---------------------------------------------------------------------------------------

def reader(values):
    return lambda hive, key, name: values.get(name) if hive == "HKEY_LOCAL_MACHINE" else None


def test_a_policy_that_forbids_remote_debugging_is_named_and_nothing_else_is_tried(tmp_path, scratch, wait, target, monkeypatch):
    monkeypatch.setattr(webrender, "POLICY_READER", reader({"RemoteDebuggingAllowed": 0}))
    fake = Fake(tmp_path, exits())
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render(target, "private", browser=fake.browser)
    said = str(caught.value)
    assert "이 PC의 정책(RemoteDebuggingAllowed)이 막고 있습니다: IT 담당자에게" in said and "우회하지 않습니다" in said
    assert len(fake.starts) == 1 and "새 프로필로 다시" not in said and "--disable-gpu 없이" not in said


def test_headless_policy_is_a_hard_block_too(tmp_path, scratch, wait, target, monkeypatch):
    monkeypatch.setattr(webrender, "POLICY_READER", reader({"HeadlessMode": 2}))
    fake = Fake(tmp_path, exits())
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render(target, "private", browser=fake.browser)
    assert "이 PC의 정책(HeadlessMode)이 막고 있습니다" in str(caught.value) and len(fake.starts) == 1


def test_developer_tools_policy_is_the_likely_cause_without_a_port(tmp_path, scratch, wait, target, monkeypatch):
    wait.value = 2
    monkeypatch.setattr(webrender, "POLICY_READER", reader({"DeveloperToolsAvailability": 2}))
    fake = Fake(tmp_path, "sleep 60")
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render(target, "private", browser=fake.browser)
    said = str(caught.value)
    assert "이 PC의 정책(DeveloperToolsAvailability)이 막고 있을 가능성이 큽니다" in said
    assert len(fake.starts) == 2  # a possible policy is no proof: the second start still happens


def test_policy_values_that_may_name_a_company_are_only_marked_as_set(tmp_path, scratch, wait, target, monkeypatch):
    values = {"UserDataDir": r"D:\corp-secret\profiles", "URLBlocklist": "set", "ProxyServer": "proxy.corp.example:8080",
              "BrowserSignin": 0}
    monkeypatch.setattr(webrender, "POLICY_READER", reader(values))
    fake = Fake(tmp_path, exits())
    found = webrender.policies(fake.browser)
    assert found["UserDataDir"] == "설정됨" and found["ProxyServer"] == "설정됨" and found["URLBlocklist"] == "설정됨"
    assert found["BrowserSignin"] == "0"
    with pytest.raises(webrender.RenderError) as caught:
        webrender.render(target, "private", browser=fake.browser)
    said = str(caught.value)
    assert "UserDataDir" in said and "corp" not in said and "D:" not in said


# --- f. paths ------------------------------------------------------------------------------------------

def test_path_trouble():
    assert webrender.path_trouble("C:/Users/kim/AppData/Local/Temp/askdb-render-x") == ""
    assert "영문이 아닌" in webrender.path_trouble("C:\\Users\\김철수\\AppData\\Local\\Temp")
    assert "8.3" in webrender.path_trouble("C:\\Users\\KIMCHE~1\\AppData\\Local\\Temp")
    assert "김" in webrender.path_trouble("C:/" + "a" * 90) and "90" not in webrender.path_trouble("C:/" + "a" * 90).replace("93", "")
    assert webrender.path_trouble("/tmp/x") == ""


def test_short_root_on_windows(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", "/c/Users/kim/AppData/Local")
    monkeypatch.setenv("ProgramData", "/c/ProgramData")
    assert webrender._short_root() == Path("/c/Users/kim/AppData/Local/askdb/tmp")
    monkeypatch.setenv("LOCALAPPDATA", "/c/Users/김철수/AppData/Local")
    assert webrender._short_root() == Path("/c/ProgramData/askdb/tmp")
    monkeypatch.setenv("ProgramData", "/c/프로그램데이터")
    assert webrender._short_root() is None
    monkeypatch.delenv("ProgramData")
    assert webrender._short_root() is None


def test_no_short_root_off_windows(monkeypatch):
    monkeypatch.setattr(osdep, "WINDOWS", False)
    monkeypatch.setenv("LOCALAPPDATA", "/c/Users/kim/AppData/Local")
    assert webrender._short_root() is None


# --- g. which variants follow which failure --------------------------------------------------------------

@pytest.mark.parametrize("kind, major, handshake, hard, expected", [
    ("exited", 131, "", (), ["fresh", "gpu", "headless"]),
    ("exited", 132, "", (), ["fresh", "gpu"]),
    ("exited", 159, "", (), ["fresh", "gpu"]),
    ("exited", 0, "", (), ["fresh", "gpu"]),  # version unknown: no old headless
    ("handshake", 159, "HTTP/1.1 403 Forbidden (x)", (), ["origin"]),
    ("handshake", 159, "HTTP/1.1 500 Oops", (), []),
    ("handshake", 159, "답 없이 끊김", (), []),
    ("no port", 159, "", (), ["fresh"]),
    ("timeout", 159, "", (), ["fresh"]),
    ("closed", 159, "", (), ["fresh"]),
    ("protocol", 159, "", (), ["fresh"]),
    ("start", 159, "", (), []),
    ("refused", 159, "", (), []),
    ("exited", 131, "", ("RemoteDebuggingAllowed",), []),
    ("no port", 159, "", ("HeadlessMode",), []),
])
def test_follow_table(kind, major, handshake, hard, expected):
    browser = webrender.Browser("x", "Microsoft Edge", f"{major}.0.1" if major else "")
    attempt = webrender.Attempt("base", kind=kind, handshake=handshake)
    assert webrender._follow(attempt, browser, hard) == expected


# --- h. nothing that names the person or the company leaves in a report ----------------------------------

def test_scrub(monkeypatch):
    monkeypatch.setenv("USERNAME", "김철수")
    cases = {
        r"C:\Users\김철수\AppData\Local\Temp\askdb-render-1\x": "김철수",
        r"user 김철수 failed": "김철수",
        r"\\fileserver\share\docs": "fileserver",
        "https://intranet.example.com/a?b=1": "intranet",
        "host intranet.corp.example refused": "corp",
        "from 10.1.2.3 to 192.168.0.9": "10.1.2.3",
        "mail kim@example.com": "kim@",
        str(Path.home() / "Documents" / "x.txt"): str(Path.home()),
        tempfile.gettempdir() + "/askdb-render-9": tempfile.gettempdir(),
    }
    for text, leaked in cases.items():
        assert leaked not in webrender.scrub(text), text
    kept = "devtools_http_handler.cc(123) 127.0.0.1 Microsoft Edge 159 ws://127.0.0.1:9222 is not kept but 127.0.0.1 is"
    out = webrender.scrub(kept)
    assert "devtools_http_handler.cc(123)" in out and "127.0.0.1 Microsoft Edge 159" in out
    assert webrender.scrub("10.1.2.3 127.0.0.1") == "<IP> 127.0.0.1"


def test_a_report_names_neither_person_nor_company(monkeypatch):
    monkeypatch.setenv("HOME", "/Users/gimcheolsu")
    monkeypatch.setenv("USER", "gimcheolsu")
    monkeypatch.setenv("LOGNAME", "gimcheolsu")
    steps = [webrender._step("temp", "임시 폴더", False, "/Users/gimcheolsu/AppData/Temp 경로, 서버 corp.example.com 와 10.9.8.7"),
             webrender._step("start-base", "시작", False, r"\\fileserver\x\y gimcheolsu@corp.example.com https://wiki.corp.example/a")]
    result = {"at": "2026-12-17T09:00:00", "ok": False, "steps": steps, "advice": webrender.scrub("home /Users/gimcheolsu/x")}
    text = webrender.report(result, 30.0, "port")
    for leaked in ("gimcheolsu", "corp.example", "10.9.8.7", "fileserver", "wiki"):
        assert leaked not in text, leaked
    assert "askdb 브라우저 진단" in text and "시작 대기 30초" in text and "포트(127.0.0.1)" in text


# --- i. a start that failed is not repeated for every page of a crawl -----------------------------------------

def test_a_failed_start_is_not_tried_again_for_the_next_pages(tmp_path, scratch, wait, target):
    fake = Fake(tmp_path, exits(3))
    with pytest.raises(webrender.RenderError) as first:
        webrender.render(target, "private", browser=fake.browser)
    count = len(fake.starts)
    assert count >= 3 and "다시 시작하지 않습니다" not in str(first.value)
    began = time.monotonic()
    with pytest.raises(webrender.RenderError) as second:
        webrender.render(target, "private", browser=fake.browser)
    assert time.monotonic() - began < 0.5 and len(fake.starts) == count
    assert "다시 시작하지 않습니다" in str(second.value) and "종료 코드 3" in str(second.value)
    wait.value = 4  # another start wait is another setting: it is tried
    with pytest.raises(webrender.RenderError):
        webrender.render(target, "private", browser=fake.browser)
    assert len(fake.starts) > count
    assert webrender.last_check()["last_failure"]["message"]


# --- j. the diagnosis ---------------------------------------------------------------------------------------

def test_diagnose_finds_the_other_browser_when_edge_fails(tmp_path, scratch, wait, monkeypatch, drivable_browser):
    wait.value = 8
    edge = Fake(tmp_path, exits()).browser
    chrome = webrender.Browser(drivable_browser.path, "Google Chrome", drivable_browser.version)
    monkeypatch.setattr(webrender, "find", lambda fresh=False: edge)
    monkeypatch.setattr(webrender, "installed", lambda: [edge, chrome])
    webrender._store({"last_failure": {"at": "2026-12-17T08:00:00", "message": "브라우저로 읽지 못함: 전에"}})
    result = webrender.diagnose()
    steps = {step["key"]: step for step in result["steps"]}
    assert result["ok"] is False and steps["start-base"]["ok"] is False and "종료 코드 7" in steps["start-base"]["detail"]
    assert steps["data"]["ok"] is None and steps["local"]["ok"] is None
    assert steps["other-chrome"]["ok"] is True
    assert result["alternatives"] == [{"choice": "chrome", "label": chrome.label, "ok": True}]
    assert chrome.label in result["advice"] and "읽을 수 있습니다" in result["advice"]
    assert "No usable sandbox!" in result["report"] and str(tmp_path) not in result["report"]
    stored = webrender.last_check()
    assert stored["ok"] is False and stored["steps"] == result["steps"]
    assert stored["last_failure"]["message"] == "브라우저로 읽지 못함: 전에" == result["last_failure"]["message"]
    assert leftovers(scratch) == []


def test_only_one_diagnosis_runs_at_a_time(scratch):
    assert webrender._CHECKING.acquire(blocking=False)
    try:
        with pytest.raises(webrender.Busy):
            webrender.diagnose()
    finally:
        webrender._CHECKING.release()
    assert issubclass(webrender.Busy, webrender.RenderError)


def test_diagnose_without_a_browser_says_so(scratch, monkeypatch):
    monkeypatch.setattr(webrender, "find", lambda fresh=False: None)
    result = webrender.diagnose()
    assert result["ok"] is False and result["browser"] is None and result["advice"] == webrender.NO_BROWSER


# --- k. the real browser of this PC ---------------------------------------------------------------------------

@pytest.mark.parametrize("transport", ["port", "pipe"])
def test_the_diagnosis_passes_with_the_browser_of_this_pc(scratch, monkeypatch, drivable_browser, transport):
    monkeypatch.setattr(webrender, "installed", lambda: [drivable_browser])
    monkeypatch.setenv("ASKDB_RENDER_TRANSPORT", transport)
    result = webrender.diagnose()
    steps = {step["key"]: step for step in result["steps"]}
    assert result["ok"] is True, result["report"]
    assert steps["start-base"]["ok"] is True and steps["data"]["ok"] and steps["local"]["ok"]
    assert ("port" in steps) is (transport == "port")
    assert webrender.last_check()["ok"] is True and leftovers(scratch) == []
