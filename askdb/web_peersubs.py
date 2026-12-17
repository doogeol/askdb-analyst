"""Web server: 내 구독 (contract docs/agent-contract.md, Phase 2, the subscriber's side). `ctx.peer_sync` is the
engine the 작업 panel reads and `ctx.peer` (web_peer) says whether this run may talk to other PCs.

Every route is refused to a request from another PC by `web.refusal` (all methods, `PEER_PATHS`).
"""
from __future__ import annotations

import asyncio
import functools
import time

from starlette.routing import Route

from . import peer, peer_copy, peer_join, peer_send, peer_sync, peer_transport, wiki


def routes(ctx) -> list:
    node = ctx.peer
    engine = peer_sync.Engine(ctx, node)
    ctx.peer_sync = engine
    node.after_start.append(lambda: engine.announce(node.host, node.ips, node.listener.port))
    clock: list = []

    async def started() -> None:
        engine.recover()
        clock.append(asyncio.create_task(engine.clock()))

    async def stopping() -> None:
        for task in clock:
            task.cancel()
        await engine.shutdown()

    ctx.startup_hooks.append(started)
    ctx.shutdown_hooks.append(stopping)
    ctx.extra_hooks.append(peer_copy.extra_hook)
    ctx.attention_hooks.append(lambda: [
        {"kind": "outbox", "text": f"{v['title']}: {v['state_word']}", "tab": "subs", "ref": None}
        for v in engine.account_outbox().views() if v["state"] == "failed"])

    ctx.project_attention_hooks.append(lambda project: peer_send.failed(engine, project))

    def api(handler):
        @functools.wraps(handler)
        async def refused(request):
            try:
                return await handler(request)
            except (peer_copy.SubError, peer_join.JoinError) as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
            except peer_transport.Failed as exc:
                raise ctx.ApiError(400, f"{peer_transport.STAGES[exc.stage]}: {exc.text}", exc.stage) from None
            except wiki.WikiError as exc:
                raise ctx.ApiError(400, str(exc), "bad_request") from None
            except ValueError as exc:
                raise ctx.ApiError(400, str(exc), "bad_request") from None
        return ctx.api(refused)

    def must_work() -> None:
        ok, reason = peer.available()
        if why := node.refused() or (None if ok else reason):
            raise ctx.ApiError(403, why, "forbidden")

    def my_return() -> dict | None:
        if not node.listener.running:
            return None
        return {"host": node.host, "ips": node.ips[:3], "port": node.listener.port}

    def one(request):
        name, project, _ = ctx.open_project(request)
        return name, project, request.path_params.get("sid", "")

    # --- joins (account) ------------------------------------------------------------------------------

    @api
    async def join(request):
        data = await ctx.body(request)
        must_work()
        code = data.get("code")
        if not isinstance(code, str):
            raise ctx.ApiError(400, "초대 코드를 붙여 넣으세요.", "bad_request")
        label = peer.clean_name(data["name"]) if data.get("name") else None
        made = await peer_join.start(engine.client, code, label, my_return(), time.time())
        return {**{k: made[k] for k in ("join", "peer_name", "addresses", "digits", "state")}}

    @api
    async def joins(request):
        must_work()
        return {"joins": await peer_join.refresh(engine.client, time.time())}

    @api
    async def unjoin(request):
        if not peer_join.delete(request.path_params["qid"]):
            raise ctx.ApiError(404, "연결 요청을 찾을 수 없습니다.", "not_found")
        return {"ok": True}

    # --- subscriptions (project) -----------------------------------------------------------------------

    @api
    async def listing(request):
        name, project, _ = one(request)
        subs = peer_copy.load(project)
        taken = {(s["peer"], s["share"]) for s in subs}
        ready = [peer_join.view(j) for j in peer_join.load()
                 if j["state"] == "approved" and not j.get("taken") and j.get("shares")
                 and not all((j["peer"], s["id"]) in taken for s in j["shares"])]
        return {"subs": [engine.view(name, project, s) for s in subs], "joins": ready}

    @api
    async def add(request):
        name, project, _ = one(request)
        data = await ctx.body(request)
        must_work()
        sub = await engine.create(name, project, data)
        return {"sub": engine.view(name, project, sub)}, 201

    @api
    async def show(request):
        name, project, sid = one(request)
        return engine.detail(name, project, sid)

    @api
    async def change(request):
        name, project, sid = one(request)
        data = await ctx.body(request)
        return {"sub": engine.view(name, project, engine.change(project, sid, data))}

    @api
    async def remove(request):
        name, project, sid = one(request)
        await engine.remove(name, project, sid, request.query_params.get("keep") == "1")
        return {"ok": True}

    @api
    async def item(request):
        _, project, sid = one(request)
        iid = request.path_params["iid"]
        found = await engine.read(project, sid, iid)
        record = peer_copy.manifest(project, sid)[iid]
        if found["kind"] == "note":  # what a 제안 or an edit starts from
            found.update(sha=record["sha"], body=wiki.split_front(found["text"])[2])
            if waiting := peer_send.pending(engine, project, sid, iid):
                found["pending"] = waiting
        return found

    # --- 제안 and 편집 -------------------------------------------------------------------------------

    @api
    async def proposals(request):
        _, project, sid = one(request)
        peer_copy.get(project, sid)
        if peer.available()[0] and not node.refused():
            await peer_send.poll(engine, project, sid)
        return {"proposals": peer_send.views(engine, project, sid)}

    @api
    async def propose(request):
        _, project, sid = one(request)
        data = await ctx.body(request)
        must_work()
        return await peer_send.propose(engine, project, sid, data)

    @api
    async def write_item(request):
        _, project, sid = one(request)
        data = await ctx.body(request)
        must_work()
        return await peer_send.write_item(engine, project, sid, request.path_params["iid"], data)

    @api
    async def retry(request):
        _, project, sid = one(request)
        peer_send.retry(engine, project, sid, request.path_params["oid"])
        engine.background(engine.outbox(project).flush(engine.client, True))
        return {"ok": True}

    @api
    async def discard(request):
        _, project, sid = one(request)
        peer_send.discard(engine, project, sid, request.path_params["oid"])
        return {"ok": True}

    @api
    async def bound(request):
        _, project, _ = one(request)
        out = []
        for sub in peer_copy.load(project):
            items = [{key: i.get(key, "") for key in ("id", "title", "path", "kind")}
                     for i in peer_copy.manifest(project, sub["id"]).values() if i.get("kind") != "picture"]
            out.append({"id": sub["id"], "name": peer_copy.title(sub), "level": sub.get("level_seen", 1),
                        "items": sorted(items, key=lambda i: str(i["path"]))})
        return {"subs": out}

    @api
    async def pull(request):
        name, project, sid = one(request)
        must_work()
        engine.start(name, project, sid)
        return {"ok": True}, 202

    @api
    async def stop(request):
        name, project, sid = one(request)
        peer_copy.get(project, sid)
        await engine.stop(name, sid)
        return {"ok": True}

    @api
    async def address(request):
        name, project, sid = one(request)
        data = await ctx.body(request)
        must_work()
        return {"sub": engine.view(name, project, engine.set_address(name, project, sid, data.get("code")))}

    @api
    async def test(request):
        _, project, sid = one(request)
        must_work()
        return await engine.test(project, sid)

    base, sub = ctx.base + "/peer/subs", ctx.base + "/peer/subs/{sid}"
    return [Route(path, handler, methods=[method]) for method, path, handler in (
        ("POST", "/api/peer/join", join), ("GET", "/api/peer/joins", joins),
        ("DELETE", "/api/peer/joins/{qid}", unjoin),
        ("GET", base, listing), ("POST", base, add), ("GET", sub, show), ("PATCH", sub, change),
        ("DELETE", sub, remove), ("GET", sub + "/items/{iid}", item), ("POST", sub + "/pull", pull),
        ("POST", sub + "/stop", stop), ("POST", sub + "/address", address), ("POST", sub + "/test", test),
        ("GET", sub + "/proposals", proposals), ("POST", sub + "/proposals", propose),
        ("PUT", sub + "/items/{iid}", write_item), ("POST", sub + "/outbox/{oid}/retry", retry),
        ("DELETE", sub + "/outbox/{oid}", discard), ("GET", ctx.base + "/peer/bound", bound))]
