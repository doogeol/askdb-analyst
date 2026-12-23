"""Web server: the wiki guide and its outline (design wiki guide §7.2). `ctx` is built by `web.create_app`.

The guide is a small file in `wiki/.guide/`; reading it never fails (a bad file is shown as a problem), and a write
is refused while a sync runs. The model steps (draft, proposal, sample) are added by their own modules.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import traceback

import duckdb
from starlette.responses import Response
from starlette.routing import Route

from . import (agent, aijobs, app_usage, apps, backends, connections, koguard, wiki, wiki_build, wiki_guide, wiki_outline,
               read_snapshot, subwork, web_wiki_guide_check, wiki_sample)

BUSY = "동기화 중에는 위키 가이드를 저장할 수 없습니다."
TARGETS = {"draft": "guide:draft", "outline": "guide:outline", "sample": "guide:sample"}
TITLES = {"draft": "가이드 초안", "outline": "개요 제안", "sample": "시험 빌드"}
RUNNING = {"draft": "이미 AI가 가이드 초안을 만드는 중입니다. 끝나거나 중지한 뒤에 시키세요.",
           "outline": "이미 AI가 개요를 제안하는 중입니다. 끝나거나 중지한 뒤에 시키세요.",
           "sample": "이미 시험 빌드를 하는 중입니다. 끝나거나 중지한 뒤에 시키세요."}
GUIDE_REQUIRED = "먼저 위키 가이드를 만드세요: 주제 한 문장과 유형이면 됩니다."


def types() -> list[dict]:
    return [{"id": key, "name": name, "text": text, "closed": key in wiki_guide.CLOSED_TYPES,
             "forms": wiki_guide.PRESETS[key]["forms"], "defaults": wiki_guide.default(key)}
            for key, (name, text) in wiki_guide.TYPES.items()]


def enums() -> dict:
    return {field: [{"value": value, "word": word, "help": help_text} for value, (word, help_text) in words.items()]
            for field, words in wiki_guide.ENUMS.items()}


def forms() -> list[dict]:
    return [{"id": key, "name": form["name"], "kind": form["kind"],
             "sections": [{"name": name, "required": name in form["required"]} for name in form["sections"]]}
            for key, form in wiki_guide.FORMS.items()]


def routes(ctx) -> list:
    def gathered(project):
        """One look at the warehouse for a whole GET; None when there is none or it cannot be read."""
        if not project.warehouse.is_file():
            return None
        try:
            return wiki_build.gather(project, every=True)
        except duckdb.Error:  # a damaged or very old warehouse: the guide is still shown
            return None

    def sources_of(project, guide, data) -> list[dict]:
        if data is None:
            return []
        roles = (guide or {}).get("sources", {})
        out = []
        for item in wiki_build.scope(project, data):
            parts = sum(len(doc["parts"]) for (source, _), doc in data["documents"].items() if source == item["source"])
            out.append({**item, "parts": parts, "related": None,
                        "role": roles.get(item["source"], {}).get("role", "background")})
        return out

    def quietly(function, *args, default=None):
        """A helper of the GET never takes the whole screen down."""
        try:
            return function(*args)
        except (OSError, duckdb.Error, ValueError, KeyError, TypeError, wiki.WikiError):
            return default

    def counts(project) -> dict:
        found = [page for page in wiki.pages(project) if page.kind != "index"]
        return {"total": len(found), **{kind: sum(page.kind == kind for page in found) for kind in ("term", "rule", "topic")}}

    def stored(project, name: str) -> dict | None:
        found = wiki.read_json(wiki_outline.guide_folder(project) / name)
        return found or None

    def read(project) -> dict:
        problems, guide, outline = [], None, None
        try:
            guide = wiki_guide.load(project)
        except wiki_guide.GuideError as exc:
            problems.append(str(exc))
        try:
            outline = wiki_guide.load_outline(project, guide) if guide else None
        except wiki_guide.GuideError as exc:
            problems.append(str(exc))
        data = gathered(project)
        estimate = (quietly(lambda: wiki_build.estimate(project, data, guide, outline,
                                                          workers=subwork.workers(ceiling=max(1, ctx.slots.total() - 1))))
                    if guide and data is not None else None)
        scale = quietly(wiki_outline.scale, project, data, guide) if guide and data is not None else None
        names = quietly(wiki_outline.names_of, project, data, default=[]) if guide and data is not None else []
        found = wiki_outline.candidates(project, data, guide, outline, names) if guide and data is not None else []
        drift = None
        if guide and outline and outline.get("accepted") and data is not None:
            got = quietly(wiki_outline.drift, project, data, guide, outline)
            drift = got if got and got["basis"] else None
        proposal = stored(project, wiki_outline.PROPOSAL_FILE)
        if not (guide and proposal and proposal.get("guide_version") == guide["version"]):
            proposal = None
        elif outline and outline.get("items"):
            proposal = {**proposal, "diff": wiki_outline.diff_proposal(outline, proposal)}
        return {"guide": guide, "version": guide["version"] if guide else 0, "problems": problems,
                "types": types(), "enums": enums(), "forms": forms(),
                "masks": [{"value": key, "word": word} for key, word in wiki_guide.MASKS.items()],
                "outline": outline, "hashes": wiki_guide.hashes(guide) if guide else None,
                "sources": sources_of(project, guide, data), "estimate": estimate, "pages": counts(project),
                "jobs": {"draft": None, "outline": None, "sample": None},
                "draft": stored(project, wiki_outline.DRAFT_FILE), "proposal": proposal, "drift": drift,
                "sample": quietly(wiki_sample.sample_status, project, guide, outline) if guide else None,
                "retrofit": quietly(wiki_sample.retrofit, project, guide, problems, default={"card": False, "pages": 0}),
                "candidates": found, "scale": scale,
                "flag_words": wiki_guide.FLAG_WORDS}

    def latest(hub, target: str) -> dict | None:
        found = [s for s in hub.ai_jobs.values() if s.get("target") == target]
        return aijobs.public(found[-1]) if found else None

    def refused(function, *args):
        try:
            return function(*args)
        except wiki_guide.OutlineError as exc:
            raise ctx.ApiError(400, str(exc), "bad_outline", field=exc.field) from None
        except wiki_guide.GuideError as exc:
            raise ctx.ApiError(400, str(exc), "bad_guide", field=exc.field) from None
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), exc.code) from None

    def version_of(data: dict):
        version = data.get("base_version")
        if version is not None and (type(version) is not int or version < 0):
            raise ctx.ApiError(400, "base_version: 0 이상의 정수여야 합니다.")
        return version

    def writable(hub) -> None:
        if hub.sync["running"]:
            raise ctx.ApiError(409, BUSY, "busy")

    @ctx.api
    async def show(request):
        _, project, hub = ctx.open_project(request)
        async with ctx.reading(hub):
            body = await ctx.blocking(read, project)
            if hub.sync["running"] and not project.warehouse.is_file():
                roles = (body["guide"] or {}).get("sources", {})
                body["sources"] = [{**item, "parts": None, "related": None,
                                    "role": roles.get(item["source"], {}).get("role", "background")}
                                   for item in await ctx.blocking(wiki_build.waiting_scope, project)]
                body["waiting"] = True
        body["jobs"] = {which: latest(hub, target) for which, target in TARGETS.items()}
        return body

    @ctx.api
    async def put_guide(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        async with hub.edit:
            writable(hub)
            saved, notices = await ctx.blocking(refused, wiki_guide.save, project, data.get("guide"), version_of(data))
        return {"guide": saved, "version": saved["version"], "hashes": wiki_guide.hashes(saved), "notices": notices}

    @ctx.api
    async def export(request):
        _, project, _ = ctx.open_project(request)
        text = await ctx.blocking(refused, wiki_guide.export_text, project)
        return Response(text, media_type="text/yaml; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="guide.yaml"'})

    @ctx.api
    async def import_(request):
        ctx.open_project(request)
        data = await ctx.body(request)
        text = ctx.string(data, "text", wiki_guide.MAX_FILE)
        guide, notices = await ctx.blocking(refused, wiki_guide.import_text, text)
        return {"guide": guide, "notices": notices}

    @ctx.api
    async def put_outline(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)

        def save():
            guide = wiki_guide.load(project)
            if guide is None:
                raise ctx.ApiError(409, "먼저 위키 가이드를 저장하세요.", "no_guide")
            return wiki_guide.save_outline(project, data.get("outline"), version_of(data), guide)

        def keep_basis(guide):
            data = gathered(project)
            if data is None:
                return None
            try:
                wiki_outline.store_basis(project, data, guide)
            except OSError:
                return "자료가 바뀐 정도를 비교할 기준을 저장하지 못했습니다."

        async with hub.edit:
            writable(hub)
            saved, notices = await ctx.blocking(refused, save)
            more = await ctx.blocking(lambda: keep_basis(wiki_guide.load(project)))
        return {"outline": saved, "version": saved["version"], "notices": [*notices, *([more] if more else [])]}

    # --- the planning jobs ---------------------------------------------------------------------------

    def refuse_start(hub, project, which: str, choice, ai) -> None:
        """What keeps a planning call from starting now. No await between this and `aijobs.start`."""
        if hub.wiki.get("running"):
            raise ctx.ApiError(409, "위키를 만드는 중에는 AI에게 시킬 수 없습니다.", "busy")
        if which == "sample":
            check = web_wiki_guide_check.current(hub)
            if check and check["running"]:
                raise ctx.ApiError(409, "가이드 점검이 끝난 뒤 다시 시도하세요.", "busy")
        there = next((s for s in aijobs.running(hub, "wiki_guide") if s.get("target") == TARGETS[which]), None)
        if there is not None:
            raise ctx.ApiError(409, RUNNING[which], "busy", job=there["id"])
        if ctx.testing():
            raise ctx.ApiError(409, "연결 테스트 중에는 AI에게 시킬 수 없습니다.", "busy")
        if not project.warehouse.is_file():
            raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
        if not ai["ready"]:
            raise ctx.ApiError(409, ai["reason"], "ai_not_ready")
        if choice.backend in apps.ADAPTERS and (reason := app_usage.refusal(choice.backend, "wiki_build")):
            raise ctx.ApiError(409, reason, "ai_not_ready")

    def work_of(project, hub, choice, which: str, plan):
        """`plan(data)` -> (prompts, how to read the replies); the replies are read in `finish`."""
        async def work(say):
            calls, failure = 0, None
            try:
                purpose = apps.purpose("wiki_build") if choice.backend in apps.ADAPTERS else contextlib.nullcontext()
                with purpose:
                    say("read")
                    try:
                        data = await wiki_build.read_documents(project, snapshot=read_snapshot.use(project, hub))
                    except duckdb.Error:
                        raise ctx.ApiError(409, "자료를 읽지 못했습니다. 동기화가 끝난 뒤에 다시 시도하세요.", "busy") from None
                    made = await asyncio.to_thread(plan, data)
                    replies = []
                    with wiki_build.empty_project() as root:
                        for number, prompt in enumerate(made["prompts"], 1):
                            say("model", {"section": [number, len(made["prompts"])]})
                            try:
                                async with ctx.slots:
                                    reply = await backends.complete(choice, prompt, root)
                                calls += 1
                                replies.append(koguard.guard_text(reply, evidence=(prompt,))[0])
                            except asyncio.CancelledError:
                                raise
                            except (Exception, SystemExit) as exc:
                                calls += 1
                                failure = exc
                    if not replies:
                        message = str(failure) if isinstance(failure, backends.BackendError) else agent.describe_error(failure)
                        raise ctx.ApiError(502, message, "ai") from None
                    say("save")
                    return await asyncio.to_thread(made["finish"], replies, calls, len(made["prompts"]))
            except ctx.ApiError:
                raise
            except wiki.WikiError as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                traceback.print_exc()
                raise ctx.ApiError(502, agent.describe_error(exc), "ai") from None
        return work

    def now() -> str:
        return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    def source_names(value) -> list[str] | None:
        if value is None:
            return None
        if not (isinstance(value, list) and len(value) <= 500 and all(isinstance(s, str) and len(s) <= 200 for s in value)):
            raise ctx.ApiError(400, "sources: 자료 이름의 목록이어야 합니다.")
        return value

    @ctx.api
    async def draft(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        subject = data.get("subject")
        if not isinstance(subject, str):
            raise ctx.ApiError(400, "subject: 무엇에 관한 위키인지 한 문장으로 적어 주세요.", "bad_guide", field="subject")
        try:
            subject = wiki_guide.check({"subject": subject}, partial=True)[0]["subject"]
        except wiki_guide.GuideError as exc:
            raise ctx.ApiError(400, str(exc), "bad_guide", field=exc.field) from None
        if len(subject) < 10:
            raise ctx.ApiError(400, "subject: 무엇에 관한 위키인지 한 문장으로 적어 주세요.", "bad_guide", field="subject")
        chosen, from_pages = source_names(data.get("sources")), data.get("from_pages") is True
        _, choice, ai = await ctx.blocking(connections.current_for, "wiki")
        refuse_start(hub, project, "draft", choice, ai)

        def plan(found):
            names = wiki_build.selection(project, found, chosen)
            if from_pages:
                prompt, stats = wiki_outline.draft_from_pages_prompt(project, subject), {}
            else:
                partial = wiki_guide.check({"subject": subject}, partial=True)[0]
                dig = wiki_outline.digest(project, found, partial, None, 1, sources=set(names),
                                          room=wiki_outline.draft_room(subject, names))
                stats = {**dig.stats}
                prompt = wiki_outline.draft_prompt(subject, names, dig[0] if dig else "", dig.stats["words"])

            def finish(replies, calls, asked):
                parsed = wiki_outline.parse_draft(replies[0], names)
                notices = list(parsed["notices"])
                if parsed["dropped"]:
                    notices.append(f"AI 답 중 읽을 수 없는 {parsed['dropped']}곳은 버렸습니다.")
                if not parsed["fields"]:
                    raise ctx.ApiError(422, "AI가 쓸 수 있는 초안을 내지 않았습니다. 다시 시도하세요.", "empty")
                body = {"version": 1, "subject": subject, "fields": parsed["fields"], "notices": notices, "made_at": now(),
                        "calls": calls, "looked": stats if not from_pages else {"words": "문서 제목과 종류만 보았습니다"}}
                wiki.write_json(wiki_outline.guide_folder(project) / wiki_outline.DRAFT_FILE, body)
                return {"kind": "draft", "calls": calls, "fields": sorted(parsed["fields"])}
            return {"prompts": [prompt], "finish": finish}

        state = aijobs.start(ctx, hub, "wiki_guide", work_of(project, hub, choice, "draft", plan), title=TITLES["draft"],
                             target=TARGETS["draft"])
        return {"id": state["id"]}, 202

    @ctx.api
    async def propose(request):
        _, project, hub = ctx.open_project(request)
        await ctx.body(request)
        guide = await ctx.blocking(refused, wiki_guide.load, project)
        if guide is None:
            raise ctx.ApiError(409, GUIDE_REQUIRED, "guide_required")
        outline = await ctx.blocking(refused, wiki_guide.load_outline, project, guide)
        _, choice, ai = await ctx.blocking(connections.current_for, "wiki")
        refuse_start(hub, project, "outline", choice, ai)

        def plan(data):
            made = wiki_outline.outline_prompts(project, data, guide, outline)

            def finish(replies, calls, asked):
                counted = {}
                lists = [wiki_outline.parse_outline(reply, made["docs"], guide, counted) for reply in replies]
                items = wiki_outline.merge(lists, guide)
                notices = list(made["notices"])
                if calls < asked or len(replies) < asked:
                    notices.append(f"개요 제안 {asked}회 중 {len(replies)}회의 답만 받았습니다.")
                if counted.get("dropped"):
                    notices.append(f"AI 답 중 형식이 맞지 않는 {counted['dropped']}곳은 버렸습니다.")
                if not items:
                    raise ctx.ApiError(422, "AI가 쓸 수 있는 항목을 내지 않았습니다. 다시 시도하세요.", "empty")
                names = wiki_outline.names_of(project, data)
                found = wiki_outline.candidates(project, data, guide, {"items": items}, names)
                body = {"version": 1, "guide": guide["id"], "guide_version": guide["version"], "items": items,
                        "candidates": found, "notices": notices, "made_at": now(), "calls": calls,
                        "looked": {k: made["stats"][k] for k in ("documents", "looked", "chars", "words")}}
                wiki.write_json(wiki_outline.guide_folder(project) / wiki_outline.PROPOSAL_FILE, body)
                return {"kind": "outline", "calls": calls, "items": len(items), "looked": made["stats"]["words"]}
            return {"prompts": made["prompts"], "finish": finish}

        state = aijobs.start(ctx, hub, "wiki_guide", work_of(project, hub, choice, "outline", plan), title=TITLES["outline"],
                             target=TARGETS["outline"])
        return {"id": state["id"]}, 202

    async def made_outline(request, from_documents: bool):
        _, project, hub = ctx.open_project(request)
        await ctx.body(request)

        def run():
            guide = refused(wiki_guide.load, project)
            if guide is None:
                raise ctx.ApiError(409, GUIDE_REQUIRED, "guide_required")
            if from_documents:
                data = gathered(project)
                if data is None:
                    raise ctx.ApiError(409, "먼저 동기화하세요.", "no_warehouse")
                items = wiki_outline.outline_from_documents(data, guide, wiki_build.selection(project, data))
            else:
                items = wiki_outline.outline_from_pages(project, guide)
            if not items:
                raise ctx.ApiError(409, "개요로 만들 문서가 없습니다.", "empty")
            outline, notices = refused(wiki_guide.check_outline, {"items": items}, guide)
            return {"outline": outline, "notices": notices}
        async with ctx.reading(hub) if from_documents else contextlib.nullcontext():
            return await ctx.blocking(run)

    @ctx.api
    async def from_pages(request):
        return await made_outline(request, False)

    @ctx.api
    async def from_documents(request):
        return await made_outline(request, True)

    # --- the trial build (design 4.5) and the card of a wiki without a guide (4.7) -------------------------------

    def sample_inputs(project):
        """(guide, outline) of a sample, or the refusal."""
        guide = refused(wiki_guide.load, project)
        if guide is None:
            raise ctx.ApiError(409, GUIDE_REQUIRED, "guide_required")
        outline = refused(wiki_guide.load_outline, project, guide)
        if guide["type"] in wiki_guide.CLOSED_TYPES and not (outline and outline.get("accepted")):
            raise ctx.ApiError(409, "개요를 확정한 뒤에 시작하세요.", "outline_required")
        if not (outline and outline.get("items")):
            raise ctx.ApiError(409, wiki_sample.NO_OUTLINE, "no_outline")
        return guide, outline

    def item_ids(value, outline) -> list[str] | None:
        if value is None:
            return None
        if not (isinstance(value, list) and 1 <= len(value) <= wiki_sample.MOST_ITEMS
                and all(isinstance(i, str) for i in value)):
            raise ctx.ApiError(400, f"items: 개요 항목 번호의 목록(최대 {wiki_sample.MOST_ITEMS}개)이어야 합니다.")
        known = {item["id"] for item in outline["items"]}
        if any(i not in known for i in value):
            raise ctx.ApiError(400, "items: 개요에 없는 항목이 있습니다.", "bad_item")
        return list(dict.fromkeys(value))

    def sample_work(project, hub, choice, guide, outline, ids):
        async def work(say):
            try:
                purpose = apps.purpose("wiki_build") if choice.backend in apps.ADAPTERS else contextlib.nullcontext()
                with purpose, wiki_build.empty_project() as root:
                    async def call(prompt):
                        async with ctx.slots:
                            return await backends.complete(choice, prompt, root)
                    say("read")
                    return await wiki_sample.run_sample(project, choice, guide, outline, ids, say, call,
                                                        snapshot=read_snapshot.use(project, hub))
            except ctx.ApiError:
                raise
            except duckdb.Error:
                raise ctx.ApiError(409, "자료를 읽지 못했습니다. 동기화가 끝난 뒤에 다시 시도하세요.", "busy") from None
            except wiki.WikiError as exc:
                raise ctx.ApiError(exc.status, str(exc), exc.code) from None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                traceback.print_exc()
                raise ctx.ApiError(502, agent.describe_error(exc), "ai") from None
        return work

    def start_sample(hub, project, choice, ai, guide, outline, ids) -> dict:
        refuse_start(hub, project, "sample", choice, ai)
        return aijobs.start(ctx, hub, "wiki_guide", sample_work(project, hub, choice, guide, outline, ids),
                            title=TITLES["sample"], target=TARGETS["sample"])

    @ctx.api
    async def sample(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        guide, outline = await ctx.blocking(sample_inputs, project)
        ids = item_ids(data.get("items"), outline)
        _, choice, ai = await ctx.blocking(connections.current_for, "wiki")
        state = start_sample(hub, project, choice, ai, guide, outline, ids)
        return {"id": state["id"]}, 202

    @ctx.api
    async def sample_quick(request):
        _, project, hub = ctx.open_project(request)
        data = await ctx.body(request)
        writable(hub)
        change, version = data.get("change"), version_of(data)
        if change not in wiki_sample.QUICK:
            raise ctx.ApiError(400, "change: shorter, longer, easier, expert, polite, plain, brief, stricter 중 하나여야 합니다.",
                               "bad_change")
        if version is None:
            raise ctx.ApiError(400, "base_version: 보고 있는 가이드의 판 번호가 필요합니다.")
        guide, outline = await ctx.blocking(sample_inputs, project)
        _, choice, ai = await ctx.blocking(connections.current_for, "wiki")
        async with hub.edit:
            writable(hub)
            refuse_start(hub, project, "sample", choice, ai)  # nothing is saved that cannot be tried
            saved, _ = await ctx.blocking(refused, wiki_guide.save, project, wiki_sample.quick_change(guide, change), version)

        def again():
            known = {item["id"] for item in outline["items"]}
            before = wiki_sample.latest(project)
            ids = [i for i in (before or {}).get("items", ()) if i in known]
            return ids or None
        state = start_sample(hub, project, choice, ai, saved, outline, await ctx.blocking(again))
        return {"guide": saved, "version": saved["version"], "id": state["id"]}

    @ctx.api
    async def card(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        if data.get("dismiss") is not True:
            raise ctx.ApiError(400, "dismiss: true 로 보내야 합니다.")
        await ctx.blocking(wiki_sample.dismiss_card, project)
        return {"retrofit": await ctx.blocking(wiki_sample.retrofit, project, wiki_guide.load(project))}

    base = ctx.base + "/wiki"
    return web_wiki_guide_check.routes(ctx) + [Route(path, handler, methods=[method]) for method, path, handler in (
        ("GET", base + "/guide", show), ("PUT", base + "/guide", put_guide),
        ("GET", base + "/guide/export", export), ("POST", base + "/guide/import", import_),
        ("PUT", base + "/outline", put_outline), ("POST", base + "/guide/draft", draft),
        ("POST", base + "/outline/propose", propose), ("POST", base + "/outline/from-pages", from_pages),
        ("POST", base + "/outline/from-documents", from_documents), ("POST", base + "/sample", sample),
        ("POST", base + "/sample/quick", sample_quick), ("POST", base + "/guide/card", card))]
