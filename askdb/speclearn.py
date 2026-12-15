"""Learner mode: terms, what to know first, a guided path, requirement chips, confusable pairs
(docs/design-spec-trust.md §6).

The material is collected by the program from the warehouse. Any sentence of explanation is written by a
model from the cited text only and is kept only when the same checks as any answer pass: its quotation is a
substring of the source and the verifier (`judge`) says `S` with a quotation that is itself a substring.
Otherwise the card says the spec does not state it, and the original line stays.
"""
from __future__ import annotations

import json
import re

from . import specfacts, specversions

TABLES = {
    "docs.spec_terms": ("source VARCHAR, path VARCHAR, term VARCHAR, expansion VARCHAR, definition VARCHAR, "
                   "section_id BIGINT, page INTEGER, line BIGINT, quote VARCHAR"),
}
NO_WHY = "스펙은 이유를 적지 않았습니다"
NO_DEFINITION = "이 문서에 정의 없음"
CLOSING = ("이 답은 기계가 검사했고 사람이 확인하지 않았습니다. 표시는 '원문에 그 글자가 있고 다른 모델이 "
           "뒷받침한다고 본다'는 뜻입니다.")
MAX_FIRST = 7
GLOSSARY = re.compile(r"(?i)abbreviation|acronym|glossary|definitions?|terms?\b|용어|약어")
ENTRY = re.compile(r"^\s*(?P<abbr>[A-Z][A-Z0-9/+-]{1,11})\s*(?:[:–—=-]|\s{2,}|\t)\s*(?P<exp>[A-Za-z][^\n]{2,160})$")
FIRST = re.compile(r"\b(?P<exp>[A-Z][A-Za-z-]*(?:\s+(?:[A-Za-z-]+|of|and|to)){1,6}?)\s*\((?P<abbr>[A-Z][A-Z0-9]{1,8})\)")
NONNORM = re.compile(r"(?im)^\s*(?:note|informative)\b")
CHIPS = [("금지", r"(?i)\bshall not\b|\bmust not\b|\bis prohibited\b|금지|해서는 안"),
         ("필수", r"(?i)\bshall\b|\bmust\b|\brequired\b|해야 한다|해야 합니다"),
         ("권장", r"(?i)\bshould\b|\brecommended\b|권장"),
         ("선택", r"(?i)\bmay\b|\boptional\b|할 수 있")]


def create(con) -> None:
    for name, body in TABLES.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {name} ({body})")


def chip(text: str | None, section_text: str = "") -> str:
    """The requirement level named by the words of the line itself (a program, no model)."""
    if NONNORM.search(section_text or "") or NONNORM.search(text or ""):
        return "참고(비규범)"
    for name, rx in CHIPS:
        if re.search(rx, text or ""):
            return name
    return "설명"


def _initials_match(exp: str, abbr: str) -> bool:
    words = [w for w in re.split(r"[\s-]+", exp) if w and w.lower() not in ("of", "and", "to", "the")]
    letters = "".join(w[0].upper() for w in words)
    return letters == abbr or abbr.startswith(letters[:2]) and len(abbr) <= len(words) + 1 and abbr[0] == letters[:1]


