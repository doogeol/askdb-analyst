"""Compare the agent's result set with a human-written gold SQL's result set.

SQL text is never compared: different queries that return the same data pass.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import yaml

from .config import Project
from .db import QueryError, run_query


def norm(value, tolerance: float):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(value / tolerance) if tolerance else value
    text = str(value)
    return text[:10] if text.endswith("T00:00:00") else text


def same_result(gold: dict, got: dict, ordered: bool = False, tolerance: float = 1e-4) -> bool:
    """True if every gold column maps to a distinct result column with equal rows.

    Column names and extra columns are ignored.
    """
    g = [[norm(v, tolerance) for v in r] for r in gold["rows"]]
    a = [[norm(v, tolerance) for v in r] for r in got["rows"]]
    if len(g) != len(a) or got.get("truncated"):
        return False
    key = repr
    arrange = (lambda rows: rows) if ordered else (lambda rows: sorted(rows, key=key))
    width = len(gold["columns"])
    candidates = []
    for i in range(width):
        wanted = arrange([r[i] for r in g])
        candidates.append([j for j in range(len(got["columns"]))
                           if arrange([r[j] for r in a]) == wanted])

    def search(chosen: list[int]) -> bool:
        if len(chosen) == width:
            return arrange(g) == arrange([[r[j] for j in chosen] for r in a])
        return any(search(chosen + [j]) for j in candidates[len(chosen)] if j not in chosen)

    return search([])


def load_cases(project: Project) -> list[dict]:
    if not project.evals.exists():
        raise SystemExit(f"평가 셋이 없습니다: {project.evals}")
    return yaml.safe_load(project.evals.read_text(encoding="utf-8"))["cases"]


def check_gold(project: Project) -> bool:
    """No model calls: every gold SQL runs and matches its hand-verified expected rows."""
    ok = True
    for case in load_cases(project):
        if case.get("expect") == "clarify":
            continue
        try:
            result = run_query(project.warehouse, case["gold_sql"], max_rows=5000)
            expected = case.get("expected_rows")
            passed = bool(result["rows"]) and not result["truncated"]
            if expected is not None:
                passed = same_result(
                    {"columns": result["columns"], "rows": expected}, result,
                    case.get("ordered", False), case.get("tolerance", 1e-4))
            note = "" if passed else f"결과 {result['rows'][:5]}"
        except QueryError as exc:
            passed, note = False, str(exc).splitlines()[0]
        ok &= passed
        print(f"{'PASS' if passed else 'FAIL'}  {case['id']}  {note}")
    return ok


def grade(project: Project, case: dict, answer) -> tuple[bool, str]:
    if case.get("expect") == "clarify":
        asked = bool(answer.clarification or answer.assumptions)
        return asked, "" if asked else "되묻거나 가정을 밝히지 않음"
    if answer.result is None:
        return False, "SQL 근거 없이 답함"
    gold = run_query(project.warehouse, case["gold_sql"], max_rows=5000)
    passed = same_result(gold, answer.result, case.get("ordered", False), case.get("tolerance", 1e-4))
    if passed and not any("agents." in q for q in answer.queries):
        return False, "agents 스키마를 조회하지 않음"
    return passed, "" if passed else "결과 불일치"


def run(project: Project, repeat: int = 1) -> bool:
    from . import backends
    from .agent import analyst

    _, choice, status = backends.current()
    if not status["ready"]:
        raise SystemExit(status["reason"])
    print("연결: {} · {}".format(*backends.labels(choice)))
    cases = [c for c in load_cases(project) for _ in range(repeat)]
    records = []
    pending = iter(cases)

    def on_answer(question, answer):
        case = next(pending)
        passed, note = grade(project, case, answer)
        records.append({"id": case["id"], "backend": answer.backend, "model": answer.model,
                        "passed": passed, "note": note or "",
                        "queries": len(answer.queries), "input_tokens": answer.input_tokens,
                        "output_tokens": answer.output_tokens, "sql": answer.sql,
                        "answer": answer.text})
        print(f"{'PASS' if passed else 'FAIL'}  {case['id']}  {note}")

    asyncio.run(analyst(project, [c["question"] for c in cases], on_answer, keep_history=False))
    passed = sum(r["passed"] for r in records)
    print(f"\n정확도 {passed}/{len(records)}")
    project.artifacts.mkdir(parents=True, exist_ok=True)
    out = project.artifacts / f"eval-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(f"상세: {out}")
    return passed == len(records)
