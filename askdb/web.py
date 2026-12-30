"""The local web UI: 127.0.0.1 only, one user, a token per run, no paths from the browser."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import dataclasses
import datetime as dt
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import uuid
import webbrowser
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from urllib.parse import quote, urlsplit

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

from . import model_switch
from . import connections, ctxwindow, deepchat, ext_runtime, imgjob, keyword_note, lanaccess, live, longctx, mindmap, mindmap_ai, modepick, perf, plainchat, ports, runq, schema_digest, scoped, specfacts, spectrust, subwork, timing, web_connections
from . import gitwiki, keepsession, keepsession_run
from . import (__version__, account, agent, app_usage, apps, autosync, backends, backup, basis, categories, chart, chat_images, chats, cite, diagram, direct, extract, htmlapp, isolate,
                location, md, osdep, repo_watch, review, share, slides, sources, svg, sync_queue, uploads, visual_plan, visuals, website, wiki, wiki_assets, xlsx)
from . import document_language, mail_report, progress, projname, retry, waits, wiki_limits
from . import statlog, web_stats, web_calendar, writing_styles, web_writing
from . import wave_svg  # ```wave 파형
# Imported by name so that the packaged executable finds them; each gives `routes(ctx)`.
from . import (web_account, web_auto, web_backup, web_cats, web_chats, web_chats_tree, web_data, web_diff, web_evals, web_files, web_material, web_outlook,
               web_media, web_net, web_repo, web_github, web_show, web_wiki, web_wiki_ai, web_wiki_guide, web_wiki_limits, aijobs,
               web_wiki_tree, web_wiki_organize, web_autoorg, web_share, web_saved, web_board, web_reports, reports, web_dash, dash_fs, dash_ai, dash_templates,
               web_wiki_more, web_spectrust, web_htmlapp, web_dashapp, web_wiki_apps, web_wiki_schedule,
               web_corrections, web_wiki_chat, wiki_chat, web_wiki_confirm, web_vectors, vectors, web_jobs, web_images, web_access, web_pick, web_catalog, web_koguard, web_ext,
               web_sched, web_peer, web_peerinbox, web_peersubs, web_peerhub, web_hub)
from . import web_mindmap  # 마인드맵
from . import web_relpics  # 관련 그림 · 표 (chat-pictures)
from . import longnote, note_chat, web_note_chat  # 노트 대화 (design-note-chat)
from . import web_visualplan  # 자동 시각화 (auto-visuals)
from . import web_research  # 딥리서치
from . import autopilot, web_autopilot  # 알아서 다하기
from . import worksync
from .config import Project
from .backends import terminate
from .control import local_child
from .db import QueryError, run_query
from . import read_snapshot

STATIC = Path(__file__).parent / "static"
# The id (folder name) of a project; what a person sees and types is its display name (projname.py).
PROJECT_ID = projname.ID
RESERVED = projname.RESERVED
MAX_BODY, MAX_ROWS, KEEP_EVENTS, KEEP_PHASES = 65536, agent.MAX_REPORT_ROWS, 50, 40  # MAX_ROWS: stored rows (0.8.7: was 500)
MAX_QUESTION = 1_000_000  # characters of a question: pasted text goes whole (0.8.7 longctx: was 4000)
DRAFT_CHARS = 60_000  # of the answer shown while the program finishes it
REUSE_FOR = 600  # seconds an answer may be shown again for the same question (설정 › 같은 질문 다시 보기)
REUSED = "이전 답 다시 보기: {at}에 같은 질문에 한 답입니다. 그 뒤로 자료는 바뀌지 않았습니다. 새로 답을 받으려면 질문을 조금 바꾸거나 이 설정을 끄세요."
FAST_NOTE = ("[가벼운 답] 가볍게 답하는 질문이다. 조회는 꼭 필요한 만큼만, 정찰과 최종 쿼리는 run_sql 의 more 로 "
             "한 번에 묶어 하고, answer 는 결론과 핵심 숫자 위주로 짧게 쓴다.")
# The extra hooks whose notes are data a helper needs too (scope, diff, attachments, spec rows, subscribed
# excerpts); the others tell the main run how to write its answer.
HELPER_HOOKS = ("web_cats", "web_diff", "web_material", "specfacts", "peer_copy")
# Model runs at once by default and at most (설정 › 대화 › '동시에 실행할 수'); how many more may wait, a bound on
# memory, not on time: a waiting question waits until it has room or is stopped.
MAX_ASKS, MOST_ASKS, QUEUE = connections.MAX_ASKS, connections.MOST_ASKS, 200
MAX_HTML = 300_000  # characters of one ```html block
DIFF_ID = re.compile(r"d[0-9a-f]{10}")
MAX_ATTACHMENTS = 10
ATTACHMENT_TIMEOUT = 15 * 60  # hard cap even when the tab was closed
MAX_FILE, MAX_ZIP, MAX_DIFF, MAX_EVALS = 50_000_000, 200_000_000, 5_000_000, 1_000_000  # body bytes
# A question with its pictures, as base64; the rest is room for the words, and so that a little over the
# budget still gets `chat_images`' own message.
MAX_ASK = chat_images.MAX_QUESTION_BYTES * 4 // 3 + 2_000_000
# A wiki note has no cap but its safety ceiling (wiki_limits): its request is the note as JSON (a newline
# or a quote is written as two bytes) with room for the rest of the body.
MAX_WIKI = MAX_DRAFT = 2 * wiki_limits.CEILING + 1_000_000
MAX_PEER_TEXT = 4_300_000  # a note sent to another PC (2 MB at most) as JSON
WIKI_TOO_LARGE = "노트가 안전 한도(100 MB)를 넘어 보내지 않았습니다. 노트를 나누세요."
JSON, OCTETS = "application/json", "application/octet-stream"
MULTIPART = "multipart/form-data"  # one route: a hub backup with its password (web_hub)
MAX_HUB_BACKUP = 1_000_000_000
# Routes whose body differs from (JSON, MAX_BODY): method, path, content type, most bytes
# (a number, or a function of the request headers).
BODY_RULES = [
    ("POST", re.compile(r"/api/projects/[^/]+/sources/[^/]+/files"), OCTETS,
     lambda headers: MAX_ZIP if headers.get("x-askdb-unpack") == "zip" else MAX_FILE),
    ("POST", re.compile(r"/api/hub/restore"), MULTIPART, MAX_HUB_BACKUP),
    ("POST", re.compile(r"/api/projects/[^/]+/diff"), JSON, MAX_DIFF),
    ("POST", re.compile(r"/api/projects/[^/]+/writing/figures"), JSON, MAX_DIFF),
    ("POST", re.compile(r"/api/projects/[^/]+/calendar"), JSON, 13 * 1024 * 1024),  # sticky images + tables
    ("POST", re.compile(r"/api/projects/[^/]+/chats/[^/]+/ask"), JSON, MAX_ASK),
    ("POST", re.compile(r"/api/projects/[^/]+/chats/[^/]+/entries/[^/]+/edit"), JSON, chats.MAX_LINE),
    ("POST", re.compile(r"/api/projects/[^/]+/note-chats/(?:preview|[^/]+/(?:ask|proposal))"), JSON, 2 * MAX_WIKI),
    ("PUT", re.compile(r"/api/projects/[^/]+/evals"), JSON, MAX_EVALS),
    ("POST", re.compile(r"/api/projects/[^/]+/corrections"), JSON, 256_000),  # up to 26,000 characters of text
    ("POST", re.compile(r"/api/projects/[^/]+/sched/[^/]+/proposals/[^/]+/apply"), JSON, MAX_WIKI),  # the edited page
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/pages/.+"), JSON, MAX_WIKI),
    ("POST", re.compile(r"/api/projects/[^/]+/peer/inbox/[^/]+/apply"), JSON, MAX_WIKI),  # the edited page
    ("POST", re.compile(r"/api/projects/[^/]+/peer/subs/[^/]+/proposals"), JSON, MAX_PEER_TEXT),
    ("PUT", re.compile(r"/api/projects/[^/]+/peer/subs/[^/]+/items/[^/]+"), JSON, MAX_PEER_TEXT),
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/diff"), JSON, 2 * MAX_WIKI),  # two notes
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/templates"), JSON, MAX_DRAFT),
    ("PUT", re.compile(r"/api/projects/[^/]+/wiki/templates/[^/]+"), JSON, MAX_DRAFT),
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/requests"), JSON, MAX_DRAFT),
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/confirm"), JSON, 4_000_000),  # 초안 모두 확정: path and sha of each page
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/tree/delete-many"), JSON, 1024 * 1024),  # 500 UTF-8 paths and SHAs
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/ai"), JSON, MAX_WIKI),  # the text the editor holds
    ("PUT", re.compile(r"/api/projects/[^/]+/wiki/drafts/.+"), JSON, MAX_DRAFT),
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/history/.+"), JSON, MAX_DRAFT),
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/assets"), OCTETS, wiki_assets.MAX_IMAGE + 1),
    ("POST", re.compile(r"/api/projects/[^/]+/dash/assets"), OCTETS, wiki_assets.MAX_IMAGE + 1),
    ("PATCH", re.compile(r"/api/projects/[^/]+/dash/b/[^/]+"), JSON, MAX_WIKI),  # a text card of 20,000 characters
    ("PUT", re.compile(r"/api/projects/[^/]+/dash/b/[^/]+/draft"), JSON, MAX_DRAFT),
    ("POST", re.compile(r"/api/projects/[^/]+/dash/b/[^/]+/objects"), JSON, MAX_DRAFT),  # code blocks named by their text
    ("POST", re.compile(r"/api/projects/[^/]+/dash/app-assets"), OCTETS, htmlapp.MAX_APP + 1),
    ("POST", re.compile(r"/api/projects/[^/]+/wiki/html"), OCTETS, wiki_assets.MAX_DOC + 1),
]
TICKET_SECONDS = 60
STOPPED = "중지했습니다."
QUEUE_FULL = "동시에 답변할 수 있는 수를 넘었습니다. 진행 중인 답변이 끝난 뒤 다시 보내세요."
# The pictures of the questions running or waiting, together (each question holds its own until it is answered).
MAX_HELD_PICTURES = 400_000_000
PICTURES_WAITING = "사진을 담은 질문이 많이 기다리고 있습니다. 진행 중인 답변이 끝난 뒤 다시 보내세요."


# The same for their text (a question may be MAX_QUESTION characters and many may wait).
MAX_HELD_QUESTION_CHARS = 20_000_000
QUESTIONS_WAITING = "긴 질문이 많이 기다리고 있습니다. 진행 중인 답변이 끝난 뒤 다시 보내세요."


def held_question_chars(hubs) -> int:
    return sum(len(ask.question) for hub in hubs.values() for ask in list(hub.asks.values()))


def held_picture_bytes(hubs) -> int:
    return sum(len(picture.data) for hub in hubs.values() for ask in list(hub.asks.values())
               for picture in (ask.pictures or []))
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "media-src 'self'; connect-src 'self'; frame-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}
# The one thing askdb lets itself frame: HTML a model wrote, which may not run or fetch anything.
PREVIEW = re.compile(r"/api/projects/[^/]+/chats/c[0-9a-f]{10}/entries/[^/]+/(?:html|svg)/[0-9]+"
                     r"|/api/projects/[^/]+/dash/b/b[0-9a-f]{10}/cards/d[0-9a-f]{10}/svg")  # a dashboard's svg card
PREVIEW_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
                               "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox",
    "X-Frame-Options": "SAMEORIGIN",
}
# The same block run on a person's press (design chat web app): scripts in an opaque origin, nothing else.
RUN = re.compile(r"/api/projects/[^/]+/chats/c[0-9a-f]{10}/entries/[^/]+/html/[0-9]+/run"
                 r"|/api/projects/[^/]+/wiki/apps/run")  # and a wiki note's app (web_wiki_apps)
# A wiki picture: it replaces the page's policy with its own, and may be kept by the browser.
ASSET = re.compile(r"/api/projects/[^/]+/wiki/assets/[0-9a-f]{20}\.(?:png|jpg|gif|webp)")
# An uploaded HTML document of the wiki, and the same file as a download (design wiki html §4).
DOC = re.compile(r"/api/projects/[^/]+/wiki/assets/[0-9a-f]{20}\.html")
DOC_FILE = re.compile(r"/api/projects/[^/]+/wiki/assets/[0-9a-f]{20}\.html/file")
# A note exported as a file (design wiki share §1.2): the preview in its sandbox, and the same bytes as a download.
SHARE = re.compile(r"/api/projects/[^/]+/wiki/share/builds/b[0-9a-f]{10}")
SHARE_FILE = re.compile(r"/api/projects/[^/]+/wiki/share/builds/b[0-9a-f]{10}/file")
NO_CLICKS = "<style>a,area{pointer-events:none!important}</style>"
NO_SESSION_PAGE = ('<!doctype html><html lang="ko"><meta charset="utf-8">'
                   '<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,">'
                   '<title>askdb</title><link rel="stylesheet" href="/static/app.css"><body class="solo">'
                   '<main class="card solo-card"><h1>세션이 끝났습니다</h1>'
                   "<p>터미널에 표시된 주소(토큰 포함)로 다시 여세요. "
                   "askdb 창에 표시된 주소로 다시 여세요.</p></main></body></html>")


# The automatic-sync scheduler: seconds until its first pass, then between passes.
AUTO_FIRST = 120
AUTO_EVERY = 60
AUTO_WAKE_GAP = 5  # seconds at least between two passes when a freed slot wakes the scheduler


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "bad_request", **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra  # extra: more keys of the reply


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
    extra: object | None = None  # `agent.Extra` when a hook added to what the model is given
    entry: dict = field(default_factory=dict)  # what hooks add to the stored entry
    attachments: list = field(default_factory=list)  # paths the request attached, in order, without repeats
    pictures: list = field(default_factory=list)  # `chat_images.Picture`s, sent with this question only
    waiting_for_sync: bool = False  # a first sync and a request explicitly restricted to its data
    reading: bool = False  # past the swap gate: it may read the warehouse, and a sync's swap waits for it
    read: list = field(default_factory=list)  # live-web lines so far (pages, searches), for the progress line
    plain: bool = False  # a question of 일반 대화 with nothing looked up: no tool, no project data (plainchat)
    mode: str = "normal"  # 답 방식 it runs in: light, normal, deep
    pick: object | None = None  # `modepick.Pick`: what was asked for and chosen; None: no helpers, no mode line
    helper_notes: list = field(default_factory=list)  # the data notes a helper gets (HELPER_HOOKS)
    crew: dict | None = None  # what the helpers are doing, for the progress line
    last_activity: str = field(default_factory=stamp)  # the last sign of life: a phase, a query, a line of output
    draft: str | None = None  # the answer's words as soon as the model submitted them, before the table and hooks
    meter: object | None = None  # `perf.Meter`: where its time goes, live ('지금: 모델 응답 기다리는 중 · 18초')
    held: int | None = None  # the meter's span of the whole answer (what it is doing now)
    wall: timing.ChatClock = field(default_factory=timing.ChatClock, init=False, repr=False)

    note_work: longnote.Work | None = None
    answer_limit: int | None = None  # applies to generated diagrams and the chapter template, too
    progress: str | None = None  # its run in `progress` (예상 시간 in the status bar)
    retry: dict | None = None  # the automatic retry in progress (retry.py): {"n", "of", "why", "wait", "text"}

    def alive(self) -> None:
        self.last_activity = stamp()
        progress.beat(self.progress)

    def retrying(self, info: dict) -> None:
        """A transient error is being tried again: the words of the status line, and what the failed try showed
        (its draft) is dropped, so the new try's output replaces it."""
        text = f"재시도 {info['n']}/{info['of']} ({' '.join(str(info['why']).split())[:100]})"
        timing.phase("other")
        self.retry = {**info, "why": str(info["why"])[:160], "text": text}
        self.draft = None  # the queries of the failed try are taken back by `retry.UNDO`, only those of that call
        self.alive()
        progress.note(self.progress, text)

    def heard_report(self, text: str) -> None:
        self.wall.phase("other")
        self.draft = text[:DRAFT_CHARS]
        self.alive()
    connection: str | None = None  # the AI connection it runs on (several may be on at once)
    scheduled_result: dict | None = None  # scheduler commits a valid answer to its chosen destination
    purpose: str = "click"  # what an app connection is asked for (`apps.purpose`); a scheduled job says "sched"
    ticket: object | None = None  # its place in `runq.RunQueue`
    switched_from: dict | None = None  # '자동 전환': the connection it was asked on and why it moved

    def browsing(self) -> dict | None:
        """'웹에서 찾는 중 · 12쪽 읽음 · 검색 3번' of the progress line, and the host of the last address."""
        if not self.read:
            return None
        summary = backends.web_summary(self.read)
        last = next((item.get("url") for item in reversed(self.read) if isinstance(item, dict) and item.get("url")), "")
        return {"pages": summary["pages"], "searches": summary["searches"], "chars": summary["chars"],
                "host": (urlsplit(last).hostname or "")[:200] if last else ""}

    def enter(self, name: str, turn: int = 0) -> None:
        self.last_activity = stamp()
        if name == "starting" == self.phase:  # said here and again by `ask_cli`
            return
        self.phase = name
        self.wall.phase(name)
        if self.meter is not None and self.held is not None:
            doing = {"queued": "queue", "query": "db", "model": "model", "starting": "app", "finishing": "app",
                     "continuing": "model"}.get(name)
            if doing:
                self.meter.doing(self.held, doing)
        if turn:  # "query" has none and the turn goes on
            self.turn = turn
        self.phases.append([name, stamp()])
        if len(self.phases) > KEEP_PHASES:
            del self.phases[3]  # how long waiting and starting took stays known
        progress.event(self.progress, name, turn=turn or None, tools=len(self.queries))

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
    diffs: OrderedDict = field(default_factory=OrderedDict)  # the newest comparisons, by id
    auto: dict = field(default_factory=dict)  # automatic sync
    eval: dict = field(default_factory=dict)  # evaluation run
    wiki: dict = field(default_factory=dict)  # wiki build
    ai_jobs: dict = field(default_factory=dict)  # the AI jobs of the wiki, the dashboards and organising, by id (aijobs)
    ai_gone: list = field(default_factory=list)  # ids of AI jobs that were forgotten (aijobs)
    holding: dict = field(default_factory=dict)  # window id -> what it has open now (aijobs.held)
    wiki_saved: float = float("-inf")  # `time.monotonic()` of the last page save or draft
    wiki_index: dict = field(default_factory=dict)  # the index of saved pages that is waiting
    wiki_text: dict = field(default_factory=dict)  # the reading of pictures
    last_ask: float = float("-inf")  # `time.monotonic()` of the last question, refused ones too
    backup: dict = field(default_factory=dict)
    repo: dict = field(default_factory=dict)  # repository analytics: the job, a publish hold, the toast
    share: dict = field(default_factory=dict)  # notes built as files: the newest previews
    version: dict = field(default_factory=dict)  # what `backup.on_open` said when the project was first opened
    research: dict = field(default_factory=dict)  # 딥리서치: running tasks, sub-questions reading (web_research)
    readers: int = 0  # reads of the warehouse that are inside `reading` now
    after: object = None  # called with (project, hub, state) when a sync ends: the list of `worksync`

    @property
    def busy(self) -> str | None:
        return "sync" if self.sync["running"] else "ask" if self.asks else None


def body_rule(method: str, path: str, headers) -> tuple[str, int]:
    """(content type, most bytes) of a request that has a body."""
    for verb, pattern, kind, most in BODY_RULES:
        if verb == method and pattern.fullmatch(path):
            return kind, most(headers) if callable(most) else most
    return JSON, MAX_BODY


UPLOAD = BODY_RULES[0][1]  # the one request that streams a file in (bundle files, chat attachments)
NO_WORKSPACE = "저장 위치를 열 수 없습니다."
MOVING = "저장 위치를 옮기는 중입니다."
CLOSING = "저장 위치를 바꾸는 중입니다. 화면을 다시 엽니다."


def maintenance_refusal(state: dict, method: str, path: str) -> tuple[int, str, str] | None:
    """The early answers of design §2.3 and §4.2: without a usable workspace, while a move runs,
    and while the app restarts on another one. By path prefix only, before any routing."""
    if not path.startswith("/api/") or (method in ("GET", "HEAD") and path == "/api/status"):
        return None
    if state.get("setup") and not (path in ("/api/data", "/api/pick") or path.startswith(("/api/data/", "/api/pick/"))):
        return 503, "no_workspace", NO_WORKSPACE
    if state.get("moving") and not (
            (method in ("GET", "HEAD") and path == "/api/data")
            or (method in ("GET", "HEAD", "POST") and (path == "/api/data/move" or path.startswith("/api/data/move/")))):
        return 503, "moving", MOVING
    if state.get("closing") and not (method in ("GET", "HEAD") and path in ("/api/data", "/api/data/move")):
        return 503, "restarting", CLOSING  # the end of a move stays readable until the new app answers
    return None


class AppStatic(StaticFiles):
    """A module from another build can have the same size and ZIP timestamp."""

    def is_not_modified(self, response_headers, request_headers) -> bool:
        mime = response_headers.get("content-type", "").partition(";")[0].strip().lower()
        if mime not in ("text/javascript", "application/javascript"):
            return super().is_not_modified(response_headers, request_headers)
        # Keep same-release revalidation, but never accept a script by date alone.
        original = response_headers["etag"].strip('"')
        tag = f'"{__version__}-{original}"'
        response_headers["etag"] = tag
        tags = request_headers.get("if-none-match", "").split(",")
        return any(value.strip().removeprefix("W/") == tag for value in tags)


