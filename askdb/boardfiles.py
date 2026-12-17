"""The dashboard as files (design-ask-dashboard §B6, §B7): a workbook, a presentation, a page.

Each takes `cards` as `dashboard.view` gives them, computed or failed. A card that is not `ok` puts
its message in the file and no number. The files hold no SQL, no path and no address. The page (HTML, PDF)
shows every card as the dashboard does (`faithful`): drawings drawn, apps running isolated, never code first.
"""
from __future__ import annotations

import contextlib
import base64
import datetime as dt
import html
import re

from . import appshot, dash_apps, dashboard, diagram_svg, faithful, md, slides, wiki_share, xlsx

PPTX_ROWS = slides.MAX_TABLE_ROWS  # one slide a table; the workbook holds every row
NOT_DONE = "계산하지 못했습니다."


def time_text(iso) -> str:
    return str(iso or "").replace("T", " ")[:16]


def data_time(cards: list[dict]) -> str | None:
    """The time every number of the file is at least as new as; None when one of them is not known."""
    times = [card.get("synced_at") for card in cards if card.get("state") == "ok"]
    return min(times) if times and all(times) else None


def heading(cards: list[dict]) -> str:
    at = data_time(cards)
    return f"자료 기준 {time_text(at)}" if at else "자료 기준 시각을 알 수 없습니다"


KINDS = {"text": "글", "link": "링크", "image": "그림", "wiki": "위키 문서", "diagram": "다이어그램", "svg": "SVG 그림",
         "pictures": "관련 그림"}
APP_NOTE = "웹 앱 · 내보낸 HTML에서는 격리된 칸에서 실행되고, PDF·PowerPoint·엑셀에는 화면 그림이나 이름만 들어갑니다"


def is_query(card: dict) -> bool:
    return card.get("type", "query") == "query"


def name_of(card: dict) -> str:
    return str(card.get("title") or KINDS.get(card.get("type"), "카드"))


def _message(card: dict) -> str:
    return card.get("message") or NOT_DONE


def _other(card: dict) -> str:
    """What a card that is not a query says in a workbook or a deck: its words, never its code."""
    kind = card.get("type")
    if kind == "app":
        return APP_NOTE
    if kind == "text":
        return " ".join(str(card.get("text") or "").split())[:300]
    if kind == "pictures":
        return " / ".join(_item_words(i) for i in card.get("items") or []) or KINDS[kind]
    return KINDS.get(kind, "이 버전에서 볼 수 없는 카드입니다.")


def _item_words(item: dict) -> str:
    """One item of a gallery as words: what it is, its caption and its document and place (never a path)."""
    kind = "표" if item.get("kind") == "table" else "그림"
    return " · ".join(p for p in (kind, str(item.get("caption") or ""), str(item.get("words") or "")) if p)


def to_xlsx(cards: list[dict], title: str, notes: list[str] = ()) -> bytes:
    book = xlsx._Book()
    summary = book.sheet("요약")
    rows = []
    for number, card in enumerate(cards, 1):
        ok = card.get("state") == "ok"
        if not is_query(card):
            rows.append([number, name_of(card), None, None, _other(card)])
            continue
        rows.append([number, card["title"], time_text(card.get("synced_at")) if ok else None,
                     time_text(card.get("ran_at")), "정상" if ok else _message(card)])
    at = book.table(summary, ["번호", "카드", "자료 기준", "계산", "상태"], rows, counted=False)
    for offset, line in enumerate([title, heading(cards), *notes]):
        summary.write_string(at + offset, 0, xlsx.clean(line), book.note)
    summary.set_column(1, 1, 40)
    for number, card in enumerate(cards, 1):
        if card.get("state") == "ok":
            result = card["result"]
            book.table(book.sheet(f"{number}. {card['title']}"), result.get("columns"), result.get("rows"),
                       bool(result.get("truncated")))
    return book.close()


