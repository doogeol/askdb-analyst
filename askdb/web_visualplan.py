"""Web server: the figures the app draws by itself (design docs/design-auto-visuals.md). `ctx` is built by
`web.create_app`. Two things live here:

- the answer hook (`visual_plan.hook`), which stores `entry["visual_plan"]` with every answer under 자동, 많이 and
  적게 (and in 일반 대화: it reads only the answer's own words), and
- `POST .../chats/{cid}/entries/{eid}/visuals`, the 시각화 만들기 button and the quick actions beside a table.
  The request only names what to look at (`target`, `want`); everything is read from the stored answer. Only the
  key `visual_plan` of an entry is ever written. Nothing here calls a model or runs SQL.
"""
from __future__ import annotations

from starlette.routing import Route

from . import backends, plainchat, visual_plan

MAX_BODY = 1024
BAD = "요청이 올바르지 않습니다."


def routes(ctx) -> list:
    plainchat.mark(visual_plan.hook)
    visual_plan.warm()   # the first answer should not pay for the imports
    ctx.answer_hooks.append(visual_plan.hook)

    def asked(data: dict) -> tuple[dict | None, str | None]:
        target, want = data.get("target"), data.get("want")
        if target is not None:
            n = target.get("n", 0) if isinstance(target, dict) else None
            if not isinstance(target, dict) or target.get("from") not in visual_plan.FROMS \
                    or type(n) is not int or not 0 <= n <= 9999:
                raise ctx.ApiError(400, "target: 'from'은 sql, md_table, text 중 하나이고 n은 0 이상의 정수여야 합니다.")
            target = {"from": target["from"], "n": n}
        if want is not None and want not in visual_plan.WANTS:
            raise ctx.ApiError(400, "want: chart, flow, diagram, timeline 중 하나여야 합니다.")
        return target, want

    def make(entry: dict, target, want) -> tuple[dict, int]:
        settings = backends.load_settings()[0]
        try:
            return visual_plan.forced(entry, settings, target, want)
        except LookupError:
            raise ctx.ApiError(404, visual_plan.MISSING, "not_found") from None

    @ctx.api
    async def visuals(request):
        _, project, hub, store = ctx.open_store(request)
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise ctx.ApiError(400, BAD)
        data = await ctx.body(request)
        target, want = asked(data)
        cid, eid = ctx.path_id(request), request.path_params["eid"]
        ctx.chat_node(store, cid)
        if cid in hub.asks:
            raise ctx.ApiError(409, "답을 만드는 중입니다. 끝난 뒤 다시 누르세요.", "busy")
        async with hub.edit:  # one change at a time; the plan is made from the stored answer
            entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
            if entry is None:
                raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found")
            made, added = await ctx.blocking(make, entry, target, want)
            try:
                await ctx.blocking(store.amend, cid, eid, {"visual_plan": made})
            except Exception as exc:
                status = getattr(exc, "status", None)
                if status == 404:
                    raise ctx.ApiError(404, "답변을 찾을 수 없습니다.", "not_found") from None
                raise
        return {"visual_plan": made, "added": added}

    return [Route(ctx.base + "/chats/{cid}/entries/{eid}/visuals", visuals, methods=["POST"])]
