"""Web server: 일정 모아보기 (design-boards.md 5) and the chat rule of the schedule blocks. `ctx` is built by
`web.create_app`. Read-only: the route only reads the wiki's pages (`schedule.gather`) and redacts what it
returns; the rule goes with a question that asks for a board or a timeline."""
from __future__ import annotations

import datetime as dt

from starlette.routing import Route

from . import plainchat, schedule
from .web_wiki_tree import refusing

MAX_FOLDER = 400


def day_of(asked: str | None, now: dt.date | None = None) -> dt.date:
    """The browser's calendar day if it is within a day of this PC's, else this PC's own (askdb runs on the
    person's own PC, so both are the same calendar; the browser's is only trusted near it)."""
    now = now or dt.date.today()
    if isinstance(asked, str) and schedule.valid_date(asked):
        given = dt.date.fromisoformat(asked)
        if abs((given - now).days) <= 1:
            return given
    return now


def routes(ctx) -> list:
    refused = refusing(ctx)
    ctx.extra_hooks.append(schedule.extra_hook)       # the rule of the schedule blocks, with a question for one
    plainchat.mark(schedule.extra_hook)
    if hasattr(ctx, "plain_hooks"):
        ctx.plain_hooks.append(schedule.extra_hook)

    @ctx.api
    async def gather(request):
        _, project, _ = ctx.open_project(request)
        query = request.query_params
        folder = query.get("folder") or ""
        if len(folder) > MAX_FOLDER:
            raise ctx.ApiError(400, "folder: 폴더 이름이 너무 깁니다.")
        return await ctx.blocking(refused, schedule.gather, project, day_of(query.get("today")), folder)

    return [Route(ctx.base + "/wiki/schedule", gather, methods=["GET"])]
