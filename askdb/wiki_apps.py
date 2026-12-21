"""Web apps and drawings of a wiki note, and a whole chat answer sent to the wiki (design: the faithful share,
docs/release-notes-0.8.8.md).

A ```html block of a note is a working app in the wiki, as in the chat: shown first as a placeholder, run in the
chat's frame (`ask.js runFrame`, `htmlapp.run_page` under `htmlapp.RUN_HEADERS`) on a press, and only for the exact
content this PC agreed to run. The agreements are kept in `local/wiki-consent.json`, the same shape as the
dashboard's (`dash_apps`): {version: 1, notes: {"<rel>#<n>": {run: <version>, data: null, at}}}, where n is the
block's place among the note's page blocks (`htmlapp.pages`) and the version is the first 20 hex digits of the
SHA-256 of its text. A changed block is a new version and is asked about again. The wiki never gives an app rows.

The text that runs is the page as the wiki screen shows it (`wiki.detail`: masked by `redact`), read from the saved
file on every request: an edit that is not saved never runs, and a request never carries the code it runs.

`answer_body` makes the Markdown of one chat answer for a new note: the question, the answer's text with every
fence kept, its chart as a ```chart block, its one value as a ```kpi block, its rows as a Markdown table and the
pictures sent with the question copied into the wiki's pictures. Secrets are masked as in exports.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from . import chats  # noqa: I001 - first: chat_images and agent import each other
from . import chat_images, chat_share, htmlapp, visual_plan, wiki, wiki_assets, wiki_fs
from .config import Project
from .ingest import redact, sensitive_column

CONSENT = "wiki-consent.json"
MAX_KEPT = 500  # agreements kept; the oldest go first
MAX_ROWS = 50  # rows of a result written into a note
TEXT = {
    "gone": "저장된 문서에서 이 앱을 찾을 수 없습니다. 문서를 저장한 뒤 다시 실행하세요.",
    "consent": "이 앱은 이 PC에서 실행에 동의하지 않았습니다. 실행을 눌러 동의해 주세요.",
    "changed": "앱이 바뀌었습니다. 다시 실행을 눌러 주세요.",
    "big": f"앱이 너무 커서({htmlapp.MAX_APP // 1024}KB 초과) 실행하지 않습니다.",
    "too_big": f"위키 문서 한도({wiki.MAX_EDIT:,}자)를 넘어 보낼 수 없습니다. 답의 일부를 복사해 직접 쓰세요.",
    "empty": "위키로 보낼 내용이 없는 답입니다.",
    "titles": "같은 제목의 문서가 너무 많습니다.",
}


def _error(status: int, code: str, text: str) -> wiki.WikiError:
    return wiki_fs.error(status, code, text)


def version_of(page: str) -> str:
    """The version of an app's text: what an agreement names."""
    return hashlib.sha256(page.encode("utf-8", "replace")).hexdigest()[:20]


# --- the apps of a saved note ----------------------------------------------------------------------------

def shown_text(page: wiki.Page) -> str:
    """The note as the wiki screen reads it (wiki.detail "text")."""
    return redact(page.raw.decode("utf-8", "replace"), keep_lines=True)[0]


def apps_of(project: Project, rel: str) -> tuple[str, list[str]]:
    """(the page's rel, its page blocks in order); `wiki.NotFound` for no such page."""
    page = wiki.find(project, rel)
    return page.rel, htmlapp.pages(shown_text(page))


def locate(project: Project, rel: str, version, number=None) -> tuple[str, int, str]:
    """(rel, n, text) of the page block of note `rel` whose version is `version`; block `number` first when it
    is that one. 404 when the saved note holds no such block (changed, or never saved)."""
    if not isinstance(version, str) or len(version) != 20:
        raise _error(404, "not_found", TEXT["gone"])
    canonical, pages = apps_of(project, rel)
    order = list(range(len(pages)))
    if isinstance(number, int) and 0 <= number < len(pages):
        order.insert(0, number)
    for n in order:
        if version_of(pages[n]) == version:
            return canonical, n, pages[n]
    raise _error(404, "not_found", TEXT["gone"])


def _file(project: Project):
    return project.local / CONSENT


def consents(project: Project) -> dict:
    """{"<rel>#<n>": {run, data, at}}; {} when the file is missing or unreadable."""
    try:
        data = json.loads(_file(project).read_text(encoding="utf-8"))
        assert isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("notes"), dict)
        return {k: v for k, v in data["notes"].items() if isinstance(k, str) and isinstance(v, dict)}
    except (OSError, ValueError, AssertionError):
        return {}


