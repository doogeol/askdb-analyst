"""중요 키워드 색 강조: the server half of askdb/static/keywords.js.

The marker rule (`mark_at`, `split`) and the auto rule (the *_SOURCE patterns, `candidates`, `choose`) are the same
as in keywords.js, line for line; tests/test_keywords.py runs both on one fixture list and compares the pattern
sources as strings. Shared pages, exports (HTML, PDF, PPTX) use `split`/`html`/`runs`; the search index, embeddings,
titles and copies use `strip`.

kinds  k 핵심어 · n 수치/지표 · w 경고/주의 · d 결정/결론 · t 용어/이름
"""
from __future__ import annotations

import html as _html
import re

KINDS = ("k", "n", "w", "d", "t")
KIND_WORDS = {"k": "핵심어", "n": "수치", "w": "경고", "d": "결론", "t": "이름"}
MAX_MARKS = 12
MAX_MARK_TEXT = 60
MAX_AUTO = 10
AUTO_SHARE = 0.08
SCAN = 200

MODES = ("off", "model", "auto")
STRENGTHS = ("low", "normal", "high")
TOGGLED = ("n", "w", "d", "t")
DEFAULTS = {"mode": "auto", "strength": "normal", "kinds": {"n": True, "w": True, "d": True, "t": True}, "cells": False}

# The light palette (keywords.css), for exports that are not HTML: PPTX runs and the like. Hex without '#'.
COLOURS = {"k": "1946C5", "n": "0E684D", "w": "A72016", "d": "6926D1", "t": "7A4A12"}
COLOURS_DARK = {"k": "93B4FF", "n": "5CD6AE", "w": "FF9B8F", "d": "C8A8FF", "t": "E2C27A"}


def normalize(value) -> dict:
    given = value if isinstance(value, dict) else {}
    kinds = given.get("kinds") if isinstance(given.get("kinds"), dict) else {}
    return {"mode": given.get("mode") if given.get("mode") in MODES else DEFAULTS["mode"],
            "strength": given.get("strength") if given.get("strength") in STRENGTHS else DEFAULTS["strength"],
            "kinds": {kind: kinds.get(kind) is not False for kind in TOGGLED},
            "cells": given.get("cells") is True}


def kind_on(kind: str, prefs: dict | None = None) -> bool:
    return kind == "k" or normalize(prefs)["kinds"].get(kind) is not False


# ---- model marks ------------------------------------------------------------------------------

def mark_at(src: str, i: int) -> dict | None:
    """The mark starting at `i` (where `{{` stands) or None: keywords.js markAt."""
    if src[i:i + 2] != "{{":
        return None
    letter = src[i + 2:i + 3]
    if not ("a" <= letter <= "z") or src[i + 3:i + 4] != ":":
        return None
    kind = letter if letter in KINDS else None
    start = i + 4
    stop = min(len(src), start + SCAN)
    j = start
    while j < stop:
        c = src[j]
        if c == "}" and src[j + 1:j + 2] == "}":
            words = src[start:j]
            ok = bool(kind and words.strip() and len(words) <= MAX_MARK_TEXT)
            return {"kind": kind if ok else None, "text": words, "end": j + 2}
        if c in "\n`{}":
            return {"kind": None, "text": "", "end": start, "nested": c == "{" and src[j + 1:j + 2] == "{"}
        j += 1
    return {"kind": None, "text": "", "end": start, "open": stop == len(src)}


def _tail_open(src: str, i: int) -> bool:
    rest = src[i:]
    if len(rest) < 4:
        return re.fullmatch(r"\{(?:\{(?:[a-z]:?)?)?", rest) is not None
    if not re.match(r"\{\{[a-z]:", rest):
        return False
    found = mark_at(src, i)
    return bool(found and found.get("open"))


def split(source, partial: bool = False) -> tuple[list[dict], str]:
    """(parts, held): parts are {"text"} or {"kind", "text"}; keywords.js split."""
    src = str(source or "")
    parts: list[dict] = []
    plain: list[str] = []
    marks = orphans = i = 0
    held = ""

    def flush():
        if plain:
            parts.append({"text": "".join(plain)})
            plain.clear()

    while i < len(src):
        c = src[i]
        if c == "\n":
            marks = 0
        if c == "}" and src[i + 1:i + 2] == "}" and orphans > 0:
            orphans -= 1
            i += 2
            continue
        if c != "{":
            plain.append(c)
            i += 1
            continue
        if partial and _tail_open(src, i):
            held = src[i:]
            break
        found = mark_at(src, i)
        if not found:
            plain.append(c)
            i += 1
            continue
        if found.get("nested"):
            orphans += 1
        if found["kind"] and marks < MAX_MARKS:
            marks += 1
            flush()
            parts.append({"kind": found["kind"], "text": found["text"]})
        elif found["text"]:
            plain.append(found["text"])
        i = found["end"]
    flush()
    return parts, held


