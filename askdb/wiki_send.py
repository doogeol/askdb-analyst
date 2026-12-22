"""위키에 보내기: a chat answer or a deep research report becomes a wiki note at once, on the server.

No draft, no proposal, no 확정 step and no model call: the note is a confirmed page (`status: reviewed`) the moment
the person presses the button. The path is the one of AI-written new notes (`aijobs.journal_put` then
`aijobs.write_note` → `wiki_fs.new_ai_page`): the recovery record is written and flushed before the page, the page is
created exclusively and flushed, and a crash between the two is finished by `aijobs.restore` on the next start.

What is written (`build`):
- an answer: the question, the answer's text with every fence kept (charts, diagrams, tables, web apps), its chart
  and its rows as blocks and the pictures sent with it copied into the wiki's pictures (`wiki_apps.answer_body`);
- a deep research report: the report as written (its 한눈에 보기 on top, its headings, its 출처 목록), then a
  `## 출처` section of the evidence ledger (S1..Sn with titles, links and the quotes kept for each), then the
  report's chart and rows; the leading `# title` becomes the note's title.
Both start with a line that names the conversation ('대화에서 만든 노트'); the wiki's page head links back to it. Secrets are masked as in exports
(`htmlapp.masked`). A text longer than the note limit (설정 › 위키, else the 100 MB ceiling) is cut at a line with a
notice in the note and in the reply: never in silence.

The front matter says where the note came from: `from_chat`, `from_entry`, `from_kind` ("answer" or "research"),
`from_research` and `created` (`kind` is the wiki's own field for terms, rules and topics and is left alone).
The entry remembers the note (`wiki_sent`): a second press opens it instead of making another (`again` makes another).

The folder: the one the person chose (remembered per project in `local/wiki-send.json`), else 노트/딥리서치 for a
report and 노트/대화 for an answer; a chosen folder that is gone falls back to that default (made when missing).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import secrets

from . import aijobs, htmlapp, wiki, wiki_apps, wiki_limits
from .config import Project

DEFAULTS = {"answer": "노트/대화", "research": "노트/딥리서치"}
SETTINGS = "wiki-send.json"
MAX_SNIPPETS = 2  # quotes of one source in the 출처 section
MAX_SOURCES = 400
BACK = "대화에서 만든 노트"
CUT = ("> 이 노트는 노트 크기 한도({limit:,}자)를 넘어 뒷부분 {left:,}자를 넣지 못했습니다. "
       "전체는 대화에서 볼 수 있습니다.")
FOLDER = re.compile(r"[^\x00-\x1f\\]{1,200}")


class SendError(wiki.WikiError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


# --- settings: the folders and the automatic save of a finished deep research -------------------------------------

def _path(project: Project):
    return project.local / SETTINGS


def settings(project: Project) -> dict:
    """{"folders": {"answer", "research"}, "auto_research": bool, "auto_folder": str | None}."""
    out = {"folders": dict(DEFAULTS), "auto_research": False, "auto_folder": None}
    try:
        data = json.loads(_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return out
    if not isinstance(data, dict):
        return out
    folders = data.get("folders") if isinstance(data.get("folders"), dict) else {}
    for kind in DEFAULTS:
        if isinstance(folders.get(kind), str) and FOLDER.fullmatch(folders[kind]):
            out["folders"][kind] = folders[kind]
    out["auto_research"] = data.get("auto_research") is True
    if isinstance(data.get("auto_folder"), str) and FOLDER.fullmatch(data["auto_folder"]):
        out["auto_folder"] = data["auto_folder"]
    return out


def save_settings(project: Project, changes: dict) -> dict:
    if not isinstance(changes, dict):
        raise SendError(400, "bad", "설정을 읽지 못했습니다.")
    now = settings(project)
    for kind, value in (changes.get("folders") or {}).items() if isinstance(changes.get("folders"), dict) else ():
        if kind in DEFAULTS:
            now["folders"][kind] = _folder(value) or DEFAULTS[kind]
    if "auto_research" in changes:
        if not isinstance(changes["auto_research"], bool):
            raise SendError(400, "bad", "auto_research 는 true 또는 false 입니다.")
        now["auto_research"] = changes["auto_research"]
    if "auto_folder" in changes:
        now["auto_folder"] = _folder(changes["auto_folder"]) or None
    project.local.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = _path(project)
    temporary = path.with_name(f".{secrets.token_hex(6)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8",
                       newline="\n") as handle:
            json.dump({"version": 1, **now}, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return now


def _folder(value) -> str:
    """A folder as typed ("노트/대화"), or "" for none. Spaces around each level go."""
    if not isinstance(value, str):
        return ""
    parts = [part.strip() for part in wiki.nfc(value).replace("\\", "/").split("/") if part.strip()]
    text = "/".join(parts)
    return text if text and FOLDER.fullmatch(text) else ""


# --- what is written ----------------------------------------------------------------------------------------------

def kind_of(entry: dict) -> str:
    return "research" if entry.get("research") else "answer"


def _title(entry: dict, report: str | None) -> str:
    if report:
        first = report.lstrip("﻿\n").split("\n", 1)[0]
        if first.startswith("# "):
            title = " ".join(htmlapp.masked(first[2:]).split())[:120]
            title = "".join(" " if c in '\\/:*?"<>|#[]' or ord(c) < 32 else c for c in title).strip()
            if title:
                return title
    return wiki_apps.title_base(entry, "딥리서치 보고서" if report else "대화의 답")


def _no_title(report: str) -> str:
    text = report.lstrip("﻿\n")
    return text.split("\n", 1)[1].lstrip("\n") if text.startswith("# ") else text


def _cell(text) -> str:
    return " ".join(htmlapp.masked(str(text or "")).split())


def sources_section(sources: list[dict]) -> str:
    """`## 출처`: each source of the ledger with its title, link or place and the quotes kept for it."""
    if not sources:
        return ""
    lines = ["## 출처", ""]
    for source in sources[:MAX_SOURCES]:
        sid = _cell(source.get("id"))
        title = _cell(source.get("title")).replace("[", "(").replace("]", ")") or "(제목 없음)"
        url = str(source.get("url") or "")
        head = (f"- **{sid}** [{title}]({url.replace(')', '%29').replace(' ', '%20')})"
                if re.fullmatch(r"https?://[^\s<>]{1,1000}", url) else f"- **{sid}** {title}")
        where = _cell(source.get("locator") or source.get("path"))
        lines.append(head + (f" · {where[:300]}" if where and where != title else ""))
        for snippet in (source.get("snippets") or [])[:MAX_SNIPPETS]:
            quote = _cell(snippet)[:300]
            if quote:
                lines.append(f"  > “{quote}”")
    if len(sources) > MAX_SOURCES:
        lines.append(f"- 외 {len(sources) - MAX_SOURCES:,}개는 넣지 않았습니다. 대화의 출처 목록에서 볼 수 있습니다.")
    return "\n".join(lines)


def back_line(store, cid: str) -> str:
    """The note's first line: where it came from. The wiki links only to the web, so the way back to the chat is the
    page head's '대화에서 만든 노트' mark (`from_chat`); the line names the conversation."""
    title = ""
    with contextlib.suppress(Exception):
        title = _cell(store._node(cid, "chat").get("title"))[:80] if cid else ""
    return f"> {BACK} · 대화 ‘{title}’" if title else f"> {BACK}"


