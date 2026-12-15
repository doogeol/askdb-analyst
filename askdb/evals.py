"""Answer quality evaluation: cases in `evals.yml`, grading, and runs (design v07 §9).

SQL text is never compared: different queries that return the same data pass.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import math
import re
import secrets
import time
import unicodedata

import yaml

from . import osdep
from .config import Project
from .db import QueryError, run_query

KINDS = ("sql", "text", "clarify", "manual")
MAX_CASES, MAX_QUESTION, MAX_SQL, MAX_REFERENCE = 200, 4000, 20000, 20000
MAX_PHRASES, MAX_PHRASE, MAX_TAGS, MAX_TAG = 10, 500, 20, 100
MAX_ANSWER, SHOWN_ROWS, SHOWN_CELL, KEEP_RUNS = 4000, 20, 200, 100
CASE_ID = re.compile(r"[^/\\\x00-\x1f\x7f]{1,64}")
RUN_ID = re.compile(r"r\d{8}-\d{6}")


class CaseError(Exception):
    """A refusal with words for the user."""

    def __init__(self, message: str, code: str = "bad_request", status: int = 400):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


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


# --- the cases ----------------------------------------------------------------------------------

def kind_of(case: dict) -> str:
    """Files written before `kind` existed hold `sql` cases and `expect: clarify` ones."""
    return case.get("kind") or ("clarify" if case.get("expect") == "clarify" else "sql")


def load_cases(project: Project) -> list[dict]:
    """The cases as the file holds them; none when there is no file."""
    if not project.evals.exists():
        return []
    try:
        data = yaml.safe_load(project.evals.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise SystemExit(f"evals.yml 형식 오류: {exc}") from None
    cases = (data.get("cases") or []) if isinstance(data, dict) else None
    if not (isinstance(cases, list) and all(isinstance(case, dict) for case in cases)):
        raise SystemExit("evals.yml 형식 오류: cases 는 문항 목록이어야 합니다.")
    return cases


def _plain(value):
    """What JSON can carry: YAML reads an unquoted date as a date."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    return str(value)


def public_cases(cases: list[dict]) -> list[dict]:
    """Cases as the browser and a run see them: every one with a text id and a kind."""
    out = []
    for number, case in enumerate(cases, 1):
        shown = _plain(case)
        shown["id"] = str(shown.get("id") if shown.get("id") not in (None, "") else f"case{number}")
        shown["question"] = str(shown.get("question") or "")
        shown["kind"] = kind_of(case)
        out.append(shown)
    return out


def sha_of(project: Project) -> str:
    try:
        content = project.evals.read_bytes()
    except FileNotFoundError:
        content = b""
    return hashlib.sha256(content).hexdigest()


