"""Web server: a wiki note as a file and as a link from this PC (design wiki share §1.2, §2.5). `ctx` is
built by `web.create_app`.

What is previewed and what is downloaded are the same bytes: the build is kept here for a short
while and both routes hand it out. The browser only ever names a page of the listing, and no HTML
of its own is served.
"""
from __future__ import annotations

import contextlib
import re
import secrets
import socket
import time
from collections import OrderedDict
from functools import partial
from urllib.parse import quote

from starlette.responses import Response
from starlette.routing import Route

from . import appshot, chat_share, chats, keyword_note, netaddr, share, wiki, wiki_share
from .config import Project

KEPT, SECONDS = 2, 600  # builds of one project, and how long each stays
BUILD_ID = re.compile(r"b[0-9a-f]{10}")
EXPIRED = "미리보기가 만료되었습니다. 공유 창을 다시 여세요."
NO_PDF = ("이 PC에서 Microsoft Edge·Google Chrome을 찾지 못해 PDF 파일을 바로 만들 수 없습니다. "
          "브라우저의 인쇄 창에서 'PDF로 저장'을 고르세요.")


class _Pages(dict):
    """A stand-in for `faithful.View(shots=...)` that writes down every app page a build asks for (exactly
    the masked text the build draws) and has a picture of none."""

    def __init__(self):
        super().__init__()
        self.seen: list[str] = []

    def get(self, key, default=None):
        self.seen.append(key)
        return None


def chat_pdf(project, cid: str, sql: bool, turns) -> tuple[bytes, str, dict]:
    """(PDF, file name, report) of a conversation or some of its answers: the share file with each app
    as a picture of its first screen (`appshot`), printed by the PC's Edge or Chrome."""
    asked = _Pages()
    chat_share.build(project, cid, sql, turns=turns, shots=asked)
    shots = appshot.shots(asked.seen) if asked.seen else {}
    built = chat_share.build(project, cid, sql, turns=turns, shots=shots)
    pdf = appshot.print_pdf(built.data, built.report["title"])
    return pdf, built.name[:-len(".html")] + ".pdf", built.report


def builds(hub) -> OrderedDict:
    """id -> (until, Built), without those whose time is over."""
    kept = hub.share.setdefault("builds", OrderedDict())
    for bid in [bid for bid, (until, *_) in kept.items() if until <= time.monotonic()]:
        del kept[bid]
    return kept


