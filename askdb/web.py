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
import subprocess
import time
import traceback
import unicodedata
import uuid
import webbrowser
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from urllib.parse import quote

import anthropic
import uvicorn
from anyio import to_thread
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__, agent, backends, chats, md, osdep, review, slides, sources, website
from .config import Project
from .backends import terminate
from .db import QueryError, run_query

STATIC = Path(__file__).parent / "static"
PROJECT_ID = re.compile(r"[A-Za-z0-9가-힣_-]{1,64}")
# Names Windows reserves for devices: a project folder must be able to move between machines.
RESERVED = {"con", "prn", "aux", "nul", *(f"{port}{n}" for port in ("com", "lpt") for n in range(1, 10))}
MAX_BODY, MAX_ROWS, KEEP_EVENTS, KEEP_PHASES = 65536, 500, 50, 40
MAX_ASKS, MOST_ASKS, QUEUE = 3, 8, 5  # answered at once by default and at most; how many more may wait
MAX_HTML = 300_000  # characters of one ```html block
TICKET_SECONDS = 60
STOPPED = "중지했습니다."
QUEUE_FULL = "동시에 답변할 수 있는 수를 넘었습니다. 진행 중인 답변이 끝난 뒤 다시 보내세요."
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}
# The one thing askdb lets itself frame: HTML a model wrote, which may not run or fetch anything.
PREVIEW = re.compile(r"/api/projects/[^/]+/chats/c[0-9a-f]{10}/entries/[^/]+/html/[0-9]+")
PREVIEW_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
                               "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox",
    "X-Frame-Options": "SAMEORIGIN",
}
NO_CLICKS = "<style>a,area{pointer-events:none!important}</style>"
NO_SESSION_PAGE = ('<!doctype html><html lang="ko"><meta charset="utf-8">'
                   '<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,">'
                   '<title>askdb</title><link rel="stylesheet" href="/static/app.css"><body class="solo">'
                   '<main class="card solo-card"><h1>세션이 끝났습니다</h1>'
                   "<p>터미널에 표시된 주소(토큰 포함)로 다시 여세요. "
                   "askdb 창에 표시된 주소로 다시 여세요.</p></main></body></html>")


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.status, self.code = status, code


def new_sync_state(**changes) -> dict:
    return {"running": False, "started_at": None, "events": [], "result": None, "error": None,
            "cancelled": False, **changes}


def stamp() -> str:
    return dt.datetime.now().isoformat(timespec="milliseconds")


def max_asks() -> int:
    """How many questions are answered at once; `ASKDB_MAX_ASKS=1` is one at a time."""
    try:
        wanted = int(os.environ.get("ASKDB_MAX_ASKS", MAX_ASKS))
    except ValueError:
        return MAX_ASKS
    return min(MOST_ASKS, max(1, wanted))


@dataclass
class Ask:
    """One question that is waiting for its turn or being answered."""
    id: str
    chat: str
    question: str
    order: int  # of arrival, over all projects
    key: str  # whose past times estimate this one
    estimate: dict | None
    limit: int | None  # seconds after which it is stopped
    queries: list = field(default_factory=list)
    phase: str = "queued"
    turn: int = 0
    phases: list = field(default_factory=list)
    queued_at: str = field(default_factory=stamp)
    started_at: str | None = None
    task: asyncio.Task | None = None
    cancelled: bool = False

    def enter(self, name: str, turn: int = 0) -> None:
        if name == "starting" == self.phase:  # said here and again by `ask_cli`
            return
        self.phase = name
        if turn:  # "query" has none and the turn goes on
            self.turn = turn
        self.phases.append([name, stamp()])
        if len(self.phases) > KEEP_PHASES:
            del self.phases[3]  # how long waiting and starting took stays known

    def stop(self) -> None:
        # Once: a second cancel would interrupt the clean-up the first one started.
        if not self.cancelled:
            self.cancelled = True
            self.task.cancel()


