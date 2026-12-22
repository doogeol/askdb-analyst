"""Local, extractive editing of answer prose for presentations.

Keep the source's units, polarity and qualifiers together. A selected sentence is copied, never
re-computed. The caller retains the original paragraphs in speaker notes and owns visual pagination.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import md, keywords

# These are editorial labels, not useful findings in a title. Leave a topic-specific heading alone.
_LABEL = re.compile(r"^(?:[0-9]+[.)]?\s*)?(핵심 메시지|핵심 요약|요약|한눈에 보기|개요|핵심|결론|결론·권고|"
                    r"근거|결과|주요 결과|분석 결과|현황|핵심 지표|제안|권고|권고안|다음 단계|향후 계획|"
                    r"결정|결정 필요 사항|실행 항목|제언|Summary|Key findings|Next steps|Recommendation)(?:\s*[·:：—–-]\s*(.+))?$", re.I)
_DECISION = re.compile(r"보류|중단|철회|결정|승인|반려|권고|제안|채택|연기|취소|추천|"
                       r"\b(?:recommend|approve|approved|reject|defer|hold|postpone|cancel)\b", re.I)
_LIMIT = re.compile(r"않|아니|못[한했하합]|없|제외|미(?:완료|확정|검증|승인|집계)|불가|불확실|제한|"
                    r"한계|위험|추정|잠정|예상|가능성|경우에만|에 한해|실패|금지|주의|단,|다만|"
                    r"\b(?:not|no|never|only|unless|except|exclude[ds]?|risk|pending|unconfirmed|may|estimate[ds]?)\b", re.I)
_ACTION = re.compile(r"까지|예정|기한|담당|필요|해야|확인합니다|검증합니다|시행|배포|도입|\b(?:must|by|deadline|owner)\b", re.I)
_CHANGE = re.compile(r"늘[었어]|줄[었어]|감소|증가|개선|단축|상승|하락|높아|낮아|달성|초과|미달|에서 .{1,18}(?:으로|로 )|"
                     r"\b(?:increased?|rose|fell|decreased?|reduced?|declined?|from .{1,18} to)\b", re.I)
_BOILERPLATE = re.compile(r"(?:정리해|설명해|소개해|살펴보|알아보|안내해|말씀드|요약해).{0,12}(?:습니다|니다|세요|게요)[.!]?$|"
                          r"(?:다음|아래)과? 같(?:습니다|아요)[.:]?$|^(?:네|물론입니다|알겠습니다|감사합니다)[.!]?$|"
                          r"^(?:here (?:is|are)|let['’]s look at|i(?:'ll| will) (?:explain|summarize))\b", re.I)
_PREFIX = re.compile(r"^(?:(?:먼저|결론부터 말씀드리면|요약하면|간단히 정리하면|분석 결과|핵심은 다음과 같습니다)[,，:：]\s+"
                     r"|(?:핵심 메시지|핵심 결론|요약|결론|제안|근거)\s*[:：]\s*)")
_SENTENCE = re.compile(r"(?<=[.!?。！？])\s+")
_ABBR = re.compile(r"(?:\b(?:e\.g|i\.e|Dr|Mr|Ms|vs|No|Fig|Inc|[A-Z])|^\d+)\.$")
_SPACE = re.compile(r"\s+")


def plain(text):
    if "{{" in text:
        text = "".join(x["text"] for x in keywords.split(text)[0])
    return md.plain(text)


def key(text):
    # Do not throw away digits, a minus sign, inequality, decimal point, or the question mark.
    return _SPACE.sub(" ", text).strip().rstrip(".。")


def _pieces(text):
    """Do not split decimals, an abbreviation, a numbered instruction, or unfinished parentheses."""
    start = last = depth = 0
    for match in _SENTENCE.finditer(text):
        end = match.start()
        depth = max(0, depth + text.count("(", last, end) - text.count(")", last, end))
        last = end
        if depth or _ABBR.search(text, max(start, end - 12), end):
            continue
        yield text[start:end]
        start = match.end()
    if text[start:]:
        yield text[start:]


@dataclass
class Point:
    line: str
    raw: str
    score: int
    caveat: bool
    decision: bool


def _point(line, raw="", bullet=False):
    line = _PREFIX.sub("", line.strip())
    if not line:
        return None
    metric = bool(re.search(r"\d", line))
    caveat, decision = bool(_LIMIT.search(line)), bool(_DECISION.search(line))
    if not (metric or caveat or decision) and _BOILERPLATE.search(line):
        return None
    # Prefer specific outcomes, constraints and next actions to a narrative introduction.
    score = 5 * decision + 4 * metric + 3 * caveat + 3 * bool(_CHANGE.search(line))
    score += 2 * bool(_ACTION.search(line)) + int(bullet) + int("**" in raw or "{{" in raw)
    score -= 2 * (len(line) > 60) + 4 * (len(line) > 100)
    return Point(line, raw if raw and plain(raw).strip() == line else line, score, caveat, decision)


def paginate(value, limit=320):
    """Fit very long prose at sentence or word breaks, without silently cutting the last condition."""
    if len(value) <= limit:
        yield value
        return
    full = " ".join(plain(value).split())
    chunk = ""
    for sentence in _pieces(full):
        if chunk and len(chunk) + 1 + len(sentence) > limit:
            yield chunk
            chunk = ""
        start = 0
        while len(sentence) - start > limit:
            split = sentence.rfind(" ", start + limit // 2, start + limit + 1)
            end = split if split >= 0 else start + limit
            yield sentence[start:end]
            start = end + int(split >= 0)
        chunk = (chunk + " " + sentence[start:]).strip()
    if chunk:
        yield chunk


def _bullets(items):
    """Carry short parent labels into selected nested facts, e.g. the team a duration belongs to."""
    parents = {}
    for index, item in enumerate(items):
        level = item.get("level", 0)
        text = item["text"].strip()
        parents = {i: name for i, name in parents.items() if i < level}
        if index + 1 < len(items) and items[index + 1].get("level", 0) > level and len(text) <= 25:
            parents[level] = text.rstrip(":：")
        else:
            yield " · ".join([*parents.values(), text]), True


def select(found, seen, limit):
    """At most one decision and one constraint get a reserved place, then fill in source order."""
    pool, have, notes = [], set(), []
    for b in found:
        if b["type"] == "para":
            lines = [(b["text"], False)]
        elif b["type"] == "bullets":
            lines = _bullets(b["items"])
        else:
            continue
        for raw, bullet in lines:
            raw = " ".join(raw.split())
            text = plain(raw)
            notes.append(("• " if bullet else "") + text)
            if b.get("subheading"):
                continue
            # Keep emphasis and keyword runs when they fit inside a single sentence.
            pieces = list(_pieces(raw))
            intact = all(p.count("**") % 2 == 0 and p.count("{{") == p.count("}}") for p in pieces)
            for part in pieces if intact else _pieces(text):
                point = _point(plain(part), part, bullet)
                if not point:
                    continue
                token = key(point.line)
                # A short status (e.g. 검토 완료) is scoped to its heading. Repetition in a
                # different team or product can be meaningful. Unit case (mW vs MW) is significant.
                if token and (len(token) < 10 or token not in seen) and token not in have:
                    have.add(token)
                    pool.append(point)
    ranked = sorted(range(len(pool)), key=lambda i: -pool[i].score)
    chosen = set()
    for field in ("decision", "caveat"):
        best = next((i for i in ranked if getattr(pool[i], field)), None)
        if best is not None:
            chosen.add(best)
    for i in ranked:
        if len(chosen) >= limit:
            break
        p = pool[i]
        if p.score < 0 and chosen:
            continue
        chosen.add(i)
    kept = [pool[i] for i in sorted(chosen)]
    seen.update(key(p.line) for p in kept)
    return kept, "\n".join(notes)


def topic(title):
    match = _LABEL.fullmatch(title.strip())
    return match[1] if match else title


def dense(blocks, brief=False):
    """Authored slide fences already have a layout. Preserve short points and explicit nesting."""
    words = sum(len(b["items"]) if b["type"] == "bullets" else int(b["type"] == "para") for b in blocks)
    return (any((b["type"] == "para" and len(b["text"]) > 80) or
                (b["type"] == "bullets" and any(len(i["text"]) > 80 for i in b["items"])) for b in blocks)
            or words > (2 if brief else 3))


def compose(title, found, seen, *, brief=False, intro=False):
    """Edit the prose only. A figure keeps its section's takeaway above the figure, not on a duplicate page."""
    media = [b for b in found if b["type"] not in ("para", "bullets")]
    if brief:
        media = [b for b in media if b["type"] not in ("code", "note") or b.get("failed")]
    points, notes = select(found, seen, 2 if brief else 3)
    label = _LABEL.fullmatch(title.strip())
    if label and label[2]:
        title = label[2]
    distinct = [p for p in points if key(p.line) != key(title)]
    if distinct or media:
        points = distinct
    elif points:
        # The only content was an exact echo of the heading. Show the claim only once.
        title = label[1] if label else "요약"
    summary = intro and len(points) >= 2
    if label and not label[2] and not summary and (len(points) > 1 or media):
        # A title must fit whole. Keep context in the heading when a claim cannot stand on its own.
        eligible = [p for p in points if 6 <= len(p.line) <= 44 and
                    not re.match(r"^(?:다만|단,|이로 인해|또한|따라서|그러나|특히|하지만|반면|이 경우)\s", p.line)]
        if eligible:
            best = max(eligible, key=lambda p: (p.decision, p.score))
            title = best.line.rstrip(".。")
            points.remove(best)
    if summary:
        title = "한눈에 보기"
    if media and media[0]["type"] in {"table", "chart", "image", "diagram_source", "kpi"} and not summary:
        lead = " ".join(p.line for p in points)
        if len(lead) <= 80:
            return title, media, notes, lead, False
    prose = []
    if len(points) == 1:
        prose = [{"type": "para", "text": points[0].raw}]
    elif points:
        prose = [{"type": "bullets", "items": [{"text": p.raw, "level": 0} for p in points]}]
    return title, prose + media, notes, "", summary


