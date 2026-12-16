"""One conversation as one HTML file that opens without askdb (the chat side of `wiki_share`).

Same rules as a note: every word is masked with `ingest.redact` and escaped here, and the finished
markup is read again against a short list of tags and attributes before it is given out (a tag
outside it means there is no file). Left out for good: the evidence and source lists, the model, the
backend, the duration, attached photos (only their number is said), the names of notes an answer
proposed, and other conversations. Charts are drawn here as plain SVG from the answer's chart spec;
a diagram in an answer is shown as its text.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import math
from html.parser import HTMLParser

from . import chats, keywords, md, relpics, wiki, wiki_share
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
    def handle_starttag(self, tag, attrs):
        if tag not in TAGS:
            raise ShareError(wiki_share.UNEXPECTED)
        for name, value in attrs:
            value = value or ""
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
            elif name == "rel":
                ok = value == "noreferrer noopener"
            else:
                ok = name == "start" and value.isdigit()
            if not ok:
                raise ShareError(wiki_share.UNEXPECTED)

    def handle_endtag(self, tag):
        if tag not in TAGS:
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
    head = "".join(f"<th>{_escape(tally.text(c))}</th>" for c in columns)
    body = []
    for row in shown:
        cells = []
        for n in range(len(columns)):
            text, number = _cell(tally, row[n] if n < len(row) else None, secret[n])
            cells.append(f'<td class="r">{_escape(text)}</td>' if number else f"<td>{_escape(text)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    out = f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
    more = len(rows) - len(shown)
    if more > 0 or result.get("truncated"):
        out += f'<p class="meta">… 외 {more}행{" 이상" if result.get("truncated") else ""}은 이 파일에 없습니다.</p>' \
            if more > 0 else '<p class="meta">조회 결과가 더 있었지만 일부만 가져온 것입니다.</p>'
    return out


def _tick(value: float) -> str:
    return f"{value:,.0f}" if abs(value) >= 100 else f"{value:,.3g}"


def _chart(tally: _Tally, spec: dict, limit: int) -> str:
    """A bar or line chart as plain SVG. Nothing here comes from the page: numbers are formatted by
    this function and every label is escaped."""
    try:
        xs = [tally.text(x)[:12] for x in spec["x"]][:min(limit, MAX_POINTS)]
        series = [{"name": tally.text(s["name"])[:40],
                   "values": [v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                              else None for v in s["values"][:len(xs)]]} for s in spec["series"][:8]]
    except (KeyError, TypeError, AttributeError):
        return ""
    numbers = [v for s in series for v in s["values"] if v is not None]
    if not xs or not numbers:
        return ""
    low, high = min(0, min(numbers)), max(0, max(numbers))
    high = high if high > low else low + 1
    left, right, top, bottom, width, height = 58, 628, 14, 218, 640, 250

    def y(v):
        return round(bottom - (v - low) / (high - low) * (bottom - top), 1)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="{html.escape(tally.text(spec.get("title") or "차트"))}">']
    for k in range(5):
        value = low + (high - low) * k / 4
        out.append(f'<line class="grid" x1="{left}" y1="{y(value)}" x2="{right}" y2="{y(value)}"/>'
                   f'<text x="{left - 6}" y="{y(value) + 4}" text-anchor="end">{_tick(value)}</text>')
    step = (right - left) / len(xs)
    every = max(1, math.ceil(len(xs) / 12))
    for n, label in enumerate(xs):
        if n % every == 0:
            out.append(f'<text x="{round(left + step * (n + .5), 1)}" y="{bottom + 16}" text-anchor="middle">'
                       f'{html.escape(label)}</text>')
    kind = "line" if spec.get("type") == "line" else "bar"
    inner = step * .8 / len(series)
    for index, one in enumerate(series):
        color = f"s{index % 8 + 1}"
        if kind == "line":
            points = " ".join(f"{round(left + step * (n + .5), 1)},{y(v)}" for n, v in enumerate(one["values"]) if v is not None)
            if points:
                out.append(f'<polyline class="ln {color}" points="{points}"/>')
        else:
            for n, v in enumerate(one["values"]):
                if v is not None:
                    top_y, base = sorted((y(v), y(0)))
                    out.append(f'<rect class="b {color}" x="{round(left + step * n + step * .1 + inner * index, 1)}" '
                               f'y="{top_y}" width="{round(max(inner - 1, 1), 1)}" height="{round(max(base - top_y, .5), 1)}"/>')
    out.append(f'<line class="ax" x1="{left}" y1="{y(0)}" x2="{right}" y2="{y(0)}"/></svg>')
    legend = "".join(f'<span><span class="sw s{n % 8 + 1}"></span>{html.escape(s["name"])} </span>'
                     for n, s in enumerate(series))
    title = tally.text(spec.get("title") or "")
    tally.charts += 1
    heading = f'<p class="who">{_escape(title)}</p>' if title else ""
    return f'<div class="chart">{heading}{"".join(out)}<p class="legend">{legend}</p></div>'


def _turn(draw, tally: _Tally, number: int, entry: dict, sql: bool, limit: int) -> str:
    parts = [f'<div class="turn"><p class="who">질문 {number}'
             + (f' · {_escape(str(entry["at"])[:16].replace("T", " "))}' if entry.get("at") else "") + "</p>"
             f'<div class="ask"><p>{_escape(tally.text(entry.get("question")))}</p></div>']
    if isinstance(entry.get("images"), list) and entry["images"]:
        tally.photos += len(entry["images"])
        parts.append(f'<p class="meta">사진 {len(entry["images"])}장 첨부 — 이 파일에는 들어 있지 않습니다.</p>')
    if entry.get("text"):
        tally.diagrams += str(entry["text"]).count("```mermaid")
        said = str(entry["text"])  # whole (0.9: was cut at 100,000); MAX_FILE refuses a file too big, in words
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
    result = entry.get("result")
    if isinstance(result, dict) and result.get("columns"):
        if limit > 0:
            if isinstance(entry.get("chart"), dict):
                parts.append(_chart(tally, entry["chart"], limit))
            parts.append(_table(tally, result, limit))
        else:
            tally.hidden += 1
    if sql and entry.get("sql"):
        tally.sql += 1
        parts.append(f'<p class="who">SQL</p><pre><code>{html.escape(tally.text(str(entry["sql"]).strip()))}</code></pre>')
    parts.append(relpics.render_static(entry.get("related"), entry.get("_relpics_data")))  # 관련 그림 · 표
    return "".join(parts) + "</div>"


def build(project: Project, cid: str, sql: bool = True, rows: int = 50,
          today: dt.date | None = None, keywords_mode: str = "auto") -> wiki_share.Built:
    """The file of the conversation `cid` (`chats.ChatError` 404 when it is not one of this project's)."""
    if type(rows) is not int or not 0 <= rows <= MAX_ROWS:
        raise ShareError(f"표 행 수는 0~{MAX_ROWS} 사이입니다.", 400, "bad_request")
    store = chats.ChatStore(project)
    node = next((n for n in store.tree()[1] if n["id"] == cid and n["type"] == "chat"), None)
    if node is None:
        raise chats.ChatError(404, "대화를 찾을 수 없습니다.", "not_found")
    entries = store.entries(cid)
    if not entries:
        raise ShareError("공유할 내용이 없는 대화입니다.", 409, "empty")
    tally = _Tally()
    draw = wiki_share._Draw(project, "", set(), {"mode": keywords_mode})  # keyword marks as the screen draws them
    title = tally.text(keywords.strip(node["title"]))
    budget = relpics.Budget()  # thumbnails as data addresses, capped per picture, per answer and per file
    body = "".join(_turn(draw, tally, n, relpics.embedded(project, cid, entry, budget), sql, rows)
                   for n, entry in enumerate(entries, 1))
    tally.masks += draw.counts["masks"]
    inner = (f"<h1>{_escape(title)}</h1>"
             f'<p class="meta">질문 {len(entries)}개</p>{body}'
             f'<p class="foot">askdb에서 내보낸 대화 · {(today or dt.date.today()).isoformat()}</p>')
    check(inner)
    data = ('<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{wiki_share.CSP}">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="referrer" content="no-referrer">\n<meta name="robots" content="noindex">\n'
            f"<title>{html.escape(title)}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n"
            f"{inner}\n</body>\n</html>\n").encode("utf-8", "replace")
    if len(data) > MAX_FILE:
        raise ShareError(TOO_BIG, 413, "too_large")
    report = {"title": title, "turns": len(entries), "tables": tally.tables, "rows": tally.rows, "cut": tally.cut,
              "tables_off": tally.hidden, "charts": tally.charts, "sql": tally.sql, "sql_on": bool(sql),
              "masks": tally.masks, "secret_columns": tally.columns, "photos": tally.photos,
              "diagrams": tally.diagrams,
              "bytes": len(data), "large": len(data) > LARGE_FILE, "limit": rows,
              "sha256": hashlib.sha256(data).hexdigest()}
    return wiki_share.Built(data, wiki.file_name(title) + ".html", report, source_sha(entries))