def _blocks(card: dict) -> list[dict]:
    kind = card.get("type")
    if kind in ("diagram", "svg") and str(card.get("source") or "").strip():   # drawn on the slide, never as code
        lang = "svg" if kind == "svg" else card.get("lang") if card.get("lang") in diagram_svg.LANGS else "diagram"
        return slides._convert({"type": "code", "lang": lang, "text": str(card["source"])}, 400, False)
    if not is_query(card):
        return [{"type": "note", "text": _other(card)}]
    if card.get("state") != "ok":
        return [{"type": "note", "text": _message(card)}]
    at = card.get("synced_at")
    note = {"type": "note", "text": f"자료 기준 {time_text(at) or '알 수 없음'} · 계산 {time_text(card.get('ran_at'))}"}
    result = card["result"]
    if card["view"] == "chart" and card.get("chart"):
        return [{"type": "chart", "spec": card["chart"]}, note]
    if not result["rows"]:
        return [{"type": "note", "text": "조회 결과가 없습니다."}, note]
    cut = result.get("truncated") or len(result["rows"]) > PPTX_ROWS
    return [{"type": "table", "columns": result["columns"], "rows": result["rows"][:PPTX_ROWS],
             "note": f"앞 {min(len(result['rows']), PPTX_ROWS)}행만 표시" if cut else ""}, note]


def to_pptx(cards: list[dict], title: str, project_id: str, notes: list[str] = ()) -> bytes:
    deck = [{"title": title, "kind": "title", "subtitle": " · ".join([heading(cards), *notes]), "blocks": []}]
    for card in cards:
        deck += slides._fit(name_of(card), _blocks(card))
    return slides.to_pptx({"title": title, "slides": slides._capped(deck)}, project_id)


# --- the page (HTML, and the same page printed to PDF) -------------------------------------------------------------
# Every card shows what the dashboard shows, drawn by `faithful`: a chart as an inline SVG, a table, a number tile,
# a diagram, an SVG drawing, a picture, a wiki page or a text card as its Markdown drawn, and a web app card as the working
# app in the chat's sandbox if this PC agreed to run that version, else as its code (with the code behind 코드 보기). The rows a card linked to an app never go into a file: an app
# of an exported page runs without data. In a PDF an app is a picture of its first screen (`appshot`).

NO_BROWSER = ("이 PC에서 Microsoft Edge·Google Chrome을 찾지 못해 PDF를 만들 수 없습니다. "
              "브라우저의 인쇄 창에서 PDF로 저장하세요.")
APP_BANNER = ('<div class="callout warn"><p class="head">이 파일에는 AI가 만든 앱이 들어 있습니다</p>'
              "<p>앱은 이 페이지 안의 격리된 칸에서 실행됩니다. 네트워크·저장소·새 창·페이지 이동은 막혀 있고, "
              "대시보드의 표는 앱에 넣지 않았습니다. 각 앱 아래 코드 보기로 코드를 볼 수 있습니다.</p></div>")
UNTITLED = ("text", "image", "wiki")  # as the dashboard draws them: no heading of their own
PICTURE_SRC = re.compile(r"data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/]*={0,2})")
PAGE_STYLE = """
body{max-width:60rem}
section{margin:0 0 2rem}
section>h2{margin-top:0}
.dg{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));grid-auto-rows:minmax(40px,auto);gap:16px;margin:0 0 2rem}
.dg>section{margin:0;min-width:0;overflow:visible}
@media (max-width:699px){.dg{display:block}.dg>section{margin:0 0 2rem;overflow:visible}}
@media print{.dg{display:block}.dg>section{margin:0 0 2rem;overflow:visible;break-inside:avoid}}
"""
GRID_CLASS = re.compile(r"dg-(?:[0-9]|1[0-9]|2[0-3])")


class _Allowed(wiki_share._Allowed):
    """The share checker, the cards' own <section> (no attribute, or its grid class `dg-N`) and the grid's
    `<div class="dg">` (nothing else new)."""

    def start(self, tag, attrs):
        if tag == "section" and (not attrs or len(attrs) == 1 and attrs[0][0] == "class"
                                 and GRID_CLASS.fullmatch(attrs[0][1] or "")):
            return
        if tag == "div" and attrs == [("class", "dg")]:
            return
        super().start(tag, attrs)

    def end(self, tag):
        if tag != "section":
            super().end(tag)


def check(body: str) -> None:
    """Fails closed (`wiki_share.ShareError`): a tag or attribute outside the share lists means no file."""
    parser = _Allowed()
    parser.feed(body)
    parser.close()


class _Draw(wiki_share._Draw):
    """The note drawer; a card that is not a wiki page has no pictures of the wiki."""

    def picture(self, src: str, alt: str) -> str:
        if self.project is None or not self.rel:
            return f'<span class="gone">[그림: {wiki_share._escape(self.masked(alt))}]</span>'
        return super().picture(src, alt)