def build(con, project=None) -> dict:
    """Terms from glossary sections (the entry lines) and from first uses `Panel Self Refresh (PSR)`."""
    create(con)
    con.execute("DELETE FROM docs.spec_terms")
    sections = con.execute("SELECT source, path, section_id, title, line_from, line_to FROM docs.sections "
                           "ORDER BY source, path, line_from").fetchall()
    glossary = {(s, p): [] for s, p, *_ in sections}
    for s, p, sid, title, a, b in sections:
        if GLOSSARY.search(title or ""):
            glossary[(s, p)].append((a, b))
    rows, seen = [], set()
    chunks = con.execute("SELECT c.source, c.path, c.start_line, c.content, m.section_id, m.page "
                         "FROM docs.chunks c LEFT JOIN docs.chunk_meta m USING (chunk_id) "
                         "ORDER BY c.source, c.path, c.chunk_id").fetchall()
    for source, path, start, content, sid, page in chunks:
        ranges = glossary.get((source, path), [])
        for i, line in enumerate(content.split("\n")):
            no = start + i
            inside = any(a <= no <= b for a, b in ranges) if ranges else False
            m = ENTRY.match(line) if inside else None
            if m and (path, m["abbr"]) not in seen:
                seen.add((path, m["abbr"]))
                rows.append((source, path, m["abbr"], m["exp"].strip(), m["exp"].strip(), sid, page, no, line.strip()[:240]))
        for m in FIRST.finditer(content):
            if (path, m["abbr"]) in seen or not _initials_match(m["exp"], m["abbr"]):
                continue
            seen.add((path, m["abbr"]))
            at = content.count("\n", 0, m.start())
            sentence = re.split(r"(?<=[.!?])\s+", content[max(content.rfind("\n", 0, m.start()), 0):].strip())[0]
            rows.append((source, path, m["abbr"], " ".join(m["exp"].split()), sentence[:300], sid, page,
                         start + at, sentence[:240]))
    if rows:
        con.executemany("INSERT INTO docs.spec_terms VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return {"terms": len(rows)}


def terms_in(con, text: str) -> list[dict]:
    """Terms of the warehouse that the text uses (an abbreviation as a word, or its expansion)."""
    out, seen = [], set()
    for term, expansion, definition, page, path, quote in con.execute(
            "SELECT term, expansion, definition, page, path, quote FROM docs.spec_terms ORDER BY path, line").fetchall():
        if term in seen:
            continue
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])", text) or \
                (expansion and expansion.lower() in text.lower()):
            seen.add(term)
            out.append({"term": term, "expansion": expansion, "definition": definition, "page": page,
                        "path": path, "quote": quote})
    return out


def explain_term(model, item: dict, judge) -> dict:
    """The original definition always; an easy wording only when the verifier agrees it follows from it."""
    if not item or not item.get("definition"):
        return {"term": (item or {}).get("term"), "definition": None, "plain": None, "note": NO_DEFINITION}
    plain = _written(model, "term", f"다음 정의 한 줄만으로 쉬운 풀이를 한 문장으로 쓰라. JSON {{\"text\": ..., \"quote\": ...}}. "
                     f"quote 는 정의에서 글자 그대로 옮긴 부분.\n정의: {item['definition']}", [item["definition"]], judge)
    return {"term": item["term"], "definition": item["definition"], "page": item.get("page"), "plain": plain,
            "note": "" if plain else "쉬운 풀이는 검사를 통과하지 못해 접었습니다"}


def _written(model, role: str, prompt: str, sources: list[str], judge) -> str | None:
    """A model sentence kept only if its quotation is in a source and `judge` says S with a valid quotation."""
    if model is None or judge is None:
        return None
    try:
        data = json.loads(_json(model(role, prompt)))
        text, quote = str(data["text"]).strip(), str(data["quote"])
    except (ValueError, KeyError, TypeError):
        return None
    source = next((s for s in sources if specfacts.quoted(quote, s)), None)
    if not text or source is None:
        return None
    try:
        verdict, said = judge(text, source)
    except Exception:  # a failing verifier keeps nothing
        return None
    return text if verdict == "S" and specfacts.quoted(said or "", source) else None


def _json(text: str) -> str:
    m = re.search(r"\{.*\}", text or "", re.S)
    return m[0] if m else "{}"


# --- what to know first -------------------------------------------------------------------------------

