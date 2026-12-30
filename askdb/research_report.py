"""딥리서치: writing the report from the evidence ledger, and checking it.

The report is written map-reduce, so that no prompt is longer than `window_chars()`: the findings
are condensed in chunks when they do not fit, an outline is asked for first, then each section with
only the findings and evidence it needs, then the summary. The tables (주요 발견, 출처 목록) and the
methods section are made here from the stored data, never by the model. `verify` checks every [S#]
against the ledger and every quoted phrase against the stored evidence.

The prompt texts are pinned by tests/test_research_prompts.py.
"""
from __future__ import annotations

import datetime as dt
import os
import re
from urllib.parse import urlsplit

from .research_plan import CLOSE, GUARD, OPEN, SCOPES, TOOL_LINE, extract_json, guard, one_line

WINDOW_CHARS = 40_000  # characters of one prompt; a seam the long-context work can replace (`window_chars`)
MIN_SECTIONS, MAX_SECTIONS = 2, 8
KEY_FINDINGS = 10
SNIPPET_SHOWN = 160  # characters of a source's snippet in the source list
NEEDS_CHECK = "근거 확인 필요"
KINDS = {"doc": "자료", "wiki": "위키", "web": "웹", "sql": "SQL"}
LEVELS = ("높음", "중간", "낮음")

CONDENSE = """askdb 딥리서치의 정리 단계입니다. 아래 [발견] 목록을 뜻을 잃지 않게 줄입니다.

규칙
- 같은 내용은 하나로 합치고, 줄마다 "- [q번호] 주장 [S#]" 형식을 지킨다.
- [S#] 번호는 있는 그대로 옮긴다. 새 번호를 만들지 않는다.
- 전체를 {most}자 이내로 쓴다. {guard}

[발견]
{open}
{findings}
{close}
""" + TOOL_LINE

OUTLINE = """askdb 딥리서치의 목차 단계입니다. 아래 [질문]에 답하는 보고서의 본문 목차를 정합니다.

규칙
- 본문 절은 {least}~{most}개. 한눈에 보기, 주요 발견 표, 방법과 한계, 출처 목록은 프로그램이 따로 붙이니 넣지 않는다.
- 절마다 다룰 하위 질문 번호(q1 …)와 다룰 내용(focus)을 한 문장으로 쓴다.
- {guard}
- 답은 JSON 하나로만 쓴다:
{{"title": "보고서 제목", "sections": [{{"title": "...", "questions": ["q1"], "focus": "..."}}]}}

[질문]
{question}

[발견]
{open}
{findings}
{close}
""" + TOOL_LINE

SECTION = """askdb 딥리서치의 작성 단계입니다. 보고서의 한 절만 씁니다: "{title}".
이 절에서 다룰 것: {focus}

규칙
- Markdown 으로 쓴다. 절 제목(##)은 쓰지 않는다. 필요하면 ### 소제목, 목록, 표를 쓴다.
- 문장마다 근거를 [S#] 로 붙인다. 아래 [근거]에 있는 번호만 쓰고, 번호를 지어내지 않는다.
- 근거에서 글자 그대로 옮길 때만 따옴표를 쓰고, 옮기는 구절은 짧게(200자 이내) 한다.
- 근거가 서로 어긋나면 어긋난다고 쓴다. 근거가 없는 내용은 쓰지 않는다.
- 비교 가능한 수치와 시점은 열 이름에 단위를 적은 Markdown 표로 정리한다. 각 행의 근거를 유지한다.
- 메시지 교환은 송신·수신·메시지, 상태 변화는 현재 상태·이벤트·다음 상태, 신호는 관측 순서와 값으로 정리한다.
- 관계·절차는 구조도, 흐름도, 시퀀스, 상태도 중 맞는 형식으로 표현한다. 앱에서 표와 조사 기록을 추가로 시각화하므로 같은 그림을 반복하지 않는다. 측정값이나 날짜를 추측하지 않는다.
- {guard}

[질문]
{question}

[발견]
{open}
{findings}
{close}

[근거]
{open}
{evidence}
{close}
""" + TOOL_LINE

