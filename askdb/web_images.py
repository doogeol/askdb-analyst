"""Web server: 그림 읽기 (design spec images piece 4) and the pictures an answer cites. `ctx` is built by
`web.create_app`; every route passes the server's own cross-site and token guard (`web.Guard`).

- `GET/PUT {base}/images/reading`: what can be read, where it would go, the agreement, the estimate, the job.
- `POST {base}/images/reading/start|pause`: the background job (imgjob), shown in the 작업 panel.
- `POST {base}/images/{sha}/again|hold`: 다시 읽기 and 읽지 않기 of one picture.
- `GET {base}/images/{sha}?source=` and `/file?source=`: what was read of a picture and the picture itself,
  only from the project's own store, only a picture one of whose uses is in that source (and in `only`, the
  narrowed scope of a question); never SVG; nosniff, sandboxed, size-limited.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import os

from starlette.responses import Response
from starlette.routing import Route

from . import backends, connections, direct, imgcheck, imgjob, imgread, live, osdep, scoped
from .config import Project
from .db import run_query

TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp"}
MAX_SERVE = 20_000_000


def lit(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def endpoint_of(settings: dict, choice) -> str:
    """What identifies where the pictures go, for the agreement: the connection, its model, the destination
    sentence, and the direct connection's whole address (scheme, host, port, path), the API's base URL or the
    CLI program's path. Any change asks for a new agreement."""
    parts = [choice.backend or "", choice.model or "",
             (backends.destination_of(settings, choice.backend) or "") if choice.backend else ""]
    if choice.backend == direct.NAME:
        parts.append(settings["direct"]["base_url"] or "")
    elif choice.backend == "claude_api":
        parts.append(os.environ.get("ANTHROPIC_BASE_URL", ""))
    if choice.backend in backends.BACKENDS and backends.BACKENDS[choice.backend] is not None:
        try:
            parts.append(backends.detect(backends.BACKENDS[choice.backend])["path"] or "")
        except Exception:
            parts.append("?")
    return json.dumps(parts, ensure_ascii=False)


def endpoint_now() -> str:
    settings, choice, _ = connections.current_for("image")  # 용도별 연결 › 그림 읽기
    return endpoint_of(settings, choice)


def picture_call(project: Project, choice):
    """The call that sends one picture: the model is given no data. Its tool server opens an empty warehouse
    (never the project's), and no site may be read live, so text in a picture cannot steer a query."""
    async def call(prompt: str, sent) -> str:
        empty = await asyncio.to_thread(scoped.no_data, project)
        file_token, live_token = scoped.FILE.set(empty), live.ALLOWED.set([])
        try:
            return await backends.complete(choice, prompt, project.root, loose=True, pictures=[sent])
        finally:
            scoped.FILE.reset(file_token)
            live.ALLOWED.reset(live_token)
    return call


async def support() -> dict:
    """{"ok", "reason", "connection", "model", "destination", "choice"}: may pictures go to the chosen connection."""
    settings, choice, status = await asyncio.to_thread(connections.current_for, "image")  # 용도별 연결 › 그림 읽기
    cat = await backends.catalog() if choice.backend == "opencode" else None
    found = backends.image_support(settings, choice, cat)
    label, _ = backends.labels(choice, settings)
    model = found.get("model") or choice.model
    connection = f"{label} · {model}" if model else label
    ok = bool(found["ok"]) and bool(status.get("ready", True))
    reason = found.get("reason") or (None if ok else status.get("reason"))
    return {"ok": ok, "reason": reason, "connection": connection if choice.backend else None, "model": model,
            "endpoint": endpoint_of(settings, choice) if choice.backend else None,
            "destination": backends.destination_of(settings, choice.backend) if choice.backend else None,
            "choice": backends.Choice(choice.backend, model, choice.source, choice.variant)}


