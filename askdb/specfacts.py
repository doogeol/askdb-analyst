"""The answer frame: facts by the program, explanation by the model (docs/design-spec-trust.md §2, §3.4, §4).

Before any model call the question is read for addresses, `UPPER_NAME`s, procedure names and terms; each is
resolved in the warehouse (`docs.reg`, `docs.field`, `docs.deps`, `docs.proc`, `docs.spec_terms`). What resolves
becomes numbered fact rows `F1..Fn` (program text, with section, page, quote and how many extraction
witnesses agree); a value the model needs it writes as `{F3}` and the program fills it. Names that do not
resolve are asked about, and a question with no ground at all gets no model call. A sentence that fails the
deterministic check is rewritten once. The checks themselves (C1..C9, `facts`, `quoted`) are
`spectrust`; this module only calls them, with a plain stand-in when that file is not there.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from . import specversions

LIMIT = 4000
CALL_CAP = 6  # model calls of one answer (§8.2)
QUOTE = 160
NAME = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![A-Za-z0-9_])")
ADDR = re.compile(r"(?<![A-Za-z0-9_])(?:0x[0-9A-Fa-f]{1,8}|[0-9A-Fa-f]{3,8}h)(?![A-Za-z0-9_])")
CUES = {
    "value": r"비트|값|권한|reset|리셋|주소|bits?\b|values?\b|access|address|default|offset|\bRW\b|\bRO\b",
    "deps": r"전에|조건|언제|선행|valid|before|prerequisite|require|필요|only when|gated|prior",
    "affects": r"바꾸면|영향|affect|changing|바뀌",
    "order": r"순서|절차|다음|어떻게|단계|sequence|procedure|steps?\b|how\b",
    "meaning": r"무엇|약어|뜻|의미|mean|stand for|what is|what does",
}
TRUST_RULE = """[스펙 답 규칙]
① 사실 칸은 프로그램이 따로 보여 주니 되풀이하지 말고, 그 사이의 관계·이유·주의만 설명하라.
② 값(주소·비트·시간 따위)을 말해야 하면 숫자를 쓰지 말고 {F3} 처럼 사실 행 번호를 써라(프로그램이 채운다).
③ 모든 문장 끝에 [n](조각 번호) 또는 {Fn}. 붙일 수 없는 문장은 쓰지 마라.
④ 근거에 없으면 "근거에 없음"이라고 써라. 두 문서의 값이 다르면 둘 다 보이고 하나를 고르지 마라.
⑤ 인용문은 원문 글자 그대로 큰따옴표 안에 써라.
⑥ 그림에서 읽은 내용은 그렇게 밝히고, 숫자는 원문에 있을 때만 단정한다."""
NONE_TEXT = "이 문서들에서 근거를 찾지 못했습니다"


def quoted(quote: str, source: str) -> bool:
    """`spectrust.quoted` when piece 1 is there, else the same idea: a substring after the spaces and a
    hyphen at a line end are normalised."""
    try:
        from . import spectrust

        return bool(spectrust.quoted(quote, source))
    except ImportError:
        pass

    def norm(t: str) -> str:
        return " ".join(re.sub(r"-\s*\n\s*", "", t or "").split()).lower()

    q = norm(quote)
    return bool(q) and q in norm(source)


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


@dataclass
class Row:
    n: int
    kind: str  # field | dep | step | term | conflict | fixed
    text: str
    value: str = ""
    section: str | None = None
    page: int | None = None
    quote: str = ""
    agree: str | None = None
    path: str | None = None
    key: str | None = None
    added: bool = False  # put in because the search missed its section (§4.2)

    def line(self) -> str:
        where = ", ".join(x for x in (f"§{self.section}" if self.section else "", f"{self.page}쪽" if self.page else "") if x)
        extra = f" · 근거 {self.agree}" if self.agree else ""
        return f"F{self.n} {self.text}" + (f" ({where})" if where else "") + extra


@dataclass
class Frame:
    intents: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    resolved: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)  # {name, candidates, text}
    label: str = ""
    truncated: int = 0
    notes: list = field(default_factory=list)

    def text(self) -> str:
        """The fact block for the model and the screen, at most LIMIT characters."""
        out, used = [], 0
        for i, row in enumerate(self.rows):
            line = row.line()
            if used + len(line) + 1 > LIMIT:
                self.truncated = len(self.rows) - i
                out.append(f"… 사실 행 {self.truncated}개는 길이 때문에 잘렸습니다")
                break
            out.append(line)
            used += len(line) + 1
        return "\n".join(out)

    def to_dict(self) -> dict:
        return {"intents": self.intents, "label": self.label, "resolved": self.resolved,
                "unresolved": self.unresolved, "rows": [asdict(r) for r in self.rows], "truncated": self.truncated}


def _intents(question: str, names: list, procs: list, terms: list) -> list[str]:
    found = [k for k, rx in CUES.items() if re.search(rx, question, re.I)]
    if not found:
        found = ["value"] if names else ["order"] if procs else ["meaning"] if terms else []
    return found


def _known(con) -> dict[str, str]:
    """name (upper) -> where it is, for asking `did you mean`."""
    out = {}
    for name, addr, bits in con.execute(
            "SELECT f.name, printf('%05Xh', r.addr_lo), CASE WHEN f.bit_hi = f.bit_lo THEN f.bit_hi::VARCHAR "
            "ELSE f.bit_hi || ':' || f.bit_lo END FROM docs.fields f JOIN docs.regs r USING (source, path, reg_key) "
            "WHERE f.name IS NOT NULL").fetchall():
        out.setdefault(name.upper(), f"{name}({addr}[{bits}])")
    for name, addr in con.execute("SELECT name, printf('%05Xh', addr_lo) FROM docs.regs WHERE name IS NOT NULL").fetchall():
        out.setdefault(name.upper(), f"{name}({addr})")
    return out


def _candidates(name: str, known: dict) -> list[str]:
    up = name.upper()
    head = up.split("_")[0]
    scored = []
    for k, label in known.items():
        d = edit_distance(up, k)
        if d <= 2 or (k.split("_")[0] == head and d <= 6):
            scored.append((d, k, label))
    return [label for _, _, label in sorted(scored)[:3]]


def ask_text(name: str, candidates: list[str]) -> str:
    if candidates:
        return f"`{name}` 은 이 문서에 없습니다. " + " · ".join(f"`{c}`" for c in candidates) + " 중 하나입니까?"
    return f"`{name}` 은 이 문서에 없는 이름입니다."


def _agree(con, path, key) -> str | None:
    if not key:
        return None
    try:
        row = con.execute("SELECT agree FROM docs.trust_rows WHERE path = ? AND key = ? LIMIT 1", [path, key]).fetchone()
    except Exception:  # piece 1's table may not exist
        return None
    return row[0] if row else None


def _clip(text: str | None) -> str:
    return " ".join((text or "").split())[:QUOTE]


def build(con, question: str) -> Frame:
    """The frame of a question: no model, a few queries."""
    frame = Frame()
    chosen = specversions.pick(con, question) if _has(con, "spec_docs") else specversions.Selection()
    allowed = set(chosen.paths) if chosen.paths else None
    frame.label = chosen.label
    names = list(dict.fromkeys(NAME.findall(question)))
    addrs = list(dict.fromkeys(ADDR.findall(question)))
    low = question.lower()
    procs = [(s, p, n) for s, p, n in con.execute("SELECT source, path, name FROM docs.procs").fetchall()
             if n and n.lower() in low]
    terms = [t for t in con.execute("SELECT DISTINCT term FROM docs.spec_terms").fetchall()
             if re.search(r"(?<![A-Za-z0-9_])" + re.escape(t[0]) + r"(?![A-Za-z0-9_])", question)]
    frame.intents = _intents(question, names + addrs, procs, terms)
    known = None
    rows: list[Row] = []

    def ok(source, path) -> bool:
        return allowed is None or (source, path) in allowed

    for token in names + addrs:
        regs = _lookup(con, token)
        regs = [r for r in regs if ok(r["source"], r["path"])]
        if not regs and not _is_proc_name(con, token):
            known = known or _known(con)
            cands = _candidates(token, known) if token in names else []
            frame.unresolved.append({"name": token, "candidates": cands, "text": ask_text(token, cands)})
            continue
        frame.resolved.append(token)
        if "value" in frame.intents or not ({"deps", "affects", "order"} & set(frame.intents)):
            rows += _value_rows(con, token, regs)
        for kind, macro in (("deps", "deps"), ("affects", "affects")):
            if kind in frame.intents:
                rows += _dep_rows(con, token, macro, ok)
    for source, path, name in procs:
        if not ok(source, path):
            continue
        if name not in frame.resolved:
            frame.resolved.append(name)
        if "order" in frame.intents or not frame.intents:
            rows += _step_rows(con, name)
    for (term,) in terms:
        for r in con.execute("SELECT path, term, expansion, definition, section, page, quote FROM docs.spec_term(?)", [term]).fetchall():
            frame.resolved.append(term)
            rows.append(Row(0, "term", f"{r[1]} = {r[2]}: {_clip(r[3])}", r[2] or "", r[4], r[5], _clip(r[6]), None, r[0], r[1]))
    rows += _conflict_rows(con, names + addrs, allowed)
    seen, out = set(), []
    for row in rows:
        mark = (row.kind, row.text)
        if mark not in seen:
            seen.add(mark)
            out.append(row)
    for i, row in enumerate(out, 1):
        row.n = i
    frame.rows = out
    return frame


def _has(con, name: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'docs' AND table_name = ?",
                            [name]).fetchone()[0])


def _is_proc_name(con, token: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM docs.procs WHERE contains(lower(name), lower(?))", [token]).fetchone()[0])


def _lookup(con, token: str) -> list[dict]:
    cols = ("source", "path", "reg_key", "addr", "reg", "field_key", "hi", "lo", "field", "access", "reset", "reserved",
            "section", "page", "quote")
    sql = ("SELECT r.source, r.path, r.reg_key, printf('%05Xh', r.addr_lo), r.name, f.field_key, f.bit_hi, f.bit_lo, f.name, "
           "coalesce(f.access, r.access), f.reset, f.reserved, s.number, coalesce(f.page, r.page), coalesce(f.quote, r.quote) "
           "FROM docs.regs r LEFT JOIN docs.fields f ON f.source = r.source AND f.path = r.path AND f.reg_key = r.reg_key "
           "LEFT JOIN docs.sections s ON s.source = r.source AND s.path = r.path AND s.section_id = coalesce(f.section_id, r.section_id) "
           "WHERE upper(r.name) = upper(?) OR upper(f.name) = upper(?) OR (docs.hex(?) IS NOT NULL AND "
           "r.addr_lo <= docs.hex(?) AND docs.hex(?) <= r.addr_hi) ORDER BY r.path, r.addr_lo, f.bit_hi DESC")
    return [dict(zip(cols, row)) for row in con.execute(sql, [token] * 5).fetchall()]


def _bits(r: dict) -> str:
    if r["hi"] is None:
        return ""
    return f"[{r['hi']}]" if r["hi"] == r["lo"] else f"[{r['hi']}:{r['lo']}]"


def _value_rows(con, token: str, regs: list[dict]) -> list[Row]:
    out = []
    only = [r for r in regs if r["field"] and r["field"].upper() == token.upper()] or regs
    for r in only[:12]:
        if r["field"] is None:
            out.append(Row(0, "field", f"{r['addr']} {r['reg']} {r['access'] or ''}".strip(), r["addr"], r["section"],
                           r["page"], _clip(r["quote"]), _agree(con, r["path"], r["reg_key"]), r["path"], r["reg_key"]))
            continue
        vals = con.execute("SELECT string_agg(value_text || '=' || meaning, '; ' ORDER BY line) FROM docs.field_values "
                           "WHERE path = ? AND source = ? AND field_key = ?", [r["path"], r["source"], r["field_key"]]).fetchone()[0]
        text = f"{r['addr']}{_bits(r)} {r['field']} {r['access'] or ''}"
        if r["reset"]:
            text += f" reset {r['reset']}"
        if r["reserved"]:
            text += " (예약)"
        if vals:
            text += f" · 값 {vals}"
        out.append(Row(0, "field", text.strip(), f"{r['addr']}{_bits(r)}", r["section"], r["page"], _clip(r["quote"]),
                       _agree(con, r["path"], r["field_key"]), r["path"], r["field_key"]))
    return out


def _dep_rows(con, token: str, macro: str, ok) -> list[Row]:
    out = []
    rows = con.execute(f"SELECT path, depth, key, name, kind, via, cond, section, page, quote FROM docs.{macro}(?) "
                       f"WHERE depth <= 2 ORDER BY depth, key", [token]).fetchall()
    for path, depth, key, name, kind, via, cond, section, page, quote in rows:
        arrow = "←" if macro == "deps" else "→"
        cond_text = f" (조건: {cond}, 깊이 {depth})" if cond else f" (깊이 {depth})"
        out.append(Row(0, "dep", f"{token} {arrow} {kind} {name or key}{cond_text}", cond or "", section, page,
                       _clip(quote), _agree(con, path, key), path, key))
    return out


def _step_rows(con, name: str) -> list[Row]:
    out = []
    for r in con.execute("SELECT path, proc_key, step_no, label, text, target, value_text, timeout_text, timeout_us, cond, on_fail, "
                         "section, page FROM docs.proc(?) ORDER BY path, proc_key, step_no", [name]).fetchall():
        path, key, no, label, text, target, vtext, ttext, tus, cond, fail, section, page = r
        what = f"{target}={vtext}" if target and vtext else (target or "")
        if ttext and tus is None:
            fig = con.execute("SELECT f.label, f.page FROM docs.figures f JOIN docs.sections s ON s.source = f.source AND "
                              "s.path = f.path AND s.section_id = f.section_id WHERE s.number = ? LIMIT 1", [section]).fetchone()
            value = f"그림 {fig[0]}({fig[1]}쪽)에만 있음 — 스펙 글에는 수치 없음" if fig else \
                f"{ttext}: 스펙 글에는 수치 없음"
            out.append(Row(0, "fixed", f"{name} 단계 {no}: {value}", value, section, page, _clip(text), None, path, key))
            continue
        value = " ".join(x for x in (ttext or what,) if x)
        if cond:
            value += f" ({cond} 일 때, 단계 {no})"
        text_line = f"{name} 단계 {no}: {_clip(text)}"
        if fail:
            text_line += f" · 실패 시 {fail}"
        out.append(Row(0, "step", text_line, value.strip(), section, page, _clip(text), None, path, f"{key}#{no}"))
    return out


def _conflict_rows(con, tokens: list[str], allowed) -> list[Row]:
    if not tokens or not _has(con, "conflicts"):
        return []
    out = []
    for item in specversions.conflicts_for(con, tokens, allowed):
        out.append(Row(0, "conflict", f"문서마다 다름: {item['key']} — {specversions.side_by_side(item)}",
                       specversions.side_by_side(item), None, item["a_page"], _clip(item["a_quote"]), "low", item["path"],
                       item["key"]))
    for band in specversions.errata_bands(con, tokens, allowed):
        out.append(Row(0, "conflict", band["text"], "", None, band["page"], "", None, band["path"], None))
    return out


# --- filling, gates, retrieval checks, the one rewrite -----------------------------------------------------

def fill(text: str, frame: Frame) -> tuple[str, list[str]]:
    """Replace each `{F3}` by the value of that fact row; the numbers that are not rows come back as missing."""
    by_n = {r.n: r for r in frame.rows}
    missing = []

    def sub(m):
        row = by_n.get(int(m[1]))
        if row is None or not (row.value or row.text):
            missing.append(m[0])
            return m[0]
        return row.value or row.text

    return re.sub(r"\{F(\d+)\}", sub, text), missing


@dataclass
class Gate:
    kind: str  # ok | ask | none
    text: str = ""
    candidates: list = field(default_factory=list)


def gate(frame: Frame, top_score: float | None = None, floor: float | None = None, nearest=()) -> Gate:
    """Before any model call (§2.3, §4.1). Nothing resolves and the best hit is under the floor: no ground at
    all, with the three nearest sections. Names that do not resolve: ask. Otherwise go on."""
    if frame.unresolved and not frame.resolved:
        if top_score is not None and floor is not None and top_score < floor:
            return Gate("none", NONE_TEXT, list(nearest)[:3])
        return Gate("ask", " ".join(u["text"] for u in frame.unresolved), [c for u in frame.unresolved for c in u["candidates"]])
    if frame.unresolved:
        return Gate("ask", " ".join(u["text"] for u in frame.unresolved), [c for u in frame.unresolved for c in u["candidates"]])
    if not frame.resolved and top_score is not None and floor is not None and top_score < floor:
        return Gate("none", NONE_TEXT, list(nearest)[:3])
    return Gate("ok")


def missed(frame: Frame, evidence_sections) -> int:
    """§4.2: a resolved name whose definition's section is not among the evidence still shows (its row is
    in the frame); mark those rows and count them for the report."""
    have = {str(s) for s in evidence_sections}
    n = 0
    for row in frame.rows:
        if row.kind in ("field", "step", "dep") and row.section and str(row.section) not in have:
            row.added = True
            n += 1
    return n


def queries(question: str, frame: Frame, expansions: dict | None = None) -> list[str]:
    """The three queries of §4.3: as asked; only the resolved names and addresses; with abbreviations spelled out."""
    found = " ".join(frame.resolved)
    spelled = question
    for abbr, full in (expansions or {}).items():
        spelled = re.sub(r"(?<![A-Za-z0-9_])" + re.escape(abbr) + r"(?![A-Za-z0-9_])", f"{full} ({abbr})", spelled)
    return [q for q in dict.fromkeys([question, found, spelled]) if q.strip()]


def shake(question: str, frame: Frame, search, expansions=None, low: float = 0.5) -> dict:
    """`search(query) -> list of section ids`. Overlap of the top sets of the queries; when low the union is
    the evidence and the answer is told `검색이 흔들림`. No model."""
    sets = [set(search(q)) for q in queries(question, frame, expansions)]
    sets = [s for s in sets if s]
    if len(sets) < 2:
        return {"overlap": 1.0, "shaky": False, "sections": sorted(sets[0]) if sets else []}
    worst = min(len(a & b) / len(a | b) for i, a in enumerate(sets) for b in sets[i + 1:])
    union = sorted(set().union(*sets), key=str)
    return {"overlap": round(worst, 2), "shaky": worst < low, "sections": union if worst < low else sorted(sets[0], key=str)}


def floor_of(hit_scores: list[float], none_scores: list[float], default: float = 0.0) -> float:
    """The floor of a document set from graded questions: between the weak end of right hits and the strong
    end of `none` questions (the weak end of hits when they do not overlap)."""
    if not hit_scores:
        return default
    hits = sorted(hit_scores)
    weak = hits[max(0, int(len(hits) * 0.1) - 0)]
    if not none_scores:
        return weak * 0.8
    strong = sorted(none_scores)[min(len(none_scores) - 1, int(len(none_scores) * 0.9))]
    return (weak + strong) / 2 if strong < weak else weak


class Budget:
    """At most CALL_CAP model calls for one answer; `use()` is False once spent."""

    def __init__(self, cap: int = CALL_CAP):
        self.cap, self.used = cap, 0

    def use(self, n: int = 1) -> bool:
        if self.used + n > self.cap:
            return False
        self.used += n
        return True


def rewrite(model, answer: str, bad: list[dict], frame: Frame, check, budget: Budget | None = None) -> dict:
    """The one rewrite (§3.4). `bad` = [{text, reason}] of the sentences with a deterministic failure;
    the answering model gets only those, the reason and the true fact rows, and fixes or deletes them.
    `check(text) -> list of still failing {text, reason}` is the deterministic check again, nothing else;
    what still fails is folded, there is no second try."""
    budget = budget or Budget()
    if not bad or not budget.use():
        return {"text": answer, "folded": bad, "rewritten": False}
    prompt = ("다음 문장은 근거와 맞지 않습니다. 사실 행에 맞게 고치거나, 고칠 수 없으면 지우세요. 전체 답을 다시 쓰고 "
              "다른 문장은 그대로 두세요.\n\n사실 행:\n" + frame.text() + "\n\n문제 문장:\n"
              + "\n".join(f"- {b['text']}  ← {b['reason']}" for b in bad) + "\n\n전체 답:\n" + answer)
    try:
        new = model("answer", prompt)
    except Exception:  # the answer stays, the sentences fold
        return {"text": answer, "folded": bad, "rewritten": False}
    return {"text": new, "folded": check(new), "rewritten": True}


# --- the hook of the answer pipeline ------------------------------------------------------------------------

def extra_hook(project, hub, node, data) -> tuple[list[str], None, dict]:
    """`ctx.extra_hooks`: the rule and the fact rows go with a question about a spec; nothing is added, and
    nothing fails, for a project with no spec documents."""
    question = str((data or {}).get("question") or "")
    try:
        import duckdb

        con = duckdb.connect(str(project.warehouse), read_only=True)
    except Exception:
        return [], None, {}
    try:
        if not _has(con, "regs") or not con.execute("SELECT count(*) FROM docs.regs").fetchone()[0]:
            return [], None, {}
        frame = build(con, question)
        if not frame.rows and not frame.unresolved:
            return [], None, {}
        notes = [TRUST_RULE]
        if frame.rows:
            notes.append("[사실 칸 — 프로그램이 창고에서 읽음]\n" + frame.text())
        if frame.label:
            notes.append(f"[판] 답 머리에 `{frame.label}` 을 적는다.")
        if (data or {}).get("learner") or _learner(project):
            from . import speclearn

            notes.append("[학습자 모드] 근거에서 확인되는 것만 쉽게 풀어 쓴다. 이유가 원문에 없으면 "
                         f"`{speclearn.NO_WHY}`.")
        fields = {"spec_frame": frame.to_dict()}
        held = gate(frame)
        if held.kind != "ok":  # answered without the model (§2.3): see `gated`
            fields["spec_gate"] = {"kind": held.kind, "text": held.text, "candidates": held.candidates[:10]}
        return notes, None, fields
    except Exception:  # a frame that fails never stops the question
        return [], None, {}
    finally:
        con.close()


def _learner(project) -> bool:
    """The project's learner-mode switch (web_spectrust)."""
    try:
        from .web_spectrust import learner_on

        return learner_on(project)
    except Exception:
        return False