class Guard:
    """Runs before everything, static files included."""

    def __init__(self, app, port: int, token: str, state: dict | None = None, control=None, lan=None):
        self.app, self.cookie, self.token = app, cookie_name(port, control), token
        self.port, self.control = port, control
        self.state = state if state is not None else {}  # setup, moving, closing, uploads (see create_app)
        self.lan = lan if lan is not None else lanaccess.Gate()  # access from other PCs (off by default)

    @property
    def hosts(self) -> set[str]:
        """Behind a Unix socket there is no port of its own: the local ports of the tunnels, which the
        caller names with `front`, are what a browser may write into Host and Origin. With access from
        other PCs on, this PC's real `ip:port` too (literal addresses only: DNS rebinding stays shut)."""
        ports = self.control.front if self.control is not None and self.control.socket_path else (self.port,)
        local = {f"{name}:{port}" for port in list(ports) for name in ("127.0.0.1", "localhost")}
        return local | self.lan.hosts if self.lan.on else local

    @property
    def origins(self) -> set[str]:
        return {f"http://{host}" for host in self.hosts}

    def from_elsewhere(self, scope) -> bool:
        """The request did not come from this PC itself (a Unix socket's tunnel counts as this PC)."""
        if self.control is not None and self.control.socket_path:
            return False
        return not lanaccess.arrived_locally(scope)

    def refusal(self, scope) -> tuple[int, str, str] | None:
        request, method, path = Request(scope), scope["method"], scope["path"]
        headers, reading = request.headers, method in ("GET", "HEAD")
        origin, site = headers.get("origin"), headers.get("sec-fetch-site")
        if method == "OPTIONS":
            return 405, "method_not_allowed", "허용되지 않는 메서드입니다."
        if headers.get("host") not in self.hosts:
            return 400, "bad_host", "허용되지 않은 Host 입니다."
        elsewhere = self.from_elsewhere(scope)
        if elsewhere:
            if not self.lan.on or not self.lan.arrived_on_mine(scope):  # 0.0.0.0: never on a public/169.254 address
                return 403, "not_local", "이 PC에서만 열 수 있습니다."
            if path == ports.HELLO_PATH:
                return 403, "not_local", "이 PC에서만 열 수 있습니다."
            if path not in REMOTE_OPEN and not self.signed_in(request):
                return 401, "no_access", "접속 키가 필요합니다. askdb를 켠 PC의 설정 › 접속 및 공유에 보이는 주소로 여세요."
            if PEER_PATHS.fullmatch(path):
                return 403, "from_here_only", web_access.FROM_HERE_ONLY
            if not reading and (path in FROM_HERE_ONLY or here_only_prefix(path) or RUN_CONSENT.fullmatch(path)
                                or RESEARCH_RUN.fullmatch(path) or SCHED_WRITE.fullmatch(path)
                                or GITHUB_WRITE.fullmatch(path)):
                return 403, "from_here_only", web_access.FROM_HERE_ONLY
            if ext_from_here_only(method, path):
                return 403, "from_here_only", web_access.FROM_HERE_ONLY
        if origin is not None and origin not in self.origins:
            return 403, "bad_origin", "허용되지 않은 Origin 입니다."
        # Typed in the address bar: the start page, and the trust report page (static, its data comes from /api).
        if site is not None and site != "same-origin" and not (site == "none" and method == "GET"
                                                                and path in ("/", "/spec/trust")):
            return 403, "cross_site", "다른 사이트에서 온 요청입니다."
        if not reading:
            if origin is None:
                return 403, "bad_origin", "Origin 이 없는 요청입니다."
            kind, most = body_rule(method, path, headers)
            given = headers.get("content-type", "")
            if kind == JSON and given.split(";")[0].strip().lower() != JSON:
                return 415, "bad_type", "JSON 요청만 받습니다."
            if kind == MULTIPART:  # its boundary is a parameter
                given = given.split(";")[0].strip().lower()
            if kind != JSON and given != kind:  # exactly: no parameters, no other spelling
                return 415, "bad_type", f"{kind} 요청만 받습니다."
            length = headers.get("content-length", "")
            if "transfer-encoding" in headers or not length.isdigit() or int(length) > most:
                return 413, "too_large", WIKI_TOO_LARGE if most >= MAX_WIKI and "/wiki/" in path else "요청이 너무 큽니다."
        if path == REMOTE_ENTER and not (elsewhere or self.lan.on):
            return 404, "not_found", "없는 주소입니다."
        if path.startswith("/api/") and not self.signed_in(request):
            return 401, "no_session", "세션이 없습니다. 터미널에 표시된 주소로 다시 여세요."
        return maintenance_refusal(self.state, method, path)

    def signed_in(self, request: Request) -> bool:
        """This PC: the local session. Another PC: only the session `/remote/enter` gave it (lanaccess.Gate)."""
        given = request.cookies.get(self.cookie, "")
        if self.from_elsewhere(request.scope):
            return self.lan.signed_in(given)
        return hmac.compare_digest(given.encode(), self.token.encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})
        if self.control is not None:
            self.control.touch()

        started = time.perf_counter()

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.update(HEADERS)
                if scope["path"].startswith("/api/"):
                    headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
                if message["status"] == 200 and (PREVIEW.fullmatch(scope["path"]) or web_dashapp.PREVIEW.fullmatch(scope["path"])):
                    headers.update(PREVIEW_HEADERS)
                if message["status"] == 200 and (RUN.fullmatch(scope["path"]) or web_dashapp.RUN.fullmatch(scope["path"])):
                    headers.update(htmlapp.RUN_HEADERS)
                if scope["path"] == "/" or scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
                elif scope["path"].startswith("/static/"):  # revalidate: never mix two versions
                    headers["Cache-Control"] = "no-cache"
                if message["status"] == 200 and ASSET.fullmatch(scope["path"]):
                    headers.update(wiki_assets.SERVE_HEADERS)
                if message["status"] == 200 and (DOC.fullmatch(scope["path"]) or SHARE.fullmatch(scope["path"])):
                    headers.update(wiki_assets.DOC_HEADERS)
                if message["status"] == 200 and (DOC_FILE.fullmatch(scope["path"])
                                                 or SHARE_FILE.fullmatch(scope["path"])):
                    headers.update({k: v for k, v in wiki_assets.DOWNLOAD_HEADERS.items() if k != "Content-Type"})
            await send(message)

        refused = self.refusal(scope)
        if refused:
            status, code, message = refused
            if code == "no_access" and scope["method"] == "GET" and scope["path"] == "/":
                return await RedirectResponse(REMOTE_PAGE, 303)(scope, receive, send_with_headers)
            return await JSONResponse({"error": message, "code": code}, status)(scope, receive, send_with_headers)
        if scope["method"] == "POST" and UPLOAD.fullmatch(scope["path"]):  # counted for `activity()`
            self.state["uploads"] = self.state.get("uploads", 0) + 1
            try:
                return await self.app(scope, receive, send_with_headers)
            finally:
                self.state["uploads"] -= 1
        await self.app(scope, receive, send_with_headers)


EDITED: contextvars.ContextVar[bool] = contextvars.ContextVar("edited", default=False)
SWAP_BUSY = "새 데이터로 바꾸는 중입니다. 잠시 뒤 다시 시도하세요."
HOLD_SECONDS = 60.0  # how long a read waits for the swap of a warehouse before it is answered 503


@contextlib.asynccontextmanager
async def reading(hub, wait: float | None = None):
    """A read of the warehouse. While a sync swaps its new one in (`swapping`) it is held, not failed; the ones
    already inside are what the swap waits for (`open_gate`)."""
    end = time.monotonic() + (HOLD_SECONDS if wait is None else wait)
    while hub.sync.get("swapping"):
        if time.monotonic() > end:
            raise ApiError(503, SWAP_BUSY, "swapping", retry_after=5)
        await asyncio.sleep(0.05)
    hub.readers += 1  # no await since the check: the gate sees it
    try:
        yield
    finally:
        hub.readers -= 1


def api(handler):
    """Every core error becomes JSON. SystemExit in particular must never reach uvicorn."""
    async def endpoint(request: Request):
        EDITED.set(False)  # `edit_ok` says a setting was changed while a sync runs
        try:
            result = await handler(request)
        except ApiError as exc:
            extra = dict(exc.extra)
            wait = extra.pop("retry_after", None)
            result = {**extra, "error": str(exc), "code": exc.code}, exc.status
            if wait is not None:  # 503 swapping: the page asks again by itself
                return JSONResponse(result[0], exc.status, headers={"Retry-After": str(wait)})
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
        if EDITED.get() and status < 300 and isinstance(data, dict):
            data = {**data, "applies": "next_sync"}  # kept, and read by the next sync (design-work-during-sync §5)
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
    # An Outlook data file is registered by itself (mailbox.py): that one file is read, its folder
    # never walked, so it may lie where no folder may become a source (Outlook keeps .ost files, and
    # older versions .pst files, in AppData\Local\Microsoft\Outlook).
    if path.is_file() and path.suffix.lower() in (".pst", ".ost"):
        return str(path)
    if not path.is_dir():
        raise ApiError(400, f"폴더가 없습니다: {osdep.display_path(path)}")
    # `same` also catches another spelling of the same folder on a case-insensitive disk.
    chain = [path, *path.parents]
    home = Path.home().resolve()
    blocked = osdep.blocked_roots()
    if (is_root(path) or any(osdep.same(path, p) for p in [home, *home.parents])
            or any(osdep.same(part, root) for part in chain for root in blocked)
            # a folder that contains a blocked root would ingest it
            or any(osdep.same(path, above) for root in blocked for above in root.parents)):
        raise ApiError(400, f"자료로 쓸 수 없는 폴더입니다: {osdep.display_path(path)}")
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
        raise ApiError(400, "저장소나 저장소 위키 주소입니다. ‘GitHub 저장소’로 추가하세요. "
                            "git 저장소는 위키가 있으면 함께 받습니다.", "is_repo")
    return url


def newer_page(folder: Path, than: float) -> bool:
    """Whether a wiki page was written after `than`: by hand, or by `git pull`."""
    try:
        for pattern in ("*.md", "*/*.md", "*.mdx", "*/*.mdx"):
            for page in folder.glob(pattern):
                with contextlib.suppress(OSError):  # gone meanwhile, or not readable
                    if page.stat().st_mtime > than:
                        return True
    except OSError:
        pass
    return False


def warehouse_state(project: Project) -> dict:
    from . import reuse

    stamp = reuse.warehouse_stamp(project.warehouse) if project.warehouse.is_file() else None
    if stamp is None:
        return {"exists": False, "synced_at": None, "stale": False}
    synced = stamp[1] / 1_000_000_000
    stale = any(p.exists() and p.stat().st_mtime > synced for p in (project.config_path, project.overrides))
    stale = stale or newer_page(project.wiki, synced)
    retained = reuse.retained_after_sync(project, stamp)
    return {"exists": True, "stale": stale,
            "synced_at": dt.datetime.fromtimestamp(synced).isoformat(timespec="seconds"),
            **({"retained_sources": retained} if retained else {})}


def sync_command(root: Path, pull: bool, auto: bool = False, quick: bool = False,
                 publish: bool = False, full: bool = False, selected=(), only=(), changed: bool = False,
                 outlook_close: str | None = None) -> list[str]:
    """`only`: names of the sources to read afresh, `changed`: also those that changed (the rest keep
    their last copy; `askdb sync --only/--only-changed`)."""
    if publish:  # only the new snapshots of repository analytics; no pull, no build
        return [*osdep.self_command(), "sync", str(root), "--progress", "--publish"]
    return [*osdep.self_command(), "sync", str(root), "--progress", *([] if pull else ["--no-pull"]),
            *(["--keep-if-source-fails"] if auto or (root / "warehouse.duckdb").is_file() else []), *(["--quick"] if quick else []),
            *(["--full"] if full else []), *(f"--source={name}" for name in selected),
            *(arg for name in only for arg in ("--only", name)),
            *(["--only-changed"] if changed else []),
            *(["--outlook-close", outlook_close] if outlook_close in ("auto", "manual") and not quick else []), "--swap-gate"]


async def run_sync(project: Project, hub: Hub, pull: bool) -> None:
    state, stderr, proc, gate = hub.sync, bytearray(), None, None
    watchdog = None

    async def limit_attachment():
        await asyncio.sleep(ATTACHMENT_TIMEOUT)
        if hub.sync is state and not state["cancelled"] and proc.returncode is None:
            state["cancelled"] = True
            state["error"] = "첨부 파일 읽기 제한 시간을 넘겨 중지했습니다. 파일을 나눠서 다시 시도하세요."
            await terminate(proc)

    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env["ASKDB_AUTO_SYNC"] = "1" if state.get("auto") else "0"
        # "auto": an automatic sync; "quick": only what was uploaded is read.
        kind = {key: True for key in ("auto", "quick", "full") if state.get(key)}
        if state.get("kind") == "publish":
            kind["publish"] = True
        if state.get("selected_sources"):
            kind["selected"] = state["selected_sources"]
        if state.get("only"):
            kind["only"] = tuple(state["only"])
        if state.get("changed"):
            kind["changed"] = True
        if osdep.WINDOWS and (state.get("auto") or state.get("outlook_close")) and not (kind.get("quick") or kind.get("publish")):
            from . import outlook_close

            if (await blocking(outlook_close.settings))["allow"]:
                kind["outlook_close"] = "auto" if state.get("auto") else "manual"
        proc = hub.proc = await asyncio.create_subprocess_exec(
            *sync_command(project.root, pull, **kind), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**env, "PYTHONIOENCODING": "utf-8"}, limit=2**24, **osdep.group_options())

        if kind.get("outlook_close"):
            proc.protect_outlook = True

        async def drain():
            while chunk := await proc.stderr.read(4096):
                stderr.extend(chunk)
                del stderr[:-16000]

        draining = asyncio.create_task(drain())
        if state.get("sync_id"):
            watchdog = asyncio.create_task(limit_attachment())
        if state["cancelled"]:  # cancelled before the process existed
            await terminate(proc)
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            # the heartbeat of the 작업 panel: the last time the process said anything
            state["beat_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if not (isinstance(event, dict) and "stage" in event):
                event = {"stage": "log", "message": line[:500]}
            if event["stage"] == "swap_wait":  # the new warehouse is built: swapped in once no answer reads the old one
                state["swapping"] = True
                gate = asyncio.create_task(open_gate(hub, proc))
            if event["stage"] == "pinned":  # the settings this sync works from; never a part of the events
                state["config_sha"] = str(event.get("sha") or "")
                state["pinned"] = [str(n) for n in event.get("sources") or []]
                continue
            if event["stage"] == "source_error":
                state.setdefault("source_errors", {})[event["source"]] = event["message"]
                continue
            if event["stage"] == "item":  # what is being read now: replaced, never a part of the events
                state["item"] = str(event.get("name", ""))[:100]
                if event.get("path"):  # which file, from when: a sync that hangs shows what holds it
                    state["current"] = {key: str(event.get(key) or "")[:400] for key in ("source", "path", "since", "step")}
                continue
            if event["stage"] in ("pull", "model", "swap", "done"):
                state.pop("item", None)
                state.pop("current", None)
            if event["stage"] in ("swapped", "done"):
                if event["stage"] == "swapped":
                    state["swapped_at"] = dt.datetime.now().isoformat(timespec="seconds")
                state.pop("swapping", None)
            if event["stage"] == "done":
                state["result"], event = event.get("stats"), {"stage": "done"}
            if event.get("slow"):
                print(str(event.get("message", ""))[:300], file=sys.stderr, flush=True)
            past = state["events"]
            if (event["stage"] == "load" and past and past[-1]["stage"] == "load"
                    and past[-1].get("source") == event.get("source")):
                past = past[:-1]  # a count a second would push everything else out
            state["events"] = [*past, event][-KEEP_EVENTS:]
        await draining
        code = await proc.wait()
        if state["cancelled"]:
            state["result"] = None
        elif code != 0 or state["result"] is None:
            text = stderr.decode("utf-8", "replace")[-4000:]
            lines = "\n".join(line for line in text.splitlines() if line.strip())
            state["error"] = lines[-1500:] or f"동기화가 실패했습니다 (코드 {code})"
        elif problem := statlog.sync_problem(state["result"]):
            state["error"] = problem
    except Exception as exc:
        traceback.print_exc()
        state["error"] = f"내부 오류: {type(exc).__name__}"
    finally:
        if proc is not None and getattr(proc, "protect_outlook", False):
            if proc.returncode is None:
                await terminate(proc)
            if proc.returncode != 0:
                await blocking(outlook_close.recover_local)
        elif proc is not None:
            osdep.kill_tree(proc.pid, proc.returncode is None)
        if watchdog is not None and not watchdog.done():
            watchdog.cancel()
        if gate is not None and not gate.done():
            gate.cancel()
        state["running"] = False
        state.pop("item", None)
        state.pop("swapping", None)
        state.pop("current", None)
        hub.proc = None
        statlog.sync(project, state)
    if not state["cancelled"] and not state.get("error") and state.get("result") is not None:
        with contextlib.suppress(Exception):  # 의미 검색 of what is new, in the background
            vectors.synced(project)
    if hub.after is not None:  # the list of what waited for this sync, then the follow-up
        with contextlib.suppress(Exception):
            hub.after(project, hub, state)


async def open_gate(hub: Hub, proc) -> None:
    """Tells the sync process to swap its new warehouse in once no answer is reading the old one. Answers that
    start meanwhile wait (`run_ask`), so one answer never reads two versions and, on Windows, nothing holds the
    old file open while it is replaced."""
    def reading() -> bool:  # short readers acquiring data and machines that cannot take a private copy
        return (any(ask.reading for ask in hub.asks.values())
                or hub.readers > 0)  # `reading`: a query, a dashboard card, the catalog

    while proc.returncode is None and reading():
        await asyncio.sleep(0.2)
    with contextlib.suppress(Exception):  # a process that ended meanwhile
        proc.stdin.write(b"go\n")
        await proc.stdin.drain()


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
            "backend": answer.backend or label, "model": answer.model or model_label, "effort": choice.variant,
            "seconds": seconds, "digest": digest,
            **({"connection": conn} if (conn := connection_of(choice, ask.switched_from)) else {}),
            "sources": list(getattr(answer, "sources", None) or []),
            **({"continued": answer.continued} if answer.continued else {}),
            **({"compat": answer.compat} if getattr(answer, "compat", None) else {}),
            **({"followups": answer.followups} if answer.followups and not error else {}), **ask.entry}


def connection_of(choice: backends.Choice, switched_from: dict | None = None) -> dict:
    """entry["connection"]: which connection answered (근거 shows it); {} when it cannot be said."""
    try:
        return connections.entry_connection(web_connections.settings_now(), choice, switched_from)
    except Exception:  # the answer is stored all the same
        return {}


def record(hub: Hub, ask: Ask, choice: backends.Choice, answer: agent.Answer | None, error: str | None,
           seconds: float, digest: str | None) -> None:
    """Move a question from running to the conversation. Nothing is awaited here, so every
    request sees the entry exactly when the running item is gone."""
    if hub.asks.get(ask.chat) is not ask:
        return
    try:
        if ask.note_work and error:
            for source in ask.entry.get("note", {}).get("sources", []):
                if source["role"] == "note":
                    source["sent"] = ask.entry["long_note"]["sent"]
                    source["cut"] = source["sent"] < source["chars"]
        ask.entry.setdefault("timing", {})["time_split"] = ask.wall.summary(finished=True)
        entry = make_entry(ask, answer, error, choice, seconds, digest)
        if ask.scheduled_result is not None:
            ask.scheduled_result.update(entry)
            return
        hub.store.append(ask.chat, entry)
        if ask.note_work and not error and ask.note_work.completed:
            # Only after the successful exchange is durable may we forget its restart points.
            asyncio.get_running_loop().run_in_executor(None, longnote.discard, ask.note_work.completed)
        if error is None:
            hub.store.record_time(ask.key, seconds)
    except Exception:  # a full disk: the conversation must not stay "answering" for ever
        traceback.print_exc()
    finally:
        del hub.asks[ask.chat]


async def answer(*args, session=None, **kwargs) -> tuple[agent.Answer | None, str | None]:
    """`answered` inside the kept model session `session` (a `keepsession_run.Handle`, from `session_args`):
    the calls inside belong to that session, and a handle of a sub-session is closed after. None: the calls go
    on as the surroundings say (no kept session outside a chat's own run)."""
    if session is None:
        return await answered(*args, **kwargs)
    with session:
        return await answered(*args, **kwargs)


def api_ended(exc: BaseException, text: str, used: int, reason: str) -> BaseException:
    """The Claude API connection gave up retrying: its last error, with the count of the tries."""
    return backends.BackendError(backends.redact(f"{agent.describe_error(exc)}\n{reason} (총 {used}회 재시도, "
                                                 f"{retry.WHERE}에서 바꿉니다). (원문: {text})"))