SUMMARY = """askdb 딥리서치의 요약 단계입니다. 아래 [본문]을 읽고 보고서 맨 앞의 "한눈에 보기"를 씁니다.

규칙
- 3~6개의 목록으로, 결론을 먼저 쓴다. 각 줄 끝에 본문에 있던 [S#] 를 그대로 붙인다.
- 본문에 없는 내용과 번호는 쓰지 않는다. {guard}

[질문]
{question}

[본문]
{open}
{body}
{close}
""" + TOOL_LINE

SECTION_CHECK = """askdb 딥리서치의 절 점검 단계입니다. 보고서의 한 절 "{title}" 을 쓴 [글]이 [근거]와 맞는지 봅니다.

규칙
- problems: [S#] 인용이 [근거]의 내용과 맞지 않는 곳, 서로 어긋나는 주장, 이 절에서 다룰 것 중 빠진 것. 한 줄씩 쓴다.
- more: 빠진 것을 채우려면 자료를 더 조사해야 할 때만, 무엇을 조사할지 한 문장씩 많아야 2개.
- 고칠 것이 없으면 둘 다 빈 목록.
- {guard}
- 답은 JSON 하나로만 쓴다: {{"problems": ["..."], "more": ["..."]}}

[이 절에서 다룰 것]
{focus}

[글]
{open}
{draft}
{close}

[근거]
{open}
{evidence}
{close}
""" + TOOL_LINE

REVISE = ("\n[점검에서 나온 문제] 먼저 쓴 글에서 아래 문제가 나왔습니다. 문제를 고쳐 이 절 전체를 다시 쓰세요. "
          "근거에 없는 내용은 쓰지 않습니다.\n{open}\n{problems}\n{close}\n")

CONTINUE = ("\n[끊긴 글] 앞의 답이 길이 한도에서 끊겼습니다. 아래는 끊긴 글의 마지막 부분입니다.\n"
            "처음부터 다시 쓰지 말고, 마지막 문장부터 이어서 끝까지 쓰세요.\n{tail}\n")


def window_chars() -> int:
    """Characters one prompt may have. `ASKDB_RESEARCH_WINDOW` for a smaller or larger model window."""
    try:
        return max(8_000, int(os.environ.get("ASKDB_RESEARCH_WINDOW", WINDOW_CHARS)))
    except ValueError:
        return WINDOW_CHARS


def fill(template: str, **values) -> str:
    return template.format(open=OPEN, close=CLOSE, guard=GUARD, **values)


def room(template: str, budget: int, **values) -> int:
    """Characters left for the one value given as "" in `values`."""
    return budget - len(fill(template, **values))


def pack(lines: list[str], budget: int) -> list[list[str]]:
    """Consecutive runs of `lines`, each at most `budget` characters joined by newlines; a longer line is cut."""
    chunks, chunk, size = [], [], 0
    for line in lines:
        line = line[:budget]
        if chunk and size + 1 + len(line) > budget:
            chunks.append(chunk)
            chunk, size = [], 0
        chunk.append(line)
        size += len(line) + (1 if size else 0)
    if chunk:
        chunks.append(chunk)
    return chunks


def fit(lines: list[str], budget: int) -> str:
    """As many whole lines as fit in `budget` characters."""
    return "\n".join(pack(lines, budget)[0]) if lines and budget > 0 else ""


# --- the stored data as lines -----------------------------------------------------------------

def cite(ids) -> str:
    return "".join(f"[{sid}]" for sid in ids)


def finding_lines(findings: dict[str, dict]) -> list[str]:
    """One line per finding: "- [q1] claim [S1][S2]", sub-questions in plan order."""
    return [f"- [{qid}] {item['claim']} {cite(item.get('sources') or [])}".rstrip()
            for qid, found in findings.items() for item in found.get("findings") or []]


def ledger_lines(sources: list[dict]) -> list[str]:
    return [guard(f"[{s['id']}] ({KINDS.get(s['kind'], s['kind'])}) {one_line(s.get('title') or s.get('locator'), 120)}"
                  f" — {one_line((s.get('snippets') or [''])[0], SNIPPET_SHOWN)}") for s in sources]


