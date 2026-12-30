"""Build the report's visible views once, before saving, posting or exporting it."""
from __future__ import annotations

from collections import Counter
import re

from . import research_report as rr, visual_complete as vc, visual_plan as vp, visual_required, visuals
from .ingest import shown_name

_LABEL = {"doc": "문서", "sql": "조회", "web": "웹", "wiki": "위키", "file": "파일"}
_ORDER = ("kpi", "table", "chart", "bar", "line", "area", "stacked", "scatter", "donut", "histogram",
          "flow", "tree", "mindmap", "sequence", "state", "er", "timeline", "wave")


def _evidence(questions, findings, sources):
    """A finding may cite the same source repeatedly. Count unique ids, never snippets or retries."""
    kinds = {s["id"]: _LABEL.get(s["kind"], "기타") for s in sources}
    ids = [q["id"] for q in questions]
    items = [findings.get(q, {}).get("findings") or [] for q in ids]
    refs = [{s for item in group for s in item.get("sources") or [] if s in kinds} for group in items]
    labels = list(dict.fromkeys(kinds.values()))
    counts = [len(group) for group in items]
    distinct = list(map(len, refs))
    groups = [Counter(kinds[s] for s in group) for group in refs]
    series = {label: [g[label] for g in groups] for label in labels}
    table = {"columns": ["번호", "하위 질문", "발견 수", "인용 출처 수"],
             "rows": [[qid, shown_name(q.get("text") or "")[:64], n, m]
                      for qid, q, n, m in zip(ids, questions, counts, distinct)],
             "bars": [2, 3], "spark": []}
    views = {}
    times = sorted((found["at"], qid) for qid, found in findings.items()
                   if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", found.get("at") or ""))
    if len(times) >= 2:
        rows = [f"  {stamp[5:10]} {stamp[11:].replace(':', '시', 1).replace(':', '분')}초 : {qid}"
                for stamp, qid in times[:12]]
        views["timeline"] = vc.figure("timeline", "하위 질문별 조사 완료 시각" + (" · 처음 12건" if len(times) > 12 else ""),
                                       "조사 기록", lang="mermaid", text="timeline\n" + "\n".join(rows))
    if not ids:
        return views
    views["table"] = vc.figure("table", "하위 질문별 조사 결과", "조사 기록", table=table)
    views["kpi"] = vc.figure("kpi", "조사 규모", "조사 기록", tiles=[
        {"label": "하위 질문", "value": len(ids)}, {"label": "인용 출처", "value": len(kinds)},
        {"label": "수집한 발견", "value": sum(counts)}])
    views["chart"] = vc.chart("chart", "하위 질문별 조사 범위", "하위 질문", ids,
                              {"발견 수": counts, "인용 출처 수": distinct})
    views["bar"] = vc.chart("bar", "하위 질문별 발견 수", "하위 질문", ids, {"발견 수": counts})
    if len(ids) >= 2:
        seen = set()
        accumulated = []
        for group in refs:
            seen.update(group)
            accumulated.append(len(seen))
        views["line"] = vc.chart("line", "조사 계획 순서별 인용 출처 수", "하위 질문", ids, {"출처 수": distinct})
        views["area"] = vc.chart("area", "조사 계획 순서별 누적 출처 수 · 중복 제거", "하위 질문", ids,
                                 {"누적 출처 수": accumulated})
        views["scatter"] = vc.chart("scatter", "하위 질문별 출처 수와 발견 수", "출처 수", ids,
                                    {"발견 수": counts}, xv=distinct)
        if series and any(distinct):
            views["wave"] = vc.figure("wave", "하위 질문별 출처 포함 여부 · 계획 순서, 1은 인용", "조사 기록",
                                       lang="wave", text="\n".join(k + ": " + "".join("1" if n else "0" for n in v)
                                                                  for k, v in series.items()))
    if len(series) >= 2 and any(distinct):
        views["stacked"] = vc.chart("stacked", "질문별 인용 출처 구성", "하위 질문", ids, series)
    if kinds:
        total = Counter(kinds.values())
        views["donut"] = vc.chart("donut", "보고서 출처 구성 · 중복 제거", "출처 유형", labels,
                                  {"출처 수": [total[k] for k in labels]})
    freq = Counter(counts)
    views["histogram"] = vc.chart("histogram", "발견 건수별 하위 질문 분포", "발견 건수",
                                  [str(n) for n in sorted(freq)], {"질문 수": [freq[k] for k in sorted(freq)]})
    return views


def _extract(text, result, question, required):
    try:
        return vp.plan(text, result, None, question, "auto", {}, required=required)
    except Exception:
        # A malformed observation must not prevent publication of the other questions.
        return visual_required.failed(required, "auto", "")


def section(question, summary, bodies, questions, findings, sources, preferred=None):
    """Embedded Markdown travels with the report, including CLI, wiki, share and downloads."""
    selected = visuals.required_of({"visual_required": preferred})
    required = list(dict.fromkeys((*selected, *_ORDER, *visuals.REQUIRED_TYPES)))
    text = "\n\n".join([summary, *(f"## {title}\n\n{body}" for title, body in bodies)])
    # A standalone [S3] is a citation, never a branch of a mind map or a value in a series.
    text = re.sub(r"[ \t]*" + rr.CITATION.pattern + r"(?=[ \t]*(?:[.,;。|\n]|$))", "", text)
    plan = _extract(text, None, question, required)
    if questions:
        # Keep the question labels next to charts whose axes use q1, q2, etc.
        plan["figures"] = [f for f in plan["figures"] if f["kind"] != "table" or f["source"]["from"] != "text"]
    # Only the visible report can satisfy "included". Never count a hidden sub-question table.
    have = {r["type"] for r in plan["requests"] if r["status"] == "included"}
    have.update(vc.key_of(f) for f in plan["figures"])
    evidence = _evidence(questions, findings, sources)
    for q in questions:
        qid = q["id"]
        finding = findings.get(qid) or {}
        result = finding.get("result")
        if not re.fullmatch(r"q\d+", qid) or vp.result_is_secret(finding):
            continue
        # A sub-question may contain a measured table that was condensed into prose
        # by the writer. Use only its structured data, never a hidden prose outline.
        if not vp._valid_result(result) or result.get("truncated"):
            result = None
        detail = str(finding.get("text") or "")[:vp.MAX_TEXT]
        if not result and "|" not in detail:
            continue
        missing = [k for k in required if k not in have and k not in ("chart", "table")]
        if not missing:
            break
        extracted = _extract(detail if "|" in detail else "", result, "", missing)
        for f in extracted["figures"]:
            key, origin = vc.key_of(f), f["source"]["from"]
            if key not in missing or key in have or origin not in ("sql", "md_table"):
                continue
            label = "조회" if origin == "sql" else "자료 표"
            plan["figures"].append({**f, "caption": f"{qid} {label} · {f['caption']}"})
            have.add(key)
        # Preserve a sub-question's already rendered chart, including a single measured value.
        spec = visual_required._valid_chart(finding.get("chart")) if result else None
        if spec and spec["type"] in missing and spec["type"] not in have:
            title = shown_name(spec["title"] or spec["series"][0]["name"] or vp.MADE[spec["type"]])
            plan["figures"].append(vc.figure(spec["type"], f"{qid} 조회 · {title}", "조사 기록", spec=spec))
            have.add(spec["type"])
    plan = vc.fill(plan, text=text, question=question, required=required, research=evidence)
    # The report heading and each bold caption already label the charts.
    parts = []
    previous = None
    for f in plan["figures"]:
        group = ("먼저 선택한 시각화" if vc.key_of(f) in selected else
                 "구조와 흐름" if f["kind"] == "diagram" else
                 "수치 비교" if f["kind"] == "chart" else "핵심 수치와 표")
        if group != previous:
            parts.append("### " + group)
            previous = group
        if "spec" in f:
            f = {**f, "spec": {**f["spec"], "title": ""}}
        parts.append(vp.export_markdown({"visual_plan": {"figures": [f]}}))
    return "\n\n".join(parts)