# Present only literal, completed changes with identical units as a before/after pair.
# Counterfactuals, projections and ranges stay in prose. Do not calculate percentages or infer targets.
_MOVE = re.compile(
    r"(?P<subject>[가-힣a-zA-Z0-9 ·]{2,26}?)(?:은|는|이|가) (?P<before>[+-]?\d[\d,]*(?:\.\d+)?)"
    r"(?P<unit>%p?|시간|분|초|일|주|개월|건|명|대|개|억 원|만원|원|ms|[kmMGT]?W|[kMGT]?B)에서 "
    r"(?P<after>[+-]?\d[\d,]*(?:\.\d+)?)(?P=unit)(?:으)?로 "
    r"(?:줄었|늘었|올랐|내렸|낮아졌|높아졌|(?:단축|상승|하락|감소|증가|개선)(?:했|됐|되었))습니다[.]?")
_VERDICT = re.compile(r"([가-힣a-zA-Z0-9 ·]{2,22}?)(?:은|는|을|를) (보류|중단|승인|반려|연기|취소|채택|철회)합니다[.]?")
_ASSIGN = re.compile(
    r"([가-힣A-Za-z0-9]{1,7}(?:팀|실|부|담당자))(?:은|는|이|가) "
    r"((?:(?:\d{4}년 )?\d{1,2}월 \d{1,2}일|(?:이번|다음|다다음) 주(?: [월화수목금토일]요일)?|오늘|내일|모레)까지) "
    r"([^.!?。！？]{1,24}?(?:검증|점검|확인|보고|공유|제출|작성|실행|시행|적용|배포|수집|분석|완료|검토|결정|측정|비교|수정|처리))합니다[.]?")