def prerequisites(con, name: str, limit: int = MAX_FIRST) -> list[dict]:
    """Closure of `docs.deps`, the prior procedures, the section's cross references and terms, in order
    (the most basic first), at most `limit`, each with one line of the original and its page."""
    items, seen = [], {name.upper()}

    def add(kind, label, quote, page, section=None, depth=0):
        if label.upper() in seen or not label:
            return
        seen.add(label.upper())
        items.append({"kind": kind, "name": label, "quote": (quote or "").strip().split("\n")[0][:240],
                      "page": page, "section": section, "depth": depth})

    for row in con.execute("SELECT name, key, kind, cond, section, page, quote, depth FROM docs.deps(?) "
                           "ORDER BY depth DESC, key", [name]).fetchall():
        add("deps", row[0] or row[1], row[6] or row[3], row[5], row[4], row[7])
    for row in con.execute("SELECT name, section, page, quote, rank FROM docs.proc_chain(?) WHERE role = 'proc' "
                           "ORDER BY rank DESC", [name]).fetchall():
        add("proc", row[0], row[3], row[2], row[1], row[4])
    for row in con.execute(
            "SELECT DISTINCT x.target FROM docs.fields f "
            "JOIN docs.chunk_meta m ON m.source = f.source AND m.path = f.path AND m.section_id = f.section_id "
            "JOIN docs.xrefs x ON x.chunk_id = m.chunk_id AND x.target_kind = 'section' "
            "WHERE upper(f.name) = upper(?) ORDER BY x.target", [name]).fetchall():
        hit = con.execute("SELECT title, page_from FROM docs.sections WHERE number = ? LIMIT 1", [row[0]]).fetchone()
        if hit:
            add("xref", f"§{row[0]} {hit[0]}", hit[0], hit[1], row[0])
    quote = " ".join(r[0] or "" for r in con.execute(
        "SELECT quote FROM docs.fields WHERE upper(name) = upper(?)", [name]).fetchall())
    for t in terms_in(con, quote + " " + " ".join(i["quote"] for i in items)):
        add("term", f"{t['term']} ({t['expansion']})", t["quote"], t["page"])
    return items[:limit]


# --- a guided path -------------------------------------------------------------------------------------

def cards(con, proc: str, paths=None) -> list[dict]:
    """One card a step: the step's text, what it does (address[bits]=value, by the program), and the lines
    a reason may be written from (edge quotes of the field, the step's own cond / on_fail, same-section lines)."""
    out = []
    if paths is None:  # the edition a question without one would get
        paths = specversions.pick(con, "").paths or None
    steps = [r for r in con.execute(
        "SELECT procedure, step_no, label, text, target, target_name, value_text, cond, on_fail, page, section, path "
        "FROM docs.proc(?) ORDER BY path, proc_key, step_no", [proc]).fetchall()
        if paths is None or r[-1] in {p for _, p in paths}]
    for name, no, label, text, target, target_name, value_text, cond, on_fail, page, section, _ in steps:
        what = f"{target}={value_text}" if target and value_text else (target or "")
        sources = []
        for extra in (cond, on_fail):
            if extra and extra.strip():
                sources.append(extra.strip())
        if target_name:
            for q, in con.execute("SELECT e.quote FROM docs.edges e JOIN docs.fields f ON f.source = e.source "
                                  "AND f.path = e.path AND f.field_key = e.from_key WHERE upper(f.name) = upper(?) "
                                  "AND e.quote IS NOT NULL", [target_name]).fetchall():
                sources.append(q)
            for q, in con.execute("SELECT c.content FROM docs.fields f JOIN docs.chunk_meta m ON m.source = f.source "
                                  "AND m.path = f.path AND m.section_id = f.section_id "
                                  "JOIN docs.chunks c ON c.chunk_id = m.chunk_id WHERE upper(f.name) = upper(?) LIMIT 3",
                                  [target_name]).fetchall():
                sources += [ln.strip() for ln in q.split("\n") if target_name.upper() in ln.upper() and len(ln.strip()) > 20][:3]
        out.append({"proc": name, "step_no": no, "label": label, "text": text, "what": what, "page": page,
                    "section": section, "chip": chip(text), "sources": list(dict.fromkeys(sources)), "why": NO_WHY})
    return out


def write_why(model, card: dict, judge) -> dict:
    """The reason of one step, from its own sources; the fixed sentence unless the verifier passes it."""
    why = None
    if card["sources"]:
        listed = "\n".join(f"- {s}" for s in card["sources"][:6])
        why = _written(model, "learn",
                       f"단계: {card['text']}\n아래 원문에서만 이 단계를 하는 이유를 한 문장으로 쓰라. 원문에 이유가 없으면 "
                       f"{{\"text\": \"\", \"quote\": \"\"}}. JSON {{\"text\": ..., \"quote\": ...}}, quote 는 원문에서 글자 그대로.\n{listed}",
                       card["sources"], judge)
    card = dict(card)
    card["why"] = why or NO_WHY
    card["why_checked"] = bool(why)
    return card