@dataclass
class Hub:
    """What the server remembers about one project. Conversations are also on disk (`store`)."""
    sync: dict = field(default_factory=new_sync_state)
    proc: asyncio.subprocess.Process | None = None
    sync_task: asyncio.Task | None = None
    asks: dict = field(default_factory=dict)  # conversation id -> Ask
    store: chats.ChatStore | None = None  # read when first needed; the only writer of its folder
    edit: asyncio.Lock = field(default_factory=asyncio.Lock)  # one change to project files at a time

    @property
    def busy(self) -> str | None:
        return "sync" if self.sync["running"] else "ask" if self.asks else None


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
                if message["status"] == 200 and PREVIEW.fullmatch(scope["path"]):
                    headers.update(PREVIEW_HEADERS)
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
        except chats.ChatError as exc:
            result = {"error": exc.message, "code": exc.code}, exc.status
        except review.ReviewError as exc:
            result = {"error": str(exc), "code": exc.code, "snippet": exc.snippet}, 409
        except (SystemExit, QueryError, RuntimeError) as exc:
            result = {"error": str(exc), "code": "failed"}, 400
        except Exception as exc:
            traceback.print_exc()
            result = {"error": f"내부 오류: {type(exc).__name__}", "code": "internal"}, 500
        if isinstance(result, Response):  # a file or a page
            return result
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
    found = sources.parse_repo(target)
    if not found:
        raise ApiError(400, "저장소 주소를 알 수 없습니다. owner/repo 또는 https://github.com/owner/repo "
                            "(사내 GitHub·GitLab 은 https://서버/owner/repo) 형식으로 적으세요.")
    return found[0]


def site_target(target: str) -> str:
    try:
        url = website.normalize(target.strip())
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    if sources.looks_like_repo(url):  # `add` would register it as a repository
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
        hub.proc = None


def make_entry(ask: Ask, answer: agent.Answer | None, error: str | None, choice: backends.Choice,
               seconds: float, digest: str | None) -> dict:
    label, model_label = backends.labels(choice)
    answer = answer or agent.Answer()
    result = answer.result
    if result and len(result["rows"]) > MAX_ROWS:
        result = {**result, "rows": result["rows"][:MAX_ROWS], "truncated": True}
    return {"id": ask.id, "question": ask.question,
            "at": dt.datetime.now().isoformat(timespec="seconds"), "text": answer.text,
            "assumptions": answer.assumptions, "clarification": answer.clarification, "sql": answer.sql,
            "result": result, "chart": answer.chart, "queries": ask.queries,
            "tokens": {"in": answer.input_tokens, "out": answer.output_tokens},
            "artifact": answer.artifact, "error": error,
            "backend": answer.backend or label, "model": answer.model or model_label,
            "seconds": seconds, "digest": digest,
            "sources": list(getattr(answer, "sources", None) or [])}


def record(hub: Hub, ask: Ask, choice: backends.Choice, answer: agent.Answer | None, error: str | None,
           seconds: float, digest: str | None) -> None:
    """Move a question from running to the conversation. Nothing is awaited here, so every
    request sees the entry exactly when the running item is gone."""
    if hub.asks.get(ask.chat) is not ask:
        return
    try:
        hub.store.append(ask.chat, make_entry(ask, answer, error, choice, seconds, digest))
        if error is None:
            hub.store.record_time(ask.key, seconds)
    except Exception:  # a full disk: the conversation must not stay "answering" for ever
        traceback.print_exc()
    finally:
        del hub.asks[ask.chat]


async def run_ask(project: Project, hub: Hub, ask: Ask, choice: backends.Choice,
                  slots: asyncio.Semaphore) -> None:
    answer, error, digest, clock = None, None, None, None
    try:
        if slots.locked():
            ask.enter("queued")
        async with slots:
            clock = time.monotonic()
            ask.started_at = stamp()
            ask.enter("starting")
            history = hub.store.history(ask.chat)
            before = len(history)
            if choice.backend != "claude_api":  # the CLI starts the MCP server itself
                answer = await backends.ask_cli(project, ask.question, history, choice,
                                                ask.queries.append, ask.enter)
            else:
                def queried(sql: str) -> None:
                    ask.queries.append(sql)
                    ask.enter("query")

                client = anthropic.AsyncAnthropic()
                async with agent.mcp_session(project) as session:
                    # Caught inside: leaving the session's task groups would wrap it in an ExceptionGroup.
                    try:
                        ask.enter("model")
                        answer = await agent.ask_once(project, ask.question, client, session, history,
                                                      on_query=queried, model=choice.model)
                        ask.enter("finishing")
                    except (Exception, SystemExit) as exc:
                        error = agent.describe_error(exc)
            # A refused exchange is not added to the history, and is not told to later questions.
            if answer is not None and len(history) > before:
                digest = agent.digest(answer)
    except asyncio.CancelledError:
        error = STOPPED
        raise
    except (Exception, SystemExit) as exc:
        error = STOPPED if ask.cancelled else agent.describe_error(exc)
    finally:
        seconds = 0.0 if clock is None else round(time.monotonic() - clock, 1)  # waiting not counted
        record(hub, ask, choice, answer, error, seconds, None if error else digest)