_TASKS = re.compile(r"(?:실행 항목|다음 단계|후속 조치|향후 계획|할 일|실행 계획|action items|next steps)", re.I)
TASK_COLUMNS = ("담당", "기한", "할 일")


def _assignment(line):
    match = _ASSIGN.fullmatch(line)
    if match and not _LIMIT.search(line):
        return list(match.groups())


def assignments(title, found):
    """Recognize peers before ranking sentences. An owner's task must never head another owner's row.

    Keep every task in source order. Use a table only when all three fields are literal and
    unambiguous for every row. An introductory condition applies to every continuation page.
    """
    if any(b["type"] not in ("para", "bullets") or b.get("ordered") for b in found):
        return None
    task_heading = _TASKS.fullmatch(topic(title))
    if not task_heading and not any("까지" in b.get("text", "") or
                                    any("까지" in i["text"] for i in b.get("items", [])) for b in found):
        return None
    lines = []
    for b in found:
        if b["type"] == "para":
            lines.extend(_pieces(" ".join(plain(b["text"]).split())))
        else:
            if any(i["level"] or i["text"].startswith(("☐ ", "☑ ")) for i in b["items"]):
                return None
            lines.extend(" ".join(plain(i["text"]).split()) for i in b["items"])
    if len(lines) < 2 or any(not line or len(line) > 110 for line in lines):
        return None
    rows = [_assignment(line) for line in lines]
    lead = ""
    if (len(rows) >= 3 and rows[0] is None and all(rows[1:]) and found[0]["type"] == "para"
            and len(lines[0]) <= 80 and "까지" not in lines[0]):
        lead = lines.pop(0)
        rows.pop(0)
    if not all(rows):
        # Unknown dates, tentative assignments and missing fields are still meaningful.
        # Preserve such a list verbatim instead of attaching a guessed deadline to a team.
        if not ((task_heading and any(b["type"] == "bullets" for b in found)) or sum(map(bool, rows)) >= 2):
            return None
        rows = None
    return lines, rows, lead