def _markdown(project, view, text: str, rel: str = "", retired: set | None = None, code: bool = False) -> str:
    """Markdown as the card shows it; `code`: a pinned code block, shown as its code (no app is run)."""
    draw = _Draw(project, rel, retired or set(), None, None if code else view)
    return draw.blocks(md.blocks(str(text or "")))


def _picture(view, card: dict) -> str:
    found = PICTURE_SRC.fullmatch(str(card.get("src") or ""))
    if not found:
        return '<p class="meta">그림을 찾을 수 없습니다.</p>'
    try:
        data = base64.b64decode(found[2], validate=True)
    except ValueError:
        return '<p class="meta">그림을 읽을 수 없습니다.</p>'
    return view.picture(data, found[1], str(card.get("alt") or ""))


def _gallery(view, card: dict) -> str:
    """Related pictures: the thumbnails that came with the card, else each one's words."""
    out = []
    for item in card.get("items") or []:
        words = _item_words(item)
        if item.get("sensitive"):
            words += " · 민감 자료 · 그림을 넣지 않았습니다"
        if item.get("src") and not item.get("sensitive"):
            out.append(_picture(view, {"src": item["src"], "alt": item.get("caption")}))
        out.append(f'<p class="meta">{html.escape(view.mask(words))}</p>')
    return "".join(out) or '<p class="meta">그림이 없습니다.</p>'


@contextlib.contextmanager
def _as_code(view):
    """Apps drawn inside are neither run nor pictured: their code, as with apps left out."""
    before = view.apps, view.shots
    view.apps, view.shots = False, None
    try:
        yield
    finally:
        view.apps, view.shots = before


def _may_run(project, card: dict) -> bool:
    """An app card runs in a file only when this PC agreed to run its current version."""
    return project is not None and dash_apps.consent_of(project, card)["run"]


def _other_html(project, view, card: dict, retired: set) -> str:
    """A card of a dashboard tree that is not a query, as the dashboard shows it."""
    kind = card.get("type")
    if kind == "text":
        origin = card.get("from") if isinstance(card.get("from"), dict) else {}
        code = str(origin.get("object") or "").startswith("code:")
        with _as_code(view):  # the dashboard runs no app of a text card or a wiki page: neither does its file
            return _markdown(project, view, card.get("text"), code=code)
    if kind == "image":
        return _picture(view, card)
    if kind == "pictures":
        return _gallery(view, card)
    if kind == "wiki":
        with _as_code(view):
            return _markdown(project, view, card.get("body"), str(card.get("rel") or ""), retired)
    if kind == "diagram":
        lang = card.get("lang") if card.get("lang") in diagram_svg.LANGS else "diagram"
        return view.diagram(lang, str(card.get("source") or ""))
    if kind == "svg":
        return view.svg(str(card.get("source") or ""))
    if kind == "app":
        about = str(card.get("description") or "")
        with contextlib.nullcontext() if _may_run(project, card) else _as_code(view):
            drawn = view.app(str(card.get("source") or ""), name_of(card))
        return (f"<p>{html.escape(about)}</p>" if about.strip() else "") + drawn
    if kind == "link":
        return ""
    return f'<p class="meta">{html.escape(_other(card))}</p>'


def _query_html(view, card: dict) -> str:
    if card.get("state") != "ok":
        return f"<p><strong>{html.escape(_message(card))}</strong></p>"
    out = [f'<p class="meta">자료 기준 {html.escape(time_text(card.get("synced_at")) or "알 수 없음")}'
           f" · 계산 {html.escape(time_text(card.get('ran_at')))}</p>"]
    result = card.get("result") or {}
    if card.get("view") == "number" and isinstance(card.get("number"), dict):
        out.append(view.kpi(card["number"].get("label"), card["number"].get("value")))
        return "".join(out)
    if card.get("view") == "chart" and isinstance(card.get("chart"), dict):
        spec = dict(card["chart"])
        if str(spec.get("title") or "") == name_of(card):
            spec["title"] = ""  # said once, as the card's heading
        drawn = view.chart(spec)
        if drawn:
            out.append(drawn)
            return "".join(out)
    if not result.get("rows"):
        out.append('<p class="meta">조회 결과가 없습니다.</p>')
    else:
        out.append(view.table(result.get("columns"), result.get("rows"), truncated=bool(result.get("truncated"))))
    return "".join(out)