def entry_of(entries: list[dict], eid: str) -> dict:
    for entry in entries:
        if entry.get("id") == eid:
            return entry
    raise ApiError(404, "답변을 찾을 수 없습니다.", "not_found")


def preview_page(text: str) -> bytes:
    if not re.search(r"<html|<!doctype", text, re.IGNORECASE):
        text = '<!doctype html><meta charset="utf-8"><body>' + text
    return (text + NO_CLICKS).encode("utf-8", "replace")


def attachment(content, media_type: str, name: str) -> Response:
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='', errors='replace')}"})


def create_app(workspace: Path, port: int, token: str) -> Starlette:
    # Windows takes these from the registry; with `.js` as text/plain and `nosniff` the page stays blank.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    workspace = Path(workspace).expanduser().resolve()
    hubs: dict[str, Hub] = {}
    cookie = f"askdb_{port}"
    limit = max_asks()
    slots = asyncio.Semaphore(limit)  # one for the whole server, whatever the project
    arrived = [0]  # questions accepted so far
    tickets: dict[str, float] = {}  # unused one-time sign-ins -> when they expire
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
        if any(hub.asks for hub in hubs.values()):
            raise ApiError(409, "답변 중에는 바꿀 수 없습니다.", "busy")

    def new_ticket() -> str:
        """What stands in the address askdb opens itself: it signs in once, soon, so neither
        the browser's history nor the process list holds the session token."""
        now = time.monotonic()
        for old in [t for t, end in tickets.items() if end <= now]:
            del tickets[old]
        ticket = secrets.token_urlsafe(32)
        tickets[ticket] = now + TICKET_SECONDS
        return ticket

    def sign_in() -> RedirectResponse:
        response = RedirectResponse("/", 303)
        response.set_cookie(cookie, token, path="/", httponly=True, samesite="strict")
        return response

    async def index(request: Request):
        ticket = request.query_params.get("ticket")
        if ticket is not None and request.method == "GET":
            if tickets.pop(ticket, 0) <= time.monotonic():
                return HTMLResponse(NO_SESSION_PAGE, 403)
            return sign_in()
        given = request.query_params.get("token")
        if given is not None:
            if not hmac.compare_digest(given.encode(), token.encode()):
                return HTMLResponse(NO_SESSION_PAGE, 403)
            return sign_in()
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
        return {"workspace": str(workspace), "projects": [summary(p) for p in found], "ai": ai, "version": __version__}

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
        hub.sync = new_sync_state(running=True, started_at=dt.datetime.now().isoformat(timespec="seconds"))
        hub.sync_task = asyncio.create_task(run_sync(project, hub, pull))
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

    def open_store(request: Request) -> tuple[str, Project, Hub, chats.ChatStore]:
        name, project, hub = open_project(request)
        if hub.store is None:  # no await: one store per project
            hub.store = chats.ChatStore(project)
        return name, project, hub, hub.store

    def path_id(request: Request) -> str:
        node_id = request.path_params["cid"]
        if not chats.ID.fullmatch(node_id):
            raise ApiError(404, "대화를 찾을 수 없습니다.", "not_found")
        return node_id

    def chat_node(store: chats.ChatStore, cid: str) -> dict:
        for node in store.tree()[1]:
            if node["id"] == cid and node["type"] == "chat":
                return node
        raise ApiError(404, "대화를 찾을 수 없습니다.", "not_found")

    def running_item(ask: Ask) -> dict:
        ahead = 0 if ask.started_at else sum(
            other.started_at is None and other.order < ask.order
            for hub in hubs.values() for other in hub.asks.values())
        return {"chat": ask.chat, "id": ask.id, "question": ask.question, "phase": ask.phase, "turn": ask.turn,
                "phases": ask.phases, "queries": ask.queries, "queued_at": ask.queued_at,
                "started_at": ask.started_at, "ahead": ahead, "limit": ask.limit, "estimate": ask.estimate}

    def timing_key(choice: backends.Choice) -> str:
        return f"{choice.backend}|{choice.model or 'default'}"

    @api
    async def list_chats(request):
        _, _, hub, store = open_store(request)
        rev, nodes = store.tree()
        return {"rev": rev, "nodes": None if request.query_params.get("rev") == str(rev) else nodes,
                "running": [running_item(ask) for ask in hub.asks.values()], "busy": hub.busy, "max_asks": limit}

    @api
    async def create_chat(request):
        _, _, _, store = open_store(request)
        data = await body(request)
        kind, parent = data.get("type"), data.get("parent")
        if kind not in ("chat", "folder"):
            raise ApiError(400, "type 은 chat 또는 folder 입니다.")
        node = store.create(kind, parent, data.get("title"))
        return {"node": node, "rev": store.rev}, 201

    @api
    async def update_chat(request):
        _, _, _, store = open_store(request)
        node_id = path_id(request)
        data = await body(request)
        node = store.update(node_id, **{key: data[key] for key in ("title", "parent", "pinned") if key in data})
        return {"node": node, "rev": store.rev}

    @api
    async def delete_chat(request):
        _, _, hub, store = open_store(request)
        removed = store.delete(path_id(request), set(hub.asks))
        return {"removed": removed, "rev": store.rev}

    @api
    async def search_chats(request):
        _, _, _, store = open_store(request)
        return {"hits": await blocking(store.search, request.query_params.get("q", ""))}

    @api
    async def show_chat(request):
        _, _, hub, store = open_store(request)
        cid = path_id(request)
        _, choice, _ = await blocking(backends.current)
        # No await from here on: the entries and the running item belong to one moment.
        node, ask = chat_node(store, cid), hub.asks.get(cid)
        return {"node": node, "entries": store.entries(cid), "running": running_item(ask) if ask else None,
                "estimate": store.estimate(timing_key(choice)) if choice.backend else None, "busy": hub.busy}

    @api
    async def ask(request):
        _, project, hub, store = open_store(request)
        cid = path_id(request)
        question = (await body(request)).get("question")
        question = question.strip() if isinstance(question, str) else ""
        if not 1 <= len(question) <= 4000:
            raise ApiError(400, "질문은 1~4000자여야 합니다.")
        _, choice, ai = await blocking(backends.current)
        # No await from here to the task: two requests cannot both pass the checks.
        node = chat_node(store, cid)
        if hub.busy == "sync":
            raise ApiError(409, "동기화 중에는 질문할 수 없습니다.", "busy")
        if hub.edit.locked():  # a source or review change is still being written
            raise ApiError(409, "다른 작업이 실행 중입니다.", "busy")
        if cid in hub.asks:
            raise ApiError(409, "이 대화는 답변 중입니다.", "busy")
        if test["running"]:
            raise ApiError(409, "연결 테스트 중에는 질문할 수 없습니다.", "busy")
        if sum(len(other.asks) for other in hubs.values()) >= limit + QUEUE:
            raise ApiError(409, QUEUE_FULL, "queue_full")
        if not project.warehouse.is_file():
            raise ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        if not ai["ready"]:
            raise ApiError(409, ai["reason"], "ai_not_ready")
        if node["count"] >= chats.MAX_ENTRIES:
            raise ApiError(409, chats.FULL, "too_long")
        store.name_from_question(cid, question)
        key = timing_key(choice)
        arrived[0] += 1
        item = Ask(uuid.uuid4().hex[:8], cid, question, arrived[0], key, store.estimate(key),
                   None if choice.backend == "claude_api" else max(1, round(backends.time_limit())))
        hub.asks[cid] = item
        item.task = asyncio.create_task(run_ask(project, hub, item, choice, slots))
        # A task cancelled before it first ran never entered its `try`.
        item.task.add_done_callback(
            lambda task: task.cancelled() and record(hub, item, choice, None, STOPPED, 0.0, None))
        return {"id": item.id}, 202

    @api
    async def cancel_ask(request):
        _, _, hub, store = open_store(request)
        cid = path_id(request)
        item = hub.asks.get(cid)
        if item is None:
            chat_node(store, cid)
            return {"cancelled": False}
        item.stop()
        await asyncio.wait([item.task], timeout=10)
        return {"cancelled": True}

    @api
    async def export_chat(request):
        _, _, _, store = open_store(request)
        cid = path_id(request)
        title = chat_node(store, cid)["title"]
        return attachment(await blocking(store.export_markdown, cid), "text/markdown", f"{title}.md")

    async def read_entry(request: Request) -> tuple[str, str, dict]:
        """(project id, conversation title, entry) of an `/entries/{eid}/` route."""
        name, _, _, store = open_store(request)
        cid = path_id(request)
        title = chat_node(store, cid)["title"]
        return name, title, entry_of(await blocking(store.entries, cid), request.path_params["eid"])

    async def make_deck(request: Request) -> tuple[str, str, dict]:
        name, title, entry = await read_entry(request)
        try:
            deck = await blocking(slides.deck, entry, name, request.query_params.get("block", "auto"))
        except LookupError:
            raise ApiError(404, "슬라이드 블록이 없습니다.", "not_found") from None
        return name, title, deck

    @api
    async def show_deck(request):
        return (await make_deck(request))[2]

    @api
    async def download_deck(request):
        name, title, deck = await make_deck(request)
        return attachment(await blocking(slides.to_pptx, deck, name), slides.PPTX_TYPE, f"{title}.pptx")

    @api
    async def preview(request):
        _, _, entry = await read_entry(request)
        found = [text for lang, text, _ in md.fences(str(entry.get("text") or "")) if lang == "html"]
        number = request.path_params["n"]
        if not (number.isascii() and number.isdigit() and len(number) <= 6 and int(number) < len(found)):
            raise ApiError(404, "HTML 블록이 없습니다.", "not_found")
        if len(found[int(number)]) > MAX_HTML:
            raise ApiError(413, "HTML 블록이 너무 커서 미리 볼 수 없습니다.", "too_large")
        return Response(preview_page(found[int(number)]), media_type="text/html")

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
        asked = [item for hub in hubs.values() for item in hub.asks.values()]
        for item in asked:  # all before anything is awaited: a freed slot must not start a queued one
            item.stop()
        if test["running"]:
            await stop_test()
        tasks = [item.task for item in asked]
        for hub in hubs.values():
            if hub.proc is not None:
                hub.sync["cancelled"] = True
                await terminate(hub.proc)
            if hub.sync_task is not None and not hub.sync_task.done():
                hub.sync_task.cancel()
                tasks.append(hub.sync_task)
        if tasks:
            await asyncio.wait(tasks, timeout=10)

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
        ("GET", base + "/chats", list_chats), ("POST", base + "/chats", create_chat),
        ("GET", base + "/chats/search", search_chats),  # before "{cid}", which would take it
        ("GET", base + "/chats/{cid}", show_chat), ("PATCH", base + "/chats/{cid}", update_chat),
        ("DELETE", base + "/chats/{cid}", delete_chat), ("POST", base + "/chats/{cid}/ask", ask),
        ("POST", base + "/chats/{cid}/cancel", cancel_ask), ("GET", base + "/chats/{cid}/export.md", export_chat),
        ("GET", base + "/chats/{cid}/entries/{eid}/deck", show_deck),
        ("GET", base + "/chats/{cid}/entries/{eid}/deck.pptx", download_deck),
        ("GET", base + "/chats/{cid}/entries/{eid}/html/{n}", preview))]
    app = Starlette(routes=routes, lifespan=lifespan, exception_handlers={HTTPException: http_error},
                    middleware=[Middleware(Guard, port=port, token=token)])
    app.state.hubs, app.state.new_ticket = hubs, new_ticket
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


