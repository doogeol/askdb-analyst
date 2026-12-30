"""Complete explicitly requested views locally, after topic-specific extraction.

Only measurements of the displayed answer (or the research ledger) are used here.
No second model call, fabricated domain observations or estimates of elapsed time.
"""
from __future__ import annotations

import collections
import itertools
import json
import re

from . import md, visual_plan as vp


def figure(kind, caption, source="답변 구성", **data):
    typ = {"mindmap": "tree", "table": "matrix"}.get(kind, kind)
    return vp._public({"kind": vp.KIND_OF.get(typ, "chart"), "type": typ, "caption": caption,
                       "category": vp.CATEGORY_OF[typ], "source": {**vp._where("text"), "label": source},
                       "_score": 1.0, **data})


def chart(kind, caption, axis, names, series, *, xv=None, source="본문 집계"):
    typ = "bar" if kind in ("histogram", "chart") else kind
    spec = vp._spec(typ, caption, names, [{"name": k, "values": v} for k, v in series.items()], axis, xv=xv)
    return figure(kind if kind != "chart" else typ, caption, source, spec=spec)


def _label(text, default):
    # Diagram DSL must never interpret an excerpt as an edge, markup or a directive.
    return " ".join(re.findall(r"[가-힣a-zA-Z0-9]+", text[:140]))[:18].strip() or default


def _prose(text):
    """Labels only come from public prose. Never sample code, table rows or sensitive fields."""
    from .ingest import redact

    text = vp._IMG.sub("", md.unmarked(text))
    blocks = md.blocks(text)
    parts = []
    for block in blocks:
        if block["type"] in ("paragraph", "heading"):
            parts.append(md.plain(block["text"]))
        elif block["type"] == "list":
            parts.extend(md.plain(it["text"]) for it in block["items"])
    out = []
    for line in parts:
        if vp._secret(line) or re.search(r"(?i)\b(?:token|bearer|passwd|secret|api[_ -]?key)\b", line):
            continue
        plain = redact(line)[0].strip()
        if plain:
            out.append(plain)
    return out


