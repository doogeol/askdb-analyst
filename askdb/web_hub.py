"""Web server: 설정 › 중계 서버 모드 and the 중계 서버 menu (contract docs/agent-contract.md, Phase 4).

Every route is refused to a request from another PC by `web.refusal` (all methods), and all but the mode
and the unlock need the administrator's session (cookie `hubadmin-<port>`, from a password check; `hub_admin`).
The hub's data is in the account folder's `hub`; its listener runs only while the mode is on, the person
started it and this askdb runs. `hub` and `hub_listen` need `cryptography` and are imported when used.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import functools
import traceback

from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import account, hub_admin, netaddr, peer, ports

NOT_HERE = "원격 서버에서는 중계 서버를 관리하지 않습니다. 이 PC에서 연 askdb에서만 됩니다."
LOCKED = "중계 서버 화면이 잠겨 있습니다. 비밀번호를 입력하세요."
OFF = "'중계 서버 모드'를 먼저 켜세요."
NOT_RUNNING = "중계 서버를 먼저 시작하세요."
NO_PORT = "선택한 주소로 열 수 없습니다. 주소가 바뀌었을 수 있습니다."
NOTE = "askdb가 켜져 있는 동안에만 중계 서버가 동작합니다. 앱은 로그인 항목이나 서비스를 등록하지 않습니다."
CONFIRM_DELETE = "삭제"
STATUS = {"bad_password": 401, "broken": 409, "too_short": 400, "default_password": 409, "busy": 409,
          "bad_request": 400, "not_found": 404, "conflict": 409, "bad_archive": 400, "full": 507}


def folder():
    return account.folder() / "hub"


def iso(at):
    return dt.datetime.fromtimestamp(at).astimezone().isoformat(timespec="seconds") if at else None


class Node:
    """This run's gate (with its sessions) and listener."""

    def __init__(self, ctx):
        self.ctx = ctx
        self._gate = self._runner = None
        self.error: str | None = None
        self.lock = asyncio.Lock()

    @property
    def gate(self) -> hub_admin.HubAdmin:
        if self._gate is None:
            self._gate = hub_admin.HubAdmin(folder())
        return self._gate

    @property
    def runner(self):
        from . import hub_listen

        if self._runner is None:
            self._runner = hub_listen.Runner()
        return self._runner

    def store(self):
        from . import hub

        return hub.Hub(folder())

    def refused(self) -> str | None:
        control = self.ctx.control
        if control is not None and control.remote:
            return NOT_HERE
        ok, reason = peer.available()
        return None if ok else reason

    def default_address(self, last: str | None) -> str:
        """This PC only while the initial password is in use; else the last one, else the recommended."""
        if self.gate.default_password:
            return "127.0.0.1"
        return last or netaddr.default_address(netaddr.candidates()) or "127.0.0.1"

    async def start(self, address: str | None, port: int | None) -> None:
        from . import hub

        async with self.lock:
            store = self.store()
            intent = store.intent()
            address = hub.check_address(address or self.default_address(intent["address"]))
            self.gate.check_listen(address)
            await self.runner.start(store, address, port)
            self.error = None
            store.set_intent(listen=True, address=address, port=self.runner.port)

    async def resume(self) -> None:
        """At the app's start: listen again when the mode is on and the person had started it."""
        if self.refused() or self.gate.state() != "ready" or not self.gate.on:
            return
        try:
            intent = self.store().intent()
            if intent["listen"]:
                await self.start(intent["address"], intent["port"])
        except Exception as exc:  # the app starts whatever the hub does
            traceback.print_exc()
            self.error = str(exc) if not isinstance(exc, OSError) else NO_PORT

    async def stop(self, forget: bool = False) -> None:
        """Stop listening; `forget`: also do not start again by itself."""
        async with self.lock:
            if self._runner is not None:
                await self._runner.stop()
            self.error = None
            if forget and self.gate.state() == "ready":
                self.store().set_intent(listen=False)


