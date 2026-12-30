"""Fulfil a conversation's explicit choices, independently of automatic figure ranking.

Reuse the bounded extractors and renderers of visual_plan. Each requested kind gets a
visible, validated figure or a reason. Never turn an unrelated number into a measurement.
"""
from __future__ import annotations

import itertools
import json
import math
import re

from . import diagram_svg, md, visual_plan as vp, visuals

_NEEDS = {
    "bar": "두 항목 이상의 이름과 수치가 필요합니다.",
    "line": "순서가 있는 두 개 이상의 측정값이 필요합니다.",
    "area": "순서가 있고 0 이상인 두 개 이상의 측정값이 필요합니다.",
    "stacked": "항목별로 같은 단위의 음수가 아닌 수치 열이 두 개 이상 필요합니다.",
    "scatter": "서로 대응하는 수치 쌍이 두 개 이상 필요합니다.",
    "donut": "항목별로 0 이상인 값이 필요하고 백분율의 합은 100%여야 합니다.",
    "histogram": "서로 다른 측정값을 두 개 이상 알려 주세요.",
    "kpi": "표에 측정값이 하나 이상 필요합니다.",
    "chart": "비교할 항목과 같은 단위의 측정값을 두 개 이상 알려 주세요.",
    "table": "표로 정리할 항목이나 설명이 필요합니다.",
    "flow": "순서가 있는 단계나 연결 관계가 필요합니다.",
    "tree": "상위 항목과 하위 항목이 필요합니다.",
    "sequence": "누가 누구에게 어떤 메시지를 보냈는지 알려 주세요.",
    "state": "현재 상태와 다음 상태를 알려 주세요.",
    "er": "두 개체와 연결 키 또는 관계가 필요합니다.",
    "mindmap": "중심 주제와 관련 항목이 필요합니다.",
    "timeline": "시점이 다른 두 사건 이상의 날짜와 내용이 필요합니다.",
    "wave": "시간 순서에 따른 신호별 값이 필요합니다.",
}


def _included(blocks, result, chart, required):
    """Only visible top-level Markdown, never an arbitrary code sample or a malformed fence."""
    found = {}
    charts = []
    count = 0
    for block in blocks:
        if block["type"] == "table" and block.get("rows"):
            found["table"] = "answer"
        if block["type"] == "code" and block.get("lang") in ("chart", "kpi"):
            spec = parse_fence(block["lang"], block["text"])
            if spec is not None:
                if block["lang"] == "kpi":
                    found["kpi"] = "answer"
                else:
                    found["chart"] = found[spec["type"]] = "answer"
                    charts.append(spec)
            continue
        if block["type"] != "code" or block.get("lang") not in vp.DRAWN or count >= visuals.MAX_FENCES:
            continue
        count += 1
        lang = block["lang"]
        try:
            scene, record = diagram_svg.checked_scene(lang, block["text"])
        except Exception:  # An unreadable fence is not evidence. A detector may still recover it.
            continue
        if record.get("state") == "unfixed":
            continue
        kind = scene.kind
        if kind == "box":
            # A diagram block can describe a chain or a hierarchy. Use a branching
            # source to distinguish it from a linear process.
            edges = re.findall(r"(?m)^\s*([\w.-]+)\s*->\s*", block["text"])
            kind = "tree" if "flow" not in required or not edges or len(edges) != len(set(edges)) else "flow"
        if kind in _NEEDS:
            found[kind] = "answer"
    if result and result["rows"]:
        if len(result["columns"]) > 1 or len(result["rows"]) > 1:
            found.setdefault("table", "sql")
    direct = _valid_chart(chart)
    if direct:
        # The page draws entry.chart independently of the SQL table.
        found.setdefault("chart", "sql")
        found.setdefault(direct["type"], "sql")
    return found, direct, charts


