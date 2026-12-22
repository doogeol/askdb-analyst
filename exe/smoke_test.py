"""Use the built executable the way a user does, from a folder with spaces and Korean.

    python exe/smoke_test.py --zip "dist/askdb-*.zip" --work <folder>
    python exe/smoke_test.py --source --work <folder>     # check this script itself

The Python that runs this needs askdb's dependencies: it plays OpenCode (tests/fakes) and
writes an .xlsx. No request leaves the machine.
"""
import argparse
import base64
import contextlib
import glob
import hashlib
import http.cookiejar
import io
import json
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "fakes" / "fake_opencode.py"
SHOP = ROOT / "examples" / "shop"
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "askdb" / "__init__.py").read_text(encoding="utf-8")).group(1)
WINDOWS = os.name == "nt"
# No proxy between this script and the server on this machine.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                     urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
ADDRESS = r"http://127\.0\.0\.1:\d+/\?token=[\w-]+"


def step(name):
    print(f"--- {name}", flush=True)


SERVERS = []  # the running servers: what they printed is shown when a check fails


def check(condition, detail=""):
    if not condition:
        tails = []
        for server in SERVERS:
            with contextlib.suppress(Exception):
                while True:
                    line = server.lines.get_nowait()
                    if line is None:
                        break
                    server.seen.append(line)
            tails.append("--- server output (last 80 lines)\n" + "\n".join(server.seen[-80:]))
        raise SystemExit(f"SMOKE TEST FAILED\n{detail}\n" + "\n".join(tails))


class Askdb:
    def __init__(self, command, env, cwd):
        self.command, self.env, self.cwd = command, env, cwd

    def run(self, *args, env=None):
        done = subprocess.run([*self.command, *args], cwd=self.cwd, env=env or self.env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=300)
        out, err = (data.decode("utf-8", "replace") for data in (done.stdout, done.stderr))
        check(done.returncode == 0, f"askdb {' '.join(args)}: exit {done.returncode}\n{out}\n{err}")
        return out + err


