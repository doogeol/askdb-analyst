"""Model verifier for spec answers (design-spec-trust.md 3.3, 5.1 R2/R3, 5.3).

The only thing this module needs from a model is `model(role, prompt) -> str`; the real connection
is wrapped by the caller (no network path is made here). Every model output that claims a decision
must carry a quote, and the quote must be a substring of the text the model was given
(`spectrust.quoted`); a verdict without such a quote is `void` and never counts as support.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

try:  # piece 1 owns the normalisation; the fallback keeps this file testable on its own
    from .spectrust import quoted as _quoted
except Exception:  # pragma: no cover - until spectrust lands
    _quoted = None

SIZE = 6            # claims per J1 call
MAX_FINDINGS = 5    # J2 findings per answer
MIN_CATCH = 0.7     # a judge below this catch rate on planted errors is switched off
ANSWER_CAP = 6      # model calls for one answer, the answer itself included
JUDGE_CAP = ANSWER_CAP - 1
MIN_QUOTE = 3
ROW_GROUP = 4       # rows re-read per call


def quoted(quote: str, text: str) -> bool:
    quote = (quote or "").strip()
    if len(quote) < MIN_QUOTE:
        return False
    if _quoted is not None:
        return bool(_quoted(quote, text))
    return _norm(quote) in _norm(text)


def _norm(text: str) -> str:
    text = re.sub(r"-\s*\n\s*", "", text or "")
    return re.sub(r"\s+", " ", text).strip()


class CapExceeded(RuntimeError):
    pass


class Meter:
    """Counts calls and refuses past the cap. Wrap a model once per task."""

    def __init__(self, model, cap: int):
        self.model, self.cap, self.calls = model, cap, 0

    def __call__(self, role: str, prompt: str) -> str:
        if self.calls >= self.cap:
            raise CapExceeded(f"{self.cap} calls")
        self.calls += 1
        return self.model(role, prompt)


@dataclass
class Judgement:
    verdict: str  # 'S' | 'N' | 'U' | 'void'
    quote: str = ""
    note: str = ""


@dataclass
class Finding:
    kind: str       # 틀림 | 빠짐 | 가정
    claim: int | None  # 0-based claim index, None for a missing piece
    quote: str
    note: str = ""
    valid: bool = False
    why: str = ""


def _ask(model, role: str, prompt: str) -> str | None:
    try:
        out = model(role, prompt)
    except Exception:  # a failing model is a void verdict, never a failing answer
        return None
    return out if isinstance(out, str) else None


def parse_json(text: str | None):
    """The first JSON array or object in a model reply (code fences and chatter tolerated)."""
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text)
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            value, _ = decoder.raw_decode(text[m.start():])
            return value
        except ValueError:
            continue
    return None


def _items(value, key: str | None = None) -> list:
    if isinstance(value, dict):
        value = value.get(key) if key else None
    return value if isinstance(value, list) else []


# --- J1: support judgement ---------------------------------------------------------------------

J1_RULE = (
    "You are checking whether a text supports a sentence. You see only the sentence and the text; "
    "use nothing you remember. For each item answer S (the text supports the sentence), N (the text "
    "contradicts it or says otherwise) or U (the text does not let you know). For S and N quote the "
    "deciding words EXACTLY as they appear in the text. Reply with a JSON array only: "
    '[{"n": 1, "v": "S", "q": "deciding words"}].\n')


def _entail_prompt(batch: list[tuple[int, str, str]]) -> str:
    parts = [J1_RULE]
    for n, (_, claim, text) in enumerate(batch, 1):
        parts.append(f"[{n}]\n주장: {claim}\n원문: {text}\n[/{n}]\n")
    return "\n".join(parts)


def entail(model, pairs: list[tuple[str, str]], seed: int = 0, role: str = "judge") -> list[Judgement]:
    """J1. `pairs` = (claim, cited text) in order; the result has the same order. Items go to the
    model in a shuffled order, six per call, each with only its own text."""
    out = [Judgement("void", note="no reply")] * len(pairs)
    order = list(range(len(pairs)))
    random.Random(seed).shuffle(order)
    for start in range(0, len(order), SIZE):
        batch = [(i, pairs[i][0], pairs[i][1]) for i in order[start:start + SIZE]]
        raw = _ask(model, role, _entail_prompt(batch))
        by_n = {}
        for row in _items(parse_json(raw)):
            if isinstance(row, dict) and isinstance(row.get("n"), int):
                by_n.setdefault(row["n"], row)
        for n, (i, _, text) in enumerate(batch, 1):
            out[i] = _judgement(by_n.get(n), text)
    return out


def _judgement(row, text: str) -> Judgement:
    if not isinstance(row, dict):
        return Judgement("void", note="no answer for this item")
    verdict, quote = str(row.get("v", "")).strip().upper(), str(row.get("q") or "")
    if verdict == "U":
        return Judgement("U", note=str(row.get("q") or ""))
    if verdict not in ("S", "N"):
        return Judgement("void", note="unknown verdict")
    if not quoted(quote, text):
        return Judgement("void", quote, "deciding quote is not in the text")
    return Judgement(verdict, quote)


# --- J2: adversarial pass ----------------------------------------------------------------------

J2_RULE = (
    "Find mistakes in the answer below using ONLY the given evidence: wrong statements (틀림), missing "
    "conditions that the evidence states (빠짐), and assumptions the evidence does not state (가정). "
    f"At most {MAX_FINDINGS}. Each needs a deciding quote copied EXACTLY from the evidence. Reply with "
    'a JSON array only, [] if none: [{"kind": "틀림", "claim": 2, "q": "quote", "note": "why"}]. '
    "claim is the sentence number, or null for a missing condition.\n")


def attack(model, question: str, claims: list[dict], evidence: dict[str, str], role: str = "judge") -> list[Finding]:
    """J2. `claims` = [{"text", "cites": [ids]}]; `evidence` = {id: text} of what was cited and the
    fact rows. Returns every finding; `valid` and `why` say whether it counts."""
    body = "\n".join(f"{i}. {c['text']}  (cites {', '.join(map(str, c.get('cites', []))) or '-'})"
                     for i, c in enumerate(claims, 1))
    ev = "\n".join(f"<{k}>\n{v}\n</{k}>" for k, v in evidence.items())
    raw = _ask(model, role, f"{J2_RULE}\n질문: {question}\n\n답:\n{body}\n\n근거:\n{ev}\n")
    cited = {str(c) for claim in claims for c in claim.get("cites", [])}
    found: list[Finding] = []
    for row in _items(parse_json(raw))[:MAX_FINDINGS]:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind", "")).strip()
        n = row.get("claim")
        idx = n - 1 if isinstance(n, int) and 1 <= n <= len(claims) else None
        f = Finding(kind, idx, str(row.get("q") or ""), str(row.get("note") or ""))
        home = [k for k, v in evidence.items() if quoted(f.quote, v)]
        if kind not in ("틀림", "빠짐", "가정"):
            f.why = "unknown kind"
        elif not home:
            f.why = "quote is not in the evidence"
        elif kind == "빠짐" and any(k in cited for k in map(str, home)):
            f.why = "the quoted line is already cited"
        elif kind != "빠짐" and idx is None:
            f.why = "no sentence named"
        else:
            f.valid = True
        found.append(f)
    return found


# --- cross-model judging of one answer ---------------------------------------------------------

def pick_judges(models: dict, judges: list[str], answer_id: str | None) -> tuple[list[str], str]:
    """Order the usable judge ids: ones other than the answering model first. Returns (ids,
    independence) with independence 'cross' | 'same' | 'none'."""
    usable = [j for j in judges if j in models]
    if not usable:
        return [], "none"
    other = [j for j in usable if j != answer_id]
    if other:
        return other, "cross"
    return usable[:1], "same"


def judge_answer(question: str, claims: list[dict], evidence: dict[str, str], models: dict,
                 judges: list[str], answer_id: str | None = None, cap: int = JUDGE_CAP,
                 seed: int = 0) -> dict:
    """J1 + J2 by the first judge, then one more J1 by a second judge only on the sentences that
    failed or were flagged. `claims` = [{"text", "cites", "source"}] where source is the cited
    text (cited lines +-2 or the fact row). Never raises."""
    ids, independence = pick_judges(models, judges, answer_id)
    res = {"independence": independence, "judges": ids[:2], "calls": 0, "findings": [],
           "claims": [{"mark": "off", "label": "결정적 검사만", "j1": None, "second": None, "findings": []}
                      for _ in claims]}
    if not ids or not claims:
        return res
    first = Meter(models[ids[0]], cap)
    pairs = [(c["text"], c.get("source", "")) for c in claims]
    try:
        j1 = entail(first, pairs, seed)
        finds = attack(first, question, claims, evidence)
    except CapExceeded:  # entail swallows model errors; the meter only trips here
        j1, finds = [Judgement("void", note="cap")] * len(claims), []
    used = first.calls
    res["findings"] = finds
    hot = set()
    for i, j in enumerate(j1):
        if j.verdict in ("N", "void"):
            hot.add(i)
    for f in finds:
        if f.valid and f.claim is not None:
            hot.add(f.claim)
    second_j: dict[int, Judgement] = {}
    if len(ids) > 1 and hot and used < cap:
        second = Meter(models[ids[1]], cap - used)
        order = sorted(hot)
        for i, j in zip(order, entail(second, [pairs[i] for i in order], seed + 1)):
            second_j[i] = j
        used += second.calls
    res["calls"] = used
    for i, c in enumerate(res["claims"]):
        c["j1"], c["second"] = j1[i], second_j.get(i)
        c["findings"] = [f for f in finds if f.valid and f.claim == i]
        c["mark"], c["label"] = _mark(c, independence, bool(second_j) or len(ids) > 1)
    return res


def _mark(c: dict, independence: str, has_second: bool) -> tuple[str, str]:
    j1, second, findings = c["j1"], c["second"], c["findings"]
    wrong = [f for f in findings if f.kind == "틀림"]
    other = [f for f in findings if f.kind != "틀림"]
    bad = j1.verdict == "N" or bool(wrong)
    if bad:
        if second is None:
            return "fail", "판정 모델이 근거와 맞지 않다고 봄"
        if second.verdict == "N":
            return "fail", "판정 모델 둘이 근거와 맞지 않다고 봄"
        return "warn", "판정 모델끼리 갈림"
    if j1.verdict in ("U", "void"):
        if second is not None and second.verdict == "S":
            return "warn", "판정 모델끼리 갈림"
        return "warn", "근거로는 알 수 없음" if j1.verdict == "U" else "판정이 무효(결정 인용문 없음)"
    if other:
        return "warn", "근거에 없는 가정 또는 빠진 조건 지적"
    if independence == "same":
        return "part", "같은 모델이 검사"
    return "pass", "판정 모델 둘" if second is not None and second.verdict == "S" else "판정 모델 통과"


def label_of(res: dict) -> str:
    """The line for the answer tag from the model part only."""
    if res["independence"] == "none":
        return "결정적 검사만"
    marks = [c["mark"] for c in res["claims"]]
    if "fail" in marks:
        return f"근거와 다른 문장 {marks.count('fail')}"
    if "warn" in marks:
        return f"일부 미확인 {marks.count('warn')}"
    return "같은 모델이 검사" if res["independence"] == "same" else "판정 모델 검사 통과"


# --- planted-error calibration (T3) --------------------------------------------------------------

def calibrate(model, planted: list[tuple[str, str]], clean: list[tuple[str, str]], seed: int = 0) -> dict:
    """`planted` = wrong claims with their (true) source text, `clean` = right ones. A judge catches
    a planted claim when it answers a valid N or U; void and S do not count. Below MIN_CATCH the
    judge is off."""
    meter = Meter(model, 10 ** 6)
    out = entail(meter, planted + clean, seed)
    bad, good = out[:len(planted)], out[len(planted):]
    caught = sum(j.verdict in ("N", "U") for j in bad)
    false = sum(j.verdict != "S" for j in good)
    catch = caught / len(bad) if bad else 0.0
    return {"catch": round(catch, 3), "false_alarm": round(false / len(good), 3) if good else 0.0,
            "planted": len(bad), "clean": len(good), "calls": meter.calls, "ok": bool(bad) and catch >= MIN_CATCH}


# --- R2 / R3: questions and their solving --------------------------------------------------------

GRAMMAR = ("Answers use this grammar, one token per fact: reg:00170h=NAME field:00170h[3:2]=NAME val:NAME=01b "
           "acc:NAME=RW reset:NAME=0 order:A<B<C next:A>B pre:A<-B excl:A!B time:NAME=200us sec:§3.5 "
           "def:TERM=words none:words (none: when the text does not answer).\n")
AUTHOR_RULE = (
    "Read this specification text. Write up to 3 questions that this text alone answers fully, each "
    "with its answer as a list of grammar tokens and the deciding words copied EXACTLY from the text. "
    "kind is one of: addr name bits acc reset value next order time prereq rev excl loc term. " + GRAMMAR +
    'Reply with a JSON array only: [{"q": "question", "gold": ["field:00170h[3:2]=NAME"], "quote": "words", "kind": "bits"}].\n')
SOLVE_RULE = (
    "Answer the question using ONLY the text, as a list of grammar tokens, and copy the deciding words "
    'EXACTLY. ' + GRAMMAR + 'JSON only: {"gold": ["..."], "quote": "words"}.\n')


def item_id(question: str) -> str:
    return hashlib.sha1(_norm(question).encode()).hexdigest()[:12]


def _gold(value) -> list[str]:
    return [str(g).strip() for g in value if str(g).strip()] if isinstance(value, list) else []


def author(model, section_text: str, role: str = "author") -> list[dict]:
    """R2. Items whose quote is not in the section are dropped. `gold` is empty (the extraction has
    none for these); the model's answer travels as route R2 in `collect_routes`."""
    out = []
    for row in _items(parse_json(_ask(model, role, f"{AUTHOR_RULE}\n텍스트:\n{section_text}\n")))[:3]:
        if not isinstance(row, dict) or not row.get("q") or not _gold(row.get("gold")):
            continue
        if not quoted(str(row.get("quote") or ""), section_text):
            continue
        gold = _gold(row["gold"])
        out.append({"id": item_id(str(row["q"])), "question": str(row["q"]), "gold": [], "r2": gold,
                    "none": gold[0].startswith("none:"), "quote": str(row["quote"]),
                    "kind": str(row.get("kind") or ""), "route": "R2"})
    return out


