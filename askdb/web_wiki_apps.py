"""Web server: web apps and drawings of a wiki note, and the note as a PDF (design: the faithful share). `ctx` is
built by `web.create_app`; the rules are `wiki_apps`'.

`/wiki/apps/run` answers only a frame of askdb's own page (`Sec-Fetch-Dest: iframe`), only with a block of the
saved note and only for the exact version this PC agreed to; `web.py` puts `htmlapp.RUN_HEADERS` on it (`RUN`).
"""
from __future__ import annotations

from starlette.responses import Response
from starlette.routing import Route

from . import appshot, htmlapp, wiki, wiki_apps, wiki_share

ONLY_FRAMED = "실행 화면은 askdb 위키 안에서만 열립니다."
NO_BROWSER = ("이 PC에서 Microsoft Edge나 Google Chrome을 찾지 못해 PDF를 만들 수 없습니다. "
              "인쇄 창에서 'PDF로 저장'을 고르세요.")
MAX_SVG_BODY = 60_000


class _Asked(dict):
    """`faithful.View(shots=...)` that remembers which app pages it was asked for (the first of two builds)."""

    def __init__(self):
        super().__init__()
        self.asked: list[str] = []

    def get(self, key, default=None):
        if key not in self.asked:
            self.asked.append(key)
        return super().get(key, default)


def pdf_of(project, rel: str) -> tuple[bytes, str]:
    """(the PDF of the saved note `rel`, its file name): its apps as pictures of their first screen."""
    asked = _Asked()
    first = wiki_share.build(project, rel, shots=asked)
    shots = appshot.shots(asked.asked) if asked.asked else {}
    built = wiki_share.build(project, rel, shots=shots) if asked.asked else first
    title = built.report.get("title") or built.name.removesuffix(".html")
    return appshot.print_pdf(built.data, title), built.name.removesuffix(".html") + ".pdf"


def routes(ctx) -> list:
    def refused(function, *args):
        try:
            return function(*args)
        except wiki.WikiError as exc:
            raise ctx.ApiError(exc.status, str(exc), getattr(exc, "code", "failed")) from None

    def number(value) -> int | None:
        if value is None or value == "":
            return None
        if not (isinstance(value, int) or (isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 5)):
            raise ctx.ApiError(400, "n: 앱 번호여야 합니다.")
        return int(value)

    def page_of(value) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 400:
            raise ctx.ApiError(400, "page: 문서 경로여야 합니다.")
        return value

    @ctx.api
    async def state(request):
        _, project, _ = ctx.open_project(request)
        query = request.query_params
        return await ctx.blocking(refused, wiki_apps.state, project, page_of(query.get("page")), query.get("v"),
                                  number(query.get("n")))

    @ctx.api
    async def consent(request):
        _, project, _ = ctx.open_project(request)
        data = await ctx.body(request)
        return await ctx.blocking(refused, wiki_apps.agree, project, page_of(data.get("page")),
                                  ctx.string(data, "v", 20), number(data.get("n")))

    @ctx.api
    async def run(request):
        # A frame of askdb's own page asks for it; a tab of its own would hold the page unframed.
        if request.headers.get("sec-fetch-dest") != "iframe":
            raise ctx.ApiError(403, ONLY_FRAMED, "not_framed")
        _, project, _ = ctx.open_project(request)
        query = request.query_params
        n = number(query.get("n"))
        text = await ctx.blocking(refused, wiki_apps.may_run, project, page_of(query.get("page")), n, query.get("v"))
        return Response(htmlapp.run_page(text, None, query.get("fit")), media_type="text/html")

    @ctx.api
    async def svg(request):
        """A model's SVG rebuilt from the allow-list, for an <img> of the wiki screen (a data: address)."""
        data = await ctx.body(request)
        text = ctx.string(data, "text", MAX_SVG_BODY)
        drawn = await ctx.blocking(wiki_apps.clean_svg, text)
        return {"svg": drawn}

    @ctx.api
    async def pdf(request):
        _, project, _ = ctx.open_project(request)
        rel = page_of(request.query_params.get("path"))
        try:
            data, name = await ctx.blocking(refused, pdf_of, project, rel)
        except appshot.NoBrowser:
            raise ctx.ApiError(409, NO_BROWSER, "no_browser") from None
        except appshot.RenderError as exc:
            raise ctx.ApiError(502, f"PDF를 만들지 못했습니다. {exc}".strip(), "render_failed") from None
        return ctx.attachment(data, "application/pdf", name)

    base = ctx.base + "/wiki"
    return [Route(base + "/apps/state", state, methods=["GET"]),
            Route(base + "/apps/consent", consent, methods=["POST"]),
            Route(base + "/apps/run", run, methods=["GET"]),
            Route(base + "/svg", svg, methods=["POST"]),
            Route(base + "/export.pdf", pdf, methods=["GET"])]