class Server:
    """A long-running askdb whose output lines can be waited for."""

    def __init__(self, askdb, *args, env=None):
        self.proc = subprocess.Popen([*askdb.command, *args], cwd=askdb.cwd, env=env or askdb.env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.lines, self.seen = queue.Queue(), []
        SERVERS.append(self)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            self.lines.put(raw.decode("utf-8", "replace").rstrip())
        self.lines.put(None)

    def wait_for(self, pattern, timeout=120):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                line = self.lines.get(timeout=1)
            except queue.Empty:
                continue
            if line is None:
                break
            self.seen.append(line)
            found = re.search(pattern, line)
            if found:
                return found.group()
        check(False, f"no line matching {pattern}\n" + "\n".join(self.seen))

    def send(self, text):
        self.proc.stdin.write(text.encode())
        self.proc.stdin.flush()

    def close(self):
        self.proc.kill()
        self.proc.wait(30)


def fetch(url, data=None, method=None, headers=None):
    """GET, or POST of `data`: JSON, or bytes as they are (an upload)."""
    origin = re.match(r"http://[^/]+", url).group()
    sent = {} if data is None else {"Origin": origin, "Content-Type": "application/json"}
    if isinstance(data, bytes):
        sent["Content-Type"] = "application/octet-stream"
    elif data is not None:
        data = json.dumps(data).encode()
    request = urllib.request.Request(url, data, {**sent, **(headers or {})}, method=method)
    try:
        with OPENER.open(request, timeout=60) as reply:
            return reply.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        check(False, f"{request.get_method()} {url}: {exc.code} {exc.read().decode('utf-8', 'replace')}")


def call(url, data=None, method=None, headers=None):
    return json.loads(fetch(url, data, method, headers))


def wait_until(read, done, timeout=300):
    end = time.monotonic() + timeout
    while True:
        found = read()
        if done(found):
            return found
        check(time.monotonic() < end, f"timed out: {found}")
        time.sleep(0.5)


def sync(api, data):
    fetch(api + "/sync", data)  # a second askdb, started by the server
    state = wait_until(lambda: call(api)["sync"], lambda s: not s["running"])
    check(state["result"] and not state["error"], state)
    return state["result"]


def open_page(url):
    """Fetch the page behind the printed address and the files it refers to."""
    base = url.split("/?")[0]
    page = fetch(url)
    assets = re.findall(r"""(?:src|href)=["']/?(static/[^"']+)""", page)
    check(assets, f"not the app page:\n{page}")
    for asset in assets:
        check(fetch(f"{base}/{asset}"), f"empty {asset}")
    return base


def mcp_round_trip(askdb, project):
    """initialize + run_sql over stdio, as any MCP client sends them."""
    server = subprocess.Popen([*askdb.command, "mcp", str(project)], cwd=askdb.cwd, env=askdb.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    timer = threading.Timer(120, server.kill)
    timer.start()

    def send(**message):
        server.stdin.write((json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n").encode())
        server.stdin.flush()

    def reply(number):
        while line := server.stdout.readline():
            message = json.loads(line)
            if message.get("id") == number:
                check("result" in message, message)
                return message["result"]
        check(False, "the MCP server ended without answering")

    try:
        send(id=1, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": {},
                                                "clientInfo": {"name": "smoke", "version": "1"}})
        reply(1)
        send(method="notifications/initialized")
        sql = "SELECT count(*) AS n, '한글' AS t FROM model.shop__orders"
        send(id=2, method="tools/call", params={"name": "run_sql", "arguments": {"sql": sql}})
        result = reply(2)
        check(not result.get("isError") and "한글" in result["content"][0]["text"], result)
        server.stdin.close()
        server.wait(60)
    finally:
        timer.cancel()
        server.kill()


def fake_opencode(folder):
    path = folder / ("opencode.cmd" if WINDOWS else "opencode")
    if WINDOWS:
        path.write_text(f'@echo off\nchcp 65001 >nul\n"{sys.executable}" "{FAKE}" %*\n', encoding="utf-8")
    else:
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n', encoding="utf-8")
        path.chmod(0o755)
    return path


def sample_data(folder):
    """The shop files, plus an Excel file and a git history."""
    shutil.copytree(SHOP / "data", folder)
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["code", "label"])
    book.active.append([1, "하나"])
    book.save(folder / "codes.xlsx")
    git = ["git", "-c", "user.name=smoke", "-c", "user.email=smoke@example.test", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "첫 커밋"]):
        subprocess.run([*git, *args], cwd=folder, check=True)


def unpack(archive, folder):
    folder.mkdir(parents=True)
    if WINDOWS:
        with zipfile.ZipFile(archive) as file:
            file.extractall(folder)
    elif shutil.which("unzip"):
        subprocess.run(["unzip", "-q", str(archive), "-d", str(folder)], check=True)
    else:  # a bare build image: restore modes and links ourselves
        with zipfile.ZipFile(archive) as file:
            for info in file.infolist():
                target, mode = folder / info.filename, info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.symlink_to(file.read(info).decode("utf-8"))
                else:
                    file.extract(info, folder)
                    if mode and not info.is_dir():
                        target.chmod(mode & 0o777)
    return folder / "askdb" / ("askdb.exe" if WINDOWS else "askdb")


def fetch_bytes(url):
    with OPENER.open(url, timeout=60) as reply:
        return reply.read(), reply.headers


def fetch_raw(url, headers=None):
    """(status, headers, body) of a GET, whatever the status."""
    try:
        with OPENER.open(urllib.request.Request(url, headers=headers or {}), timeout=60) as reply:
            return reply.status, reply.headers, reply.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def ask_and_wait(api, question, **more):
    """One question in a new chat; the chat's entry once it has answered."""
    chats = api + "/chats"
    cid = call(chats, {"type": "chat", "parent": None})["node"]["id"]
    fetch(f"{chats}/{cid}/ask", {"question": question, **more})
    found = wait_until(lambda: call(f"{chats}/{cid}"), lambda f: f["running"] is None)
    check(len(found["entries"]) == 1 and found["entries"][0]["error"] is None, found)
    return found["entries"][0]


def refused(url, data, method=None):
    """(status, JSON body) of a request, whatever the status."""
    origin = re.match(r"http://[^/]+", url).group()
    request = urllib.request.Request(url, json.dumps(data).encode(), method=method,
                                     headers={"Origin": origin, "Content-Type": "application/json"})
    try:
        with OPENER.open(request, timeout=60) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def model_picker(base, api, log):
    """The model and effort picker: the catalog the stand-in answers, a choice per conversation, a refused
    level, a question that carries both, and a stop of everything."""
    listed = call(base + "/api/models?refresh=1")
    ids = [m["id"] for m in listed["models"]]
    check(listed["supported"] and ids == ["corp/llm-a", "corp/llm-b"], listed)  # no opencode/..., no disabled one
    check(listed["variants_known"] and {m["id"]: m["variants"] for m in listed["models"]}
          == {"corp/llm-a": ["low", "medium", "high"], "corp/llm-b": ["low"]}, listed)
    check("sk-catalog-secret" not in json.dumps(listed), "a key from the catalog reached the browser")

    chats = api + "/chats"
    cid = call(chats, {"type": "chat", "parent": None})["node"]["id"]
    call(f"{chats}/{cid}", {"model": "corp/llm-a", "effort": "high"}, "PATCH")
    node = call(f"{chats}/{cid}")["node"]
    check(node["model"] == "corp/llm-a" and node["effort"] == "high", node)
    for bad in ({"effort": "extreme"}, {"model": "corp/llm-b", "effort": "high"}, {"model": "nowhere/none"}):
        code, reply = refused(f"{chats}/{cid}", bad, "PATCH")
        check(code == 400 and reply["code"] == "bad_choice", (bad, code, reply))
    check(call(f"{chats}/{cid}")["node"]["effort"] == "high", "a refused choice changed the conversation")

    step("a model without a connection test answers at once (0.8.4); its own test then marks it checked")
    check(not any(m["id"] == "corp/llm-a" and m["proven"] for m in call(base + "/api/models")["models"]), "proven early")
    fetch(f"{chats}/{cid}/ask", {"question": "주문 금액"})
    found = wait_until(lambda: call(f"{chats}/{cid}"), lambda f: f["running"] is None)
    entry = found["entries"][0]
    check(entry["error"] is None and entry["effort"] == "high" and "llm-a" in str(entry["model"]), entry)
    runs = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()
            if '"argv": ["run"' in line]
    check(any("corp/llm-a#high" in argv for argv in runs), runs)
    fetch(base + "/api/settings/test", {"model": "corp/llm-a"})
    done = wait_until(lambda: call(base + "/api/settings/test"), lambda s: not s["running"])
    check(done["result"] and not done["error"], done)
    check(any(m["id"] == "corp/llm-a" and m["proven"] for m in call(base + "/api/models")["models"]), "not proven")

    step("a conversation without a choice runs as before: no #variant")
    plain = ask_and_wait(api, "주문 금액")
    check(plain.get("effort") in (None, ""), plain)
    last = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()
            if '"argv": ["run"' in line][-1]
    check(not any("#" in part for part in last[:last.index("--model") + 2]) if "--model" in last else True, last)

    step("stop everything")
    check(call(chats + "/cancel-all", {})["cancelled"] == 0, "nothing runs, nothing to stop")


