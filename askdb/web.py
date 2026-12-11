"""The local web UI: 127.0.0.1 only, one user, a token per run, no paths from the browser."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hmac
import json
import mimetypes
import os
import re
import secrets
import socket
import traceback
import unicodedata
import uuid
import webbrowser
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import anthropic
import uvicorn
from anyio import to_thread
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import agent, backends, osdep, review, sources, website
from .config import Project
from .backends import terminate
from .db import QueryError, run_query

STATIC = Path(__file__).parent / "static"
PROJECT_ID = re.compile(r"[A-Za-z0-9가-힣_-]{1,64}")
# Names Windows reserves for devices: a project folder must be able to move between machines.
RESERVED = {"con", "prn", "aux", "nul", *(f"{port}{n}" for port in ("com", "lpt") for n in range(1, 10))}
MAX_BODY, MAX_ROWS, KEEP_EVENTS, KEEP_ENTRIES = 65536, 500, 50, 30
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}
NO_SESSION_PAGE = ('<!doctype html><html lang="ko"><meta charset="utf-8">'
                   '<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,">'
                   '<title>askdb</title><link rel="stylesheet" href="/static/app.css"><body class="solo">'
                   '<main class="card solo-card"><h1>세션이 끝났습니다</h1>'
                   "<p>터미널에 표시된 주소(토큰 포함)로 다시 여세요.</p></main></body></html>")


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.status, self.code = status, code


def new_sync_state(**changes) -> dict:
    return {"running": False, "started_at": None, "events": [], "result": None, "error": None,
            "cancelled": False, **changes}


@dataclass
class Hub:
    """What the server remembers about one project, in memory only."""
    busy: str | None = None  # "sync" or "ask"
    sync: dict = field(default_factory=new_sync_state)
    proc: asyncio.subprocess.Process | None = None
    history: list = field(default_factory=list)
    entries: list = field(default_factory=list)
    running: dict | None = None
    task: asyncio.Task | None = None
    edit: asyncio.Lock = field(default_factory=asyncio.Lock)  # one change to project files at a time


class Guard:
    """Runs before everything, static files included."""

    def __init__(self, app, port: int, token: str):
        self.app, self.cookie, self.token = app, f"askdb_{port}", token
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{host}" for host in self.hosts}

    def refusal(self, scope) -> tuple[int, str, str] | None:
        request, method, path = Request(scope), scope["method"], scope["path"]
        headers, reading = request.headers, method in ("GET", "HEAD")
        origin, site = headers.get("origin"), headers.get("sec-fetch-site")
        if method == "OPTIONS":
            return 405, "method_not_allowed", "허용되지 않는 메서드입니다."
        if headers.get("host") not in self.hosts:
            return 400, "bad_host", "허용되지 않은 Host 입니다."
        if origin is not None and origin not in self.origins:
            return 403, "bad_origin", "허용되지 않은 Origin 입니다."
        if site is not None and site != "same-origin" and not (site == "none" and method == "GET" and path == "/"):
            return 403, "cross_site", "다른 사이트에서 온 요청입니다."
        if not reading:
            if origin is None:
                return 403, "bad_origin", "Origin 이 없는 요청입니다."
            if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                return 415, "bad_type", "JSON 요청만 받습니다."
            length = headers.get("content-length", "")
            if "transfer-encoding" in headers or not length.isdigit() or int(length) > MAX_BODY:
                return 413, "too_large", "요청이 너무 큽니다."
        if path.startswith("/api/") and not self.signed_in(request):
            return 401, "no_session", "세션이 없습니다. 터미널에 표시된 주소로 다시 여세요."
        return None

    def signed_in(self, request: Request) -> bool:
        return hmac.compare_digest(request.cookies.get(self.cookie, "").encode(), self.token.encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.update(HEADERS)
                if scope["path"] == "/" or scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
                elif scope["path"].startswith("/static/"):  # revalidate: never mix two versions
                    headers["Cache-Control"] = "no-cache"
            await send(message)

        refused = self.refusal(scope)
        if refused:
            status, code, message = refused
            return await JSONResponse({"error": message, "code": code}, status)(scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)


def api(handler):
    """Every core error becomes JSON. SystemExit in particular must never reach uvicorn."""
    async def endpoint(request: Request):
        try:
            result = await handler(request)
        except ApiError as exc:
            result = {"error": str(exc), "code": exc.code}, exc.status
        except review.ReviewError as exc:
            result = {"error": str(exc), "code": exc.code, "snippet": exc.snippet}, 409
        except (SystemExit, QueryError, RuntimeError) as exc:
            result = {"error": str(exc), "code": "failed"}, 400
        except Exception as exc:
            traceback.print_exc()
            result = {"error": f"내부 오류: {type(exc).__name__}", "code": "internal"}, 500
        data, status = result if isinstance(result, tuple) else (result, 200)
        return JSONResponse(data, status)
    return endpoint


async def blocking(function, *args, **kwargs):
    return await to_thread.run_sync(partial(function, *args, **kwargs))


async def body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ApiError(400, "요청 본문이 JSON 객체가 아닙니다.")
    return data


def string(data: dict, key: str, limit: int, optional: bool = False) -> str:
    value = data.get(key, "" if optional else None)
    if not isinstance(value, str) or len(value) > limit or not (optional or value.strip()):
        raise ApiError(400, f"{key}: 1~{limit}자의 문자열이어야 합니다.")
    return value


def boolean(data: dict, key: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ApiError(400, f"{key}: true 또는 false 여야 합니다.")
    return value


def patterns(data: dict, key: str) -> list[str] | None:
    value = data.get(key) or []
    if not (isinstance(value, list) and len(value) <= 50
            and all(isinstance(v, str) and len(v) <= 200 for v in value)):
        raise ApiError(400, f"{key}: 200자 이하의 패턴 50개까지입니다.")
    return [v.strip() for v in value if v.strip()] or None


def nfc(name: str) -> str:
    """macOS may list a Hangul folder name decomposed."""
    return unicodedata.normalize("NFC", name)


def is_root(path: Path) -> bool:
    """`/`, `C:\\` or a share's top folder."""
    return path == type(path)(path.anchor)