def evidence_lines(sources: list[dict], per_source: int) -> list[str]:
    out = []
    for s in sources:
        text = " / ".join(one_line(x, per_source) for x in (s.get("snippets") or [])[:3])
        out.append(guard(f"[{s['id']}] {KINDS.get(s['kind'], s['kind'])} · {one_line(s.get('title'), 120)} · "
                         f"{one_line(s.get('locator'), 200)}\n{text[:per_source]}"))
    return out


def parse_outline(reply: str, qids: list[str]) -> dict:
    """{"title", "sections": [{"title", "questions", "focus"}]}; one section per sub-question when the
    reply has none that can be used."""
    found = extract_json(reply)
    found = found if isinstance(found, dict) else {}
    sections = []
    for item in found.get("sections") or [] if isinstance(found.get("sections"), list) else []:
        if not isinstance(item, dict):
            continue
        title = one_line(item.get("title"), 80)
        asked = [q for q in (item.get("questions") or []) if isinstance(q, str) and q in qids] \
            if isinstance(item.get("questions"), list) else []
        if title and title not in (s["title"] for s in sections):
            sections.append({"title": title, "questions": asked, "focus": one_line(item.get("focus"), 300) or title})
        if len(sections) == MAX_SECTIONS:
            break
    return {"title": one_line(found.get("title"), 120), "sections": sections}


def relevant(section: dict, findings: dict[str, dict]) -> dict[str, dict]:
    """The findings of the section's sub-questions; all of them when it names none."""
    chosen = {q: f for q, f in findings.items() if q in section["questions"]}
    return chosen or findings


def section_prompt(question: str, section: dict, findings: dict[str, dict], sources: dict[str, dict],
                   budget: int) -> str:
    """The prompt of one section within `budget`: its findings, then the evidence of the sources they
    cite, with shorter snippets (and then fewer sources) until it fits."""
    mine = relevant(section, findings)
    lines = finding_lines(mine)
    ids = list(dict.fromkeys(sid for f in mine.values() for item in f.get("findings") or []
                             for sid in item.get("sources") or [] if sid in sources))
    base = dict(title=section["title"], focus=section["focus"], question=question)
    half = room(SECTION, budget, findings="", evidence="", **base) // 2
    text = fit(lines, half)
    left = room(SECTION, budget, findings=text, evidence="", **base)
    chosen = [sources[sid] for sid in ids]
    for per in (600, 300, 150, 60):
        evidence = "\n".join(evidence_lines(chosen, per))
        if len(evidence) <= left:
            break
    else:
        evidence = fit(evidence_lines(chosen, 60), left)
    return fill(SECTION, findings=text, evidence=evidence, **base)