async def answered(project: Project, question: str, history: list, choice: backends.Choice, on_query, enter,
                   extra=None, cite: bool = False, followups: bool = False,
                   images: list | None = None, live_ok: bool = False,
                   on_web=None, mode: str | None = None, on_report=None, on_activity=None,
                   digest: bool = True, plain: bool = False) -> tuple[agent.Answer | None, str | None]:
    """(answer, error text) of one question, through whichever AI connection `choice` names: what a
    chat question and an evaluation case have in common. The caller holds a slot of `slots`.

    `on_query(sql)` is told each query and `enter(phase, turn=0)` each phase. `history` is added to
    when the question was answered. A failure while the model is asked through `claude_api` is
    returned; every other failure, those of the CLI backends included, is raised, and the caller
    words it with `agent.describe_error`.

    `plain` (일반 대화, plainchat): no tool, no snippet, no live page, no warehouse: the question, the history
    and `extra.notes` (attached text, block rules) only, through `agent.plain_once` or `backends.ask_plain`."""
    if plain:
        scoped.FILE.set(None)
        live.ALLOWED.set(None)
        notes = list(extra.notes) if extra is not None else []
        if choice.backend != "claude_api":
            return await backends.ask_plain(project, question, history, choice, enter, notes=notes,
                                            images=images, on_activity=on_activity), None
        try:
            client = anthropic.AsyncAnthropic()
            tries = retry.Budget.begin(None, backends.time_limit())

            async def plain_try():
                return await agent.plain_once(question, client, history, choice.model,
                                              notes=notes, images=images, on_phase=enter)

            found = await retry.attempts(tries, plain_try, retry.api_why, api_ended)
            enter("finishing")
        except (Exception, SystemExit) as exc:
            return None, agent.describe_error(exc)
        return found, None
    mode = modepick.normalize(mode, mode)
    # The one place `Extra` is handed on. Without it the calls are those of a plain question.
    more = {} if extra is None else {"extra": extra}
    if cite:  # numbered snippets: only a chat question asks for them (design 0.7b §0.1 R-a)
        more["cite"] = True
    if images:  # already checked against what the connection takes
        more["images"] = images
    # Live web (design-live-web §8): only a chat question reads pages, and only the live sources the question
    # may use. Worked out from the project as it is, before a narrowed copy replaces it.
    names = (await blocking(live.allowed, project, extra.only if extra else None)) if live_ok else None
    live.ALLOWED.set(names)
    if names:
        from .agent import Extra

        extra = Extra(only=extra.only if extra else None,
                      notes=[*(extra.notes if extra else []), live.note(project, names)])
        more["extra"] = extra
    if extra is not None and extra.only is not None:
        # Every tool of this question reads a copy that holds only what was chosen.
        project = await blocking(scoped.narrowed, project, extra.only)
        scoped.FILE.set(project.warehouse)
    else:
        scoped.FILE.set(project.warehouse if getattr(project, "answer_snapshot", False) else None)
    # The data's map goes with the question (of the warehouse it reads, a narrowed one included), so the model
    # does not spend its first turn reading `agents.root`; 가벼운 adds how to keep it short.
    added = []
    if digest and os.environ.get("ASKDB_SCHEMA_NOTE", "1").strip() != "0":  # 0: the prompt of 0.8.4 and before
        with timing.span("docs", "schema_digest"):
            added.append(await blocking(schema_digest.note, project))
    if mode == "light":
        added.append(FAST_NOTE)
    if any(added):
        from .agent import Extra

        # Before the other notes: what a hook says about this question stays the last words before it.
        extra = Extra(only=extra.only if extra else None, notes=[*filter(None, added), *(extra.notes if extra else [])])
        more["extra"] = extra
    if mode:
        more["mode"] = mode
    if on_report:
        more["on_report"] = on_report
    if choice.backend != "claude_api":  # the CLI starts the MCP server itself
        if followups:  # only a model without tools has to be told in words
            more["followups"] = True
        if on_web:
            more["on_web"] = on_web
        if on_activity:
            more["on_activity"] = on_activity
        return await backends.ask_cli(project, question, history, choice, on_query, enter, **more), None

    def queried(sql: str) -> None:
        on_query(sql)
        enter("query")

    found, error = None, None
    research = live.RESEARCH.get() is not None
    incomplete = None
    reads = []

    def research_web(item):
        reads.append(item)
        if on_web:
            on_web(item)

    # The research engine releases the connection before scheduling any retry (including HTTP 429).
    client = anthropic.AsyncAnthropic(max_retries=0) if research else anthropic.AsyncAnthropic()
    try:
        async with agent.mcp_session(project) as session:
            # Caught inside: leaving the session's task groups would wrap it in an ExceptionGroup.
            try:
                enter("model")
                limit = backends.time_limit()  # 설정 › 답변 › 시간 제한, when a person set one

                async def once():
                    return await agent.ask_once(project, question, client, session, history, on_query=queried,
                                                model=choice.model, on_web=research_web if research else on_web, **more)

                async with asyncio.timeout(limit):
                    if research:
                        found = await once()
                    else:
                        tries = retry.Budget.begin(None, limit)
                        found = await retry.attempts(tries, once, retry.api_why, api_ended)
                enter("finishing")
            except TimeoutError:
                error = waits.message("answer", limit) if waits.get("answer") else \
                    f"설정한 시간 제한({max(1, round(limit / 60))}분) 안에 답을 받지 못해 중지했습니다."
            except (Exception, SystemExit) as exc:
                error = agent.describe_error(exc)
                if research and found is None and not retry.wrote():
                    if retry.research_api_transient(exc):
                        incomplete = backends.IncompleteResearchReply(backends.redact(error), reads)
                    elif isinstance(exc, anthropic.APIStatusError) and exc.status_code == 429:
                        error = "계정의 사용 한도 또는 결제 상태를 확인해 주세요."
    except (Exception, SystemExit) as exc:
        if found is None:
            raise
        error = agent.describe_error(exc)  # closing the session failed: the answer is kept
    finally:
        with contextlib.suppress(Exception):  # its connection pool: up to twenty questions at once
            await client.close()
    # Raise only after the MCP task groups close, so the engine receives the original exception type.
    if incomplete is not None:
        raise incomplete
    if research and found is not None and not error and not (found.text or "").strip() and not found.clarification:
        if found.budget:
            error = "질문에 정한 호출 한도에 도달했습니다."
        elif not found.result and not retry.wrote():
            raise backends.IncompleteResearchReply("AI가 빈 응답을 보냈습니다.", reads or found.web)
    return found, error


_PROJECT: contextvars.ContextVar = contextvars.ContextVar("askdb_web_project", default=None)  # the project of this ask


def session_args(unit: str, role: str) -> dict:
    """The kept model session of a chat's run, when there is one (`subwork.session_for`)."""
    session = subwork.session_for(unit, role)
    return {} if session is None else {"session": session}


def keep_hook(unit_id: str, role: str):
    """`subwork.session_for` for 대화 세션 유지 (설치: create_app): the chat's main run goes on in the chat's kept
    session; a helper of the chat is a one-shot run of its own (no session of the chat leaks into it)."""
    if role != "main":
        return keepsession.without()
    project = _PROJECT.get()
    unit = keepsession.unit_of(project, "chat", unit_id) if project is not None else None
    return None if unit is None else keepsession_run.session_for(unit, "main")


@contextlib.asynccontextmanager
async def lent_place(queue, ask: Ask):
    """A place for a helper's call, the main run's given back for it: the helper stands in the queue first, so
    that the freed place is its own and not a waiting background call's."""
    ticket = queue.ticket(ask.connection, ask.chat)
    waiting = asyncio.ensure_future(queue.wait(ticket))
    try:
        await asyncio.sleep(0)  # it stands in the queue now
        queue.give_back(ask.ticket)  # nothing once it is given back
        await waiting
        yield ticket
    finally:
        if not waiting.done():
            waiting.cancel()
            await asyncio.wait([waiting])
        queue.give_back(ticket)


async def run_helpers(project: Project, ask: Ask, choice: backends.Choice, queue, history: list,
                      settings: dict) -> deepchat.Gathered:
    """The helpers of one question (deepchat). The main run's place in the queue is given back while they work
    and waited for again after, at its own age: a connection that takes one run at a time would otherwise wait
    for itself. Each helper and each tool-less call holds a place of its own at a person's priority."""
    only = getattr(ask.extra, "only", None)

    language = document_language.Guard(ask.question, project=project, chat=ask.chat)

    async def ask_model(prompt: str) -> str:
        from . import wiki_ai, wiki_build

        if choice.backend != "claude_api":
            await queue.stagger()
        with ext_runtime.without(), wiki_build.empty_project() as root, ask.wall.worker() as mark:
            mark("model")
            text = await backends.complete(choice, prompt, root, max_tokens=2000, loose=True)
        return wiki_ai.unwrapped(text)

    async def investigate(key: str, part: str) -> str:
        longctx.PHASE.set(lambda *a, **k: None)
        note = deepchat.HELPER_NOTE.format(question=ask.question)
        extra = agent.Extra(only=only, notes=[*ask.helper_notes, *([language.rule] if language.rule else []), note])
        if choice.backend != "claude_api":
            await queue.stagger()
        with ext_runtime.without(), ask.wall.worker() as mark:  # helpers read only this project's data
            found, error = await answer(project, part, list(history), choice, lambda sql: None,
                                        mark, extra=extra, mode="normal", on_activity=ask.alive,
                                        **session_args(ask.chat, f"helper:{key}"))
        if found is None or error:
            raise RuntimeError(error or "답을 받지 못했습니다.")
        return found.text

    def progress(crew: dict) -> None:
        ask.crew = crew
        ask.alive()

    try:
        with apps.purpose(ask.purpose), vectors.answer_running():
            gathered = await deepchat.gather(
                question=ask.question, mode=ask.mode, split=ask.pick.split, unit=ask.chat,
                cap=subwork.window_most(), ask_model=ask_model, investigate=investigate,
                slot=lambda role: lent_place(queue, ask), on_progress=progress, language=language)
    finally:
        ask.crew = None
    if not ask.ticket.granted:  # given back for the helpers: waited for again, at its own age
        ask.ticket.future = None
        await queue.wait(ask.ticket)
    return gathered


@contextlib.asynccontextmanager
async def answer_turn(project: Project, hub: Hub, ask: Ask, slots, queue):
    """Never reserve one resource while waiting for the other to become available.

    A fallback reader may still need a model slot to finish its research. Conversely a
    question waiting for a connection should not pin an old file or block publication.
    """
    needs_file = not ask.plain and not getattr(project, "answer_snapshot", False)
    while True:
        while needs_file and hub.sync.get("swapping"):
            await asyncio.sleep(0.05)
        place = queue.take(ask.connection, ask.chat, ask.ticket) if queue is not None else slots
        async with place:
            if needs_file and hub.sync.get("swapping"):
                continue  # publication began while waiting for this place, give it back
            # No await between the check above and the reader increment inside use().
            async with (read_snapshot.use(project, hub) if needs_file else contextlib.nullcontext(project)) as source:
                yield source
                return


async def run_ask(project: Project, hub: Hub, ask: Ask, choice: backends.Choice,
                  slots, hooks: list = ()) -> None:
    """`hooks` is `ctx.answer_hooks`: each `hook(project, hub, ask, found) -> dict` runs in a worker
    thread once there is an answer, inside the slot, and what it returns is added to the entry.
    `slots` is the server's `runq.RunQueue` (an `asyncio.Semaphore` is still taken: one place, no connection's).
    With '자동 전환' on, a start that fails (nothing came back, no query ran) or a rate limit goes on to the next
    connection that is on, agreed to and usable; the entry says which one answered and why it moved."""
    found, error, digest, clock, asked, gathered = None, None, None, None, False, None
    _PROJECT.set(project)  # `keep_hook`: which project's chat this run belongs to
    timeline = timing.Timeline(wall=ask.wall)
    timing.CURRENT.set(timeline)  # this task's own: the steps of this question only
    progress.CURRENT.set(ask.progress)  # tool calls and repeats seen deep inside count for this question
    ask.meter = perf.Meter(kind="chat")  # the same steps, live, for the 성능 line of the status bar and the 시간 내역 after
    ask.held = ask.meter.hold("queue")
    timeline.listener = lambda kind, name, ms, more: perf.from_timeline_step(ask.meter, kind, name, ms, None, more)
    if ask.scheduled_result is None:
        with contextlib.suppress(Exception):
            hub.store.mark_running(ask.chat, ask.id, ask.question, ask.entry.get("long_note"))
    queue = slots if isinstance(slots, runq.RunQueue) else None
    try:
        if ask.waiting_for_sync:
            # No model ticket is held by a request for a specific source during the very first import.
            while not project.warehouse.is_file() and hub.sync.get("running"):
                await asyncio.sleep(0.1)
            ask.waiting_for_sync = False
            if not project.warehouse.is_file():
                raise backends.BackendError("첫 동기화에서 자료를 읽지 못했습니다. 자료 화면에서 결과를 확인하세요.")
        if queue is not None:
            ask.connection = ask.connection or choice.backend
            ask.ticket = ask.ticket or queue.ticket(ask.connection, ask.chat)
            if not queue.room(ask.connection) or queue.waiting:
                ask.enter("queued")
        else:
            if slots.locked():
                ask.enter("queued")
        waited = time.monotonic()
        async with answer_turn(project, hub, ask, slots, queue) as project:
            if time.monotonic() - waited > 0.05:
                timeline.add("wait", "queued", (time.monotonic() - waited) * 1000)
            if ask.plain:  # reads no data: nothing to say of the data's age
                pass
            elif hub.sync.get("running"):
                ask.entry["sync_note"] = {"syncing": True, "synced_at": (await blocking(warehouse_state, project))["synced_at"]}
            else:
                shown = await blocking(warehouse_state, project)
                if shown["stale"]:
                    ask.entry["sync_note"] = {"stale": True, "synced_at": shown["synced_at"]}
            clock = time.monotonic()
            ask.started_at = stamp()
            ask.enter("starting")
            settings = (await blocking(backends.load_settings))[0]
            # No length cap of askdb's own unless the person set one; the model's window is met in `longctx`.
            limits = settings.get("length") or longctx.load(None)
            most, turns = longctx.caps(limits)
            ask.answer_limit = most
            model = await blocking(model_in_use, settings, choice)
            if choice.backend == "claude_api" and model:  # 연결이 알려준 값: Anthropic's Models API, once a model
                if ctxwindow.read_state()["reported"].get(ctxwindow.key("claude_api", model)) is None:
                    await ctxwindow.ask_anthropic(anthropic.AsyncAnthropic(), model)
            window = await blocking(ctxwindow.fits, settings, choice.backend, model, [], "")
            history = hub.store.history(ask.chat, turns) if ask.scheduled_result is None else []
            before = len(history)
            ask.entry["context"] = await blocking(context_entry, settings, choice.backend, model, history, ask.question)
            longctx.PHASE.set(ask.enter)
            retry.NOTE.set(ask.retrying)
            retry.UNDO.set((lambda: len(ask.queries), lambda size: ask.queries.__delitem__(slice(size, None))))
            retry.SHARED.set([])  # one retry budget for the whole question, helpers included
            suggest = bool(settings.get("followups", agent.FOLLOWUPS_DEFAULT))
            held = None if ask.plain or ask.note_work else specfacts.gated(ask.entry)
            reuse_key = None if ask.note_work or ask.purpose == "sched" else reuse_of(project, ask, choice, settings)
            reused = hub_reuse(hub).get(reuse_key) if reuse_key else None
            if reused and time.monotonic() - reused["when"] > REUSE_FOR:
                reused = None
            if ask.mode != "normal":
                ask.entry["answer_mode"] = ask.mode
            if held is not None:  # a spec question with no ground: answered without the model (specfacts.gate)
                found = agent.Answer(backend=choice.backend or "", model=choice.model or "", **held)
            elif reused is not None:  # the same question on the same data a moment ago (opt-in): shown again
                found = copy.deepcopy(reused["answer"])
                ask.entry.update(copy.deepcopy(reused["fields"]))
                ask.entry["reused"] = {"from": reused["id"], "at": reused["at"],
                                       "text": REUSED.format(at=reused["at"][11:16])}
                history += [{"role": "user", "content": ask.question}, {"role": "assistant", "content": agent.digest(found)}]
            else:
                extra = ask.extra
                # 답 방식 보통 / 깊은 with helpers: not for 일반 대화 (nothing is looked up) or a question with pictures.
                if queue is not None and ask.pick is not None and ask.pick.helpers and not ask.plain and not ask.pictures and not ask.note_work:
                    gathered = await run_helpers(project, ask, choice, queue, history, settings)
                    if gathered.mode != ask.mode:  # the plan could not be read: an ordinary answer
                        ask.mode = gathered.mode
                        ask.entry.pop("answer_mode", None)
                    if gathered.notes:
                        extra = agent.Extra(only=getattr(extra, "only", None),
                                            notes=[*getattr(extra, "notes", []), *gathered.notes])
                if most:  # the person's own cap on an answer: the model is told, and `cap_answer` holds to it
                    extra = agent.Extra(only=getattr(extra, "only", None),
                                        notes=[*getattr(extra, "notes", []), longctx.answer_note(most)])
                # ext_runtime.scope: the external tools picked for this question (none: it does nothing). One scope
                # for every try, so that the calls of a first try are not lost. 일반 대화 offers none.
                async with contextlib.nullcontext() if ask.plain else ext_runtime.scope(ask):
                    tried, asked, made = [], True, None
                    while True:
                        before_choice = choice
                        # 자동 that picked 가벼운 keeps a level the person chose; 가벼운 chosen by the person lowers it.
                        if ask.mode == "light" and not (ask.pick and ask.pick.asked == "auto" and choice.variant):
                            choice = backends.fast_choice(choice, await blocking(backends.cached_catalog, settings)
                                                          if choice.backend == "opencode" else None)
                        if tried or choice != before_choice:  # another connection or model: its own window
                            model = await blocking(model_in_use, settings, choice)
                            window = await blocking(ctxwindow.fits, settings, choice.backend, model, [], "")
                        if queue is not None and choice.backend != "claude_api":
                            await queue.stagger()  # program starts are spread out: twenty at once would land together
                        tried.append(choice)
                        started = time.monotonic()

                        async def summarise(text: str, choice=choice) -> str:
                            # 일반 대화 summarises its own talk the way it asks: a run that has no tool at all.
                            with keepsession.without():  # a summary must not become a turn of the kept session
                                if ask.plain and choice.backend != "claude_api":
                                    return (await backends.ask_plain(project, backends.without_tools(text), [], choice,
                                                                     on_activity=ask.alive)).text
                                with ext_runtime.without():  # a summary of the talk is offered no external tool
                                    return await longctx.summarise_with(choice, text)

                        async def ask_with(told: list, choice=choice):
                            async def once(given):
                                return await answer(project, web_koguard.question_for(project, ask, choice), told, choice, ask.queries.append,
                                                    ask.enter, extra=given, cite=agent.citing(settings),
                                                    followups=suggest, images=ask.pictures,
                                                    live_ok=not ask.plain and ask.scheduled_result is None,
                                                    on_web=ask.read.append, mode=ask.mode,
                                                    on_report=ask.heard_report, on_activity=ask.alive, plain=ask.plain,
                                                    **(session_args(ask.chat, "main") if ask.scheduled_result is None else {}))
                            if ask.entry.get("autopilot"):  # 알아서 다하기: a reply that asks back is asked once more
                                return await autopilot.chat_answer(once, extra, ask.entry["autopilot"])
                            return await autopilot.direct_answer(once, extra)
                        try:
                            with apps.purpose(ask.purpose), vectors.answer_running():  # "click": a question a person just sent; 의미 검색's job waits
                                async def note_call(prompt):
                                    if queue is not None and choice.backend != "claude_api":
                                        await queue.stagger()
                                    with keepsession.without(), ext_runtime.without():
                                        return await answer(project, prompt, [], choice, lambda sql: None, ask.enter,
                                                            plain=True, on_activity=ask.alive)

                                def finish():
                                    return longctx.fitted(
                                        ask_with, history, summarise, window, ask.question,
                                        learn=lambda said, choice=choice, model=model: ctxwindow.learn(
                                            choice.backend, model, said, ask.entry["context"]["tokens"]))

                                found, error, history, before, made = await longnote.answer_with_note(
                                    project, ask, (choice.backend, model, choice.variant), note_call, extra, finish, history)
                        except asyncio.CancelledError:
                            raise
                        except (Exception, SystemExit) as exc:
                            if ask.cancelled:
                                raise
                            found, error = None, agent.describe_error(exc)
                        ask.wall.phase("other")
                        if not web_connections.failed_start(found, error, ask.queries) or len(history) > before:
                            break
                        if ask.cancelled:
                            break
                        fresh, bad_settings = await blocking(backends.load_settings)
                        if bad_settings or not connections.auto_switch(settings) or not connections.auto_switch(fresh):
                            break
                        if model_switch.steps(settings) != model_switch.steps(fresh):
                            break
                        other = await blocking(web_connections.next_connection, fresh, project, tried, error,
                                               ask.purpose, len(ask.pictures or []))
                        if other is None:
                            break
                        web_connections.note(choice, found, error, time.monotonic() - started, False)
                        ask.switched_from = model_switch.switched(fresh, choice, error, ask.switched_from)
                        settings = fresh
                        ask.connection, choice, error = other.backend, other, None
                        if queue is not None and tried[-1].backend != other.backend:  # its place on the new connection
                            if not queue.room(other.backend):
                                ask.enter("queued")
                            await queue.switch(ask.ticket, other.backend)
                        ask.enter("starting")
                if made:  # the originals stay in the conversation; the summary stands for them from now on
                    ids = hub.store.exchange_ids(ask.chat, turns)
                    ask.entry["compacted"] = {"turns": made["turns"], "summary": made["summary"],
                                              "upto": ids[made["pairs"] - 1]}
                if found is not None and found.sent:  # real input tokens: the estimate is corrected by them
                    await blocking(ctxwindow.calibrate, choice.backend, model, *found.sent)
                if found is not None and most:
                    found.text, cut = longctx.cap_answer(found.text, most)
                    if cut:
                        ask.entry["length_cut"] = most
                if found is not None and ask.entry.get("autopilot"):  # 한 일 / 가정한 것 / 확인할 것
                    autopilot.chat_finish(found, ask.queries, ask.read, ask.entry["autopilot"])
            if found is not None and not suggest:
                found.followups = []
            if found is not None and reused is None:
                ask.alive()
                kept = [h for h in hooks if not ask.plain or plainchat.plain_safe(h)]  # plain: the answer's text only
                hook_project = project
                if ask.scheduled_result is not None and ask.extra is not None and ask.extra.only is not None:
                    # A citation or report hook must see only the same snapshot as the background question.
                    hook_project = await blocking(scoped.narrowed, project, ask.extra.only)
                with keepsession.without():
                    await run_hooks(hook_project, hub, ask, found, kept, timeline)
                if found.budget:
                    ask.entry["budget"] = found.budget
                if reuse_key and error is None and not found.clarification:
                    hub_reuse(hub)[reuse_key] = {"answer": copy.deepcopy(found), "when": time.monotonic(),
                                                 "id": ask.id, "at": dt.datetime.now().isoformat(timespec="seconds"),
                                                 "fields": {k: v for k, v in ask.entry.items()
                                                            if k not in ("answer_mode", "budget", "timing", "mode_info")}}
            # A refused exchange is not added to the history, and is not told to later questions.
            if found is not None and len(history) > before:
                digest = agent.digest(found)
    except asyncio.CancelledError:
        error = STOPPED
        raise
    except (Exception, SystemExit) as exc:
        error = STOPPED if ask.cancelled else agent.describe_error(exc)
    finally:
        ask.wall.phase("other")
        ask.reading = False
        if asked:  # the marks a real use leaves on its connection (a stop is not one)
            web_connections.note(choice, found, error, time.monotonic() - clock, error == STOPPED)
            if queue is not None:  # a success ends that connection's back-off: its waiting runs go now
                queue.poke()
        if found is None and error and error != STOPPED:  # no answer: what askdb can show itself
            for hook in (h for h in hooks if getattr(h, "without_answer", False)
                         and (not ask.plain or plainchat.plain_safe(h))):
                try:
                    ask.entry.update(await blocking(hook, project, hub, ask, None) or {})
                except Exception:
                    traceback.print_exc()
        seconds = 0.0 if clock is None else round(time.monotonic() - clock, 1)  # waiting not counted
        with contextlib.suppress(Exception):
            ask.entry["timing"] = timeline.summary()
        with contextlib.suppress(Exception):  # 예상 vs 실제 for 근거 › 시간 내역; history only from a whole answer
            expected = progress.finish(ask.progress, ok=error is None and found is not None)
            if expected and isinstance(ask.entry.get("timing"), dict):
                ask.entry["timing"]["expected"] = expected
            ask.meter.end(ask.held)
            ask.meter.finish()
            ask.entry["timing"]["perf"] = ask.meter.summary()  # durations and counts only
        if ask.pick is not None:  # the 근거 panel's 모드 line
            ask.entry["mode_info"] = {
                "asked": ask.pick.asked, "mode": ask.pick.mode, "seconds": seconds,
                "helpers": gathered.helpers if gathered else 0, "failed": gathered.failed if gathered else 0,
                "calls": (gathered.calls if gathered else 0) + (1 if asked else 0)}
            if ask.note_work:
                meta = ask.entry["long_note"]
                ask.entry["mode_info"]["calls"] = meta["calls"] + int(bool(found) and not meta["edit"])
        record(hub, ask, choice, found, error, seconds, None if error else digest)
        if ask.scheduled_result is None:
            with contextlib.suppress(Exception):
                hub.store.clear_running(ask.chat)


