"""Web server: 언어 점검 (Korean output guard, askdb/koguard.py). `ctx` is built by `web.create_app`.

- the extra hook puts the language rule (`koguard.note`) in front of a chat question;
- `question_for` repeats it at the end of the question for a Qwen model, and for any model that
  drifted ≥ 3 times in its last 20 answers (`web.run_ask` calls it);
- the answer hook (first of `ctx.answer_hooks`) repairs the answer and the report's prose fields,
  makes at most ONE rewrite call through the same connection, and gives entry["koguard"] for the
  근거 panel (the notice and the model's original);
- GET/PUT /api/koguard: 설정 › 답변 › 답변 언어; GET/PUT .../chats/{cid}/koguard: the per-chat choice.

The seams where model text is checked are listed in docs/release-notes-0.8.9.md.
"""
from __future__ import annotations

import secrets
import traceback

from starlette.routing import Route

from . import backends, koguard, plainchat

REWRITE_TOKENS = 8000


def chat_choice(choice, node: dict | None):
    """What a question of this conversation runs with (the rule of `web.effective`)."""
    from . import apps

    if (node is None or backends.BACKENDS.get(choice.backend) is None or choice.backend in apps.ADAPTERS
            or not (node.get("model") or node.get("effort"))):
        return choice
    return backends.Choice(choice.backend, node.get("model") or choice.model, choice.source,
                           node.get("effort") or None)


def language_of(project, cid: str | None, settings: dict | None = None) -> str:
    settings = settings or koguard.load_settings()
    chosen = koguard.chat_language(project.local, cid) if cid else None
    return chosen or settings["language"]


def question_for(project, ask, choice) -> str:
    """The question as the model is given it: with the rule repeated last when `koguard.wants_tail`."""
    try:
        language = language_of(project, ask.chat)
        often = koguard.drift_of(koguard.model_key(choice.backend, choice.model))["often"]
        return koguard.asked(ask.question, koguard.wants_tail(language, ask.question, choice.model, often))
    except Exception:  # the question goes as it was asked
        traceback.print_exc()
        return ask.question


def context_for(settings: dict, language: str, question: str, model: str | None, evidence=()) -> koguard.Context:
    return koguard.Context(question=question or "", evidence=tuple(e for e in evidence if isinstance(e, str)),
                           language=language,
                           sensitivity=koguard.effective_sensitivity(settings["sensitivity"], model),
                           gloss=settings["gloss"], repair=settings["repair"])


async def rewrite(outcome: koguard.Outcome, context: koguard.Context, choice) -> koguard.Outcome:
    """The one rewrite call, through the connection (and its consent) that answered. Any failure
    keeps the deterministic result."""
    from . import wiki_build

    fence = secrets.token_hex(6)
    prompt = koguard.rewrite_prompt(outcome.text, fence) + "\n" + wiki_build.TOOL_LINE
    try:
        with wiki_build.empty_project() as root:
            reply = await backends.complete(choice, prompt, root, max_tokens=REWRITE_TOKENS, loose=True)
    except Exception:  # Cut, BackendError, a refused consent: the notice says what is left
        return outcome
    return koguard.accept_rewrite(outcome, reply or "", fence, context)


def guard_answer(found, context: koguard.Context, choice=None, run_async=None) -> koguard.Outcome:
    """Repairs `found` (an `agent.Answer`) in place and returns the outcome of its text. The prose
    fields of the report (assumptions, clarification, follow-ups, chart title) get the
    deterministic pass; the SQL, the result table and the artifact are never touched."""
    outcome = koguard.process(found.text or "", context)
    if outcome.needs_rewrite and context.repair and choice is not None and run_async is not None:
        try:
            outcome = run_async(rewrite, outcome, context, choice)
        except Exception:
            traceback.print_exc()
    found.text = outcome.text
    found.assumptions = [koguard.clean(a, context) if isinstance(a, str) else a for a in found.assumptions or []]
    if isinstance(found.clarification, str):
        found.clarification = koguard.clean(found.clarification, context)
    found.followups = [koguard.clean(f, context) if isinstance(f, str) else f for f in found.followups or []]
    if isinstance(found.chart, dict) and isinstance(found.chart.get("title"), str):
        found.chart = {**found.chart, "title": koguard.clean(found.chart["title"], context)}
    return outcome