def strip(source) -> str:
    """The words alone, every marker taken out (search index, embeddings, titles, copies)."""
    if "{{" not in str(source or ""):
        return str(source or "")
    return "".join(part["text"] for part in split(source)[0])


def settled(source) -> str:
    value = str(source or "")
    held = split(value, True)[1]
    return value[:len(value) - len(held)] if held else value


# ---- auto marks -------------------------------------------------------------------------------

H = "가-힣"
NUM_SOURCE = ("(?<![A-Za-z0-9_.,/])(?:"
              "[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}"
              "|[0-9]{4}\\. ?[0-9]{1,2}\\. ?[0-9]{1,2}\\.?"
              "|[0-9]{4}년(?: ?[0-9]{1,2}월)?(?: ?[0-9]{1,2}일)?"
              "|[0-9]{1,2}월 ?[0-9]{1,2}일"
              "|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?![0-9])"
              "|[vV][0-9]+(?:\\.[0-9]+){1,3}"
              "|[0-9]+\\.[0-9]+\\.[0-9]+(?:\\.[0-9]+)?"
              "|[₩$€¥] ?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\\.[0-9]+)?(?: ?(?:조|천억|백억|십억|억|천만|백만|십만|만|천))?(?: ?원)?"
              "|[-+−]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\\.[0-9]+)?"
              "(?:(?: ?(?:조|천억|백억|십억|억|천만|백만|십만|만|천))(?: ?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\\.[0-9]+)? ?(?:조|천억|백억|십억|억|천만|백만|십만|만|천))*(?: ?(?:원|달러|건|명|개))?"
              "| ?(?:%p|%|퍼센트|원|달러|건|개월|개|명|배|시간|분기|분|초|일|주|년|월|회|위|점)"
              "|(?:MB|GB|KB|TB|ms)(?![A-Za-z0-9]))"
              ")")
WARN_SOURCE = "(?<![" + H + "A-Za-z0-9])(근거 확인 필요|미확인|반드시|주의|경고|위험|오류|실패|불가|금지|절대|한계|제한)"
DECIDE_SOURCE = "(?<![" + H + "A-Za-z0-9])(결과적으로|따라서|결론|요약|핵심)"
# After a warning or conclusion word: the end of the word, a verb ending (하 합 해 했 한 할 함 되 됩 됨 된 입) with
# anything after it, or a particle that ends the word (주의가, 절대로) — never the first syllable of a longer word
# (핵심이론, 주의의무, 결론도출).
TAIL_SOURCE = "(?=$|[^" + H + "]|하|합|해|했|한|할|함|되|됩|됨|된|입|(?:으로부터|으로는|으로도|으로|로부터|로서|로써|로는|로도|로|이라고|이라는|이라|이다|이며|이고|이나|이었다|이므로|이|에서는|에서도|에서|에게|에는|에도|에|과는|과|와는|와|만큼|만으로|만을|만이|만|도|가|은|는|을|를|의|라고|라는|라)(?:$|[^" + H + "]))"
ACRONYM_SOURCE = "(?<![A-Za-z0-9_./-])[A-Z]{3,}[0-9]*(?![A-Za-z0-9_/-])"
QUOTED_SOURCE = "「([^」\\n]{1,40})」|“([^”\\n]{1,40})”"
TOKEN_SOURCE = "(?<![A-Za-z0-9_.])[A-Za-z_][A-Za-z0-9_]*(?:\\.[A-Za-z_][A-Za-z0-9_]*)?(?![A-Za-z0-9_])"
GUARD_SOURCE = ("https?://[^ \\n]+|(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}|(?<![A-Za-z0-9_.~:-])[A-Za-z0-9_.~:-]*[/\\\\][^ \\n]*"
                "|\\[[0-9]{1,2}(?:, ?[0-9]{1,2})*\\]|\\[S[0-9]{1,2}\\]")

# `$` in a lookahead means the end of the text in both engines (no MULTILINE here, none in JS).
KEY_TERM = ("(?<![가-힣A-Za-z0-9_])(?:펌웨어(?: 업데이트| 요구사항)?|소프트웨어 요구사항|디바이스 드라이버|장치 연결|상태 전이|인터럽트|우선순위|운영체제"
            "|응답 (?:시간|속도)|처리 시간|병목 구간|근본 원인|해결 방안|검증 기준|변경 사항|배포 일정"
            "|후속 조치|담당자|(?:회신|제출|검토|처리) 기한|마감일|목표 일정|위험 요소|의사 결정|요구사항|동기화|재시도|저장 위치|매출액|영업이익|전환율|재구매율)")