def routes(ctx) -> list:
    node = Node(ctx)
    ctx.startup_hooks.append(node.resume)
    ctx.shutdown_hooks.append(node.stop)

    def api(handler):
        """The hub's refusals as the screen's JSON."""
        @functools.wraps(handler)
        async def answered(request):
            try:
                return await handler(request)
            except ctx.ApiError:
                raise
            except hub_admin.AdminError as exc:
                extra = {"wait": exc.wait} if exc.code == "bad_password" else {}
                raise ctx.ApiError(STATUS.get(exc.code, 400), str(exc), exc.code, **extra) from None
            except Exception as exc:
                code = getattr(exc, "code", None)
                if isinstance(code, str) and code in STATUS:  # a `hub.HubError`
                    raise ctx.ApiError(STATUS[code], str(exc), code) from None
                if isinstance(exc, ValueError):
                    raise ctx.ApiError(400, str(exc), "bad_request") from None
                raise
        return ctx.api(answered)

    def must_work() -> None:
        if why := node.refused():
            raise ctx.ApiError(403, why, "forbidden")

    def cookie(request) -> str:
        return f"hubadmin-{request.app.state.port}"

    def token(request) -> str | None:
        return request.cookies.get(cookie(request))

    def unlocked(request) -> bool:
        return node.gate.state() == "ready" and node.gate.session_ok(token(request))

    def admin(handler):
        """A route of the menu: only with a live administrator's session."""
        @functools.wraps(handler)
        async def gated(request):
            must_work()
            if not unlocked(request):
                raise ctx.ApiError(401, LOCKED, "hub_locked")
            return await handler(request)
        return api(gated)

    def mode(request, opened: bool | None = None) -> dict:
        """Nothing but the switch, the session and why the gate cannot be used."""
        why = node.refused()
        if why:
            return {"on": False, "unlocked": False, "default_password": False, "problem": why, "wait": 0}
        gate = node.gate
        return {"on": gate.on, "unlocked": unlocked(request) if opened is None else opened,
                "default_password": gate.default_password, "problem": gate.problem(), "wait": gate.wait()}

    def opened(request, session: str) -> Response:
        response = JSONResponse(mode(request, True))
        response.set_cookie(cookie(request), session, path="/api/hub", httponly=True, samesite="strict")
        return response

    def closed(request, data: dict) -> Response:
        response = JSONResponse(data)
        response.delete_cookie(cookie(request), path="/api/hub", httponly=True, samesite="strict")
        return response

    def password_of(data: dict, key: str = "password") -> str:
        value = data.get(key)
        if not isinstance(value, str) or len(value) > hub_admin.PASSWORD_MOST:
            raise ctx.ApiError(400, "비밀번호를 입력하세요.", "bad_request")
        return value

    # --- the switch, the lock and the password -----------------------------------------------------

    @api
    async def show_mode(request):
        return await ctx.blocking(mode, request)

    @api
    async def put_mode(request):
        data = await ctx.body(request)
        must_work()
        if ctx.boolean(data, "on", False):
            session = await ctx.blocking(node.gate.turn_on, password_of(data))
            await node.resume()
            return opened(request, session)
        if not unlocked(request):
            raise ctx.ApiError(401, LOCKED, "hub_locked")
        await node.stop(forget=True)
        await ctx.blocking(node.gate.turn_off)
        node.gate.lock(token(request))
        return closed(request, mode(request, False))

    @api
    async def unlock(request):
        data = await ctx.body(request)
        must_work()
        session = await ctx.blocking(node.gate.unlock, password_of(data))
        return opened(request, session)

    @admin
    async def lock(request):
        node.gate.lock(token(request))
        return closed(request, {"ok": True})

    @admin
    async def password(request):
        data = await ctx.body(request)
        new = data.get("new")
        await ctx.blocking(node.gate.change, password_of(data, "current"), new, token(request))
        return {"ok": True}

    # --- the listener ------------------------------------------------------------------------------

    def view() -> dict:
        from . import hub

        store = node.store()
        intent, found = store.intent(), store.listening()
        running = node._runner is not None and node._runner.running
        address = node.runner.address if running else (intent["address"] or node.default_address(None))
        port = node.runner.port if running else (intent["port"] or ports.HUB)
        members = store.members()
        error = node.error
        if not running and found is not None:
            error = hub.ALREADY
        return {"running": running, "address": address, "port": port, "candidates": hub.candidates(),
                "firewall": hub.firewall(port), "members": sum(m["state"] == "active" for m in members),
                "pending": sum(m["state"] == "pending" for m in members), "settings": store.settings(),
                "default_password": node.gate.default_password, "note": NOTE, "error": error}

    @admin
    async def show(request):
        return await ctx.blocking(view)

    @admin
    async def start(request):
        data = await ctx.body(request)
        if not node.gate.on:
            raise ctx.ApiError(409, OFF, "off")
        address, port = data.get("address"), data.get("port")
        if address is not None and not isinstance(address, str):
            raise ctx.ApiError(400, "주소가 올바르지 않습니다.", "bad_request")
        if port is not None and not ports.valid(port):
            raise ctx.ApiError(400, "포트는 1024~65535 사이의 숫자입니다.", "bad_request")
        try:
            await node.start(address, port)
        except OSError:
            traceback.print_exc()
            raise ctx.ApiError(400, NO_PORT, "bad_request") from None
        return await ctx.blocking(view)

    @admin
    async def stop(request):
        await node.stop(forget=True)
        return await ctx.blocking(view)

    # --- codes and members -------------------------------------------------------------------------

    @admin
    async def show_invites(request):
        found = await ctx.blocking(node.store().invites)
        return {"invites": [{**i, "expires": iso(i["expires"])} for i in found]}

    @admin
    async def add_invite(request):
        data = await ctx.body(request)
        hours = data.get("hours")
        if type(hours) is not int:
            raise ctx.ApiError(400, "기한을 고르세요.", "bad_request")

        def make():
            store = node.store()
            where = store.listening()
            if where is None:
                raise ctx.ApiError(409, node.error or NOT_RUNNING, "off")
            return store.create_invite(hours, where["port"], where["host"], where["ips"][:3])

        record, code = await ctx.blocking(make)
        return {"id": record["id"], "code": code, "expires": iso(record["expires"])}

    @admin
    async def remove_invite(request):
        if not await ctx.blocking(node.store().delete_invite, request.path_params["iid"]):
            raise ctx.ApiError(404, "허브 코드를 찾을 수 없습니다.", "not_found")
        return {"ok": True}

    @admin
    async def show_members(request):
        found = await ctx.blocking(node.store().members)
        return {"members": [{"id": m["id"], "name": m["name"], "host": m["host"], "addresses": m["ips"],
                             "last_seen": iso(m["last_seen"]), "state": m["state"], "digits": m["digits"],
                             "bytes": m["bytes"]} for m in found]}

    @admin
    async def member_action(request):
        await ctx.blocking(node.store().act, request.path_params["mid"], request.path_params["action"])
        return {"ok": True}

    # --- the mailbox, the log, settings ------------------------------------------------------------

    @admin
    async def usage(request):
        found = await ctx.blocking(node.store().usage)
        return {**found, "last_cleanup": iso(found["last_cleanup"])}

    @admin
    async def cleanup(request):
        return {"removed": await ctx.blocking(node.store().cleanup)}

    @admin
    async def show_log(request):
        after = request.query_params.get("after", "0")
        if not (after.isascii() and after.isdigit() and len(after) <= 16):
            raise ctx.ApiError(400, "after: 숫자여야 합니다.", "bad_request")
        lines, last = await ctx.blocking(node.store().read_log, int(after))
        return {"lines": [{"at": iso(x.get("at")), "member": x.get("member"), "action": x.get("action"),
                           "bytes": x.get("bytes"), "code": x.get("code")} for x in lines], "next": last}

    @admin
    async def put_settings(request):
        data = await ctx.body(request)
        return {"settings": await ctx.blocking(node.store().put_settings, data)}

    # --- backup, restore, deletion -----------------------------------------------------------------

    @admin
    async def backup(request):
        data = await ctx.blocking(node.store().backup_bytes)
        name = f"hub-backup-{dt.date.today().isoformat()}.zip"
        return Response(data, media_type="application/zip",
                        headers={"content-disposition": f'attachment; filename="{name}"'})

    @admin
    async def restore(request):
        async with request.form(max_files=1, max_fields=2) as form:
            upload, given = form.get("file"), form.get("password")
            if upload is None or isinstance(upload, str) or not isinstance(given, str):
                raise ctx.ApiError(400, "백업 파일과 비밀번호를 보내세요.", "bad_request")
            await ctx.blocking(node.gate.check, given)
            await node.stop()
            restored = await ctx.blocking(node.store().restore, upload.file)
        await ctx.blocking(node.gate.apply_restored, restored)
        return closed(request, {"ok": True})

    @admin
    async def delete_data(request):
        data = await ctx.body(request)
        if data.get("confirm") != CONFIRM_DELETE:
            raise ctx.ApiError(400, f"지우려면 '{CONFIRM_DELETE}'라고 입력하세요.", "bad_request")
        await ctx.blocking(node.gate.check, password_of(data))
        await node.stop()
        await ctx.blocking(node.store().delete_data)
        node.gate.end_sessions()
        return closed(request, {"ok": True})

    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", "/api/hub/mode", show_mode), ("POST", "/api/hub/mode", put_mode),
        ("POST", "/api/hub/unlock", unlock), ("POST", "/api/hub/lock", lock),
        ("POST", "/api/hub/password", password),
        ("GET", "/api/hub", show), ("POST", "/api/hub/start", start), ("POST", "/api/hub/stop", stop),
        ("GET", "/api/hub/invites", show_invites), ("POST", "/api/hub/invites", add_invite),
        ("DELETE", "/api/hub/invites/{iid}", remove_invite), ("GET", "/api/hub/members", show_members),
        ("POST", "/api/hub/members/{mid}/{action}", member_action), ("GET", "/api/hub/usage", usage),
        ("POST", "/api/hub/cleanup", cleanup), ("GET", "/api/hub/log", show_log),
        ("PUT", "/api/hub/settings", put_settings), ("GET", "/api/hub/backup", backup),
        ("POST", "/api/hub/restore", restore), ("DELETE", "/api/hub/data", delete_data))]
