"""Web server: 내 작업 공유 (contract docs/agent-contract.md, Phase 2, the publisher's side) and the peer
listener's start and stop. `ctx` is built by `web.create_app`; `ctx.peer` is this run's `Node`.

Every route here is refused to a request from another PC by `web.refusal` (all methods). `cryptography` and
the modules that need it are imported only when something is used: without it the screen says why and
nothing listens, never plain http.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import socket
import time
import traceback

import uvicorn
from starlette.routing import Route

from . import lanaccess, netaddr, osdep, peer, peer_raw, peer_shares, ports, share
from .config import Project

ALL_ADDRESSES = "0.0.0.0"
NOT_HERE = "원격 서버에서는 다른 PC와 연결하지 않습니다. 이 PC에서 연 askdb에서만 됩니다."
NEED_CONSENT = "안내를 확인하고 동의해야 켤 수 있습니다."
NEED_ON = "'공유 켜기'를 먼저 켜세요."
NO_ADDRESS = "쓸 수 있는 같은 네트워크의 주소가 없습니다. 네트워크 연결을 확인하거나 주소를 고르세요."
NO_PORT = "선택한 주소로 열 수 없습니다. 주소가 바뀌었을 수 있습니다."
MAC_FIREWALL = ("macOS가 처음 받을 때 '들어오는 네트워크 연결' 허용 창을 띄울 수 있습니다. 막혀 있으면 "
                "시스템 설정 › 네트워크 › 방화벽에서 askdb(또는 python)를 허용하세요. askdb는 방화벽 설정을 바꾸지 않습니다. "
                "(포트 {port})")
LINUX_FIREWALL = ("방화벽이 켜져 있으면 다른 PC가 연결하지 못할 수 있습니다. 직접 열려면: sudo ufw allow {port}/tcp "
                  "(askdb는 방화벽 설정을 바꾸지 않습니다.)")


def firewall(port: int) -> str:
    """The command or the steps for this system; shown only, never run."""
    if osdep.WINDOWS:
        return lanaccess.FIREWALL.format(port=port)
    return (MAC_FIREWALL if osdep.macos() else LINUX_FIREWALL).format(port=port)


def host_name() -> str:
    """The name written into codes: the typed personal address, else the PC's name when it fits."""
    from . import peer_wire

    name = lanaccess.typed_host() or socket.gethostname()
    fits = 0 < len(name.encode()) <= peer_wire.HOST_MOST and name.isascii() and all(c > " " for c in name)
    return name if fits else ""


class Listener:
    """uvicorn on one private address (or 0.0.0.0) with this PC's certificate."""

    def __init__(self):
        self.server = self.task = None
        self.port: int | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, address: str, port: int, app, context) -> None:
        sock = ports.bind(address, port, reuse=True)  # a busy port: the next free one
        try:
            config = uvicorn.Config(app, http=share._Protocol, ws="none", lifespan="off", access_log=False,
                                    log_config=None, server_header=False, date_header=True, proxy_headers=False,
                                    limit_concurrency=32, timeout_keep_alive=5, timeout_graceful_shutdown=1,
                                    h11_max_incomplete_event_size=16 * 1024)
            config.load()
            config.ssl = context  # TLS only: there is no plain-http path
            self.server, self.port = share._Server(config), sock.getsockname()[1]
            self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
            while not self.server.started and not self.task.done():
                await asyncio.sleep(0.01)
            if self.task.done():
                raise OSError("the listener ended while starting")
        except BaseException:
            sock.close()
            self.task = self.server = None
            raise

    async def stop(self) -> None:
        server, task, self.server, self.task, self.port = self.server, self.task, None, None, None
        if task is None:
            return
        server.should_exit = True
        for connection in list(server.server_state.connections):
            connection.transport.abort()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)