def drifted(outcome: koguard.Outcome) -> bool:
    """A drifted answer: another script or garbage was in the model's text (punctuation alone is not)."""
    return bool(outcome.fixes.get("han") or outcome.fixes.get("garbage") or outcome.rewritten
                or outcome.left.runs or outcome.left.garbage)


def routes(ctx) -> list:
    def note(project, hub, node, data):
        """Extra hook: the language rule, by the conversation's choice or the setting."""
        settings = koguard.load_settings()
        language = language_of(project, node.get("id"), settings)
        rule = koguard.note(language)
        return ([rule] if rule else []), None, {}

    def hook(project, hub, ask, found) -> dict:
        """Answer hook: runs first, so the later hooks (citations, pictures, 근거) see the repaired text."""
        if found is None:
            return {}
        settings = koguard.load_settings()
        language = language_of(project, ask.chat, settings)
        scheduled = getattr(ask, "scheduled_result", None) is not None
        if scheduled:
            # Never send a scheduled answer to the interactive default for a second model call.
            choice = backends.Choice(found.backend, found.model, None)
        else:
            _, choice, _ = backends.current()
            node = None
            try:
                node = ctx.chat_node(hub.store, ask.chat)
            except Exception:
                pass
            choice = chat_choice(choice, node)
        model = choice.model or found.model
        evidence = [item.get("content") for item in found.evidence or [] if isinstance(item, dict)]
        context = context_for(settings, language, ask.question, model, evidence)

        def run_async(fn, *args):
            from anyio import from_thread
            return from_thread.run(fn, *args)

        outcome = guard_answer(found, context, choice, None if scheduled else run_async)
        try:
            koguard.record_drift(koguard.model_key(choice.backend, model), drifted(outcome))
        except OSError:
            pass
        summary = outcome.summary()
        return {"koguard": summary} if summary else {}

    @ctx.api
    async def show_settings(request):
        return {"settings": await ctx.blocking(koguard.load_settings), "models": await ctx.blocking(koguard.drift_of)}

    @ctx.api
    async def save_settings(request):
        data = await ctx.body(request)
        try:
            saved = await ctx.blocking(koguard.save_settings, data)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return {"settings": saved}

    def chat_view(project, cid: str) -> dict:
        settings = koguard.load_settings()
        chosen = koguard.chat_language(project.local, cid)
        return {"language": chosen, "effective": chosen or settings["language"]}

    @ctx.api
    async def show_chat(request):
        _, project, _, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        ctx.chat_node(store, cid)
        return await ctx.blocking(chat_view, project, cid)

    @ctx.api
    async def save_chat(request):
        _, project, _, store = ctx.open_store(request)
        cid = ctx.path_id(request)
        ctx.chat_node(store, cid)
        data = await ctx.body(request)
        try:
            await ctx.blocking(koguard.set_chat_language, project.local, cid, data.get("language"))
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None
        return await ctx.blocking(chat_view, project, cid)

    hook.first = True  # it repairs the text: `web.run_hooks` ends it before the other hooks start
    # 일반 대화 is checked too: the rule and the check read no project data (plainchat.plain_safe).
    plainchat.mark(note, hook)
    if hasattr(ctx, "plain_hooks"):
        ctx.plain_hooks.insert(0, note)
    ctx.extra_hooks.insert(0, note)  # first: the notes that must stand right before the question keep their place
    ctx.answer_hooks.insert(0, hook)
    return [Route("/api/koguard", show_settings, methods=["GET"]),
            Route("/api/koguard", save_settings, methods=["PUT"]),
            Route(ctx.base + "/chats/{cid}/koguard", show_chat, methods=["GET"]),
            Route(ctx.base + "/chats/{cid}/koguard", save_chat, methods=["PUT"])]
