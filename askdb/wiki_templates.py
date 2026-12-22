"""Note templates (design wiki more §2): built-in forms, the person's own in `local/wiki-templates/`.

A template is never a page: not in the tree, the search, the warehouse or the link names. Its id is
only ever compared with the listing. The placeholders are a plain one-pass replacement.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import secrets
from pathlib import Path

from . import feature_spec, wiki, wiki_fs, wiki_limits
from .config import Project
from .ingest import redact

MAX_TEMPLATES, MAX_NAME, PREVIEW = 50, 60, 400
MAX_BODY = wiki_limits.CEILING  # a template is a note to be: no cap but the safety ceiling
OWN_ID = re.compile(r"t[0-9a-f]{10}")
HOLES = re.compile(r"\{\{(날짜|시각|제목|담당자)\}\}")
# A picture or document link relative to the note's folder; stored without the `../`, put back per note.
ASSET = re.compile(r"\]\((?:\.\./)+assets/")
STORED_ASSET = re.compile(r"\]\(assets/")

BUILTINS = (
    {"id": "meeting", "name": "회의록", "title": "회의록 {{날짜}}", "folder": "", "review_days": 0, "body": """\
## 일시·장소

{{날짜}} {{시각}} ·

## 참석자

-

## 안건

1.

## 논의 내용

## 결정 사항

-

## 할 일

- [ ] 담당 · 기한

## 다음 회의
"""},
    {"id": "incident", "name": "장애 보고", "title": "장애 보고 {{날짜}}", "folder": "", "review_days": 30, "body": """\
## 요약

## 영향

- 기간:
- 대상:
- 규모:

## 시간순 기록

| 시각 | 일어난 일 | 조치 |
| --- | --- | --- |
|  |  |  |

## 원인

## 조치한 것

## 재발 방지

- [ ]

## 남은 질문
"""},
    {"id": "handover", "name": "업무 인수인계", "title": "업무 인수인계 {{날짜}}", "folder": "", "review_days": 0, "body": """\
## 인계 정보

- 인계자: {{담당자}}
- 인수자:
- 날짜: {{날짜}}

## 맡은 일

| 일 | 주기 | 방법 | 문서 링크 |
| --- | --- | --- | --- |
|  |  |  |  |

## 진행 중인 일

## 계정·권한

이름만 적습니다. 비밀번호는 쓰지 않습니다.

## 연락처

## 주의할 점
"""},
    {"id": feature_spec.KEY, "name": feature_spec.NAME, "title": "기능 명세 {{날짜}}", "folder": "", "review_days": 0,
     "body": feature_spec.form_text().split("\n", 1)[1].strip()},
)
BUILT = {given["id"]: given for given in BUILTINS}


def fill(text: str, title: str = "", owner: str = "", now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now()
    values = {"날짜": now.date().isoformat(), "시각": now.strftime("%H:%M"), "제목": title, "담당자": owner}
    return HOLES.sub(lambda m: values[m[1]], text)


def placed(body: str, depth: int) -> str:
    """`body` as a note `depth` folders below `wiki/` writes its asset links."""
    return STORED_ASSET.sub("](" + "../" * depth + "assets/", body)


def folder_of(project: Project) -> Path:
    return project.local / "wiki-templates"


def _own_files(project: Project) -> list[tuple[str, Path]]:
    root = folder_of(project)
    if not wiki.real_folder(root, project.local):
        return []
    with os.scandir(root) as entries:
        found = sorted((e.name[:-3], root / e.name) for e in entries
                       if e.name.endswith(".md") and OWN_ID.fullmatch(e.name[:-3])
                       and e.is_file(follow_symlinks=False))
    return found


def _load(ident: str, path: Path) -> dict | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    meta, _, body = wiki.split_front(raw.decode("utf-8", "replace"))
    name, title, folder, days = (meta.get(k) for k in ("name", "title", "folder", "review_days"))
    return {"id": ident, "name": _words(name) or ident, "title": _words(title), "folder": _words(folder, 400),
            "review_days": days if type(days) is int and 7 <= days <= 1095 else 0, "body": body, "builtin": False}


def _words(value, most: int = 120) -> str:
    return " ".join(wiki.CONTROL.sub("", value).split())[:most] if isinstance(value, str) else ""


def templates(project: Project) -> list[dict]:
    """The built-in ones first, then the person's own by name."""
    own = [t for t in (_load(ident, path) for ident, path in _own_files(project)) if t]
    return [{**given, "builtin": True} for given in BUILTINS] + sorted(own, key=lambda t: (t["name"].casefold(), t["id"]))