class Node:
    """This run's peer listener: what it is bound to and the port object behind it."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.listener = Listener()
        self.address: str | None = None  # the chosen setting: an IP or "all"
        self.wanted: int | None = None
        self.host, self.ips, self.error = "", [], None
        self.lock = asyncio.Lock()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.after_start: list = []  # fn(), after the listener (re)started (the address notices of §6.7)
        self._port = None

    def projects(self) -> list[Project]:
        return [Project(self.ctx.workspace / name) for name in self.ctx.project_names()]

    def port_object(self):
        from . import peer_port

        if self._port is None:
            self._port = peer_port.PeerPort(self.projects, self.addresses, share.Clock(), edit=self.edit)
        return self._port

    def edit(self, project: Project, function):
        """A level-4 write from the listener's worker thread: run on the app's loop under the project's
        `hub.edit` (the loop is free, it waits for this thread), then the index. 409 `busy` while the pages
        cannot be changed."""
        future = asyncio.run_coroutine_threadsafe(self._edit(project.root.name, function), self.loop)
        return future.result()

    async def _edit(self, name: str, function):
        from . import autosync, peer_wire, web_wiki

        _, project, hub = self.ctx.open_named(name)
        await autosync.yield_to_person(hub)  # an automatic sync gives way
        async with hub.edit:
            if hub.busy == "sync" or hub.wiki.get("running") or self.ctx.maintenance.get("moving"):
                raise peer_wire.Refused("busy", 409)
            result = await self.ctx.blocking(function)
            hub.wiki_saved = time.monotonic()
            web_wiki.index_soon(project, hub)
        return result

    def addresses(self) -> tuple[str, list[str], int]:
        return self.host, self.ips, self.listener.port or peer.settings()["port"]

    def refused(self) -> str | None:
        control = self.ctx.control
        return NOT_HERE if control is not None and control.remote else None

    def why_off(self, conf: dict) -> str | None:
        ok, reason = peer.available()
        return self.refused() or (None if ok else reason)

    async def apply(self) -> None:
        """Make the listener what the settings say: started, moved or stopped."""
        self.loop = asyncio.get_running_loop()
        async with self.lock:
            conf = peer.settings()
            self.error = None
            if not (conf["on"] and peer.consent_current(conf)) or self.why_off(conf):
                return await self._stop()
            found = await self.ctx.blocking(netaddr.candidates, True)
            chosen = lanaccess.choose({"address": conf["address"]}, found)
            if chosen is None:
                await self._stop()
                self.error = NO_ADDRESS
                return
            if self.listener.running and (chosen, conf["port"]) == (self.address, self.wanted):
                self._publish(chosen, found)
                return
            await self._stop()
            try:
                await self._start(chosen, conf["port"], found)
                for hook in self.after_start:
                    with contextlib.suppress(Exception):
                        hook()
            except (OSError, ValueError) as exc:
                traceback.print_exc()
                self.error = NO_PORT if isinstance(exc, OSError) else str(exc)

    def _publish(self, chosen: str, found: list[dict]) -> None:
        self.host, self.ips = host_name(), lanaccess.shown_addresses(chosen, found)

    async def _start(self, chosen: str, port: int, found: list[dict]) -> None:
        from . import peer_server, peer_tls, peer_wire

        ident = peer.identity(create=True)
        context = peer_tls.server_context(*peer.cert_paths())
        self._publish(chosen, found)
        allowed = set(self.ips) if chosen == lanaccess.ALL else {chosen}
        me = peer_server.Me(peer_tls.cert_sha256(ident), peer_tls.sign_key(ident),
                            lambda: peer_wire.pack_addresses(self.host, self.ips), allowed)
        app = peer_server.make_app(self.port_object(), me)
        await self.listener.start(ALL_ADDRESSES if chosen == lanaccess.ALL else chosen, port, app, context)
        self.address, self.wanted = chosen, port

    async def _stop(self) -> None:
        await self.listener.stop()
        self.address = self.wanted = None
        if self._port is not None:
            await self.ctx.blocking(self._port.flush)

    async def stop(self) -> None:
        async with self.lock:
            await self._stop()


def peer_view(record: dict) -> dict:
    return {key: record.get(key) for key in ("id", "name", "host", "addresses", "port", "paired_at", "last_seen",
                                             "state", "digits")}


def pending_view(record: dict) -> dict:
    return {"id": record["id"], "name": record["name"],
            "address": record.get("address") or ("중계 서버" if record.get("via_hub") else ""),
            "digits": record["digits"], "at": peer_shares.iso(record["at"])}


def invite_view(record: dict) -> dict:
    return {"id": record["id"], "expires": peer_shares.iso(record["expires"]), "used": bool(record.get("used"))}


def routes(ctx) -> list:
    node = Node(ctx)
    ctx.peer = node
    ctx.startup_hooks.append(node.apply)
    ctx.shutdown_hooks.append(node.stop)
    ctx.attention_hooks.append(lambda: [
        {"kind": "pairing", "text": f"'{r['name']}'의 연결 요청을 확인하세요.", "tab": "share", "ref": r["id"]}
        for r in peer.pending()])

    def api(handler):
        @functools.wraps(handler)
        async def refused(request):
            try:
                return await handler(request)
            except peer_shares.SharingError as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc), "bad_request") from None
        return ctx.api(refused)

    def must_work() -> None:
        ok, reason = peer.available()
        if why := node.refused() or (None if ok else reason):
            raise ctx.ApiError(403, why, "forbidden")

    def view() -> dict:
        conf = peer.settings()
        ok, reason = peer.available()
        why = node.refused() or (None if ok else reason)
        found = [] if why else netaddr.candidates()
        candidates = [{"address": i["ip"], "label": i["label"]} for i in found if i.get("usable")]
        if candidates:
            candidates.append({"address": lanaccess.ALL, "label": "모든 어댑터 (0.0.0.0)"})
        ident = None
        if not why and peer.identity_path().is_file():
            ident = peer.identity()
        waiting = [pending_view(r) for r in peer.pending()]
        running = node.listener.running
        port = node.listener.port or conf["port"]
        return {
            "available": why is None, "reason": why,
            "consent": {"current": peer.consent_current(conf), "version": peer.CONSENT_VERSION,
                        "text": peer.CONSENT_TEXT},
            "me": {"id": ident["id"] if ident else "", "name": conf["name"]},
            "listener": {"on": conf["on"], "running": running, "address": conf["address"], "port": port,
                         "candidates": candidates, "warn_all": lanaccess.WARN_ALL, "error": node.error,
                         "firewall": firewall(port)},
            "peers": [peer_view(p) for p in peer.active_peers()], "pending": waiting,
            "invites": [invite_view(i) for i in peer.invites()], "attention": len(waiting),
        }

    @api
    async def show(request):
        return await ctx.blocking(view)

    @api
    async def put(request):
        data = await ctx.body(request)
        conf = peer.settings()
        changes: dict = {}
        if "consent" in data:
            if data["consent"] != peer.CONSENT_VERSION:
                raise ctx.ApiError(400, NEED_CONSENT, "consent")
            changes["consent"] = peer.consent_record()
        if "on" in data:
            changes["on"] = ctx.boolean(data, "on", False)
        if "name" in data:
            changes["name"] = peer.clean_name(data["name"])
        if "port" in data:
            if not ports.valid(data["port"]):
                raise ctx.ApiError(400, "포트는 1024~65535 사이의 숫자입니다.", "bad_request")
            changes["port"] = data["port"]
        if "address" in data:
            address = data["address"]
            if address is not None and address != lanaccess.ALL:
                found = await ctx.blocking(netaddr.candidates, True)
                if address not in {i["ip"] for i in found if i.get("usable")}:
                    raise ctx.ApiError(400, "이 PC의 같은 네트워크(사설)·Tailscale 주소 중에서 고르세요. "
                                       "169.254·공인 주소는 쓰지 않습니다.", "bad_request")
            changes["address"] = address
        if changes.get("on"):
            must_work()
            if not peer.consent_current({**conf, **changes}):
                raise ctx.ApiError(400, NEED_CONSENT, "consent")
            await ctx.blocking(peer.identity, True)
        await ctx.blocking(peer.save_settings, changes)
        await node.apply()
        return await ctx.blocking(view)

    def listening() -> None:
        must_work()
        if not node.listener.running:
            raise ctx.ApiError(409, node.error or NEED_ON, "off")

    @api
    async def add_invite(request):
        data = await ctx.body(request)
        listening()
        hours = data.get("hours")
        if type(hours) is not int:
            raise ctx.ApiError(400, "기한을 고르세요.", "bad_request")
        record, code = await ctx.blocking(peer.create_invite, hours, node.listener.port, node.host, node.ips[:3])
        return {"id": record["id"], "code": code, "expires": peer_shares.iso(record["expires"])}

    @api
    async def remove_invite(request):
        if not await ctx.blocking(peer.delete_invite, request.path_params["iid"]):
            raise ctx.ApiError(404, "초대 코드를 찾을 수 없습니다.", "not_found")
        return {"ok": True}

    @api
    async def address_code(request):
        from . import peer_tls, peer_wire

        listening()
        ident = await ctx.blocking(peer.identity, True)
        return {"code": peer_wire.make_address_code(peer_tls.sign_key(ident), node.host, node.ips,
                                                    node.listener.port)}

    def waiting(request) -> dict:
        record = peer.waiting_request(request.path_params["rid"])
        if record is None:
            raise ctx.ApiError(404, "연결 요청을 찾을 수 없습니다. 이미 처리했을 수 있습니다.", "not_found")
        return record

    def approve_now(record: dict, project: Project, grants: list) -> dict:
        now = peer_shares.now(node.port_object().clock)
        checked = []
        book = peer_shares.load(project)
        for grant in grants:
            level = grant.get("level") if isinstance(grant, dict) else None
            if type(level) is not int or level not in (1, 2, 3, 4):
                raise peer_shares.SharingError("권한은 1~4 중에서 고르세요.")
            peer_shares.find(book, grant.get("share"))
            checked.append((grant["share"], level, peer_shares.expiry_of(grant.get("expires"), now)))
        back = record.get("return") or {}
        saved = peer.save_peer({
            "id": record["peer"], "name": record["name"], "public_key": record["public_key"],
            "box_key": record["box_key"], "cert_sha256": record["cert_sha256"], "host": back.get("host", ""),
            "addresses": back.get("ips") or [a for a in [record.get("address")] if a], "port": back.get("port"),
            "return": record.get("return"), "paired_at": peer_shares.iso(now), "last_seen": None,
            "state": "active", "digits": record["digits"]})
        for sid, level, expires in checked:
            peer_shares.set_grant(project, saved["id"], sid, level, expires)
            peer.audit("grant.set", peer=saved["id"], name=saved["name"], share=sid, project=project.root.name)
        peer.decide(record["id"], "approved")
        peer.audit("pair.approve", peer=saved["id"], name=saved["name"], project=project.root.name)
        return saved

    @api
    async def approve(request):
        data = await ctx.body(request)
        must_work()
        record = waiting(request)
        name, grants = data.get("project"), data.get("grants", [])
        if not isinstance(name, str) or name not in ctx.project_names():
            raise ctx.ApiError(404, "없는 프로젝트입니다.", "not_found")
        if not isinstance(grants, list) or len(grants) > peer_shares.MAX_SHARES:
            raise ctx.ApiError(400, "묶음을 확인하세요.", "bad_request")
        saved = await ctx.blocking(approve_now, record, Project(ctx.workspace / name), grants)
        return {"ok": True, "peer": peer_view(saved)}

    @api
    async def refuse(request):
        await ctx.body(request)
        record = waiting(request)
        await ctx.blocking(peer.decide, record["id"], "refused")
        await ctx.blocking(peer.audit, "pair.refuse", peer=record["peer"], name=record["name"])
        return {"ok": True}

    def active(peer_id: str) -> dict:
        record = peer.get_peer(peer_id)
        if record is None or record.get("state") != "active":
            raise ctx.ApiError(404, "짝지은 PC를 찾을 수 없습니다.", "not_found")
        return record

    @api
    async def rename_peer(request):
        data = await ctx.body(request)
        record = active(request.path_params["pid"])
        saved = await ctx.blocking(peer.update_peer, record["id"], name=peer.clean_name(data.get("name")))
        return {"peer": peer_view(saved)}

    def disconnect(record: dict) -> None:
        for project in node.projects():
            for sid in peer_shares.revoke_peer(project, record["id"]):
                peer.audit("grant.revoke", peer=record["id"], name=record["name"], share=sid,
                           project=project.root.name)
        peer.queue_bye(record)
        peer.update_peer(record["id"], state="removed")
        peer.audit("peer.remove", peer=record["id"], name=record["name"])

    @api
    async def remove_peer(request):
        await ctx.blocking(disconnect, active(request.path_params["pid"]))
        return {"ok": True}

    # --- one project ---------------------------------------------------------------------------------

    def grant_views(book: dict) -> list[dict]:
        return [peer_shares.view_grant(g) for g in book["grants"] if g["level"] > 0]

    def listing(project) -> dict:
        book = peer_shares.load(project)
        return {
            "shares": [peer_shares.view_share(project, s) for s in book["shares"]], "grants": grant_views(book),
            "peers": [{"id": p["id"], "name": p["name"]} for p in peer.active_peers()],
            "pick": peer_shares.pick(project),
            "levels": [{"n": n, "word": word} for n, word in peer_shares.LEVELS.items()],
            "expiry": [{"id": key, "label": label} for key, label in peer_shares.EXPIRY_LABELS.items()],
        }

    @api
    async def shares(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(listing, project)

    @api
    async def add_share(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        made = await ctx.blocking(peer_shares.create, project, data)
        return {"share": await ctx.blocking(peer_shares.view_share, project, made)}

    @api
    async def change_share(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        made = await ctx.blocking(peer_shares.change, project, request.path_params["sid"], data)
        return {"share": await ctx.blocking(peer_shares.view_share, project, made)}

    @api
    async def remove_share(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(peer_shares.delete, project, request.path_params["sid"])
        return {"ok": True}

    @api
    async def preview(request):
        _, project, _ = ctx.open_project(request)
        return await ctx.blocking(peer_shares.preview, project, request.path_params["sid"])

    # --- 원본 자료 (§7.5) ---

    def noted(action: str, name: str, sid: str, entry: dict) -> dict:
        peer.audit(action, project=name, share=sid, title=entry["ref"], bytes=entry.get("bytes"))
        return {"ok": True, "id": entry["id"]}

    @api
    async def raw_options(request):
        _, project, _ = ctx.open_project(request)
        peer_shares.find(peer_shares.load(project), request.path_params["sid"])
        return await ctx.blocking(peer_raw.options, project)

    @api
    async def raw_preview(request):
        _, project, _ = ctx.open_project(request)
        given = request.query_params
        return await ctx.blocking(peer_raw.preview, project, request.path_params["sid"], given.get("kind"),
                                  given.get("ref"))

    @api
    async def raw_add(request):
        name, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        sid = request.path_params["sid"]
        return noted("raw.add", name, sid, await ctx.blocking(peer_raw.add, project, sid, data))

    @api
    async def raw_remove(request):
        name, project, _ = ctx.open_project(request)
        sid, rid = request.path_params["sid"], request.path_params["rid"]
        return noted("raw.remove", name, sid, await ctx.blocking(peer_raw.remove, project, sid, rid))

    @api
    async def raw_refresh(request):
        name, project, _ = ctx.open_project(request)
        sid, rid = request.path_params["sid"], request.path_params["rid"]
        return noted("raw.refresh", name, sid, await ctx.blocking(peer_raw.refresh, project, sid, rid))

    @api
    async def put_grant(request):
        name, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        record = active(data.get("peer"))
        sid, level = data.get("share"), data.get("level")

        def apply() -> list[dict]:
            now = peer_shares.now(node.port_object().clock)
            expires = None if level == 0 else peer_shares.expiry_of(data.get("expires"), now)
            peer_shares.set_grant(project, record["id"], sid, level, expires)
            peer.audit("grant.revoke" if level == 0 else "grant.set", peer=record["id"], name=record["name"],
                       share=sid, project=name)
            return grant_views(peer_shares.load(project))

        return {"grants": await ctx.blocking(apply)}

    def audit_view(name: str, project, who: str | None) -> dict:
        node.port_object().flush()
        titles = {s["id"]: s["name"] for s in peer_shares.load(project)["shares"]}
        keys = ("at", "peer", "name", "action", "share", "title", "bytes", "code")
        lines = []
        for line in peer.audit_lines(name, who):
            found = {key: line.get(key) for key in keys}
            found["title"] = found["title"] or titles.get(found["share"])
            lines.append(found)
        return {"lines": lines}

    @api
    async def audit(request):
        name, project, _ = ctx.open_project(request)
        return await ctx.blocking(audit_view, name, project, request.query_params.get("peer") or None)

    base = ctx.base + "/peer"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", "/api/peer", show), ("PUT", "/api/peer", put),
        ("POST", "/api/peer/invites", add_invite), ("DELETE", "/api/peer/invites/{iid}", remove_invite),
        ("POST", "/api/peer/pending/{rid}/approve", approve), ("POST", "/api/peer/pending/{rid}/refuse", refuse),
        ("PATCH", "/api/peer/peers/{pid}", rename_peer), ("DELETE", "/api/peer/peers/{pid}", remove_peer),
        ("POST", "/api/peer/address-code", address_code),
        ("GET", base + "/shares", shares), ("POST", base + "/shares", add_share),
        ("PATCH", base + "/shares/{sid}", change_share), ("DELETE", base + "/shares/{sid}", remove_share),
        ("GET", base + "/shares/{sid}/preview", preview),
        ("GET", base + "/shares/{sid}/raw/options", raw_options),
        ("GET", base + "/shares/{sid}/raw/preview", raw_preview), ("POST", base + "/shares/{sid}/raw", raw_add),
        ("DELETE", base + "/shares/{sid}/raw/{rid}", raw_remove),
        ("POST", base + "/shares/{sid}/raw/{rid}/refresh", raw_refresh), ("PUT", base + "/grants", put_grant),
        ("GET", base + "/audit", audit))]