def solve(model, item, section_text: str, role: str = "solver") -> dict:
    """R3. {gold, quote, valid}; valid needs a quote from the section (a none: answer needs none)."""
    question = item["question"] if isinstance(item, dict) else item.question
    row = parse_json(_ask(model, role, f"{SOLVE_RULE}\nquestion: {question}\n\n텍스트:\n{section_text}\n"))
    gold = _gold(row.get("gold")) if isinstance(row, dict) else []
    if not gold:
        return {"gold": [], "quote": "", "valid": False}
    quote = str(row.get("quote") or "")
    if gold[0].startswith("none:"):
        return {"gold": gold, "quote": "", "valid": True}
    return {"gold": gold, "quote": quote, "valid": quoted(quote, section_text)}


class Cache:
    """A JSON file keyed by strings (section sha + role); a hit costs no model call."""

    def __init__(self, path: Path | None = None):
        self.path, self.data = (Path(path) if path else None), {}
        if self.path and self.path.is_file():
            try:
                self.data = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError):
                self.data = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value) -> None:
        self.data[key] = value
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False), "utf-8", newline="\n")


def _get(item, name, default=None):
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def collect_routes(sections: list[dict], model_a, model_b, cache: Cache | None = None,
                   cap: int = 10 ** 6, batch: int = 8, on_progress=None, stop=lambda: False) -> dict:
    """R2 (model A writes items from each section's page text) and R3 (model B solves the section's
    R1 items and the R2 items without the answer). `sections` = [{"sha", "text", "items": [R1 items]}].
    Returns {"items": [R2 items], "routes": {id: {"R2": gold|None, "R3": gold|None}}, "calls",
    "same_model"} in the shape `specquiz.gold(items, routes)` takes. Cached by section sha, so a
    second run is free; stops between batches on `stop()` or at the cap."""
    cache = cache or Cache()
    items, routes = [], {}
    meter_a, meter_b = Meter(model_a, cap), Meter(model_b, cap)
    for k, sec in enumerate(sections):
        if k % batch == 0 and k and stop():
            break
        key = f"routes:{sec['sha']}"
        done = cache.get(key)
        if done is None:
            try:
                r2 = author(meter_a, sec["text"])
                solved = {}
                for it in list(sec.get("items", [])) + r2:
                    got = solve(meter_b, it, sec["text"])
                    solved[_get(it, "id")] = got["gold"] if got["valid"] else None
            except CapExceeded:
                break
            done = {"r2": r2, "r3": solved}
            cache.put(key, done)
        for it in done["r2"]:
            routes[it["id"]] = {"R2": it["r2"], "R3": done["r3"].get(it["id"])}
            items.append(it)
        for it in sec.get("items", []):
            routes[_get(it, "id")] = {"R2": None, "R3": done["r3"].get(_get(it, "id"))}
        if on_progress:
            on_progress(k + 1, len(sections))
    return {"items": items, "routes": routes, "calls": meter_a.calls + meter_b.calls,
            "same_model": model_a is model_b}


