"""The dashboard as files (design-ask-dashboard §B6, §B7): a workbook, a presentation, a page.

Each takes `cards` as `dashboard.view` gives them, computed or failed. A card that is not `ok` puts
its message in the file and no number. The files hold no SQL, no path and no address.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
from importlib import resources

from . import chart, dashboard, slides, xlsx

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


def _message(card: dict) -> str:
    return card.get("message") or NOT_DONE


def to_xlsx(cards: list[dict], title: str, notes: list[str] = ()) -> bytes:
    book = xlsx._Book()
    summary = book.sheet("요약")
    rows = []
    for number, card in enumerate(cards, 1):
        ok = card.get("state") == "ok"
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
        deck += slides._fit(card["title"], _blocks(card))
    return slides.to_pptx({"title": title, "slides": slides._capped(deck)}, project_id)


def to_html(cards: list[dict], title: str, notes: list[str] = ()) -> str:
    """One page with its chart script inside; it asks for nothing from outside (as `chart.PAGE`)."""
    style = chart.PAGE.split("<style>", 1)[1].split("</style>", 1)[0]
    policy = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
    body, draws = [], []
    for number, card in enumerate(cards, 1):
        body.append(f"<section><h2>{html.escape(card['title'])}</h2>")
        if card.get("state") != "ok":
            body.append(f"<p><strong>{html.escape(_message(card))}</strong></p></section>")
            continue
        body.append(f"<p class='muted'>자료 기준 {html.escape(time_text(card.get('synced_at')) or '알 수 없음')}"
                    f" · 계산 {html.escape(time_text(card.get('ran_at')))}</p>")
        if card["view"] == "number":
            value = card["number"]["value"]
            number_text = f"{value:,}" if isinstance(value, (int, float)) else str("-" if value is None else value)
            body.append(f"<p class='big'>{html.escape(number_text)}</p>"
                        f"<p class='muted'>{html.escape(str(card['number']['label']))}</p>")
        else:
            if card["view"] == "chart" and card.get("chart"):
                spec = {**card["chart"], "title": ""}
                body.append(f"<figure id='c{number}'></figure>")
                # "<" is escaped so data can never close the script element.
                draws.append(f'drawChart(document.getElementById("c{number}"), document.getElementById("tip"), '
                             + json.dumps(spec, ensure_ascii=False).replace("<", "\\u003c") + ");")
            body.append(f"<div class='scroll'>{chart.table_html(card['result'])}</div>")
        body.append("</section>")
    script = resources.files("askdb").joinpath("static", "chart.js").read_text(encoding="utf-8")
    lines = "".join(f"<p><strong>{html.escape(line)}</strong></p>" for line in notes)
    return (f'<!doctype html>\n<html lang="ko"><head><meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
            f"<title>{html.escape(title)}</title>\n<style>{style}"
            ".big{font-size:36px;font-weight:700;margin:0}.asof{font-size:18px;font-weight:700}</style></head><body>\n"
            f"<h1>{html.escape(title)}</h1><p class='asof'>{html.escape(heading(cards))}</p>{lines}\n"
            f"{''.join(body)}<div id='tip'></div>\n"
            f"<script>{script}\n{''.join(draws)}</script></body></html>\n")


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
