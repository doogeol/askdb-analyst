"""대시보드 (design-ask-dashboard §B6): charts, tables and numbers pinned from answers.

`boards/dashboard.json` holds the cards, in the order they are shown. A card keeps the SQL of the
answer it came from; the page never sends SQL and is never sent it. A card is computed again with
`db.run_query`, and the result is cached in `local/board-cache/<id>.json` with the warehouse file it
was computed from. A cache of another file is not shown: no number of older data stands as the
present one, and a card that fails shows its failure and nothing else.
"""
from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from . import statlog
from . import basis, boards, chats, chart, relpics
from .boards import BoardError
from .config import Project
from .db import QueryError, run_query

FILE, VERSION = "dashboard.json", 1
CACHE = "board-cache"
MAX_CARDS, MAX_TITLE = 24, 80
MAX_ROWS, MAX_BYTES = 500, 400_000
VIEWS = ("chart", "table", "number")
CARD_ID = re.compile(r"d[0-9a-f]{10}")
FAILED = "지금 자료로는 이 조회를 할 수 없습니다."
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\ud800-\udfff]+")


def title_of(text) -> str:
    """One line, no control characters, at most MAX_TITLE."""
    return " ".join(_CONTROL.sub(" ", str(text or "")).split())[:MAX_TITLE].strip()


# --- the cards ----------------------------------------------------------------------------------

def _good(card) -> bool:
    if isinstance(card, dict) and card.get("view") == relpics.CARD_VIEW:  # a gallery of related pictures
        return CARD_ID.fullmatch(str(card.get("id"))) is not None and relpics.card_ok(card)
    return (isinstance(card, dict) and isinstance(card.get("id"), str) and CARD_ID.fullmatch(card["id"]) is not None
            and isinstance(card.get("title"), str) and card.get("view") in VIEWS
            and isinstance(card.get("sql"), str) and card.get("w") in (1, 2)
            and (card["view"] != "chart" or isinstance(card.get("chart"), dict)))


def load_cards(project: Project) -> list[dict]:
    """In the order they are shown. A damaged file is refused, never written over."""
    try:
        data = json.loads((boards.folder(project) / FILE).read_text(encoding="utf-8"))
        cards = data["cards"]
        assert data["version"] == VERSION and isinstance(cards, list) and all(map(_good, cards))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RecursionError):
        raise BoardError("대시보드 파일(boards/dashboard.json)을 읽을 수 없습니다.", 409, "damaged") from None
    return cards


def _store(project: Project, cards: list[dict]) -> None:
    chats._write_json(boards.folder(project, make=True) / FILE, {"version": VERSION, "cards": cards})


def _same_x(spec: dict, labels: list[str], head: list, columns: list, names: list) -> bool:
    """Whether `labels` are the x of the stored chart: as they are, or, for a donut whose small slices were
    folded into 기타, as chart.fold makes them of the stored values."""
    if labels == spec.get("x"):
        return True
    if spec.get("type") != "donut" or not spec.get("folded") or len(names) != 1:
        return False
    at = columns.index(names[0])
    values = [r[at] if isinstance(r[at], (int, float)) and not isinstance(r[at], bool) else 0 for r in head]
    return chart.fold(labels, values)[0] == spec.get("x")


def numeric_column(result: dict, index: int) -> bool:
    rows = result.get("rows") or []
    if result.get("truncated") or len(rows) != 1 or type(index) is not int or not 0 <= index < len(rows[0]):
        return False
    value = rows[0][index]
    return type(value) in (float, int) or (str(index) in result.get("exact_numbers", {}) and isinstance(value, str)
                                           and re.fullmatch(r"-?\d+(?:\.\d+)?", value) is not None)