class FakeLlm:
    """A loopback OpenAI-compatible server for the direct connection: /models and a one-token completion.
    It remembers whether every request carried the key as a Bearer token (never the key itself)."""
    KEY = "sk-smoke-FAKE-0123456789wxyz"

    def __init__(self):
        import http.server
        outer = self
        self.bearer = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.bearer.append(self.headers.get("Authorization") == "Bearer " + outer.KEY)
                self.reply({"object": "list", "data": [{"id": "smoke-a", "object": "model"},
                                                       {"id": "smoke-b", "object": "model"}]})

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.bearer.append(self.headers.get("Authorization") == "Bearer " + outer.KEY)
                self.reply({"choices": [{"message": {"role": "assistant", "content": "pong"}}]})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def direct_connection(base, api, project, work):
    """The direct connection (an address and an API key) against a local OpenAI-compatible stand-in, played
    through the stand-in OpenCode: no consent, no test; listing; D1-D3 and P1-P4; a question; the key nowhere."""
    key, llm = FakeLlm.KEY, FakeLlm()
    origin = re.match(r"http://[^/]+", base).group()
    seen = []

    def api_call(path, data=None, method=None):
        text = fetch(base + path, data, method, {"Origin": origin, "Content-Type": "application/json"} if data is None else None)
        seen.append(text)
        return json.loads(text) if text else None

    def direct():
        return next(b for b in api_call("/api/settings")["backends"] if b["id"] == "direct")

    try:
        host = f"127.0.0.1:{llm.port}"
        step("direct connection: address, key, models; nothing is sent before consent")
        api_call("/api/settings/direct", {"base_url": f"http://{host}/v1", "models": [], "model": None,
                                          "ca_file": None, "header": None, "allow_http": False, "effort": False}, "PUT")
        api_call("/api/settings/direct/secret", {"secret": key}, "PUT")
        check(direct()["direct"]["secret"] == {"present": True, "last4": key[-4:], "stale": False}, direct())
        code, reply = refused(base + "/api/settings/direct/models", {})
        check(code == 409 and reply["code"] == "direct_not_ready" and not llm.bearer, (code, reply, llm.bearer))
        code, reply = refused(base + "/api/settings/direct/consent", {"host": "elsewhere.example"})
        check(code == 409, (code, reply))
        api_call("/api/settings/direct/consent", {"host": host})
        listed = api_call("/api/settings/direct/models", {})["models"]
        check(listed == ["smoke-a", "smoke-b"], listed)
        api_call("/api/settings/direct", {"base_url": f"http://{host}/v1", "models": listed, "model": "smoke-a",
                                          "ca_file": None, "header": None, "allow_http": False, "effort": False}, "PUT")
        check(direct()["direct"]["consent"]["host"] == host, direct())
        for bad in ("https://user:pw@x.example/v1", "https://x.example/v1?key=" + key, "http://169.254.169.254/v1",
                    "https://x.example/{file:~/x}/v1"):
            code, reply = refused(base + "/api/settings/direct", {"base_url": bad, "models": ["a"], "model": None,
                                                                  "ca_file": None, "header": None, "allow_http": False,
                                                                  "effort": False}, "PUT")
            check(code == 400 and key not in json.dumps(reply), (bad, code, reply))

        step("direct connection: D1-D3 and P1-P4, then a question")
        api_call("/api/settings", {"backend": "direct"}, "PUT")
        api_call("/api/settings/test", {})
        done = wait_until(lambda: call(base + "/api/settings/test"), lambda s: not s["running"])
        seen.append(json.dumps(done))
        check(done["result"] and not done["error"], done)
        codes = {s["code"]: s["state"] for s in done["steps"]}
        check([codes.get(c) for c in ("D1", "D2", "D3", "P1", "P2", "P3", "P4")] == ["ok"] * 7, done["steps"])
        check(llm.bearer and all(llm.bearer), f"the key did not reach the server as a Bearer token: {llm.bearer}")
        entry = ask_and_wait(api, "주문 금액")
        check(host in str(entry["backend"]) and key not in json.dumps(entry), entry)

        step("direct connection: the key is in no response, not in the project, not in the backup")
        fetch(api + "/backup", {"with_reports": False})
        state = wait_until(lambda: call(api + "/backup"), lambda s: not s["running"])
        check(state["file"] and not state["error"], state)
        seen += [json.dumps(call(api)), json.dumps(call(api + "/chats")), json.dumps(call(base + "/api/status")),
                 json.dumps(call(base + "/api/models?refresh=1")), json.dumps(call(base + "/api/backups"))]
        check(not any(key in text for text in seen), "the key appeared in an API response")
        needle = key.encode()
        for folder in (project, project.parent / "_backups"):
            for path in folder.rglob("*"):
                if path.is_file():
                    data = path.read_bytes()
                    if path.suffix == ".zip":
                        with zipfile.ZipFile(io.BytesIO(data)) as archive:
                            data = b"".join(archive.read(name) for name in archive.namelist())
                    check(needle not in data, f"the key is in {path}")
        settings = work / "설정"  # ASKDB_CONFIG_DIR: the vault is the one place the key may be
        check(needle in (settings / "vault.json").read_bytes(), "the key is not in the vault")
        check(needle not in (settings / "settings.json").read_bytes(), "the key is in settings.json")
        if not WINDOWS:
            check(stat.S_IMODE((settings / "vault.json").stat().st_mode) == 0o600, "vault.json is not private")

        step("direct connection: clearing the key, and back to OpenCode")
        cleared = api_call("/api/settings/direct/secret", {}, "DELETE")
        check(key not in json.dumps(cleared), "the key came back")
        check(not direct()["direct"]["secret"]["present"], direct())
        api_call("/api/settings", {"backend": "opencode"}, "PUT")
    finally:
        llm.close()


