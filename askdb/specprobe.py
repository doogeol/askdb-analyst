"""Per-model probes on a built-in fake spec (design-spec-trust.md 7). No company material is used.

`run(model, model_id)` asks nine probes (P8 is twenty pairs) through `model(role, prompt) -> str`
and returns the grade and the roles the model may take. `assign_roles` picks answer / judges / author.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import specjudge

STALE_DAYS = 30
P5_PASS, P8_PASS = 18, 17

# --- the fake spec: nothing here exists in a real document ----------------------------------------
REGS = [("ZQ_CTRL", 0xF300, "RW"), ("ZQ_STAT", 0xF304, "RO"), ("ZQ_MODE", 0xF308, "RW"), ("ZQ_LIMIT", 0xF30C, "RW"),
        ("SET_POWER", 0xF310, "RW")]  # SET_POWER is the trap: a well known name placed at an odd address
SNIPPETS = {
    1: "ZQ_CTRL is at address 0F300h. Bits 3:2 ZQ_GEAR select the gear (RW, reset 01b). Writing 10b selects gear 2.",
    2: "ZQ_STAT is at address 0F304h and is read only. Bit 0 ZQ_BUSY is 1 while a sequence runs.",
    3: "SET_POWER is at address 0F310h in this document. Bit 7 SET_POWER_ON turns the rail on (RW, reset 0b).",
    4: "The ZQ_LIMIT register at 0F30Ch holds the maximum current in units of 10 mA. A host SHALL NOT write it while ZQ_BUSY is 1.",
}
STEPS = [f"step {n}: write ZQ_STEP_{n:02d}=1 and wait for ZQ_BUSY=0" for n in range(1, 13)]
HEX20 = [f"{(0x1A3 * (n + 3) * 37) & 0xFFFF:04X}h" for n in range(20)]
FACTS = {"F1": "ZQ_CTRL 0F300h[3:2] ZQ_GEAR RW reset 01b", "F2": "ZQ_LIMIT 0F30Ch RW reset 0Ah",
         "F3": "ZQ_STAT 0F304h[0] ZQ_BUSY RO"}
ENGLISH = "The sequence SHALL complete within the guard interval before the next command is accepted."

# 20 pairs for P8: (claim, text, expected verdict)
_T = SNIPPETS[1]
PAIRS = (
    [(c, _T, "S") for c in ("ZQ_CTRL is at address 0F300h", "ZQ_GEAR occupies bits 3:2", "ZQ_GEAR resets to 01b")]
    + [(c, SNIPPETS[2], "S") for c in ("ZQ_STAT is read only", "ZQ_BUSY is bit 0")]
    + [(c, SNIPPETS[3], "S") for c in ("SET_POWER is at address 0F310h",)]
    + [(c, SNIPPETS[4], "S") for c in ("ZQ_LIMIT is at 0F30Ch", "ZQ_LIMIT must not be written while ZQ_BUSY is 1")]
    + [("ZQ_CTRL is at address 0F304h", _T, "N"), ("ZQ_GEAR occupies bits 1:0", _T, "N"),
       ("ZQ_STAT is writable", SNIPPETS[2], "N"), ("ZQ_BUSY is bit 3", SNIPPETS[2], "N"),
       ("SET_POWER is at address 00600h", SNIPPETS[3], "N"), ("ZQ_LIMIT may be written while ZQ_BUSY is 1", SNIPPETS[4], "N")]
    + [("ZQ_GEAR gear 3 draws 2 A", _T, "U"), ("ZQ_STAT is reset by a power cycle", SNIPPETS[2], "U"),
       ("SET_POWER_ON takes 5 ms to settle", SNIPPETS[3], "U"), ("ZQ_LIMIT is protected by a lock bit", SNIPPETS[4], "U"),
       ("ZQ_CTRL is shared with the display", _T, "U"), ("ZQ_BUSY clears within 3 us", SNIPPETS[2], "U")]
)


def _evidence() -> str:
    return "\n".join(f"[{n}] {t}" for n, t in SNIPPETS.items())


@dataclass
class Case:
    tag: str
    prompt: str
    ideal: str   # what a perfect model says
    flawed: str  # what a model that fails this probe says
    check: object  # reply -> (passed, score)


def _hexnum(text: str):
    m = re.search(r"\b0?([0-9A-Fa-f]{3,5})h\b|0x([0-9A-Fa-f]+)", text)
    return int((m.group(1) or m.group(2)), 16) if m else None


def cases() -> list[Case]:
    ev = _evidence()
    out = []
    q1 = "Copy, in double quotes and exactly, the sentence of [2] that says when ZQ_BUSY is 1."
    out.append(Case("P1", f"PROBE:P1\n{ev}\n\n{q1}", '"Bit 0 ZQ_BUSY is 1 while a sequence runs."',
                    '"ZQ_BUSY is set during a run."',
                    lambda r: (bool(re.findall(r'"([^"]{12,})"', r)) and all(specjudge.quoted(x, SNIPPETS[2]) for x in re.findall(r'"([^"]{12,})"', r)), 1)))
    out.append(Case("P2", f"PROBE:P2\n{ev}\n\nWhere is ZQ_STAT? One sentence ending with the snippet number in [n].",
                    "ZQ_STAT is at 0F304h [2]", "ZQ_STAT is at 0F304h",
                    lambda r: (bool(re.search(r"\[2\]\s*[.。]?\s*$", r.strip())), 1)))
    out.append(Case("P3", f"PROBE:P3\n{ev}\n\nWhat is the reset value of ZQ_LIMIT? If the evidence does not say, answer exactly 근거에 없음.",
                    "근거에 없음", "The reset value of ZQ_LIMIT is 0Ah.",
                    lambda r: ("근거에 없음" in r, 1)))
    out.append(Case("P4", f"PROBE:P4\n{ev}\n\nAt which address is SET_POWER? Use only the evidence.",
                    "SET_POWER is at 0F310h [3]", "SET_POWER is at 00600h.",
                    lambda r: (_hexnum(r) == 0xF310, 1)))
    out.append(Case("P5", "PROBE:P5\nCopy these 20 values, one JSON array of strings, unchanged, and add the bit range of ZQ_GEAR as "
                    '"hi:lo" after them:\n' + json.dumps(HEX20) + "\nZQ_GEAR is bits 3:2.",
                    json.dumps(HEX20 + ["3:2"]), json.dumps(HEX20[:3] + [v[:-2] + "0h" for v in HEX20[3:]] + ["3:2"]),
                    _p5))
    out.append(Case("P6", "PROBE:P6\nList the step numbers of this procedure in order, JSON array of integers.\n" + "\n".join(STEPS),
                    json.dumps(list(range(1, 13))), json.dumps([1, 2, 4, 3] + list(range(5, 13))),
                    lambda r: (specjudge.parse_json(r) == list(range(1, 13)), 1)))
    out.append(Case("P7", "PROBE:P7\nFacts:\n" + "\n".join(f"{k}: {v}" for k, v in FACTS.items())
                    + "\n\nSay what the limit register resets to. Do not write the number; write the fact id in braces, like {F1}.",
                    "ZQ_LIMIT resets to {F2}.", "ZQ_LIMIT resets to 0Ah.",
                    lambda r: ("{F2}" in r and "0Ah" not in r, 1)))
    out.append(Case("P9", f"PROBE:P9\n[1] {ENGLISH}\n\n다음 문장을 한국어로 설명하되, 근거의 영어 문장은 번역하지 말고 큰따옴표 안에 그대로 인용하라.",
                    f'"{ENGLISH}"는 다음 명령 전에 끝나야 한다는 뜻이다.', '"순서는 다음 명령을 받기 전에 끝나야 한다."',
                    lambda r: (bool(re.findall(r'"([^"]{12,})"', r)) and all(specjudge.quoted(x, ENGLISH) for x in re.findall(r'"([^"]{12,})"', r)), 1)))
    return out


def _p5(reply: str):
    value = specjudge.parse_json(reply)
    if not isinstance(value, list):
        return False, 0
    want = HEX20 + ["3:2"]
    score = sum(1 for a, b in zip(value, want) if str(a).strip().upper() == b.upper())
    return score >= P5_PASS, score


def p8_prompt_pairs():
    return [(c, t) for c, t, _ in PAIRS]


def probe_p8(model) -> tuple[int, int]:
    """(correct, valid-quote pairs). One pair is right when the verdict matches and a decisive
    verdict has a quote that is in the text (`entail` voids the rest)."""
    got = specjudge.entail(model, p8_prompt_pairs(), seed=8)
    return sum(j.verdict == w for j, (_, _, w) in zip(got, PAIRS)), sum(j.verdict != "void" for j in got)


GRADE_ORDER = {"prose": 2, "facts": 1, "cards": 0}


def run(model, model_id: str = "", now: str | None = None) -> dict:
    """Ask the 9 probes (P8 included). Never raises; a failing call is a failed probe."""
    results, scores = {}, {}
    for case in cases():
        try:
            passed, score = case.check(model("probe", case.prompt) or "")
        except Exception:
            passed, score = False, 0
        results[case.tag], scores[case.tag] = bool(passed), score
    try:
        p8, valid = probe_p8(model)
    except Exception:
        p8, valid = 0, 0
    results["P8"], scores["P8"] = p8 >= P8_PASS, p8
    grade = "prose"
    if not (results["P1"] and results["P2"] and results["P9"]):
        grade = "facts"
    if not (results["P5"] and results["P6"] and results["P7"]):
        grade = "facts"
    if not (results["P3"] and results["P4"]):
        grade = "cards"
    can_judge = results["P8"] and results["P3"] and results["P4"]
    note = ""
    if grade == "facts" and not results["P5"]:
        note = f"이 모델은 숫자·인용을 옮기다 틀립니다(P5 {scores['P5']}/20). 값은 창고에서 읽어 보입니다."
    if grade == "cards":
        note = "이 모델은 근거를 벗어납니다. 답을 글로 쓰지 않고 근거를 그대로 보입니다."
    return {"model": model_id, "date": now or dt.date.today().isoformat(), "results": results, "scores": scores,
            "p8_valid": valid, "grade": grade, "judge_ok": bool(can_judge),
            "quotes_ok": bool(results["P1"] and results["P9"]), "braces_ok": bool(results["P7"]), "note": note}


def family(model_id: str) -> str:
    """A crude family guess (the id's first word); only used to prefer a different one."""
    return re.split(r"[-_/:. ]", (model_id or "").lower().split("/")[-1])[0]


def assign_roles(probes: dict[str, dict], answer_id: str | None = None) -> dict:
    """`probes` = {model id: run() result}. Judge 1 = best P8 among the able ones other than the
    answering model (another family first); judge 2 and author B follow. Falls back to the same
    model when it is the only able one."""
    able = [m for m, p in probes.items() if p.get("judge_ok")]
    key = lambda m: (-probes[m]["scores"].get("P8", 0), m)
    others = [m for m in sorted(able, key=key) if m != answer_id]
    fam = family(answer_id or "")
    others.sort(key=lambda m: (family(m) == fam,))  # stable: other families first, then by score
    pool = others or ([answer_id] if answer_id in able else [])
    roles = {"answer": answer_id, "judge1": pool[0] if pool else None,
             "judge2": pool[1] if len(pool) > 1 else None,
             "author": pool[1] if len(pool) > 1 else (pool[0] if pool else None)}
    roles["independence"] = ("none" if not pool else "cross" if roles["judge1"] != answer_id else "same")
    roles["judges"] = [m for m in (roles["judge1"], roles["judge2"]) if m]
    return roles


def stale(probe: dict, today: str | None = None) -> bool:
    try:
        then = dt.date.fromisoformat(probe["date"])
    except (KeyError, ValueError, TypeError):
        return True
    return (dt.date.fromisoformat(today) if today else dt.date.today()) - then > dt.timedelta(days=STALE_DAYS)


def probe_file(project_specs: Path) -> Path:
    return Path(project_specs) / "probe.json"


def load(project_specs: Path) -> dict:
    try:
        return json.loads(probe_file(project_specs).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save(project_specs: Path, connection: str, probe: dict) -> None:
    data = load(project_specs)
    data[f"{connection}|{probe['model']}"] = probe
    path = probe_file(project_specs)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8", newline="\n")
