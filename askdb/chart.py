"""Self-contained HTML report: answer, SVG chart, table, SQL. No external requests."""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import uuid
from importlib import resources
from pathlib import Path

from . import codecolor, diagram_svg, keywords, look, md, schedule_svg, visuals
from .config import Project

# The report page. Its colours are look.css's (look.page_css: the reader's system on screen, light on
# paper) and its chart is chart.js with chart.css, inlined, as in the app: the same spec, the same look.
PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>__TITLE__</title>
<style>
__LOOKCSS__
:root{color-scheme:light}@media screen and (prefers-color-scheme:dark){:root{color-scheme:dark}}
body{background:var(--lk-paper);color:var(--lk-ink);font:15px/1.6 var(--lk-font-sans);word-break:keep-all;overflow-wrap:break-word;max-width:900px;margin:32px auto;padding:0 16px}
h1{font-size:20px}h2{font-size:15px;margin-top:28px}.muted{color:var(--lk-muted);font-size:13px}
figure{margin:0}.ch-root>.chart-title{font-size:15px;font-weight:700;margin:28px 0 8px}#tip{display:none}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid var(--lk-rule);padding:5px 10px;text-align:left}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}td.c,th.c{text-align:center}pre{background:var(--lk-wash);padding:12px;border-radius:8px;overflow-x:auto;font-size:12px}
.md h1,.md h2{font-size:17px;margin:20px 0 8px}.md h3,.md h4{font-size:15px;margin:16px 0 6px}.md p,.md ul,.md ol{margin:12px 0}.md ul,.md ol{padding-left:20px}
.md blockquote{margin:12px 0;padding-left:12px;border-left:3px solid var(--lk-rule);color:var(--lk-muted)}.md hr{border:0;border-top:1px solid var(--lk-rule)}
code{font-size:12.5px;background:var(--lk-wash);border-radius:4px;padding:1px 4px}pre code{font-size:inherit;background:none;padding:0}
__CHARTCSS__
__CODECSS____DIAGRAMCSS__</style></head><body>
<h1>__QUESTION__</h1><p class="muted">__WHEN__</p><div class="md">__ANSWER__</div>__ASSUMPTIONS__
<figure id="chart"></figure><div id="tip"></div>
<h2>표</h2><div class="scroll">__TABLE__</div>
<h2>SQL</h2><pre><code>__SQL__</code></pre>
<script>__LOOKJS__
__CHARTJS__
drawChart(document.getElementById("chart"), document.getElementById("tip"), __SPEC__, {table: false});</script></body></html>
"""

KINDS = tuple(look.get("chart", "kinds"))  # bar line area stacked scatter donut
SERIES_MAX = look.get("chart", "seriesMax")
DONUT_MAX = look.get("chart", "donutMax")
OTHER = "기타"

# Which chart for which job, for the model; it goes with a question that asks for a chart (chart_hook).
CHART_RULE = """[차트] 차트는 report 의 chart 로만 그린다. 종류: bar 막대(항목 비교), line 선(시간 추이), area 영역(누적 추이),
stacked 누적 막대(항목별 구성), scatter 산점도(두 수치의 관계, x 도 숫자 컬럼), donut 도넛(한 계열의 구성비, 6개 이하).
y 는 모두 같은 단위의 숫자 컬럼이고 축은 하나뿐이다. 단위가 다른 값을 한 차트에 넣지 말고 나눠서 보여 준다.
계열은 8개까지. 도넛은 계열 하나, 값은 0 이상이며 7개부터는 작은 것이 '기타'로 묶인다.
수치 하나만 답하는 질문에는 차트를 붙이지 않는다."""
# Words of a question that asks for a chart, a graph or a comparison that wants one.
ASKED = re.compile(r"차트|그래프|추이|비교|분포|구성비|비율|도넛|파이|산점도|막대|꺾은선|chart|graph|plot|visuali[sz]", re.IGNORECASE)


def chart_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the chart rule goes with a question that asks for a chart, and with no other."""
    return ([CHART_RULE] if ASKED.search(str(data.get("question") or "")) else []), None, {}


def fold(labels: list[str], values: list, most: int = DONUT_MAX) -> tuple[list[str], list, int]:
    """At most `most` slices: the most - 1 largest in their order, the rest summed as 기타 (as chart.js
    drawChart.fold). (labels, values, how many were folded)."""
    if len(labels) <= most:
        return list(labels), list(values), 0
    keep = {i for _, i in sorted(((-(v or 0), i) for i, v in enumerate(values)))[:most - 1]}
    out_l = [label for i, label in enumerate(labels) if i in keep]
    out_v = [v for i, v in enumerate(values) if i in keep]
    rest = sum(v or 0 for i, v in enumerate(values) if i not in keep)
    return out_l + [OTHER], out_v + [rest], len(labels) - len(keep)