def folder_target(target: str) -> str:
    path = Path(target).expanduser()
    if not path.is_absolute():
        raise ApiError(400, "절대 경로를 입력하세요")
    path = path.resolve()
    if not path.is_dir():
        raise ApiError(400, f"폴더가 없습니다: {path}")
    # `same` also catches another spelling of the same folder on a case-insensitive disk.
    chain = [path, *path.parents]
    home = Path.home().resolve()
    blocked = osdep.blocked_roots()
    if (is_root(path) or any(osdep.same(path, p) for p in [home, *home.parents])
            or any(osdep.same(part, root) for part in chain for root in blocked)
            # a folder that contains a blocked root would ingest it
            or any(osdep.same(path, above) for root in blocked for above in root.parents)):
        raise ApiError(400, f"자료로 쓸 수 없는 폴더입니다: {path}")
    return str(path)


def github_target(target: str) -> str:
    target = target.strip()
    match = sources.GITHUB.match(target)
    if not match:
        raise ApiError(400, "GitHub 저장소(owner/repo 또는 URL)가 아닙니다.")
    prefix = "git@github.com:" if target.startswith("git@") else "https://github.com/"
    return f"{prefix}{match['owner']}/{match['repo']}"


def site_target(target: str) -> str:
    try:
        url = website.normalize(target.strip())
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    if sources.GITHUB.match(url):  # `add` would register it as a repository
        raise ApiError(400, "GitHub 저장소는 type github 로 추가하세요.")
    return url


def warehouse_state(project: Project) -> dict:
    if not project.warehouse.is_file():
        return {"exists": False, "synced_at": None, "stale": False}
    synced = project.warehouse.stat().st_mtime
    stale = any(p.exists() and p.stat().st_mtime > synced for p in (project.config_path, project.overrides))
    return {"exists": True, "stale": stale,
            "synced_at": dt.datetime.fromtimestamp(synced).isoformat(timespec="seconds")}


def sync_command(root: Path, pull: bool) -> list[str]:
    return [*osdep.self_command(), "sync", str(root), "--progress", *([] if pull else ["--no-pull"])]


