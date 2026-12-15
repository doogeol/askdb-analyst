"""Web server: the trust screens of spec documents (design spec-trust §10). `ctx` is built by `web.create_app`.

`/spec/trust?project=ID&doc=SOURCE:PATH` is a page of its own (spectrust.js); it reads
`GET /api/projects/{id}/spec/trust?doc=…`, the report of `specquiz.report` shaped for the screen by
`shaped()`. The learner-mode switch is one yes/no per project (`GET`/`PUT …/spec/learner`).
The screens only show: nothing here lets a person correct a verdict.

Shape of the report (what `shaped` hands the page; every key may be missing in what `specquiz` returns):
  {"doc": {"source", "path"}, "ran": bool, "headline": str, "grades": {"A": n, "B": n, "C": n, "-": n},
   "sections": [{"id", "title", "page", "cells": {kind: {"grade", "items": [item]}}}],
   "unresolved": [{"key", "question", "readings": [{"route", "answer", "quote", "page"}]}],
   "conflicts": [{"key", "a", "b", "page"}],
   "verifier": {"planted", "caught", "false_alarm", "by_kind": {kind: {"planted", "caught"}}},
   "roles": {"answer", "judge", "independence"}, "previous": {...}, "estimate": str}
  item = {"question", "gold", "routes": [str], "answer", "diff", "page"}
"""
from __future__ import annotations

import json
import os
import tempfile

from starlette.responses import HTMLResponse
from starlette.routing import Route

try:  # piece 1 may not be merged yet: the screen then says that no test has run
    from . import specquiz
except ImportError:  # pragma: no cover
    specquiz = None

PAGE = ('<!doctype html><html lang="ko"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,">'
        '<title>신뢰 보고서 · askdb</title><link rel="stylesheet" href="/static/app.css">'
        '<link rel="stylesheet" href="/static/spectrust.css"><body class="trust-page">'
        '<a class="skip" href="#trust-main">본문으로</a><main id="trust-main" class="trust-main"></main>'
        '<script type="module" src="/static/spectrust.js"></script></body></html>')
LEARNER_FILE = "spec_learner.json"


def learner_path(project):
    return project.local / LEARNER_FILE


def learner_on(project) -> bool:
    try:
        return json.loads(learner_path(project).read_text(encoding="utf-8")).get("on") is True
    except (OSError, ValueError, AttributeError):
        return False


def set_learner(project, on: bool) -> None:
    path = learner_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            json.dump({"on": bool(on)}, file)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def headline(raw: dict) -> str:
    """The one line of §5.5, from counts only; "사람 확인 없음" is always in it."""
    grades, verifier, roles = _dict(raw.get("grades")), _dict(raw.get("verifier")), _dict(raw.get("roles"))
    parts = ["자동 시험"]
    total = sum(n for n in grades.values() if isinstance(n, int))
    if total:
        parts.append(f"절 {total}개 중 " + " · ".join(f"{k} {grades[k]}" for k in ("A", "B", "C") if grades.get(k))
                     + (f" · 재지 못함 {grades['-']}" if grades.get("-") else ""))
    if isinstance(raw.get("unresolved_count"), int):
        parts.append(f"미해결 {raw['unresolved_count']}건")
    elif raw.get("unresolved"):
        parts.append(f"미해결 {len(_list(raw['unresolved']))}건")
    if isinstance(verifier.get("planted"), int):
        parts.append(f"심은 오류 {verifier['planted']}개 중 {verifier.get('caught', 0)}개 잡음")
    if roles.get("judge"):
        parts.append(f"판정 모델 {roles['judge']}")
    parts.append("사람 확인 없음")
    return " · ".join(parts)


def shaped(raw, source: str, path: str) -> dict:
    raw = _dict(raw)
    out = {"doc": {"source": source, "path": path}, "ran": bool(raw), "grades": _dict(raw.get("grades")),
           "sections": _list(raw.get("sections")), "unresolved": _list(raw.get("unresolved")),
           "conflicts": _list(raw.get("conflicts")), "verifier": _dict(raw.get("verifier")),
           "roles": _dict(raw.get("roles")), "previous": _dict(raw.get("previous")),
           "estimate": raw.get("estimate") if isinstance(raw.get("estimate"), str) else ""}
    out["headline"] = raw["headline"] if isinstance(raw.get("headline"), str) and "사람 확인 없음" in raw["headline"] \
        else headline(raw) if raw else ""
    return out


def routes(ctx) -> list:
    def doc_of(request) -> tuple[str, str]:
        doc = request.query_params.get("doc", "")
        source, colon, path = doc.partition(":")
        if not (colon and source and path) or len(doc) > 600:
            raise ctx.ApiError(400, "doc: 자료이름:경로 꼴이어야 합니다.")
        return source, path

    async def page(request):
        return HTMLResponse(PAGE)

    @ctx.api
    async def report(request):
        _, project, _ = ctx.open_project(request)
        source, path = doc_of(request)
        raw = None
        if specquiz is not None and hasattr(specquiz, "report"):
            try:
                raw = await ctx.blocking(specquiz.report, project, {"source": source, "path": path})
            except (Exception, SystemExit):  # the screen then says that no test has run
                raw = None
        return shaped(raw, source, path)

    @ctx.api
    async def get_learner(request):
        _, project, _ = ctx.open_project(request)
        return {"on": await ctx.blocking(learner_on, project)}

    @ctx.api
    async def put_learner(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        on = ctx.boolean(data, "on", False)
        await ctx.blocking(set_learner, project, on)
        return {"on": on}

    return [Route("/spec/trust", page, methods=["GET"]),
            Route(ctx.base + "/spec/trust", report, methods=["GET"]),
            Route(ctx.base + "/spec/learner", get_learner, methods=["GET"]),
            Route(ctx.base + "/spec/learner", put_learner, methods=["PUT"])]