def chart_spec(result: dict, chart: dict | None) -> dict | None:
    """The drawable chart of a result: {type, title, x, series} (+ xname; xv for scatter; folded for a
    donut). ValueError, in Korean, when the chart does not fit the result."""
    if not chart or not result["rows"]:
        return None
    chart = visuals.repair_chart(chart) or chart  # "Pie", y as one name, ...: the common slips, mended
    columns = result["columns"]
    wanted = [chart["x"], *chart["y"]]
    missing = [c for c in wanted if c not in columns]
    if missing:
        raise ValueError(f"차트 컬럼이 결과에 없습니다: {missing} (결과 컬럼: {columns})")
    if not 1 <= len(chart["y"]) <= SERIES_MAX:
        raise ValueError(f"차트 계열은 1~{SERIES_MAX}개여야 합니다.")
    kind = chart.get("type") if chart.get("type") in KINDS else "bar"
    rows = result["rows"][:500]
    series = []
    for name in chart["y"]:
        i = columns.index(name)
        try:  # "1,234", "12%" and "42건" are the numbers they say (visuals.to_number)
            values = [visuals.to_number(r[i]) for r in rows]
        except ValueError:
            raise ValueError(f"차트 y 컬럼은 숫자여야 합니다: {name}") from None
        series.append({"name": name, "values": values})
    x = columns.index(chart["x"])
    labels = [str(r[x]) for r in rows]
    spec = {"type": kind, "title": str(chart.get("title", "")), "x": labels, "series": series}
    if kind in ("bar", "line"):
        return spec  # as before the other kinds came
    spec["xname"] = chart["x"]
    if kind == "stacked" and len(series) < 2:
        spec["type"] = "bar"
    elif kind == "scatter":
        try:
            xs = [visuals.to_number(r[x]) for r in rows]
        except ValueError:
            xs = [None]
        if all(v is None for v in xs):
            raise ValueError(f"산점도의 x 컬럼은 숫자여야 합니다: {chart['x']}")
        spec["xv"] = xs
    elif kind == "donut":
        if len(series) != 1:
            raise ValueError("도넛 차트는 계열이 하나여야 합니다. 여러 계열은 stacked 나 bar 로 그리세요.")
        values = series[0]["values"]
        if any(v is not None and v < 0 for v in values):
            raise ValueError(f"도넛 차트의 값은 0 이상이어야 합니다: {series[0]['name']}")
        spec["x"], series[0]["values"], folded = fold(labels, [v or 0 for v in values])
        if folded:
            spec["folded"] = folded
    return spec


def table_html(result: dict) -> str:
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in result["columns"])
    body = []
    for row in result["rows"]:
        cells = []
        for v in row:
            numeric = isinstance(v, (int, float)) and not isinstance(v, bool)
            text = "" if v is None else (f"{v:,}" if numeric else str(v))
            cells.append(f"<td class='n'>{text}</td>" if numeric else f"<td>{html.escape(text)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    note = "<p class='muted'>행이 많아 일부만 표시했습니다.</p>" if result["truncated"] else ""
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>{note}"


def static_text(name: str) -> str:
    return resources.files("askdb").joinpath("static", name).read_text(encoding="utf-8")


def assets() -> dict[str, str]:
    """What a page of its own inlines to draw charts as the app does: the look's properties (auto), chart.css,
    look.js and chart.js."""
    return {"__LOOKCSS__": look.page_css("auto"), "__CHARTCSS__": static_text("chart.css"),
            "__LOOKJS__": static_text("look.js"), "__CHARTJS__": static_text("chart.js")}


def write_report(project: Project, question: str, answer) -> Path:
    # "<" is escaped so data can never close the script element.
    spec_json = json.dumps(answer.chart, ensure_ascii=False).replace("<", "\\u003c")
    assumptions = "".join(f"<li>{html.escape(a)}</li>" for a in answer.assumptions)
    now = dt.datetime.now()
    parts = {
        "__TITLE__": html.escape(question[:80]),
        "__QUESTION__": html.escape(question),
        "__WHEN__": now.strftime("%Y-%m-%d %H:%M"),
        "__ANSWER__": md.to_html(answer.text, keywords=True),  # model and auto keyword marks
        "__ASSUMPTIONS__": f"<h2>가정</h2><ul>{assumptions}</ul>" if assumptions else "",
        "__TABLE__": table_html(answer.result),
        "__SQL__": codecolor.render("sql", answer.sql),
        "__CODECSS__": codecolor.CSS + keywords.CSS,  # the answer's keyword marks, light and print colours
        "__DIAGRAMCSS__": diagram_svg.page_css() + schedule_svg.page_css(),
        "__SPEC__": spec_json,
        **assets(),
    }
    page = re.sub("|".join(parts), lambda m: parts[m.group()], PAGE)  # single pass
    project.artifacts.mkdir(parents=True, exist_ok=True)
    path = project.artifacts / f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}.html"
    path.write_text(page, encoding="utf-8", newline="\n")
    return path