def listing(project: Project) -> list[dict]:
    return [{"id": t["id"], "name": t["name"], "builtin": t["builtin"], "title": t["title"],
             "suggest": fill(t["title"]), "folder": t["folder"], "preview": t["body"][:PREVIEW]}
            for t in templates(project)]


def read(project: Project, ident: str) -> dict:
    if ident in BUILT:
        return {**BUILT[ident], "builtin": True}
    for found, path in _own_files(project):
        if found == ident and (template := _load(ident, path)):
            return template
    raise wiki_fs.error(404, "not_found", "템플릿을 찾을 수 없습니다.")


def _own(project: Project, ident: str) -> Path:
    if ident in BUILT:
        raise wiki_fs.error(403, "builtin", "기본 템플릿은 바꾸거나 지울 수 없습니다.")
    read(project, ident)
    return folder_of(project) / f"{ident}.md"


def _checked(name, body, title, folder) -> tuple[dict, str]:
    name = " ".join(wiki.CONTROL.sub("", wiki.nfc(name)).split()) if isinstance(name, str) else ""
    if not 1 <= len(name) <= MAX_NAME:
        raise wiki_fs.error(400, "bad_name", f"템플릿 이름은 1~{MAX_NAME}자여야 합니다.")
    if not isinstance(body, str):
        raise wiki_fs.error(400, "bad_body", "템플릿 본문은 문자열이어야 합니다.")
    wiki.check_size(body, "템플릿")
    meta = {"name": name}
    if _words(title):
        meta["title"] = _words(title)
    if _words(folder, 400):
        meta["folder"] = _words(folder, 400)
    # masked: a template is shown and copied as it is, and a note saved as one may hold a secret
    # its editor only ever showed masked
    body = redact(body.replace("\r\n", "\n").replace("\r", "\n"), keep_lines=True)[0]
    return meta, ASSET.sub("](assets/", body)


def _write(path: Path, meta: dict, body: str) -> None:
    with wiki_fs.writing():
        wiki_fs.write_private(path, wiki.dump_front(meta) + body)


def _new(project: Project, name, body, title="", folder="", days: int = 0) -> str:
    meta, body = _checked(name, body, title, folder)
    if days:
        meta["review_days"] = days
    if len(_own_files(project)) >= MAX_TEMPLATES:
        raise wiki_fs.error(409, "full", f"내 템플릿은 {MAX_TEMPLATES}개까지 만들 수 있습니다.")
    ident = f"t{secrets.token_hex(5)}"
    _write(folder_of(project) / f"{ident}.md", meta, body)
    return ident


def create(project: Project, name, body, title="", folder="") -> str:
    with wiki.lock(project):
        return _new(project, name, body, title, folder)


def from_note(project: Project, name, path: str) -> str:
    """The note's saved text without front matter, the block markers and its own title heading."""
    with wiki.lock(project):
        page = wiki.read_page(wiki.nfc(path), wiki_fs.locate(project, path, "page"))
        if page.big:
            raise wiki_fs.error(413, "too_large", "노트가 안전 한도(100 MB)를 넘어 템플릿으로 만들 수 없습니다.")
        body = page.before + (page.block or "") + page.after
        body = re.sub(r"\A\s*#[ \t][^\n]*(?:\r?\n)*", "", body)  # a note saved on Windows has CRLF
        return _new(project, name, body, days=page.review_days)


def update(project: Project, ident: str, name, body, title="", folder="") -> None:
    with wiki.lock(project):
        path = _own(project, ident)
        days = read(project, ident)["review_days"]
        meta, body = _checked(name, body, title, folder)
        if days:
            meta["review_days"] = days
        _write(path, meta, body)


def delete(project: Project, ident: str) -> None:
    with wiki.lock(project):
        path = _own(project, ident)
        with wiki_fs.writing():
            path.unlink()