def _save(project: Project, notes: dict) -> None:
    if len(notes) > MAX_KEPT:
        notes = dict(sorted(notes.items(), key=lambda item: str(item[1].get("at") or ""))[-MAX_KEPT:])
    project.local.mkdir(parents=True, exist_ok=True)
    chats._write_json(_file(project), {"version": 1, "notes": notes})


def key_of(rel: str, n: int) -> str:
    return f"{rel}#{n}"


def agreed(project: Project, rel: str, n: int, version: str) -> bool:
    return consents(project).get(key_of(rel, n), {}).get("run") == version


def state(project: Project, rel: str, version, number=None) -> dict:
    """{n, v, agreed, bytes, too_big} of a saved block."""
    with wiki.lock(project):
        canonical, n, text = locate(project, rel, version, number)
        size = len(text.encode("utf-8", "replace"))
        return {"path": canonical, "n": n, "v": version, "agreed": agreed(project, canonical, n, version),
                "bytes": size, "too_big": size > htmlapp.MAX_APP}


def agree(project: Project, rel: str, version, number=None) -> dict:
    """This PC agrees to run exactly this version of the block (the block must be in the saved note)."""
    with wiki.lock(project):
        canonical, n, text = locate(project, rel, version, number)
        if len(text.encode("utf-8", "replace")) > htmlapp.MAX_APP:
            raise _error(413, "too_long", TEXT["big"])
        notes = consents(project)
        notes[key_of(canonical, n)] = {"run": version, "data": None, "at": dt.datetime.now().isoformat(timespec="seconds")}
        _save(project, notes)
        return {"path": canonical, "n": n, "v": version, "agreed": True}


def withdraw(project: Project, rel: str, number: int) -> None:
    with wiki.lock(project):
        page = wiki.find(project, rel)
        notes = consents(project)
        if notes.pop(key_of(page.rel, number), None) is not None:
            _save(project, notes)


def may_run(project: Project, rel: str, number, version) -> str:
    """The text to run: block `number` of the saved note, only when its version is `version` and this PC agreed
    to exactly that (409 otherwise; 404 for no such block)."""
    if not (isinstance(number, int) and 0 <= number < 10_000):
        raise _error(404, "not_found", TEXT["gone"])
    with wiki.lock(project):
        canonical, pages = apps_of(project, rel)
        if number >= len(pages):
            raise _error(404, "not_found", TEXT["gone"])
        text = pages[number]
        if version_of(text) != version:
            raise _error(409, "changed", TEXT["changed"])
        if not agreed(project, canonical, number, version):
            raise _error(409, "consent", TEXT["consent"])
    if len(text.encode("utf-8", "replace")) > htmlapp.MAX_APP:
        raise _error(413, "too_long", TEXT["big"])
    return text


# --- a drawing of a note --------------------------------------------------------------------------------

def clean_svg(text) -> str | None:
    """A model's SVG rebuilt from the allow-list (`faithful.clean_svg`), or None when nothing can be drawn."""
    from . import faithful
    if not isinstance(text, str):
        return None
    drawn, _ = faithful.clean_svg(text, "w-")
    return drawn


# --- one chat answer as a note ----------------------------------------------------------------------------

