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
import time
from collections import OrderedDict
from functools import partial
from urllib.parse import quote

from starlette.responses import Response
from starlette.routing import Route

from . import statlog
from . import appshot, chat_share, chats, dash_fs, keyword_note, netaddr, projname, qr, reach, share, tailnet, wiki, wiki_share
from .config import Project
from .control import local_child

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


def keep(hub, built, path: str) -> str:
    """Hold a build for ten minutes (the preview, the file and a link are all made from these bytes)."""
    kept, bid = builds(hub), "b" + secrets.token_hex(5)
    kept[bid] = (time.monotonic() + SECONDS, built, path)
    while len(kept) > KEPT:
        kept.popitem(last=False)
    return bid


def routes(ctx) -> list:
    control = ctx.control
    sharing = share.Sharing(lambda: [Project(ctx.workspace / name) for name in ctx.project_names()],
                            None if local_child(control) else share.NOT_HERE)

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
        mode = conf["mode"]
        port = sharing.listener.port if sharing.listener.running else conf["port"]
        usable = {item["ip"] for item in local if item["usable"]}
        personal_ready = (mode != "personal" or conf["address"] in usable or conf["host"] in usable
                          or (conf["address_auto"] and bool(netaddr.default_address(local))))
        return {"personal_ready": personal_ready, "allowed": why is None, "why": why, "enabled": conf["enabled"] and why is None,
                "running": sharing.listener.running, "address": conf["address"], "port": conf["port"],
                "listening_port": sharing.listener.port if sharing.listener.running else None,
                "host": conf["host"], "host_notes": notes, "shown_host": sharing.host(conf),
                "default_expiry": share.new_link_expiry(conf), "stored_expiry": conf["default_expiry"], "allow_unlimited": conf["allow_unlimited"],
                "clock_unsure": sharing.clock.unsure, "problem": sharing.problem,
                "mode": mode, "tailscale_host": conf["tailscale_host"], "stop_on_sleep": conf["stop_on_sleep"],
                "address_auto": conf["address_auto"], "open_confirmed": sharing.open_confirmed,
                "tailscale": tailnet.status() if mode == "tailscale" and why is None else None,
                "addr_version": sharing.addr_version(), "open_warning": share.OPEN_WARNING,
                "platform": reach.platform(),
                "firewall": reach.firewall_lines(port), "tailscale_note": tailnet.NOTE, "tailscale_who": tailnet.WHO}

    def overview() -> dict:
        links, now = [], time.time()
        for project in sharing.projects():
            title = projname.title_of(project.root)
            links += [{**sharing.public(project, item, None, now), "project": project.root.name, "project_name": title}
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
        mode = data.get("mode", conf["mode"])
        if mode not in share.MODES:
            raise ctx.ApiError(400, "공유 방식은 개인 IP, 테일스케일, 일반 오픈 공유 중 하나입니다.", "bad_request")
        hosting = data.get("tailscale_host", conf["tailscale_host"])
        if hosting not in ("name", "ip"):
            raise ctx.ApiError(400, "테일스케일 주소는 이름 또는 IP 중 하나입니다.", "bad_request")
        if mode == "open" and enabled and not sharing.open_confirmed and ("mode" in data or not conf["enabled"]):
            raise ctx.ApiError(409, share.OPEN_CONFIRM, "open_confirm")
        address = data.get("address", conf["address"])
        auto = False if "address" in data else conf["address_auto"]  # picked for the person, so picked anew when it goes
        host = conf["host"]
        if "host" in data:
            try:
                host = netaddr.clean_host(data["host"]) if data["host"] else None
            except netaddr.BadHost as exc:
                raise ctx.ApiError(400, str(exc), "bad_request") from None
        expiry = data.get("default_expiry", conf["default_expiry"])
        unlimited_ok = ctx.boolean(data, "allow_unlimited", conf["allow_unlimited"])
        if expiry not in (*share.CHOICES, "unlimited") or (expiry == "unlimited" and not unlimited_ok):
            raise ctx.ApiError(400, "기본 기한을 확인하세요. '끄기 전까지'는 '무기한 링크 허용'을 켠 뒤에만 고릅니다.", "bad_request")
        sleep = ctx.boolean(data, "stop_on_sleep", conf["stop_on_sleep"])
        if enabled and mode == "personal" and ("address" in data or "host" in data or "mode" in data or address is None or auto):
            found = await ctx.blocking(share.candidates)
            usable = [item["ip"] for item in found if item["usable"]]
            if address is None or (auto and address not in usable):  # never a virtual adapter: the personal address, or the typed host if it is one of this PC's
                address, auto = netaddr.default_address(found), True
                if address is None and host and share.kind_of(host) in ("lan", "tailscale") and host in usable:
                    address = host
            if address not in usable:  # the listener holds one of this PC's own addresses, whatever host the links say
                raise ctx.ApiError(409, share.BAD_ADDRESS if address else
                                   share.NO_ADDRESS + " 직접 입력한 주소로 열려도 이 PC의 주소 하나는 골라 두어야 합니다.", "share_refused")
        # Confirmed for this run's open mode only: dropped when the mode changes or sharing that was on is turned off.
        # A confirmation given while sharing is off (the card asks first, then turns it on) is kept for that switch.
        kept = mode == "open" and not conf["enabled"] and sharing.open_confirmed
        if mode != "open" or (conf["enabled"] and not enabled):
            sharing.open_confirmed = False
        share.save_settings({"enabled": enabled, "address": address, "port": port, "allowed": conf["allowed"],
                             "host": host, "default_expiry": expiry, "allow_unlimited": unlimited_ok, "mode": mode,
                             "tailscale_host": hosting, "stop_on_sleep": sleep, "address_auto": auto})
        if not enabled:
            await sharing.stop_all()
            sharing.open_confirmed = kept
        elif "mode" in data or "tailscale_host" in data:  # the card shows the problem (Tailscale off ...) beside the choice
            with contextlib.suppress(share.ShareError):
                await sharing.apply()
        else:
            await refused(sharing.apply())
        return await ctx.blocking(overview)

    @ctx.api
    async def open_confirm(request):
        """The person says, in this run, that anyone who has a link and can reach this PC may open it (일반 오픈 공유)."""
        data = await ctx.body(request)
        if why := sharing.why_not():
            raise ctx.ApiError(403, why, "forbidden")
        if not ctx.boolean(data, "consent", False):
            raise ctx.ApiError(400, "확인이 필요합니다.", "consent")
        sharing.confirm_open()
        return await ctx.blocking(overview)

    @ctx.api
    async def tailscale(request):
        """Tailscale as it is now (read only: never started, installed or changed)."""
        if why := sharing.why_not():
            raise ctx.ApiError(403, why, "forbidden")
        return await ctx.blocking(tailnet.status, True)

    @ctx.api
    async def make_qr(request):
        """The QR code of an address shown on the screen: an http:// URL only, no longer than 300 characters."""
        data = await ctx.body(request)
        text = ctx.string(data, "text", 300)
        if not text.startswith("http://") or not text.isascii() or not text.isprintable():
            raise ctx.ApiError(400, "QR 코드는 http:// 주소만 만듭니다.", "bad_request")
        try:
            lines = await ctx.blocking(qr.rows, text)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc), "bad_request") from None
        return {"size": len(lines), "rows": lines}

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
        elif items_live and path.startswith(share.DASH):
            with contextlib.suppress(wiki.WikiError, OSError):
                page_sha = dash_fs.find(project, path[len(share.DASH):])["sha"]
        elif items_live and path:
            with contextlib.suppress(wiki.WikiError, OSError):
                page_sha = wiki.sha(wiki.find(project, path).raw)
        return {**machine(), "links": [sharing.public(project, item, page_sha, now) for item in items]}

    @ctx.api
    async def links(request):
        _, project, _, store = ctx.open_store(request)
        path = wiki.nfc(request.query_params.get("path", ""))[:400]
        result = await ctx.blocking(listing, project, path, store)
        try:
            ctx.here_only(request)
        except ctx.ApiError:
            result["remote"] = True
        return result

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

    def open_here(request) -> None:
        """On 일반 오픈 공유 (anyone on the internet may open a link) another PC does not make, reopen or widen one, nor
        change or take away its access code: from this PC only."""
        if share.settings()["mode"] == "open":
            ctx.here_only(request)

    @ctx.api
    async def make(request):
        open_here(request)
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        _, built, rel = kept_build(hub, ctx.string(data, "build", 20))
        checked()
        if rel.startswith(share.CHAT):  # the conversation may have been deleted since the preview
            ctx.open_store(request)[3]._node(rel[len(share.CHAT):], "chat")
        elif rel.startswith(share.DASH):  # ... the dashboard too
            await done(dash_fs.find, project, rel[len(share.DASH):])
        conf = share.settings()
        code = data.get("code")
        if code is not None and not isinstance(code, str):
            raise ctx.ApiError(400, share.BAD_CODE, "bad_request")
        sid, token = await done(share.create, project, rel, built.data, built.source_sha,
                                ctx.string(data, "expires", 10), built.report.get("title"), sharing.host(),
                                data.get("at"), conf["allow_unlimited"], sharing.clock.now(),
                                built.report.get("policy"), code or None)
        try:
            await refused(sharing.run(project, sid, token))
        except BaseException:  # no row for a link that never ran
            await done(share.revoke, project, sid)
            raise
        statlog.activity(project, "share.on", rel)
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
    async def readdress(request):
        """The link says the address people use now; its token stays, so the old link works there too."""
        _, project, _ = ctx.open_project(request)
        open_here(request)
        checked()
        url = await done(sharing.readdress, project, sid_of(request))
        return {"url": url}

    @ctx.api
    async def code(request):
        """An access code for one link, or none (`code` null or empty). Only a salted hash is kept."""
        _, project, _ = ctx.open_project(request)
        open_here(request)
        checked()
        data = await ctx.body(request)
        given = data.get("code")
        if given is not None and not isinstance(given, str):
            raise ctx.ApiError(400, share.BAD_CODE, "bad_request")
        await done(share.set_code, project, sid_of(request), given or None)
        await refused(sharing.apply())
        return {"coded": bool(given)}

    @ctx.api
    async def resume(request):
        _, project, _ = ctx.open_project(request)
        open_here(request)
        checked()
        sid = sid_of(request)
        if not any(item["id"] == sid for item in share.rows(project)):
            raise ctx.ApiError(404, "없는 링크입니다.", "not_found")
        await refused(sharing.run(project, sid))
        return {}

    @ctx.api
    async def expiry(request):
        _, project, _ = ctx.open_project(request)
        open_here(request)
        checked()
        data = await ctx.body(request)
        sid = sid_of(request)
        end = await done(share.set_expiry, project, sid, ctx.string(data, "expires", 10, True),
                         sharing.clock.now(), data.get("at"), data.get("delta"), share.settings()["allow_unlimited"])
        await refused(sharing.apply())
        return {"expires": None if end >= share.FOREVER else end}

    @ctx.api
    async def reopen(request):
        open_here(request)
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
        """Connect from this PC to the address links show; what it proves and what it cannot, in words."""
        conf = share.settings()
        host, port = sharing.host(), sharing.listener.port or conf["port"]
        found = [] if sharing.why_not() else share.candidates()
        tail = tailnet.status() if conf["mode"] == "tailscale" else None
        running = sharing.listener.running
        base = {"blockers": reach.blockers(bound=sharing.listener.address if running else None, host=host, target=None,
                                           port=port, found=found, tailscale=tail)}
        if not running or not host:
            return {"ok": False, "message": "지금 열려 있는 링크가 없어 시험할 수 없습니다. 링크를 하나 만든 뒤 다시 하세요.", **base}
        target, why = reach.connect(host, port)
        if target is None:
            return {"ok": False, "message": why, "blockers": reach.blockers(
                bound=sharing.listener.address, host=host, target=None, port=port, found=found, tailscale=tail)}
        answer = reach.get_root(target, port, host)
        listed = reach.blockers(bound=sharing.listener.address, host=host, target=target, port=port, found=found, tailscale=tail)
        if answer is None:  # the connection was taken but nothing answered: a firewall that holds it (macOS does) or a hung program
            return {"ok": False, "message": f"{host}:{port} 에 연결은 되었지만 답이 오지 않습니다. 방화벽이 이 연결을 막고 있을 가능성이 큽니다"
                    " (아래 방화벽 안내를 보세요). 다른 프로그램이 이 포트를 잡고 있을 수도 있습니다.", "blockers": listed}
        if answer[0] != 404 or "링크" not in answer[1].decode("utf-8", "replace"):
            return {"ok": False, "message": f"{host}:{port} 에 연결은 되지만 askdb의 링크 공유가 답한 것이 아닙니다. "
                    "다른 프로그램이 이 포트를 쓰고 있을 수 있습니다.", "blockers": listed}
        return {"ok": True, "message": f"이 PC에서 {host}:{port} 로 연결되어 링크 공유가 답했습니다. {reach.SAID}", "blockers": listed}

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
        bid = keep(hub, built, path)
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
        bid = keep(hub, built, share.CHAT + cid)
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
            Route("/api/share/open-confirm", open_confirm, methods=["POST"]), Route("/api/share/qr", make_qr, methods=["POST"]),
            Route("/api/share/tailscale", tailscale),
            Route("/api/share/stop", stop, methods=["POST"]), Route("/api/share/start", start, methods=["POST"]),
            Route(books, links), Route(books, make, methods=["POST"]),
            Route(books + "/{sid}/refresh", refresh, methods=["POST"]),
            Route(books + "/{sid}/rotate", rotate, methods=["POST"]),
            Route(books + "/{sid}/readdress", readdress, methods=["POST"]),
            Route(books + "/{sid}/code", code, methods=["PUT"]),
            Route(books + "/{sid}/resume", resume, methods=["POST"]),
            Route(books + "/{sid}/expiry", expiry, methods=["PUT"]),
            Route(books + "/{sid}/reopen", reopen, methods=["POST"]),
            Route(books + "/{sid}", revoke, methods=["DELETE"])]
