"""`<project>/boards/`: what a person keeps beside the conversations (design-ask-dashboard §1).
`saved.json` holds saved questions, `corrections.jsonl` the index of corrections. Only askdb writes
them, as whole files (temporary file, then replace, owner-only). Every function is a plain
synchronous one: the server runs them one at a time.
"""
from __future__ import annotations

import json
import secrets
from pathlib import Path

from . import chats
from .config import Project

FOLDER = "boards"
SAVED, VERSION = "saved.json", 1
MAX_SAVED, MAX_TITLE, AUTO_TITLE, MAX_QUESTION = 100, 80, 40, 4000


class BoardError(Exception):
    """A refusal with words for the user."""

    def __init__(self, message: str, status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message, self.status, self.code = message, status, code


def folder(project: Project, make: bool = False) -> Path:
    path = project.root / FOLDER
    if make:
        chats._folder(path)
        if not (path / ".gitignore").exists():
            chats._write(path / ".gitignore", "*\n")
    return path


# --- saved questions ----------------------------------------------------------------------------

def load_saved(project: Project) -> list[dict]:
    """The items, oldest first. A damaged file is refused, never written over."""
    try:
        data = json.loads((folder(project) / SAVED).read_text(encoding="utf-8"))
        items = data["items"]
        assert data["version"] == VERSION and isinstance(items, list)
        assert all(isinstance(i, dict) and isinstance(i.get("id"), str) and isinstance(i.get("title"), str)
                   and isinstance(i.get("question"), str) for i in items)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AssertionError, RecursionError):
        raise BoardError("저장한 질문 파일(boards/saved.json)을 읽을 수 없습니다.", 409, "damaged") from None
    return items


def _store(project: Project, items: list[dict]) -> None:
    chats._write_json(folder(project, make=True) / SAVED, {"version": VERSION, "items": items})


def _title(text) -> str:
    title = " ".join(str(text).split()) if isinstance(text, str) else ""
    if not 1 <= len(title) <= MAX_TITLE:
        raise BoardError(f"이름은 1~{MAX_TITLE}자입니다.")
    return title


def add_saved(project: Project, question) -> tuple[dict, bool]:
    """(the item, whether it is new). The same words are saved once."""
    question = question.strip() if isinstance(question, str) else ""
    if not 1 <= len(question) <= MAX_QUESTION:
        raise BoardError(f"질문은 1~{MAX_QUESTION}자여야 합니다.")
    items = load_saved(project)
    for item in items:
        if item["question"] == question:
            return item, False
    if len(items) >= MAX_SAVED:
        raise BoardError(f"저장한 질문은 {MAX_SAVED}개까지입니다. 쓰지 않는 것을 지우세요.", 409, "full")
    item = {"id": f"s{secrets.token_hex(5)}", "title": " ".join(question.split())[:AUTO_TITLE].strip(),
            "question": question, "created": chats._now(), "last_run": None, "runs": 0}
    _store(project, [*items, item])
    return item, True


def _change(project: Project, sid: str, change) -> dict:
    items = load_saved(project)
    for at, item in enumerate(items):
        if item["id"] == sid:
            items[at] = {**item, **change(item)}
            _store(project, items)
            return items[at]
    raise BoardError("저장한 질문을 찾을 수 없습니다.", 404, "not_found")


def rename_saved(project: Project, sid: str, title) -> dict:
    name = _title(title)
    return _change(project, sid, lambda item: {"title": name})


def ran_saved(project: Project, sid: str) -> dict:
    def count(item):  # a file changed by hand may hold anything here
        runs = item.get("runs")
        return {"last_run": chats._now(), "runs": (runs if type(runs) is int and runs >= 0 else 0) + 1}
    return _change(project, sid, count)


def remove_saved(project: Project, sid: str) -> None:
    items = load_saved(project)
    kept = [item for item in items if item["id"] != sid]
    if len(kept) == len(items):
        raise BoardError("저장한 질문을 찾을 수 없습니다.", 404, "not_found")
    _store(project, kept)