def definition(entry: dict, view: str, column_index=None) -> dict:
    """What a card of `view` keeps of a stored answer; BoardError when the answer cannot make one."""
    result = entry.get("result")
    sql = entry.get("sql")
    if entry.get("error") or not (isinstance(sql, str) and sql.strip()
                                  and isinstance(result, dict) and result.get("columns")):
        raise BoardError("조회 결과가 있는 답만 대시보드에 고정할 수 있습니다.")
    columns, rows = result["columns"], result.get("rows") or []
    if view == "table":
        return {"sql": sql}
    if view == "number":
        found = [i for i in range(len(columns)) if numeric_column(result, i)]
        if not found:
            raise BoardError("결과가 숫자 한 행일 때만 숫자로 고정할 수 있습니다.")
        if column_index is None and len(found) == 1:
            column_index = found[0]
        if type(column_index) is not int or column_index not in found:
            raise BoardError("카드에 표시할 숫자 열을 선택하세요.")
        return {"sql": sql, "column": columns[column_index], "column_index": column_index, "column_names": columns}
    if view == "chart":
        spec = entry.get("chart")
        if isinstance(spec, dict):
            names = [s.get("name") for s in spec.get("series") or []]
            head = rows[:MAX_ROWS]
            # the stored chart holds the x values, not the name of their column: it is the one that has them
            x = next((name for i, name in enumerate(columns)
                      if name not in names and _same_x(spec, [str(r[i]) for r in head], head, columns, names)), None)
            if x is not None and names and all(name in columns for name in names):
                return {"sql": sql, "chart": {"type": spec.get("type"), "x": x, "y": names,
                                              "title": title_of(spec.get("title"))}}
        raise BoardError("이 답에는 고정할 수 있는 차트가 없습니다. 표로 고정하세요.")
    raise BoardError("보기는 chart, table, number 중 하나입니다.")


def add_card(project: Project, entry: dict, chat: str, view, title=None, column_index=None) -> dict:
    kept = definition(entry, view, column_index)
    cards = load_cards(project)
    if len(cards) >= MAX_CARDS:
        raise BoardError(f"대시보드 카드는 {MAX_CARDS}장까지입니다. 쓰지 않는 카드를 떼세요.", 409, "full")
    name = (title_of(title) or title_of((kept.get("chart") or {}).get("title"))
            or title_of(entry.get("question")) or "제목 없음")
    card = {"id": f"d{secrets.token_hex(5)}", "title": name, "view": view, "w": 1, **kept,
            "from": {"chat": chat, "entry": str(entry.get("id"))},
            "question": str(entry.get("question") or "")[:boards.MAX_QUESTION], "created": chats._now()}
    _store(project, [*cards, card])
    return card


def change_card(project: Project, cid: str, data: dict) -> dict:
    cards = load_cards(project)
    card = next((c for c in cards if c["id"] == cid), None)
    if card is None:
        raise BoardError("카드를 찾을 수 없습니다.", 404, "not_found")
    if "title" in data:
        name = title_of(data["title"])
        if not name or len(str(data["title"]).strip()) > MAX_TITLE:
            raise BoardError(f"이름은 1~{MAX_TITLE}자입니다.")
        card["title"] = name
    if "w" in data:
        if type(data["w"]) is not int or data["w"] not in (1, 2):
            raise BoardError("너비는 1 또는 2입니다.")
        card["w"] = data["w"]
    _store(project, cards)
    return card


def remove_card(project: Project, cid: str) -> None:
    cards = load_cards(project)
    kept = [c for c in cards if c["id"] != cid]
    if len(kept) == len(cards):
        raise BoardError("카드를 찾을 수 없습니다.", 404, "not_found")
    _store(project, kept)
    cache_path(project, cid).unlink(missing_ok=True)


def reorder(project: Project, order) -> list[dict]:
    cards = load_cards(project)
    by_id = {c["id"]: c for c in cards}
    if not (isinstance(order, list) and all(isinstance(i, str) for i in order)
            and sorted(order) == sorted(by_id)):
        raise BoardError("카드 목록이 바뀌었습니다. 새로 고친 뒤 다시 하세요.", 409, "changed")
    cards = [by_id[i] for i in order]
    _store(project, cards)
    return cards


# --- computing ----------------------------------------------------------------------------------

def warehouse_key(project: Project) -> str | None:
    """Which warehouse file there is now: any write of it, a sync among them, changes this."""
    try:
        found = project.warehouse.stat()
    except OSError:
        return None
    return f"{found.st_mtime_ns}:{found.st_size}"


def cache_path(project: Project, cid: str) -> Path:
    return project.local / CACHE / f"{cid}.json"