def review_prompt(section: dict, draft: str, findings: dict[str, dict], sources: dict[str, dict], budget: int) -> str:
    """The prompt that checks one written section against the evidence, within `budget`."""
    mine = relevant(section, findings)
    ids = list(dict.fromkeys([sid for m in CITATION.finditer(draft) for sid in re.findall(r"S\d+", m[1])]
                             + [sid for f in mine.values() for item in f.get("findings") or []
                                for sid in item.get("sources") or []]))
    base = dict(title=section["title"], focus=section["focus"])
    text = guard(draft)[:room(SECTION_CHECK, budget, draft="", evidence="", **base) // 2]
    left = room(SECTION_CHECK, budget, draft=text, evidence="", **base)
    return fill(SECTION_CHECK, draft=text, evidence=fit(evidence_lines([sources[s] for s in ids if s in sources], 300),
                                                        left), **base)


def revise_block(problems: list[str]) -> str:
    return fill(REVISE, problems="\n".join(f"- {guard(p)}" for p in problems))


# --- confidence -------------------------------------------------------------------------------

def origin(source: dict) -> str:
    """What makes two sources independent: the site of a page, the registered source of a document."""
    if source["kind"] == "web":
        return "web:" + (urlsplit(source.get("url") or "").hostname or source.get("locator") or "")
    if source["kind"] == "sql":
        return "sql"
    return f"{source['kind']}:{(source.get('path') or source.get('locator') or '').split('/', 1)[0]}"


def confidence(item: dict, sources: dict[str, dict], contradictions: list[str]) -> tuple[str, str]:
    """(높음|중간|낮음, the reason in words) of one finding."""
    known = [sources[sid] for sid in item.get("sources") or [] if sid in sources]
    independent = len({origin(s) for s in known})
    disputed = any(f"[{s['id']}]" in line for s in known for line in contradictions)
    unchecked = item.get("verified") is False
    if not known:
        return "낮음", "근거를 찾지 못함"
    words = [f"독립 근거 {independent}개"]
    if disputed:
        words.append("어긋나는 근거 있음")
    if unchecked:
        words.append("인용 확인 안 됨")
    if independent >= 2 and not disputed and not unchecked:
        return "높음", ", ".join(words + ["서로 일치"])
    if unchecked or (disputed and independent < 2):
        return "낮음", ", ".join(words)
    return "중간", ", ".join(words)


def key_findings(findings: dict[str, dict], sources: dict[str, dict], contradictions: list[str]) -> list[dict]:
    """The findings worth a row, the same claim of two sub-questions once with the sources of both."""
    items: list[dict] = []
    seen: dict[str, dict] = {}
    for qid, found in findings.items():
        for item in found.get("findings") or []:
            key = squash(item["claim"])
            if key in seen:
                kept = seen[key]
                kept["sources"] = list(dict.fromkeys([*kept["sources"], *(item.get("sources") or [])]))
                if item.get("verified") is False:
                    kept["verified"] = False
                continue
            seen[key] = {**item, "qid": qid, "sources": list(item.get("sources") or [])}
            items.append(seen[key])
    for item in items:
        item["level"], item["reason"] = confidence(item, sources, contradictions)
    items.sort(key=lambda i: (LEVELS.index(i["level"]), -len(i.get("sources") or [])))
    return items[:KEY_FINDINGS]


def cell(text) -> str:
    return one_line(text, 300).replace("|", "\\|")


def findings_table(items: list[dict]) -> str:
    if not items:
        return "근거로 뒷받침된 발견이 없습니다."
    rows = ["| # | 발견 | 신뢰도 | 이유 | 근거 |", "|---|---|---|---|---|"]
    rows += [f"| {n} | {cell(i['claim'])} | {i['level']} | {cell(i['reason'])} | {cite(i.get('sources') or []) or '-'} |"
             for n, i in enumerate(items, 1)]
    return "\n".join(rows)


def sources_table(sources: list[dict]) -> str:
    if not sources:
        return "모은 근거가 없습니다."
    rows = ["| id | 제목 | 위치 | 종류 | 수집 시각 | 링크 또는 파일 경로 |", "|---|---|---|---|---|---|"]
    for s in sources:
        where = s.get("url") or s.get("path") or ""
        rows.append(f"| {s['id']} | {cell(s.get('title') or '-')} | {cell(s.get('locator') or '-')} | "
                    f"{KINDS.get(s['kind'], s['kind'])} | {cell(when(s.get('at')))} | {cell(where) or '-'} |")
    return "\n".join(rows)


def when(stamp) -> str:
    """"2026-12-16T20:05:33" as "2026-12-16 20:05"; anything else as it is."""
    text = str(stamp or "-")
    return text[:16].replace("T", " ") if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d.*", text) else text


def methods(info: dict) -> str:
    """방법과 한계, from what the run recorded: `info` has questions, rounds, sources, kinds, calls,
    failed, skipped_web, web_limit, unverified, unknown_ids, available."""
    kinds = ", ".join(f"{KINDS.get(k, k)} {n}개" for k, n in info["kinds"].items()) or "없음"
    lines = [f"- 하위 질문 {info['questions']}개를 각각 따로 조사했고, 점검을 {info['rounds']}번 했습니다.",
             f"- 모은 근거 {info['sources']}개 ({kinds}). 모델 호출 {info['calls']}회.",
             "- 근거 번호 [S#] 는 근거 목록의 번호이고, 따옴표 안의 구절은 저장한 근거와 맞춰 보았습니다.",
             "", "### 이 보고서가 하지 못한 것"]
    limits = []
    if info["failed"]:
        limits.append(f"- 답을 얻지 못한 하위 질문: {', '.join(info['failed'])}")
    unused = [SCOPES[s] for s in SCOPES if s not in info["available"]]
    if unused:
        limits.append(f"- 조사하지 못한 곳: {', '.join(unused)} (연결되어 있지 않거나 허락되지 않음)")
    if info["skipped_web"]:
        limits.append("- 실시간 웹 읽기 한도에 닿아 일부 하위 질문은 웹을 읽지 않고 조사했습니다.")
    if info["unverified"] or info["unknown_ids"]:
        limits.append(f"- 근거와 맞춰 보지 못한 주장 {info['unverified'] + len(info['unknown_ids'])}곳에 "
                      f"'{NEEDS_CHECK}'를 붙였습니다.")
    limits.append("- 모은 근거 밖의 사실은 확인하지 않았습니다. 결론의 품질은 연결된 모델과 등록한 자료에 따라 달라집니다.")
    limits.append("- 웹 근거는 읽은 시각 기준입니다. 이후 바뀌었을 수 있습니다.")
    return "\n".join(lines + limits)


def assemble(title: str, question: str, summary: str, table: str, sections: list[tuple[str, str]],
             rounds: list[dict], method: str, open_questions: list[str], source_table: str, stamp: str,
             *, source_count=None, scope=()) -> str:
    cover = f"> 딥리서치 보고서 · {stamp} · 질문: {one_line(question, 300)}"
    if source_count is not None:
        cover += f"\n> 조사 범위 · {', '.join(scope) or '선택한 자료'} · 출처 {source_count:,}개"
    parts = [f"# {title or one_line(question, 120)}", cover,
             "## 한눈에 보기", summary.strip() or "요약을 만들지 못했습니다.", "## 주요 발견", table]
    for head, body in sections:
        parts += [f"## {head}", body.strip() or "이 절은 쓰지 못했습니다."]
    disputes = [line for r in rounds for line in r.get("contradictions") or []]
    if disputes:
        parts += ["## 어긋나는 근거", "\n".join(f"- {line}" for line in disputes)]
    parts += ["## 방법과 한계", method]
    conclusion = next((line.lstrip("- *") for line in summary.splitlines() if line.strip()), "")
    parts += ["## 결론", conclusion or "결론을 내리기에는 근거가 부족합니다."]
    parts += ["## 열린 질문", "\n".join(f"- {q}" for q in open_questions) or "- 남은 질문이 없습니다."]
    parts += ["## 출처 목록", source_table]
    return "\n\n".join(parts) + "\n"


def stamp_now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


# --- the check --------------------------------------------------------------------------------

CITATION = re.compile(r"\[(S\d{1,4}(?:\s*,\s*S\d{1,4})*)\]")
QUOTED = re.compile(r"[\"“]([^\"“”\n]{8,300})[\"”]((?:\s*\[S\d{1,4}(?:\s*,\s*S\d{1,4})*\])+)")
FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)