def _outline(ctx, blocks):
    """Prefer a real hierarchy. Otherwise use the answer's headings, list or paragraphs as a reading outline."""
    heading = ""
    groups = []
    pieces = []
    headings = []
    for b in blocks:
        if b["type"] == "heading":
            heading = md.plain(b["text"]).strip()
            headings.append({"text": heading, "level": b["level"]})
        elif b["type"] == "list" and b["items"]:
            items = [{"level": i["level"], "text": md.plain(i["text"]).strip()}
                     for i in b["items"][:vp.MAX_LINES] if i["text"].strip()]
            if items:
                groups.append((items, heading))
                pieces.extend(i["text"] for i in items)
        elif b["type"] == "paragraph":
            pieces.extend(md.plain(line).strip() for line in re.split(r"(?<=[.?!。])\s+|\n", b["text"]) if line.strip())
    root = ctx.cap("답변 구성", "Answer outline")
    if groups:
        items, title = max(groups, key=lambda group: (any(i["level"] for i in group[0]), len(group[0])))
        if len(items) >= 2:
            single = sum(i["level"] == 0 for i in items) == 1
            return items, None if single else title or root
    if len(headings) >= 2:
        level = min(i["level"] for i in headings)
        for item in headings:
            item["level"] -= level
        return headings, None if sum(i["level"] == 0 for i in headings) == 1 else root
    return [{"text": t, "level": 0} for t in pieces[:vp.MAX_LINES] if t], heading or root


def _summary(ctx, items, result):
    if result and len(result["columns"]) == len(result["rows"]) == 1 and result["rows"][0]:
        columns, rows, where = [str(result["columns"][0])], [[vp._cellout(result["rows"][0][0])]], vp._where("sql")
    elif len(items) >= 2:
        columns = [ctx.cap("순번", "No."), ctx.cap("항목", "Item")]
        rows = [[i + 1, vp._cellout(it["text"])] for i, it in enumerate(items[:30])]
        where = vp._where("text")
    else:
        return None
    table = {"columns": columns, "rows": rows, "bars": [], "spark": []}
    return vp.cand(ctx, "matrix", where, ctx.cap("요약 표", "Summary table"), {"table": table},
                   0, f"답변의 항목 {len(rows)}개를 표로 정리")


def _kind(c):
    if c["kind"] == "diagram":
        return "mindmap" if c["lang"] == "mindmap" else c["type"]
    return c["kind"]


_CHARTS = frozenset((*vp.chart_layer.KINDS, "histogram"))