def _checked(case, number: int, taken: set[str]) -> dict:
    where = f"{number}번째 문항"
    if not isinstance(case, dict):
        raise CaseError(f"{where}: 객체여야 합니다.")
    out = {key: value for key, value in case.items() if value not in (None, "", [])}
    cid = out.get("id")
    if cid is None:
        while (cid := f"q{secrets.token_hex(4)}") in taken:
            pass
    else:
        cid = str(cid)
        if not CASE_ID.fullmatch(cid) or cid in taken:
            raise CaseError(f"{where}: id 는 겹치지 않는 1~64자여야 합니다.")
    taken.add(cid)
    where = f"문항 '{cid}'"

    def text(key: str, limit: int, label: str) -> str | None:
        value = out.pop(key, None)
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > limit:
            raise CaseError(f"{where}: {label}은(는) {limit}자 이하의 글이어야 합니다.")
        return value.replace("\r\n", "\n").strip() or None

    def words(key: str, most: int, limit: int, label: str) -> list[str] | None:
        value = out.pop(key, None)
        if value is None:
            return None
        if not (isinstance(value, list) and len(value) <= most
                and all(isinstance(item, str) and len(item) <= limit for item in value)):
            raise CaseError(f"{where}: {label}은(는) {limit}자 이하의 글 {most}개까지입니다.")
        return [item.strip() for item in value if item.strip()] or None

    out.pop("id", None)
    kind = out.pop("kind", None) or ("clarify" if out.get("expect") == "clarify" else "sql")
    out.pop("expect", None)
    if kind not in KINDS:
        raise CaseError(f"{where}: 유형은 sql, text, clarify, manual 중 하나입니다.")
    question = text("question", MAX_QUESTION, "질문")
    if not question:
        raise CaseError(f"{where}: 질문을 입력하세요.")
    fields = {"gold_sql": text("gold_sql", MAX_SQL, "정답 SQL"),
              "reference": text("reference", MAX_REFERENCE, "기준 답"),
              "must_include": words("must_include", MAX_PHRASES, MAX_PHRASE, "포함 문구"),
              "tags": words("tags", MAX_TAGS, MAX_TAG, "태그")}
    if kind == "sql" and not fields["gold_sql"]:
        raise CaseError(f"{where}: 정답 SQL을 입력하세요.")
    if kind == "text" and not fields["must_include"]:
        raise CaseError(f"{where}: 포함 문구를 하나 이상 넣으세요.")
    rows = out.get("expected_rows")
    if rows is not None and not (isinstance(rows, list) and all(
            isinstance(row, list) and all(v is None or isinstance(v, (str, bool, int, float, dt.date))
                                          for v in row) for row in rows)):
        raise CaseError(f"{where}: expected_rows 는 값의 목록들이어야 합니다.")
    if "ordered" in out and not isinstance(out["ordered"], bool):
        raise CaseError(f"{where}: ordered 는 true 또는 false 입니다.")
    tolerance = out.get("tolerance")
    if tolerance is not None and not (isinstance(tolerance, (int, float)) and not isinstance(tolerance, bool)
                                      and math.isfinite(tolerance) and tolerance >= 0):
        raise CaseError(f"{where}: tolerance 는 0 이상의 수입니다.")
    return {"id": cid, "question": question, "kind": kind,
            **{key: value for key, value in fields.items() if value}, **out}


class _Dumper(yaml.SafeDumper):
    """SQL stays readable: several lines as a block, a row of values on one line."""


def _text(dumper, value: str):
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


def _list(dumper, value: list):
    flat = all(item is None or isinstance(item, (str, bool, int, float, dt.date)) for item in value)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=flat)


_Dumper.add_representer(str, _text)
_Dumper.add_representer(list, _list)


def save_cases(project: Project, cases, sha: str) -> str:
    """Write the whole file and give its new SHA. Refused when it changed since `sha` was read.
    The comment lines at its top stay; the caller holds the project's edit lock."""
    if sha != sha_of(project):
        raise CaseError("그 사이 평가 셋 파일이 바뀌었습니다. 다시 불러온 뒤 저장하세요.", "stale", 409)
    if not isinstance(cases, list) or len(cases) > MAX_CASES:
        raise CaseError(f"문항은 {MAX_CASES}개까지입니다.")
    taken = {str(case["id"]) for case in cases if isinstance(case, dict) and case.get("id") not in (None, "")}
    seen: set[str] = set()
    checked = []
    for number, case in enumerate(cases, 1):
        item = _checked(case, number, seen if isinstance(case, dict) and case.get("id") not in (None, "") else taken)
        seen.add(item["id"])
        checked.append(item)
    header, rest = [], {}
    if project.evals.exists():
        content = project.evals.read_text(encoding="utf-8", errors="replace")
        for line in content.splitlines():
            if not line.startswith("#"):
                break
            header.append(line)
        with contextlib.suppress(yaml.YAMLError):
            old = yaml.safe_load(content)
            if isinstance(old, dict):
                rest = {key: value for key, value in old.items() if key != "cases"}
    data = {**rest, "cases": checked}
    body = yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=1000)
    if yaml.safe_load(body) != data:  # a character the block style does not keep
        body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000)
    _write(project.evals, "".join(f"{line}\n" for line in header) + body)
    return sha_of(project)


def _write(path, content: str) -> None:
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        temp.write_text(content, encoding="utf-8", newline="\n")
        osdep.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


# --- grading ------------------------------------------------------------------------------------

def check_gold(project: Project, on_record=None) -> list[dict]:
    """No model calls: every gold SQL runs and matches its hand-verified expected rows."""
    records = []
    for case in load_cases(project):
        if kind_of(case) != "sql":
            continue
        try:
            if not case.get("gold_sql"):
                raise QueryError("정답 SQL이 없습니다.")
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
        records.append({"id": case.get("id"), "passed": passed, "note": note})
        if on_record:
            on_record(records[-1])
    return records