def gated(entry: dict) -> dict | None:
    """The fields of `agent.Answer` for a spec question the gate held (no model is called): a name that
    resolves to nothing asks back with the nearest names; no ground at all says so. None to go on."""
    held = entry.get("spec_gate") if isinstance(entry, dict) else None
    if not isinstance(held, dict) or held.get("kind") not in ("ask", "none"):
        return None
    if held["kind"] == "ask":
        return {"text": "", "clarification": str(held.get("text") or "")[:2000]}
    return {"text": str(held.get("text") or NONE_TEXT)[:2000]}


def frame_for_trust(stored: dict | None) -> dict | None:
    """`Frame.to_dict()` as kept with the question, in the shape spectrust.verify reads (trust-contract.md:
    rows with "id": "Fn")."""
    if not isinstance(stored, dict) or not stored.get("rows"):
        return None
    rows = []
    for row in stored["rows"]:
        if isinstance(row, dict) and isinstance(row.get("n"), int):
            rows.append({"id": f"F{row['n']}", "kind": row.get("kind"), "text": row.get("text") or "",
                         "source": row.get("source"), "path": row.get("path"), "page": row.get("page"),
                         "section": row.get("section"), "key": row.get("key"), "quote": row.get("quote") or "",
                         "agree": row.get("agree")})
    return {"rows": rows} if rows else None