def flow(cards_: list[dict]) -> str:
    """The whole sequence as the ```diagram flowchart of the chat."""
    lines = ["flowchart TD"]
    for c in cards_:
        label = re.sub(r"[\[\]{}()|\"<>]", " ", f"{c['step_no']}. {c['what'] or c['text'][:40]}")[:60].strip()
        lines.append(f"  S{c['step_no']}[{label}]")
    lines += [f"  S{a['step_no']} --> S{b['step_no']}" for a, b in zip(cards_, cards_[1:])]
    return "\n".join(lines)


# --- confusable pairs ----------------------------------------------------------------------------------

STEM = re.compile(r"^(.*?)_(CAP|ENABLE|STATUS|ENABLED|SUPPORTED|ACTIVE|ERROR|MODE)$")


def confusables(con, names: list[str]) -> list[dict]:
    """Pairs of names that are easy to mix up, for the names asked about (edit distance <= 2, the same stem
    with a `_CAP`/`_ENABLE`/`_STATUS` kind of tail, the same name defined differently in another edition)."""
    known = [r[0] for r in con.execute(
        "SELECT DISTINCT name FROM (SELECT name FROM docs.fields UNION SELECT name FROM docs.regs) WHERE name IS NOT NULL").fetchall()]
    out, seen = [], set()
    for name in names:
        up = name.upper()
        for other in known:
            o = other.upper()
            if o == up or frozenset((o, up)) in seen:
                continue
            a, b = STEM.match(up), STEM.match(o)
            why = None
            if specfacts.edit_distance(up, o) <= 2:
                why = "이름이 거의 같음"
            elif a and b and a[1] == b[1] and a[2] != b[2]:
                why = "같은 줄기, 다른 끝말"
            if why:
                seen.add(frozenset((o, up)))
                out.append({"a": name, "b": other, "why": why})
        for item in specversions.conflicts_for(con, [name]):
            key = frozenset((up, f"{item['a_version']}/{item['b_version']}"))
            if key not in seen:
                seen.add(key)
                out.append({"a": name, "b": name, "why": "같은 이름, 판마다 정의가 다름",
                            "versions": specversions.side_by_side(item)})
    return out


def pair_rows(con, pair: dict) -> list[dict]:
    """The two original rows side by side (the newest edition's row of each name); the difference line is `difference`."""
    rows = []
    for name in (pair["a"], pair["b"]):
        r = con.execute(
            "SELECT printf('%05Xh', g.addr_lo), f.name, f.bit_hi, f.bit_lo, f.access, f.reset, s.number, f.page, f.quote, f.path "
            "FROM docs.fields f JOIN docs.regs g USING (source, path, reg_key) "
            "LEFT JOIN docs.sections s ON s.source = f.source AND s.path = f.path AND s.section_id = f.section_id "
            "WHERE upper(f.name) = upper(?) ORDER BY f.path DESC LIMIT 1", [name]).fetchone()
        if r:
            bits = f"[{r[2]}]" if r[2] == r[3] else f"[{r[2]}:{r[3]}]"
            rows.append({"name": name, "address": r[0], "field": r[1], "bits": bits, "access": r[4], "reset": r[5],
                         "section": r[6], "page": r[7], "quote": r[8], "path": r[9]})
    return rows


def difference(model, pair: dict, rows: list[dict], judge) -> str:
    """One line of difference from the two rows only; none unless the verifier passes it."""
    sources = [r["quote"] for r in rows if r.get("quote")]
    if len(sources) < 2:
        return ""
    text = _written(model, "learn",
                    f"{pair['a']} 와 {pair['b']} 의 차이를 아래 두 원문만으로 한 문장 써라. JSON {{\"text\": ..., \"quote\": ...}}.\n"
                    + "\n".join(f"- {s}" for s in sources), sources, judge)
    return text or ""


def settings(on: bool) -> dict:
    """What turns on with learner mode."""
    return {"grounded_only": on, "facts_first": on, "level_chips": on, "terms": on, "prerequisites": on,
            "answer_anyway": not on, "closing": CLOSING if on else ""}
