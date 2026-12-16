"""Self-contained HTML report: answer, SVG chart, table, SQL. No external requests."""
from __future__ import annotations

import datetime as dt
import html
import json
import uuid
from importlib import resources
from pathlib import Path

from . import codecolor, keywords, md
from .config import Project

PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>__TITLE__</title>
<style>
:root{color-scheme:light;--bg:#FFFFFF;--ink:#16181D;--ink2:#5A6070;--grid:#E7E7E7;--axis:#C2C2C2;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#6a4ce2;--s8:#ec4647}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#ECEDEF;--ink2:#A3A8B3;--grid:#303030;--axis:#474747;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#9887ef;--s8:#eb6263}}
body{background:var(--bg);color:var(--ink);font:15px/1.6 system-ui,sans-serif;word-break:keep-all;overflow-wrap:break-word;max-width:900px;margin:32px auto;padding:0 16px}
h1{font-size:20px}h2{font-size:15px;margin-top:28px}.muted{color:var(--ink2);font-size:13px}
.legend span{display:inline-block;margin-right:14px;font-size:13px}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
svg text{fill:var(--ink2);font-size:12px;font-variant-numeric:tabular-nums}svg text.v{fill:var(--ink);font-weight:600}
figure{margin:0}.chart-title{font-size:15px;font-weight:700;margin:28px 0 8px}#tip{position:fixed;pointer-events:none;background:var(--bg);border:1px solid var(--grid);border-radius:6px;padding:6px 9px;font-size:12px;display:none;white-space:pre}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid var(--grid);padding:5px 10px;text-align:left}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}td.c,th.c{text-align:center}pre{background:color-mix(in srgb,var(--grid) 40%,transparent);padding:12px;border-radius:8px;overflow-x:auto;font-size:12px}
.md h1,.md h2{font-size:17px;margin:20px 0 8px}.md h3,.md h4{font-size:15px;margin:16px 0 6px}.md p,.md ul,.md ol{margin:12px 0}.md ul,.md ol{padding-left:20px}
.md blockquote{margin:12px 0;padding-left:12px;border-left:3px solid var(--grid);color:var(--ink2)}.md hr{border:0;border-top:1px solid var(--grid)}
code{font-size:12.5px;background:color-mix(in srgb,var(--grid) 40%,transparent);border-radius:4px;padding:1px 4px}pre code{font-size:inherit;background:none;padding:0}
__CODECSS__</style></head><body>
<h1>__QUESTION__</h1><p class="muted">__WHEN__</p><div class="md">__ANSWER__</div>__ASSUMPTIONS__
<figure id="chart"></figure><div id="tip"></div>
<h2>표</h2><div class="scroll">__TABLE__</div>
<h2>SQL</h2><pre><code>__SQL__</code></pre>
<script>__CHARTJS__
drawChart(document.getElementById("chart"), document.getElementById("tip"), __SPEC__);</script></body></html>
"""


def chart_spec(result: dict, chart: dict | None) -> dict | None:
    if not chart or not result["rows"]:
        return None
    columns = result["columns"]
    wanted = [chart["x"], *chart["y"]]
    missing = [c for c in wanted if c not in columns]
    if missing:
        raise ValueError(f"차트 컬럼이 결과에 없습니다: {missing} (결과 컬럼: {columns})")
    if not 1 <= len(chart["y"]) <= 8:
        raise ValueError("차트 계열은 1~8개여야 합니다.")
    rows = result["rows"][:500]
    series = []
    for name in chart["y"]:
        i = columns.index(name)
        values = [r[i] for r in rows]
        if any(v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))) for v in values):
            raise ValueError(f"차트 y 컬럼은 숫자여야 합니다: {name}")
        series.append({"name": name, "values": values})
    x = columns.index(chart["x"])
    return {"type": "line" if chart.get("type") == "line" else "bar", "title": str(chart.get("title", "")),
            "x": [str(r[x]) for r in rows], "series": series}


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
        "__SPEC__": spec_json,
        "__CHARTJS__": resources.files("askdb").joinpath("static", "chart.js").read_text(encoding="utf-8"),
    }
    import re
    page = re.sub("|".join(parts), lambda m: parts[m.group()], PAGE)  # single pass
    project.artifacts.mkdir(parents=True, exist_ok=True)
    path = project.artifacts / f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}.html"
    path.write_text(page, encoding="utf-8", newline="\n")
    return path
