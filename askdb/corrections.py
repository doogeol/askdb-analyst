"""정정 (design-ask-dashboard §A2): what a person says was wrong with an answer, written where the
next answers can find it: a wiki page under `wiki/정정/` and a case of `evals.yml`. Only the
person's own words go in. The answer's text is never copied, and neither is its SQL when the person
left it as it was, so that nothing a model wrote comes back to it as ground truth.

`boards/corrections.jsonl` is the index: one line per correction. Plain synchronous functions; the
server holds the project's edit lock around them."""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets

from . import boards, chats, evals, wiki, wiki_fs
from .config import Project
from .db import QueryError, run_query
from .ingest import redact

FOLDER, TAG, INDEX = "정정", "정정", "corrections.jsonl"
MAX_WRONG, MAX_RIGHT, MAX_SQL = 2000, 4000, 20000
MAX_HEADING = 40


def _words(data: dict, key: str, limit: int, label: str) -> str:
    value = data.get(key)
    value = value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else ""
    value = wiki.CONTROL.sub("", value).strip()
    if not 1 <= len(value) <= limit:
        raise boards.BoardError(f"{label}: 1~{limit}자로 적어 주세요.")
    return value


def _clean(text: str) -> str:
    """Person's words as they may enter a page: secrets replaced, no marker of askdb's own block."""
    while "askdb:auto" in text:
        text = text.replace("askdb:auto", "")
    return redact(text, keep_lines=True)[0]


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).rstrip(" ;") == " ".join(b.split()).rstrip(" ;")


def check(project: Project, entry: dict, data: dict) -> dict:
    """The request as it may be written: {question, wrong, right, sql, unchanged, wiki, eval}.
    `sql` is None when none was given or when it is the answer's own, unchanged (`unchanged`)."""
    wrong = _clean(_words(data, "wrong", MAX_WRONG, "무엇이 틀렸나요"))
    right = _clean(_words(data, "right", MAX_RIGHT, "올바른 기준 또는 답"))
    targets = {key: data.get(key, True) for key in ("wiki", "eval")}
    if not all(isinstance(v, bool) for v in targets.values()) or not any(targets.values()):
        raise boards.BoardError("위키에 기록할지, 평가 문항에 추가할지 하나 이상 고르세요.")
    given = data.get("sql")
    if given is not None and not (isinstance(given, str) and len(given) <= MAX_SQL):
        raise boards.BoardError(f"올바른 SQL: {MAX_SQL}자까지입니다.")
    sql, unchanged = (given or "").strip() or None, False
    if sql and _same(sql, str(entry.get("sql") or "")):
        sql, unchanged = None, True
    if sql:
        if redact(sql, keep_lines=True)[0] != sql:
            raise boards.BoardError("SQL에 비밀번호나 키로 보이는 값이 있습니다. 지운 뒤 저장하세요.")
        try:
            run_query(project.warehouse, sql, max_rows=1)  # one SELECT, and it runs
        except QueryError as exc:
            raise boards.BoardError(f"올바른 SQL을 실행할 수 없습니다: {exc}", 400, "bad_sql") from None
    question = _clean(wiki.CONTROL.sub("", str(entry.get("question") or "")).strip())
    return {"question": question, "wrong": wrong, "right": right, "sql": sql, "unchanged": unchanged, **targets}


def page_text(title: str, found: dict, day: str) -> str:
    meta = {"title": title, "status": "reviewed", "updated": day, "tags": [TAG]}
    parts = [f"# {title}", f"## 질문\n\n{found['question']}", f"## 틀린 점\n\n{found['wrong']}",
             f"## 올바른 기준\n\n{found['right']}"]
    if found["sql"]:
        fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`{3,}", found["sql"]))])
        parts.append(f"## 올바른 SQL\n\n{fence}sql\n{found['sql']}\n{fence}")
    return f"{wiki.dump_front(meta)}" + "\n\n".join(parts) + "\n"


def write_page(project: Project, found: dict) -> str:
    """The new page's path inside `wiki/`."""
    if wiki.reserved(project):
        raise boards.BoardError(wiki.RESERVED_MESSAGE, 409, "exists")
    title = f"정정: {' '.join(found['question'].split())[:MAX_HEADING].strip()}"
    with wiki.lock(project):
        if wiki.MAX_PAGES is not None and wiki_fs.count(project) >= wiki.MAX_PAGES:
            raise boards.BoardError(wiki_fs.TEXT["full"], 409, "full")
        parent, rel = wiki_fs.named_folder(project, FOLDER)
        text = page_text(title, found, dt.date.today().isoformat())
        return wiki_fs.create(project, parent, rel, wiki.file_name(title), text.encode("utf-8"))


def add_case(project: Project, found: dict) -> str:
    """The id of a new case of `evals.yml`. `evals.CaseError` at the limit or for a damaged file."""
    sha = evals.sha_of(project)
    try:
        cases = evals.load_cases(project)
    except SystemExit as exc:
        raise evals.CaseError(str(exc)) from None
    if len(cases) >= evals.MAX_CASES:
        raise evals.CaseError(f"평가 문항이 {evals.MAX_CASES}개라 더 추가하지 않았습니다.", "full", 409)
    cid = f"q{secrets.token_hex(4)}"
    case = {"id": cid, "question": found["question"][:evals.MAX_QUESTION], "tags": [TAG],
            "reference": found["right"]}
    case.update({"kind": "sql", "gold_sql": found["sql"]} if found["sql"] else {"kind": "manual"})
    evals.save_cases(project, [*cases, case], sha)
    return cid


def load(project: Project) -> list[dict]:
    """The index, oldest first; a line that cannot be read is skipped."""
    try:
        text = (boards.folder(project) / INDEX).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(item, dict) and isinstance(item.get("chat"), str) and isinstance(item.get("entry"), str):
            found.append(item)
    return found


def record(project: Project, chat: str, entry: str, page: str | None, case: str | None) -> dict:
    item = {"id": f"x{secrets.token_hex(5)}", "chat": chat, "entry": entry, "at": chats._now(),
            "page": page, "case": case}
    chats._append(boards.folder(project, make=True) / INDEX, chats._dumps(item) + "\n")
    return item