def fit(body: str) -> tuple[str, dict | None]:
    """The body within the note limit; a longer one is cut at a line, with a notice. (body, cut or None)."""
    most = wiki_limits.most_chars() - 2_000
    if len(body) <= most and not wiki_limits.too_large(body):
        return body, None
    keep = max(1_000, most - 400)
    cut = body.rfind("\n", 0, keep)
    cut = cut if cut > keep // 2 else keep
    while len(body[:cut].encode("utf-8", "replace")) > wiki_limits.CEILING - 10_000:
        cut = int(cut * 0.9)
    head = body[:cut]
    if head.count("```") % 2:   # an open fence would swallow the notice
        head += "\n```"
    left = len(body) - cut
    return head.rstrip("\n") + "\n\n" + CUT.format(limit=most, left=left) + "\n", {"kept": cut, "left": left,
                                                                                    "limit": most}


def build(project: Project, store, cid: str, entry: dict, *, report: str | None = None, sources=None,
          depth: int = 2, project_id: str = "") -> dict:
    """{title, body, cut, kind} of the note. `report`/`sources`: the research's own report and ledger. Pictures
    are copied in now (a write), linked from a note `depth` folders below `wiki/`."""
    kind = "research" if report is not None or entry.get("research") else "answer"
    text = report if report is not None else str(entry.get("text") or "")
    from . import document_language
    # Export is local. Keep sources and quoted snippets verbatim, and never ask a model just to save.
    evidence = tuple(s.get("title") for s in (sources or entry.get("sources") or []) if isinstance(s, dict))
    language = document_language.Guard(entry.get("question"), evidence, project=project, chat=cid)
    text = language.marked(text)
    title = _title(entry, text if kind == "research" else None)
    if entry.get("report_layout") or entry.get("writing_style"):
        from . import report_layout
        text = report_layout.entry_markdown(text, entry, "wiki")
    if kind == "research":
        text = _no_title(text)
        extra = sources_section(sources or [])
        if extra:
            text = text.rstrip("\n") + "\n\n" + extra
    shown = {**entry, "text": text}
    if kind == "research":
        shown["question"] = ""   # the report's own first line says what was asked
    body = wiki_apps.answer_body(project, store, cid, shown, pictures=True, depth=depth)
    body, cut = fit(back_line(store, cid) + "\n\n" + body)
    return {"title": title, "body": body, "cut": cut, "kind": kind}