# --- 5.3 re-reading unresolved rows ---------------------------------------------------------------

ADJ_RULE = (
    "A table or list on this page was read in different ways. For each row decide which reading "
    "matches the page text, and copy the deciding words EXACTLY from the page. If you cannot "
    'decide, choose "미해결". JSON array only: [{"row": "key", "choice": 2, "q": "words"}].\n')


def _numbered(text: str) -> str:
    return "\n".join(f"{n}: {line}" for n, line in enumerate(text.splitlines(), 1))


def _choose(model, page_text: str, rows: dict[str, list[str]], role: str) -> dict:
    body = "\n".join(f"row {k}: " + " | ".join(f"({n}) {r}" for n, r in enumerate(v, 1)) for k, v in rows.items())
    raw = _ask(model, role, f"{ADJ_RULE}\n쪽 글:\n{_numbered(page_text)}\n\n읽기:\n{body}\n")
    got = {}
    for row in _items(parse_json(raw)):
        if isinstance(row, dict) and row.get("row") in rows:
            got[row["row"]] = row
    return got


def adjudicate_rows(model, page_text: str, rows: dict[str, list[str]], *, second=None, image_model=None,
                    image=None, w4=None, now: str | None = None, model_names: tuple = ("", "")) -> dict:
    """Per row: {'agree': 'judged'|'unresolved', 'choice', 'quote', ...}. Accepted only when the quote
    is in the page text, the chosen reading passes `w4(key, reading)`, and the second model (and the
    picture model when `image` is given) chose the same reading. Four rows per call."""
    when = now or dt.date.today().isoformat()
    out = {}
    keys = list(rows)
    for start in range(0, len(keys), ROW_GROUP):
        group = {k: rows[k] for k in keys[start:start + ROW_GROUP]}
        first = _choose(model, page_text, group, "judge")
        other = _choose(second, page_text, group, "judge2") if second is not None else None
        pic = _choose(image_model, page_text, group, "image") if image_model is not None and image is not None else None
        for k, readings in group.items():
            out[k] = _accept(k, readings, first.get(k), other.get(k) if other is not None else ... ,
                             pic.get(k) if pic is not None else ..., page_text, w4, when, model_names)
    return out