OPTIONAL_HOOKS = ("trust_hook",)  # checks 가벼운 skips: the answer stands without them


def sweep_sessions() -> None:
    """대화 세션 유지: expired and excess sessions of every project that has some (at start, then hourly)."""
    setting = backends.load_settings()[0].get("keep_session")
    with contextlib.suppress(Exception):  # servers a crashed askdb left behind
        keepsession_run.reap_leftovers()
    try:
        areas = list(keepsession.base().iterdir())
    except OSError:
        return
    for area in areas:
        try:
            root = json.loads((area / keepsession.REGISTRY).read_text(encoding="utf-8"))["project"]
            if root:
                keepsession.sweep(root, setting)
        except (OSError, ValueError, KeyError, TypeError):
            continue


async def tend_sessions() -> None:
    while True:
        try:
            await blocking(sweep_sessions)
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(3600)


async def run_hooks(project: Project, hub: Hub, ask: Ask, found, hooks, timeline) -> None:
    """The answer hooks, side by side in worker threads (each reads the answer; only `wiki_chat.hook` changes
    it, in fields no other hook reads), their additions taken in their own order. An answer is never lost to
    a hook. 가벼운 skips the optional checks."""
    chosen = [hook for hook in hooks if not (ask.mode == "light" and getattr(hook, "__name__", "") in OPTIONAL_HOOKS)]

    async def one(hook):
        began = time.monotonic()
        try:
            return await blocking(hook, project, hub, ask, found)
        except Exception:
            traceback.print_exc()
            return None
        finally:
            name = getattr(hook, "__module__", "").rsplit(".", 1)[-1] if getattr(hook, "__name__", "") == "hook" \
                else getattr(hook, "__name__", "hook")
            timeline.add("hook", name, (time.monotonic() - began) * 1000)

    began = time.monotonic()
    # A hook marked `first` (언어 점검) repairs the answer's text: it ends before the others read or mend it.
    # A hook marked `alone` (relpics.hook takes out unknown picture markers) changes the text too: it runs after
    # the others, alone, so it does not race the hooks that read the text.
    leading = [await one(hook) for hook in chosen if getattr(hook, "first", False)]
    middle = [hook for hook in chosen if not getattr(hook, "first", False) and not getattr(hook, "alone", False)]
    results = [*leading, *await asyncio.gather(*(one(hook) for hook in middle))]
    for hook in chosen:
        if getattr(hook, "alone", False) and not getattr(hook, "first", False):
            results.append(await one(hook))
    timeline.add("post", "hooks", (time.monotonic() - began) * 1000)  # side by side: the wall time
    for added in results:
        if isinstance(added, dict):
            ask.entry.update(added)


def hub_reuse(hub: Hub) -> dict:
    """The answers that may be shown again, by `reuse_of` key (kept in the hub, gone with the app)."""
    kept = hub.__dict__.setdefault("_reuse", OrderedDict())
    while len(kept) > 50:
        kept.popitem(last=False)
    return kept


def reuse_of(project: Project, ask: Ask, choice: backends.Choice, settings: dict) -> tuple | None:
    """What makes two questions the same for 같은 질문 다시 보기: the words, the warehouse version, the
    connection and model, the answer mode and what was added to the question. None when the setting is off
    or the question carries pictures, files or other notes that may differ."""
    if not settings.get("answer_cache") or ask.pictures or ask.attachments or ask.plain or ask.entry.get("ext_pick"):  # plain: the talk matters; outside: may change
        return None
    version = schema_digest.version(project)
    if version is None:
        return None
    notes = tuple(ask.extra.notes) if ask.extra is not None else ()
    only = tuple(ask.extra.only or ()) if ask.extra is not None else ()
    return (" ".join(ask.question.split()).casefold(), version, choice.backend, choice.model, choice.variant,
            ask.mode, notes, only, getattr(ask, "answer_limit", None))


def trust_hook(project: Project, hub: Hub, ask, found) -> dict:
    """`answer_hooks`: the deterministic checks of an answer that stands on spec text (spectrust.hook) give
    entry["trust"] for the 근거 panel, with the fact rows the question carried. The model judges
    (specjudge) are not run here yet: the verdict says `결정적 검사만`."""
    if found is not None and getattr(found, "frame", None) is None:
        found.frame = specfacts.frame_for_trust(ask.entry.get("spec_frame"))
    return spectrust.hook(project, hub, ask, found)


def context_of(store, cid: str, settings: dict, choice) -> dict:
    """The chat footer's '이 대화 약 N만 자 · 모델 한도 추정 M': the conversation as the next question sends it."""
    limits = settings.get("length") or longctx.load(None)
    told = store.history(cid, longctx.caps(limits)[1])
    return ctxwindow.gauge(settings, choice.backend, model_in_use(settings, choice), told)


def context_entry(settings: dict, backend, model, history: list, question: str) -> dict:
    """The snapshot an answer keeps of what its question sent (`ctxwindow.gauge`, without the method text)."""
    seen = ctxwindow.gauge(settings, backend, model, history, question)
    return {name: seen[name] for name in ("chars", "tokens", "basis", "window", "source", "percent", "turns", "key")}


def model_in_use(settings: dict, choice) -> str | None:
    """The model a question of `choice` runs on: its own, else the connection's default as last read (nothing
    is started here); None when not known."""
    if choice.model:
        return choice.model
    if not choice.backend or choice.backend == "claude_api":
        return None
    try:
        cat = backends.cached_catalog(settings)
    except Exception:  # noqa: BLE001 - a catalog that cannot be read leaves the model unknown
        return None
    return ((cat or {}).get("default") or {}).get("resolved") or None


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


async def run_scheduler(ctx) -> None:
    """The one clock of the server. A pass that fails is printed and the next one still comes."""
    first = min(repo_watch.FIRST, AUTO_FIRST)  # the first poll comes early, autosync keeps its own start
    await asyncio.sleep(first)
    if AUTO_FIRST > first:
        try:
            adopt_repositories(ctx)
            await repo_watch.pass_once(ctx)
        except (Exception, SystemExit):
            traceback.print_exc()
        await asyncio.sleep(AUTO_FIRST - first)
    queue, last = sync_queue.state(ctx), float("-inf")
    while True:
        last = time.monotonic()
        try:
            await autosync.tick(ctx)
        except (Exception, SystemExit):
            traceback.print_exc()
        try:  # 의미 검색: a job for a warehouse that changed (a sync, a saved wiki page) and has no vectors yet
            await asyncio.to_thread(vectors.tick, [ctx.open_named(name)[1] for name in ctx.project_names()])
        except (Exception, SystemExit):
            traceback.print_exc()
        await next_pass(queue, last)


def until_next_minute(epoch: float) -> float:
    """Seconds from `epoch` to one second past the next full minute."""
    return 61 - epoch % 60


async def next_pass(queue: dict, last: float) -> None:
    """Sleep to one second past the next minute, so that "09:00" starts at 09:00:01; a freed slot or an
    ended backup (`queue["wake"]`) ends the sleep early, but never twice within `AUTO_WAKE_GAP` seconds."""
    delay = AUTO_EVERY if AUTO_EVERY < 60 else until_next_minute(time.time())
    wake = queue["wake"]
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(wake.wait(), delay)
        left = last + AUTO_WAKE_GAP - time.monotonic()
        if left > 0:
            await asyncio.sleep(min(left, delay))
    wake.clear()


def adopt_repositories(ctx) -> None:
    """Once per start: repositories of an earlier version are analysed like new ones. No await, so
    no request changes `project.yaml` in between."""
    for name in ctx.project_names():
        try:
            _, project, hub = ctx.open_named(name)
            if hub.busy is None and not hub.edit.locked():
                sources.adopt_repositories(project)
        except (Exception, SystemExit):  # one damaged project must not keep the others waiting
            traceback.print_exc()


class Context:
    """What the `web_*` modules are given of this server: its attributes, by name."""

    def __init__(self, **shared):
        self.__dict__.update(shared)


REMOTE_PAGE, REMOTE_ENTER = "/remote", "/remote/enter"
REMOTE_HTML = ('<!doctype html><html lang="ko"><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,">'
               '<title>askdb 접속</title><link rel="stylesheet" href="/static/app.css"><body class="solo">'
               '<main class="card solo-card"><h1>askdb 접속</h1>'
               '<p id="remote-status" aria-live="polite">접속 키를 확인하는 중입니다…</p>'
               '<form id="remote-form" hidden><label class="stack">접속 키'
               '<input id="remote-key" type="password" autocomplete="off" spellcheck="false" required></label>'
               '<p class="help">askdb를 켠 PC의 설정 › 접속 및 공유 › 다른 PC에서 열기에 보이는 주소를 그대로 열거나, 그 주소의 # 뒤 글자를 적으세요.</p>'
               '<button class="btn primary" type="submit">열기</button></form>'
               '<script type="module" src="/static/remote.js"></script></main></body></html>')
# What another PC may ask for before it has the session cookie: the page that takes the access key.
REMOTE_OPEN = {REMOTE_PAGE, REMOTE_ENTER, "/static/remote.js", "/static/app.css"}
# Changes another PC may not make even when signed in: what runs a program on this PC (program paths), where
# its data may be sent (consents, keys, proxy, share), and what reads or opens this PC's own files
# (settings restore and import, a project restore from a folder, the file manager). Made from this PC only.
FROM_HERE_ONLY = frozenset({
    "/api/settings/app/bin", "/api/settings/app/env", "/api/settings/app/consent", "/api/settings/app/wider",
    "/api/settings/direct/consent", "/api/settings/direct/secret", "/api/settings/override", "/api/settings/proxy",
    "/api/settings/live/browser-check",
    "/api/settings-backups", "/api/settings-backups/restore", "/api/data/legacy/import", "/api/data/account/open",
    "/api/backups/restore", "/api/share", "/api/share/start", "/api/share/open-confirm", "/api/research/settings",
    "/api/sched/settings", "/api/subwork/settings", "/api/autosync"})
# Whole families of the same kind: where the projects are kept, moved and backed up, and the folder and file
# browsers and system dialogs of this PC (every change, and every look into a folder, is a POST or PUT).
FROM_HERE_PREFIXES = ("/api/data", "/api/pick")


def here_only_prefix(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in FROM_HERE_PREFIXES)
# The same for agreeing (or taking it back) that an app runs on this PC: a dashboard card's and a wiki note's.
RUN_CONSENT = re.compile(r"/api/projects/[^/]+/(?:dash/b/[^/]+/cards/[^/]+/app|wiki/apps)/consent")


# Starting or going on with a 딥리서치: it runs unattended and reads live sites, so from this PC only.
RESEARCH_RUN = re.compile(r"/api/projects/[^/]+/research(?:/[^/]+/(?:clarify|approve|continue|write-now|questions/[^/]+/(?:redo|retry)))?")


# Making, changing, deleting or running a scheduled job (and taking one back from a stuck run): it runs unattended on
# this PC with its AI and its files, so from this PC only. Viewing, stopping and applying proposals stay open.
SCHED_WRITE = re.compile(r"/api/projects/[^/]+/sched(?:/[^/]+(?:/(?:run|reclaim))?)?")


# A GitHub source's token, its write-scope approval, its settings and a fetch (the stop stays open): they keep a
# secret in this PC's vault and use it on the network, so from this PC only. Viewing the status is open.
GITHUB_WRITE = re.compile(r"/api/projects/[^/]+/sources/[^/]+/github(?:/(?!stop$).*)?")


# 외부 도구 (web_ext) registers and starts programs on this PC and reads its files: another PC may change
# nothing under /api/ext and may not read what names or holds a local file. It may only answer a waiting call.
EXT_HERE_READS = re.compile(r"/api/ext/(import|skills|export)(/.*)?")
EXT_ANSWER = re.compile(r"/api/ext/pending/[^/]+")


def ext_from_here_only(method: str, path: str) -> bool:
    if path != "/api/ext" and not path.startswith("/api/ext/"):
        return False
    if method in ("GET", "HEAD"):
        return bool(EXT_HERE_READS.fullmatch(path))
    return not (method == "POST" and EXT_ANSWER.fullmatch(path))
# Nothing of the PC-to-PC side is readable or changeable from another PC: every method (에이전트 menu).
PEER_PATHS = re.compile(r"/api/(?:peer|hub|projects/[^/]+/peer)(?:/.*)?")


def cookie_name(port: int, control=None) -> str:
    return f"askdb_{control.instance}" if control is not None and control.socket_path else f"askdb_{port}"


