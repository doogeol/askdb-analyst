"""Objects of an answer on a dashboard (docs/dash-contract.md, "Objects of an answer").

The page names an object of a stored answer (its kind and a number or its text); everything a card keeps
is read here from the stored entry, never from the request. A table, chart or number of a SQL answer is a
`query` card (its SQL from the entry, re-run by the dashboard); the rest are static: a `snap` table or
chart, a `text` card of a code block or of the answer, a `diagram`, an `svg`, an `image`, an `app` kept
as a placeholder (never run here). Rows that go into a file are masked as a shared chat masks them and
capped; they go in only when the person said so (`keep`) or when the object is itself static text.
"""
from __future__ import annotations

import copy
import json
import re

from . import basis, boards, chats, dash_apps, dash_fs, dashboard, htmlapp, md, svg, visual_plan
from .config import Project
from .ingest import sensitive_column

MAX_ROWS, MAX_CELL, MAX_BYTES, MAX_SVG, MAX_OBJECTS = 200, 300, 40_000, 60_000, 24
KINDS = ("answer", "table", "chart", "number", "mdtable", "code", "diagram", "svg", "html", "image", "figure")
WORDS = {"answer": "답", "table": "표", "chart": "차트", "number": "숫자", "mdtable": "표", "code": "코드",
         "diagram": "다이어그램", "svg": "SVG 그림", "html": "웹 앱", "image": "그림", "figure": "그림"}
MISSING = "답에서 이 항목을 찾을 수 없습니다."
NEEDS_KEEP = ("이 차트는 SQL로 다시 그릴 수 없습니다. '지금 결과도 카드에 저장'을 켜면 지금 모양 그대로 "
              "고정합니다(다시 실행은 안 됩니다).")
HIDDEN = htmlapp.HIDDEN