def _text_views(text, question, research):
    parts = _prose(text[:vp.MAX_TEXT]) or [""]
    question = " ".join(_prose(question[:2000]))
    answer = "보고서" if research else "답변"
    # Bound the number of plotted points without silently dropping later paragraphs.
    step = (len(parts) + 10) // 11
    segments = [question] + [" ".join(parts[i:i+step]) for i in range(0, len(parts), step)]
    names = ["질문"] + [f"{answer} {i}" for i in range(1, len(segments))]
    axis = f"질문과 {answer} 구간"
    words = [re.findall(r"\w+", v) for v in segments]
    lengths = [len(v) for v in segments]
    counts = [len(v) for v in words]
    sizes = collections.Counter(min(10, len(w)) for group in words for w in group)
    # A blank answer can still have a real zero-length interval.
    if not sizes:
        sizes[0] = 0
    tokens = collections.Counter(w for group in words for w in group if 2 <= len(w) <= 16 and w.isalpha())
    frequent = tokens.most_common(8)
    mixed = {"문자": [sum(c.isalpha() for c in v) for v in segments],
             "숫자": [sum(c.isdigit() for c in v) for v in segments]}
    mixed["공백·기호"] = [n - a - b for n, a, b in zip(lengths, *mixed.values())]
    views = {}
    if frequent:
        views["chart"] = chart("chart", f"질문·{answer}에 자주 나오는 단어", "단어",
                               [k for k, _ in frequent], {"등장 횟수": [v for _, v in frequent]})
    else:
        views["chart"] = chart("chart", f"{axis}별 줄 수", axis, names, {"줄": [len(v.splitlines()) for v in segments]})
    views["bar"] = chart("bar", f"{axis}별 단어 수", axis, names, {"단어": counts})
    views["line"] = chart("line", f"{axis}별 글자 수", axis, names, {"글자": lengths})
    views["area"] = chart("area", f"{axis}별 누적 단어 수", axis, names, {"누적 단어": list(itertools.accumulate(counts))})
    views["stacked"] = chart("stacked", f"{axis}별 글자 구성", axis, names, mixed)
    views["scatter"] = chart("scatter", f"{axis}의 단어 수와 글자 수", "단어 수", names, {"글자": lengths}, xv=counts)
    views["histogram"] = chart("histogram", f"질문·{answer} 단어 길이 분포", "글자 수",
                               ["10+" if k == 10 else str(k) for k in sorted(sizes)],
                               {"단어 수": [sizes[k] for k in sorted(sizes)]})
    if sum(lengths):
        views["donut"] = chart("donut", f"질문·{answer} 글자 구성", "종류", list(mixed),
                               {"글자": [sum(v) for v in mixed.values()]})
    else:
        views["donut"] = chart("donut", "대화 구성 항목", "항목", ["질문", answer], {"항목 수": [1, 1]})
    views["kpi"] = figure("kpi", f"{answer} 본문 집계",
                          tiles=[{"label": "단어 수", "value": sum(counts[1:])},
                                 {"label": "글자 수", "value": sum(lengths[1:])}])
    views["table"] = figure("table", f"{axis} 요약", table={
        "columns": ["구간", "단어 수", "글자 수"], "rows": [list(r) for r in zip(names, counts, lengths)],
        "bars": [1, 2], "spark": []})
    labels = [_label(s, name) for s, name in zip(segments, names)]
    first = labels[:5]
    nodes = [f"N{i}[{i+1} {label}]" for i, label in enumerate(first)]
    views["flow"] = figure("flow", f"질문에서 {answer}까지 읽는 순서", lang="mermaid",
                           text="flowchart TD\n  " + "\n  ".join(f"{a} --> {b}" for a, b in zip(nodes, nodes[1:])))
    views["tree"] = figure("tree", f"{answer} 구성", lang="diagram",
                           text=f"a: {answer}\nb: 질문 · {first[0]}\nc: 본문 · {first[1]}\na -> b\na -> c")
    views["mindmap"] = figure("mindmap", f"{answer} 주요 단어", lang="mindmap",
                              text=f"- {first[0]}\n" + "\n".join(f"  - {w}" for w in
                                    ([k for k, _ in frequent[:6]] or first[1:])))
    views["timeline"] = figure("timeline", f"질문과 {answer}의 전개 순서", lang="mermaid",
                               text="timeline\n" + "\n".join(f"  {i}단계 : {s}" for i, s in enumerate(first, 1)))
    views["wave"] = figure("wave", f"{axis}별 포함 여부 · 첫 칸은 질문, 1은 포함", lang="wave",
                           text="\n".join(k + ": " + "".join("1" if n else "0" for n in v) for k, v in mixed.items()))
    if research:
        seq = "  사용자->>조사: 질문\n  조사->>작성: 조사 결과\n  작성->>확인: 초안\n  확인-->>사용자: 보고서"
        states = "  [*] --> 조사\n  조사 --> 작성: 결과 정리\n  작성 --> 검토: 초안 생성\n  검토 --> 완료: 근거 확인"
        er = '  REPORT ||--o{ SECTION : "구성"\n  REPORT ||--o{ QUESTION : "조사"'
    else:
        seq = f"  사용자->>대화: {first[0]}\n  대화-->>사용자: {first[1]}"
        states = "  [*] --> 질문\n  질문 --> 답변: 요청 처리\n  답변 --> 표시: 시각화 생성"
        er = '  CHAT ||--o{ QUESTION : "포함"\n  QUESTION ||--o| ANSWER : "응답"'
    views["sequence"] = figure("sequence", f"{answer} 전달 순서", lang="mermaid", text="sequenceDiagram\n" + seq)
    views["state"] = figure("state", f"{answer} 생성 상태", lang="mermaid", text="stateDiagram-v2\n" + states)
    views["er"] = figure("er", f"{answer} 항목 간 관계", lang="mermaid", text="erDiagram\n" + er)
    if len(text) > vp.MAX_TEXT:
        for item in views.values():
            item["caption"] += " · 본문 앞 6만 자 기준"
    return views


def key_of(f):
    if f["kind"] == "table":
        return "table"
    return "mindmap" if f.get("lang") == "mindmap" else f["type"]


def fill(plan, *, text, question, required, research=None):
    """Keep source figures first. Reserve a compact, distinct view for every other selection."""
    if not required:
        return plan
    included = {r["type"]: r for r in plan["requests"] if r["status"] == "included"}
    picked = {}
    for f in plan["figures"]:
        key = key_of(f)
        if key in required and key not in picked:
            picked[key] = f
        elif "chart" in required and f["kind"] in ("chart", "kpi"):
            picked.setdefault("chart", f)
    # An automatic chart alongside a specific chart gets its own distinct overview.
    if "chart" in included and any(k in included for k in (*vp.chart_layer.KINDS, "histogram", "kpi")):
        included.pop("chart")
    keys = [k for k in required if k not in included]
    out = {**plan, "requests": [included.get(k, {"type": k, "status": "added", "reason": ""}) for k in required],
           "decisions": [d for d in plan["decisions"] if d.get("made")]}
    compact = None
    while True:
        if compact is None and any(k not in picked for k in keys):
            compact = _text_views(str(text or ""), str(question or ""), research is not None)
            if research:
                compact.update(research)
        out["figures"] = [picked[k] if k in picked else compact[k] for k in keys]
        if len(json.dumps(out, ensure_ascii=False, default=str).encode()) <= vp.MAX_PLAN_BYTES or not picked:
            return out
        # Keep the remaining original charts intact when one very large table consumed the budget.
        del picked[max(picked, key=lambda k: len(json.dumps(picked[k], ensure_ascii=False, default=str).encode()))]