def _finite(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _label(value):
    return _finite(value) or isinstance(value, str) and bool(value.strip())


def _valid_chart(raw):
    """Match the UI's chart fence validation before counting a figure as already visible."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("type") or raw.get("kind")
    x, series = raw.get("x"), raw.get("series")
    if not (isinstance(kind, str) and kind in vp.chart_layer.KINDS and isinstance(x, list) and 1 <= len(x) <= vp.MAX_ROWS
            and all(isinstance(v, str) or _finite(v) for v in x) and isinstance(series, list)
            and 1 <= len(series) <= vp.chart_layer.SERIES_MAX):
        return None
    chart = {"type": kind, "x": x, "series": [], "title": str(raw.get("title") or ""),
             "xname": str(raw.get("xname") or "")}
    for item in series:
        if not isinstance(item, dict):
            return None
        values = item.get("values")
        if (not isinstance(values, list) or len(values) != len(x)
                or not all(v is None or _finite(v) for v in values)
                or not any(v is not None for v in values)):
            return None
        chart["series"].append({"name": str(item.get("name") or ""), "values": values})
    if kind == "scatter":
        xv = raw.get("xv")
        if "xv" not in raw:
            decimal = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
            if any(isinstance(v, str) and not decimal.fullmatch(v.strip()) for v in x):
                return None
            try:
                xv = [float(v) for v in x]
            except (ValueError, OverflowError):
                return None
        if not isinstance(xv, list) or len(xv) != len(x) or not all(_finite(v) for v in xv):
            return None
        chart["xv"] = xv
    if kind == "donut" and (len(series) != 1 or any(v is not None and v < 0 for v in values)
                            or not any(v is not None and v > 0 for v in values)):
        return None
    if kind == "stacked" and len(series) < 2:
        return None
    if raw.get("folded"):
        chart["folded"] = True
    return chart


def parse_fence(lang: str, text: str) -> dict | None:
    """Read a visible chart or KPI from an answer or exported report. Reject malformed code samples."""
    if lang not in ("chart", "kpi") or not isinstance(text, str) or len(text) > 128 * 1024:
        return None
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if lang == "chart":
        return _valid_chart(raw)
    if isinstance(raw, dict) and _label(raw.get("label")) and _label(raw.get("value")):
        return {"label": raw["label"], "value": raw["value"]}
    return None


def _chart_table(spec, source):
    """Reuse the raw observations, never a folded 'other' slice or an inferred x measurement."""
    if spec.get("folded"):
        return None
    names = [spec["xname"] or "항목"] + [s["name"] or f"계열 {i + 1}" for i, s in enumerate(spec["series"])]
    if any(vp._secret(n) or len(n) > 200 for n in names):
        return None
    cols = [spec.get("xv", spec["x"])] + [s["values"] for s in spec["series"]]
    tab = vp.Tab(names, list(zip(*cols)), source)
    if spec["type"] != "scatter" and tab.cols[0].kind == "number":
        tab.cols[0].kind = "category"
    return tab


def _chart_choices(ctx, tab, needed):
    """Each requested chart gets a suitable set of columns from the same observations."""
    measures = [c for c in tab.cols if c.kind == "number"]
    for col in measures:
        if col.unit and not vp._header_unit(col.name):
            col.name = f"{col.name} ({col.unit})"
    if not measures:
        return
    labels = [c for c in tab.cols if c.kind in ("time", "ordinal", "category", "index") and c.distinct == tab.R]
    axis = next((c for c in labels if c.kind == "time"), labels[0] if labels else None)
    x = vp._label_strings(tab, axis) if axis else [str(i + 1) for i in range(tab.R)]
    name = axis.name if axis else ctx.cap("행 순서", "Row")
    order = (vp._sorted_time(x) if axis and axis.kind == "time" else None) or list(range(tab.R))

    def figure(kind, spec, title):
        return vp.cand(ctx, kind, tab.src, title + vp._suffix(ctx, tab), {"spec": spec}, 0,
                       f"{tab.R}행 → {vp.MADE[kind]}", sig=vp._sig(spec))

    if "kpi" in needed:
        # Cite actual cells, not a new unlabelled sum/average over possibly unrelated rows.
        i = next(i for i in reversed(order) if any(c.nums[i] is not None for c in measures))
        tiles = [{"label": c.name, "value": vp._shown(tab.rows[i][c.idx])}
                 for c in measures if c.nums[i] is not None][:6]
        caption = ctx.cap("핵심 수치", "Key figures") + (" · " + vp._whole(x[i]) if tab.R > 1 else "")
        yield vp.cand(ctx, "kpi", tab.src, caption, {"tiles": tiles}, 0, "원본 행의 핵심 수치")
    measures = [c for c in measures if sum(v is not None for v in c.nums) >= 2]
    if not measures:
        return
    if "scatter" in needed:
        for a, b in itertools.combinations(measures, 2):
            pairs = [(v, w) for v, w in zip(a.nums, b.nums) if v is not None and w is not None]
            if len(pairs) >= 2:
                xv, yv = map(list, zip(*pairs))
                spec = vp._spec("scatter", "", [vp.fmt(v) for v in xv], [{"name": b.name, "values": yv}], a.name, xv=xv)
                yield figure("scatter", spec, f"{a.name} × {b.name}")
                break
    if "histogram" in needed:
        for c in measures:
            values = [v for v in c.nums if v is not None]
            histogram = vp._histogram(values)
            if histogram:
                bins, counts = histogram
                spec = vp._spec("bar", "", bins, [{"name": ctx.cap("건수", "Count"), "values": counts}], c.name)
                yield figure("histogram", spec, ctx.cap(f"{c.name} 분포 ({len(values)}건)", f"{c.name} distribution"))
                break
    total = re.compile(r"^(합계|총계|전체|총합|total|sum)(?:$|[ (])", re.I)
    if "donut" in needed and axis and not tab.cut and not any(total.match(n) for n in x):
        primary = measures[0]
        vals = primary.nums
        if all(v is not None and v >= 0 for v in vals) and 0 < sum(vals) < math.inf and (
                primary.unit != "%" or 99 <= sum(vals) <= 101):
            labels, values, folded = vp.chart_layer.fold(x, vals)
            spec = vp._spec("donut", "", [vp._whole(s) for s in labels],
                            [{"name": primary.name, "values": values}], name, folded=folded or None)
            yield figure("donut", spec, ctx.cap(f"{primary.name} 구성", f"{primary.name} share"))
    if "chart" in needed:
        needed = needed | {"line" if axis and axis.kind == "time" else "bar"}
    for kind in ("bar", "line", "area", "stacked"):
        if kind not in needed:
            continue
        eligible = measures
        if kind in ("area", "stacked"):
            eligible = [c for c in measures if all(v is None or v >= 0 for v in c.nums)]
        if not eligible:
            continue
        group = [c for c in vp._groups(eligible)[0] if c.unit == eligible[0].unit]
        if kind == "stacked":
            group = []
            for unit in dict.fromkeys(c.unit for c in eligible):
                same = [c for c in eligible if c.unit == unit and None not in c.nums]
                parts = vp._total_split(same, order) if len(same) >= 3 else None
                parts = parts or [c for c in same if not total.match(c.name)]
                if not 2 <= len(parts) <= vp.chart_layer.SERIES_MAX:
                    continue
                if unit == "%" and any(not 99 <= sum(v) <= 101 for v in zip(*(c.nums for c in parts))):
                    continue
                group = parts
                break
            if not group:
                continue
        labels = [vp._whole(x[i]) for i in order]
        series = [{"name": c.name, "values": [c.nums[i] for i in order]} for c in group]
        spec = vp._spec(kind, "", labels, series, name)
        yield figure(kind, spec, f"{vp.MADE[kind]} · {', '.join(c.name for c in group)}")


def _preview(ctx, tab):
    """A table in a question or chart is not yet a visible answer table."""
    if not tab.R:
        return None
    rows = [[vp._cellout(v) for v in row[:vp.MAX_COLUMNS]] for row in tab.rows[:30]]
    table = {"columns": tab.columns, "rows": rows, "bars": [], "spark": []}
    title = tab.src["label"]
    if len(rows) < tab.total:
        title += ctx.cap(f" · 앞 {len(rows)}행", f" · first {len(rows)} rows")
    return vp.cand(ctx, "matrix", tab.src, title, {"table": table}, 0, f"원자료 {len(rows)}행")


def _table_diagrams(ctx, blocks, missing, *, question=False):
    """Read labelled logs, retaining their original row order and source."""
    tables = []
    if ctx.result and not question:
        tables.append((vp._where("sql"), ctx.result["columns"], ctx.result["rows"]))
    for n, block in enumerate(b for b in blocks if b["type"] == "table"):
        if n >= vp.MAX_TABLES:
            break
        source = vp._where("md_table", n)
        if question:
            source = {**source, "label": f"질문에 붙인 표 {n + 1}"}
        tables.append((source, block["head"], block["rows"]))
    for source, columns, rows in tables:
        if not missing or ctx.over():
            break
        sql = source["from"] == "sql"
        if not sql:
            columns = [md.plain(c).strip() for c in columns]
        if any(vp._secret(c) for c in columns):
            continue
        if question and any(row and vp._secret(md.plain(row[0])) for row in rows[:vp.MAX_ROWS]):
            continue
        names = [re.sub(r"[ _-]", "", str(c).lower()) for c in columns[:vp.MAX_COLUMNS]]
        if not sql:
            rows = [[vp._SOURCE_SUFFIX.sub("", md.plain(c).strip()).strip() for c in row] for row in rows]
        if "wave" in missing and 2 <= len(rows) <= 64 and len(columns) <= 65:
            data = [[str(value).strip() for value in row] for row in rows if isinstance(row, (list, tuple))]
            wave = vp._wave_fig(ctx, list(map(str, columns)), data, 0) if len(data) == len(rows) else None
            if wave:
                wave["source"] = source
                yield wave
        if missing.intersection(_CHARTS | {"chart", "kpi", "table", "timeline", "flow"}):
            tab = vp.Tab(columns, rows, source, sql and bool(ctx.result.get("truncated")))
            if question and "table" in missing:
                yield _preview(ctx, tab)
            if question and missing.intersection(("timeline", "flow")):
                yield vp._text_table(ctx, tab)
            if missing.intersection(_CHARTS | {"chart", "kpi"}):
                yield from _chart_choices(ctx, tab, missing)
        if not missing.intersection(("state", "sequence")):
            continue

        def index(*labels):
            return next((i for i, name in enumerate(names) if name in labels), None)

        for kind, first, last, detail, detector in (
            ("state", index("상태", "state", "현재상태", "이전상태", "출발상태", "currentstate", "fromstate"),
             index("다음상태", "전이후상태", "목표상태", "nextstate", "tostate"),
             index("이벤트", "전이조건", "조건", "입력", "event", "trigger"), vp.d_state),
            ("sequence", index("송신", "송신자", "발신", "발신자", "sender", "source"),
             index("수신", "수신자", "receiver", "destination"),
             index("메시지", "내용", "명령", "message", "command"), vp.d_sequence),
        ):
            if kind not in missing or first is None or last is None or (kind == "sequence" and detail is None):
                continue
            lines = []
            for row in rows[:vp.MAX_LINES]:
                if not isinstance(row, (list, tuple)):
                    continue
                def cell(i):
                    if i is None or i >= len(row) or vp._empty(row[i]):
                        return ""
                    return md.plain(str(row[i])).strip()
                a, b, label = cell(first), cell(last), cell(detail)
                if not a or not b or (kind == "sequence" and not label):
                    continue
                if kind == "state":
                    lines.append((len(lines), "상태 전이"))
                lines.append((len(lines), f"{a} → {b}" + (f": {label}" if label else "")))
            fig = detector(ctx, lines).fig
            if fig:
                fig["source"] = source
                yield fig


def _supplement(ctx, direct, charts, missing):
    """Fill gaps from structured data only. Neither question prose nor example code is an observation."""
    if direct or charts:
        for i, spec in enumerate(([direct] if direct else []) + charts):
            if not missing.intersection(_CHARTS | {"chart", "kpi", "table"}) or ctx.over():
                break
            source = vp._where("sql") if spec is direct else {**vp._where("text", i), "label": "답의 차트"}
            tab = _chart_table(spec, source)
            if tab:
                if "table" in missing:
                    yield _preview(ctx, tab)
                yield from _chart_choices(ctx, tab, missing)
    if not missing or not ctx.question or ctx.over():
        return
    blocks = md.blocks(md.unmarked(ctx.question[:vp.MAX_TEXT]))
    yield from _table_diagrams(ctx, blocks, missing, question=True)
    for n, block in enumerate(b for b in blocks if b["type"] == "list"):
        if n >= vp.MAX_LISTS or not missing.intersection(_CHARTS | {"chart", "kpi", "table"}) or ctx.over():
            break
        items = block["items"]
        if not items or len(items) > vp.MAX_ROWS or any(item["level"] for item in items):
            continue
        pairs = vp._label_values([item["text"] for item in items])
        if not pairs or len({k for k, _ in pairs}) != len(pairs) or any(vp._secret(k) for k, _ in pairs):
            continue
        tab = vp._list_tab(ctx, pairs, n)
        if tab:
            tab.src["label"] = f"질문의 목록 {n + 1}"
            if "table" in missing:
                yield _preview(ctx, tab)
            yield from _chart_choices(ctx, tab, missing)


def _extra(ctx, blocks, missing, direct, charts):
    """The same lines may legitimately describe both a sequence and a process."""
    if missing & {"tree", "mindmap", "table"}:
        items, root = _outline(ctx, blocks)
        if "table" in missing:
            yield _summary(ctx, items, ctx.result)
        for key in ("tree", "mindmap"):
            if key in missing and items:
                fig, _ = vp._tree_fig(ctx, items, root, 0, key == "mindmap")
                yield fig
    yield from _table_diagrams(ctx, blocks, missing)
    for tab in ctx.list_tables:
        if not missing.intersection(_CHARTS | {"kpi", "chart"}) or ctx.over():
            break
        yield from _chart_choices(ctx, tab, missing)
    lines = vp.prose_lines(ctx.text)
    for key, detector in (("flow", vp.d_procedure), ("flow", vp.d_chain), ("sequence", vp.d_sequence),
                          ("state", vp.d_state), ("er", vp.d_er), ("timeline", vp.d_timeline)):
        if key in missing and not ctx.over():
            yield detector(ctx, lines).fig
    yield from _supplement(ctx, direct, charts, missing)


def failed(required, level, reason):
    return {"v": vp.VERSION, "level": level, "forced": False, "ms": 0.0, "figures": [], "decisions": [],
            "requests": [{"type": key, "status": "missing", "reason": reason} for key in required]}


def finish(ctx, sources, required, level, forced, notes):
    blocks = md.blocks(ctx.text)
    included, direct, charts = _included(blocks, ctx.result, ctx.chart, required)
    missing = set(required).difference(included)
    best = {}
    for src in sources:
        for c in src.cands:
            key = _kind(c)
            if key not in missing:
                continue
            c["_score"] = vp._score(c, ctx, True)
            if key not in best or best[key]["_score"] < c["_score"]:
                best[key] = c
    missing.difference_update(best)
    for c in _extra(ctx, blocks, missing, direct, charts):
        if not c:
            continue
        c["_score"] = vp._score(c, ctx, True)
        keys = ("chart", c["type"]) if c["kind"] == "chart" else (_kind(c),)
        for key in keys:
            if key in missing:
                best[key] = c
                missing.remove(key)
    # A specifically requested chart also fulfils “automatic chart” without duplicating the figure.
    explicit = next((best[k] for k in required if k in _CHARTS and k in best), None)
    if not explicit and "chart" not in best:
        explicit = best.get("kpi")
    if explicit and "chart" in required and "chart" not in included:
        best["chart"] = explicit
    decisions, figures, requests = list(notes), [], []
    for key in required:
        request = {"type": key, "status": "missing", "reason": _NEEDS[key]}
        if key in included:
            request.update(status="included", source=included[key], reason="")
        elif key in best:
            c = best[key]
            if key == "chart" and explicit:
                requests.append({"type": "chart", "status": "added", "reason": ""})
                continue
            figures.append(vp._public(c))
            request.update(status="added", reason="")
            decisions.append({"what": c["source"]["label"], "made": vp.MADE[c["type"]] if key != "mindmap" else "마인드맵",
                              "why": c["_why"]})
        elif ctx.late:
            request["reason"] = "시각화 분석 시간이 초과됐습니다. 관련 부분을 짧게 나눠 주세요."
        requests.append(request)
    plan = {"v": vp.VERSION, "level": level, "figures": figures, "decisions": decisions[:vp.MAX_DECISIONS],
            "requests": requests, "ms": round((vp._now() - ctx.t0) * 1000, 1), "forced": bool(forced)}
    vp._fit_size(plan)
    return plan