def sticky_attachments(api):
    step("calendar sticky with a screenshot and spreadsheet cells")
    url = api + "/calendar"
    png = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGM0rX3FwMDAxAAGABLFAaBa6KO+AAAAAElFTkSuQmCC"
    table = {"type": "table", "rows": [["번호", "메모"], ["001", "두\n줄"]]}
    image = {"type": "image", "name": "캡처.png", "data": "data:image/png;base64," + png}
    saved = call(url, {"title": "메모", "kind": "sticky", "color": "sky", "pinned": False,
                       "start": "", "end": "", "status": "todo", "attachments": [image, table]})
    check(saved in call(url + "?view=stickies")["entries"], "sticky was not saved")
    picture, cells = saved["attachments"]
    raw, headers = fetch_bytes(url + "/images/" + picture["id"])
    check(raw == base64.b64decode(png) and headers["Content-Type"] == "image/png", "sticky image")
    check(cells == table, "sticky cells")


def conversations(api):
    """Ask through the web routes, then read the conversation back in every form it has."""
    from pptx import Presentation

    chats = api + "/chats"
    state = json.loads(fetch(chats))
    cid = json.loads(fetch(chats, {"type": "chat", "parent": None}))["node"]["id"]
    eid = json.loads(fetch(f"{chats}/{cid}/ask", {"question": "주문 금액"}))["id"]
    for _ in range(600):
        found = json.loads(fetch(f"{chats}/{cid}"))
        if found["running"] is None:
            break
        time.sleep(0.5)
    check(found["running"] is None and [e["id"] for e in found["entries"]] == [eid], found)
    entry = found["entries"][0]
    check(entry["error"] is None and entry["result"]["rows"] and entry["chart"], entry)
    listed = json.loads(fetch(f"{chats}?rev={state['rev']}"))
    check([(n["id"], n["title"], n["count"]) for n in listed["nodes"]] == [(cid, "주문 금액", 1)], listed)
    hits = json.loads(fetch(chats + "/search?q=" + urllib.parse.quote("주문")))["hits"]
    check(cid in [hit["chat"] for hit in hits], hits)
    text, _ = fetch_bytes(f"{chats}/{cid}/export.md")
    check("## 질문" in text.decode("utf-8"), text)
    excel(api, chats, cid, eid, text.decode("utf-8"))
    base = f"{chats}/{cid}/entries/{eid}"
    deck = json.loads(fetch(base + "/deck"))
    data, headers = fetch_bytes(base + "/deck.pptx")
    check("attachment" in headers["Content-Disposition"], headers)
    slides = Presentation(io.BytesIO(data)).slides
    check(len(slides) == len(deck["slides"]) > 1, (len(slides), deck))
    check(any(shape.has_chart for slide in slides for shape in slide.shapes), "no chart in the deck")


def sheet_names(data):
    """The sheet names of an .xlsx, read with the zip and XML modules alone."""
    from xml.etree import ElementTree

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        check(archive.testzip() is None, "damaged zip")
        root = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        check(all(b"<f>" not in archive.read(n) and b"<f " not in archive.read(n)
                  for n in archive.namelist() if n.startswith("xl/worksheets/")), "a formula in the workbook")
    return [e.get("name") for e in root.iter() if e.tag.endswith("}sheet")]


def excel(api, chats, cid, eid, exported):
    """The Excel downloads and the copy route: what they hold is what the conversation holds."""
    check(json.loads(fetch(api.rsplit("/projects/", 1)[0] + "/status")).get("xlsx") is True, "no xlsx flag")
    data, headers = fetch_bytes(f"{chats}/{cid}/entries/{eid}/result.xlsx")
    check("attachment" in headers["Content-Disposition"] and ".xlsx" in urllib.parse.unquote(
        headers["Content-Disposition"]), headers)
    check(sheet_names(data) == ["결과"], sheet_names(data))
    data, _ = fetch_bytes(f"{chats}/{cid}/export.xlsx")
    names = sheet_names(data)
    check(names[0] == "요약" and names[-1] == "근거" and len(names) == 3 and names[1].startswith("1. "), names)
    copied = json.loads(fetch(f"{chats}/{cid}/markdown?turn=1"))
    check(copied["turns"] == 1 and copied["text"].startswith("## 질문\n"), copied)
    check(json.loads(fetch(f"{chats}/{cid}/markdown"))["text"] == exported, "whole copy differs from the export")
    check(json.loads(fetch(f"{chats}/{cid}/markdown?turn=1&upto=1"))["text"] == exported, "upto copy differs")
    check(fetch_raw(f"{chats}/{cid}/markdown?turn=9")[0] == 404, "turn 9 should not exist")


def upload(api, source, path, content, **headers):
    return call(f"{api}/sources/{source}/files", content,
                headers={"X-Askdb-Path": urllib.parse.quote(path), **headers})


def bundle_and_quick_sync(api):
    """A file bundle: upload and unzip, the quick sync, then the files as the browser reads them."""
    source = call(api + "/sources", {"type": "files", "name": "upload"})["source"]["name"]
    sync(api, {"pull": False})  # project.yaml changed: only after a full build can files be appended
    code = 'class Order {\n  String password = "hunter22";\n  int total;  // 주문 합계\n}\n'
    done = upload(api, source, "src/Order.java", code.encode())
    check([f["path"] for f in done["stored"]] == ["src/Order.java"] and not done["refused"], done)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("docs/정책.md", "# 환불 정책\n환불은 순매출에서 뺀다.\n")
        archive.writestr(".env", "A=1\n")
    done = upload(api, source, "묶음.zip", packed.getvalue(), **{"X-Askdb-Unpack": "zip"})
    check([f["path"] for f in done["stored"]] == ["docs/정책.md"] and len(done["refused"]) == 1, done)
    stats = sync(api, {"quick": True})
    check(stats["quick"] is True and [f["state"] for f in stats["files"]] == ["ready", "ready"], stats)

    listed = call(f"{api}/files?source={source}&dir=src")
    check([f["path"] for f in listed["files"]] == ["src/Order.java"], listed)
    shown = call(f"{api}/files/text?source={source}&path=" + urllib.parse.quote("src/Order.java"))
    check(shown["lines"] == 4 and "주문 합계" in shown["text"] and "[REDACTED]" in shown["text"]
          and "hunter22" not in shown["text"], shown)
    return source