def _accept(key, readings, a, b, c, page_text, w4, when, names) -> dict:
    def no(reason):
        return {"agree": "unresolved", "reason": reason, "date": when}

    def pick(r):
        n = r.get("choice") if isinstance(r, dict) else None
        return n if isinstance(n, int) and 1 <= n <= len(readings) else None

    n = pick(a)
    if n is None:
        return no("판정 모델이 정하지 못함")
    quote = str(a.get("q") or "")
    if not quoted(quote, page_text):
        return no("결정 인용문이 쪽 글에 없음")
    if w4 is not None and not w4(key, readings[n - 1]):
        return no("고른 읽기가 모양 불변식을 통과하지 못함")
    for label, other in (("두 번째 모델", b), ("쪽 그림 판독", c)):
        if other is ...:
            continue
        if pick(other) != n:
            return no(f"{label}이 다르게 읽음")
    return {"agree": "judged", "choice": n, "reading": readings[n - 1], "quote": quote, "date": when,
            "models": list(names), "picture": c is not ..., "second": b is not ...}


def adjudicate(model, page_text: str, readings: list[str], image=None, **kw) -> dict:
    """One row (the design's signature)."""
    return adjudicate_rows(model, page_text, {"row": readings}, image=image, **kw)["row"]


# --- the shape specquiz/spectrust.merge take ------------------------------------------------------