ISSUE = "(?<![가-힣A-Za-z0-9_])(?:메모리 누수|데이터 손실|응답 지연|시간 초과|교착 상태|차단|누락|중단|미해결)"
RESULT = "(?<![가-힣A-Za-z0-9_])(?:최종 결정|권고 사항|승인|보류|확정|권장|합의)"
TOPIC = "(?:^|[.!?] +)([가-힣]{2,10})(?=[:：] |(?:은|는) )"
_PROSE = [(re.compile(pattern + TAIL_SOURCE), kind) for pattern, kind in
          ((KEY_TERM, "k"), (ISSUE, "w"), (RESULT, "d"))]
_TOPICS = re.compile(TOPIC)
_FOCUS = re.compile("(?:핵심은|관건은|목표는|원인은|중요한 것은|필요한 것은) +([가-힣]{2,12}(?: [가-힣]{2,12})?)(?=입니다|이다|이며|이므로|이었습니다)")

_NUM = re.compile(NUM_SOURCE)
_WARN = re.compile(WARN_SOURCE + TAIL_SOURCE)
_DECIDE = re.compile(DECIDE_SOURCE + TAIL_SOURCE)
_ACRONYM = re.compile(ACRONYM_SOURCE)
_QUOTED = re.compile(QUOTED_SOURCE)
_TOKEN = re.compile(TOKEN_SOURCE)
_GUARD = re.compile(GUARD_SOURCE)
_NAME_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?")

PRIORITY = {"w": 0, "d": 1, "n": 2, "k": 3, "t": 4}


def known_names(names) -> frozenset[str]:
    """Table and column names as the auto rule matches them: 3 to 64 characters, lower case, at most 5000."""
    kept: list[str] = []
    for name in names or ():
        if isinstance(name, str) and 3 <= len(name) <= 64 and _NAME_TOKEN.fullmatch(name):
            kept.append(name.lower())
            if len(set(kept)) >= 5000:
                break
    return frozenset(kept)


def candidates(text, names: frozenset[str] = frozenset(), *, prose=False) -> list[dict]:
    value = str(text or "")
    guarded = [(m.start(), m.end()) for m in _GUARD.finditer(value)]
    found: list[dict] = []

    def add(start: int, end: int, kind: str):
        if end <= start or any(start < b and end > a for a, b in guarded):
            return
        found.append({"start": start, "end": end, "kind": kind})

    for m in _NUM.finditer(value):
        add(m.start(), m.end(), "n")
    for m in _WARN.finditer(value):
        add(m.start(), m.start() + len(m.group(1)), "w")
    for m in _DECIDE.finditer(value):
        add(m.start(), m.start() + len(m.group(1)), "d")
    for m in _ACRONYM.finditer(value):
        add(m.start(), m.end(), "t")
    for m in _QUOTED.finditer(value):
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        add(m.start() + 1, m.start() + 1 + len(inner), "k")
    if names:
        for m in _TOKEN.finditer(value):
            if len(m.group(0)) >= 3 and m.group(0).lower() in names:
                add(m.start(), m.end(), "t")
    if prose:
        for pattern, kind in _PROSE:
            for m in pattern.finditer(value):
                add(m.start(), m.end(), kind)
        for m in _FOCUS.finditer(value):
            add(m.start(1), m.end(1), "k")
        seen = {}
        for m in _TOPICS.finditer(value):
            term = m[1]
            if value[m.end()] in "：:" or term in seen:
                start = seen.get(term, m.start(1))
                add(start, start + len(term), "k")
            else:
                seen[term] = m.start(1)
    found.sort(key=lambda one: (one["start"], PRIORITY[one["kind"]], -one["end"]))
    kept: list[dict] = []
    for one in found:
        if kept and one["start"] < kept[-1]["end"]:
            if PRIORITY[one["kind"]] < PRIORITY[kept[-1]["kind"]]:
                kept[-1] = one
            continue
        kept.append(one)
    return kept


def word_count(text) -> int:
    return len([word for word in re.split(r"[ \n\t]+", str(text or "")) if word])


def room(words: int) -> int:
    return min(MAX_AUTO, max(1, int(words * AUTO_SHARE)))