def fnv(text: str) -> str:
    """FNV-1a 32-bit of the UTF-8 bytes, 8 hex digits (the page computes the same)."""
    value = 0x811C9DC5
    for byte in text.encode("utf-8", "surrogatepass"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return f"{value:08x}"


def missing():
    return dash_fs.error(404, "not_found", MISSING)


# --- reading the answer -----------------------------------------------------------------------------

def _walk(blocks: list[dict]):
    """Blocks in document order, those inside a quote too (as the page draws them)."""
    for block in blocks:
        yield block
        if block.get("type") == "quote":
            yield from _walk(block.get("blocks") or [])


def tables(text: str) -> list[dict]:
    return [b for b in _walk(md.blocks(text)) if b["type"] == "table"]


def codes(text: str) -> list[dict]:
    return [b for b in _walk(md.blocks(text)) if b["type"] == "code"]


def pictures(entry: dict) -> list[dict]:
    """The picture items of the answer's show groups, in stored order."""
    out = []
    for group in entry.get("shows") or []:
        if isinstance(group, dict):
            out += [i for i in group.get("items") or [] if isinstance(i, dict) and i.get("kind") == "image"]
    return out


def sql_answer(entry: dict) -> bool:
    result = entry.get("result")
    return bool(not entry.get("error") and isinstance(entry.get("sql"), str) and entry["sql"].strip()
                and isinstance(result, dict) and result.get("columns"))


# --- masking and caps -------------------------------------------------------------------------------

def word(value) -> str:
    return htmlapp.masked(str(value))


def _cell(value, hidden: bool):
    if value is None or isinstance(value, bool) or isinstance(value, (int, float)):
        return HIDDEN if hidden and value is not None else value
    if hidden:
        return HIDDEN
    text = word(value)
    return text if len(text) <= MAX_CELL else text[: MAX_CELL - 1] + "…"


def snapshot(columns, rows, truncated: bool = False) -> dict:
    """Columns and rows fit for a file: masked (a sensitive column shows HIDDEN in every row), at most
    MAX_ROWS rows and MAX_BYTES of them; `truncated` when anything was left out."""
    names = [str(c) for c in columns][: md.MAX_COLUMNS]
    secret = [sensitive_column(c) for c in names]
    out, size = [], 0
    truncated = bool(truncated) or len(columns) > len(names)
    for row in rows or []:
        row = list(row) if isinstance(row, (list, tuple)) else [row]
        cells = [_cell(row[i] if i < len(row) else None, secret[i]) for i in range(len(names))]
        size += len(json.dumps(cells, ensure_ascii=False, default=str).encode("utf-8")) + 1
        if len(out) >= MAX_ROWS or size > MAX_BYTES:
            truncated = True
            break
        out.append(cells)
    return {"columns": [word(c) for c in names], "rows": out, "truncated": truncated, "secret": any(secret)}


def _times(project: Project, entry: dict) -> dict:
    note = entry.get("sync_note") if isinstance(entry.get("sync_note"), dict) else {}
    data_at = note.get("synced_at") or basis.data_time(project)
    return {"as_of": str(entry.get("at") or chats._now())[:40], "data_at": str(data_at)[:40] if data_at else None}


def _title(given, *fallbacks) -> str:
    for value in (given, *fallbacks):
        name = dashboard.title_of(word(value)) if isinstance(value, str) else ""
        if name:
            return name
    return "제목 없음"


def _named(given, kind: str, entry: dict) -> str:
    """The name typed, else what the object is and the question it answered ("다이어그램 · 지역별 매출은?")."""
    if isinstance(given, str) and dashboard.title_of(word(given)):
        return dashboard.title_of(word(given))
    question = dashboard.title_of(word(entry.get("question") or ""))
    return dashboard.title_of(f"{WORDS[kind]} · {question}") if question else WORDS[kind]


def _fenced(text: str, lang: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text.rstrip()}\n{fence}"


def _fit_text(text: str) -> str:
    if len(text) > dash_fs.MAX_TEXT:
        raise dash_fs.error(400, "too_long", f"{dash_fs.MAX_TEXT:,}자가 넘어 고정할 수 없습니다.")
    return text


def _size(kind: str) -> dict:
    w, h = dash_fs.SIZES[kind]
    return {"w": w, "h": h}


# --- one object -> one card --------------------------------------------------------------------------

def best_view(entry: dict) -> str:
    if entry.get("chart"):
        return "chart"
    if len(entry["result"]["columns"]) == 1 and dashboard.numeric_column(entry["result"], 0):
        return "number"
    return "table"


def _query(project: Project, entry: dict, chat: str, view: str, title, keep: bool, key: str,
           column_index=None) -> dict:
    card = dash_fs.query_card(entry, chat, view, title, column_index=column_index)
    card["from"]["object"] = key
    card["question"] = word(card["question"])[: boards.MAX_QUESTION]
    card.update(_times(project, entry))
    if keep:
        result = entry["result"]
        kept = snapshot(result["columns"], result.get("rows"), result.get("truncated"))
        kept.pop("secret")
        if "column_index" in card:
            kept["column_index"] = card["column_index"]
            if result.get("exact_numbers"):
                kept["exact_numbers"] = result["exact_numbers"]
        card["snapshot"] = {**kept, "at": card["as_of"], "data_at": card["data_at"]}
    return card


def _snap_chart(project: Project, entry: dict, chat: str, title, key: str) -> dict:
    result, spec = entry["result"], entry.get("chart")
    kept = snapshot(result["columns"], result.get("rows"), result.get("truncated"))
    if kept.pop("secret"):
        raise dash_fs.error(409, "secret", "가려야 하는 열이 있어 차트를 저장할 수 없습니다. 표로 고정하세요.")
    chart = htmlapp._clean(spec)
    if not isinstance(chart, dict) or len(json.dumps(chart, ensure_ascii=False, default=str)) > MAX_BYTES:
        raise dash_fs.error(400, "too_long", "차트가 너무 커서 저장할 수 없습니다. 표로 고정하세요.")
    return {"type": "snap", "title": _title(title, chart.get("title"), entry.get("question"), "차트"), **_size("chart"),
            "view": "chart", **kept, "chart": chart, **_common(project, entry, chat, key)}


def _common(project: Project, entry: dict, chat: str, key: str) -> dict:
    return {"from": {"chat": chat, "entry": str(entry.get("id")), "object": key},
            "question": word(entry.get("question") or "")[: boards.MAX_QUESTION], **_times(project, entry)}


def _figure_card(project: Project, entry: dict, chat: str, title, number: int, keep: bool) -> dict:
    """A figure the app drew for an answer (visual_plan): a snapshot or a diagram card, never re-run from SQL."""
    fig = visual_plan.figure(entry, number)
    if fig is None:
        raise missing()
    key = f"figure:{number}"
    name = title if isinstance(title, str) else None
    if fig["kind"] == "diagram":
        return {"type": "diagram", "title": _title(name, fig.get("caption"), entry.get("question"), "다이어그램"),
                **_size("diagram"), "source": _fit_text(word(fig["text"])), "lang": fig["lang"],
                **_common(project, entry, chat, key)}
    if fig["kind"] == "chart":
        if fig["source"].get("from") == "sql" and not keep:
            raise dash_fs.error(409, "needs_keep", NEEDS_KEEP)
        if fig["source"].get("from") == "sql" and visual_plan.result_is_secret(entry):
            raise dash_fs.error(409, "secret", "가려야 하는 열이 있어 차트를 저장할 수 없습니다. 표로 고정하세요.")
        spec = fig["spec"]
        names = [str(spec.get("xname") or "x")] + [str(s["name"]) for s in spec["series"]]
        rows = []
        for i, label in enumerate(spec["x"]):
            xv = spec.get("xv")
            first = xv[i] if xv else label
            rows.append([first] + [s["values"][i] if i < len(s["values"]) else None for s in spec["series"]])
        kept = snapshot(names, rows)
        kept.pop("secret")
        chart = {"type": spec["type"], "title": str(spec.get("title") or ""), "x": names[0], "y": names[1:]}
        return {"type": "snap", "title": _title(name, fig.get("caption"), entry.get("question"), "차트"), **_size("chart"),
                "view": "chart", **kept, "chart": chart, **_common(project, entry, chat, key)}
    if fig["kind"] == "kpi":
        columns = [t["label"] for t in fig["tiles"]]
        rows = [[t["value"] for t in fig["tiles"]]]
    else:
        columns, rows = fig["table"]["columns"], fig["table"]["rows"]
    if fig["source"].get("from") == "sql" and visual_plan.result_is_secret(entry):
        raise dash_fs.error(409, "secret", "가려야 하는 열이 있어 표를 저장할 수 없습니다.")
    kept = snapshot(columns, rows)
    kept.pop("secret")
    return {"type": "snap", "title": _title(name, fig.get("caption"), entry.get("question"), "표"), **_size("table"),
            "view": "table", **kept, **_common(project, entry, chat, key)}


def make(project: Project, entry: dict, chat: str, obj, keep: bool) -> dict:
    """The card (without id) of one object of a stored answer; 404 when the answer has no such object."""
    if not isinstance(obj, dict) or obj.get("kind") not in KINDS:
        raise dash_fs.bad("objects: 알 수 없는 항목입니다.")
    kind, title = obj["kind"], obj.get("title") if isinstance(obj.get("title"), str) else None
    text = str(entry.get("text") or "")
    number = obj.get("n")
    if kind in ("mdtable", "svg", "html", "image", "figure") and not (type(number) is int and 0 <= number < 10_000):
        raise dash_fs.bad("n: 0 이상의 번호가 필요합니다.")

    if kind in ("table", "chart", "number"):
        if not sql_answer(entry):
            raise missing()
        if kind == "chart":
            if not entry.get("chart"):
                raise missing()
            try:
                dashboard.definition(entry, "chart")
            except boards.BoardError:
                if not keep:
                    raise dash_fs.error(409, "needs_keep", NEEDS_KEEP) from None
                return _snap_chart(project, entry, chat, title, kind)
        return _query(project, entry, chat, kind, title, keep, kind, obj.get("column_index"))

    if kind == "answer":
        if sql_answer(entry):
            view = obj.get("view") if obj.get("view") in dashboard.VIEWS else best_view(entry)
            if view == "chart" and obj.get("view") != "chart":
                try:
                    dashboard.definition(entry, "chart")
                except boards.BoardError:
                    view = "table"
            return _query(project, entry, chat, view, title, keep, "answer", obj.get("column_index"))
        if entry.get("error") or not text.strip():
            raise missing()
        body = word(text)
        if len(body) > dash_fs.MAX_TEXT:
            body = body[: dash_fs.MAX_TEXT - 20].rstrip() + "\n\n…(뒷부분 생략)"
        return {"type": "text", **_size("text"), "h": 3, "text": body, **_common(project, entry, chat, "answer")}

    if kind == "mdtable":
        found = tables(text)
        if number >= len(found):
            raise missing()
        block = found[number]
        kept = snapshot([md.plain(c) for c in block["head"]], [[md.plain(c) for c in row] for row in block["rows"]])
        kept.pop("secret")
        return {"type": "snap", "title": _named(title, "mdtable", entry), **_size("table"), "view": "table",
                **kept, **_common(project, entry, chat, f"mdtable:{number}")}

    if kind == "figure":
        return _figure_card(project, entry, chat, title, number, keep)

    if kind in ("code", "diagram"):
        wanted = obj.get("text")
        if not isinstance(wanted, str) or not wanted.strip() or len(wanted) > 200_000:
            raise dash_fs.bad("text: 블록의 글이 필요합니다.")
        found = next((b for b in codes(text) if b["text"] == wanted
                      and (kind == "code" or b["lang"] in dash_fs.DIAGRAM_LANGS)), None)
        if found is None:
            raise missing()
        key = f"{kind}:{fnv(found['text'])}"
        if kind == "diagram":
            return {"type": "diagram", "title": _named(title, "diagram", entry), **_size("diagram"),
                    "source": _fit_text(word(found["text"])), "lang": found["lang"], **_common(project, entry, chat, key)}
        body = _fit_text(_fenced(word(found["text"]), found["lang"]))
        lines = body.count("\n") + 1
        return {"type": "text", "w": 12, "h": 2 if lines <= 8 else 3 if lines <= 16 else 4, "text": body,
                **_common(project, entry, chat, key)}

    if kind == "svg":
        found = [body for lang, body, _ in md.fences(text) if lang == "svg"]
        if number >= len(found) or number not in (entry.get("svgs") or []):
            raise missing()
        source = word(found[number])
        if len(source) > MAX_SVG:
            raise dash_fs.error(400, "too_long", f"SVG 그림이 너무 큽니다({MAX_SVG:,}자까지).")
        if not svg.safe(source):
            raise missing()
        return {"type": "svg", "title": _named(title, "svg", entry), **_size("svg"),
                "source": source, **_common(project, entry, chat, f"svg:{number}")}

    if kind == "html":
        page = htmlapp.source(text, number)
        if page is None:
            raise missing()
        asset = dash_fs.put_asset(project, word(page).encode("utf-8"), html=True)
        card = {"type": "app", "title": _named(title, "html", entry), **_size("app"),
                "current": "", "data": [], "versions": [], **_common(project, entry, chat, f"html:{number}")}
        dash_apps.push(card, dash_apps._version(project, asset, "chat"))  # the app card of dash_apps, version 1
        return card

    # image: the page uploaded the bytes it showed; the answer must have had that picture
    found = pictures(entry)
    asset = obj.get("asset")
    if number >= len(found):
        raise missing()
    if not (isinstance(asset, str) and dash_fs.ASSET.fullmatch(asset) and not asset.endswith(".html")
            and dash_fs.asset_file(project, asset) is not None):
        raise dash_fs.error(404, "not_found", "올린 그림을 찾을 수 없습니다. 다시 고정해 보세요.")
    item = found[number]
    alt = word(f"{item.get('source') or ''}/{item.get('path') or ''}".strip("/"))[:300]
    return {"type": "image", **_size("image"), "asset": asset, "alt": alt,
            **_common(project, entry, chat, f"image:{number}")}


# --- writing ---------------------------------------------------------------------------------------

def pin(project: Project, ident, sha, entry: dict, chat: str, objects, keep: bool = False,
        replace=None) -> tuple[list[dict], dict]:
    """(the cards made, the dashboard entry): every object in one write, or nothing."""
    if not (isinstance(objects, list) and 1 <= len(objects) <= MAX_OBJECTS):
        raise dash_fs.bad(f"objects: 1~{MAX_OBJECTS}개의 항목이 필요합니다.")
    if replace is not None and (len(objects) != 1 or not (isinstance(replace, str) and dash_fs.CARD_ID.fullmatch(replace))):
        raise dash_fs.bad("replace: 바꿀 카드 하나와 항목 하나가 필요합니다.")
    with dash_fs.lock(project):
        found = dash_fs.find(project, ident)
        dash_fs.checked(found, sha)
        if found["damaged"]:
            raise dash_fs.error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
        doc = copy.deepcopy(found["_doc"])
        made, dropped = [], []
        for obj in objects:
            card = make(project, entry, chat, obj, keep)
            if replace is not None:
                old = dash_fs._card(doc, replace)
                card ={**card, "id": old["id"], "w": old["w"], "h": old["h"]}
                doc["cards"][doc["cards"].index(old)] = card
                dropped.append(old["id"])
            else:
                if card["type"] == "app" and sum(c.get("type") == "app" for c in doc["cards"]) >= dash_fs.MAX_APPS:
                    raise dash_fs.error(409, "full", f"웹 앱 카드는 한 대시보드에 {dash_fs.MAX_APPS}장까지입니다.")
                card = dash_fs._add(doc, card)
            made.append(card)
        try:
            dash_fs.check_doc(doc)
        except ValueError:
            raise dash_fs.error(409, "full", "이 대시보드에 더 넣을 수 없습니다(카드 수나 크기 한도).") from None
        new = dash_fs.write_entry(found["_file"], doc)
        for cid in dropped:
            dashboard.cache_path(project, cid).unlink(missing_ok=True)
        found.update(_doc=doc, _raw=dash_fs.dump(doc), sha=new, cards=len(doc["cards"]))
        return made, found


def object_of(card: dict) -> str | None:
    origin = card.get("from")
    if not isinstance(origin, dict):
        return None
    if isinstance(origin.get("object"), str):
        return origin["object"][:80]
    return card.get("view") if card.get("type") == "query" else None


def pinned(project: Project, chat) -> list[dict]:
    """Every card of every dashboard made from the conversation `chat`."""
    if not isinstance(chat, str) or not chat or len(chat) > 40:
        return []
    out = []
    for e in dash_fs.scan(project)[1]:
        if e["damaged"]:
            continue
        for card in e["_doc"]["cards"]:
            origin = card.get("from")
            key = object_of(card)
            if isinstance(origin, dict) and origin.get("chat") == chat and key:
                out.append({"entry": str(origin.get("entry"))[:40], "object": key, "dashboard": e["id"],
                            "dashboard_title": e["title"], "card": card["id"],
                            "title": str(card.get("title") or WORDS.get(key.split(":")[0], "카드"))[:200]})
    return out


def keep_snapshot(project: Project, ident, sha, cid) -> dict:
    """The fresh result of a query card into its `snapshot` (masked, capped). The dashboard entry."""
    with dash_fs.lock(project):
        found = dash_fs.find(project, ident)
        dash_fs.checked(found, sha, True)
        if found["damaged"]:
            raise dash_fs.error(409, "damaged", "이 대시보드 파일을 읽을 수 없습니다.")
        doc = copy.deepcopy(found["_doc"])
        card = dash_fs._card(doc, cid, ("query",))
        fresh = dashboard.cached(project, card)
        if fresh is None or not fresh.get("ok"):
            raise dash_fs.error(409, "pending", "먼저 다시 계산한 뒤 저장하세요.")
        result = fresh["result"]
        kept = snapshot(result["columns"], result.get("rows"), result.get("truncated"))
        kept.pop("secret")
        card["snapshot"] = {**kept, "at": fresh.get("ran_at") or chats._now(), "data_at": fresh.get("synced_at")}
        try:
            dash_fs.check_doc(doc)
        except ValueError:
            raise dash_fs.error(409, "full", "이 대시보드에 더 넣을 수 없습니다(크기 한도).") from None
        new = dash_fs.write_entry(found["_file"], doc)
        found.update(_doc=doc, _raw=dash_fs.dump(doc), sha=new)
        return found


def svg_page(project: Project, ident, cid) -> bytes | None:
    entry = dash_fs.find(project, ident)
    if entry["damaged"]:
        return None
    card = next((c for c in entry["_doc"]["cards"] if c["id"] == cid and c.get("type") == "svg"), None)
    if card is None or not svg.safe(card.get("source")):
        return None
    return svg.page(card["source"])
