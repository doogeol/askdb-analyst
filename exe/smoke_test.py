"""Use the built executable the way a user does, from a folder with spaces and Korean.

    python exe/smoke_test.py --zip "dist/askdb-*.zip" --work <folder>
    python exe/smoke_test.py --source --work <folder>     # check this script itself

The Python that runs this needs askdb's dependencies: it plays OpenCode (tests/fakes) and
writes an .xlsx. No request leaves the machine.
"""
import argparse
import glob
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
WINDOWS = os.name == "nt"
# No proxy between this script and the server on this machine.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                     urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
ADDRESS = r"http://127\.0\.0\.1:\d+/\?token=[\w-]+"


def step(name):
    print(f"--- {name}", flush=True)


def check(condition, detail=""):
    if not condition:
        raise SystemExit(f"SMOKE TEST FAILED\n{detail}")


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


def fetch(url, data=None):
    origin = re.match(r"http://[^/]+", url).group()
    headers = {} if data is None else {"Origin": origin, "Content-Type": "application/json"}
    request = urllib.request.Request(url, None if data is None else json.dumps(data).encode(), headers)
    with OPENER.open(request, timeout=60) as reply:
        return reply.read().decode("utf-8")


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
    base = f"{chats}/{cid}/entries/{eid}"
    deck = json.loads(fetch(base + "/deck"))
    data, headers = fetch_bytes(base + "/deck.pptx")
    check("attachment" in headers["Content-Disposition"], headers)
    slides = Presentation(io.BytesIO(data)).slides
    check(len(slides) == len(deck["slides"]) > 1, (len(slides), deck))
    check(any(shape.has_chart for slide in slides for shape in slide.shapes), "no chart in the deck")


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


def web_app(askdb, project, packaged):
    server = Server(askdb, "web", str(project.parent), "--no-open")
    try:
        api = f"{open_page(server.wait_for(ADDRESS))}/api/projects/{project.name}"
        snippet = json.loads(fetch(api))["mcp"]["claude"]
        check(snippet.startswith("claude mcp add askdb -- "), snippet)
        check(not packaged or "-m askdb" not in snippet, snippet)
        fetch(api + "/sync", {"pull": False})  # a second askdb, started by the server
        for _ in range(600):
            state = json.loads(fetch(api))["sync"]
            if not state["running"]:
                break
            time.sleep(0.5)
        check(not state["running"] and state["result"] and not state["error"], state)
        conversations(api)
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

    step("no arguments: a start-up error stays on screen until Enter")
    (workspace / "project.yaml").write_text("sources: []\n", encoding="utf-8")
    server = Server(askdb, env=env)
    try:
        server.wait_for("Enter 키를 누르면")
        time.sleep(1)
        check(server.proc.poll() is None, "closed without waiting")
        server.send("\n")
        check(server.proc.wait(60) == 1, f"exit {server.proc.returncode}")
    finally:
        server.close()


def main():
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--zip", help="the release archive (a glob is fine)")
    source.add_argument("--source", action="store_true", help="run `python -m askdb` instead")
    parser.add_argument("--work", required=True)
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

    step("init, add, sync")
    data, project = work / "자료 폴더", work / "작업 공간" / "shop"
    sample_data(data)
    askdb.run("init", str(project))
    askdb.run("add", str(project), str(data), "--name", "shop")
    shutil.copy(SHOP / "overrides.yml", project / "semantic")
    shutil.copy(SHOP / "evals.yml", project)
    askdb.run("sync", str(project))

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
    askdb.env = {**env, "ASKDB_OPENCODE_BIN": str(fake_opencode(work))}
    askdb.run("doctor", "--no-model", "--output", str(report))
    askdb.run("settings", "--backend", "opencode")
    askdb.run("doctor", "--output", str(report))  # P1-P4: the run config starts this askdb as MCP server
    out = askdb.run("ask", str(project), "주문 금액")
    check("확인했습니다." in out and "리포트:" in out, out)

    step("web --no-open: sync, ask, search, export, a deck")
    web_app(askdb, project, packaged=not args.source)

    step("web: the opened address signs in once")
    ticket_sign_in(askdb, project, work)

    if not args.source:
        double_click(askdb, work)
    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    main()