async def run_sync(project: Project, hub: Hub, pull: bool) -> None:
    state, stderr, proc = hub.sync, bytearray(), None
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        proc = hub.proc = await asyncio.create_subprocess_exec(
            *sync_command(project.root, pull), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**env, "PYTHONIOENCODING": "utf-8"}, limit=2**24, **osdep.group_options())

        async def drain():
            while chunk := await proc.stderr.read(4096):
                stderr.extend(chunk)
                del stderr[:-16000]

        draining = asyncio.create_task(drain())
        if state["cancelled"]:  # cancelled before the process existed
            await terminate(proc)
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if not (isinstance(event, dict) and "stage" in event):
                event = {"stage": "log", "message": line[:500]}
            if event["stage"] == "done":
                state["result"], event = event.get("stats"), {"stage": "done"}
            state["events"] = [*state["events"], event][-KEEP_EVENTS:]
        await draining
        code = await proc.wait()
        if state["cancelled"]:
            state["result"] = None
        elif code != 0 or state["result"] is None:
            text = stderr.decode("utf-8", "replace")[-4000:]
            lines = "\n".join(line for line in text.splitlines() if line.strip())
            state["error"] = lines[-1500:] or f"동기화가 실패했습니다 (코드 {code})"
    except Exception as exc:
        traceback.print_exc()
        state["error"] = f"내부 오류: {type(exc).__name__}"
    finally:
        if proc is not None:
            osdep.kill_tree(proc.pid, proc.returncode is None)
        state["running"] = False
        hub.busy = hub.proc = None


def make_entry(running: dict, answer: agent.Answer | None, error: str | None,
               choice: backends.Choice) -> dict:
    label, model_label = backends.labels(choice)
    answer = answer or agent.Answer()
    result = answer.result
    if result and len(result["rows"]) > MAX_ROWS:
        result = {**result, "rows": result["rows"][:MAX_ROWS], "truncated": True}
    return {"id": running["id"], "question": running["question"],
            "at": dt.datetime.now().isoformat(timespec="seconds"), "text": answer.text,
            "assumptions": answer.assumptions, "clarification": answer.clarification, "sql": answer.sql,
            "result": result, "chart": answer.chart, "queries": running["queries"],
            "tokens": {"in": answer.input_tokens, "out": answer.output_tokens},
            "artifact": answer.artifact, "error": error,
            "backend": answer.backend or label, "model": answer.model or model_label}


async def run_ask(project: Project, hub: Hub, choice: backends.Choice) -> None:
    running, answer, error = hub.running, None, None
    try:
        if choice.backend != "claude_api":  # the CLI starts the MCP server itself
            answer = await backends.ask_cli(project, running["question"], hub.history, choice,
                                            running["queries"].append)
        else:
            client = anthropic.AsyncAnthropic()
            async with agent.mcp_session(project) as session:
                # Caught inside: leaving the session's task groups would wrap it in an ExceptionGroup.
                try:
                    answer = await agent.ask_once(project, running["question"], client, session, hub.history,
                                                  on_query=running["queries"].append, model=choice.model)
                except (Exception, SystemExit) as exc:
                    error = agent.describe_error(exc)
    except asyncio.CancelledError:
        error = "중지했습니다."
        raise
    except (Exception, SystemExit) as exc:
        error = agent.describe_error(exc)
    finally:
        hub.entries = [*hub.entries, make_entry(running, answer, error, choice)][-KEEP_ENTRIES:]
        hub.busy = hub.running = None