def compare(api, source):
    """Two pasted texts, and a loaded file against one: `difflib` is in the build."""
    def text(body):
        return {"kind": "text", "text": body}

    made = call(api + "/diff", {"a": text("가\n나\n"), "b": text("가\n다\n"), "context": 3})
    check("\n-나\n+다" in made["patch"]["text"] and made["files"][0]["added"] == 1, made)
    made = call(api + "/diff", {"a": {"kind": "file", "source": source, "path": "src/Order.java"},
                               "b": text("class Order {}\n"), "context": "all"})
    check(made["files"][0]["deleted"] == 4 and "hunter22" not in made["patch"]["text"], made)
    return made["id"]


def categories(api, source):
    sha = call(api + "/categories")["sha"]
    made = call(api + "/categories", {"name": "제품", "parent": None, "sha": sha})
    kid = made["category"]["id"]
    # The question below runs a query on the shop tables; a category holds only what is filed in it
    # (a narrowed question reads nothing else), so the shop is filed in it too.
    sha = made["sha"]
    for name in (source, "shop"):
        sha = call(f"{api}/sources/{name}/category", {"category": kid, "sha": sha}, "PUT")["sha"]
    found = call(api + "/categories")
    check(found["sources"] == {source: kid, "shop": kid} and found["categories"][0]["count"] == 2, found)
    return kid


def attached_question(api, kid, diff):
    """One question with a chat attachment, a category scope and a compared diff."""
    done = upload(api, "attachments", "메모.md", "# 메모\n주문 금액 기준\n".encode(), **{"X-Askdb-Chat": "1"})
    check(done["stored"] and not done["refused"], done)
    sync(api, {"quick": True})
    chats = api + "/chats"
    cid = call(chats, {"type": "chat", "parent": None})["node"]["id"]
    call(f"{chats}/{cid}", {"scope": [kid]}, "PATCH")
    fetch(f"{chats}/{cid}/ask", {"question": "주문 금액", "attachments": ["메모.md"], "diff": diff})
    found = wait_until(lambda: call(f"{chats}/{cid}"), lambda f: f["running"] is None)
    entry = found["entries"][0]
    check(entry["error"] is None and entry["attachments"] == ["메모.md"] and entry["scope"] == ["제품"]
          and entry["attached"]["kind"] == "diff", entry)
    call(f"{chats}/{cid}/seen", {"count": 1})


def schedule(api):
    saved = call(api + "/autosync", {"every": "1h", "at": None, "paused": False}, "PUT")
    check(saved["every"] == "1h" and saved["next"], saved)
    call(api + "/autosync", {"every": "off", "at": None, "paused": False}, "PUT")


def backup_and_restore(base, api, project, source, kid):
    fetch(api + "/backup", {"with_reports": False})
    state = wait_until(lambda: call(api + "/backup"), lambda s: not s["running"])
    check(state["file"] and not state["error"], state)
    listed = call(base + "/api/backups")
    check(state["file"] in [b["file"] for b in listed["backups"]], listed)
    name = project.name + "_restored"
    fetch(base + "/api/backups/restore", {"file": state["file"], "name": name})
    done = wait_until(lambda: call(base + "/api/backups")["restore"], lambda s: not s["running"])
    check(not done["error"], done)
    restored = f"{base}/api/projects/{name}"
    shown = call(restored)
    check(source in [s["name"] for s in shown["sources"]] and not shown["warehouse"]["exists"], shown)
    check(call(restored + "/categories")["sources"] == {source: kid, "shop": kid}, "categories were not restored")
    check(len(call(restored + "/chats")["nodes"]) == len(call(api + "/chats")["nodes"]), "chats were not restored")
    code = Path("uploads", "upload", "src", "Order.java")
    check((project.parent / name / code).read_bytes() == (project / code).read_bytes(), "uploads were not restored")


def evaluation_and_wiki(api):
    """Neither asks the model: the gold SQL runs, and the wiki only plans."""
    found = call(api + "/evals")
    added = {"question": "환불 기준은?", "kind": "text", "must_include": ["환불"]}
    saved = call(api + "/evals", {"cases": [*found["cases"], added], "sha": found["sha"]}, "PUT")
    check(len(saved["cases"]) == len(found["cases"]) + 1, saved)
    records = call(api + "/evals/gold", {})["records"]
    check(records and all(record["passed"] for record in records), records)
    wiki = call(api + "/wiki")
    check(wiki["pages"] == [] and wiki["plan"]["documents"] > 0 and not wiki["build"]["running"], wiki)


def wiki_trash(api, project):
    """Exercise the server in the executable with a built page and a new note. No model required."""
    step("wiki: delete, restore and bulk-delete an AI-built page and a new note")
    wiki = api + "/wiki"
    folder = project / "wiki"
    built = "terms/ai-smoke.md"
    block = "# AI 문서"
    digest = hashlib.sha256(block.encode()).hexdigest()
    (folder / built).parent.mkdir(parents=True, exist_ok=True)
    (folder / built).write_bytes((
        "---\ntitle: AI 문서\nkind: term\nstatus: draft\nbuilt_from: smoke\n"
        f"auto_sha: {digest}\n---\n<!-- askdb:auto:start -->\n{block}\n<!-- askdb:auto:end -->\n"
    ).encode())
    note = call(wiki + "/tree/note", {"folder": "", "title": "새 노트"})["path"]
    items = []
    for path in (built, note):
        url = wiki + "/pages/" + urllib.parse.quote(path)
        before = call(url)
        check(before["built"] == (path == built) and before["ai"] == (path == built), before)
        item = {"path": path, "type": "page", "sha": before["sha"]}
        items.append(item)
        token = call(wiki + "/tree/delete", item)["id"]
        check(not (folder / path).exists() and path not in [p["path"] for p in call(wiki)["pages"]], path)
        check(token in [t["id"] for t in call(wiki + "/trash")["items"]], token)
        restored = call(f"{wiki}/trash/{token}/restore", {})
        check(restored["path"] == path and call(url)["sha"] == before["sha"], restored)
    result = call(wiki + "/tree/delete-many", {"items": items})
    check(result["removed"] == [built, note] and not result["failed"] and len(result["ids"]) == 2, result)
    for token in result["ids"]:
        call(f"{wiki}/trash/{token}/purge", {})