def _flat(text: str) -> str:
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    return "".join(folded.split())


def grade(project: Project, case: dict, answer) -> tuple[bool | None, str]:
    """(passed, note) of one answer; passed is None when a person has to judge."""
    kind = kind_of(case)
    if kind == "manual":
        return None, "사람이 확인해야 합니다"
    if kind == "text":
        phrases = [str(p) for p in case.get("must_include") or []]
        if not phrases:
            return False, "포함 문구가 없습니다"
        said = _flat(answer.text)
        missing = [p for p in phrases if _flat(p) not in said]
        return not missing, f"빠진 문구: {', '.join(missing)}" if missing else ""
    if kind == "clarify":
        asked = bool(answer.clarification or answer.assumptions)
        return asked, "" if asked else "되묻거나 가정을 밝히지 않음"
    if answer.result is None:
        return False, "SQL 근거 없이 답함"
    gold = run_query(project.warehouse, case["gold_sql"], max_rows=5000)
    passed = same_result(gold, answer.result, case.get("ordered", False), case.get("tolerance", 1e-4))
    # `catalog_given`: in text mode askdb itself reads `agents` and hands it to the model.
    looked = getattr(answer, "catalog_given", False) or any("agents." in q for q in answer.queries)
    if passed and not looked:
        return False, "agents 스키마를 조회하지 않음"
    return passed, "" if passed else "결과 불일치"


# --- `askdb eval` -------------------------------------------------------------------------------

def _cli_cases(project: Project) -> list[dict]:
    if not project.evals.exists():
        raise SystemExit(f"평가 셋이 없습니다: {project.evals}")
    return load_cases(project)


def _line(record: dict) -> None:
    word = "WAIT" if record["passed"] is None else "PASS" if record["passed"] else "FAIL"
    print(f"{word}  {record['id']}  {record['note']}")


def print_gold(project: Project) -> bool:
    _cli_cases(project)
    return all(record["passed"] for record in check_gold(project, _line))


def run(project: Project, repeat: int = 1) -> bool:
    from . import app_usage, apps, backends

    _, choice, status = backends.current()
    if choice.backend in apps.ADAPTERS:  # only when the person switched "evals" on; the cases then run as one
        if reason := app_usage.refusal(choice.backend, "evals"):
            raise SystemExit(reason)
        with apps.purpose("evals"):
            return _run(project, repeat, choice, status)
    return _run(project, repeat, choice, status)


def _run(project: Project, repeat: int, choice, status) -> bool:
    from . import backends
    from .agent import analyst

    if not status["ready"]:
        raise SystemExit(status["reason"])
    print("연결: {} · {}".format(*backends.labels(choice)))
    cases = [c for c in _cli_cases(project) for _ in range(repeat)]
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
        _line(records[-1])

    asyncio.run(analyst(project, [c["question"] for c in cases], on_answer, keep_history=False))
    judged = [r for r in records if r["passed"] is not None]
    passed = sum(r["passed"] for r in judged)
    print(f"\n정확도 {passed}/{len(judged)}")
    if len(judged) < len(records):
        print(f"확인 대기 {len(records) - len(judged)}")
    project.artifacts.mkdir(parents=True, exist_ok=True)
    out = project.artifacts / f"eval-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(f"상세: {out}")
    return passed == len(judged)


# --- a run from the web -------------------------------------------------------------------------

def _table(result: dict | None) -> dict | None:
    """The first rows of a result, small enough to keep with a run."""
    if not result:
        return None
    rows = [[v if v is None or isinstance(v, (bool, int, float)) else str(v)[:SHOWN_CELL] for v in row]
            for row in result["rows"][:SHOWN_ROWS]]
    return {"columns": result["columns"], "rows": _plain(rows), "total": len(result["rows"]),
            "truncated": bool(result.get("truncated"))}


