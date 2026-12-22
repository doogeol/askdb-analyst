"""Document style choices. Local, scoped, and independent of model connections."""
import re

from starlette.routing import Route

from . import md, wiki, plainchat, report_layout, writing_styles as styles, writing_templates
from .ingest import redact, sensitive_column


def extra(project, hub, node, data):
    model = data.get("_writing")
    note = styles.instruction(model)
    if not note:
        return [], None, {}
    return [note], None, {"writing_style": model}


def _result_text(text, model, result):
    """The data prompt delegates the query table to the app. Place it at its matching section only."""
    target = writing_templates.result_section(model, result)
    if not target:
        return text
    source, rows = result["columns"], result["rows"]
    text, _ = report_layout.restore_headings(text, model)
    blocks = list(report_layout.blocks(text, False))
    if any(b.kind == "table" for b in blocks):
        return text  # a table already supplied by the writer is authoritative
    lines = md._lines(text)
    at = None
    for b in blocks:
        if b.level and b.level <= 2:
            if at is not None:
                at = b.line
                break
            if md.plain(b.label).strip() == target:
                at = len(lines)
    if at is None:
        return text

    def literal(value):
        if value is None:
            return ""
        # Treat every query cell as text, including pipes, links, newlines and keyword marks.
        value = " ".join(redact(str(value))[0].split())
        if len(value) > 500:
            value = value[:499] + "…"
        return re.sub(r"([\\|*_\x60~\[\]{}<>])", r"\\\1", value)

    names = [str(value) for value in source[:md.MAX_COLUMNS]]
    mask = [sensitive_column(name) for name in names]
    table = ["| " + " | ".join(map(literal, names)) + " |", "| " + " | ".join("---" for _ in names) + " |"]
    limit = 5 if writing_templates.layout(model) in writing_templates.COMPACT else 50
    for row in rows[:limit]:
        cells = [wiki.MASK if hide else literal(row[i] if i < len(row) else None) for i, hide in enumerate(mask)]
        table.append("| " + " | ".join(cells) + " |")
    if len(rows) > limit or len(source) > len(names) or result.get("truncated"):
        table += ["", f"조회 결과 일부만 표시했습니다. 앞 {min(limit, len(rows))}행, {len(names)}열 기준입니다."]
    return "\n".join([*lines[:at], "", *table, "", *lines[at:]])


def document_of(entry, fmt):
    """Use this turn's saved form and current text, even after the project default changes."""
    model = entry.get("writing_style")
    if model and entry.get("edited_at"):
        model = {**model, "preserve_text": True}
    text = redact(entry["text"], keep_lines=True)[0]
    text = _result_text(text, model, entry.get("result"))
    return report_layout.export(text, bool((entry.get("report_layout") or {}).get("enabled")), fmt, model)


def routes(ctx):
    plainchat.mark(extra, styles.hook)
    ctx.plain_hooks.append(extra)
    ctx.extra_hooks.append(extra)
    ctx.answer_hooks.append(styles.hook)

    @ctx.api
    async def settings(request):
        _, project, hub, store = ctx.open_store(request)
        data = await ctx.body(request)
        cid, path = data.get("chat"), data.get("path")
        if cid and cid != "new":
            if not isinstance(cid, str):
                raise ctx.ApiError(400, "대화를 확인하세요.")
            node = ctx.chat_node(store, cid)
            path = (node.get("note") or {}).get("path") or path

        def read():
            menus = styles.catalog(project)
            return {"templates": list(menus.values()), "options": styles.OPTIONS,
                    "plans": {key: writing_templates.parts(item) for key, item in styles.BUILTIN.items()},
                    "selected": styles.resolve(project, cid, path)}

        try:
            if "template" in data:
                ctx.here_only(request)
                async with hub.edit:
                    return {"template": await ctx.blocking(styles.save_template, project, data["template"])}
            if "scope" in data:
                ctx.here_only(request)
                async with hub.edit:
                    await ctx.blocking(styles.remember, project, data["scope"], data.get("choice"), cid, path)
            return await ctx.blocking(read)
        except ValueError as exc:
            raise ctx.ApiError(400, str(exc)) from None

    @ctx.api
    async def document(request):
        _, project, hub, store = ctx.open_store(request)
        cid, eid = ctx.path_id(request), request.path_params["eid"]
        ctx.chat_node(store, cid)
        entry = next((e for e in await ctx.blocking(store.entries, cid) if e.get("id") == eid), None)
        if not entry or not entry.get("text"):
            raise ctx.ApiError(404, "답변을 찾을 수 없습니다.")
        fmt = request.query_params.get("format", "md")
        if fmt not in report_layout.MIME:
            raise ctx.ApiError(400, "문서 형식을 확인하세요.")
        data = await ctx.blocking(document_of, entry, fmt)
        title = (entry.get("writing_style") or {}).get("name") or "답변"
        return ctx.attachment(data, report_layout.MIME[fmt], "답변 - " + ctx.file_stem(title) + "." + fmt)

    return [Route(ctx.base + "/writing", settings, methods=["POST"]),
            Route(ctx.base + "/chats/{cid}/entries/{eid}/document", document, methods=["GET"])]
