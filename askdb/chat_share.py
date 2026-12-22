"""One conversation as one HTML file that opens without askdb (the chat side of `wiki_share`).

Same rules as a note: every word is masked with `ingest.redact` and escaped here, and the finished
markup is read again against a short list of tags and attributes before it is given out (a tag
outside it means there is no file). Left out for good: the evidence and source lists, the model, the
backend, the duration, attached photos (only their number is said), the names of notes an answer
proposed, and other conversations. Everything else comes out as the chat shows it, drawn by `faithful`:
charts as SVG from the answer's chart spec, diagrams by `diagram_svg`, a model's SVG rebuilt from an
allow-list, a one-value result as its tile, the pictures sent with a question (`photos`), and a web app
as the working app in the chat's sandbox (`apps`; its rows only when `data` was ticked) or, for a PDF
(`shots`), as a picture of its first screen.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import math
from html.parser import HTMLParser

from . import chats  # noqa: I001 - first: chat_images and agent import each other
from . import chat_images, diagram_svg, faithful, htmlapp, keywords, layout_qa, md, relpics, visual_plan, wiki, wiki_share
from .config import Project
from .htmlapp import HIDDEN, RRN  # resident numbers, as wiki_chat and the chat apps hide them
from .ingest import redact, sensitive_column
from .wiki_share import ADDRESS, ShareError, _escape

MAX_FILE, LARGE_FILE = 50_000_000, 10_000_000  # MAX_FILE: a safety ceiling with TOO_BIG (0.9: was 20 MB)
MAX_ROWS = 1000
ROW_CHOICES = (0, 10, 50, 200, MAX_ROWS)
MAX_CELL, MAX_POINTS = 300, 60
MASK = wiki.MASK
TOO_BIG = "대화가 너무 길어 공유 파일을 만들 수 없습니다. 표 행 수를 줄이거나 SQL을 빼 보세요."

TAGS = wiki_share.TAGS | {"svg", "rect", "polyline", "line", "text", "title"}
CLASSES = wiki_share.CLASSES | {"turn", "who", "ask", "sql", "legend", "chart", "sw", "ax", "grid", "lbl",
                                *(f"s{n}" for n in range(1, 9)), *(f"b s{n}" for n in range(1, 9)),
                                *(f"ln s{n}" for n in range(1, 9)), *(f"sw s{n}" for n in range(1, 9))} | relpics.SHARE_CLASSES
SVG_ATTRIBUTES = {"svg": {"viewbox", "role", "aria-label", "xmlns"},
                  "rect": {"x", "y", "width", "height"}, "polyline": {"points"},
                  "line": {"x1", "y1", "x2", "y2"}, "text": {"x", "y", "text-anchor"}, "title": set()}
_NUMBERS = frozenset("0123456789.,- ")

STYLE = wiki_share.STYLE + """
.turn{border-top:1px solid var(--line);margin-top:1.8rem;padding-top:1rem}
.who{font-weight:600;color:var(--soft);font-size:.9rem;margin:0 0 .3em}
.ask{background:var(--sub);border-radius:8px;padding:.6rem .9rem;margin:0 0 1em}
.chart{margin:0 0 1em}.chart svg{width:100%;height:auto;max-width:640px}
.chart text{fill:var(--soft);font-size:11px}.ax{stroke:var(--line);stroke-width:1}.grid{stroke:var(--line);stroke-width:.5;stroke-dasharray:3 3}
.b,.sw{fill:currentColor}.ln{fill:none;stroke:currentColor;stroke-width:2}
.s1{color:#257de0;stroke:#257de0}.s2{color:#f47230;stroke:#f47230}.s3{color:#00b894;stroke:#00b894}.s4{color:#f2a600;stroke:#f2a600}
.s5{color:#ee7fac;stroke:#ee7fac}.s6{color:#008a17;stroke:#008a17}.s7{color:#6a4ce2;stroke:#6a4ce2}.s8{color:#ec4647;stroke:#ec4647}
.b.s1,.b.s2,.b.s3,.b.s4,.b.s5,.b.s6,.b.s7,.b.s8{stroke:none}
.legend{font-size:.85rem;color:var(--soft);margin:0 0 .4em}.legend .sw{display:inline-block;width:.7em;height:.7em;border-radius:2px;margin-right:.3em;background:currentColor}
""" + relpics.SHARE_STYLE


class _Allowed(wiki_share._Allowed):
    def start(self, tag, attrs):
        if tag not in TAGS and tag not in faithful.TAGS:
            raise ShareError(wiki_share.UNEXPECTED)
        if tag == "iframe" and dict(attrs).get("sandbox") != faithful.SANDBOX:
            raise ShareError(wiki_share.UNEXPECTED)
        for name, value in attrs:
            value = value or ""
            judged = faithful.attribute_ok(tag, name, value)
            if judged is None:
                judged = diagram_svg.attribute_ok(tag, name, value)   # a drawn diagram's own short list
            if judged is not None:
                if not judged:
                    raise ShareError(wiki_share.UNEXPECTED)
                continue
            if name == "class":
                ok = value in CLASSES
            elif tag in SVG_ATTRIBUTES:
                ok = name in SVG_ATTRIBUTES[tag] and (name != "xmlns" or value == "http://www.w3.org/2000/svg")
            elif tag == "img":  # a related picture's thumbnail, inline data only (relpics.render_static)
                ok = relpics.share_attribute_ok(name, value)
            elif name not in wiki_share.ATTRIBUTES.get(tag, ()):
                ok = False
            elif name == "href":
                ok = bool(ADDRESS.match(value))
            elif name == "src":
                ok = bool(wiki_share.PICTURE.fullmatch(value))
            elif name == "rel":
                ok = value == "noreferrer noopener"
            elif name == "alt":
                ok = True
            else:
                ok = name == "start" and value.isdigit()
            if not ok:
                raise ShareError(wiki_share.UNEXPECTED)

    def end(self, tag):
        if tag not in TAGS and tag not in faithful.TAGS:
            raise ShareError(wiki_share.UNEXPECTED)


def check(body: str) -> None:
    parser = _Allowed()
    parser.feed(body)
    parser.close()


def source_sha(entries: list[dict]) -> str:
    """What a link was made from: a changed conversation (another turn, an edited line) is stale."""
    return hashlib.sha256(json.dumps(entries, ensure_ascii=False, sort_keys=True).encode("utf-8", "replace")).hexdigest()


class _Tally:
    def __init__(self):
        self.masks = self.tables = self.rows = self.cut = self.charts = self.sql = self.hidden = 0
        self.photos = self.columns = self.diagrams = 0

    def text(self, value) -> str:
        new = redact(str(value or ""))[0]
        self.masks += new.count(MASK) - str(value or "").count(MASK) if new != str(value or "") else 0
        new, found = RRN.subn(HIDDEN, new)
        self.masks += found
        return new


def _cell(tally: _Tally, value, secret: bool) -> tuple[str, bool]:
    if value is None:
        return "", False
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if secret:
        return MASK, False
    if number and not (isinstance(value, float) and not math.isfinite(value)):
        return f"{value:,}" if isinstance(value, int) else f"{value:,.6g}", True
    text = " ".join(str(value).split()) if len(str(value)) < 2000 else str(value)[:2000]
    text = tally.text(text[:MAX_CELL] + ("…" if len(text) > MAX_CELL else ""))
    return text, bool(text) and set(text) <= _NUMBERS and any(c.isdigit() for c in text)


def _table(tally: _Tally, result: dict, limit: int) -> str:
    columns = [str(c) for c in (result.get("columns") or [])][:100]
    rows = [r for r in (result.get("rows") or []) if isinstance(r, (list, tuple))]
    secret = [sensitive_column(c) for c in columns]
    tally.columns += sum(secret)
    shown = rows[:limit]
    tally.tables += 1
    tally.rows += len(shown)
    tally.cut += len(rows) - len(shown)
    names = [tally.text(c) for c in columns]
    grid = [[_cell(tally, row[n] if n < len(row) else None, secret[n]) for n in range(len(columns))] for row in shown]
    found = layout_qa.table_scan(names, [[text for text, _ in cells] for cells in grid])
    wordy = {n: ' class="any"' for n in found["tokens"]}
    head = "".join(f"<th{wordy.get(n, '')}>{_escape(c)}</th>" for n, c in enumerate(names))
    body = []
    for cells_ in grid:
        cells = []
        for n, (text, number) in enumerate(cells_):
            text = layout_qa.bind_arrows(text)
            cells.append(f'<td class="r">{_escape(text)}</td>' if number else f"<td{wordy.get(n, '')}>{_escape(text)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    wide = " wide" if found["wide"] else ""
    out = (f'<div class="scroll{wide}"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody>'
           "</table></div>")
    more = len(rows) - len(shown)
    if more > 0 or result.get("truncated"):
        out += f'<p class="meta">… 외 {more}행{" 이상" if result.get("truncated") else ""}은 이 파일에 없습니다.</p>' \
            if more > 0 else '<p class="meta">조회 결과가 더 있었지만 일부만 가져온 것입니다.</p>'
    return out


def _photos(store, cid: str, entry: dict, draw, tally: _Tally, photos: bool) -> str:
    """The pictures sent with the question, embedded (`photos`), or the line that says they were left out."""
    names = [item.get("name") if isinstance(item, dict) else item for item in entry["images"]]
    if not photos:
        tally.photos += len(names)
        return f'<p class="meta">사진 {len(names)}장 첨부 — 이 파일에는 들어 있지 않습니다.</p>'
    out = []
    for name in names:
        try:
            data, kind = chat_images.read(store, cid, str(name or ""))
        except chats.ChatError:
            tally.photos += 1
            out.append('<p class="meta">사진 1장을 찾을 수 없어 넣지 못했습니다.</p>')
            continue
        out.append(draw.view.picture(data, kind, "질문과 함께 보낸 사진"))
    return "".join(out)


def _turn(draw, tally: _Tally, number: int, entry: dict, sql: bool, limit: int, store=None, cid: str = "",
          photos: bool = True, data: bool = False) -> str:
    view = draw.view
    parts = [f'<div class="turn"><p class="who">질문 {number}'
             + (f' · {_escape(str(entry["at"])[:16].replace("T", " "))}' if entry.get("at") else "") + "</p>"
             f'<div class="ask"><p>{_escape(tally.text(entry.get("question")))}</p></div>']
    if isinstance(entry.get("images"), list) and entry["images"]:
        parts.append(_photos(store, cid, entry, draw, tally, photos))
    result = entry.get("result")
    has_rows = isinstance(result, dict) and bool(result.get("columns"))
    # The rows an app may read, a masked read-only copy, only when the person ticked it for this file.
    draw.app_data = htmlapp.data_of(entry) if data and has_rows else None
    if entry.get("text"):
        said = str(entry["text"])  # whole (0.9: was cut at 100,000); MAX_FILE refuses a file too big, in words
        if entry.get("report_layout") or entry.get("writing_style"):
            from . import report_layout
            said = report_layout.entry_markdown(said, entry, "shared")
        masked = redact(said, keep_lines=True)[0]
        tally.masks += max(0, masked.count(MASK) - said.count(MASK))
        plain = keywords.strip(masked)
        if len(RRN.findall(plain)) > len(RRN.findall(masked)):  # a number split by keyword marks: words only
            masked = plain
        masked, found = RRN.subn(HIDDEN, masked)
        tally.masks += found
        parts.append(draw.blocks(md.blocks(masked)))
    if isinstance(entry.get("assumptions"), list) and entry["assumptions"]:
        parts.append("<p><strong>가정</strong></p><ul>"
                     + "".join(f"<li>{_escape(tally.text(a))}</li>" for a in entry["assumptions"][:30]) + "</ul>")
    for key, word in (("clarification", "확인 요청"), ("error", "오류")):
        if entry.get(key):
            parts.append(f'<div class="callout warn"><p class="head">{word}</p>'
                         f'<p>{_escape(tally.text(entry[key]))}</p></div>')
    if has_rows:
        single = len(result["columns"]) == 1 and len(result.get("rows") or []) == 1 and \
            isinstance(result["rows"][0], (list, tuple)) and len(result["rows"][0]) == 1
        if limit > 0:
            if isinstance(entry.get("chart"), dict):
                drawn = view.chart(entry["chart"])
                tally.charts += bool(drawn)
                parts.append(drawn)
            if single and not sensitive_column(str(result["columns"][0])):  # the chat's one-number tile
                tally.tables += 1
                parts.append(view.kpi(result["columns"][0], result["rows"][0][0]))
            else:
                parts.append(_table(tally, result, limit))
        else:
            tally.hidden += 1
    extra = visual_plan.export_markdown(entry, mask=tally.text)  # the figures the app drew for this answer
    if extra and limit > 0:
        parts.append(draw.blocks(md.blocks(extra)))
    if sql and entry.get("sql"):
        tally.sql += 1
        parts.append(f'<p class="who">SQL</p><pre><code>{html.escape(tally.text(str(entry["sql"]).strip()))}</code></pre>')
    parts.append(relpics.render_static(entry.get("related"), entry.get("_relpics_data")))  # 관련 그림 · 표
    return "".join(parts) + "</div>"


class _ChatDraw(wiki_share._Draw):
    """The note drawer with the chat's view: an app block of an answer gets that answer's rows when asked."""

    def __init__(self, project, view, prefs: dict | None = None):
        super().__init__(project, "", set(), prefs, view)
        self.app_data = None
        view_fence = view.fence
        view.fence = lambda lang, text, top=True, **kw: view_fence(lang, text, top, apps_data=self.app_data)


def build(project: Project, cid: str, sql: bool = True, rows: int = 50,
          today: dt.date | None = None, apps: bool = True, data: bool = False, photos: bool = True,
          shots: dict | None = None, turns: tuple[int, int] | None = None, keywords_mode: str = "auto") -> wiki_share.Built:
    """The file of the conversation `cid` (`chats.ChatError` 404 when it is not one of this project's).
    `apps`: web apps run in the file (else a box says they were left out); `data`: the rows of an answer go
    into its apps as a masked read-only copy; `photos`: the pictures sent with questions are embedded;
    `shots`: page -> PNG for a page that runs no script (a PDF), see `faithful.View`; `turns`: [first, last]
    1-based, for one answer or the start through one. `keywords_mode`: the keyword marks, as the screen draws them."""
    if type(rows) is not int or not 0 <= rows <= MAX_ROWS:
        raise ShareError(f"표 행 수는 0~{MAX_ROWS} 사이입니다.", 400, "bad_request")
    store = chats.ChatStore(project)
    node = next((n for n in store.tree()[1] if n["id"] == cid and n["type"] == "chat"), None)
    if node is None:
        raise chats.ChatError(404, "대화를 찾을 수 없습니다.", "not_found")
    entries = store.entries(cid)
    if not entries:
        raise ShareError("공유할 내용이 없는 대화입니다.", 409, "empty")
    from . import wiki_ai  # late: wiki_ai imports half the package
    marks = wiki_ai.peer_marks(project)
    if any(wiki_ai.tainted(entry, marks) is not None for entry in entries):  # design agent §8.2: own mark or a cited marked note
        raise ShareError("다른 PC에서 구독한 내용을 담은 대화라 공유 링크를 만들 수 없습니다.")
    numbered = list(enumerate(entries, 1))
    if turns is not None:
        numbered = [(n, e) for n, e in numbered if turns[0] <= n <= turns[1]]
        if not numbered:
            raise ShareError("그 답을 찾을 수 없습니다.", 404, "not_found")
    tally = _Tally()
    view = faithful.View(apps=bool(apps), shots=shots, mask=tally.text)
    if today:
        view.today = today  # a schedule's 오늘 line is the export's date
    draw = _ChatDraw(project, view, {"mode": keywords_mode})  # keyword marks as the screen draws them
    title = tally.text(keywords.strip(node["title"]))
    budget = relpics.Budget()  # thumbnails as data addresses, capped per picture, per answer and per file
    body = "".join(_turn(draw, tally, n, relpics.embedded(project, cid, entry, budget), sql, rows, store, cid, photos, data)
                   for n, entry in numbered)
    tally.masks += draw.counts["masks"]
    tally.diagrams = draw.counts["diagrams"] + view.counts["diagrams"]
    day = (today or dt.date.today()).isoformat()
    banner = ""
    if view.counts["apps_running"]:
        banner = ('<div class="callout warn"><p class="head">이 파일에는 AI가 만든 앱이 들어 있습니다</p>'
                  "<p>앱은 이 페이지 안의 격리된 칸에서 실행됩니다. 네트워크·저장소·새 창·페이지 이동은 막혀 있습니다. "
                  "각 앱 아래 코드 보기로 코드를 볼 수 있습니다.</p></div>")
    inner = (f"<h1>{_escape(title)}</h1>"
             f'<p class="meta">질문 {len(numbered)}개</p>{banner}{body}'
             f'<p class="foot">askdb에서 내보낸 대화 · {day}</p>')
    check(inner)
    data_bytes = ('<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
                  f"{view.metas()}"
                  '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
                  '<meta name="referrer" content="no-referrer">\n<meta name="robots" content="noindex">\n'
                  f"<title>{html.escape(title)}</title>\n<style>{STYLE}{faithful.css(title, day)}</style>\n</head>\n<body>\n"
                  f"{inner}\n{view.script()}</body>\n</html>\n").encode("utf-8", "replace")
    if len(data_bytes) > MAX_FILE:
        raise ShareError(TOO_BIG, 413, "too_large")
    counts = view.counts
    report = {"title": title, "turns": len(numbered), "tables": tally.tables, "rows": tally.rows, "cut": tally.cut,
              "tables_off": tally.hidden, "charts": tally.charts, "sql": tally.sql, "sql_on": bool(sql),
              "masks": tally.masks, "secret_columns": tally.columns, "photos": tally.photos,
              "photos_in": counts["pictures"], "diagrams": tally.diagrams,
              "diagrams_failed": draw.counts["diagrams_failed"] + counts["diagrams_failed"],
              "diagrams_fixed": draw.counts.get("diagrams_fixed", 0) + counts["diagrams_fixed"],
              "diagrams_unfixed": draw.counts.get("diagrams_unfixed", 0) + counts["diagrams_unfixed"],
              "svgs": counts["svgs"], "kpis": counts["kpis"], "apps": counts["apps"],
              "apps_running": counts["apps_running"], "apps_shot": counts["apps_shot"],
              "apps_boxed": counts["apps_boxed"], "apps_data": counts["apps_data"],
              "apps_on": bool(apps), "data_on": bool(data), "photos_on": bool(photos),
              "policy": view.header_policy(),
              "bytes": len(data_bytes), "large": len(data_bytes) > LARGE_FILE, "limit": rows,
              "sha256": hashlib.sha256(data_bytes).hexdigest()}
    return wiki_share.Built(data_bytes, wiki.file_name(title) + ".html", report, source_sha(entries))