_KIND = {"틀림": "wrong", "빠짐": "missing", "가정": "assumption"}


def to_judgements(res: dict, claims: list[dict], answer_id: str | None = None) -> dict:
    """Turn `judge_answer` output into the `judgements` dict of docs/trust-contract.md. Claims may
    carry their own "idx" (else their position)."""
    ids = res["judges"]
    j1, j2 = {}, []
    for pos, c in enumerate(res["claims"]):
        idx = claims[pos].get("idx", pos)
        rows = []
        for who, j in ((ids[0] if ids else None, c["j1"]), (ids[1] if len(ids) > 1 else None, c["second"])):
            if j is not None:
                rows.append({"model": who, "verdict": j.verdict, "quote": j.quote, "text": claims[pos].get("source"),
                             "valid": j.verdict != "void"})
        j1[str(idx)] = rows
    for f in res["findings"]:
        j2.append({"model": ids[0] if ids else None,
                   "idx": (claims[f.claim].get("idx", f.claim) if f.claim is not None else None),
                   "kind": _KIND.get(f.kind, f.kind), "quote": f.quote, "text": None, "valid": f.valid, "note": f.note})
    return {"state": {"mode": res["independence"] if res["independence"] != "none" else "off",
                      "models": ids, "answer_model": answer_id}, "j1": j1, "j2": j2}