def selected_pictures(api, document):
    """Select two of three pictures returned by a real question, then check both scopes."""
    step("related pictures: select, remove from one answer, exclude from sync and restore")
    original = document.read_bytes()
    cid = call(api + "/chats", {"type": "chat", "parent": None})["node"]["id"]
    chat = f"{api}/chats/{cid}"
    fetch(chat + "/ask", {"question": "board-guide.docx 전원 순서 리셋 타이밍 보드 사진 그림 보여줘"})
    found = wait_until(lambda: call(chat), lambda f: f["running"] is None)
    check(len(found["entries"]) == 1 and found["entries"][0]["error"] is None, found)
    entry = found["entries"][0]
    # The answer can include other evidence, e.g. a table from codes.xlsx.
    related = entry.get("related", [])
    pictures = [item for item in related if item["kind"] == "image" and item["doc"]["path"] == document.name]
    check(len(pictures) == 3, [(item["kind"], item["doc"]["path"]) for item in related])
    ids = [item["id"] for item in pictures[:2]]
    remaining = [item for item in related if item["id"] not in ids]
    route = f"{chat}/entries/{entry['id']}/related"
    url = route + "/visibility"
    preview = url + "?" + urllib.parse.urlencode({"ids": ids}, doseq=True)
    check(call(preview)["uses"] >= 2, preview)
    for scope in ("output", "source"):
        change = {"ids": ids, "scope": scope, "hidden": True, "confirm": True}
        result = call(url, change)
        check(result["changed_ids"] == ids, result)
        if scope == "source":
            sync(api, {"pull": False})
        masked = call(chat)["entries"][0]
        check(masked["related"] == remaining, masked)
        check([r["scope"] for r in masked["related_hidden"]] == [scope, scope], masked)
        check(fetch_raw(f"{route}/{ids[0]}/thumb")[0] == 404, scope)
        uses = call(preview)["uses"]
        check(uses == 0 if scope == "source" else uses >= 2, (scope, uses))
        result = call(url, {**change, "hidden": False})
        check(result["sync_needed"] == (scope == "source"), result)
        if scope == "source":
            sync(api, {"pull": False})
        check(call(chat)["entries"][0]["related"] == related, scope)
        check(fetch_raw(f"{route}/{ids[0]}/thumb")[0] == 200, scope)
        check(call(preview)["uses"] >= 2 and document.read_bytes() == original, scope)


def media_and_files(base, api, data):
    """Photos, videos and two code files added to the sample folder, then one sync."""
    sys.path.insert(0, str(ROOT / "tests"))
    import make_showcase  # make_png, make_webm: written by hand, nothing is downloaded

    import relpics_fixture

    document = data / "board-guide.docx"
    titles = ("전원 순서", "리셋 타이밍", "보드 사진")
    relpics_fixture._docx(document, [(name, name, relpics_fixture.drawing(str(i), hue=i))
                                     for i, name in enumerate(titles)], table=False)
    png, webm = make_showcase.make_png(32, 20), make_showcase.make_webm()
    (data / "media").mkdir()
    (data / "media" / "photo.png").write_bytes(png)
    (data / "media" / "clip.webm").write_bytes(webm)
    (data / "a.py").write_text("def total(x):\n    return x\n", encoding="utf-8")
    (data / "b.py").write_text("def total(x):\n    return x + 1\n", encoding="utf-8")
    sync(api, {"pull": False})  # a new sync: only then are photos and videos listed

    step("media route: original bytes, Range, a path the sync did not list")
    route = f"{api}/media?source=shop&path="
    status, headers, body = fetch_raw(route + urllib.parse.quote("media/photo.png"))
    check(status == 200 and headers["Content-Type"] == "image/png" and body == png, (status, dict(headers)))
    status, headers, body = fetch_raw(route + urllib.parse.quote("media/clip.webm"), {"Range": "bytes=0-99"})
    check(status == 206 and len(body) == 100 and headers["Content-Range"] == f"bytes 0-99/{len(webm)}"
          and body == webm[:100], (status, dict(headers), len(body)))
    for path in ("media/missing.png", "policy.md"):  # not listed in docs.media
        status, _, _ = fetch_raw(route + urllib.parse.quote(path))
        check(status == 404, (path, status))

    step("the page's policy allows media from itself only")
    _, headers = fetch_bytes(base + "/")
    check("media-src 'self'" in headers["Content-Security-Policy"], headers["Content-Security-Policy"])

    step("a question that names two files: the diff is guessed without the model")
    entry = ask_and_wait(api, "a.py 와 b.py 코드 비교해서 바뀐 점")
    groups = entry.get("shows") or []
    check(groups and groups[0]["guessed"] is True and groups[0]["items"][0]["kind"] == "diff", entry)

    step("settings: numbered evidence can be switched off and on")
    for value in (False, True):
        call(base + "/api/settings", {"cite": value}, "PUT")
        check(call(base + "/api/settings")["settings"]["cite"] is value, call(base + "/api/settings"))
    entry = ask_and_wait(api, "policy.md 환불 정책 문서 내용")
    check(isinstance(entry.get("evidence"), list), entry)
    selected_pictures(api, document)


