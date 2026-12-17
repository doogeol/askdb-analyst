"""Web server: this PC as a member of hubs (contract docs/agent-contract.md, Phase 4, the member side). It gives
`ctx.peer_sync` its second transport (the boxes) and its fallback (the packages), and runs the clock that polls
the box, answers directory pairings and uploads packages.

The routes are under `/api/peer`, so `web.refusal` refuses every one of them to another PC.
"""
from __future__ import annotations

import asyncio
import functools
import time
import traceback

from starlette.routing import Route

from . import peer, peer_hubs, peer_mailbox, peer_packages, peer_shares, peer_transport

PASS = 30
PUBLISH_EVERY = 300
REFRESH_EVERY = 300  # an active membership; a pending one is asked every pass


class Member:
    """One run's view of the hubs: the box, the packages and when each was last asked."""

    def __init__(self, ctx, node, engine, hubs: peer_hubs.HubClient | None = None):
        self.ctx, self.node, self.engine = ctx, node, engine
        self.hubs = hubs or peer_hubs.HubClient()
        self.post = peer_mailbox.Post(self.hubs, node.port_object, self.boxes, self.sharing)
        self.cache = peer_shares.Cache()
        self.asked: dict = {}
        self.published = 0.0
        engine.client.router.more = self.transports
        engine.fallback = functools.partial(peer_packages.pull, engine, self.post)

    def transports(self, record: dict) -> list:
        return [peer_mailbox.Mailbox(self.post, hub) for hub in peer_hubs.active()]

    def boxes(self) -> list:
        return [self.engine.account_outbox(), *(self.engine.outbox(p) for _, p in self.engine.projects())]

    def sharing(self) -> bool:
        conf = peer.settings()
        return bool(conf["on"]) and peer.consent_current(conf)

    def my_return(self) -> dict | None:
        if not self.node.listener.running:
            return None
        return {"host": self.node.host, "ips": self.node.ips[:3], "port": self.node.listener.port}

    async def pass_once(self, publish: bool | None = None) -> None:
        """One round: membership, the box, decisions to tell, and now and then the packages."""
        now = time.monotonic()
        if publish is None:
            publish = now - self.published >= PUBLISH_EVERY
        for hub in peer_hubs.records():
            try:
                if hub.get("state") == peer_hubs.PENDING or now - self.asked.get(hub["id"], 0) >= REFRESH_EVERY:
                    self.asked[hub["id"]] = now
                    hub = await self.hubs.refresh(hub, self.my_return())
                if hub.get("state") != peer_hubs.ACTIVE:
                    continue
                await self.post.poll(hub)
                await self.post.tell(hub)
                if publish:
                    for _, project in self.engine.projects():
                        await peer_packages.publish(self.post, hub, project, self.cache, self.sharing())
                if hub.get("error"):
                    peer_hubs.update(hub["id"], error="")
            except (peer_hubs.HubFailed, peer_transport.Failed) as exc:
                peer_hubs.update(hub["id"], error=str(exc))
            except Exception:
                traceback.print_exc()
        if publish:
            self.published = now

    async def clock(self) -> None:
        while True:
            try:
                if peer.available()[0] and not self.node.refused() and not self.ctx.maintenance.get("moving") \
                        and peer_hubs.records():
                    await self.pass_once()
            except Exception:
                traceback.print_exc()
            await asyncio.sleep(PASS)


def routes(ctx) -> list:
    node = ctx.peer
    member = Member(ctx, node, ctx.peer_sync)
    ctx.peer_member = member
    clock: list = []

    async def started() -> None:
        clock.append(asyncio.create_task(member.clock()))

    async def stopping() -> None:
        for task in clock:
            task.cancel()

    ctx.startup_hooks.append(started)
    ctx.shutdown_hooks.append(stopping)

    def api(handler):
        @functools.wraps(handler)
        async def refused(request):
            try:
                return await handler(request)
            except peer_hubs.HubFailed as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
            except peer_transport.Failed as exc:
                raise ctx.ApiError(400, f"{peer_transport.STAGES[exc.stage]}: {exc.text}", exc.stage) from None
        return ctx.api(refused)

    def must_work() -> None:
        ok, reason = peer.available()
        if why := node.refused() or (None if ok else reason):
            raise ctx.ApiError(403, why, "forbidden")

    def active(request) -> dict:
        hub = peer_hubs.find(request.path_params["hid"])
        if hub.get("state") != peer_hubs.ACTIVE:
            raise ctx.ApiError(409, "승인된 중계 서버에서만 됩니다.", "pending")
        return hub

    @api
    async def listing(request):
        return {"hubs": [peer_hubs.view(h) for h in peer_hubs.records()]}

    @api
    async def enrol(request):
        data = await ctx.body(request)
        must_work()
        code = data.get("code")
        if not isinstance(code, str):
            raise ctx.ApiError(400, "허브 코드를 붙여 넣으세요.", "bad_request")
        record = await member.hubs.enrol(code, member.my_return())
        return {"hub": peer_hubs.view(record)}, 201

    @api
    async def leave(request):
        must_work()
        await member.hubs.leave(request.path_params["hid"])
        return {"ok": True}

    @api
    async def members(request):
        must_work()
        hub = active(request)
        paired = {p["id"] for p in peer.active_peers()}
        return {"members": [{"id": m["id"], "name": m["name"], "last_seen": m["last_seen"], "paired": m["id"] in paired}
                            for m in await member.hubs.directory(hub)]}

    @api
    async def pair(request):
        data = await ctx.body(request)
        must_work()
        hub, who = active(request), data.get("member")
        if not isinstance(who, str):
            raise ctx.ApiError(400, "PC를 고르세요.", "bad_request")
        made = await member.post.ask_pair(hub, who, member.my_return())
        return {key: made[key] for key in ("join", "peer_name", "digits", "state")}

    base = "/api/peer/hubs"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base, listing), ("POST", base, enrol), ("DELETE", base + "/{hid}", leave),
        ("GET", base + "/{hid}/members", members), ("POST", base + "/{hid}/pair", pair))]