def _judged(project: Project, case: dict, answer, error: str | None, queries: list[str]) -> dict:
    """One case's record of a run. Blocks: the gold SQL is run."""
    kind, expected, passed, note = kind_of(case), None, False, "답을 받지 못함"
    try:
        if kind == "sql":
            expected = run_query(project.warehouse, case.get("gold_sql") or "", max_rows=5000)
        if answer is not None and error is None:
            passed, note = grade(project, case, answer)
    except (QueryError, KeyError, TypeError, ValueError) as exc:
        passed, note = False, f"정답 SQL 오류: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}"
    said = ""
    if answer is not None:
        said = answer.text
        if answer.clarification:
            said += f"\n\n확인이 필요합니다: {answer.clarification}"
        if answer.assumptions:
            said += "\n\n가정: " + " / ".join(answer.assumptions)
    return {"id": case["id"], "question": case["question"], "kind": kind, "passed": passed, "note": note,
            "queries": len((answer.queries if answer is not None else None) or queries),
            "sql": answer.sql if answer is not None else None, "answer": said[:MAX_ANSWER], "error": error,
            "judged": False, "expected": _table(expected),
            "got": _table(answer.result if answer is not None else None)}


async def run_cases(project: Project, cases: list[dict], ask, on_record, gate=None) -> None:
    """Ask the cases one at a time and hand each record to `on_record`.

    `ask(case, queries) -> (agent.Answer | None, error text | None)` asks one question without
    history and appends each query to `queries`; a cancellation goes through it. `gate` is
    entered around each question: how a run takes its turn among chat questions."""
    for case in cases:
        queries: list[str] = []
        async with gate or contextlib.nullcontext():
            clock = time.monotonic()
            answer, error = await ask(case, queries)
            seconds = round(time.monotonic() - clock, 1)  # waiting for the turn is not counted
        record = await asyncio.to_thread(_judged, project, case, answer, error, queries)
        on_record({**record, "seconds": seconds})


# --- run files ----------------------------------------------------------------------------------

def runs_dir(project: Project):
    return project.local / "evals"


def run_ids(project: Project) -> list[str]:
    """Newest first."""
    try:
        names = [p.stem for p in runs_dir(project).iterdir() if p.suffix == ".json" and p.is_file()]
    except OSError:
        return []
    return sorted((name for name in names if RUN_ID.fullmatch(name)), reverse=True)


def new_run_id(project: Project) -> str:
    moment, taken = dt.datetime.now().replace(microsecond=0), set(run_ids(project))
    while f"r{moment:%Y%m%d-%H%M%S}" in taken:
        moment += dt.timedelta(seconds=1)
    return f"r{moment:%Y%m%d-%H%M%S}"


def score(records: list[dict]) -> dict:
    passed = sum(r.get("passed") is True for r in records)
    failed = sum(r.get("passed") is False for r in records)
    return {"passed": passed, "failed": failed, "waiting": len(records) - passed - failed, "total": len(records)}


def write_run(project: Project, run_: dict) -> None:
    run_["score"] = score(run_["cases"])
    runs_dir(project).mkdir(parents=True, exist_ok=True)
    _write(runs_dir(project) / f"{run_['id']}.json", json.dumps(run_, ensure_ascii=False, indent=1))
    for old in run_ids(project)[KEEP_RUNS:]:
        with contextlib.suppress(OSError):
            (runs_dir(project) / f"{old}.json").unlink()


def read_run(project: Project, rid: str) -> dict | None:
    """The run `rid` if it is listed; the name in a request never reaches the file system."""
    found = next((name for name in run_ids(project) if name == rid), None)
    if found is None:
        return None
    try:
        data = json.loads((runs_dir(project) / f"{found}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = isinstance(data, dict) and isinstance(data.get("cases"), list) and all(
        isinstance(case, dict) for case in data["cases"])
    return data if ok else None


def summary(run_: dict) -> dict:
    """What the score list and the matrix show of one run."""
    head = {key: run_.get(key) for key in ("id", "started_at", "ended_at", "askdb", "backend", "model",
                                           "mode", "synced_at", "cancelled")}
    cases = run_["cases"]
    return {**head, "score": score(cases),
            "results": {str(c.get("id")): c.get("passed") for c in cases},
            "judged": [str(c.get("id")) for c in cases if c.get("judged")],
            "seconds": [c["seconds"] for c in cases if isinstance(c.get("seconds"), (int, float))]}
