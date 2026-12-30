"""Conversations of one project, kept on disk under `<project>/chats/` (design §6.1, §6.3).

The web server is the only writer. Every mutating method is a plain synchronous function and the
caller runs them one at a time; `search` and `export_markdown` may run in threads beside them,
which is why the node table is replaced on each change and never edited in place.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import functools
import json
import math
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path

from . import agent, keepsession, keywords, md, modepick, osdep, relpics
from . import statlog
from .config import Project
from .visuals import check_required, required_of

ID = re.compile(r"[cf][0-9a-f]{10}")
CATEGORY = re.compile(r"k[0-9a-f]{8}")
MODEL_ID = re.compile(r"[A-Za-z0-9._:/@-]{1,200}")  # the same as `backends.MODEL_ID`
EFFORT_ID = re.compile(r"[A-Za-z0-9._-]{1,40}")  # the same as `backends.EFFORT_ID`

MAX_CHATS = 500
MAX_FOLDERS = 200
MAX_DEPTH = 6  # folders inside folders
MAX_TITLE = 80
AUTO_TITLE = 40
# No cap of askdb's own on how long a conversation or an answer is (0.9 longctx): only safety ceilings
# that are far past any real use, each with words that say so.
MAX_ENTRIES = 20_000
MAX_LINE = 50 * 1024 * 1024  # bytes of one stored exchange
SHORT_ROWS = 100  # rows kept when a line is over MAX_LINE
OLD_DIGEST = 2000  # characters of an answer's words that a digest kept before 0.9
TOO_LARGE = "\n\n(답이 {mb}MB를 넘어 저장할 때 여기서 잘랐습니다. 원래 {n:,}자였습니다.)"
MAX_QUERY = 100
MAX_HITS = 50
PAGE_SIZE = 50
SEARCH_CACHE_BYTES = 96 * 1024 * 1024
VISUAL_LEVELS = ("off", "less", "auto", "always")  # the same as `visuals.LEVELS`
MAX_SCOPE = 200  # categories and sources of one conversation
MODES = ("data", "plain")  # 자료 질문, 일반 대화 (plainchat)
MAX_SWITCHES = 100  # the mode markers one conversation keeps
PICKED = re.compile(r"s:[^\x00-\x1f\x7f]{1,200}")  # one source, by name
SNIPPET = 40
SAMPLES = 50
TRASH_DAYS = 30
MAX_DELETE = 500  # nodes in one bulk delete (it goes to the trash, so it can be taken back)
MAX_BULK = 200  # nodes in one bulk change, and chats in one proposal of folders
MAX_GROUPS = 30  # folders in one proposal
EXPORT_ROWS = None  # every stored row goes into a copied or exported table (0.9: was 50)

PICTURES = "images"  # chats/images/<chat>/: the pictures sent with its questions (design-chat-images)
# Said after an earlier question that had pictures: only the question they came with sends them.
SEEN = "\n(이 질문에는 사진 {n}장이 함께 있었습니다. 사진은 이번에 다시 보내지 않습니다.)"
TITLES = {"chat": "새 대화", "folder": "새 폴더"}
FULL = "대화가 너무 길어졌습니다. 새 대화를 시작하세요."
STOPPED = "중지했습니다."  # the error of an answer the user stopped: the same text as `web.STOPPED`
INTERRUPTED = "askdb가 꺼지거나 다시 시작되어 이 답이 중단됐습니다. 다시 물어보세요."
RUNNING = "running"  # chats/running/<chat>.json: a question being answered, so a restart can say it ended
ANSWER_MODES = modepick.MODES  # 자동 / 가벼운 / 보통 / 깊은 (older values are read as these)
_KEEP = object()  # "this argument was not given": `parent=None` means the root


class ChatError(Exception):
    """A refusal, with the HTTP status and code the web server answers with."""

    def __init__(self, status: int, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_of(folder: Path) -> threading.RLock:
    """One lock per conversations folder, shared by every ChatStore on it (runs finish on worker threads
    and on the event loop at once; a read-modify-write of the index or a timings file must not interleave)."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(folder), threading.RLock())