def create_app(workspace: Path, port: int, token: str) -> Starlette:
    # Windows takes these from the registry; with `.js` as text/plain and `nosniff` the page stays blank.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    workspace = Path(workspace).expanduser().resolve()
    hubs: dict[str, Hub] = {}
    cookie = f"askdb_{port}"
    # The one connection test, shared by all projects.
    test = {"task": None, "running": False, "steps": [], "result": None, "report": None, "error": None}

    def listed() -> set[str]:
        try:
            return {nfc(name) for name in os.listdir(workspace)}
        except OSError:
            return set()

    def is_project(root: Path, names: set[str]) -> bool:
        """`names` is what the workspace lists: on a case-insensitive disk `SHOP` opens `shop`
        too, which would give one project two Hubs."""
        name = nfc(root.name)
        return (PROJECT_ID.fullmatch(name) is not None and name in names
                and root.resolve().parent == workspace and (root / "project.yaml").is_file())

    def open_project(request: Request) -> tuple[str, Project, Hub]:
        name = nfc(request.path_params["id"])
        if not (PROJECT_ID.fullmatch(name) and is_project(workspace / name, listed())):
            raise ApiError(404, "없는 프로젝트입니다.", "not_found")
        return name, Project(workspace / name), hubs.setdefault(name, Hub())

    def idle_for_edit(hub: Hub) -> None:
        if hub.busy == "sync":
            raise ApiError(409, "동기화 중에는 바꿀 수 없습니다.", "busy")

    def must_be_free(hub: Hub) -> None:
        if hub.busy:
            raise ApiError(409, "다른 작업이 실행 중입니다.", "busy")

    def no_ask_and_no_test() -> None:
        """For changes to the AI connection; a running sync does not matter."""
        if test["running"]:
            raise ApiError(409, "연결 테스트 중입니다.", "busy")
        if any(hub.busy == "ask" for hub in hubs.values()):
            raise ApiError(409, "답변 중에는 바꿀 수 없습니다.", "busy")

    async def index(request: Request):
        given = request.query_params.get("token")
        if given is not None:
            if not hmac.compare_digest(given.encode(), token.encode()):
                return HTMLResponse(NO_SESSION_PAGE, 403)
            response = RedirectResponse("/", 303)
            response.set_cookie(cookie, token, path="/", httponly=True, samesite="strict")
            return response
        if hmac.compare_digest(request.cookies.get(cookie, "").encode(), token.encode()):
            return FileResponse(STATIC / "index.html")
        return HTMLResponse(NO_SESSION_PAGE)

    def summary(root: Path) -> dict:
        project, hub = Project(root), hubs.get(nfc(root.name))
        try:
            count = len(project.load()["sources"])
        except Exception:  # one damaged project.yaml must not hide the others
            count = 0
        state = warehouse_state(project)
        return {"id": nfc(root.name), "sources": count, "synced_at": state["synced_at"], "stale": state["stale"],
                "busy": hub.busy if hub else None}

    @api
    async def status(request):
        _, _, ai = await blocking(backends.current)
        names = listed()
        found = sorted(p for p in workspace.iterdir() if is_project(p, names)) if workspace.is_dir() else []
        return {"workspace": str(workspace), "projects": [summary(p) for p in found], "ai": ai}

    @api
    async def create_project(request):
        name = (await body(request)).get("name")
        if not (isinstance(name, str) and PROJECT_ID.fullmatch(name)):
            raise ApiError(400, "프로젝트 이름은 영문·숫자·한글·_·- 로 1~64자여야 합니다.", "bad_name")
        if name.lower() in RESERVED:
            raise ApiError(400, "Windows에서 쓸 수 없는 이름입니다.", "bad_name")
        if os.path.lexists(workspace / name):
            raise ApiError(409, "같은 이름이 이미 있습니다.", "exists")
        workspace.mkdir(parents=True, exist_ok=True)
        await blocking(Project(workspace / name).init)
        return {"id": name}, 201

    @api
    async def show_project(request):
        name, project, hub = open_project(request)
        command = [*osdep.self_command(), "mcp", str(project.root)]
        server = "mcp add askdb -- " + " ".join(map(osdep.quote, command))
        return {"id": name, "root": str(project.root), "overrides_path": str(project.overrides),
                "mcp": {"opencode": f"opencode {server}", "claude": f"claude {server}"},
                "sources": project.load()["sources"], "warehouse": warehouse_state(project),
                "busy": hub.busy, "sync": hub.sync}

    @api
    async def add_source(request):
        _, project, hub = open_project(request)
        data = await body(request)
        kind, target = data.get("type"), string(data, "target", 1000)
        if kind not in ("folder", "github", "site"):
            raise ApiError(400, "type 은 folder, github, site 중 하나입니다.")
        name = string(data, "name", 64, optional=True).strip() or None
        include, exclude = patterns(data, "include"), patterns(data, "exclude")
        verify = boolean(data, "verify", True)
        max_pages = None
        if kind == "site":
            if include:
                raise ApiError(400, "웹사이트에는 include 를 쓸 수 없습니다.")
            max_pages = data.get("max_pages", 50)
            if type(max_pages) is not int or not 1 <= max_pages <= 500:
                raise ApiError(400, "max_pages 는 1에서 500 사이의 정수입니다.")
        target = {"folder": folder_target, "github": github_target, "site": site_target}[kind](target)
        async with hub.edit:
            idle_for_edit(hub)
            entry = await blocking(sources.add, project, target, name, exclude, include, verify=verify,
                                   max_pages=max_pages)
        return {"source": entry}, 201

    @api
    async def remove_source(request):
        _, project, hub = open_project(request)
        async with hub.edit:
            idle_for_edit(hub)
            return {"removed": await blocking(sources.remove, project, request.path_params["name"])}

    @api
    async def start_sync(request):
        _, project, hub = open_project(request)
        pull = boolean(await body(request), "pull", True)
        # No await from here to the task: two requests cannot both pass the check.
        must_be_free(hub)
        if hub.edit.locked():  # a source or review change is still being written
            raise ApiError(409, "다른 작업이 실행 중입니다.", "busy")
        if not project.load()["sources"]:
            raise ApiError(400, "자료를 먼저 추가하세요", "no_sources")
        hub.busy = "sync"
        hub.sync = new_sync_state(running=True, started_at=dt.datetime.now().isoformat(timespec="seconds"))
        hub.task = asyncio.create_task(run_sync(project, hub, pull))
        return {}, 202

    @api
    async def cancel_sync(request):
        _, _, hub = open_project(request)
        if hub.busy != "sync":
            return {"cancelled": False}
        hub.sync["cancelled"] = True
        if hub.proc is not None:
            await terminate(hub.proc)
        return {"cancelled": True}

    @api
    async def show_review(request):
        _, project, _ = open_project(request)
        return await blocking(review.review_data, project)

    @api
    async def review_join(request):
        _, project, hub = open_project(request)
        data = await body(request)
        left, right = string(data, "left", 500), string(data, "right", 500)
        status, sha = data.get("status"), string(data, "sha", 64)
        if status not in ("reviewed", "rejected"):
            raise ApiError(400, "status 는 reviewed 또는 rejected 입니다.")
        async with hub.edit:
            idle_for_edit(hub)
            return {"sha": await blocking(review.set_join, project, left, right, status, sha)}

    @api
    async def review_metric(request):
        _, project, hub = open_project(request)
        data = await body(request)
        name, status, sha = string(data, "name", 500), data.get("status"), string(data, "sha", 64)
        if status not in ("reviewed", "rejected", "draft"):
            raise ApiError(400, "status 는 reviewed, rejected, draft 중 하나입니다.")
        async with hub.edit:
            idle_for_edit(hub)
            return {"sha": await blocking(review.set_metric, project, name, status, sha)}

    @api
    async def sql(request):
        _, project, _ = open_project(request)
        query = string(await body(request), "sql", 20000)
        return await blocking(run_query, project.warehouse, query, max_rows=MAX_ROWS)

    @api
    async def chat(request):
        _, _, hub = open_project(request)
        return {"entries": hub.entries, "running": hub.running, "busy": hub.busy}

    @api
    async def ask(request):
        _, project, hub = open_project(request)
        question = (await body(request)).get("question")
        question = question.strip() if isinstance(question, str) else ""
        if not 1 <= len(question) <= 4000:
            raise ApiError(400, "질문은 1~4000자여야 합니다.")
        _, choice, ai = await blocking(backends.current)
        # No await from here to the task: two requests cannot both pass the check.
        must_be_free(hub)
        if test["running"]:
            raise ApiError(409, "연결 테스트 중에는 질문할 수 없습니다.", "busy")
        if not project.warehouse.is_file():
            raise ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        if not ai["ready"]:
            raise ApiError(409, ai["reason"], "ai_not_ready")
        hub.busy = "ask"
        hub.running = {"id": uuid.uuid4().hex[:8], "question": question, "queries": [],
                       "started_at": dt.datetime.now().isoformat(timespec="seconds")}
        hub.task = asyncio.create_task(run_ask(project, hub, choice))
        return {"id": hub.running["id"]}, 202

    @api
    async def cancel_ask(request):
        _, _, hub = open_project(request)
        if hub.busy != "ask":
            return {"cancelled": False}
        hub.task.cancel()
        await asyncio.wait([hub.task], timeout=10)
        return {"cancelled": True}

    @api
    async def clear_chat(request):
        _, _, hub = open_project(request)
        if hub.busy == "ask":
            raise ApiError(409, "답변 중에는 지울 수 없습니다.", "busy")
        hub.history.clear()
        hub.entries = []
        return {}

    @api
    async def show_settings(request):
        return await backends.overview(refresh=request.query_params.get("refresh") == "1")

    @api
    async def put_settings(request):
        data = await body(request)
        no_ask_and_no_test()  # no await until the file is written
        try:
            backends.update_settings(data)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return await backends.overview()

    async def run_test(choice: backends.Choice) -> None:
        try:
            test["result"] = await backends.prove(choice, lambda steps: test.update(steps=steps))
            test["report"] = await backends.report(test["result"])
        except backends.BackendError as exc:
            test["error"] = str(exc)
        except Exception as exc:
            traceback.print_exc()
            test["error"] = f"내부 오류: {type(exc).__name__}"

    def test_ended(task: asyncio.Task) -> None:
        test["running"] = False
        if task.cancelled():
            test["error"] = "중지했습니다."
            test["steps"] = [{**step, "state": "skip"} if step["state"] in ("wait", "run") else step
                             for step in test["steps"]]

    async def stop_test() -> None:
        test["task"].cancel()
        await asyncio.wait([test["task"]], timeout=10)

    @api
    async def start_test(request):
        _, choice, _ = await blocking(backends.current)
        no_ask_and_no_test()  # no await from here to the task
        if backends.BACKENDS.get(choice.backend) is None:
            raise ApiError(400, backends.CLI_ONLY)
        test.update(running=True, steps=[], result=None, report=None, error=None)
        test["task"] = asyncio.create_task(run_test(choice))
        test["task"].add_done_callback(test_ended)
        return {}, 202

    @api
    async def show_test(request):
        return {key: test[key] for key in ("running", "steps", "result", "report", "error")}

    @api
    async def make_diagnosis(request):
        """`askdb doctor` for people who do not use a terminal: the last connection test if
        there is one, otherwise the checks that send nothing to a model."""
        if test["running"]:
            raise ApiError(409, "연결 테스트가 끝난 뒤에 다시 누르세요.", "busy")
        if test["report"]:
            return {"text": test["report"]}
        _, choice, _ = await blocking(backends.current)
        proof = await backends.prove(backends.Choice("opencode", choice.model if choice.backend == "opencode"
                                                     else None, "auto"), model_run=False)
        return {"text": await backends.report(proof)}

    @api
    async def cancel_test(request):
        if not test["running"]:
            return {"cancelled": False}
        await stop_test()
        return {"cancelled": True}

    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        if test["running"]:
            await stop_test()
        for hub in hubs.values():
            if hub.proc is not None:
                hub.sync["cancelled"] = True
                await terminate(hub.proc)
            if hub.task is not None and not hub.task.done():
                hub.task.cancel()
                await asyncio.wait([hub.task], timeout=10)

    async def http_error(request, exc):
        return JSONResponse({"error": exc.detail, "code": "http"}, exc.status_code)

    base = "/api/projects/{id}"
    routes = [Route("/", index), Mount("/static", StaticFiles(directory=STATIC)),
              Route("/api/status", status)]
    routes += [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", "/api/settings", show_settings), ("PUT", "/api/settings", put_settings),
        ("POST", "/api/settings/test", start_test), ("GET", "/api/settings/test", show_test),
        ("POST", "/api/settings/test/cancel", cancel_test), ("POST", "/api/doctor", make_diagnosis),
        ("POST", "/api/projects", create_project), ("GET", base, show_project),
        ("POST", base + "/sources", add_source), ("DELETE", base + "/sources/{name}", remove_source),
        ("POST", base + "/sync", start_sync), ("POST", base + "/sync/cancel", cancel_sync),
        ("GET", base + "/review", show_review), ("POST", base + "/review/joins", review_join),
        ("POST", base + "/review/metrics", review_metric), ("POST", base + "/sql", sql),
        ("GET", base + "/chat", chat), ("POST", base + "/chat", ask),
        ("POST", base + "/chat/cancel", cancel_ask), ("DELETE", base + "/chat", clear_chat))]
    app = Starlette(routes=routes, lifespan=lifespan, exception_handlers={HTTPException: http_error},
                    middleware=[Middleware(Guard, port=port, token=token)])
    app.state.hubs = hubs
    return app