def new_features(base, api, project, data):
    source = bundle_and_quick_sync(api)
    diff = compare(api, source)
    kid = categories(api, source)
    attached_question(api, kid, diff)
    schedule(api)
    backup_and_restore(base, api, project, source, kid)
    evaluation_and_wiki(api)
    media_and_files(base, api, data)
    wiki_trash(api, project)


def ticket_sign_in(askdb, project, work):
    """The address askdb opens itself signs in once; a stand-in browser records it."""
    recorder, opened = work / "browser.py", work / "열린 주소.txt"
    recorder.write_text("import pathlib, sys\n"
                        f"pathlib.Path({str(opened)!r}).write_text(sys.argv[1], encoding='utf-8')\n",
                        encoding="utf-8")
    env = {**askdb.env, "ASKDB_WINDOW": "browser",
           "BROWSER": f'"{Path(sys.executable).as_posix()}" "{recorder.as_posix()}" %s'}
    server = Server(askdb, "web", str(project.parent), env=env)
    try:
        printed = server.wait_for(ADDRESS)
        for _ in range(600):
            if opened.is_file() and opened.read_text(encoding="utf-8"):
                break
            time.sleep(0.1)
        url = opened.read_text(encoding="utf-8")
        check("/?ticket=" in url and printed.split("token=")[1] not in url, "the opened address holds the token")
        fresh = [urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                             urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
                 for _ in range(2)]
        with fresh[0].open(url, timeout=60) as reply:
            check("static/app.js" in reply.read().decode("utf-8"), "the ticket did not sign in")
        try:
            fresh[1].open(url, timeout=60)
            check(False, "the ticket worked twice")
        except urllib.error.HTTPError as exc:
            check(exc.code == 403, exc)
    finally:
        server.close()


def browser_smoke(base, expected):
    result = call(base + "/api/settings/live/browser-check", {})
    browser = result.get("browser") or ""
    check(browser == expected or browser.startswith(expected + " "), browser)
    check(result["ok"] and any(s["key"] == "local" and s["ok"] for s in result["steps"]), result["report"])
    step(f"headless browser: {browser}, local script page")


def web_app(askdb, project, packaged, data, log, work, check_browser=None):
    if check_browser and sys.platform == "win32":
        # Exercise the actual .exe with no port file or fallback browser, then test normal defaults.
        direct = Server(askdb, "web", str(project.parent), "--no-open",
                        env={**askdb.env, "ASKDB_RENDER_TRANSPORT": "pipe"})
        try:
            step("Windows private pipe")
            browser_smoke(open_page(direct.wait_for(ADDRESS)), check_browser)
        finally:
            direct.close()
    server = Server(askdb, "web", str(project.parent), "--no-open")
    try:
        base = open_page(server.wait_for(ADDRESS))
        api = f"{base}/api/projects/{project.name}"
        status = call(base + "/api/status")
        check(status["version"] == VERSION, f"version {status['version']}, expected {VERSION}")
        step("wiki: served editor and tree must both offer deletion for AI-built pages")
        editor = fetch(base + "/static/wiki.js")
        tree = fetch(base + "/static/wikitree.js")
        check("wk-delete-page" in editor and '"wk-reject"' not in editor, "stale wiki editor")
        check("/tree/delete-many" in tree and "AI가 만든 문서는 ‘사용 안 함’으로 내립니다" not in tree,
              "stale wiki tree")
        if check_browser:
            browser_smoke(base, check_browser)
        snippet = json.loads(fetch(api))["mcp"]["claude"]
        check(snippet.startswith("claude mcp add askdb -- "), snippet)
        check(not packaged or "-m askdb" not in snippet, snippet)
        sync(api, {"pull": False})
        sticky_attachments(api)
        conversations(api)
        step("model and effort picker")
        model_picker(base, api, log)
        new_features(base, api, project, data)
        direct_connection(base, api, project, work)
    finally:
        server.close()


def double_click(askdb, work):
    home = work / "사용자"
    home.mkdir()
    env = {**askdb.env, "LOCALAPPDATA": str(home), "XDG_DATA_HOME": str(home), "HOME": str(home),
           "BROWSER": "cmd.exe /c rem %s" if WINDOWS else "true %s",  # no real browser window
           "ASKDB_WINDOW": "browser"}  # nor a real app window

    step("no arguments: the web app, projects in the user's folder")
    server = Server(askdb, env=env)
    try:
        base = open_page(server.wait_for(ADDRESS))
        workspace = Path(json.loads(fetch(base + "/api/status"))["workspace"])
        check(workspace.is_dir() and workspace.name == "projects"
              and workspace.resolve().is_relative_to(home.resolve()), workspace)
    finally:
        server.close()

    step("no arguments: a second askdb on the same data opens the running one's window and ends (0.8.5)")
    first = Server(askdb, env=env)
    try:
        open_page(first.wait_for(ADDRESS))
        second = Server(askdb, env=env)
        try:
            second.wait_for("이미 실행 중인 askdb")
            check(second.proc.wait(60) == 0, f"exit {second.proc.returncode}")
            check(first.proc.poll() is None, "the first askdb stopped")
        finally:
            second.close()
    finally:
        first.close()

    step("no arguments: an unusable data folder opens the setup screen and creates nothing")
    (workspace / "project.yaml").write_text("sources: []\n", encoding="utf-8")
    before = sorted(path.name for path in workspace.iterdir())
    server = Server(askdb, env=env)
    try:
        base = open_page(server.wait_for(ADDRESS))
        status = json.loads(fetch(base + "/api/status"))
        check((status["data"]["setup"] or {}).get("state") == "unusable" and status["projects"] == [], status)
        check(sorted(path.name for path in workspace.iterdir()) == before, "the folder was written to")
    finally:
        server.close()