def page(cards: list[dict], title: str, notes: list[str] = (), project=None, apps: bool = True,
         shots: dict | None = None, today: str | None = None, layout: dict | None = None) -> tuple[str, faithful.View]:
    """(the page, its view). `apps`: web apps run in their frames; `shots`: page -> PNG, for a PDF (no script).
    `layout`: card id -> [x, y, w, h] of the dashboard's grid; without it the cards stack."""
    view = faithful.View(apps=apps, shots=shots)
    retired: set = set()
    if project is not None and any(card.get("type") == "wiki" for card in cards):
        try:
            retired = wiki_share._retired(project)
        except wiki_share.ShareError:
            retired = set()
    body, rules = [], []
    for number, card in enumerate(cards):
        inner = _query_html(view, card) if is_query(card) else _other_html(project, view, card, retired)
        head = "" if card.get("type") in UNTITLED else f"<h2>{html.escape(name_of(card))}</h2>"
        rect = layout.get(card.get("id")) if layout is not None else None
        if rect is None:
            body.append(f"<section>{head}{inner}</section>")
            continue
        x, y, w, h = (int(n) for n in rect)
        rules.append(f".dg-{number}{{grid-column:{x + 1}/span {w};grid-row:{y + 1}/span {h}}}")
        body.append(f'<section class="dg-{number}">{head}{inner}</section>')
    if layout is not None:
        body = ['<div class="dg">', *body, "</div>"]
    day = today or dt.date.today().isoformat()
    wide = "body{max-width:80rem}\n" + "\n".join(rules) + "\n" if layout is not None else ""
    lines = "".join(f"<p><strong>{html.escape(line)}</strong></p>" for line in notes)
    banner = APP_BANNER if view.counts["apps_running"] else ""
    inner = (f"<h1>{html.escape(title)}</h1><p class=\"meta\">{html.escape(heading(cards))}</p>{lines}{banner}"
             f"{''.join(body)}<p class=\"foot\">askdb에서 내보낸 대시보드 · {html.escape(day)}</p>")
    check(inner)
    text = ('<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
            f"{view.metas()}"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="referrer" content="no-referrer">\n<meta name="robots" content="noindex">\n'
            f"<title>{html.escape(title)}</title>\n"
            f"<style>{wiki_share.STYLE}{faithful.css(title, day)}{PAGE_STYLE}{wide}</style>\n</head>\n<body>\n"
            f"{inner}\n{view.script()}</body>\n</html>\n")
    return text, view


def to_html(cards: list[dict], title: str, notes: list[str] = (), project=None, apps: bool = True,
            layout: dict | None = None) -> str:
    """One page that asks for nothing from outside; its apps run isolated (`faithful.View.policies`)."""
    return page(cards, title, notes, project, apps, layout=layout)[0]


class _Asked(dict):
    """A `shots` that holds nothing and remembers which app pages were asked for."""

    def __init__(self):
        super().__init__()
        self.asked: list[str] = []

    def get(self, key, default=None):
        self.asked.append(key)
        return default


def to_pdf(cards: list[dict], title: str, notes: list[str] = (), project=None, layout: dict | None = None) -> bytes:
    """The same page printed by the browser of this PC, each app as a picture of its first screen.
    Raises `appshot.NoBrowser` (no Edge/Chrome) or `appshot.RenderError`."""
    asked = _Asked()
    page(cards, title, notes, project, shots=asked, layout=layout)
    wanted = list(dict.fromkeys(asked.asked))
    shots = appshot.shots(wanted) if wanted else {}
    text, _ = page(cards, title, notes, project, shots=shots or {}, layout=layout)
    return appshot.print_pdf(text.encode("utf-8", "replace"), title)


def computed(project, cards: list[dict]) -> list[dict]:
    """The given cards run now, whatever the cache holds: a report is of its own time."""
    out = []
    for card in cards:
        if dashboard.compute(project, card) is None:  # the data changed under it: once more
            dashboard.compute(project, card)
        out.append(dashboard.view(project, card))
    return out


def now_text() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H%M")


def safe_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text).strip()[:60] or "askdb"