def emphasize(page):
    """Keep one source title and body for notes and editing. Provide the same concise form to both renderers."""
    title = page["title"].strip()
    blocks = page["blocks"]
    short = (page.get("focus") and page["kind"] == "content" and len(blocks) == 1
             and blocks[0]["type"] == "para" and len(blocks[0]["text"]) <= 84)
    if not _LIMIT.search(title) and not re.search(r"목표|예정|가정|계획|일부|조건|경우|에만|한정|잠정|전망", title):
        change = _MOVE.fullmatch(title)
        if change and len(change["before"] + change["after"] + change["unit"] * 2) <= 18:
            pair = [change[key] + change["unit"] for key in ("before", "after")]
            if short:
                page["comparison"] = pair
                page["topic"] = change["subject"]
                page["headline"] = " → ".join(pair)
            else:
                page["headline"] = change["subject"] + " " + " → ".join(pair)
        elif decision := _VERDICT.fullmatch(title):
            page["headline"] = " ".join(decision.groups())
    if short and "comparison" not in page:
        line = plain(blocks[0]["text"]).strip()
        if (action := _assignment(line)) and not _assignment(title):
            page["action"] = dict(zip(TASK_COLUMNS, action))


def exhibit_lines(found, seen):
    """For a specification, pair the opening claim with the diagram and the strongest check with its table.
    Do not make a slide out of a third-level heading or cut a qualification in half to fit an exhibit.
    """
    visuals = [b for b in found if b["type"] not in ("para", "bullets")]
    kinds = [b["type"] for b in visuals]
    if kinds not in (["table"], ["diagram_source", "table"]) or any(
            b.get("ordered") or b.get("failed") for b in found):
        return None
    points, notes = select(found, set(seen), 16)
    lines = [p for p in points if 6 <= len(p.line) <= 76 and not re.match(
        r"^(?:또한|그러나|다만|반면|이 경우|아래 표|다음 표)\s", p.line)]
    if len(lines) < len(visuals):
        return None
    def priority(p):
        return p.decision, p.score, p.caveat

    first = lines[0]
    best = max(lines[1:] or lines, key=priority)
    if len(visuals) == 2:
        leads = [first.line, best.line]
    elif first != best and len(first.line) + len(best.line) < 78 and not (
            first.line.split()[0] == best.line.split()[0] and not best.caveat):
        leads = [first.line + " " + best.line]
    else:
        leads = [max(lines, key=priority).line]
    seen.update(key(p.line) for p in lines if any(p.line in lead for lead in leads))
    return visuals, leads, notes