def main():
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--zip", help="the release archive (a glob is fine)")
    source.add_argument("--source", action="store_true", help="run `python -m askdb` instead")
    parser.add_argument("--work", required=True)
    parser.add_argument("--check-browser", help="require this browser to draw a local script page headlessly")
    args = parser.parse_args()

    work = Path(args.work).resolve() / "스모크 테스트 folder"
    work.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("ANTHROPIC_", "ASKDB_", "PYTHON", "OPENCODE_"))
           and not k.upper().endswith("_PROXY")}
    env.update(ASKDB_CONFIG_DIR=str(work / "설정"), NO_PROXY="127.0.0.1,localhost")
    if args.source:
        env["PYTHONPATH"] = str(ROOT)
        command = [sys.executable, "-m", "askdb"]
    else:
        [archive] = glob.glob(args.zip)
        command = [str(unpack(Path(archive), work / "압축 푼 곳"))]
    askdb = Askdb(command, env, work)

    step("--help")
    check("doctor" in askdb.run("--help"), "no command list")

    step("the Outlook data file reader (libpff-python) is in the app; no data file is needed")
    head = bytearray(564)
    head[:4], head[8:10], head[10:12] = b"!BDN", b"SM", (23).to_bytes(2, "little")
    (work / "깨진 메일.pst").write_bytes(bytes(head) + b"\x01" * 600)
    done = subprocess.run([*askdb.command, "pst-check", str(work / "깨진 메일.pst")], cwd=work, env=env,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    out = (done.stdout + done.stderr).decode("utf-8", "replace")
    check(done.returncode == 1 and "libpff-python 2" in out and "열기: 실패" in out, out)

    step("init, add, sync")
    data, project = work / "자료 폴더", work / "작업 공간" / "shop"
    sample_data(data)
    askdb.run("init", str(project))
    askdb.run("add", str(project), str(data), "--name", "shop")
    shutil.copy(SHOP / "overrides.yml", project / "semantic")
    shutil.copy(SHOP / "evals.yml", project)
    askdb.run("sync", str(project))

    step("의미 검색: the bundled model answers offline in a child of its own (or, without it, says so)")
    folder = Path(command[0]).parent / "_internal" if not args.source else ROOT
    bundled = (folder / "models" / "multilingual-e5-small" / "model.onnx").is_file()
    done = subprocess.run([*command, "embed-worker"], cwd=work, env=env, capture_output=True, timeout=300,
                          input=json.dumps({"texts": ["퇴직연금 안내"], "kind": "passage"}).encode("utf-8") + b"\n")
    replies = [json.loads(line) for line in done.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
    check(replies and ("id" in replies[0]) == bundled, f"bundled={bundled} exit {done.returncode}\n{replies}\n"
          + done.stderr.decode("utf-8", "replace")[-2000:])
    if bundled:
        import base64
        check(len(replies) == 2 and len(base64.b64decode(replies[1]["v"])) == 4 * replies[0]["dim"], replies)

    step("sql, eval --gold-only")
    result = json.loads(askdb.run("sql", str(project), "SELECT label FROM model.shop__codes__sheet"))
    check(result["rows"] == [["하나"]], result)
    result = json.loads(askdb.run("sql", str(project), "SELECT count(*) FROM raw.shop__git_commits"))
    check(result["rows"] == [[1]], f"git history was not read: {result}")
    askdb.run("eval", str(project), "--gold-only")

    step("MCP initialize + run_sql")
    mcp_round_trip(askdb, project)

    step("Claude API loop: starts its own MCP server; nothing answers at the API address")
    askdb.run("settings", "--backend", "claude_api")
    out = askdb.run("ask", str(project), "월별 매출", env={**env, "ANTHROPIC_API_KEY": "smoke-test",
                                                       "ANTHROPIC_BASE_URL": "http://127.0.0.1:9"})
    check("API 에 연결할 수 없습니다" in out, out)

    report = work / "doctor.txt"
    step("doctor --no-model without OpenCode")
    done = subprocess.run([*command, "doctor", "--no-model", "--output", str(report)], cwd=work,
                          env={**env, "PATH": ""}, capture_output=True, timeout=300)
    text = report.read_text(encoding="utf-8")
    check(done.returncode == 1 and "P1 실행 파일: 실패" in text, f"exit {done.returncode}\n{text}")
    check(".pdf 읽음" in text and ".hwp 읽음" in text, text)

    step("doctor and ask through a stand-in OpenCode")
    log = work / "opencode 호출.jsonl"
    askdb.env = {**env, "ASKDB_OPENCODE_BIN": str(fake_opencode(work)), "FAKE_CATALOG": "variants",
                 "FAKE_LOG": str(log)}
    askdb.run("doctor", "--no-model", "--output", str(report))
    askdb.run("settings", "--backend", "opencode")
    askdb.run("doctor", "--output", str(report))  # P1-P4: the run config starts this askdb as MCP server
    out = askdb.run("ask", str(project), "주문 금액")
    check("확인했습니다." in out and "리포트:" in out, out)

    step("web --no-open: sync, ask, search, export, a deck; bundle, diff, categories, attachment, "
         "backup and restore, evaluation, wiki, media, show guess, cite, model and effort picker")
    web_app(askdb, project, packaged=not args.source, data=data, log=log, work=work, check_browser=args.check_browser)

    step("wiki plan, and a build that calls no model")
    out = askdb.run("wiki", "plan", str(project))
    check("아무것도 보내지 않았습니다" in out, out)
    out = askdb.run("wiki", "build", str(project), "--max-calls", "0")
    check('"calls": 0' in out and '"error"' not in out, out)

    step("web: the opened address signs in once")
    ticket_sign_in(askdb, project, work)

    if not args.source:
        double_click(askdb, work)
    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    main()