def routes(ctx) -> list:
    base = ctx.base + "/images"

    def sources_of(project: Project) -> set[str]:
        return {s["name"] for s in project.load().get("sources", []) if isinstance(s, dict) and "name" in s}

    async def status(project: Project) -> dict:
        can = await support()
        data = imgjob.consent(project)
        planned = await ctx.blocking(imgjob.plan, project, data)
        every = await ctx.blocking(imgjob.plan, project, data, True) if not data["all"] else planned
        current = can["connection"]
        return {"support": {k: v for k, v in can.items() if k not in ("choice", "endpoint")},
                "consent": {k: v for k, v in data.items() if k != "endpoint"},
                "consent_current": bool(data["connection"]) and data["connection"] == current
                and data["endpoint"] == can.get("endpoint"),
                "text": imgjob.CONSENT_TEXT.format(connection=current or "(연결 없음)", destination=can["destination"] or ""),
                "counts": planned["counts"], "estimate": imgread.estimate(planned["counts"]["pending"]),
                "estimate_all": imgread.estimate(every["counts"]["pending"]), "job": imgjob.state(project),
                "limits": {"per_doc": data["per_doc"], "per_doc_most": imgjob.PER_DOC_MOST, "per_run": imgjob.PER_RUN}}

    def synced_later(name: str, project: Project, hub) -> None:
        """Pictures were read: sync (without pulling) so that they are searched; not now if anything runs."""
        if (hub.sync.get("running") or hub.edit.locked() or hub.eval.get("running") or hub.wiki.get("running")
                or hub.busy or not project.load()["sources"]):
            return
        hub.sync = ctx.new_sync_state(running=True, started_at=dt.datetime.now().isoformat(timespec="seconds"))
        hub.sync_task = asyncio.create_task(ctx.run_sync(project, hub, False))

    async def begin(name: str, project: Project, hub) -> dict:
        can = await support()
        if not can["ok"]:
            raise ctx.ApiError(409, can["reason"] or "그림을 읽는 모델이 연결되어 있지 않습니다.", "no_reader")
        data = imgjob.consent(project)
        if not (data["all"] or data["sources"] or data["docs"]):
            raise ctx.ApiError(409, "그림 읽기에 동의한 문서가 없습니다.", "no_consent")
        if data["connection"] != can["connection"] or data["endpoint"] != can.get("endpoint"):
            raise ctx.ApiError(409, "동의한 뒤 AI 연결이 바뀌었습니다. 새 연결로 보내는 데 다시 동의하세요.", "stale_consent")
        call = picture_call(project, can["choice"])
        return imgjob.start(project, call, can["connection"], call if data["second"] else None,
                            lambda: synced_later(name, project, hub), endpoint_now)

    @ctx.api
    async def show(request):
        _, project, _ = ctx.open_project(request)
        return await status(project)

    @ctx.api
    async def put(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        on = data.get("on", True)
        if not isinstance(on, bool):
            raise ctx.ApiError(400, "on 은 true/false 여야 합니다.")
        can = await support()
        turning_on = on and any(k in data for k in ("all", "source", "doc")) and (data.get("all") is not False)
        if turning_on:
            if not can["ok"]:
                raise ctx.ApiError(409, can["reason"] or "그림을 읽는 모델이 연결되어 있지 않습니다.", "no_reader")
            if data.get("agree") is not True or data.get("connection") != can["connection"]:
                raise ctx.ApiError(400, "보낼 곳을 확인하고 동의해야 켤 수 있습니다.", "consent")
        source, doc = data.get("source"), data.get("doc")
        if source is not None and source not in sources_of(project):
            raise ctx.ApiError(400, "없는 자료입니다.")
        if doc is not None and not (isinstance(doc, list) and len(doc) == 2 and all(isinstance(x, str) for x in doc)
                                    and doc[0] in sources_of(project)):
            raise ctx.ApiError(400, "문서를 잘못 골랐습니다.")
        if "all" in data and not isinstance(data["all"], bool):
            raise ctx.ApiError(400, "all 은 true/false 여야 합니다.")
        # The agreement is stamped with the connection only when something is turned on with 동의 checked.
        await ctx.blocking(imgjob.agree, project, can["connection"] or "", all_docs=data.get("all"), source=source,
                           doc=doc, on=on if (source is not None or doc is not None) else bool(data.get("all", on)),
                           per_doc=data.get("per_doc"), second=data.get("second"),
                           stamp=bool(turning_on and data.get("agree") is True), endpoint=can.get("endpoint"))
        if "all" in data and data["all"] is False:
            await ctx.blocking(imgjob.pause, project)
        return await status(project)

    @ctx.api
    async def start(request):
        name, project, hub = ctx.open_project(request)
        await begin(name, project, hub)
        return await status(project)

    @ctx.api
    async def pause(request):
        _, project, _ = ctx.open_project(request)
        imgjob.pause(project)
        return await status(project)

    def sha_of(request) -> str:
        sha = request.path_params["sha"]
        if not imgread.SHA.fullmatch(sha):
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        return sha

    @ctx.api
    async def again(request):
        _, project, _ = ctx.open_project(request)
        await ctx.blocking(imgjob.again, project, sha_of(request))
        return {"ok": True}

    @ctx.api
    async def hold(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        await ctx.blocking(imgjob.hold, project, sha_of(request), data.get("on", True) is True)
        return {"ok": True}

    def picture_row(project: Project, sha: str, request) -> dict:
        """The picture's row, if one of its uses is in the asked source (and in the narrowed scope)."""
        source = request.query_params.get("source") or ""
        only = [s for s in (request.query_params.get("only") or "").split(",") if s]
        if source not in sources_of(project) or (only and source not in only):
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        try:
            rows = run_query(project.warehouse, (
                "SELECT i.format, i.file, i.class, i.description, i.status, i.ocr_text, i.model, i.read_at, i.checks, "
                "i.width, i.height FROM docs.images i "
                f"WHERE i.image_sha = {lit(sha)} AND EXISTS (SELECT 1 FROM docs.image_uses u "
                f"WHERE u.image_sha = i.image_sha AND u.source = {lit(source)})"), max_rows=1)["rows"]
            uses = run_query(project.warehouse, (
                "SELECT source, path, page, label, caption FROM docs.image_uses "
                f"WHERE image_sha = {lit(sha)} AND source = {lit(source)} ORDER BY path, use_id"), max_rows=20)["rows"]
        except Exception:
            rows, uses = [], []
        if not rows:
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        keys = ("format", "file", "class", "description", "status", "ocr_text", "model", "read_at", "checks", "width", "height")
        return {**dict(zip(keys, rows[0])), "uses": [dict(zip(("source", "path", "page", "label", "caption"), u)) for u in uses]}

    @ctx.api
    async def info(request):
        _, project, _ = ctx.open_project(request)
        sha = sha_of(request)
        row = await ctx.blocking(picture_row, project, sha, request)
        cache = await ctx.blocking(imgjob._cache, project, sha)
        l2 = cache.get("l2") if isinstance(cache.get("l2"), dict) else {}
        try:
            checks = json.loads(row["checks"]) if row["checks"] else {}
        except ValueError:
            checks = {}
        return {"sha": sha, "class": row["class"], "class_word": imgcheck.CLASS_WORDS.get(row["class"] or "", ""),
                "status": row["status"], "grade": imgread.label(row["status"] if row["status"] in imgjob_statuses else None),
                "description": row["description"], "words": (row["ocr_text"] or "")[:3000], "model": row["model"],
                "read_at": str(row["read_at"]) if row["read_at"] else None, "checks": checks,
                "facts": [{k: f.get(k) for k in ("kind", "name", "a", "b", "label", "min", "typ", "max", "unit", "seen", "agree")}
                          for f in (l2.get("facts") or [])[:200] if isinstance(f, dict)],
                "uses": row["uses"], "width": row["width"], "height": row["height"],
                "shown": row["format"] in TYPES, "held": bool(cache.get("hold"))}

    imgjob_statuses = ("read", "agreed", "conflict", "failed")

    def picture_bytes(project: Project, sha: str, request) -> tuple[bytes, str]:
        row = picture_row(project, sha, request)
        if row["format"] not in TYPES or not isinstance(row["file"], str) or row["file"] != f"{sha}.{row['format']}":
            raise ctx.ApiError(415, "이 형식의 그림은 화면에 보여 줄 수 없습니다.", "unsupported")
        folder = imgjob.folder(project)
        path = folder / row["file"]
        if any(os.path.lexists(p) and osdep.is_link(p) for p in (folder, path)):
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        try:
            if path.stat().st_size > MAX_SERVE:
                raise ctx.ApiError(413, "그림이 너무 큽니다.", "too_large")
            data = path.read_bytes()
        except OSError:
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found") from None
        if hashlib.sha256(data).hexdigest() != sha:
            raise ctx.ApiError(404, "그림을 찾을 수 없습니다.", "not_found")
        return data, TYPES[row["format"]]

    @ctx.api
    async def file(request):
        _, project, _ = ctx.open_project(request)
        data, media_type = await ctx.blocking(picture_bytes, project, sha_of(request), request)
        return Response(data, media_type=media_type, headers={
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, max-age=3600", "Content-Disposition": "inline"})

    async def resume() -> None:
        """The jobs that were running when the app closed go on (if their agreement still holds)."""
        await asyncio.sleep(5)
        for name in ctx.project_names():
            with contextlib.suppress(Exception):
                _, project, hub = ctx.open_named(name)
                if imgjob.consent(project)["running"] and not imgjob.running(project):
                    await begin(name, project, hub)

    async def started() -> None:
        asyncio.create_task(resume())

    ctx.startup_hooks.append(started)

    return [Route(base + "/reading", show, methods=["GET"]), Route(base + "/reading", put, methods=["PUT"]),
            Route(base + "/reading/start", start, methods=["POST"]), Route(base + "/reading/pause", pause, methods=["POST"]),
            Route(base + "/{sha}/again", again, methods=["POST"]), Route(base + "/{sha}/hold", hold, methods=["POST"]),
            Route(base + "/{sha}/file", file, methods=["GET"]), Route(base + "/{sha}", info, methods=["GET"])]