def open_ui(url: str, window: str) -> None:
    """Show `url`: as askdb's own window (`window="app"`) where Edge or Chrome allows it, else in
    the default browser. Where nothing can be shown, the printed address is what there is."""
    if not osdep.has_desktop():
        print("창을 열 수 없는 환경입니다. 위 주소를 브라우저에서 여세요.", flush=True)
        return
    browser = osdep.app_browser() if window == "app" else None
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1280,860"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **osdep.detached_options())
            return
        except OSError:
            pass
    webbrowser.open(url)


def serve(workspace: Path, port: int = 8765, open_browser: bool = True, window: str = "browser") -> None:
    workspace = Path(workspace).expanduser().resolve()
    if (workspace / "project.yaml").exists():
        raise SystemExit("프로젝트 폴더가 아니라 그 상위 폴더(작업 공간)를 지정하세요.")
    chosen = os.environ.get("ASKDB_WINDOW", "").strip().lower()
    window = chosen if chosen in ("app", "browser") else window
    sock = listen(port)
    port, token = sock.getsockname()[1], secrets.token_urlsafe(32)
    app = create_app(workspace, port, token)
    address = f"http://127.0.0.1:{port}/"
    print(f"askdb 웹: {address}?token={token}\n종료: Ctrl+C", flush=True)
    if open_browser:
        open_ui(f"{address}?ticket={app.state.new_ticket()}", window)
    # No `reload` or `workers`: with them uvicorn's loop on Windows cannot start child processes.
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on")
    with contextlib.suppress(KeyboardInterrupt):  # uvicorn re-raises Ctrl+C after shutting down
        uvicorn.Server(config).run(sockets=[sock])