def _locked(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class ChatStore:
    def __init__(self, project: Project):
        self._project = project
        self.dir = project.chats
        self.project_root = project.root
        self._lock = _lock_of(self.dir)
        self.index = self.dir / "index.json"
        self.timings = self.dir / "timings.json"
        self.trash = self.dir / "trash"
        self.rev = 0
        self._search_guard = threading.Lock()
        self._search_cache = OrderedDict()
        self._search_bytes = 0
        self._nodes: dict[str, dict] = {}
        self._load()
        self._purge()

    # --- the tree ------------------------------------------------------------------------------

    def tree(self) -> tuple[int, list[dict]]:
        """`rev` and every node: folders by name, then conversations, newest first."""
        rev, nodes = self.rev, self._nodes
        folders = sorted((n for n in nodes.values() if n["type"] == "folder"),
                         key=lambda n: (n["title"].casefold(), n["id"]))
        return rev, [_view(n) for n in [*folders, *_newest(nodes)]]

    def create(self, type: str, parent: str | None, title: str | None = None, mode: str | None = None,
               note: dict | None = None, note_scope: dict | None = None) -> dict:
        """`mode` of a conversation: "data" (자료 질문) or "plain" (일반 대화); None leaves it unset, which
        reads as "data" (every conversation made before 일반 대화 existed). `note` (노트 대화, note_chat): the
        wiki note the conversation is about, `note_scope`: the notes and folders it may use."""
        if type not in TITLES:
            raise ChatError(400, "종류는 chat 또는 folder 입니다.")
        nodes = self._nodes
        self._check_parent(parent)
        limit = MAX_CHATS if type == "chat" else MAX_FOLDERS
        if sum(n["type"] == type for n in nodes.values()) >= limit:
            what = "대화" if type == "chat" else "폴더"
            raise ChatError(409, f"{what}는 프로젝트마다 {limit}개까지 만들 수 있습니다.", "limit")
        if type == "folder" and _depth(nodes, parent) + 1 > MAX_DEPTH:
            raise ChatError(409, f"폴더는 {MAX_DEPTH}단계까지 만들 수 있습니다.", "too_deep")
        name = TITLES[type] if title is None else _title(title)
        node_id = self._new_id(type[0])
        now = _now()
        node = {"id": node_id, "type": type, "title": name, "parent": parent,
                "created_at": now, "updated_at": now}
        if type == "chat":
            node.update(pinned=False, titled=title is not None, count=0)
            if mode is not None:
                if mode not in MODES:
                    raise ChatError(400, "대화 방식은 data 또는 plain 입니다.")
                node["mode"] = mode
            if note is not None:
                node["note"] = _check_note(note)
            if note_scope is not None:
                node["note_scope"] = _check_note_scope(note_scope)
        elif note is not None or note_scope is not None:
            raise ChatError(400, "노트와 범위는 대화에만 정할 수 있습니다.")
        self._commit({**nodes, node_id: node})
        return _view(node)

    def update(self, id: str, *, title=_KEEP, parent=_KEEP, pinned=_KEEP, scope=_KEEP, model=_KEEP,
               effort=_KEEP, answer_mode=_KEEP, connection=_KEEP, visuals=_KEEP, visual_required=_KEEP, mode=_KEEP,
               search=_KEEP, note=_KEEP, note_scope=_KEEP) -> dict:
        """Rename, move, pin, scope and choose the model and level. A conversation's `updated_at`
        moves only with new entries. `model` and `effort` of None (or "") go back to the default;
        a new model drops the level unless one is given with it. `visuals` is the conversation's
        automatic level. `visual_required` selects formats independently of that level.

        `mode` switches between 자료 질문 and 일반 대화 at any point: the entries stay, and `switches` gets
        [entries so far, new mode], the marker line the page draws before the next entry. `search` is the
        switch 필요하면 자료도 찾아보기 of a plain conversation."""
        node = self._node(id)
        changed = dict(node)
        if title is not _KEEP:
            changed["title"] = _title(title)
            if node["type"] == "chat":
                changed["titled"] = True
        if parent is not _KEEP:
            self._check_parent(parent)
            if node["type"] == "folder":
                above = parent
                while above is not None:
                    if above == id:
                        raise ChatError(409, "폴더를 자기 안으로 옮길 수 없습니다.", "cycle")
                    above = self._nodes[above]["parent"]
                if _depth(self._nodes, parent) + _height(self._nodes, id) > MAX_DEPTH:
                    raise ChatError(409, f"폴더는 {MAX_DEPTH}단계까지 만들 수 있습니다.", "too_deep")
            changed["parent"] = parent
        if pinned is not _KEEP:
            if node["type"] != "chat" or not isinstance(pinned, bool):
                raise ChatError(400, "대화만 고정할 수 있습니다.")
            changed["pinned"] = pinned
        if scope is not _KEEP:
            if node["type"] != "chat" or not (
                    isinstance(scope, list) and len(scope) <= MAX_SCOPE
                    and all(isinstance(item, str) and (CATEGORY.fullmatch(item) or PICKED.fullmatch(item))
                            for item in scope)):
                raise ChatError(400, f"범위는 대화에만, 분류·자료 {MAX_SCOPE}개까지 정할 수 있습니다.")
            if scope != node.get("scope", []):
                changed["scope"] = list(scope)
        if mode is not _KEEP:
            if node["type"] != "chat" or mode not in MODES:
                raise ChatError(400, "대화 방식은 대화에만, data 또는 plain 으로 정할 수 있습니다.")
            if mode != node.get("mode", "data"):
                changed["mode"] = mode
                marks = [m for m in node.get("switches") or [] if m[0] != node["count"]]
                # Two modes: a switch back before any new entry undoes the marker at this place.
                if len(marks) == len(node.get("switches") or []):
                    marks.append([node["count"], mode])
                changed["switches"] = marks[-MAX_SWITCHES:]
        if search is not _KEEP:
            if node["type"] != "chat" or not isinstance(search, bool):
                raise ChatError(400, "자료 찾아보기는 대화에만, 켜짐/꺼짐으로 정할 수 있습니다.")
            if search != bool(node.get("search")):
                changed["search"] = search
        if note is not _KEEP or note_scope is not _KEEP:  # 노트 대화 (note_chat): None takes it away
            if node["type"] != "chat":
                raise ChatError(400, "노트와 범위는 대화에만 정할 수 있습니다.")
            for key, value, check in (("note", note, _check_note), ("note_scope", note_scope, _check_note_scope)):
                if value is _KEEP:
                    continue
                if value is None:
                    changed.pop(key, None)
                else:
                    changed[key] = check(value)
        if model is not _KEEP or effort is not _KEEP:
            if node["type"] != "chat":
                raise ChatError(400, "모델은 대화에만 정할 수 있습니다.")
            for key, value, pattern, what in (("model", model, MODEL_ID, "모델 ID"),
                                              ("effort", effort, EFFORT_ID, "추론 강도")):
                if value is _KEEP:
                    continue
                if value in (None, ""):
                    changed.pop(key, None)
                elif isinstance(value, str) and pattern.fullmatch(value):
                    changed[key] = value
                else:
                    raise ChatError(400, f"{what} 형식이 잘못되었습니다.")
            if model is not _KEEP and effort is _KEEP and (model or None) != node.get("model"):
                changed.pop("effort", None)  # levels belong to a model
        if answer_mode is not _KEEP:
            if node["type"] != "chat":
                raise ChatError(400, "답 방식은 대화에만 정할 수 있습니다.")
            if answer_mode in (None, ""):
                changed.pop("answer_mode", None)
            elif modepick.normalize(answer_mode, None):
                changed["answer_mode"] = modepick.normalize(answer_mode)
            else:
                raise ChatError(400, "답 방식은 auto, light, normal, deep 중 하나입니다.")
        if connection is not _KEEP:  # several AI connections: the one this conversation asks (None: the default)
            if node["type"] != "chat":
                raise ChatError(400, "연결은 대화에만 정할 수 있습니다.")
            if connection in (None, ""):
                changed.pop("connection", None)
            elif isinstance(connection, str) and CONNECTION_ID.fullmatch(connection):
                if connection != node.get("connection"):
                    for key in ("model", "effort"):  # a model belongs to its connection
                        if key not in (("model",) if model is not _KEEP else ()) + (("effort",) if effort is not _KEEP else ()):
                            changed.pop(key, None)
                changed["connection"] = connection
            else:
                raise ChatError(400, "연결 형식이 잘못되었습니다.")
        if visuals is not _KEEP:
            if node["type"] != "chat" or not (visuals is None or visuals in VISUAL_LEVELS):
                raise ChatError(400, "시각화는 대화에만 off, less, auto, always 중 하나로 정할 수 있습니다.")
            if visuals is None:
                changed.pop("visuals", None)
            else:
                changed["visuals"] = visuals
        if visual_required is not _KEEP:
            if node["type"] != "chat":
                raise ChatError(400, "필수 시각화는 대화에만 지정할 수 있습니다.")
            try:
                required = check_required(visual_required)
            except ValueError as exc:
                raise ChatError(400, str(exc)) from None
            if required:
                changed["visual_required"] = required
            else:
                changed.pop("visual_required", None)
        if changed != node:
            if node["type"] == "folder":
                changed["updated_at"] = _now()
            self._commit({**self._nodes, id: changed})
        return _view(changed)

    def by_note(self, rel: str, under: bool = False) -> list[dict]:
        """The conversations about the note `rel` (with `under`: about it or any note below the folder `rel`),
        newest first. One that was cut loose from its note (`note.gone`) is not about it any more."""
        rel = unicodedata.normalize("NFC", rel)
        found = []
        for node in _newest(self._nodes):
            note = node.get("note")
            if not isinstance(note, dict) or note.get("gone") or not isinstance(note.get("path"), str):
                continue
            path = note["path"]
            if path == rel or (under and path.startswith(rel + "/")):
                found.append(_view(node))
        return found

    def mark_seen(self, cid: str, count: int) -> dict:
        """The first `count` entries have been looked at. The mark never goes back."""
        node = self._node(cid, "chat")
        seen = min(count, node["count"])
        if seen <= _seen(node):
            return _view(node)  # nothing new: the index and `rev` stay as they are
        changed = {**node, "seen": seen}
        self._commit({**self._nodes, cid: changed})
        return _view(changed)

    def delete(self, id: str, busy_ids) -> list[str]:
        """Move a conversation, or a folder with everything in it, to `trash/`."""
        self._node(id)
        nodes = self._nodes
        removed = [id]
        for parent in removed:  # grows while it is walked
            removed += [n["id"] for n in nodes.values() if n["parent"] == parent]
        if set(removed) & set(busy_ids):
            raise ChatError(409, "답변 중인 대화는 삭제할 수 없습니다.", "busy")
        moved: list[tuple[Path, Path]] = []
        with self._writing():
            _folder(self.dir)
            _folder(self.trash)
            try:
                now = _now()
                _append(self.trash / "index.jsonl",
                        "".join(_dumps({**nodes[nid], "deleted_at": now}) + "\n" for nid in removed))
                for nid in removed:
                    path = self._path(nid)
                    if nodes[nid]["type"] == "chat" and path.is_file():
                        target = self.trash / path.name
                        osdep.replace(path, target)
                        moved.append((path, target))
                        with contextlib.suppress(OSError):
                            os.utime(target)  # the purge counts from now, not from the last answer
                    pictures = self.picture_folder(nid)
                    if nodes[nid]["type"] == "chat" and pictures.is_dir() and not osdep.is_link(pictures):
                        target = self.trash / f"{nid}.images"
                        os.replace(pictures, target)
                        moved.append((pictures, target))
                        with contextlib.suppress(OSError):
                            os.utime(target)
                self._commit({nid: n for nid, n in nodes.items() if nid not in removed})
            except BaseException:
                for path, target in moved:
                    with contextlib.suppress(OSError):
                        osdep.replace(target, path)
                raise
        self._drop_sessions(removed)
        return removed

    def _drop_sessions(self, removed: list[str]) -> None:
        """대화 세션 유지: a deleted conversation's session and transcript go (a restored one starts fresh)."""
        with contextlib.suppress(OSError, ValueError):  # never costs the deletion
            kept = keepsession.load(self.project_root)
            for nid in removed:
                if any(keepsession.unit_key("chat", nid, role) in kept for role in keepsession.ROLES):
                    keepsession.drop_unit(self.project_root, "chat", nid)

    # --- several at once -----------------------------------------------------------------------

    def bulk(self, ids, *, parent=_KEEP, before=_KEEP, pinned=_KEEP, order=None) -> list[dict]:
        """Move, order and pin several nodes in one saved step: all of it or none. A node whose folder
        is chosen too goes with that folder. `before` (a sibling's id, None for the end) puts the
        moved nodes at that place among the siblings of their kind and gives those siblings a manual
        order (`rank`); `order` (the siblings' ids as the person sees them) is the order they start from. `pinned` is for the chosen conversations. Gives back the changed nodes."""
        chosen = self._chosen(ids)
        nodes = {nid: dict(n) for nid, n in self._nodes.items()}
        top = [i for i in chosen if not any(a in chosen for a in _above(nodes, i))]
        if parent is not _KEEP:
            self._check_parent(parent)
            for i in top:
                if nodes[i]["type"] == "folder" and (parent == i or i in _above(nodes, parent)):
                    raise ChatError(409, "폴더를 자기 안으로 옮길 수 없습니다.", "cycle")
            for i in top:
                nodes[i]["parent"] = parent
            for i in top:
                if nodes[i]["type"] == "folder" and _depth(nodes, nodes[i]["parent"]) + _height(nodes, i) > MAX_DEPTH:
                    raise ChatError(409, f"폴더는 {MAX_DEPTH}단계까지 만들 수 있습니다.", "too_deep")
        if before is not _KEEP:
            places = {nodes[i]["parent"] for i in top}
            if len(places) != 1:
                raise ChatError(400, "같은 폴더 안의 항목만 순서를 바꿀 수 있습니다.")
            if before is not None and not (isinstance(before, str) and before in nodes
                                           and nodes[before]["parent"] in places and before not in top):
                raise ChatError(409, "기준이 된 항목이 그 자리에 없습니다. 목록을 새로 고치세요.", "stale")
            if not (order is None or (isinstance(order, list) and len(order) <= len(nodes)
                                       and all(isinstance(i, str) for i in order))):
                raise ChatError(400, "order 는 id 목록이어야 합니다.")
            _place(nodes, places.pop(), top, before, order or [])
        if pinned is not _KEEP:
            if not isinstance(pinned, bool):
                raise ChatError(400, "pinned 는 true 또는 false 여야 합니다.")
            chats = [i for i in chosen if nodes[i]["type"] == "chat"]
            if not chats:
                raise ChatError(400, "대화만 고정할 수 있습니다.")
            for i in chats:
                nodes[i]["pinned"] = pinned
        if nodes != self._nodes:
            self._commit(nodes)
        return [_view(nodes[i]) for i in chosen]

    def delete_many(self, ids, busy_ids) -> list[str]:
        """`delete` for each chosen node (one that sits in a chosen folder goes with it). A busy one
        stops all of it before anything moves."""
        chosen = self._chosen(ids)
        removed: list[str] = []
        for i in chosen:
            if i in self._nodes:
                removed += self._subtree(i)
        if set(removed) & set(busy_ids):
            raise ChatError(409, "답변 중인 대화는 삭제할 수 없습니다.", "busy")
        gone: list[str] = []
        for i in chosen:
            if i in self._nodes:
                gone += self.delete(i, busy_ids)
        return gone

    def delete_each(self, ids, busy_ids) -> tuple[list[str], list[dict]]:
        """`delete` for each chosen node, one failing never stops the rest: (removed, failed). One that
        is gone is `not_found`, one that is or holds a busy conversation is `busy`; a node that sits in
        a chosen folder goes with it."""
        if not (isinstance(ids, list) and 1 <= len(ids) <= MAX_DELETE and all(isinstance(i, str) for i in ids)):
            raise ChatError(400, f"한 번에 1~{MAX_DELETE}개까지 고를 수 있습니다.")
        known = set(self._nodes)
        removed: list[str] = []
        failed: list[dict] = []
        for i in dict.fromkeys(ids):
            if i not in known:
                failed.append({"id": i, "error": "대화나 폴더를 찾을 수 없습니다.", "code": "not_found"})
            elif i in self._nodes:  # not taken along with a folder before it
                try:
                    removed += self.delete(i, busy_ids)
                except ChatError as exc:
                    failed.append({"id": i, "error": str(exc), "code": exc.code or "error"})
        return removed, failed

    def restore(self, ids) -> list[str]:
        """Take nodes back out of the trash (what `delete` gave back as `removed`). One whose folder is
        gone, or too deep now, comes back at the root."""
        if not (isinstance(ids, list) and 1 <= len(ids) <= MAX_DELETE * 4 and all(
                isinstance(i, str) and ID.fullmatch(i) for i in ids)):
            raise ChatError(400, "되살릴 항목이 올바르지 않습니다.")
        wanted = list(dict.fromkeys(ids))
        kept = self._trashed()
        for i in wanted:
            if i not in kept:
                raise ChatError(404, "휴지통에 없습니다. 30일이 지났거나 이미 되살렸습니다.", "not_found")
            if i in self._nodes:
                raise ChatError(409, "이미 있는 항목입니다.", "exists")
        nodes = dict(self._nodes)
        for i in wanted:
            node = {k: v for k, v in kept[i].items() if k != "deleted_at"}
            if node["parent"] is not None and node["parent"] not in nodes and node["parent"] not in wanted:
                node["parent"] = None
            nodes[i] = node
        for i in wanted:  # a folder whose parent is not there to hold it, or one that would be too deep
            if nodes[i]["type"] == "folder" and nodes[i]["parent"] is not None and (
                    _depth(nodes, nodes[i]["parent"]) + _height(nodes, i) > MAX_DEPTH):
                nodes[i] = {**nodes[i], "parent": None}
        for type_, limit, what in (("chat", MAX_CHATS, "대화"), ("folder", MAX_FOLDERS, "폴더")):
            if sum(n["type"] == type_ for n in nodes.values()) > limit:
                raise ChatError(409, f"{what}는 프로젝트마다 {limit}개까지 만들 수 있습니다.", "limit")
        moved: list[tuple[Path, Path]] = []
        with self._writing():
            try:
                for i in wanted:
                    if nodes[i]["type"] != "chat":
                        continue
                    for source, target in ((self.trash / f"{i}.jsonl", self._path(i)),
                                           (self.trash / f"{i}.images", self.picture_folder(i))):
                        if os.path.lexists(source) and not os.path.lexists(target):
                            osdep.replace(source, target) if source.suffix == ".jsonl" else os.replace(source, target)
                            moved.append((target, source))
                    if nodes[i]["count"] and not self._path(i).is_file():
                        raise ChatError(404, "대화 파일이 휴지통에 없습니다.", "not_found")
                self._commit(nodes)
            except BaseException:
                for target, source in moved:
                    with contextlib.suppress(OSError):
                        os.replace(target, source)
                raise
            with contextlib.suppress(OSError):
                listing = self.trash / "index.jsonl"
                lines = listing.read_bytes().decode("utf-8", errors="replace").split("\n")
                left = []
                for line in lines:
                    try:
                        if json.loads(line)["id"] in wanted:
                            continue
                    except (ValueError, KeyError, TypeError):
                        pass
                    if line:
                        left.append(line)
                _write(listing, "".join(line + "\n" for line in left))
        return wanted

    def organize(self, plan) -> dict:
        """A proposal of folders, applied: `plan` is [{"name", "existing" (a folder id or None), "chats"
        [ids]}]. New folders are made at the root; each conversation goes to one folder. All of it or
        none. Gives {"created": [folder ids], "moved": {chat id: the folder it was in}}."""
        if not (isinstance(plan, list) and 1 <= len(plan) <= MAX_GROUPS):
            raise ChatError(400, f"폴더는 한 번에 1~{MAX_GROUPS}개까지 정할 수 있습니다.")
        nodes = {nid: dict(n) for nid, n in self._nodes.items()}
        seen: set[str] = set()
        created: list[str] = []
        moved: dict[str, str | None] = {}
        now = _now()
        for group in plan:
            if not (isinstance(group, dict) and isinstance(group.get("chats"), list)):
                raise ChatError(400, "제안의 형식이 잘못되었습니다.")
            existing = group.get("existing")
            if existing is not None:
                if existing not in self._nodes or self._nodes[existing]["type"] != "folder":
                    raise ChatError(409, "제안에 쓰인 폴더가 없어졌습니다. 다시 제안받으세요.", "stale")
                target = existing
            else:
                title = _title(group.get("name"))
                if sum(n["type"] == "folder" for n in nodes.values()) >= MAX_FOLDERS:
                    raise ChatError(409, f"폴더는 프로젝트마다 {MAX_FOLDERS}개까지 만들 수 있습니다.", "limit")
                target = self._new_id("f")
                while target in nodes:
                    target = self._new_id("f")
                nodes[target] = {"id": target, "type": "folder", "title": title, "parent": None,
                                 "created_at": now, "updated_at": now}
                created.append(target)
            for cid in group["chats"]:
                if not (isinstance(cid, str) and cid in nodes and nodes[cid]["type"] == "chat") or cid in seen:
                    raise ChatError(409, "제안에 쓰인 대화가 없어졌거나 겹칩니다. 다시 제안받으세요.", "stale")
                seen.add(cid)
                if nodes[cid]["parent"] != target:
                    moved[cid] = nodes[cid]["parent"]
                    nodes[cid]["parent"] = target
        if nodes != self._nodes:
            self._commit(nodes)
        return {"created": created, "moved": moved}

    def digest(self, limit: int = MAX_BULK) -> list[dict]:
        """What a model may read to sort conversations: id, title, folder and the first question,
        newest `limit` first. No answer and no data."""
        out = []
        for node in _newest(self._nodes)[:limit]:
            first = ""
            for entry in self._read(node["id"]):
                first = _clean(str(entry.get("question") or "")).replace("\n", " ").strip()
                break
            out.append({"id": node["id"], "title": node["title"], "parent": node["parent"], "first": first[:120]})
        return out

    def _chosen(self, ids) -> list[str]:
        if not (isinstance(ids, list) and 1 <= len(ids) <= MAX_BULK and all(isinstance(i, str) for i in ids)):
            raise ChatError(400, f"한 번에 1~{MAX_BULK}개까지 고를 수 있습니다.")
        chosen = list(dict.fromkeys(ids))
        for i in chosen:
            self._node(i)
        return chosen

    def _subtree(self, id: str) -> list[str]:
        found = [id]
        for parent in found:
            found += [n["id"] for n in self._nodes.values() if n["parent"] == parent]
        return found

    def _trashed(self) -> dict[str, dict]:
        """The nodes the trash lists, the latest line of each."""
        found: dict[str, dict] = {}
        try:
            lines = (self.trash / "index.jsonl").read_bytes().decode("utf-8", errors="replace").split("\n")
        except OSError:
            return found
        for line in lines:
            try:
                node = json.loads(line)
                if ID.fullmatch(node["id"]) and node["type"] in TITLES and isinstance(node["title"], str):
                    found[node["id"]] = node
            except (ValueError, KeyError, TypeError):
                continue
        return found

    # --- entries -------------------------------------------------------------------------------

    def entries(self, cid: str) -> list[dict]:
        self._node(cid, "chat")
        from . import asset_visibility

        return asset_visibility.visible(self.project_root, cid, self._read(cid))

    def _backwards(self, cid: str):
        """Decode complete JSON lines newest first, even if a UTF-8 character spans two blocks."""
        try:
            with self._path(cid).open("rb") as stream:
                for line in _reverse_lines(stream):
                    try:
                        entry = json.loads(line.decode("utf-8"))
                    except ValueError:
                        continue
                    if isinstance(entry, dict):
                        yield entry
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ChatError(500, f"대화를 읽지 못했습니다 ({exc.strerror}).", "io") from None

    def page(self, cid: str, skip: int = 0, focus: str | None = None) -> dict:
        """Count from the tail. Search links open the page containing that particular exchange."""
        from . import asset_visibility

        node = self._node(cid, "chat")
        if focus:
            skip = next((i // PAGE_SIZE * PAGE_SIZE for i, e in enumerate(self._backwards(cid))
                         if e.get("id") == focus), 0)
        if skip < 0:
            skip = 0
        entries, older = [], None
        for index, entry in enumerate(self._backwards(cid)):
            if index < skip:
                continue
            if len(entries) == PAGE_SIZE:
                older = skip + PAGE_SIZE
                break
            entries.append(entry)
        # The JSONL append can survive an interrupted index update. Trust the
        # actual file for page boundaries, including links from search results.
        if skip and not entries:
            return self.page(cid)
        entries.reverse()
        return {"entries": asset_visibility.visible(self.project_root, cid, entries),
                "start": max(0, node["count"] - skip - len(entries)), "older": older,
                "newer": max(0, skip - PAGE_SIZE) if skip else None}

    def update_entry(self, cid: str, eid: str, fields: dict) -> bool:
        """One entry of a chat with `fields` added, the file replaced whole (atomic, flushed). Lines that do not
        read are kept as they are. Gives whether the entry was found. The caller does not await between reading
        the chat and this call (an answer appended meanwhile would be lost)."""
        self._node(cid, "chat")
        path, found = self._path(cid), False
        with self._writing():
            data = path.read_bytes()
            out = []
            for raw in data.split(b"\n"):
                if not raw:
                    continue
                try:
                    entry = json.loads(raw.decode("utf-8"))
                except ValueError:
                    out.append(raw.decode("utf-8", "replace"))
                    continue
                if isinstance(entry, dict) and entry.get("id") == eid:
                    found = True
                    out.append(_line({**entry, **fields}))
                else:
                    out.append(raw.decode("utf-8"))
            if found:
                _write(path, "\n".join(out) + "\n")
        return found

    def append(self, cid: str, entry: dict) -> dict:
        """Add one exchange, on disk before this returns. Gives back the conversation's node."""
        node = self._node(cid, "chat")
        saving = time.monotonic()
        if node["count"] >= MAX_ENTRIES:
            raise ChatError(409, FULL, "too_long")
        with self._writing():
            _folder(self.dir)
            _append(self._path(cid), _line(entry) + "\n")
        error = entry.get("error")
        last = "ok" if error is None else "stopped" if error == STOPPED else "error"
        # An absent `seen` means "all of it": it is written down before the count moves past it.
        changed = {**node, "seen": _seen(node), "last": last, "count": node["count"] + 1,
                   "updated_at": _now()}
        if not node["titled"] and node["count"] == 0:
            changed["title"] = _first_title(entry.get("question")) or node["title"]
        self._commit({**self._nodes, cid: changed})
        statlog.question(self._project, cid, entry, _above(self._nodes, cid)[::-1],
                         save_ms=int((time.monotonic() - saving) * 1000))
        return _view(changed)

    def edit_answer(self, cid: str, eid: str, request: dict) -> dict:
        """Only replace the answer prose. An old tab cannot overwrite a newer revision."""
        from .agent import digest_text

        if set(request) - {"revision", "text", "restore", "use_for_history"}:
            raise ChatError(400, "답변 본문만 수정할 수 있습니다.")
        with self._lock:
            entry = next((row for row in self.entries(cid) if row.get("id") == eid), None)
            if entry is None:
                raise ChatError(404, "답변을 찾을 수 없습니다.", "not_found")
            if entry.get("kind") == "summary" or entry.get("error") or not entry.get("text"):
                raise ChatError(400, "완료된 답변의 본문만 수정할 수 있습니다.")
            if request.get("revision") != entry.get("edit_revision", ""):
                raise ChatError(409, "다른 창에서 수정한 답변입니다. 편집 내용을 복사하고 다시 열어 주세요.", "conflict")
            original = entry.get("original_text", entry["text"])
            restore = request.get("restore", False)
            use = request.get("use_for_history", True)
            if type(restore) is not bool or type(use) is not bool or (restore and "text" in request):
                raise ChatError(400, "수정 옵션을 확인하세요.")
            text = original if restore else request.get("text")
            if not isinstance(text, str) or not text.strip() or "\x00" in text or re.search(r"[\ud800-\udfff]", text):
                raise ChatError(400, "빈 답변이거나 저장할 수 없는 문자가 있습니다.")
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            history = list(entry.get("edit_history", []))
            if entry.get("edited_at") and text != entry["text"]:
                history.append({"at": entry["edited_at"], "text": entry["text"]})
            history = history[-3:]
            original_digest = entry.get("original_digest", entry.get("digest"))
            edited = text != original
            fields = {"text": text, "original_text": original, "original_digest": original_digest,
                      "edit_revision": secrets.token_hex(12), "edited_at": _now() if edited else None,
                      "edit_history": history, "use_for_history": use if edited else True,
                      "digest": digest_text(text, bool(entry.get("evidence"))) if edited and use else original_digest}
            if entry.get("writing_style"):
                from .writing_styles import edited_layout
                layout = edited_layout(entry, text, fields["edit_revision"]) if edited else None
                if layout or entry.get("edited_writing"):
                    fields["edited_writing"] = layout
            # Never use the normal oversize truncation on an edit: preserve evidence and the original.
            while len(_dumps({**entry, **fields}).encode("utf-8")) > MAX_LINE:
                if not history:
                    raise ChatError(413, "원문과 근거를 함께 저장할 수 있는 안전 한도를 넘었습니다. 기존 답변은 그대로입니다.")
                history.pop(0)
            self.amend(cid, eid, fields)
            return {"revision": fields["edit_revision"], "edited": edited}

    def amend(self, cid: str, eid: str, fields: dict) -> dict:
        """Put `fields` into the stored exchange `eid`: the file is rewritten whole and replaced atomically, every
        other line stays byte for byte, the order stays. The conversation's count, time and `seen` do not move.
        ChatError(404) when there is no such exchange."""
        self._node(cid, "chat")
        with self._lock, self._writing():
            path = self._path(cid)
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                data = b""
            lines, found = data.split(b"\n"), None
            for i, raw in enumerate(lines):
                try:
                    entry = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("id") == eid:
                    found = {**entry, **fields}
                    lines[i] = _line(found).encode("utf-8", errors="replace")
                    break  # the first with this id, as `entries` lists it
            if found is None:
                raise ChatError(404, "답변을 찾을 수 없습니다.", "not_found")
            _write(path, b"\n".join(lines).decode("utf-8", errors="replace"))
        return found

    def mark_running(self, cid: str, aid: str, question: str, long_note: dict | None = None) -> None:
        """A question of `cid` is being answered: what a restart needs to say it was cut off."""
        folder = self.dir / RUNNING
        with contextlib.suppress(OSError):
            _folder(self.dir)
            _folder(folder)
            (folder / f"{cid}.json").write_text(json.dumps({"id": aid, "question": question[:4000], "at": _now(),
                                                           "note_resume": (long_note or {}).get("token")},
                                                           ensure_ascii=False), encoding="utf-8", newline="\n")

    def clear_running(self, cid: str) -> None:
        with contextlib.suppress(OSError):
            (self.dir / RUNNING / f"{cid}.json").unlink()

    def recover_running(self) -> list[str]:
        """Questions that were being answered when askdb last stopped (no answer came, no one pressed 중지):
        each gets an entry that says it was interrupted. Called once, when the app first opens the store."""
        folder, done = self.dir / RUNNING, []
        if not folder.is_dir():
            return done
        for path in sorted(folder.glob("*.json")):
            cid = path.stem
            try:
                left = json.loads(path.read_text(encoding="utf-8"))
                if ID.fullmatch(cid) and cid in self._nodes and self._nodes[cid]["type"] == "chat":
                    self.append(cid, {"id": str(left.get("id") or "")[:16], "question": str(left.get("question") or ""),
                                      "at": _now(), "text": "", "assumptions": [], "clarification": None,
                                      "sql": None, "result": None, "chart": None, "queries": [],
                                      "tokens": {"in": 0, "out": 0}, "artifact": None, "error": INTERRUPTED,
                                      "backend": "", "model": "", "effort": None, "seconds": 0.0, "digest": None,
                                      "sources": [], "interrupted": True, "started_at": left.get("at"),
                                      **({"long_note": {"token": left["note_resume"]}} if left.get("note_resume") else {})})
                    done.append(cid)
            except (OSError, ValueError, ChatError):
                pass
            with contextlib.suppress(OSError):
                path.unlink()
        return done

    def name_from_question(self, cid: str, question: str) -> dict:
        """When the first question is asked: an untitled, empty conversation takes its name."""
        node = self._node(cid, "chat")
        title = _first_title(question)
        if node["titled"] or node["count"] or not title or title == node["title"]:
            return _view(node)
        changed = {**node, "title": title}
        self._commit({**self._nodes, cid: changed})
        return _view(changed)

    def history(self, cid: str, turns: int | None = None) -> list[dict]:
        """What the next question sees: every exchange that has a digest, oldest first, untrimmed. The
        exchanges that a later summary stands for (`longctx`: an entry's `compacted`) are that summary.
        `turns`: the person's own cap (설정 › 대화 › 길이 제한), the last that many and no summary."""
        from . import longctx

        summary, told = self._exchanges(cid, turns)
        head = longctx.summary_pair(int(summary.get("turns") or 0), summary["summary"]) if summary else []
        return head + [message for e in told for message in
                       ({"role": "user", "content": _asked(e)}, {"role": "assistant", "content": _told(e)})]

    def exchange_ids(self, cid: str, turns: int | None = None) -> list[str]:
        """The entry of each exchange of `history`, in its order (a summary: the last entry it stands for)."""
        summary, told = self._exchanges(cid, turns)
        return ([summary["upto"]] if summary else []) + [e.get("id") for e in told]

    def _exchanges(self, cid: str, turns: int | None) -> tuple[dict | None, list[dict]]:
        if turns and turns > 0:
            from . import asset_visibility

            self._node(cid, "chat")
            recent = []
            for entry in self._backwards(cid):
                if isinstance(entry.get("compacted"), dict):
                    break  # edits may invalidate a summary. Check the whole range below.
                if entry.get("digest"):
                    recent.append(entry)
                    if len(recent) == turns:
                        return None, asset_visibility.visible(self.project_root, cid, recent[::-1])
            else:
                return None, asset_visibility.visible(self.project_root, cid, recent[::-1])
        entries, start, summary = self.entries(cid), 0, None
        ids = [e.get("id") for e in entries]
        for entry in reversed(entries):
            made = entry.get("compacted")
            if isinstance(made, dict) and isinstance(made.get("summary"), str) and made.get("upto") in ids:
                stop = ids.index(made["upto"]) + 1
                # A summary made before a manual edit can still contain the old answer.
                if any(e.get("edit_revision") for e in entries[:stop]):
                    continue
                start, summary = stop, made
                break
        told = [e for e in entries[start:] if e.get("digest")]
        return (None, told[-turns:]) if turns else (summary, told)

    def picture_folder(self, cid: str, make: bool = False) -> Path:
        """Where the pictures of a conversation are (`cid` is one `ID` passed). OSError with `make`
        when a link stands there."""
        folder = self.dir / PICTURES / cid
        if make:
            for part in (self.dir, self.dir / PICTURES, folder):
                if os.path.lexists(part) and osdep.is_link(part):  # on Windows a missing one "is" a link
                    raise OSError(20, "링크는 쓸 수 없습니다")
                _folder(part)
        return folder

    # --- search and export ---------------------------------------------------------------------

    def _forget_search(self, cid: str):
        with self._search_guard:
            old = self._search_cache.pop(cid, None)
            if old:
                self._search_bytes -= old[1]

    def _messages(self, cid: str):
        """Cache only searchable text, never SQL results or attachments. No lock spans file I/O."""
        try:
            stat = self._path(cid).stat()
        except FileNotFoundError:
            self._forget_search(cid)
            return
        except OSError as exc:
            raise ChatError(500, f"대화를 읽지 못했습니다 ({exc.strerror}).", "io") from None
        stamp = stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        with self._search_guard:
            cached = self._search_cache.get(cid)
            if cached and cached[0] == stamp:
                self._search_cache.move_to_end(cid)
            else:
                cached = None
        if cached:
            yield from cached[2]
            return
        rows, size = [], 512
        for entry in self._backwards(cid):
            question = unicodedata.normalize("NFC", str(entry.get("question") or ""))
            answer = unicodedata.normalize("NFC", keywords.strip(entry.get("text")))
            q, a = question.casefold(), answer.casefold()
            row = (entry.get("id"), entry.get("at"), question, answer,
                   question if q == question else q, answer if a == answer else a)
            yield row
            if size <= SEARCH_CACHE_BYTES:
                size += 16 + sys.getsizeof(row) + sum(sys.getsizeof(v) for v in row[:4])
                if row[4] is not question:
                    size += sys.getsizeof(q)
                if row[5] is not answer:
                    size += sys.getsizeof(a)
                if size <= SEARCH_CACHE_BYTES:
                    rows.append(row)
                else:
                    rows.clear()
        # Only a complete scan can fill a cache entry. Large conversations remain streamable.
        if size <= SEARCH_CACHE_BYTES:
            with self._search_guard:
                old = self._search_cache.pop(cid, None)
                if old:
                    self._search_bytes -= old[1]
                while self._search_cache and self._search_bytes + size > SEARCH_CACHE_BYTES:
                    self._search_bytes -= self._search_cache.popitem(last=False)[1][1]
                if cid in self._nodes:
                    self._search_cache[cid] = stamp, size, rows
                    self._search_bytes += size

    def search(self, q: str) -> list[dict]:
        return self.search_page(q)["hits"]

    def search_page(self, q: str, offset: int = 0, stop: threading.Event | None = None) -> dict:
        """Title and body hits have independent budgets. Each exchange counts at most once."""
        q = q.strip() if isinstance(q, str) else ""
        if not 1 <= len(q) <= MAX_QUERY:
            raise ChatError(400, f"검색어는 1~{MAX_QUERY}자여야 합니다.")
        needle = unicodedata.normalize("NFC", q).casefold()
        chats = _newest(self._nodes)
        hits: list[dict] = []

        def add(node, entry, at, found):
            before, match, after = found
            hits.append({"chat": node["id"], "title": node["title"], "entry": entry, "at": at,
                         "before": before, "match": match, "after": after})

        titles = 0
        for node in chats:
            found = _find(node["title"], needle)
            if found:
                titles += 1
                if titles > offset + MAX_HITS:
                    break
                if titles > offset:
                    add(node, None, node["updated_at"], found)
        messages = 0
        for node in chats:
            if stop and stop.is_set():
                break
            for eid, at, question, answer, folded_q, folded_a in self._messages(node["id"]):
                if stop and stop.is_set():
                    break
                if needle not in folded_q and needle not in folded_a:
                    continue
                messages += 1
                if messages > offset + MAX_HITS:
                    return {"hits": hits, "more": True, "more_titles": titles > offset + MAX_HITS}
                if messages > offset:
                    add(node, eid, at, _find(question if needle in folded_q else answer, needle))
        return {"hits": hits, "more": False, "more_titles": titles > offset + MAX_HITS}

    def export_markdown(self, cid: str, sql: bool = True) -> str:
        node = self._node(cid, "chat")
        return markdown_of(node["title"], self.entries(cid), sql, node.get("switches"))

    # --- expected time -------------------------------------------------------------------------

    def record_time(self, key: str, seconds: float) -> None:
        """One successful answer's duration. A failure to save it is not worth reporting."""
        if not (math.isfinite(seconds) and seconds >= 0):
            return
        samples = self._samples()
        samples[key] = [*samples.get(key, []), {"s": round(float(seconds), 1), "at": _now()}][-SAMPLES:]
        with contextlib.suppress(OSError):
            _folder(self.dir)
            _write_json(self.timings, {"version": 1, "samples": samples})

    def estimate(self, key: str) -> dict | None:
        taken = [sample["s"] for sample in self._samples().get(key, [])][-SAMPLES:]
        if not taken:
            return None
        ranked, half = sorted(taken), len(taken) // 2
        median = ranked[half] if len(ranked) % 2 else (ranked[half - 1] + ranked[half]) / 2
        return {"n": len(taken), "median": round(median, 1),
                "p80": ranked[(4 * len(ranked) + 4) // 5 - 1],  # nearest rank: ceil(0.8 n)
                "last": taken[-1]}

    def _samples(self) -> dict[str, list]:
        try:
            samples = json.loads(self.timings.read_text(encoding="utf-8"))["samples"]
            return {key: [s for s in values if isinstance(s["s"], (int, float))]
                    for key, values in samples.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    # --- the index -----------------------------------------------------------------------------

    def _node(self, id: str, type: str | None = None) -> dict:
        node = self._nodes.get(id) if isinstance(id, str) and ID.fullmatch(id) else None
        if node is None or (type and node["type"] != type):
            raise ChatError(404, "대화를 찾을 수 없습니다.", "not_found")
        return node

    def _check_parent(self, parent) -> None:
        if parent is None:
            return
        node = self._nodes.get(parent) if isinstance(parent, str) else None
        if node is None:
            raise ChatError(404, "폴더를 찾을 수 없습니다.", "not_found")
        if node["type"] != "folder":
            raise ChatError(400, "폴더 안으로만 옮길 수 있습니다.")

    def _new_id(self, prefix: str) -> str:
        while True:
            node_id = prefix + secrets.token_hex(5)
            if node_id not in self._nodes and not self._path(node_id).exists():
                return node_id

    def _path(self, cid: str) -> Path:
        return self.dir / f"{cid}.jsonl"

    def _read(self, cid: str) -> list[dict]:
        """The readable lines of one conversation; a line cut off by a crash is left out."""
        try:
            data = self._path(cid).read_bytes()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise ChatError(500, f"대화를 읽지 못했습니다 ({exc.strerror}).", "io") from None
        entries = []
        # Only "\n" ends a line: JSON leaves U+2028 and its like unescaped inside strings.
        for line in data.split(b"\n"):
            try:
                entry = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
        return entries

    def _commit(self, nodes: dict[str, dict]) -> None:
        """Save first, then take over: a failed write changes nothing in memory."""
        rev = self.rev + 1
        with self._writing():
            self._save(rev, nodes)
        previous = self._nodes
        self._nodes, self.rev = nodes, rev
        for cid in previous.keys() - nodes.keys():
            self._forget_search(cid)
            statlog.emit(self._project, "chat.del", o=cid, p=_above(previous, cid)[::-1])
        for cid, node in nodes.items():
            old = previous.get(cid)
            if old is node:
                continue
            if not old:
                kind = "chat.new"
            elif node["parent"] != old["parent"]:
                kind = "chat.move"
            elif node["title"] != old["title"] and node.get("count") == old.get("count"):
                kind = "chat.rename"
            else:
                continue
            statlog.emit(self._project, kind, o=cid, p=_above(nodes, cid)[::-1])

    def _save(self, rev: int, nodes: dict[str, dict]) -> None:
        _folder(self.dir)
        _write_json(self.index, {"version": 1, "rev": rev, "nodes": list(nodes.values())})

    @contextlib.contextmanager
    def _writing(self):
        try:
            yield
        except OSError as exc:
            raise ChatError(500, f"대화를 저장하지 못했습니다 ({exc.strerror}).", "io") from None

    def _load(self) -> None:
        try:
            data = self.index.read_bytes()
        except FileNotFoundError:
            data = None
        except OSError as exc:  # unreadable is not damaged: do not rebuild over it
            raise ChatError(500, f"대화 목록을 읽지 못했습니다 ({exc.strerror}).", "io") from None
        if data is not None:
            try:
                self.rev, self._nodes = _parse_index(data)
                return
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                with self._writing():
                    osdep.replace(self.index, self.dir / "index.json.bad")
        nodes = self._rebuild()
        if nodes or data is not None:
            self.rev = int(time.time())  # not a number a window may still hold from before
            with self._writing():
                self._save(self.rev, nodes)
            self._nodes = nodes

    def _rebuild(self) -> dict[str, dict]:
        """Conversations as their files tell it: all at the root, titled by the first question."""
        nodes = {}
        for path in sorted(self.dir.glob("c*.jsonl")):
            cid = path.stem
            if not ID.fullmatch(cid):
                continue
            entries = self._read(cid)
            modified = dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="milliseconds")
            first, last = (entries[0], entries[-1]) if entries else ({}, {})
            nodes[cid] = {"id": cid, "type": "chat",
                          "title": _first_title(first.get("question")) or TITLES["chat"], "parent": None,
                          "created_at": str(first.get("at") or modified),
                          "updated_at": str(last.get("at") or modified),
                          "pinned": False, "titled": False, "count": len(entries)}
        return nodes

    def _purge(self) -> None:
        """Forget what has been in the trash for more than `TRASH_DAYS` days."""
        if not self.trash.is_dir():
            return
        limit = time.time() - TRASH_DAYS * 86400
        for path in self.trash.glob("c*.jsonl"):
            with contextlib.suppress(OSError):
                if path.stat().st_mtime < limit:
                    path.unlink()
                    (self.dir / f"{path.stem}.wiki.json").unlink(missing_ok=True)  # what was made from it
        for folder in self.trash.glob("c*.images"):
            with contextlib.suppress(OSError):
                if folder.stat().st_mtime < limit and not osdep.is_link(folder):
                    shutil.rmtree(folder)
        listing = self.trash / "index.jsonl"
        with contextlib.suppress(OSError):
            lines = listing.read_bytes().decode("utf-8", errors="replace").split("\n")
            kept = []
            for line in lines:
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    if dt.datetime.fromisoformat(json.loads(line)["deleted_at"]).timestamp() >= limit:
                        kept.append(line)
            if len(kept) < sum(bool(line) for line in lines):
                _write(listing, "".join(line + "\n" for line in kept))


for _name in ("create", "update", "mark_seen", "delete", "bulk", "delete_many", "restore", "organize",
              "name_from_question", "append", "record_time"):  # the writers: one at a time
    setattr(ChatStore, _name, _locked(getattr(ChatStore, _name)))


def _parse_index(data: bytes) -> tuple[int, dict[str, dict]]:
    """`rev` and the nodes; ValueError and friends when this is not a whole, sound index."""
    index = json.loads(data.decode("utf-8"))
    if index["version"] != 1 or type(index["rev"]) is not int:
        raise ValueError("index")
    nodes = {}
    for node in index["nodes"]:
        sound = (ID.fullmatch(node["id"]) and node["type"] in TITLES and node["id"][0] == node["type"][0]
                 and all(isinstance(node[key], str) for key in ("title", "created_at", "updated_at")))
        if node["type"] == "chat":
            sound = sound and type(node["count"]) is int and all(
                isinstance(node[key], bool) for key in ("pinned", "titled"))
        if not sound:
            raise ValueError("node")
        nodes[node["id"]] = node
    for node in nodes.values():
        seen, parent = set(), node["parent"]
        while parent is not None:
            if parent in seen or nodes[parent]["type"] != "folder":
                raise ValueError("parent")
            seen.add(parent)
            parent = nodes[parent]["parent"]
    return index["rev"], nodes


def _check_note(note) -> dict:
    """The `note` of a node: {"path", "title"?, "gone"?} (note_chat.check_node_note); a refusal is a 400."""
    from . import note_chat

    try:
        return note_chat.check_node_note(note)
    except ValueError as exc:
        raise ChatError(400, str(exc)) from None


def _check_note_scope(scope) -> dict:
    from . import note_chat

    try:
        return note_chat.check_scope(scope)
    except ValueError as exc:
        raise ChatError(400, str(exc)) from None


def _seen(node: dict) -> int:
    seen = node.get("seen")
    return seen if type(seen) is int else node["count"]


CONNECTION_ID = re.compile(r"[a-z_]{1,40}")


def _view(node: dict) -> dict:
    """A copy to hand out. A conversation carries `seen`, `last` and `scope` even when the index
    (one written by 0.6, say) does not; reading never writes them. `model` and `effort` are there
    only when chosen: their absence means the project's default."""
    if node["type"] != "chat":
        return dict(node)
    if (mode := modepick.normalize(node.get("answer_mode"), None)):
        node = {**node, "answer_mode": mode}
    if "visual_required" in node:
        node = {**node, "visual_required": required_of(node)}
    return {**node, "seen": _seen(node), "last": node.get("last"), "scope": list(node.get("scope") or []),
            "mode": node.get("mode") if node.get("mode") in MODES else "data", "search": node.get("search") is True,
            "switches": [list(m) for m in node.get("switches") or []]}


def _reverse_lines(stream):
    end, tail = stream.seek(0, os.SEEK_END), []
    while end:
        start = max(0, end - 65536)
        stream.seek(start)
        parts = stream.read(end - start).split(b"\n")
        end = start
        tail.append(parts.pop())
        if parts:
            if any(tail):
                yield b"".join(reversed(tail))
            tail = [parts[0]]
            yield from reversed(parts[1:])
    if any(tail):
        yield b"".join(reversed(tail))


def _newest(nodes: dict[str, dict]) -> list[dict]:
    return sorted((n for n in nodes.values() if n["type"] == "chat"),
                  key=lambda n: (n["updated_at"], n["id"]), reverse=True)


def _above(nodes: dict[str, dict], id) -> list[str]:
    """The folders above a node, nearest first (the node itself is not in it)."""
    found: list[str] = []
    at = nodes[id]["parent"] if id in nodes else None
    while at is not None and at not in found:
        found.append(at)
        at = nodes[at]["parent"]
    return found


def _siblings(nodes: dict[str, dict], parent, type_: str) -> list[dict]:
    """The nodes of one kind in a folder, in the order they are shown by default and then by `rank`."""
    same = [n for n in nodes.values() if n["parent"] == parent and n["type"] == type_]
    if type_ == "folder":
        same.sort(key=lambda n: (n["title"].casefold(), n["id"]))
    else:
        same.sort(key=lambda n: (n["updated_at"], n["id"]), reverse=True)
    return sorted(same, key=lambda n: (n.get("rank") is None, n.get("rank") or 0))


def _place(nodes: dict[str, dict], parent, moved: list[str], before, order: list[str]) -> None:
    """Give the siblings of each kind a manual order with `moved` put in front of `before`
    (at the end of its kind when `before` is of the other kind or None)."""
    for type_ in ("folder", "chat"):
        mine = [i for i in moved if nodes[i]["type"] == type_]
        if not mine:
            continue
        base = [n["id"] for n in _siblings(nodes, parent, type_)]
        shown = [i for i in dict.fromkeys(order) if i in base]
        rest = [i for i in [*shown, *base] if i not in mine]
        rest = list(dict.fromkeys(rest))
        at = rest.index(before) if before in rest else len(rest)
        for rank, i in enumerate([*rest[:at], *mine, *rest[at:]], 1):
            nodes[i]["rank"] = rank


def _depth(nodes: dict[str, dict], folder: str | None) -> int:
    """Folders from the root down to this one; 0 for the root."""
    depth = 0
    while folder is not None:
        depth, folder = depth + 1, nodes[folder]["parent"]
    return depth


def _height(nodes: dict[str, dict], folder: str) -> int:
    """Levels of folders in this folder's subtree, itself included."""
    return 1 + max((_height(nodes, n["id"]) for n in nodes.values()
                    if n["parent"] == folder and n["type"] == "folder"), default=0)


def _clean(text: str) -> str:
    """NFC without control characters (and without surrogates, which UTF-8 cannot hold)."""
    text = re.sub(r"[\t\r\n]", " ", unicodedata.normalize("NFC", text))
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cs")).strip()


def _title(title) -> str:
    cleaned = _clean(title) if isinstance(title, str) else ""
    if not 1 <= len(cleaned) <= MAX_TITLE:
        raise ChatError(400, f"제목은 1~{MAX_TITLE}자여야 합니다.")
    return cleaned


def _first_title(question) -> str:
    lines = str(question or "").strip().splitlines()
    return _clean(keywords.strip(lines[0]))[:AUTO_TITLE].strip() if lines else ""


def _find(text, needle: str) -> tuple[str, str, str] | None:
    """(before, match, after) around the first place `needle` (NFC, casefolded) is in `text`."""
    text = unicodedata.normalize("NFC", str(text or ""))
    folded = text.casefold()
    at = folded.find(needle)
    if at < 0:
        return None
    start, end = at, at + len(needle)
    if len(folded) != len(text):  # "ß" folds to "ss": map back to the characters as written
        source = [i for i, c in enumerate(text) for _ in c.casefold()]
        start, end = source[start], source[end - 1] + 1
    return tuple(part.replace("\r", " ").replace("\n", " ") for part in
                 (text[max(0, start - SNIPPET):start], text[start:end], text[end:end + SNIPPET]))


def _told(entry: dict) -> str:
    """An earlier answer as later questions are told it: its digest. A digest written before 0.9 kept
    only the first `OLD_DIGEST` characters of the words; the words are still in the entry, so they are
    told whole."""
    digest, text = str(entry["digest"]), entry.get("text")
    if entry.get("edited_at") and not entry.get("use_for_history", True):
        text = entry.get("original_text")
    if isinstance(text, str) and len(text) > OLD_DIGEST and len(digest) >= OLD_DIGEST:
        from .agent import digest_text

        for cited in (bool(entry.get("evidence")), not entry.get("evidence")):
            full = digest_text(text, cited)
            if len(full) > OLD_DIGEST and digest.startswith(full[:OLD_DIGEST]) and not digest.startswith(full):
                return full + digest[OLD_DIGEST:]
    return digest


def _asked(entry: dict) -> str:
    """An earlier question as later ones are told it."""
    question, pictures = str(entry.get("question") or ""), entry.get("images")
    return question + SEEN.format(n=len(pictures)) if isinstance(pictures, list) and pictures else question


SWITCHED = {"plain": "— 여기부터 일반 대화 (등록한 자료 없이) —", "data": "— 여기부터 자료 질문 —"}


def markdown_of(title: str | None, entries: list[dict], sql: bool = True, switches=None) -> str:
    """Markdown of some of a conversation's exchanges: with its title as the heading, or without when
    `title` is None (one exchange copied out of the middle). `switches`: the mode markers of the whole
    conversation ([index, mode]), drawn before the entry at that index."""
    parts = [] if title is None else [f"# {title}"]
    marks = {}
    for item in switches or []:
        if isinstance(item, list) and len(item) == 2 and item[1] in SWITCHED:
            marks[item[0]] = item[1]
    for index, entry in enumerate(entries):
        if index in marks:
            parts.append(f"*{SWITCHED[marks[index]]}*")
        parts += _entry_parts(entry, sql)
    return "\n\n".join(parts) + "\n"


def _entry_parts(entry: dict, with_sql: bool = True) -> list[str]:
    parts = ["## 질문", str(entry.get("question") or "")]
    if isinstance(entry.get("images"), list) and entry["images"]:
        parts.append(f"(사진 {len(entry['images'])}장 첨부 — 내보낸 파일에는 들어 있지 않습니다)")
    parts += ["### 답"]
    if entry.get("text"):
        text = md.unmarked(relpics.plain_markers(entry["text"], entry.get("related")))  # a copy: no keyword markers
        if entry.get("report_layout") or entry.get("writing_style"):
            from . import report_layout
            prefix = "turn" + re.sub(r"[^a-zA-Z0-9_-]", "", str(entry.get("id") or "")) + "-"
            text = report_layout.entry_markdown(text, entry, prefix=prefix)
        parts.append(text)
    parts += relpics.markdown(entry)  # 관련 그림 · 표: names and places, no picture data
    if entry.get("assumptions"):
        parts += ["**가정**", "\n".join(f"- {a}" for a in entry["assumptions"])]
    if entry.get("clarification"):
        parts.append(_quote(f"확인 요청: {entry['clarification']}"))
    if entry.get("error"):
        parts.append(_quote(f"오류: {entry['error']}"))
    if entry.get("wiki_notes"):  # the names only: a proposed text is not part of the answer
        parts.append(agent.wiki_line(entry["wiki_notes"]))
    if entry.get("result"):
        parts.append(_table(entry["result"]))
    if entry.get("visual_plan"):
        from . import visual_plan

        extra = visual_plan.export_markdown(entry)
        if extra:
            parts.append(extra)
    if with_sql and entry.get("sql"):
        sql = str(entry["sql"]).strip()
        fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`{3,}", sql))])
        parts.append(f"{fence}sql\n{sql}\n{fence}")
    if entry.get("evidence"):
        parts += ["**근거**", "\n".join(_evidence(e, with_sql) for e in entry["evidence"] if isinstance(e, dict))]
    if entry.get("sources"):
        parts += ["**참고한 파일**", "\n".join(_source(s) for s in entry["sources"])]
    seconds = entry.get("seconds")
    plain = entry.get("mode") == "plain"
    meta = [entry.get("at"), "일반 대화" if plain and not entry.get("lookup") else
            "일반 대화 (자료 찾아봄)" if plain else None, entry.get("backend"), entry.get("model"),
            None if seconds is None else f"{seconds}초"]
    parts.append(" · ".join(str(item) for item in meta if item))
    return parts


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.splitlines())


def _source(item: dict) -> str:
    """One line of the files an answer was given."""
    source, path, lines = (" ".join(str(item.get(k) or "").splitlines()).replace("`", "'")
                           for k in ("source", "path", "lines"))
    return f"- `{path}` ({source}, {lines}줄)"


def _evidence(item: dict, with_sql: bool = True) -> str:
    """One line of the evidence of an answer: `[n] source/path:lines`."""
    if item.get("kind") == "sql":
        return f"- [{item.get('n')}] 조회 결과{' (아래 SQL)' if with_sql else ''}"
    place, lines = (" ".join(str(item.get(k) or "").splitlines()).replace("`", "'") for k in ("source", "lines"))
    path = " ".join(str(item.get("path") or "").splitlines()).replace("`", "'")
    return f"- [{item.get('n')}] `{place}/{path}{':' + lines if lines else ''}`"


def _table(result: dict) -> str:
    def row(values) -> str:
        cells = ("" if v is None else " ".join(str(v).splitlines()).replace("|", "\\|") for v in values)
        return f"| {' | '.join(cells)} |"

    rows = result.get("rows") or []
    columns = result.get("columns") or []
    lines = [row(columns), row(["---"] * len(columns)), *(row(r) for r in rows[:EXPORT_ROWS])]
    more = len(rows) - EXPORT_ROWS if EXPORT_ROWS else 0
    if more > 0:
        lines.append(f"\n… 외 {more}행{' 이상' if result.get('truncated') else ''}")
    elif result.get("truncated"):  # the stored result itself had more rows than were kept
        lines.append(f"\n(저장된 {len(rows):,}행까지입니다. 조회 결과는 더 있었습니다.)")
    return "\n".join(lines)


def _line(entry: dict) -> str:
    """One entry as a JSON line within the safety ceiling. The caller's dict is left alone. The words are
    kept whole; only past `MAX_LINE` are the result's rows shortened (the table says so) and, if that is
    not enough, the words cut with a note that says where and how long they were."""
    line = _dumps(entry)
    result = entry.get("result")
    if len(line.encode("utf-8", errors="replace")) > MAX_LINE and result:
        entry = {**entry, "result": {**result, "rows": result["rows"][:SHORT_ROWS], "truncated": True}}
        line = _dumps(entry)
    if len(line.encode("utf-8", errors="replace")) > MAX_LINE:
        line = _dumps(_within(entry))
    return line


def _within(entry: dict) -> dict:
    """The entry with its words (and their digest) cut to fit `MAX_LINE`, each with a note that says so."""
    keys = [key for key in ("text", "digest") if isinstance(entry.get(key), str) and entry[key]]
    raw = {key: entry[key].encode("utf-8", errors="replace") for key in keys}
    rest = len(_dumps({**entry, **{key: "" for key in keys}}).encode("utf-8", errors="replace"))
    ratio = max(0, MAX_LINE - rest - 4096) / max(1, sum(map(len, raw.values())))
    while True:
        cut = {**entry, **{key: raw[key][:int(len(raw[key]) * ratio)].decode("utf-8", errors="ignore")
                           + TOO_LARGE.format(mb=f"{MAX_LINE / 1048576:g}", n=len(entry[key])) for key in keys}}
        if ratio <= 0 or len(_dumps(cut).encode("utf-8", errors="replace")) <= MAX_LINE:
            return cut
        ratio *= 0.9  # escapes made the words longer than their bytes


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="milliseconds")


def _folder(path: Path) -> None:
    """An owner-only folder; the conversations folder also keeps itself out of git."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    if path.name == "chats" and not (path / ".gitignore").exists():
        _write(path / ".gitignore", "*\n")


def _write(path: Path, text: str) -> None:
    """Replace a file as a whole, owner-only."""
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        osdep.make_private(handle)
        with os.fdopen(handle, "w", encoding="utf-8", errors="replace", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        osdep.replace(temp, path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp)  # gone already when the replace worked


def _write_json(path: Path, value) -> None:
    _write(path, _dumps(value) + "\n")


def _append(path: Path, text: str) -> None:
    """Add whole lines with one write, after ending a line that a crash left open."""
    try:
        with path.open("rb") as file:
            file.seek(-1, os.SEEK_END)
            if file.read(1) != b"\n":
                text = "\n" + text
    except OSError:  # no file yet, or an empty one
        pass
    handle = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    osdep.make_private(handle)
    with os.fdopen(handle, "a", encoding="utf-8", errors="replace", newline="\n") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