def listen(port: int) -> socket.socket:
    for candidate in range(port, port + 11):
        sock = socket.socket(socket.AF_INET)
        try:
            osdep.claim_port(sock)
            sock.bind(("127.0.0.1", candidate))
        except (OSError, OverflowError):
            sock.close()
            continue
        sock.listen(128)
        return sock
    raise SystemExit(f"포트 {port}~{port + 10} 이 모두 사용 중입니다. --port 로 지정하세요.")


def serve(workspace: Path, port: int = 8765, open_browser: bool = True) -> None:
    workspace = Path(workspace).expanduser().resolve()
    if (workspace / "project.yaml").exists():
        raise SystemExit("프로젝트 폴더가 아니라 그 상위 폴더(작업 공간)를 지정하세요.")
    sock = listen(port)
    port, token = sock.getsockname()[1], secrets.token_urlsafe(32)
    app = create_app(workspace, port, token)
    url = f"http://127.0.0.1:{port}/?token={token}"
    print(f"askdb 웹: {url}\n종료: Ctrl+C", flush=True)
    if open_browser:
        webbrowser.open(url)
    # No `reload` or `workers`: with them uvicorn's loop on Windows cannot start child processes.
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on")
    with contextlib.suppress(KeyboardInterrupt):  # uvicorn re-raises Ctrl+C after shutting down
        uvicorn.Server(config).run(sockets=[sock])
