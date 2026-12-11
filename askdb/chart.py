"""Self-contained HTML report: answer, SVG chart, table, SQL. No external requests."""
from __future__ import annotations

import datetime as dt
import html
import json
import uuid
from pathlib import Path

from .config import Project

PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>__TITLE__</title>
<style>
:root{color-scheme:light;--bg:#fff;--ink:#191919;--ink2:#666;--grid:#e6e6e6;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#6a4ce2;--s8:#ec4647}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#efefef;--ink2:#9c9c9c;--grid:#333;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#9887ef;--s8:#eb6263}}
body{background:var(--bg);color:var(--ink);font:15px/1.6 system-ui,sans-serif;max-width:900px;margin:32px auto;padding:0 16px}
h1{font-size:20px}h2{font-size:15px;margin-top:28px}.muted{color:var(--ink2);font-size:13px}
.legend span{display:inline-block;margin-right:14px;font-size:13px}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
svg text{fill:var(--ink2);font-size:11px}#tip{position:fixed;pointer-events:none;background:var(--bg);border:1px solid var(--grid);border-radius:6px;padding:6px 9px;font-size:12px;display:none;white-space:pre}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:13px}th,td{border-bottom:1px solid var(--grid);padding:5px 10px;text-align:left}
td.n{text-align:right;font-variant-numeric:tabular-nums}pre{background:color-mix(in srgb,var(--grid) 40%,transparent);padding:12px;border-radius:8px;overflow-x:auto;font-size:12px}
</style></head><body>
<h1>__QUESTION__</h1><p class="muted">__WHEN__</p><p>__ANSWER__</p>__ASSUMPTIONS__
<div id="chart"></div><div id="tip"></div>
<h2>표</h2><div class="scroll">__TABLE__</div>
<h2>SQL</h2><pre>__SQL__</pre>
<script>
const spec = __SPEC__;
(function () {
  if (!spec) return;
  const NS = "http://www.w3.org/2000/svg", W = 880, H = 340, L = 64, R = 12, T = 12, B = 40;
  const root = document.getElementById("chart"), tip = document.getElementById("tip");
  const make = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]); parent && parent.appendChild(e); return e; };
  const title = document.createElement("h2"); title.textContent = spec.title; root.appendChild(title);
  if (spec.series.length > 1) {
    const legend = document.createElement("div"); legend.className = "legend";
    spec.series.forEach((s, i) => { const item = document.createElement("span"), sw = document.createElement("i");
      sw.style.background = `var(--s${i + 1})`; item.append(sw, s.name); legend.appendChild(item); });
    root.appendChild(legend);
  }
  const svg = make("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img", "aria-label": spec.title }, root);
  const values = spec.series.flatMap(s => s.values).filter(v => v !== null);
  let lo = Math.min(0, ...values), hi = Math.max(0, ...values); if (hi === lo) hi = lo + 1;
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const y = v => T + (H - T - B) * (hi - v) / (hi - lo), n = spec.x.length, band = (W - L - R) / n;
  const x = i => L + band * (i + .5);
  const short = v => new Intl.NumberFormat("en", { notation: Math.abs(v) >= 1e4 ? "compact" : "standard" }).format(v);
  for (let k = 0; lo + k * step <= hi + step / 2; k++) { const v = lo + k * step;
    make("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "var(--grid)" }, svg);
    make("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = short(v); }
  const every = Math.ceil(n / 10);
  spec.x.forEach((label, i) => { if (i % every === 0)
    make("text", { x: x(i), y: H - B + 18, "text-anchor": "middle" }, svg).textContent = label.slice(0, 14); });
  const count = spec.series.length;
  spec.series.forEach((s, k) => {
    const color = `var(--s${k + 1})`;
    if (spec.type === "bar") {
      const width = Math.max(1, Math.min(24, (band * .8 - 2 * (count - 1)) / count));
      s.values.forEach((v, i) => { if (v === null) return;
        const left = x(i) - (count * width + 2 * (count - 1)) / 2 + k * (width + 2);
        const base = y(0), end = y(v), h = Math.abs(base - end), r = Math.min(4, width / 2, h), d = v >= 0 ? 1 : -1;
        make("path", { fill: color, d: `M${left} ${base}V${end + d * r}Q${left} ${end} ${left + r} ${end}` +
          `H${left + width - r}Q${left + width} ${end} ${left + width} ${end + d * r}V${base}Z` }, svg); });
    } else {
      let d = "", pen = "M";
      s.values.forEach((v, i) => { if (v === null) { pen = "M"; return; } d += `${pen}${x(i)} ${y(v)}`; pen = "L"; });
      make("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round" }, svg);
      if (n <= 60) s.values.forEach((v, i) => v !== null &&
        make("circle", { cx: x(i), cy: y(v), r: 4, fill: color, stroke: "var(--bg)", "stroke-width": 2 }, svg));
    }
  });
  spec.x.forEach((label, i) => {
    const hit = make("rect", { x: L + band * i, y: T, width: band, height: H - T - B, fill: "transparent" }, svg);
    hit.addEventListener("mousemove", e => { tip.style.display = "block";
      tip.textContent = [label, ...spec.series.map(s => `${s.name}: ${s.values[i] === null ? "-" : s.values[i].toLocaleString()}`)].join("\\n");
      tip.style.left = Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8) + "px"; tip.style.top = e.clientY + 12 + "px"; });
    hit.addEventListener("mouseleave", () => tip.style.display = "none");
  });
})();
</script></body></html>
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


def write_report(project: Project, question: str, answer, chart: dict | None) -> Path:
    spec = chart_spec(answer.result, chart)
    # "<" is escaped so data can never close the script element.
    spec_json = json.dumps(spec, ensure_ascii=False).replace("<", "\\u003c")
    assumptions = "".join(f"<li>{html.escape(a)}</li>" for a in answer.assumptions)
    now = dt.datetime.now()
    parts = {
        "__TITLE__": html.escape(question[:80]),
        "__QUESTION__": html.escape(question),
        "__WHEN__": now.strftime("%Y-%m-%d %H:%M"),
        "__ANSWER__": html.escape(answer.text).replace("\n", "<br>"),
        "__ASSUMPTIONS__": f"<h2>가정</h2><ul>{assumptions}</ul>" if assumptions else "",
        "__TABLE__": table_html(answer.result),
        "__SQL__": html.escape(answer.sql),
        "__SPEC__": spec_json,
    }
    import re
    page = re.sub("|".join(parts), lambda m: parts[m.group()], PAGE)  # single pass
    project.artifacts.mkdir(parents=True, exist_ok=True)
    path = project.artifacts / f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}.html"
    path.write_text(page, encoding="utf-8")
    return path