def squash(text: str) -> str:
    return " ".join(str(text).split()).lower()


def verify(report: str, sources: dict[str, dict]) -> tuple[str, dict]:
    """(the report with every unknown [S#] and every quote not found in its sources marked, the counts).
    Code blocks are left as they are. Every source id the report keeps exists in `sources`."""
    unknown: list[str] = []
    stats = {"unverified": 0, "quotes": 0}
    cited: set[str] = set()

    def ids(match: re.Match) -> str:
        names = [n.strip() for n in match[1].split(",")]
        good = [n for n in names if n in sources]
        unknown.extend(n for n in names if n not in sources and n not in unknown)
        cited.update(good)
        return (cite(good) + ("" if len(good) == len(names) else f"[{NEEDS_CHECK}]"))

    def quote(match: re.Match) -> str:
        names = [n for n in re.findall(r"S\d{1,4}", match[2]) if n in sources]
        stats["quotes"] += 1
        said = squash(match[1])
        if names and any(said in squash(text) for n in names for text in sources[n].get("snippets") or []):
            return match[0]
        stats["unverified"] += 1
        return f"{match[0]} ({NEEDS_CHECK})"

    def outside_code(text: str) -> str:
        return CITATION.sub(ids, QUOTED.sub(quote, text))

    out, at = [], 0
    for block in FENCE.finditer(report):
        out += [outside_code(report[at:block.start()]), block[0]]
        at = block.end()
    out.append(outside_code(report[at:]))
    return "".join(out), {"cited": len(cited), "unknown_ids": unknown, **stats}