def routes(ctx) -> list:
    control = ctx.control
    sharing = share.Sharing(lambda: [Project(ctx.workspace / name) for name in ctx.project_names()],
                            share.NOT_HERE if control is not None else None)

    async def startup():
        sharing.start_watching()

    ctx.startup_hooks.append(startup)
    ctx.shutdown_hooks.append(sharing.close)

    async def refused(call):
        try:
            return await call
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    def machine() -> dict:
        conf, why = share.settings(), sharing.why_not()
        local = [] if why else share.candidates()
        notes = netaddr.host_warnings(conf["host"], local) if conf["host"] else []
        return {"allowed": why is None, "why": why, "enabled": conf["enabled"] and why is None,
                "running": sharing.listener.running, "address": conf["address"], "port": conf["port"],
                "listening_port": sharing.listener.port if sharing.listener.running else None,
                "host": conf["host"], "host_notes": notes, "shown_host": sharing.host(),
                "default_expiry": conf["default_expiry"], "allow_unlimited": conf["allow_unlimited"],
                "clock_unsure": sharing.clock.unsure, "problem": sharing.problem}

    def overview() -> dict:
        links, now = [], time.time()
        for project in sharing.projects():
            links += [{**sharing.public(project, item, None, now), "project": project.root.name}
                      for item in share.rows(project) if share.live(item, now) or now - item["expires"] <= share.EXPIRED_KEEP]
        addresses = [] if sharing.why_not() else share.candidates()
        return {**machine(), "addresses": addresses, "links": links}

    @ctx.api
    async def show(request):
        return await ctx.blocking(overview)

    @ctx.api
    async def put(request):
        data = await ctx.body(request)
        if why := sharing.why_not():
            raise ctx.ApiError(403, why, "forbidden")
        conf = share.settings()
        enabled = ctx.boolean(data, "enabled", conf["enabled"])
        if enabled and not conf["enabled"] and not ctx.boolean(data, "consent", False):
            raise ctx.ApiError(400, share.NEEDS_CONSENT, "consent")
        port = data.get("port", conf["port"])
        if not share.valid_port(port):
            raise ctx.ApiError(400, "포트는 1024~65535의 숫자입니다.")
        address = data.get("address", conf["address"])
        host = conf["host"]
        if "host" in data:
            try:
                host = netaddr.clean_host(data["host"]) if data["host"] else None
            except netaddr.BadHost as exc:
                raise ctx.ApiError(400, str(exc), "bad_request") from None
        expiry = data.get("default_expiry", conf["default_expiry"])
        unlimited_ok = ctx.boolean(data, "allow_unlimited", conf["allow_unlimited"])
        if expiry not in (*share.CHOICES, "unlimited") or (expiry == "unlimited" and not unlimited_ok):
            raise ctx.ApiError(400, "기본 기한을 확인하세요. 무기한은 '무기한 링크 허용'을 켠 뒤에만 고릅니다.", "bad_request")
        if enabled and ("address" in data or "host" in data or address is None):
            found = await ctx.blocking(share.candidates)
            usable = [item["ip"] for item in found if item["usable"]]
            if address is None:  # never a virtual adapter: the personal address, or the typed host if it is one of this PC's
                address = netaddr.default_address(found)
                if address is None and host and share.kind_of(host) in ("lan", "tailscale") and host in usable:
                    address = host
            if address not in usable:  # the listener holds one of this PC's own addresses, whatever host the links say
                raise ctx.ApiError(409, share.BAD_ADDRESS if address else
                                   share.NO_ADDRESS + " 직접 입력한 주소로 열려도 이 PC의 주소 하나는 골라 두어야 합니다.", "share_refused")
        share.save_settings({"enabled": enabled, "address": address, "port": port, "allowed": conf["allowed"],
                             "host": host, "default_expiry": expiry, "allow_unlimited": unlimited_ok})
        if not enabled:
            await sharing.stop_all()
        else:
            await refused(sharing.apply())
        return await ctx.blocking(overview)

    @ctx.api
    async def stop(request):
        await sharing.stop_all()
        return await ctx.blocking(overview)

    @ctx.api
    async def start(request):
        await refused(sharing.resume_all())
        return await ctx.blocking(overview)

    def listing(project, path: str, store=None) -> dict:
        now = time.time()
        items = [item for item in share.rows(project)  # no path: every link of the project
                 if (not path or item["path"] == path) and (share.live(item, now) or now - item["expires"] <= share.EXPIRED_KEEP)]
        page_sha = None
        items_live = any(share.live(item, now) for item in items)
        if items_live and path.startswith(share.CHAT):
            with contextlib.suppress(chats.ChatError, OSError):
                cid = path[len(share.CHAT):]
                store._node(cid, "chat")
                page_sha = chat_share.source_sha(store.entries(cid))
        elif items_live and path:
            with contextlib.suppress(wiki.WikiError, OSError):
                page_sha = wiki.sha(wiki.find(project, path).raw)
        return {**machine(), "links": [sharing.public(project, item, page_sha, now) for item in items]}

    @ctx.api
    async def links(request):
        _, project, _, store = ctx.open_store(request)
        path = wiki.nfc(request.query_params.get("path", ""))[:400]
        return await ctx.blocking(listing, project, path, store)

    def kept_build(hub, bid):
        found = builds(hub).get(bid) if BUILD_ID.fullmatch(bid) else None
        if found is None:
            raise ctx.ApiError(404, EXPIRED, "not_found")
        return found

    def sid_of(request) -> str:
        sid = request.path_params["sid"]
        if not share.SHARE_ID.fullmatch(sid):
            raise ctx.ApiError(404, "없는 링크입니다.", "not_found")
        return sid

    def checked():
        try:
            sharing.check()
        except share.ShareError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    async def done(call, *args):
        try:
            return await ctx.blocking(call, *args)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    @ctx.api
    async def make(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        _, built, rel = kept_build(hub, ctx.string(data, "build", 20))
        checked()
        if rel.startswith(share.CHAT):  # the conversation may have been deleted since the preview
            ctx.open_store(request)[3]._node(rel[len(share.CHAT):], "chat")
        conf = share.settings()
        sid, token = await done(share.create, project, rel, built.data, built.source_sha,
                                ctx.string(data, "expires", 10), built.report.get("title"), sharing.host(),
                                data.get("at"), conf["allow_unlimited"], sharing.clock.now(),
                                built.report.get("policy"))
        try:
            await refused(sharing.run(project, sid, token))
        except BaseException:  # no row for a link that never ran
            await done(share.revoke, project, sid)
            raise
        return {"id": sid, "url": sharing.url(sid)}, 201

    @ctx.api
    async def refresh(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        _, built, rel = kept_build(hub, ctx.string(data, "build", 20))
        checked()
        await done(share.refresh, project, sid_of(request), rel, built.data, built.source_sha, built.report.get("policy"))
        await refused(sharing.apply())
        return {}

    @ctx.api
    async def rotate(request):
        _, project, _ = ctx.open_project(request)
        checked()
        sid = sid_of(request)
        token = await done(share.rotate, project, sid, sharing.host())
        sharing.tokens.pop(sid, None)
        await refused(sharing.run(project, sid, token))
        return {"url": sharing.url(sid)}

    @ctx.api
    async def resume(request):
        _, project, _ = ctx.open_project(request)
        checked()
        sid = sid_of(request)
        if not any(item["id"] == sid for item in share.rows(project)):
            raise ctx.ApiError(404, "없는 링크입니다.", "not_found")
        await refused(sharing.run(project, sid))
        return {}

    @ctx.api
    async def expiry(request):
        _, project, _ = ctx.open_project(request)
        checked()
        data = await ctx.body(request)
        sid = sid_of(request)
        end = await done(share.set_expiry, project, sid, ctx.string(data, "expires", 10, True),
                         sharing.clock.now(), data.get("at"), data.get("delta"), share.settings()["allow_unlimited"])
        await refused(sharing.apply())
        return {"expires": None if end >= share.FOREVER else end}

    @ctx.api
    async def reopen(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        _, built, rel = kept_build(hub, ctx.string(data, "build", 20))
        checked()
        sid = sid_of(request)
        await done(share.reopen, project, sid, rel, built.data, built.source_sha, ctx.string(data, "expires", 10),
                   sharing.clock.now(), data.get("at"), share.settings()["allow_unlimited"], built.report.get("policy"))
        await refused(sharing.run(project, sid))
        return {}

    @ctx.api
    async def clock_ok(request):
        sharing.clock.confirm()
        if sharing.problem == share.CLOCK_UNSURE:
            sharing.problem = None
        return await ctx.blocking(overview)

    def probe() -> dict:
        conf = share.settings()
        host, port = sharing.host(), sharing.listener.port or conf["port"]
        if not sharing.listener.running or not host:
            return {"ok": False, "message": "지금 열려 있는 링크가 없어 시험할 수 없습니다. 링크를 하나 만든 뒤 다시 하세요."}
        try:
            found = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            return {"ok": False, "message": f"이 PC가 '{host}' 이름을 찾지 못했습니다. 이름이나 주소를 확인하세요."}
        target = found[0][4][0]
        try:
            with socket.create_connection((target, port), timeout=3):
                pass
        except OSError:
            return {"ok": False, "message": f"{host}:{port} 에 이 PC에서도 연결되지 않습니다. 입력한 주소가 이 PC로 오는 주소가 아니거나, "
                    f"공유가 열린 주소({sharing.listener.address})와 다릅니다."}
        return {"ok": True, "message": f"이 PC에서 {host}:{port} 로 연결되었습니다. 다른 PC에서 열리는지는 확인하지 못했습니다. "
                "방화벽, 같은 네트워크·VPN 여부, 사용 중인 네트워크의 차단은 그 PC에서 직접 열어 봐야 압니다."}

    @ctx.api
    async def selftest(request):
        return await ctx.blocking(probe)

    @ctx.api
    async def revoke(request):
        _, project, _ = ctx.open_project(request)
        await done(share.revoke, project, sid_of(request))
        await refused(sharing.apply())
        return {}

    @ctx.api
    async def build(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        path, evidence = ctx.string(data, "path", 400), ctx.boolean(data, "evidence", False)
        try:
            built = await ctx.blocking(partial(wiki_share.build, project, path, None, evidence,
                                               keywords_mode=keyword_note.mode_of(data)))
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None
        kept, bid = builds(hub), "b" + secrets.token_hex(5)
        kept[bid] = (time.monotonic() + SECONDS, built, path)
        while len(kept) > KEPT:
            kept.popitem(last=False)
        return {"build": bid, "name": built.name, "report": built.report}

    @ctx.api
    async def build_chat(request):
        """The file of one conversation, with the person's options (SQL in or out, rows per table, apps
        running, the answer's rows in its apps, the pictures sent with questions)."""
        _, project, hub, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        store._node(cid, "chat")
        data = await ctx.body(request)
        rows = data.get("rows", 50)
        built = await done(partial(chat_share.build, project, cid, ctx.boolean(data, "sql", True), rows, None,
                                   ctx.boolean(data, "apps", True), ctx.boolean(data, "data", False),
                                   ctx.boolean(data, "photos", True), keywords_mode=keyword_note.mode_of(data)))
        kept, bid = builds(hub), "b" + secrets.token_hex(5)
        kept[bid] = (time.monotonic() + SECONDS, built, share.CHAT + cid)
        while len(kept) > KEPT:
            kept.popitem(last=False)
        return {"build": bid, "name": built.name, "report": built.report}

    @ctx.api
    async def export_pdf(request):
        """The PDF of a conversation (`turn`: one answer; with `upto=1` the start through it; `sql=0`: no SQL).
        409 when this PC has no Edge or Chrome: the screen then opens the browser's print window."""
        _, project, _, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        store._node(cid, "chat")
        query, turns = request.query_params, None
        turn = query.get("turn")
        if turn is not None:
            if not (turn.isascii() and turn.isdigit() and len(turn) <= 6 and int(turn) >= 1):
                raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
            turns = (1 if query.get("upto") in ("1", "true") else int(turn), int(turn))
        if not await ctx.blocking(appshot.available):
            raise ctx.ApiError(409, NO_PDF, "no_browser")
        try:
            pdf, name, report = await done(chat_pdf, project, cid, query.get("sql") != "0", turns)
        except appshot.NoBrowser:
            raise ctx.ApiError(409, NO_PDF, "no_browser") from None
        except appshot.RenderError as exc:
            raise ctx.ApiError(502, f"{exc} 브라우저의 인쇄 창에서 'PDF로 저장'을 고를 수 있습니다.", "render_failed") from None
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='', errors='replace')}",
            "X-Askdb-Apps": f"shot={int(report.get('apps_shot') or 0)};boxed={int(report.get('apps_boxed') or 0)}"})

    def held(request):
        _, _, hub = ctx.open_project(request)
        bid = request.path_params["bid"]
        found = builds(hub).get(bid) if BUILD_ID.fullmatch(bid) else None
        if found is None:
            raise ctx.ApiError(404, EXPIRED, "not_found")
        return found[1]

    @ctx.api
    async def preview(request):
        return Response(held(request).data, media_type="text/html")

    @ctx.api
    async def download(request):
        built = held(request)
        return Response(built.data, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(built.name, safe='', errors='replace')}"})

    base = ctx.base + "/wiki/share"
    books = ctx.base + "/wiki/shares"
    ctx.app_state["sharing"] = sharing
    return [Route(base + "/build", build, methods=["POST"]),
            Route(ctx.base + "/chats/{cid}/share/build", build_chat, methods=["POST"]),
            Route(ctx.base + "/chats/{cid}/export.pdf", export_pdf),
            Route(base + "/builds/{bid}", preview), Route(base + "/builds/{bid}/file", download),
            Route("/api/share", show), Route("/api/share", put, methods=["PUT"]),
            Route("/api/share/selftest", selftest, methods=["POST"]), Route("/api/share/clock", clock_ok, methods=["POST"]),
            Route("/api/share/stop", stop, methods=["POST"]), Route("/api/share/start", start, methods=["POST"]),
            Route(books, links), Route(books, make, methods=["POST"]),
            Route(books + "/{sid}/refresh", refresh, methods=["POST"]),
            Route(books + "/{sid}/rotate", rotate, methods=["POST"]),
            Route(books + "/{sid}/resume", resume, methods=["POST"]),
            Route(books + "/{sid}/expiry", expiry, methods=["PUT"]),
            Route(books + "/{sid}/reopen", reopen, methods=["POST"]),
            Route(books + "/{sid}", revoke, methods=["DELETE"])]