def create_app(workspace: Path | location.Place, port: int, token: str, control=None, lan=None,
               launch: str | None = None) -> Starlette:
    """`workspace` is a resolved `location.Place`; a plain `Path` stands for one given on the
    command line that is usable. A place that is not usable starts the app in setup mode: only
    `GET /api/status` and `/api/data*` answer, and nothing runs (design §2.3).

    `lan`: a `lanaccess.Gate` when this run also listens on this PC's real address; `launch`: the
    secret of the runtime file (`ports`), with which a second start of askdb asks for a ticket."""
    # Windows takes these from the registry; with `.js` as text/plain and `nosniff` the page stays blank.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    subwork.set_session_hook(keep_hook)  # a chat's main run keeps its session, a helper's run is its own (§6.5)
    if isinstance(workspace, location.Place):
        place = workspace
    else:
        place = location.Place(Path(workspace).expanduser().resolve(), "cli", "ok")
    workspace = place.path = Path(place.path).expanduser().resolve()
    # Shared with `Guard`: setup (no usable workspace), moving, closing (restarting), uploads in flight.
    maintenance = {"setup": not place.usable, "moving": False, "closing": False, "uploads": 0}
    if control is not None and control.remote:  # a daemon for another PC: no app connection here (§12.2)
        apps.server_edition()
    boot = secrets.token_hex(8)  # a new one per app: the page reloads when it changes
    first_run = place.usable and location.first_run(place)
    scheduler_task: list = []  # the running scheduler, so that a restart can stop it at once
    hubs: dict[str, Hub] = {}
    cookie = cookie_name(port, control)
    limit = max_asks()  # what the environment says; the live number is `web_connections.total()`
    # One queue for the whole server, whatever the project: places over all and per connection (runq.py).
    slots = runq.RunQueue(web_connections.total, web_connections.limit, web_connections.backoff)
    arrived = [0]  # questions accepted so far
    tickets: dict[str, float] = {}  # unused one-time sign-ins -> when they expire
    # The one connection test, shared by all projects.
    test = {"task": None, "running": False, "steps": [], "result": None, "report": None, "error": None,
            "model": None, "all": None, "saved": None}  # model: the one asked for, None for the saved default
    # saved: the connection and model a passing test made the default (there was no usable one), for the toast
    # "all": the test of every listed model, [{"id", "state", "step", "reason"}]
    # fn(project, hub, node, data) -> (notes, only, entry_fields), appended by the `web_*` modules.
    extra_hooks: list = [wiki_chat.extra_hook, diagram.extra_hook, chart.chart_hook, wave_svg.extra_hook, specfacts.extra_hook, htmlapp.extra_hook,
                         keyword_note.extra_hook, visuals.extra_hook]
    extra_hooks.append(mail_report.extra_hook)
    # fn(project, hub, ask, found) -> dict added to the stored entry, run after the answer arrived.
    answer_hooks: list = [visuals.answer_hook, cite.hook, svg.hook, basis.hook, wiki_chat.hook, trust_hook]
    answer_hooks.append(mail_report.hook)
    # The extra hooks of a plain question (일반 대화, nothing looked up): the rules of the blocks only, and the
    # attachments' own text (web_material). None of them reads the project's data. Of the answer hooks only
    # those marked `plain` run (plainchat.plain_safe): they read the answer's own text.
    plain_hooks: list = [diagram.extra_hook, wave_svg.extra_hook, htmlapp.extra_hook, visuals.extra_hook]
    plainchat.mark(*plain_hooks, visuals.answer_hook, svg.hook)
    extra_hooks += [mindmap.extra_hook, mindmap_ai.ask_hook]   # 마인드맵: the rule of the block; the branch a question is about
    plain_hooks += [mindmap.extra_hook]
    answer_hooks.insert(0, mindmap.answer_hook)   # before visuals.answer_hook: a Mermaid mindmap is no drawing that failed
    plainchat.mark(mindmap.extra_hook, mindmap.answer_hook)
    # fn() -> list of activity entries (see `activity`), appended by the `web_*` modules.
    activity_hooks: list = []
    create_lock = asyncio.Lock()  # `create_project`: one new folder at a time
    # async fn() run first at shutdown, appended by the `web_*` modules.
    shutdown_hooks: list = []
    startup_hooks: list = []  # async fn(), run once the loop is up and the workspace is usable
    app_state: dict = {}  # what a `web_*` module makes for the whole app, put on `app.state`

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
        return open_named(name)

    def open_named(name: str) -> tuple[str, Project, Hub]:
        """A project of `project_names()`. The first opening in this server run is told to `backup`."""
        project, hub = Project(workspace / name), hubs.get(name)
        if hub is None:
            hub = hubs[name] = Hub()
            hub.stats_project = project
            try:
                hub.version = backup.on_open(project) or {}
            except (Exception, SystemExit):  # the project opens all the same
                traceback.print_exc()
            catch_up(project, hub)
            hub.after = after_sync
            resume_list(project, hub)
        return name, project, hub

    def after_sync(project: Project, hub: Hub, state: dict) -> None:
        """The end of a sync, with no await (`run_sync`): what waited for it is applied, then a follow-up may start."""
        if worksync.hold(project, hub, state):
            worksync.spawn(ctx, project, hub, state, True, begin_sync)

    def resume_list(project: Project, hub: Hub) -> None:
        """A list left by a server that stopped mid-sync runs once the project is opened and idle; no follow-up."""
        if worksync.idle_items(project):
            return
        with contextlib.suppress(RuntimeError):  # no loop to run it in
            asyncio.get_running_loop()
            hub.sync["applying"] = True
            worksync.spawn(ctx, project, hub, hub.sync, False, begin_sync)

    def catch_up(project: Project, hub: Hub) -> None:
        """A save whose index was lost to a restart."""
        with contextlib.suppress(OSError, RuntimeError):  # no warehouse, or no loop to wait in
            if project.warehouse.is_file() and wiki.newer(project.wiki, project.warehouse.stat().st_mtime):
                asyncio.get_running_loop()
                web_wiki.index_soon(project, hub)

    def project_folders() -> list[Path]:
        names = listed()
        return sorted(p for p in workspace.iterdir() if is_project(p, names)) if workspace.is_dir() else []

    def project_names() -> list[str]:
        return [nfc(p.name) for p in project_folders()]

    def edit_ok(hub: Hub) -> None:
        """A change of settings is allowed during a sync (design-work-during-sync §5): it is kept, and the next
        sync reads it. When one runs the answer says so (`applies`). The named place of every such gate."""
        if hub.sync["running"]:
            EDITED.set(True)

    def reads(handler):
        """A route that queries the warehouse: held while a sync swaps the new one in (`reading`). Under `api`."""
        async def inner(request: Request):
            _, _, hub = open_project(request)
            async with reading(hub):
                return await handler(request)
        return inner

    def refuse_sync(hub: Hub, why: str) -> None:
        """What would break the running sync is refused with one sentence: the reason, and what to do."""
        if hub.sync["running"]:
            raise ApiError(409, why, "sync")

    async def queue_or_run(hub: Hub, project: Project, kind: str, label: str, source: str, run, path: str | None = None):
        """With `hub.edit` held. While a sync runs and `source` is one it reads: the change is written down
        (`worksync`) and (item, None) returned; else `run()` is awaited and (None, its result) returned. An
        automatic sync gives way instead: nothing is queued for it."""
        if hub.sync["running"] and hub.sync.get("auto"):
            await autosync.yield_to_person(hub)
        pinned = hub.sync.get("pinned")
        if hub.sync["running"] and (pinned is None or source in pinned):
            return await blocking(worksync.enqueue, project, kind, label, source, path), None
        return None, await run()

    async def stop_sync_and_wait(hub: Hub) -> None:
        """The stop button, and the wait until the sync is over."""
        task = hub.sync_task
        hub.sync["cancelled"] = True
        if hub.proc is not None:
            await terminate(hub.proc)
        if task is not None:
            await asyncio.wait([task], timeout=autosync.STOP_WAIT)
        if hub.sync["running"]:
            raise ApiError(409, "동기화가 아직 멈추지 않았습니다. 잠시 뒤 다시 누르세요.", "sync")

    def no_ask_and_no_test() -> None:
        """For changes to the AI connection; a running sync does not matter."""
        if test["running"]:
            raise ApiError(409, "연결 테스트 중입니다.", "busy")
        if any(hub.asks for hub in hubs.values()):
            raise ApiError(409, "답변 중에는 바꿀 수 없습니다.", "busy")
        if any(hub.eval.get("running") for hub in hubs.values()):
            raise ApiError(409, "평가 중에는 바꿀 수 없습니다.", "busy")
        if any(hub.wiki.get("running") for hub in hubs.values()):
            raise ApiError(409, "위키를 만드는 중에는 바꿀 수 없습니다.", "busy")
        if any(aijobs.running(hub) for hub in hubs.values()):
            raise ApiError(409, "AI 작업이 끝나거나 중지한 뒤에 바꿀 수 있습니다.", "busy")

    def testing() -> bool:
        return test["running"]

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

    gate = lan if lan is not None else lanaccess.Gate()

    async def launch_hello(request: Request):
        """A second start of askdb on this PC, with the runtime file's secret: who this is and a ticket."""
        given = request.headers.get(ports.HELLO_HEADER, "")
        if not launch or not lanaccess.arrived_locally(request.scope) or not hmac.compare_digest(given.encode(), launch.encode()):
            return JSONResponse({"error": "없는 주소입니다.", "code": "not_found"}, 404)
        return JSONResponse({"askdb": True, "pid": os.getpid(), "port": port, "version": __version__,
                             "ticket": new_ticket()})

    async def remote_page(request: Request):
        return HTMLResponse(REMOTE_HTML)

    async def remote_enter(request: Request):
        client = request.client.host if request.client else ""
        if gate.throttled(client):
            return JSONResponse({"error": "잘못된 키가 너무 많았습니다. 1분 뒤에 다시 하세요.", "code": "throttled"}, 429)
        try:
            data = json.loads(await request.body() or b"{}")
        except (ValueError, RecursionError):
            data = None
        given = data.get("key") if isinstance(data, dict) else None
        if not gate.check(client, given):
            return JSONResponse({"error": "접속 키가 맞지 않습니다. askdb를 켠 PC의 설정 › 접속 및 공유에서 주소를 다시 받으세요.",
                                 "code": "bad_key"}, 403)
        response = JSONResponse({"ok": True})
        response.set_cookie(cookie, gate.session, path="/", httponly=True, samesite="strict")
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
        given = request.cookies.get(cookie, "")
        if hmac.compare_digest(given.encode(), token.encode()) or (
                not lanaccess.arrived_locally(request.scope) and gate.signed_in(given)):
            # `/?table`: one wiki table in a window of its own (table.html); what it shows stays in the address's `#`
            return FileResponse(STATIC / ("table.html" if "table" in request.query_params else "index.html"))
        return HTMLResponse(NO_SESSION_PAGE)

    def summary(root: Path) -> dict:
        project, hub = Project(root), hubs.get(nfc(root.name))
        try:
            config = project.load()
            count = len(config["sources"])
        except Exception:  # one damaged project.yaml must not hide the others
            config, count = {}, 0
        state = warehouse_state(project)
        return {"id": nfc(root.name), "name": projname.title_of(root, config), "sources": count, "synced_at": state["synced_at"], "stale": state["stale"],
                "busy": hub.busy if hub else None, **autosync.summary(project), **reports.summary(project),
                **repo_watch.summary(project, hub)}

    def data_status() -> dict:
        setup = None
        if maintenance["setup"]:
            setup = {"state": place.state, "path": str(place.path), "how": place.how,
                     "problem": place.detail.get("problem")}
            previous = location.read()[0]["previous"]
            if place.state == "missing" and previous and isinstance(previous.get("path"), str):
                tomb = location.tombstone(Path(previous["path"])) or {}
                if tomb.get("move") == previous.get("move"):
                    setup["previous"] = previous["path"]  # the copy left by the move is still there
            if place.state in ("moved", "lost", "incoming"):
                pending = place.detail.get("move")
                setup["to"] = place.detail.get("to") or (pending.get("to") if isinstance(pending, dict) else None)
        return {"origin": place.origin, "first_run": first_run and not location.path().exists(),
                "setup": setup, "boot": boot, "moving": maintenance["moving"]}

    @api
    async def status(request):
        _, _, ai = await blocking(backends.current)
        listed_projects = [] if maintenance["setup"] else [summary(p) for p in project_folders()]
        return {"workspace": str(workspace), "projects": listed_projects, "ai": ai,
                "version": __version__, "formats": extract.available(), "xlsx": xlsx.available(),
                "data": data_status(), "visuals": await blocking(visuals.saved_level),
                **await blocking(visual_plan.saved), "os": {"kind": osdep.os_kind(), "sep": os.sep, "home": str(Path.home())},
                **({"remote": control.remote} if control is not None and control.remote else {})}

    def activity() -> list[dict]:
        """What must end before the workspace may change (design §4.2). Read with no `await`, so
        a caller that finds it empty and then sets `moving` or `closing` leaves no gap."""
        found = []
        asking = sum(len(hub.asks) for hub in hubs.values())
        if asking:
            found.append({"kind": "ask", "text": f"답변 중인 대화 {asking}개"})
        for name, hub in sorted(hubs.items()):
            if hub.sync["running"]:
                found.append({"kind": "sync", "project": name, "text": f"동기화 중: {projname.title_of(workspace / name)}"})
            if hub.backup.get("running"):
                found.append({"kind": "backup", "project": name, "text": f"백업/복원 중: {projname.title_of(workspace / name)}"})
            if hub.eval.get("running"):
                found.append({"kind": "eval", "project": name, "text": f"평가/위키 만드는 중: {projname.title_of(workspace / name)}"})
            if hub.wiki.get("running"):
                found.append({"kind": "wiki", "project": name, "text": f"평가/위키 만드는 중: {projname.title_of(workspace / name)}"})
        for hook in activity_hooks:  # the restore of `web_backup`
            found.extend(hook())
        # A repository job writes into the workspace, and a poll may start one.
        polling = ctx.repo.get("poll")
        if (polling is not None and not polling.done()) or repo_watch.job_running(ctx):
            found.append({"kind": "repo", "text": "저장소 받는 중"})
        if maintenance["uploads"]:
            found.append({"kind": "upload", "text": "파일 올리는 중"})
        if test["running"]:
            found.append({"kind": "test", "text": "연결 테스트 중"})
        return found

    def stop_scheduler() -> list:
        """Cancel the scheduler; the caller awaits what is returned before the first byte moves."""
        stopping = [task for task in scheduler_task if not task.done()]
        polling = ctx.repo.get("poll")
        if polling is not None and not polling.done():  # it could still start a repository job
            stopping.append(polling)
        # an index of saved wiki pages writes the warehouse: it too is over before anything moves
        stopping += [task for hub in hubs.values() for held in (hub.wiki_index, hub.wiki_text)   # and pictures
                     if (task := held.get("task")) and not task.done()]
        for task in stopping:
            task.cancel()
        vectors.stop_all(wait=False)  # its thread only reads the warehouse and writes `vectors/`
        return stopping

    def start_scheduler() -> None:
        """After a failed or cancelled move the same app goes on, and so does its clock."""
        if place.usable and not any(not task.done() for task in scheduler_task):
            scheduler_task.append(asyncio.create_task(run_scheduler(ctx)))

    def restart() -> None:
        """Ask `serve` for a fresh app (design §4.6). Callers have found `activity()` empty first.
        Every route but the status answers 503 from here, the scheduler stops now, and the server
        ends once the current answer has been sent."""
        maintenance["closing"] = True
        stop_scheduler()
        again = getattr(app.state, "restart", None)
        if again is not None:
            asyncio.get_running_loop().call_later(0.2, again)

    def project_titles(skip: str | None = None) -> list[str]:
        return [projname.title_of(root) for root in project_folders() if nfc(root.name) != skip]

    def named(function, *args):
        try:
            return function(*args)
        except projname.BadName as exc:
            raise ApiError(exc.status, str(exc), exc.code) from None

    @api
    async def create_project(request):
        """`name` is the display name (spaces allowed); the folder gets an id made from it (projname)."""
        given = (await body(request)).get("name")
        async with create_lock:  # two requests cannot both take one folder name
            name, title = named(projname.resolve_new, given, workspace, await blocking(project_titles))
            workspace.mkdir(parents=True, exist_ok=True)
            project = Project(workspace / name)
            await blocking(project.init)
            if title != name:
                await blocking(projname.set_title, project, title)
        if first_run and not location.path().exists():  # the default was taken: no picker again (§2.1)
            with contextlib.suppress(OSError):
                await blocking(location.update, workspace=None, workspace_id=None)
        return {"id": name, "name": title}, 201

    @api
    async def rename_project(request):
        """A new display name; the folder, addresses and keys stay as they are."""
        name, project, hub = open_project(request)
        given = (await body(request)).get("name")
        async with hub.edit:  # project.yaml is written by source changes too
            title = named(projname.normalize, given)
            others = {projname.nfc(t).casefold() for t in await blocking(project_titles, name)}
            if title.casefold() in others:
                raise ApiError(409, "같은 이름이 이미 있습니다.", "exists")
            await blocking(projname.set_title, project, title)
        return {"id": name, "name": title}

    def described_sources(project: Project, hub: Hub | None = None) -> list[dict]:
        """The sources of `project.yaml` with their category, a bundle's size, and whether git
        can compare in them."""
        from . import mail_view

        cats = categories.load(project)
        indexed = mail_view.overview(project)
        listed = []
        for source in project.load()["sources"]:
            item = {**source, "category": cats.sources.get(source["name"])}
            if source.get("type") == "files":
                with contextlib.suppress(Exception):  # a missing or odd folder: shown without a size
                    item.update(uploads.usage(project, source))
            elif source.get("file"):  # an Outlook data file: the counts of its last sync
                from . import mailbox, outlook_close

                if source.get("outlook_close") and not outlook_close.grant(project, source):
                    item.pop("outlook_close", None)
                item["mailbox"] = mailbox.summary_of(mailbox.store_paths(
                    project.root / mailbox.STORE_DIR, source["name"], str(source["file"]))[1])
            elif source.get("type") == sources.OUTLOOK_LIVE:  # read through Outlook: the same summary
                from . import mailbox, outlook_live

                item["mailbox"] = mailbox.summary_of(mailbox.store_paths(
                    project.root / mailbox.STORE_DIR, source["name"], outlook_live.source_rel(source))[1])
            elif sources.git_root(project, source) is not None:
                item["git"] = True
            name = source["name"]
            if source.get("file") or source.get("type") == sources.OUTLOOK_LIVE or name in (indexed or {}):
                item["mail_index"] = indexed.get(name, {"indexed": 0, "skipped": 0, "separate": 0}) if indexed is not None else None
            if source.get("type") == "github":  # its wiki (gitwiki): the state file only, no network
                with contextlib.suppress(Exception):
                    item["wiki_state"] = gitwiki.describe(project, source)
            if source.get("type") == "site":  # every number the card shows is there, even for a hand-written entry
                with contextlib.suppress(TypeError, ValueError):
                    item["max_pages"] = sources.pages_of(source)
            listed.append(item)
        waiting = worksync.pending_of(project, hub, [item["name"] for item in listed])
        for item in listed:
            item["pending"] = waiting[item["name"]]  # "sync": not read by the last sync; "remove": a removal waits
        return listed

    @api
    async def show_project(request):
        name, project, hub = open_project(request)
        command = [*osdep.self_command(), "mcp", str(project.root)]
        server = "mcp add askdb -- " + " ".join(map(osdep.quote, command))
        return {"id": name, "name": await blocking(projname.title_of, project.root), "root": str(project.root),
                "overrides_path": str(project.overrides),
                "mcp": {"opencode": f"opencode {server}", "claude": f"claude {server}"},
                "sources": await blocking(described_sources, project, hub), "warehouse": (state := warehouse_state(project)),
                # Snapshot on the event loop. The worker could otherwise observe running cleared before applying is set.
                "busy": hub.busy, "sync": (sync := hub.sync.copy()),
                "sync_work": await blocking(worksync.payload, project, sync, state["synced_at"]),
                **({"newer_format": hub.version["newer_format"]} if hub.version.get("newer_format") else {})}

    def begin_sync(project: Project, hub: Hub, pull: bool = True, quick: bool = False, full: bool = False,
                   follow_up: bool = False, *, only: list[str] | None = None, attachment: bool = False) -> None:
        """The checks and the start of a sync, with no await: two requests cannot both pass. Answers may run:
        they pin one version of the warehouse while the next is built and published."""
        if hub.sync["running"]:
            raise ApiError(409, "이미 동기화 중입니다. 끝나면 바뀐 자료를 이어서 동기화합니다.", "sync")
        if hub.edit.locked() or hub.sync.get("applying"):  # a source or review change is still being written
            raise ApiError(409, "자료 변경을 저장하는 중입니다. 잠시 뒤 다시 누르세요.", "busy")
        if hub.eval.get("running"):
            raise ApiError(409, "평가가 끝나면 동기화할 수 있습니다. 지금 하려면 평가를 중지하세요.", "busy")
        if not project.load()["sources"]:
            raise ApiError(400, "자료를 먼저 추가하세요", "no_sources")
        swapped = hub.sync.get("swapped_at")  # a follow-up starts at once: the pages still need to hear of the swap
        hub.sync = new_sync_state(running=True, started_at=dt.datetime.now().isoformat(timespec="seconds"),
                                  hosts=sorted(sync_queue.hosts_of(project, only or ())),
                                  **({"swapped_at": swapped} if swapped else {}),
                                  **({"selected_sources": only} if only is not None else {}),
                                  **({"quick": True} if quick else {}), **({"full": True} if full else {}),
                                  **({"follow_up": True} if follow_up else {}))
        if attachment:
            hub.sync["sync_id"] = uuid.uuid4().hex
        hub.sync_task = asyncio.create_task(run_sync(project, hub, pull))

    @api
    async def start_sync(request):
        _, project, hub = open_project(request)
        data = await body(request)
        pull, quick = boolean(data, "pull", True), boolean(data, "quick", False)
        full = boolean(data, "full", False)  # 전체 다시 만들기
        only = data.get("sources")
        if only is not None:
            known = {source["name"] for source in project.load()["sources"]}
            if (not isinstance(only, list) or not only or len(only) > len(known)
                    or not all(isinstance(name, str) and name in known for name in only)
                    or len(set(only)) != len(only)):
                raise ApiError(400, "등록한 자료를 하나 이상 선택하세요.", "bad_sources")
            if quick or full:
                raise ApiError(400, "선택 동기화는 빠른 동기화나 전체 다시 만들기와 함께 쓸 수 없습니다.", "bad_sources")
        quick = quick and not full
        pull = pull and not quick
        attachment = boolean(data, "attachment", False)
        if attachment and not (quick or (only == [web_material.ATTACHMENTS] and not pull)):
            raise ApiError(400, "첨부 파일만 다시 읽을 수 있습니다.", "bad_sources")
        close = boolean(data, "outlook_close", False)
        if close:
            here_only(request)
            if quick or attachment or not osdep.WINDOWS or getattr(control, "remote", False):
                raise ApiError(400, "이 동기화에서는 Outlook을 닫을 수 없습니다.")
        await autosync.make_way(hub)  # a manual sync replaces a running automatic one
        await web_wiki.past_index(hub)
        begin_sync(project, hub, pull, quick, full, only=only, attachment=attachment)
        if close:
            hub.sync["outlook_close"] = True
        return ({"sync_id": hub.sync["sync_id"]} if attachment else {}), 202

    @api
    async def cancel_sync(request):
        _, _, hub = open_project(request)
        data = await body(request) if await request.body() else {}
        if hub.busy != "sync" or ("sync_id" in data and (
                not hub.sync.get("sync_id") or data["sync_id"] != hub.sync["sync_id"])):
            return {"cancelled": False}
        hub.sync["cancelled"] = True
        if hub.proc is not None:
            await terminate(hub.proc)
        return {"cancelled": True}

    def item_id(request: Request) -> str:
        found = request.path_params["iid"]
        if not re.fullmatch(r"[0-9a-f]{12}", found):
            raise ApiError(404, "없는 항목입니다.", "not_found")
        return found

    @api
    async def show_after(request):
        _, project, hub = open_project(request)
        data = await blocking(worksync.load, project)
        return {"follow_up": data["follow_up"], "items": [worksync.shown(i) for i in data["items"]]}

    @api
    async def cancel_after(request):
        """취소: until the list starts to be applied."""
        _, project, hub = open_project(request)
        found = item_id(request)
        if hub.sync.get("applying"):
            raise ApiError(409, "동기화가 끝나 적용하는 중이라 취소할 수 없습니다.", "applying")
        async with hub.edit:
            if not await blocking(worksync.cancel, project, found):
                raise ApiError(404, "없는 항목입니다.", "not_found")
        return {"cancelled": found}

    @api
    async def retry_after(request):
        """다시 시도 of an item that failed."""
        _, project, hub = open_project(request)
        found = item_id(request)
        if hub.sync["running"] or hub.sync.get("applying"):
            raise ApiError(409, "동기화가 끝난 뒤 다시 시도하세요.", "sync")
        async with hub.edit:
            item = next((i for i in worksync.load(project)["items"] if i["id"] == found), None)
            if item is None:
                raise ApiError(404, "없는 항목입니다.", "not_found")
            return await worksync.retry(ctx, project, hub, item)

    @api
    async def put_after_settings(request):
        _, project, hub = open_project(request)
        on = boolean(await body(request), "follow_up", True)
        async with hub.edit:
            await blocking(worksync.set_follow_up, project, on)
        return {"follow_up": on}

    @api
    async def show_review(request):
        _, project, hub = open_project(request)
        async with reading(hub):
            return await blocking(review.review_data, project)

    @api
    async def sync_details(request):
        from . import sync_detail

        _, project, hub = open_project(request)
        args = request.query_params
        source, state, query = args.get("source", ""), args.get("state", ""), args.get("q", "")
        offset = args.get("offset", "0")
        if (len(source) > 512 or len(query) > 200 or (state and state != "future" and state not in sync_detail.STATES)
                or not offset.isascii() or not offset.isdigit() or len(offset) > 9):
            raise ApiError(400, "자료, 처리 상태 또는 페이지를 확인하세요.")
        async with reading(hub):
            return await blocking(sync_detail.page, project, source, state, query, int(offset))

    @api
    async def sync_exclusion(request):
        from . import sync_detail

        _, project, hub = open_project(request)
        data = await body(request)
        source, path = string(data, "source", 512), string(data, "path", 4096)
        if not isinstance(data.get("excluded"), bool):
            raise ApiError(400, "제외 여부를 선택하세요.")
        async with hub.edit:
            edit_ok(hub)
            try:
                await blocking(sync_detail.change, project, source, path, data["excluded"])
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
        return {"excluded": data["excluded"]}

    @api
    async def retry_skipped(request):
        """다시 시도: files remembered as unreadable are opened again by the next sync. `source`,
        `path` and `kind` (the kind of reason) narrow which; none of them: all."""
        _, project, hub = open_project(request)
        data = await body(request)
        refuse_sync(hub, "동기화가 끝난 뒤 다시 시도하세요.")
        given = {key: string(data, key, 2000) if data.get(key) is not None else None for key in ("source", "path", "kind")}
        memory = isolate.Memory(project.local / isolate.MEMORY_FILE)
        return {"forgotten": await blocking(memory.forget, given["source"], given["path"], given["kind"])}

    @api
    async def review_join(request):
        _, project, hub = open_project(request)
        data = await body(request)
        left, right = string(data, "left", 500), string(data, "right", 500)
        status, sha = data.get("status"), string(data, "sha", 64)
        if status not in ("reviewed", "rejected"):
            raise ApiError(400, "status 는 reviewed 또는 rejected 입니다.")
        async with hub.edit:
            edit_ok(hub)
            return {"sha": await blocking(review.set_join, project, left, right, status, sha)}

    @api
    async def review_metric(request):
        _, project, hub = open_project(request)
        data = await body(request)
        name, status, sha = string(data, "name", 500), data.get("status"), string(data, "sha", 64)
        if status not in ("reviewed", "rejected", "draft"):
            raise ApiError(400, "status 는 reviewed, rejected, draft 중 하나입니다.")
        async with hub.edit:
            edit_ok(hub)
            return {"sha": await blocking(review.set_metric, project, name, status, sha)}

    @api
    async def sql(request):
        _, project, hub = open_project(request)
        query = string(await body(request), "sql", 20000)
        async with reading(hub):
            return await blocking(run_query, project.warehouse, query, max_rows=MAX_ROWS)

    def open_store(request: Request) -> tuple[str, Project, Hub, chats.ChatStore]:
        name, project, hub = open_project(request)
        if hub.store is None:  # no await: one store per project
            hub.store = chats.ChatStore(project)
            with contextlib.suppress(Exception):  # questions cut off when the app last stopped say so
                hub.store.recover_running()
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
        position = slots.position(ask.ticket) if ask.ticket is not None else (0 if ask.started_at else ahead + 1)
        waits = connections.backoff_until(ask.connection) if ask.connection and not ask.started_at else None
        if waits:
            progress.waiting(ask.progress, waits - time.time())
        return {"connection": ask.connection, "position": position,
                **({"waiting_for_sync": True} if ask.waiting_for_sync else {}),
                "connection_label": connections.display_name(web_connections.settings_now(), ask.connection)
                if ask.connection in backends.BACKENDS else None,
                **({"backoff_until": dt.datetime.fromtimestamp(waits).isoformat(timespec="seconds")} if waits else {}),
                **({"switched_from": ask.switched_from} if ask.switched_from else {}),
                "chat": ask.chat, "id": ask.id, "question": ask.question, "phase": ask.phase, "turn": ask.turn,
                "phases": ask.phases, "queries": ask.queries, "web": ask.browsing(), "queued_at": ask.queued_at,
                "started_at": ask.started_at, "ahead": ahead, "limit": ask.limit, "estimate": ask.estimate,
                "last_activity": ask.last_activity, "answer_mode": ask.mode, "time_split": ask.wall.summary(),
                **({"retry": {key: ask.retry[key] for key in ("n", "of", "why", "wait", "text")}} if ask.retry else {}),
                **({"autopilot": True} if ask.entry.get("autopilot") else {}),
                **({"draft": ask.draft} if ask.draft else {}),
                **({"long_note": ask.entry["long_note"]} if ask.note_work else {}),
                **({"crew": ask.crew} if ask.crew else {}),
                **({"perf": ask.meter.summary(running=True)} if ask.meter is not None else {}),
                **{key: ask.entry[key] for key in ("attachments", "images") if ask.entry.get(key)}}

    def timing_key(choice: backends.Choice) -> str:
        """Whose past times estimate a question: the connection, the model and, when chosen, the level."""
        return f"{choice.backend}|{choice.model or 'default'}" + (f"#{choice.variant}" if choice.variant else "")

    def effective(choice: backends.Choice, node: dict) -> backends.Choice:
        """What a question of this conversation runs with: its own model and level over the project's
        default. The API connection takes neither; an app connection with a model list (Claude Code) takes the
        model only, its level stays the settings'."""
        if choice.backend in apps.ADAPTERS and hasattr(apps.ADAPTERS[choice.backend], "aliases") and node.get("model"):
            try:
                model = backends.check_model(node["model"], choice.backend)
            except ValueError:
                return choice  # a spelling the connection does not take: its own default
            return dataclasses.replace(choice, model=model)
        if (backends.BACKENDS.get(choice.backend) is None or choice.backend in apps.ADAPTERS  # settings only
                or not (node.get("model") or node.get("effort"))):
            return choice
        return backends.Choice(choice.backend, node.get("model") or choice.model, choice.source,
                               node.get("effort") or None)

    def default_mode(project: Project) -> str:
        """The mode of a new conversation (plainchat.default_mode). Blocks: reads the settings and sources."""
        return plainchat.default_mode(project, backends.load_settings()[0])

    def research_marks(request, project, hub) -> list:
        """The deep researches that run or wait for the person (the side tree marks them). Never raises."""
        try:
            return request.app.state.ctx.research_marks(project, hub)
        except Exception:  # a feed that cannot be read is an empty one: the chat list still has to come
            return []

    @api
    async def list_chats(request):
        _, project, hub, store = open_store(request)
        rev, nodes = store.tree()
        mode = await blocking(default_mode, project)
        return {"rev": rev, "nodes": None if request.query_params.get("rev") == str(rev) else nodes,
                "running": [running_item(ask) for ask in hub.asks.values()], "busy": hub.busy,
                "research": research_marks(request, project, hub),
                "max_asks": web_connections.total(), "default_mode": mode}

    @api
    async def create_chat(request):
        _, project, _, store = open_store(request)
        data = await body(request)
        kind, parent = data.get("type"), data.get("parent")
        if kind not in ("chat", "folder"):
            raise ApiError(400, "type 은 chat 또는 folder 입니다.")
        mode = None
        if kind == "chat":  # 자료 질문 or 일반 대화: the one asked for, else the default (설정, or no source yet)
            try:
                mode = (plainchat.check_mode(data["mode"]) if data.get("mode") is not None
                        else await blocking(default_mode, project))
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
        node = store.create(kind, parent, data.get("title"), mode=mode)
        return {"node": node, "rev": store.rev}, 201

    def configured_choice():
        # Reading the settings of a chat must not start a proof of an unrelated default.
        settings, _ = backends.load_settings()
        return settings, backends.choose(settings)

    async def check_picked(node: dict, data: dict) -> None:
        """Refuse a model or level this connection cannot run. It may wait for the catalog."""
        model = data["model"] if "model" in data else node.get("model")
        effort = data["effort"] if "effort" in data else (
            None if (model or None) != node.get("model") else node.get("effort"))
        model, effort = model or None, effort or None
        if model is None and effort is None:
            return  # back to the default
        connection = data["connection"] if "connection" in data else node.get("connection")
        here = (await blocking(configured_choice))[1].backend
        if connection and connection != here:
            return  # another connection's model: its spelling is checked by the store, its use when asked
        if here in apps.ADAPTERS and hasattr(apps.ADAPTERS[here], "aliases"):  # a listed alias or a typed-in ID: spelling only
            try:
                backends.check_model(model, here)
            except ValueError as exc:
                raise ApiError(400, str(exc), "bad_choice") from None
            return
        cat = await backends.catalog()
        problem = backends.check_choice(model, effort, cat) if cat["supported"] else cat["reason"]
        if problem:
            raise ApiError(400, problem, "bad_choice")

    @api
    async def list_models(request):
        return await backends.catalog(refresh=request.query_params.get("refresh") == "1")

    @api
    async def update_chat(request):
        _, _, hub, store = open_store(request)
        node_id = path_id(request)
        data = await body(request)
        keys = ("title", "parent", "pinned", "scope", "model", "effort", "answer_mode", "connection", "visuals",
                "visual_required", "mode", "search")
        if data.get("connection") is not None and data["connection"] not in backends.BACKENDS:
            raise ApiError(400, "없는 연결입니다.", "bad_choice")
        if "model" in data or "effort" in data:
            await check_picked(chat_node(store, node_id), data)
        if "mode" in data and node_id in hub.asks:  # the marker goes after the answer, which is in the old mode
            raise ApiError(409, "답하는 중에는 대화 방식을 바꿀 수 없습니다. 답이 끝난 뒤 바꾸세요.", "busy")
        node = store.update(node_id, **{key: data[key] for key in keys if key in data})
        return {"node": node, "rev": store.rev}

    @api
    async def delete_chat(request):
        _, project, hub, store = open_store(request)
        removed = store.delete(path_id(request), set(hub.asks))
        if await blocking(share.drop_chats, project, removed) and (sharing := app_state.get("sharing")):
            await sharing.apply()  # a deleted conversation stops being served at once
        return {"removed": removed, "rev": store.rev}

    def chat_offset(request, key):
        raw = request.query_params.get(key, "0")
        if not (raw.isascii() and raw.isdecimal() and len(raw) <= 9):
            raise ApiError(400, "대화 조회 위치가 잘못되었습니다.")
        return int(raw)

    @api
    async def search_chats(request):
        _, _, _, store = open_store(request)
        # A new keystroke aborts the previous browser request. Stop its worker too.
        stop = threading.Event()
        work = asyncio.create_task(blocking(store.search_page, request.query_params.get("q", ""),
                                            chat_offset(request, "offset"), stop))
        try:
            while not work.done():
                await asyncio.wait([work], timeout=0.1)
                if not work.done() and await request.is_disconnected():
                    stop.set()
                    break
            return await work
        finally:
            stop.set()

    @api
    async def show_chat(request):
        _, project, hub, store = open_store(request)
        cid = path_id(request)
        if chat_node(store, cid).get("connection"):
            settings, choice = await blocking(configured_choice)
        else:
            settings, choice, _ = await blocking(backends.current)
        own = chat_node(store, cid)  # a conversation that keeps its own connection is measured against that one
        if own.get("connection") in backends.BACKENDS and own["connection"] != choice.backend:
            own_choice = connections.choice_for(settings, own["connection"], own.get("model"), own.get("effort"))
            own = {k: v for k, v in own.items() if k not in ("model", "effort")}
        else:
            own_choice = choice
        # Measured in a worker thread: an answer recorded meanwhile (or any other change of the store) would
        # leave the footer of before it next to the entries of after it, so it is measured again.
        paged = "skip" in request.query_params
        skip, focus = chat_offset(request, "skip"), request.query_params.get("focus")
        for _ in range(5):
            rev, was = store.rev, hub.asks.get(cid)
            page = await blocking(store.page, cid, skip, focus) if paged else {}
            # An uncapped footer may need all exchanges. Fetch it separately after the first paint.
            context = None if paged and own["count"] > chats.PAGE_SIZE else await blocking(
                context_of, store, cid, settings, effective(own_choice, own))
            if store.rev == rev and hub.asks.get(cid) is was:
                break
        if request.query_params.get("usage") == "1":
            return {"context": context}
        # No await from here on: the entries, the running item and the footer belong to one moment.
        node, ask = chat_node(store, cid), hub.asks.get(cid)
        if node.get("connection") in backends.BACKENDS and node["connection"] != choice.backend:
            choice = connections.choice_for(settings, node["connection"], node.get("model"), node.get("effort"))
        else:
            choice = effective(choice, node)
        entries = wiki_chat.shown(project, store, cid, page.pop("entries") if paged else store.entries(cid))
        plain = node.get("mode") == "plain" and not node.get("search")
        return {**page, "node": node, "entries": entries, "running": running_item(ask) if ask else None,
                "context": context,
                "estimate": store.estimate(timing_key(choice) + ("|plain" if plain else ""))
                if choice.backend else None,
                "busy": hub.busy}

    def ask_extra(project: Project, hub: Hub, node: dict, data: dict,
                  plain: bool = False) -> tuple[object | None, dict, list]:
        """What goes with a question besides its words: (`agent.Extra` or None, entry fields, the data notes a
        helper gets too).

        Each of `extra_hooks` is called as `fn(project, hub, node, data)` and returns
        `(notes: list[str], only: list[str] | None, entry_fields: dict)`; nothing to add is
        `([], None, {})`. `node` is the conversation and `data` the request body, in which
        `diff` and `attachments` are already of the right shape. A hook may raise ApiError. It
        is a plain function: nothing may be awaited between the checks of `ask` and its task.
        `agent.Extra` is imported and made only when a hook gave notes or `only`.

        `plain`: a question of 일반 대화 that looks nothing up gets `plain_hooks` instead (no scope, no
        snippet, no spec rows, no diff, no wiki): what they give is all the request carries besides the talk."""
        notes, only, fields, data_notes = [], None, {}, []
        for hook in plain_hooks if plain else extra_hooks:
            added, narrowed, stored = hook(project, hub, node, data)
            notes += added
            if hook.__module__.rsplit(".", 1)[-1] in HELPER_HOOKS:
                data_notes += added
            only = only if narrowed is None else narrowed
            fields.update(stored)
        if not notes and only is None:
            return None, fields, data_notes
        from .agent import Extra

        return Extra(only=only, notes=notes), fields, data_notes

    @api
    async def ask(request):
        _, project, hub, store = open_store(request)
        cid = path_id(request)
        hub.last_ask = time.monotonic()
        data = await body(request)
        question = data.get("question")
        question = question.strip() if isinstance(question, str) else ""
        if not 1 <= len(question) <= MAX_QUESTION:
            raise ApiError(400, f"질문은 1~{MAX_QUESTION:,}자여야 합니다. 더 긴 글은 파일로 첨부하세요.")
        diff, attached = data.get("diff"), data.get("attachments")
        if diff is not None and not (isinstance(diff, str) and DIFF_ID.fullmatch(diff)):
            raise ApiError(400, "diff: 형식이 잘못되었습니다.")
        if attached is not None and not (isinstance(attached, list) and len(attached) <= MAX_ATTACHMENTS
                                         and all(isinstance(item, str) for item in attached)):
            raise ApiError(400, f"attachments: 파일 경로 {MAX_ATTACHMENTS}개까지입니다.")
        try:
            picks = plainchat.check_picks(data.get("picks"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        try:  # 노트 대화: the scoped sources (whole notes, passages found in folders), built off the loop
            data["note_built"] = await blocking(note_chat.for_ask, project, chat_node(store, cid), data.pop("note", None), question)
        except note_chat.NoteChatError as exc:
            raise ApiError(exc.status, str(exc), exc.code) from None
        try:
            path = (chat_node(store, cid).get("note") or {}).get("path")
            data["_writing"] = await blocking(writing_styles.resolve, project, cid, path, data.get("writing_style"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        pictures = await blocking(chat_images.decode, data.pop("images", None))  # popped: the base64 is not kept beside the bytes
        settings, choice, ai = await blocking(backends.current)
        if pictures and choice.backend == "opencode":
            await backends.catalog()  # what a model takes must be known; read once and kept
        cat = await blocking(backends.cached_catalog, settings)  # never read here: a question does not wait for it
        await web_wiki.catch_up(project, hub)  # pages edited by hand are in before it is asked
        # No await from here to the task: two requests cannot both pass the checks.
        node = chat_node(store, cid)
        # 일반 대화 (plainchat): no category is ever asked for. A message looks the data up only when the person
        # said so: the conversation's 필요하면 자료도 찾아보기 (all sources) or `@` picks for this message.
        plain_mode = node.get("mode") == "plain"
        if picks and not plain_mode:
            raise ApiError(400, "@로 자료를 고르는 것은 일반 대화에서만 합니다. 자료 질문은 범위에서 고르세요.")
        lookup = None if not plain_mode else "picked" if picks else "all" if node.get("search") else None
        built = data.get("note_built")
        work = built.work if built else None
        if "note_resume" in data and (work is None or data["note_resume"] != work.token):
            raise ApiError(409, longnote.STALE, "stale")
        if work and sum(len(a.note_work.source) for h in hubs.values() for a in h.asks.values()
                        if a.note_work) + len(work.source) > wiki_limits.CEILING:
            raise ApiError(409, QUEUE_FULL, "queue_full")
        if work and work.edit and (pictures or attached or picks or diff):
            raise ApiError(400, "노트 교정은 첨부나 추가 자료 없이 요청하세요.")
        if plain_mode and not picks and built is not None and built.lookup:  # 대화 범위의 데이터 (note_chat)
            lookup, picks = built.lookup, built.picks
        if lookup == "all" and not project.warehouse.is_file():
            lookup = None  # nothing to look up yet: the question is a plain one, and says so (entry.lookup)
        plain = plain_mode and lookup is None
        if plain and data.get("diff") is not None:
            raise ApiError(400, "일반 대화에는 diff를 보낼 수 없습니다. 자료 질문으로 바꾼 뒤 보내세요.")
        # During the first import an ordinary question can be answered from the conversation alone.
        # Never silently discard a source the person explicitly picked, a comparison or an attachment.
        first_sync = hub.sync.get("running") and not project.warehouse.is_file()
        explicit = bool(picks or (not plain_mode and node.get("scope")) or diff or attached)
        waiting_for_sync = bool(first_sync and explicit and not plain)
        without_data = first_sync and not waiting_for_sync and (not plain_mode or node.get("search"))
        if without_data:
            plain_mode = plain = True
            lookup = None
        if hub.edit.locked():  # a source or review change is still being written
            raise ApiError(409, "자료 변경을 저장하는 중입니다. 잠시 뒤 다시 누르세요.", "busy")
        if cid in hub.asks:
            raise ApiError(409, "이 대화는 답변 중입니다.", "busy")
        if sum(len(other.asks) for other in hubs.values()) >= web_connections.total() + QUEUE:
            raise ApiError(409, QUEUE_FULL, "queue_full")
        if pictures and held_picture_bytes(hubs) + sum(len(p.data) for p in pictures) > MAX_HELD_PICTURES:
            raise ApiError(409, PICTURES_WAITING, "queue_full")  # memory: the waiting questions keep their bytes
        if held_question_chars(hubs) + len(question) > MAX_HELD_QUESTION_CHARS:
            raise ApiError(409, QUESTIONS_WAITING, "queue_full")
        if not plain and not waiting_for_sync and not project.warehouse.is_file():
            raise ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        # Several AI connections (web_connections): this question's own, else the chat's, else 용도별 연결 › 대화,
        # else the default. Another connection than the default is checked, never replaced, unless the person
        # turned '자동 전환' on.
        try:
            web_connections.check_wanted(data)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        want, switched = web_connections.wanted(node, data), None
        if want is None and (data.get("model") or data.get("effort")):  # this question only, on the chat's connection
            node = {**node, "model": data.get("model") or None, "effort": data.get("effort") or None}
        if want is None and not (node.get("model") or node.get("effort")):
            want = connections.purpose_pick(settings, "chat")
        if want is not None and want["connection"] == choice.backend:
            node = {**node, "model": want["model"], "effort": want["effort"]}
            want = None
        if want is not None:
            try:
                choice, ai = web_connections.pick(settings, project, want)
            except connections.ConnectionUnavailable as exc:
                raise ApiError(409, exc.refusal["reason"] or "이 연결을 지금 쓸 수 없습니다.", "connection_unavailable",
                               refusal=exc.refusal) from None
            switched = ai.pop("switched_from", None)
            picked = choice
        else:
            picked = effective(choice, node)
        if test["running"] and test.get("connection") in (None, picked.backend):  # a test holds its connection only
            raise ApiError(409, "연결 테스트 중에는 질문할 수 없습니다.", "busy")
        if want is None and picked is not choice and picked.backend not in apps.ADAPTERS:
            problem = backends.check_choice(node.get("model"), node.get("effort"), cat)
            if problem:
                raise ApiError(409, problem, "bad_choice")
            if picked.model != choice.model:  # its own connection test, not the default's
                ai = backends.status_of(settings, picked)
                if not ai["ready"] and ai["reason"] == backends.NO_PROOF:
                    ai["reason"] = (f"{picked.model} 모델은 연결 테스트를 통과하지 않았습니다. "
                                    "이 모델로 연결 테스트를 먼저 실행하세요.")
        choice = picked
        if model_switch.steps(settings) is not None and connections.auto_switch(settings):
            cooling = bool(model_switch.remaining(choice))
            if cooling or not ai["ready"]:
                reason = "쉬는 중" if cooling else ai["reason"]
                other = await blocking(model_switch.choose, settings, project, [choice], reason,
                                       cooling=cooling, pictures=len(pictures or []))
                if other:
                    switched = model_switch.switched(settings, choice, reason, switched)
                    choice = other
                    ai = await blocking(backends.status_of, settings, other)
                elif cooling:
                    raise ApiError(409, "이 모델은 최근 실패해 쉬는 중입니다. 다른 모델을 선택하세요.", "cooldown")
        if not ai["ready"]:
            raise ApiError(409, ai["reason"], "ai_not_ready")
        if node["count"] >= chats.MAX_ENTRIES:
            raise ApiError(409, chats.FULL, "too_long")
        if pictures:  # never dropped silently: a connection that cannot take them refuses the question
            support = backends.image_support(settings, choice, cat)
            if not support["ok"]:
                raise ApiError(409, support["reason"], "no_images")
            if over := backends.too_many_pictures(settings, choice, len(pictures)):
                raise ApiError(409, over, "too_many_pictures")
        mode = data.get("mode")
        if mode is not None and (mode := modepick.normalize(mode, None)) is None:  # old values are read as new ones
            raise ApiError(400, "mode 는 auto, light, normal, deep 중 하나입니다.")
        # In 일반 대화 the conversation's own scope (of 자료 질문) is not used: only the picks of this message are.
        hooked = {**node, "scope": picks} if plain_mode else node
        asked_mode = modepick.normalize(mode or node.get("answer_mode") or settings.get("answer_mode"))
        pick = modepick.classify(question, asked=asked_mode, turns=node["count"],
                                 sources=len(hooked.get("scope") or []), window_helpers=subwork.window_most())
        # 자동 that picked 가볍게 runs one plain run with no helper and the usual prompt (the bytes of a question stay
        # what they were); only a 가벼운 the person chose adds the short-answer note and the lower level.
        run_mode = "normal" if pick.asked == "auto" and pick.mode == "light" else pick.mode
        hooked = {**hooked, "answer_mode": run_mode}  # the hooks that look at the mode see what runs
        if plain_mode:  # @ picks can enable lookup for one question. A first sync can disable it.
            hooked.update(mode="plain", search=not plain)
        extra, fields, helper_notes = ask_extra(project, hub, hooked, data, plain)  # may refuse: before anything is written
        if without_data:
            fields["sync_note"] = {"first": True, "syncing": True, "synced_at": None}
            extra = agent.Extra(notes=[*(extra.notes if extra else []),
                                      "첫 동기화 중입니다. 대화와 첨부한 내용만으로 답하세요. 동기화 중인 자료는 아직 볼 수 없습니다."])
        if work:
            work.style_rule = writing_styles.instruction(data["_writing"], edit=work.edit)
            fields["long_note"] = work.estimate()
        if plain_mode:
            fields["mode"] = "plain"
            if plain:
                fields["turns"] = agent.PLAIN_TURNS
            else:  # the usual data path with all its gates; the note says what kind of talk this is
                fields["lookup"] = lookup
                extra = agent.Extra(only=extra.only if extra else None,
                              notes=[*(extra.notes if extra else []), agent.PLAIN_LOOKUP_NOTE])
        # 알아서 다하기 (autopilot): this question's own word, else the conversation's 'keep on'; never in 일반 대화
        auto = data.get("autopilot")
        if auto is not None and not isinstance(auto, bool):
            raise ApiError(400, "autopilot: true 또는 false 여야 합니다.")
        if not plain_mode and (auto if auto is not None else autopilot.chat_on(project, cid)):
            fields["autopilot"] = autopilot.new_log()  # the note is added where the model is asked (chat_answer)
        if mode is not None and mode != node.get("answer_mode"):  # remembered for the conversation
            node = store.update(cid, answer_mode=mode)
        if pictures:
            fields["images"] = chat_images.save(store, cid, pictures)
        store.name_from_question(cid, question)
        key = timing_key(choice) + ("|plain" if plain else "")  # a plain answer has its own, shorter times
        arrived[0] += 1
        item = Ask(uuid.uuid4().hex[:8], cid, question, arrived[0], key, store.estimate(key),
                   None if choice.backend == "claude_api" or not backends.time_limit()
                   else max(1, round(backends.time_limit())),
                   extra=extra, entry=fields, pictures=pictures, note_work=work, waiting_for_sync=waiting_for_sync,
                   attachments=list(dict.fromkeys(attached or [])), mode=run_mode, pick=pick, helper_notes=helper_notes,
                   connection=choice.backend,
                   switched_from=switched, plain=plain)
        if work:
            estimate = fields["long_note"]
            item.draft = (f"{estimate['chars']:,}자 · {estimate['total']:,}구간 · 예상 호출 {estimate['calls']:,}회 · "
                          f"약 {estimate['seconds'] / 60:.1f}분 (구간당 30초 기준)")
        hub.asks[cid] = item
        item.progress = progress.start("chat", progress.key_of("chat", choice.backend, choice.model,
                                                               run_mode + ("-plain" if plain else "")),
                                       question, mode=run_mode, stop=item.stop)
        item.task = asyncio.create_task(run_ask(project, hub, item, choice, slots, answer_hooks))
        # A task cancelled before it first ran never entered its `try`.
        item.task.add_done_callback(
            lambda task: task.cancelled() and (progress.finish(item.progress, ok=False),
                                               record(hub, item, choice, None, STOPPED, 0.0, None)))
        return {"id": item.id}, 202

    @api
    async def show_picture(request):
        _, _, _, store = open_store(request)
        cid = path_id(request)
        chat_node(store, cid)
        data, media_type = await blocking(chat_images.read, store, cid, request.path_params["name"])
        return Response(data, media_type=media_type)

    @api
    async def show_image_support(request):
        """Whether the next question of a conversation (or of a new one) may carry pictures."""
        _, _, _, store = open_store(request)
        wanted, model = request.query_params.get("chat"), request.query_params.get("model") or None
        if model and not backends.MODEL_ID.fullmatch(model):
            raise ApiError(400, "모델 ID가 잘못됐습니다.")
        node = {**(chat_node(store, wanted) if wanted else {}), **({"model": model} if model else {})}
        settings, choice = await blocking(configured_choice)
        if node.get("connection") in backends.BACKENDS and node["connection"] != choice.backend:
            picked = connections.choice_for(settings, node["connection"], node.get("model"), node.get("effort"))
        else:
            picked = effective(choice, node)
        cat = None
        if picked.backend == "opencode":
            cat = await backends.catalog(choice=picked) if picked.backend != choice.backend else await backends.catalog()
        return backends.image_support(settings, picked, cat)

    @api
    async def put_image_model(request):
        data = await body(request)
        try:  # no await until the file is written
            backends.mark_image_model(data.get("model"), boolean(data, "on", True))
        except ValueError as exc:
            raise ApiError(409, str(exc), "stale") from None
        return {}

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

    async def summary_of(request, keep: int) -> tuple:
        """(store, conversation, node, the summary made, exchange ids) of 요약하기 / 새 대화로 이어가기: the
        conversation's exchanges summarised through its own connection, as a question would be."""
        _, project, hub, store = open_store(request)
        cid = path_id(request)
        node = chat_node(store, cid)
        await body(request)
        if cid in hub.asks:
            raise ApiError(409, "답하는 중에는 요약할 수 없습니다.", "busy")
        if testing():
            raise ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        settings, choice, ai = await blocking(backends.current)
        if not ai["ready"]:
            raise ApiError(409, ai["reason"], "ai_not_ready")
        choice = effective(choice, node)
        history = await blocking(store.history, cid)
        try:
            async with slots:
                with apps.clicked():  # a press of a button
                    _, made = await longctx.compact(history, lambda text: longctx.summarise_with(choice, text),
                                                    None, keep=keep)
        except backends.BackendError as exc:
            raise ApiError(502, str(exc), "ai") from None
        if made is None:
            raise ApiError(409, "요약할 앞부분 대화가 없습니다.", "empty")
        return store, cid, node, made, await blocking(store.exchange_ids, cid)

    def summary_entry(question: str, made: dict, **more) -> dict:
        return {"id": uuid.uuid4().hex[:8], "question": question, "at": dt.datetime.now().isoformat(timespec="seconds"),
                "text": made["summary"], "assumptions": [], "clarification": None, "sql": None, "result": None,
                "chart": None, "queries": [], "tokens": {"in": 0, "out": 0}, "artifact": None, "error": None,
                "backend": "", "model": "", "seconds": 0.0, "kind": "summary", **more}

    @api
    async def compact_chat(request):
        """요약하기: the older exchanges (all but the last few) are told as one summary from now on. The
        originals stay; the summary is an entry of its own that says so."""
        store, cid, _, made, ids = await summary_of(request, longctx.KEEP_RECENT)
        entry = summary_entry(longctx.COMPACTED.format(n=made["turns"]), made, digest=None, compacted={
            "turns": made["turns"], "summary": made["summary"], "upto": ids[made["pairs"] - 1]})
        node = store.append(cid, entry)
        return {"node": node, "entry": entry, "rev": store.rev}

    @api
    async def continue_chat(request):
        """새 대화로 이어가기: a new conversation in the same folder whose first entry is a summary of this one
        (told to its questions as an earlier exchange); this one is left as it is."""
        store, cid, node, made, _ = await summary_of(request, 0)
        new = store.create("chat", node.get("parent"), f"{node['title']} (이어서)"[:chats.MAX_TITLE],
                           mode=node.get("mode"))  # a 일반 대화 goes on as one
        for name in ("scope", "model", "effort", "search", "visuals", "visual_required"):
            if node.get(name):
                with contextlib.suppress(Exception):  # a scope or model that no longer exists is left out
                    store.update(new["id"], **{name: node[name]})
        entry = summary_entry(f"이전 대화 「{node['title']}」 {made['turns']}개 요약", made,
                              digest=longctx.SUMMARY_TOLD + made["summary"], continued_from=cid)
        store.append(new["id"], entry)
        return {"node": chat_node(store, new["id"]), "rev": store.rev}, 201

    @api
    async def cancel_all(request):
        """Stop every question of the project, the queued ones too."""
        _, _, hub, _ = open_store(request)
        items = list(hub.asks.values())
        for item in items:  # all before anything is awaited: a freed slot must not start a queued one
            item.stop()
        if items:
            await asyncio.wait([item.task for item in items], timeout=10)
        return {"cancelled": len(items)}

    def with_sql(request: Request) -> bool:
        """`sql=0`: the screen does not show SQL, so what is copied, downloaded or shown as slides leaves it out."""
        return request.query_params.get("sql") != "0"

    @api
    async def export_chat(request):
        _, _, _, store = open_store(request)
        cid = path_id(request)
        title = chat_node(store, cid)["title"]
        return attachment(await blocking(store.export_markdown, cid, with_sql(request)), "text/markdown", f"{title}.md")

    @api
    async def export_chat_xlsx(request):
        _, _, _, store = open_store(request)
        cid = path_id(request)
        title = chat_node(store, cid)["title"]
        needs_xlsx()
        data = await blocking(lambda: xlsx.chat_file(store.entries(cid), with_sql(request)))
        return attachment(data, xlsx.XLSX_TYPE, f"{file_stem(title)}.xlsx")

    @api
    async def copy_markdown(request):
        """The Markdown of one exchange (`turn`), of the start through it (`turn` and `upto=1`), or of all."""
        _, _, _, store = open_store(request)
        cid = path_id(request)
        title = chat_node(store, cid)["title"]
        entries = await blocking(store.entries, cid)
        query = request.query_params
        turn = query.get("turn")
        if turn is None:
            return {"text": chats.markdown_of(title, entries, with_sql(request)), "turns": len(entries)}
        if not (turn.isascii() and turn.isdigit() and len(turn) <= 6 and 1 <= int(turn) <= len(entries)):
            raise ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
        upto = query.get("upto") in ("1", "true")
        picked = entries[:int(turn)] if upto else entries[int(turn) - 1:int(turn)]
        return {"text": chats.markdown_of(title if upto else None, picked, with_sql(request)), "turns": len(picked)}

    def needs_xlsx() -> None:
        if not xlsx.available():
            raise ApiError(501, xlsx.UNAVAILABLE, "unavailable")

    def file_stem(text: str, fallback: str = "askdb") -> str:
        """A file name made of a title or a question: short, without what a file system refuses."""
        return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", " ".join(str(text).split())).strip()[:60].strip() or fallback

    @api
    async def edit_answer(request):
        data = await body(request)
        _, _, hub, store = open_store(request)
        cid = path_id(request)
        if cid in hub.asks:
            raise ApiError(409, "이 대화의 답변 작성이 끝나면 다시 저장하세요.", "busy")
        return await blocking(store.edit_answer, cid, request.path_params["eid"], data)

    async def read_entry(request: Request) -> tuple[str, str, dict]:
        """(project id, conversation title, entry) of an `/entries/{eid}/` route."""
        name, _, _, store = open_store(request)
        cid = path_id(request)
        title = chat_node(store, cid)["title"]
        return name, title, entry_of(await blocking(store.entries, cid), request.path_params["eid"])

    async def make_deck(request: Request) -> tuple[str, str, dict, dict]:
        """The deck and the export options of the query string (the 파워포인트로 내려받기 dialog's choices:
        template, density, rows, code, notes, cover, marks; a bad value takes its default)."""
        name, title, entry = await read_entry(request)
        if not with_sql(request):
            entry = {**entry, "sql": None}  # no 근거 SQL slide
        opts = slides.options(request.query_params)
        try:
            deck = await blocking(slides.deck, entry, name, request.query_params.get("block", "auto"), options=opts)
        except LookupError:
            raise ApiError(404, "슬라이드 블록이 없습니다.", "not_found") from None
        return name, title, deck, opts

    def deck_pictures(project: Project, store: chats.ChatStore, cid: str):
        """`pictures` of slides.to_pptx: a picture sent in this conversation, or one 그림 읽기 kept (its
        file is named by its SHA-256, which is checked). Nothing else is read and no address is fetched."""
        def read(ref) -> bytes | None:
            if not isinstance(ref, dict):
                return None
            if isinstance(ref.get("chat"), str):
                try:
                    return chat_images.read(store, cid, ref["chat"])[0]
                except chats.ChatError:
                    return None
            sha = ref.get("read")
            if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
                return None
            folder = imgjob.folder(project)
            for ext in ("png", "jpg", "gif", "webp", "bmp"):
                path = folder / f"{sha}.{ext}"
                try:
                    if any(os.path.lexists(p) and osdep.is_link(p) for p in (folder, path)) or not path.is_file() \
                            or path.stat().st_size > slides.MAX_PICTURE_BYTES:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                if hashlib.sha256(data).hexdigest() == sha:
                    return data
            if ref.get("related") is True:   # a related picture whose original is not kept: its thumbnail
                from . import relpics

                got = relpics.thumb_bytes(project, store, cid, {"sha": sha, "thumb": ref.get("thumb")})
                return got[0] if got and len(got[0]) <= slides.MAX_PICTURE_BYTES else None
            return None
        return read

    @api
    async def show_deck(request):
        return (await make_deck(request))[2]

    @api
    async def download_deck(request):
        name, title, deck, opts = await make_deck(request)
        _, project, _, store = open_store(request)
        pictures = deck_pictures(project, store, path_id(request))
        from . import appshot

        pages = slides.app_pages(deck)   # a web app's first screen, as the PDF shows it (appshot; none without a browser)
        shots = await blocking(appshot.shots, pages) if pages else {}
        return attachment(await blocking(slides.to_pptx, deck, name, pictures, options=opts, shots=shots),
                          slides.PPTX_TYPE, f"{title}.pptx")

    @api
    async def download_result(request):
        """The result table of one answer, from what is stored: nothing the page sends is used."""
        _, _, entry = await read_entry(request)
        result = entry.get("result")
        if not (isinstance(result, dict) and result.get("columns")):
            raise ApiError(404, "이 답에는 결과 표가 없습니다.", "not_found")
        needs_xlsx()
        return attachment(await blocking(xlsx.table_file, result), xlsx.XLSX_TYPE,
                          f"{file_stem(entry.get('question'))}.xlsx")

    @api
    async def download_answer(request):
        """One answer as a workbook: the question and answer, its table, the SQL (unless `sql=0`) and 근거."""
        _, _, entry = await read_entry(request)
        if entry.get("error"):
            raise ApiError(404, "내보낼 답이 없습니다.", "not_found")
        needs_xlsx()
        return attachment(await blocking(xlsx.chat_file, [entry], with_sql(request)), xlsx.XLSX_TYPE,
                          f"{file_stem(entry.get('question'))}.xlsx")

    @api
    async def preview(request):
        _, _, entry = await read_entry(request)
        number = request.path_params["n"]
        page = None
        if number.isascii() and number.isdigit() and len(number) <= 6:
            page = htmlapp.source(str(entry.get("text") or ""), int(number))
        if page is None:
            raise ApiError(404, "HTML 블록이 없습니다.", "not_found")
        if len(page) > MAX_HTML:
            raise ApiError(413, "HTML 블록이 너무 커서 미리 볼 수 없습니다.", "too_large")
        return Response(preview_page(htmlapp.defused(page)), media_type="text/html")

    @api
    async def draw(request):
        _, _, entry = await read_entry(request)
        found = [text for lang, text, _ in md.fences(str(entry.get("text") or "")) if lang == "svg"]
        number = request.path_params["n"]
        if not (number.isascii() and number.isdigit() and len(number) <= 6 and int(number) < len(found)):
            raise ApiError(404, "SVG 블록을 그릴 수 없습니다.", "not_found")
        if len(found[int(number)]) > MAX_HTML:
            raise ApiError(413, "SVG 블록이 너무 커서 그릴 수 없습니다.", "too_large")
        if not svg.safe(found[int(number)]):
            raise ApiError(404, "SVG 블록을 그릴 수 없습니다.", "not_found")
        return Response(svg.page(found[int(number)]), media_type="text/html")

    @api
    async def show_settings(request):
        return await backends.overview(refresh=request.query_params.get("refresh") == "1")

    def limits_changed(data: dict) -> bool:
        """Whether a settings change would alter time limits, 대화 세션 유지 or the live ceiling (a save that
        sends them back as they are, as the answers screen does, changes nothing)."""
        try:
            now = backends.load_settings()[0]
            if "answer_limit" in data:
                return True
            if "answer_retries" in data:  # how many times a question is paid for again: this PC's own
                try:
                    return retry.check(data["answer_retries"]) != now.get("answer_retries")
                except ValueError:
                    return True
            if "time_limits" in data and waits.update(now.get("time_limits"), data["time_limits"]) != now.get("time_limits"):
                return True
            if "live_ceiling" in data and backends.check_live_ceiling(data["live_ceiling"]) != now.get("live_ceiling"):
                return True
            given = data.get("keep_session")
            return "keep_session" in data and (not isinstance(given, dict) or {**now.get("keep_session", {}), **given} != now.get("keep_session"))
        except Exception:  # a value that cannot be compared is a change
            return True

    @api
    async def put_settings(request):
        data = await body(request)
        if "outlook_close" in data:
            raise ApiError(400, "Outlook 자동 종료는 설정 › 메일에서 직접 확인해 주세요.")
        if limits_changed(data):
            here_only(request)  # how long a run may take, whether sessions are kept, what live reading may reach: this PC's own
        no_ask_and_no_test()  # no await until the file is written
        given = data.get("keep_session")
        off = isinstance(given, dict) and given.get("on") is False
        if off:
            no_kept_run()
        try:
            backends.update_settings(data)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        if off:  # turning it off also clears
            keepsession.clear_all()
            await keepsession_run.close_all()
        return await backends.overview()

    def no_kept_run() -> None:
        """Clearing or stopping under a running turn would take its run folder or server away."""
        if keepsession._held:
            raise ApiError(409, "AI가 답하거나 글을 쓰는 중에는 바꿀 수 없습니다. 끝난 뒤 다시 누르세요.", "busy")

    async def sessions_view() -> dict:
        setting = keepsession.check(backends.load_settings()[0].get("keep_session"))
        return {"setting": setting, **await blocking(keepsession.listing), "pool": keepsession_run.view()}

    @api
    async def show_sessions(request):
        return await sessions_view()

    @api
    async def clear_sessions(request):
        no_kept_run()
        done = keepsession.clear_all()
        await keepsession_run.close_all()
        return {**await sessions_view(), "cleared": done}

    @api
    async def stop_sessions(request):
        no_kept_run()
        await keepsession_run.close_all()
        return await sessions_view()

    @api
    async def put_direct(request):
        data = await body(request)
        no_ask_and_no_test()
        try:
            backends.update_settings({"direct": data})
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return await backends.overview()

    @api
    async def put_direct_secret(request):
        data = await body(request)
        no_ask_and_no_test()
        try:
            backends.set_direct_secret(data.get("secret"))  # the answer never carries it
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return await backends.overview()

    @api
    async def delete_direct_secret(request):
        no_ask_and_no_test()
        backends.clear_direct_secret()
        return await backends.overview()

    @api
    async def grant_direct_consent(request):
        data = await body(request)
        no_ask_and_no_test()
        try:
            backends.grant_direct_consent(data.get("host"))
        except ValueError as exc:
            raise ApiError(409, str(exc), "stale") from None
        return await backends.overview()

    @api
    async def app_consent(request):
        data = await body(request)
        no_ask_and_no_test()
        name = data.get("backend")
        if not isinstance(name, str):
            raise ApiError(400, "backend: 문자열이어야 합니다.")
        try:
            if data.get("revoke") is True:
                backends.revoke_app_consent(name)
            else:
                boxes = data.get("boxes") if isinstance(data.get("boxes"), dict) else {}
                backends.grant_app_consent(name, data.get("login"), boxes)
        except ValueError as exc:
            raise ApiError(409, str(exc), "stale") from None
        return await backends.overview()

    @api
    async def app_bin(request):
        """The executable of an app named by the person (checked by its `--version`), or cleared."""
        data = await body(request)
        no_ask_and_no_test()
        try:
            await blocking(backends.set_app_bin, data.get("backend"), data.get("path"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        except backends.BackendError as exc:
            raise ApiError(409, str(exc)) from None
        return await backends.overview(refresh=True)

    @api
    async def app_env(request):
        """The company environment (address and credential variables) agreed to as shown, or withdrawn."""
        data = await body(request)
        no_ask_and_no_test()
        names, origins = data.get("names"), data.get("origins")
        try:
            await blocking(backends.set_env_consent, data.get("backend"), names, origins, data.get("revoke") is True)
        except ValueError as exc:
            raise ApiError(409, str(exc), "stale") from None
        except backends.BackendError as exc:
            raise ApiError(409, str(exc)) from None
        return await backends.overview(refresh=True)

    @api
    async def proof_override(request):
        """'그래도 사용' of an app connection whose background check failed, or taking it back."""
        data = await body(request)
        no_ask_and_no_test()
        try:
            await blocking(backends.set_override, data.get("backend"), data.get("on"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        except backends.BackendError as exc:
            raise ApiError(409, str(exc)) from None
        return await backends.overview()

    @api
    async def use_tested(request):
        """One click: the connection and model of a passing test become the default."""
        data = await body(request)
        no_ask_and_no_test()
        try:
            await blocking(backends.use_tested, data.get("backend"), data.get("model"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        except backends.BackendError as exc:
            raise ApiError(409, str(exc)) from None
        return await backends.overview()

    @api
    async def app_wider(request):
        """A wider use of an app connection switched on (with its consent) or off, or its caps changed."""
        data = await body(request)
        name = data.get("backend")
        if name not in apps.ADAPTERS:
            raise ApiError(400, "없는 앱 연결입니다.")
        try:
            if "feature" in data:
                await blocking(app_usage.set_feature, name, data.get("feature"), data.get("on"), data.get("agreed") is True)
            if "caps" in data:
                caps = data["caps"] if isinstance(data["caps"], dict) else {}
                await blocking(app_usage.set_caps, name, caps.get("hour"), caps.get("day"))
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        except OSError as exc:
            raise ApiError(500, f"설정을 저장하지 못했습니다 ({exc.strerror}).") from None
        return await backends.overview()

    @api
    async def list_direct_models(request):
        """The models the server lists, read with the stored key. Nothing is saved."""
        section = (await blocking(backends.load_settings))[0]["direct"]
        if problem := direct.problem(section, models=False):
            raise ApiError(409, problem, "direct_not_ready")  # no address, another address's key, no consent
        try:
            return {"models": await asyncio.to_thread(direct.fetch_models, section)}
        except direct.DirectError as exc:
            raise ApiError(400, str(exc), "direct_error") from None

    async def run_test(choice: backends.Choice) -> None:
        try:
            test["result"] = await backends.prove(choice, lambda steps: test.update(steps=steps))
            if test["result"]["ok"]:  # kept without another click: the default, when there is no usable one
                test["saved"] = await blocking(backends.adopt_passing, choice.backend, choice.model)
            test["report"] = await backends.report(test["result"])
        except backends.BackendError as exc:
            test["error"] = str(exc)
        except Exception as exc:
            traceback.print_exc()
            test["error"] = f"내부 오류: {type(exc).__name__}"

    async def run_all(choice: backends.Choice, items: list, at_once: int) -> None:
        """The same test as for one model, for each listed one, a few at a time."""
        slot = asyncio.Semaphore(at_once)

        async def one(item: dict) -> None:
            async with slot:
                item["state"] = "run"

                def told(steps: list) -> None:
                    item["step"] = next((s["label"] for s in steps if s["state"] == "run"), item["step"])

                try:
                    result = await backends.prove(backends.Choice(choice.backend, item["id"], choice.source), told)
                except backends.BackendError as exc:
                    item.update(state="fail", reason=str(exc))
                    return
                except Exception as exc:
                    traceback.print_exc()
                    item.update(state="fail", reason=f"내부 오류: {type(exc).__name__}")
                    return
                failed = next((s for s in result["steps"] if s["state"] == "fail"), None)
                reason = result.get("error") or (
                    f"{failed['code']} {failed['label']}: {failed['hint'] or failed['detail']}" if failed else "")
                item.update(state="ok" if result["ok"] else "fail", step="",
                            reason="" if result["ok"] else reason or "연결 테스트를 통과하지 못했습니다.")

        await asyncio.gather(*(one(item) for item in items))
        passing = [item["id"] for item in items if item["state"] == "ok"]
        if passing:  # the best of them: the connection's own default model when it passed, else the first listed
            resolved = ((await backends.catalog()).get("default") or {}).get("resolved")
            best = resolved if resolved in passing else passing[0]
            test["saved"] = await blocking(backends.adopt_passing, choice.backend, best)

    def test_ended(task: asyncio.Task) -> None:
        test["running"] = False
        if task.cancelled():
            test["error"] = "중지했습니다."
            test["steps"] = [{**step, "state": "skip"} if step["state"] in ("wait", "run") else step
                             for step in test["steps"]]
            for item in test["all"] or []:
                if item["state"] in ("wait", "run"):
                    item.update(state="skip", step="")

    async def stop_test() -> None:
        test["task"].cancel()
        await asyncio.wait([test["task"]], timeout=10)

    async def test_model(request: Request) -> str | None:
        """The model a test is asked for (the body is optional), after checking it against the catalog."""
        raw = await request.body()
        if not raw.strip():
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise ApiError(400, "요청 본문이 JSON 객체가 아닙니다.")
        model = data.get("model") or None
        if model is None:
            return None
        here = (await blocking(backends.current))[1].backend
        if here in apps.ADAPTERS and hasattr(apps.ADAPTERS[here], "aliases"):  # an alias or a typed-in ID: spelling only
            try:
                return backends.check_model(model, here)
            except ValueError as exc:
                raise ApiError(400, str(exc), "bad_choice") from None
        cat = await backends.catalog()
        problem = backends.check_choice(model, None, cat, to_test=True) if cat["supported"] else cat["reason"]
        if problem:
            raise ApiError(400, problem, "bad_choice")
        return model

    @api
    async def start_test(request):
        model = await test_model(request)
        _, choice, _ = await blocking(backends.current)
        no_ask_and_no_test()  # no await from here to the task
        if backends.BACKENDS.get(choice.backend) is None:
            raise ApiError(400, backends.CLI_ONLY)
        if model:  # this model only: the saved default stays as it is
            choice = backends.Choice(choice.backend, model, choice.source)
        test.update(running=True, steps=[], result=None, report=None, error=None, model=model, all=None, saved=None,
                    connection=choice.backend,
                    started_at=dt.datetime.now().astimezone().isoformat(timespec="seconds"))
        test["task"] = asyncio.create_task(run_test(choice))
        test["task"].add_done_callback(test_ended)
        return {}, 202

    @api
    async def start_test_all(request):
        data = await body(request)
        at_once = data.get("concurrency", 3)
        if type(at_once) is not int or not 1 <= at_once <= 6:
            raise ApiError(400, "concurrency: 1~6 사이의 정수여야 합니다.")
        _, choice, _ = await blocking(backends.current)
        if backends.BACKENDS.get(choice.backend) is None or choice.backend in apps.ADAPTERS:
            raise ApiError(400, "OpenCode 연결에서만 전체 모델을 테스트할 수 있습니다.")
        cat = await backends.catalog()
        if not (cat["supported"] and cat["models"]):
            raise ApiError(409, cat["error"] or cat["reason"] or "OpenCode가 알려 준 모델이 없습니다.", "no_models")
        no_ask_and_no_test()  # no await from here to the task
        items = [{"id": m["id"], "state": "wait", "step": "", "reason": ""} for m in cat["models"]]
        test.update(running=True, steps=[], result=None, report=None, error=None, model=None, all=items, saved=None,
                    connection=choice.backend,
                    started_at=dt.datetime.now().astimezone().isoformat(timespec="seconds"))
        test["task"] = asyncio.create_task(run_all(choice, items, at_once))
        test["task"].add_done_callback(test_ended)
        return {"total": len(items)}, 202

    @api
    async def show_test(request):
        return {key: test[key] for key in ("running", "steps", "result", "report", "error", "model", "all", "saved")}

    @api
    async def make_diagnosis(request):
        """`askdb doctor` for people who do not use a terminal: the last connection test if
        there is one, otherwise the checks that send nothing to a model."""
        if test["running"]:
            raise ApiError(409, "연결 테스트가 끝난 뒤에 다시 누르세요.", "busy")
        pictures = await blocking(imgjob.diagnosis, [Project(workspace / name) for name in project_names()])
        if test["report"]:
            return {"text": test["report"] + pictures}
        _, choice, _ = await blocking(backends.current)
        if choice.backend not in apps.ADAPTERS:
            choice = backends.Choice("opencode", choice.model if choice.backend == "opencode" else None, "auto")
        proof = await backends.prove(choice, model_run=False)
        return {"text": await backends.report(proof) + pictures}

    @api
    async def cancel_test(request):
        if not test["running"]:
            return {"cancelled": False}
        await stop_test()
        return {"cancelled": True}

    @contextlib.asynccontextmanager
    async def lifespan(app):
        if control is not None:
            control.attach(app, asyncio.get_running_loop())
        # Setup mode runs nothing: no workspace, so nothing to sync or back up.
        scheduler = asyncio.create_task(run_scheduler(ctx) if place.usable else asyncio.sleep(0))
        scheduler_task.append(scheduler)
        tending = asyncio.create_task(tend_sessions())
        for hook in startup_hooks if place.usable else ():
            await hook()
        yield
        tending.cancel()
        for hook in shutdown_hooks:  # a running move: cancelled and waited for before anything else ends
            await hook()
        await asyncio.to_thread(vectors.stop_all)
        for task in scheduler_task:  # the first one, or the one started again after a failed move
            task.cancel()
        polling = ctx.repo.get("poll")
        if polling is not None:  # with the scheduler, in this turn: neither can start a job after this
            polling.cancel()
        asked = [item for hub in hubs.values() for item in hub.asks.values()]
        for item in asked:  # all before anything is awaited: a freed slot must not start a queued one
            item.stop()
        jobs = [task for hub in hubs.values()
                for task in (hub.eval.get("task"), hub.wiki.get("task"), hub.wiki_index.get("task"),
                             hub.wiki_text.get("task"), *(s["task"] for s in aijobs.running(hub)))
                if task is not None and not task.done()]  # evaluations and wiki builds
        for task in jobs:
            task.cancel()
        await asyncio.wait(scheduler_task, timeout=10)  # before the syncs are ended: it starts them
        if test["running"]:
            await stop_test()
        await repo_watch.shutdown(ctx)  # the jobs and their git processes
        tasks = [item.task for item in asked] + jobs
        for hub in hubs.values():
            if hub.proc is not None:
                hub.sync["cancelled"] = True
                await terminate(hub.proc)
            if hub.sync_task is not None and not hub.sync_task.done():
                hub.sync_task.cancel()
                tasks.append(hub.sync_task)
        if tasks:
            await asyncio.wait(tasks, timeout=10)
        await keepsession_run.close_all()  # no kept session server outlives askdb
        keepsession_run.shutdown()
        if control is not None:
            control.detach()

    async def notices(request):
        from . import pst

        return JSONResponse({"notices": await blocking(pst.notices)})

    @api
    async def show_progress(request):
        """예상 시간 of what runs now (the status bar). This PC only: it names the runs."""
        here_only(request)
        return progress.snapshot()

    @api
    async def act_progress(request):
        """중지 / 건너뛰기 / 계속 기다리기 of one run."""
        here_only(request)
        action = (await body(request)).get("action")
        if action not in ("stop", "skip", "wait", "continue"):
            raise ApiError(400, "action 은 stop, skip, wait, continue 중 하나입니다.")
        if not progress.act(request.path_params["rid"], action):
            raise ApiError(404, "그 작업은 이미 끝났거나 그 동작을 할 수 없습니다.", "not_found")
        return {}

    async def http_error(request, exc):
        return JSONResponse({"error": exc.detail, "code": "http"}, exc.status_code)

    base = "/api/projects/{id}"
    routes = [Route("/", index), Mount("/static", AppStatic(directory=STATIC)),
              Route(ports.HELLO_PATH, launch_hello), Route(REMOTE_PAGE, remote_page),
              Route(REMOTE_ENTER, remote_enter, methods=["POST"]),
              Route("/api/status", status), Route("/api/notices", notices)]
    routes += [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", "/api/progress", show_progress), ("POST", "/api/progress/{rid}", act_progress),
        ("GET", "/api/settings", show_settings), ("PUT", "/api/settings", put_settings),
        ("GET", "/api/settings/sessions", show_sessions), ("POST", "/api/settings/sessions/clear", clear_sessions),
        ("POST", "/api/settings/sessions/stop", stop_sessions),
        ("PUT", "/api/settings/direct", put_direct), ("PUT", "/api/settings/direct/secret", put_direct_secret),
        ("DELETE", "/api/settings/direct/secret", delete_direct_secret),
        ("POST", "/api/settings/direct/consent", grant_direct_consent),
        ("POST", "/api/settings/app/consent", app_consent), ("POST", "/api/settings/app/wider", app_wider),
        ("POST", "/api/settings/app/bin", app_bin), ("POST", "/api/settings/app/env", app_env),
        ("POST", "/api/settings/use", use_tested), ("POST", "/api/settings/override", proof_override),
        ("POST", "/api/settings/direct/models", list_direct_models),
        ("POST", "/api/settings/image-model", put_image_model),
        ("GET", base + "/image-support", show_image_support),
        ("GET", base + "/chats/{cid}/images/{name}", show_picture),
        ("POST", "/api/settings/test", start_test), ("GET", "/api/settings/test", show_test),
        ("POST", "/api/settings/test/cancel", cancel_test),
        ("POST", "/api/settings/test/all", start_test_all), ("POST", "/api/doctor", make_diagnosis),
        ("POST", "/api/projects", create_project), ("GET", base, show_project),
        ("PUT", f"{base}/name", rename_project),
        ("POST", base + "/sync", start_sync), ("POST", base + "/sync/cancel", cancel_sync),
        ("GET", base + "/after-sync", show_after), ("PUT", base + "/after-sync/settings", put_after_settings),
        ("DELETE", base + "/after-sync/{iid}", cancel_after), ("POST", base + "/after-sync/{iid}/retry", retry_after),
        ("GET", base + "/sync/details", sync_details), ("POST", base + "/sync/exclusion", sync_exclusion),
        ("GET", base + "/review", show_review), ("POST", base + "/skipped/retry", retry_skipped),
        ("POST", base + "/review/joins", review_join),
        ("POST", base + "/review/metrics", review_metric), ("POST", base + "/sql", sql),
        ("GET", base + "/chats", list_chats), ("POST", base + "/chats", create_chat),
        ("GET", base + "/chats/search", search_chats),  # before "{cid}", which would take it
        ("GET", base + "/chats/{cid}", show_chat), ("PATCH", base + "/chats/{cid}", update_chat),
        ("POST", base + "/note-chats/{cid}/ask", ask),
        ("DELETE", base + "/chats/{cid}", delete_chat), ("POST", base + "/chats/{cid}/ask", ask),
        ("POST", base + "/chats/cancel-all", cancel_all), ("GET", "/api/models", list_models),
        ("POST", base + "/chats/{cid}/cancel", cancel_ask), ("POST", base + "/chats/{cid}/compact", compact_chat),
        ("POST", base + "/chats/{cid}/continue", continue_chat), ("GET", base + "/chats/{cid}/export.md", export_chat),
        ("GET", base + "/chats/{cid}/export.xlsx", export_chat_xlsx),
        ("GET", base + "/chats/{cid}/markdown", copy_markdown),
        ("POST", base + "/chats/{cid}/entries/{eid}/edit", edit_answer),
        ("GET", base + "/chats/{cid}/entries/{eid}/result.xlsx", download_result),
        ("GET", base + "/chats/{cid}/entries/{eid}/answer.xlsx", download_answer),
        ("GET", base + "/chats/{cid}/entries/{eid}/deck", show_deck),
        ("GET", base + "/chats/{cid}/entries/{eid}/deck.pptx", download_deck),
        ("GET", base + "/chats/{cid}/entries/{eid}/html/{n}", preview),
        ("GET", base + "/chats/{cid}/entries/{eid}/svg/{n}", draw))]
    def here_only(request: Request) -> None:
        """Refuse another PC's request for what reads this PC's own files and mailbox, or runs its browser
        or live reading (`FROM_HERE_ONLY` is for whole paths; this one for a part of a route)."""
        tunnel = control is not None and control.socket_path  # a tunnel's end counts as this PC (Guard)
        if not tunnel and not lanaccess.arrived_locally(request.scope):
            raise ApiError(403, web_access.FROM_HERE_ONLY, "from_here_only")

    ctx = Context(
        here_only=here_only,
        open_project=open_project, open_store=open_store, path_id=path_id, chat_node=chat_node,
        hubs=hubs, workspace=workspace, slots=slots, limit=limit, base=base,
        api=api, body=body, blocking=blocking, string=string, boolean=boolean, patterns=patterns,
        folder_target=folder_target, github_target=github_target, site_target=site_target,
        ApiError=ApiError, edit_ok=edit_ok, refuse_sync=refuse_sync, queue_or_run=queue_or_run,
        stop_sync_and_wait=stop_sync_and_wait, reading=reading, reads=reads, begin_sync=begin_sync, queue_runners={},
        extra_hooks=extra_hooks, answer_hooks=answer_hooks, plain_hooks=plain_hooks,
        open_named=open_named, project_names=project_names, run_sync=run_sync, new_sync_state=new_sync_state,
        answer=answer, run_ask=run_ask, new_ask=Ask, testing=testing, warehouse_state=warehouse_state, sync_command=sync_command,
        place=place, maintenance=maintenance, activity=activity, activity_hooks=activity_hooks,
        shutdown_hooks=shutdown_hooks, startup_hooks=startup_hooks, app_state=app_state, control=control,
        restart=restart, stop_scheduler=stop_scheduler, start_scheduler=start_scheduler, attachment=attachment, file_stem=file_stem,
        scheduler_task=scheduler_task, repo={"poll": None}, test=test, boot=boot)
    for module in (web_chats, web_chats_tree, web_cats, web_material, web_files, web_diff, web_auto, web_backup, web_evals,
                    web_wiki, web_wiki_tree, web_wiki_organize, web_wiki_ai, web_wiki_guide, web_wiki_limits, aijobs, web_show, web_media, web_data, web_repo, web_github, web_share, web_saved,
                    web_corrections, web_wiki_chat, web_note_chat, web_board, web_reports, web_wiki_more, web_net, web_vectors, web_jobs,
                    web_spectrust, web_htmlapp, web_catalog, web_images, web_account, web_access, web_pick, web_connections, web_relpics, web_visualplan, web_outlook, web_dash, web_dashapp, web_wiki_apps, web_koguard, web_research, web_autoorg, web_ext,
                    web_sched, web_peer, web_peerinbox, web_peersubs, web_peerhub, web_hub, web_autopilot, web_wiki_schedule, web_mindmap,
                    web_wiki_confirm, web_stats, web_calendar, web_writing):
        routes.extend(module.routes(ctx))
    app = Starlette(routes=routes, lifespan=lifespan, exception_handlers={HTTPException: http_error},
                    middleware=[Middleware(Guard, port=port, token=token, state=maintenance, control=control,
                                                lan=gate)])
    app.state.hubs, app.state.new_ticket, app.state.place, app.state.ctx = hubs, new_ticket, place, ctx
    app.state.activity = activity
    for name, value in app_state.items():
        setattr(app.state, name, value)
    app.state.restart = None  # set by `serve`: ends this app so that the next one starts
    app.state.lan, app.state.port = gate, port
    return app


def listen(port: int | None) -> socket.socket:
    """127.0.0.1 on `port` if free, else the next free one, else one the system picks: a busy port
    never stops askdb, and askdb never touches whoever holds it (`ports.bind`)."""
    return ports.bind("127.0.0.1", port)


def listen_unix(path: str) -> socket.socket:
    """A socket only this account can open. The caller has made the folder private and removed a
    socket a dead server left behind."""
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind(path)
        os.chmod(path, 0o600)
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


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


def recover_moves() -> dict | None:
    """Finish or ask about a move a crash interrupted (design §4.5), before the place is resolved.
    None, or what the setup screen must ask (`move.recover`)."""
    from . import move

    return move.recover()


def start_place(argument: Path | None) -> location.Place:
    """Resolve where the projects are, and make a usable place real (folder 0700, marker)."""
    try:
        pending = recover_moves()
    except location.Held:  # a move is running in another askdb: that one is the place to look
        raise SystemExit("다른 askdb가 저장 위치를 옮기는 중입니다. 그 창을 쓰거나 끝난 뒤 다시 실행하세요.") from None
    except Exception as exc:  # the setting or a marker cannot be written: say so, do not crash every start
        trouble = getattr(exc, "message", None) or str(exc) or type(exc).__name__
        place = location.resolve(argument, osdep.frozen())
        return location.Place(place.path, place.origin, "unusable", None,
                              {"problem": f"끝나지 않은 옮기기를 정리하지 못했습니다: {trouble}"})
    place = location.resolve(argument, osdep.frozen())
    if pending:  # an unfinished move outranks whatever the setting says: one question first
        place = location.Place(Path(pending["path"]), place.origin, pending["state"], None,
                               {"to": pending.get("to"), "move": pending["move"]})
    if place.usable:
        try:
            place = location.prepare(place)
        except OSError as exc:  # a read-only disk, a folder without permission
            place = location.Place(place.path, place.origin, "unusable", None,
                                   {"problem": f"이 폴더에 쓸 수 없습니다 ({exc.strerror or type(exc).__name__})."})
    if not place.usable and place.origin == "cli":  # a script must not hang on a question nobody sees
        raise SystemExit(place.detail.get("problem") or SETUP_TEXT.get(place.state, NO_WORKSPACE).format(**{
            "to": place.detail.get("to") or ""}))
    return place


SETUP_TEXT = {"missing": "폴더가 없습니다. 디스크가 연결되어 있는지 확인하세요.",
              "mismatch": "같은 경로에 다른 폴더가 있습니다. 다른 디스크가 연결된 것일 수 있습니다.",
              "moved": "이 폴더는 {to} 로 옮겨졌습니다.", "incoming": "옮기다가 끝나지 않은 폴더입니다.",
              "lost": "옮긴 위치를 찾을 수 없습니다."}


def reopen_running(place, open_browser: bool, window: str) -> bool:
    """Another askdb of this account already serves `place`: open its address (checked with the
    runtime file's secret) instead of failing. False when none answers (the stale file is gone)."""
    found = ports.running(place.path)
    if found is None:
        return False
    if found.get("version") != __version__:
        raise SystemExit("다른 버전의 askdb가 이 저장 위치를 사용 중입니다. 작업을 저장한 뒤 기존 askdb 앱과 "
                         f"서버를 종료하고 새 폴더에서 askdb {__version__}을 다시 실행하세요.")
    print(f"이 저장 위치는 이미 실행 중인 askdb가 쓰고 있습니다: {found['url']}\n그 창을 엽니다.", flush=True)
    if open_browser:
        open_ui(found["open"], window)
    return True


def lan_socket(port: int, control):
    """(socket or None, Gate) for access from other PCs: never for the remote daemon or a tunnel's Unix
    socket (`control.local_child`), and only when the person turned it on (`lanaccess`). The desktop
    app's own child is this PC's server like `askdb web`."""
    if not local_child(control):
        return None, lanaccess.Gate()
    try:
        return lanaccess.open_socket(lanaccess.settings(), port)
    except Exception as exc:  # reading the adapters must never stop the local start
        return None, lanaccess.Gate(problem=f"다른 PC에서 열기를 준비하지 못했습니다: {exc}")


def tell_lan(gate) -> None:
    if gate.problem:
        print(gate.problem, flush=True)
    if gate.on:
        for url in gate.urls:
            print(f"다른 PC에서: {url}remote#{gate.key}", flush=True)
        print("  접속 키가 들어 있는 주소입니다. 믿을 수 있는 사람에게만 보내세요.", flush=True)
        print("  " + lanaccess.FIREWALL.format(port=gate.port), flush=True)


def serve(workspace: Path | None, port: int | None = None, open_browser: bool = True, window: str = "browser",
          control=None) -> None:
    """Resolve the place, hold its lock, and serve; a request may ask for a fresh app on another
    place (design §4.6): then the same socket, port and token serve the next one.

    `port` is a wish (`ports.preferred`): a busy one is passed over. When another askdb of this
    account already serves the place, its address is opened instead (`reopen_running`).

    With `control` (the desktop app's child or the remote daemon, design-desktop-app §2) nothing is
    printed that signs anyone in: the caller gets one-use tickets instead."""
    chosen = os.environ.get("ASKDB_WINDOW", "").strip().lower()
    window = chosen if chosen in ("app", "browser") else window

    def refuse(code: str, message: str):
        if control is not None:
            control.fail(code, message)
        return SystemExit(message)

    try:
        place = start_place(workspace)
    except SystemExit as exc:
        raise refuse("unusable_place", str(exc.code)) from None
    held = None
    if place.usable:
        try:
            held = location.hold(place.path)
        except location.Held as exc:
            if control is None and reopen_running(place, open_browser, window):
                return
            raise refuse("held", exc.message) from None
        except OSError as exc:
            place = location.Place(place.path, place.origin, "unusable", None,
                                   {"problem": f"이 폴더에 쓸 수 없습니다 ({exc.strerror or type(exc).__name__})."})
    token, launch = secrets.token_urlsafe(32), ports.new_secret()
    wanted = ports.preferred(place.path if place.usable else None, port)
    if control is not None and control.socket_path:
        sock, port = listen_unix(control.socket_path), 0
    else:
        sock = listen(wanted)
        port = sock.getsockname()[1]
    if control is not None:
        control.port, control.data = port, str(place.path)
        control.start()
    address = f"http://127.0.0.1:{port}/"
    first, written, extra, gate = True, None, None, lanaccess.Gate()
    try:
        while True:
            if held is not None:  # the port, now that it is known
                with contextlib.suppress(OSError):
                    held.seek(0)
                    held.write(b"\n" + json.dumps({"pid": os.getpid(), "port": port}).encode("utf-8"))
                    held.truncate()
                    held.flush()
            if extra is not None:  # a restart reads the switch again
                extra.close()
            extra, gate = lan_socket(port, control) if port else (None, lanaccess.Gate())
            if held is not None and port:
                if written is not None and written != place.path:
                    ports.remove_runtime(written, os.getpid())
                with contextlib.suppress(OSError):
                    ports.write_runtime(place.path, port, launch, [address, *gate.urls])
                    written = place.path
            app = create_app(place, port, token, control, lan=gate, launch=launch)
            if first:  # where everything is, once: paths only (design: settings in one account folder)
                for line in account.startup_lines(None):
                    print(line, flush=True)
                trouble = account.probe()
                if trouble is not None:  # loud, with the fix; never a temporary folder instead
                    print(f"!! {account.unwritable(account.folder(), OSError(0, trouble))}", file=sys.stderr, flush=True)
            if place.origin != "cli" or not first:  # a folder typed on the command line is known already
                print(f"프로젝트 저장 위치: {place.path} ({place.how})", flush=True)
            if first and control is None:
                if port != wanted:
                    print(f"포트 {wanted}번은 다른 프로그램이 쓰고 있어 {port}번으로 열었습니다.", flush=True)
                print(f"askdb 웹: {address}?token={token}\n종료: Ctrl+C", flush=True)
                tell_lan(gate)
                if open_browser:
                    open_ui(f"{address}?ticket={app.state.new_ticket()}", window)
                first = False
            elif control is None:
                tell_lan(gate)
            # No `reload` or `workers`: with them uvicorn's loop on Windows cannot start child processes.
            config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on")
            server = uvicorn.Server(config)
            again = []

            def restart(server=server, again=again) -> None:
                again.append(True)
                server.should_exit = True
            app.state.restart = restart
            if control is not None:
                control.server, control.data = server, str(place.path)
                if control.stopping:
                    break
            with contextlib.suppress(KeyboardInterrupt):  # uvicorn re-raises Ctrl+C after shutting down
                server.run(sockets=[sock.dup(), *([extra.dup()] if extra is not None else [])])  # uvicorn closes the sockets it is given
            if not again or control is not None and control.stopping:
                break
            if held is not None:
                location.release(held)
                held = None
            place = start_place(None if place.origin != "cli" else place.path)
            if place.usable:
                try:
                    held = location.hold(place.path, port)
                except location.Held as exc:  # another askdb opened it meanwhile: say so on the page
                    place = location.Place(place.path, place.origin, "unusable", place.id, {"problem": exc.message})
                except OSError as exc:
                    place = location.Place(place.path, place.origin, "unusable", place.id,
                                           {"problem": f"이 폴더에 쓸 수 없습니다 ({exc.strerror or type(exc).__name__})."})
    finally:
        if written is not None:
            ports.remove_runtime(written, os.getpid())
        if held is not None:
            location.release(held)
        if extra is not None:
            extra.close()
        sock.close()