def choose_prose(found, words, explicit, prefs=None):
    """Mirror keywords.js chooseProse. Respect a manually marked paragraph and the low setting."""
    given = normalize(prefs)
    if explicit or given["strength"] == "low":
        return choose(found, words, given)
    kinds, terms, first, rest = set(), set(), [], []
    for one in found:
        if given["kinds"].get(one["kind"]) is False or one["term"] in terms:
            continue
        terms.add(one["term"])
        (rest if one["kind"] in kinds else first).append(one)
        kinds.add(one["kind"])
    step = 4 if given["strength"] == "high" else 6
    distinct = min(len(first), 3 if words >= 7 else 2 if words >= 5 else 1)
    cap = min(MAX_AUTO, max(distinct, (words + step - 1) // step))
    first.sort(key=lambda one: "wkntd".index(one["kind"]))
    kept = {id(one) for one in (first + rest)[:cap]}
    return [one for one in found if id(one) in kept]


def choose(found: list[dict], words: int, prefs: dict | None = None) -> list[dict]:
    allowed = [one for one in found if kind_on(one["kind"], prefs)]
    order = sorted(allowed, key=lambda one: PRIORITY[one["kind"]])  # stable, as Array.sort
    kept = {id(one) for one in order[:room(words)]}
    return [one for one in allowed if id(one) in kept]


def marked(source, names: frozenset[str] = frozenset(), prefs: dict | None = None, auto: bool | None = None) -> list[dict]:
    """A short plain text as parts with model marks and, when the mode is auto, auto marks: keywords.js decorate."""
    given = normalize(prefs)
    parts = split(source)[0]
    if given["mode"] == "off":
        return [{"text": "".join(part["text"] for part in parts)}]
    use_auto = given["mode"] == "auto" if auto is None else auto and given["mode"] == "auto"
    words = word_count("".join(part["text"] for part in parts))
    found = []
    if use_auto:
        for index, part in enumerate(parts):
            if "kind" not in part:
                found += [{**one, "index": index} for one in candidates(part["text"], names)]
    chosen = choose(found, words, given)
    out: list[dict] = []
    for index, part in enumerate(parts):
        if "kind" in part:
            out.append(part if kind_on(part["kind"], given) else {"text": part["text"]})
            continue
        last = 0
        for one in (one for one in chosen if one["index"] == index):
            if one["start"] > last:
                out.append({"text": part["text"][last:one["start"]]})
            out.append({"kind": one["kind"], "text": part["text"][one["start"]:one["end"]], "auto": True})
            last = one["end"]
        if last < len(part["text"]):
            out.append({"text": part["text"][last:]})
    return out


def html(parts: list[dict]) -> str:
    """Parts as escaped HTML: plain text and <span class="kw kw-{kind}">; nothing else is ever made."""
    return "".join(f'<span class="kw kw-{part["kind"]}">{_html.escape(part["text"])}</span>'
                   if part.get("kind") in KINDS else _html.escape(part["text"]) for part in parts)


# The style a page outside the app carries (shared pages, exports): the light palette with every cue.
CSS = (".kw-k{color:#1946C5;font-weight:600}"
       ".kw-n{color:#0E684D;font-variant-numeric:tabular-nums;text-decoration:underline dotted 1px;text-underline-offset:.2em}"
       ".kw-w{color:#A72016;font-weight:600;background-color:rgba(232,117,41,.13)}"
       ".kw-d{color:#6926D1;font-weight:600;text-decoration:underline solid 1px;text-underline-offset:.2em}"
       ".kw-t{color:#7A4A12;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.92em}"
       "@media (prefers-color-scheme:dark){.kw-k{color:#93B4FF}.kw-n{color:#5CD6AE}.kw-w{color:#FF9B8F}"
       ".kw-d{color:#C8A8FF}.kw-t{color:#E2C27A}}"
       "@media print{.kw-k{color:#1946C5}.kw-n{color:#0E684D}.kw-w{color:#A72016}.kw-d{color:#6926D1}.kw-t{color:#7A4A12}"
       ".kw{-webkit-print-color-adjust:exact;print-color-adjust:exact}}"
       "@media (forced-colors:active){.kw{color:CanvasText}.kw-w{border-left-color:CanvasText}}")


# ---- model guidance ---------------------------------------------------------------------------

GUIDANCE = ("Mark at most a few key terms per paragraph with {{k:…}}, numbers with {{n:…}}, warnings with {{w:…}}, "
            "decisions with {{d:…}}; do not mark everything; never inside code, table headers or links.")


def guidance(prefs) -> str | None:
    """The extra note for the model, only when the setting draws model marks (a weak model may ignore it)."""
    return GUIDANCE if normalize(prefs)["mode"] != "off" else None