def cached(project: Project, card: dict) -> dict | None:
    """The stored computation of a card, when it was made from the warehouse that is there now."""
    try:
        data = json.loads(cache_path(project, card["id"]).read_text(encoding="utf-8"))
        fresh = data["key"] == warehouse_key(project) is not None and isinstance(data["ok"], bool)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    if card.get("view") == "number" and data.get("number_version") != 2:
        return None  # recompute pre-selection caches that could contain the wrong column
    return data if fresh else None


class ColumnChanged(ValueError):
    pass


def _shape(card: dict, result: dict) -> dict:
    """What a card shows of a fresh result. ValueError when the result no longer fits the card."""
    columns, rows = result["columns"], result["rows"]
    if card["view"] == "chart":
        wanted = card["chart"]
        return {"result": result, "chart": chart.chart_spec(result, wanted)}
    if card["view"] == "number":
        name = card.get("column")
        if "column_index" in card:
            at = card["column_index"]
            if columns != card.get("column_names"):
                raise ColumnChanged
        elif columns.count(name) == 1:  # older cards and AI proposals only have a column name
            at = columns.index(name)
        else:
            raise ColumnChanged
        if not numeric_column(result, at) or at >= len(columns) or columns[at] != name:
            raise ColumnChanged
        return {"result": result, "number": {"label": columns[at], "value": rows[0][at]}}
    return {"result": result}


def compute(project: Project, card: dict) -> dict | None:
    """Run one card and cache the outcome. None when the data changed while it ran: what was read
    cannot be dated, so it is not kept."""
    if card.get("view") == relpics.CARD_VIEW:  # nothing to compute: the pictures are stored with the card
        return {}
    key, at = warehouse_key(project), basis.data_time(project)
    if key is None:
        return None
    try:
        result = run_query(project.warehouse, card["sql"], max_rows=MAX_ROWS, max_bytes=MAX_BYTES)
        found = {"ok": True, **_shape(card, result)}
    except ColumnChanged:
        found = {"ok": False, "column_changed": True}
    except (QueryError, ValueError, KeyError, TypeError, IndexError):
        found = {"ok": False}  # the engine's message quotes the SQL: it is not kept
    if (key, at) != (warehouse_key(project), basis.data_time(project)):
        return None
    if card.get("view") == "number":
        found["number_version"] = 2
    found.update(key=key, synced_at=at, ran_at=chats._now())
    path = cache_path(project, card["id"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    chats._write_json(path, found)
    statlog.emit(project, "dash.refresh", r="ok" if found["ok"] else "error", n={"cards": 1})
    return found


def refresh_cards(project: Project, cards: list[dict], force: bool = False, pause=None) -> bool:
    """Compute the given cards (their stored SQL, through `run_query`) that have nothing from the
    warehouse of now, all of them with `force`. One failing card never stops the others.
    `pause()` is asked before each card: true stops here (a new warehouse is being swapped in) and the
    answer is False, the rest of the cards are for the next call."""
    for card in cards:
        if force or cached(project, card) is None:
            if pause is not None and pause():
                return False
            compute(project, card)
    return True


def refresh(project: Project, force: bool = False, pause=None) -> bool:
    """Compute the cards that have nothing from the warehouse of now (all of them with `force`)."""
    return refresh_cards(project, load_cards(project), force, pause)


def view(project: Project, card: dict) -> dict:
    """A card as the page gets it: never its SQL."""
    if card.get("view") == relpics.CARD_VIEW:
        return relpics.card_view(card)
    out = {key: card.get(key) for key in ("id", "title", "view", "w", "from", "question", "created")}
    out.update({key: card[key] for key in ("type", "h") if key in card})  # cards of a dashboard tree
    found = cached(project, card)
    if found is None:
        out["state"] = "pending"
        return out
    out.update(state="ok" if found["ok"] else "error", ran_at=found.get("ran_at"), synced_at=found.get("synced_at"))
    if found["ok"]:
        out.update({key: found[key] for key in ("result", "chart", "number") if key in found})
    elif found.get("column_changed"):
        out["message"] = "선택한 숫자 열을 확인할 수 없습니다. 답을 다시 고정하고 숫자 열을 선택하세요."
    else:
        out["message"] = FAILED
    return out


def show(project: Project) -> dict:
    cards = [view(project, card) for card in load_cards(project)]
    return {"cards": cards, "warehouse": warehouse_key(project) is not None, "max": MAX_CARDS}