# --- finding a note already sent ---------------------------------------------------------------------------------

def existing(project: Project, cid: str, entry: dict) -> dict | None:
    """The note this entry was sent as, while it is in the wiki: {path, title}."""
    sent = entry.get("wiki_sent")
    sent = sent if isinstance(sent, dict) else {}

    def matches(page):
        # The saved path is only a hint. A different note may have taken its place.
        # The receipt distinguishes explicit "다시 저장" copies. Older notes have only the source.
        return (page.meta.get("from_chat") == cid and page.meta.get("from_entry") == entry.get("id")
                and (not sent.get("send_id") or page.meta.get("send_id") == sent["send_id"]))

    if isinstance(sent.get("path"), str):
        with contextlib.suppress(wiki.WikiError, OSError, ValueError):
            page = wiki.find(project, sent["path"])
            if matches(page):
                return {"path": page.rel, "title": page.title}
    # A move, rename, or a crash before the entry was told: look only at one page at a time.
    for page in wiki.iter_pages(project):
        if matches(page):
            return {"path": page.rel, "title": page.title}
    return None


# --- the save ----------------------------------------------------------------------------------------------------

def target(project: Project, kind: str, chosen) -> tuple[str, str]:
    """(the folder asked for, the default it falls back to)."""
    default = DEFAULTS[kind]
    return _folder(chosen) or settings(project)["folders"][kind] or default, default


def save(project: Project, store, cid: str, entry: dict, *, folder=None, again: bool = False, report=None,
         sources=None, project_id: str = "") -> dict:
    """The note, made now: {path, title, folder, kind, cut, already}. Journal first, then the page (see module).
    Raises WikiError with the reason when nothing could be written (the chat keeps everything)."""
    if wiki.reserved(project):
        raise SendError(409, "reserved_name", wiki.RESERVED_MESSAGE)
    if not again:
        found = existing(project, cid, entry)
        if found:
            return {**found, "folder": found["path"].rsplit("/", 1)[0] if "/" in found["path"] else "",
                    "kind": kind_of(entry), "cut": None, "already": True}
    kind = "research" if report is not None or entry.get("research") else "answer"
    chosen, fallback = target(project, kind, folder)
    depth = chosen.count("/") + 1
    made = build(project, store, cid, entry, report=report, sources=sources, depth=depth, project_id=project_id)
    send_id = secrets.token_hex(8)
    meta = {"send_id": send_id, "from_chat": cid, "from_entry": str(entry.get("id") or ""), "from_kind": kind,
            "created": dt.datetime.now().isoformat(timespec="seconds")}
    if entry.get("research"):
        meta["from_research"] = str(entry["research"])
    from . import wiki_chat   # a note made of an answer that rests on another PC's shared text keeps the mark (§8.2)
    peers = wiki_chat.from_peer(store.entries(cid), str(entry.get("id") or ""), project)
    if peers:
        meta["from_peer"] = peers
    record = {"version": 1, "id": send_id, "title": made["title"], "text": made["body"],
              "folder": chosen, "ask": "", "summary": "", "at": aijobs.now_iso(), "path": None,
              "sent": {"meta": meta, "fallback": fallback, "depth": depth}}
    journal = aijobs.journal_put(project, record)
    saved = aijobs.write_note(project, record)
    with contextlib.suppress(OSError):   # the page is on the disk: nothing to finish after a restart
        journal.unlink()
    rel = saved["path"]
    return {"path": rel, "title": saved["title"], "send_id": send_id, "folder": rel.rsplit("/", 1)[0] if "/" in rel else "",
            "kind": kind, "cut": made["cut"], "already": False}


def remembered(result: dict) -> dict:
    """What the entry keeps of its note."""
    return {"path": result["path"], "title": result["title"], "at": aijobs.now_iso(),
            **({"send_id": result["send_id"]} if result.get("send_id") else {})}