def _fence(lang: str, text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    mark = "`" * max(3, longest + 1)
    return f"{mark}{lang}\n{text.rstrip(chr(10))}\n{mark}"


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("\\", "\\\\").replace("|", "\\|") or " "


def _table(result: dict) -> str:
    columns = [str(c) for c in (result.get("columns") or [])][:100]
    rows = [r for r in (result.get("rows") or []) if isinstance(r, (list, tuple))]
    secret = [sensitive_column(c) for c in columns]
    tally = chat_share._Tally()
    head = "| " + " | ".join(_cell(htmlapp.masked(c)) for c in columns) + " |"
    rule = "|" + "|".join("---" for _ in columns) + "|"
    body = []
    for row in rows[:MAX_ROWS]:
        cells = [chat_share._cell(tally, row[n] if n < len(row) else None, secret[n])[0] for n in range(len(columns))]
        body.append("| " + " | ".join(_cell(htmlapp.RRN.sub(htmlapp.HIDDEN, c)) for c in cells) + " |")
    out = "\n".join([head, rule, *body])
    more = len(rows) - min(len(rows), MAX_ROWS)
    if more > 0:
        out += f"\n\n외 {more:,}행은 넣지 않았습니다(처음 {MAX_ROWS}행만)."
    elif result.get("truncated"):
        out += "\n\n조회 결과가 더 있었지만 일부만 가져온 것입니다."
    return out


def _pictures(project: Project, store, cid: str, entry: dict, depth: int = 1) -> list[str]:
    """The pictures sent with the question, put into the wiki's pictures: their Markdown lines."""
    lines = []
    for item in entry.get("images") or []:
        name = item.get("name") if isinstance(item, dict) else item
        try:
            data, _ = chat_images.read(store, cid, str(name or ""))
            made = wiki_assets.store(project, data)
        except (chats.ChatError, wiki.WikiError):
            lines.append("(질문과 함께 보낸 사진 1장을 넣지 못했습니다.)")
            continue
        lines.append(f"![질문과 함께 보낸 사진]({'../' * depth}assets/{made['name']})")  # a new note is `depth` folders down
    return lines


def answer_body(project: Project, store, cid: str, entry: dict, pictures: bool = True, depth: int = 1) -> str:
    """The Markdown of one answer as a note body (see the module). `pictures`: copy them in (a write), linked
    from a note `depth` folders below `wiki/` (1: `노트/`)."""
    parts = []
    question = " ".join(htmlapp.masked(str(entry.get("question") or "")).split())
    if question:
        parts.append(f"**질문:** {question}")
    if pictures and isinstance(entry.get("images"), list) and entry["images"]:
        parts.append("\n\n".join(_pictures(project, store, cid, entry, depth)))
    if entry.get("text"):
        parts.append(htmlapp.masked(str(entry["text"])).strip("\n"))
    result = entry.get("result")
    has_rows = isinstance(result, dict) and isinstance(result.get("columns"), list) and bool(result["columns"])
    secret = has_rows and any(sensitive_column(str(c)) for c in result["columns"])
    if isinstance(entry.get("chart"), dict):
        if secret:  # its labels or values may come from a column that is hidden
            parts.append("(민감한 열이 있는 결과라 차트는 넣지 않았습니다.)")
        else:
            spec = htmlapp._clean(entry["chart"])
            parts.append(_fence("chart", json.dumps(spec, ensure_ascii=False, default=str)))
    if has_rows:
        rows = result.get("rows") or []
        single = len(result["columns"]) == 1 and len(rows) == 1 and isinstance(rows[0], (list, tuple)) and len(rows[0]) == 1
        if single and not sensitive_column(str(result["columns"][0])):
            value = rows[0][0]
            if isinstance(value, str):
                value = htmlapp.masked(value)
            parts.append(_fence("kpi", json.dumps({"label": htmlapp.masked(str(result["columns"][0])), "value": value},
                                                  ensure_ascii=False, default=str)))
        else:
            parts.append(_table(result))
    parts.append(visual_plan.export_markdown(entry, mask=htmlapp.masked))
    if not any(p.strip() for p in parts):
        raise _error(409, "empty", TEXT["empty"])
    return "\n\n".join(p for p in parts if p.strip()) + "\n"


def check_size(body: str) -> None:
    if len(body.encode("utf-8")) > wiki.MAX_PAGE - 2000 or len(body) > wiki.MAX_EDIT - 300:
        raise _error(413, "too_large", TEXT["too_big"])


def title_base(entry: dict, fallback: str = "대화의 답") -> str:
    base = htmlapp.masked(" ".join(str(entry.get("question") or "").split()))[:40].strip() or fallback
    return "".join(" " if c in '\\/:*?"<>|#[]' or ord(c) < 32 else c for c in base).strip() or fallback


def new_note(project: Project, base: str, body: str, peers: list[str] | None = None) -> dict:
    """A new 초안 in `노트/` titled `base` (with a number when the title is taken)."""
    for number in range(1, 10):
        title = base if number == 1 else f"{base} {number}"
        try:
            path = wiki_fs.new_page(project, "", title, body, {"from_peer": peers} if peers else None)
        except wiki.WikiError as exc:
            if getattr(exc, "code", "") == "exists":
                continue
            raise
        return {"path": path, "title": wiki_fs.title_of(title)}
    raise _error(409, "exists", TEXT["titles"])


def send_answer(project: Project, store, cid: str, entry: dict, peers: list[str] | None = None) -> dict:
    """The answer as a new note (pictures copied in): {path, title}. `peers` = wiki_chat.from_peer(entries, eid,
    project): the new note keeps the mark of another PC's content (§8.2)."""
    check_size(answer_body(project, store, cid, entry, pictures=False))
    body = answer_body(project, store, cid, entry)
    check_size(body)
    return new_note(project, title_base(entry), body, peers)
