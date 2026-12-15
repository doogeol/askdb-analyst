"""Conversations of one project, kept on disk under `<project>/chats/` (design §6.1, §6.3).

The web server is the only writer. Every mutating method is a plain synchronous function and the
caller runs them one at a time; `search` and `export_markdown` may run in threads beside them,
which is why the node table is replaced on each change and never edited in place.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import re
import secrets
import shutil
import tempfile
import time
import unicodedata
from pathlib import Path

from . import agent, osdep
from .config import Project

ID = re.compile(r"[cf][0-9a-f]{10}")
CATEGORY = re.compile(r"k[0-9a-f]{8}")
MODEL_ID = re.compile(r"[A-Za-z0-9._:/@-]{1,200}")  # the same as `backends.MODEL_ID`
EFFORT_ID = re.compile(r"[A-Za-z0-9._-]{1,40}")  # the same as `backends.EFFORT_ID`

MAX_CHATS = 500
MAX_FOLDERS = 200
MAX_DEPTH = 6  # folders inside folders
MAX_TITLE = 80
AUTO_TITLE = 40
MAX_ENTRIES = 500
MAX_TEXT = 100_000
MAX_LINE = 2 * 1024 * 1024  # bytes
SHORT_ROWS = 100  # rows kept when a line is over MAX_LINE
HISTORY_EXCHANGES = 8
HISTORY_CHARS = 24_000
MAX_QUERY = 100
MAX_HITS = 50
MAX_SCOPE = 200  # categories and sources of one conversation
PICKED = re.compile(r"s:[^\x00-\x1f\x7f]{1,200}")  # one source, by name
SNIPPET = 40
SAMPLES = 50
TRASH_DAYS = 30
EXPORT_ROWS = 50

PICTURES = "images"  # chats/images/<chat>/: the pictures sent with its questions (design-chat-images)
# Said after an earlier question that had pictures: only the question they came with sends them.
SEEN = "\n(이 질문에는 사진 {n}장이 함께 있었습니다. 사진은 이번에 다시 보내지 않습니다.)"
TITLES = {"chat": "새 대화", "folder": "새 폴더"}
FULL = "대화가 너무 길어졌습니다. 새 대화를 시작하세요."
STOPPED = "중지했습니다."  # the error of an answer the user stopped: the same text as `web.STOPPED`
_KEEP = object()  # "this argument was not given": `parent=None` means the root


class ChatError(Exception):
    """A refusal, with the HTTP status and code the web server answers with."""

    def __init__(self, status: int, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


class ChatStore:
    def __init__(self, project: Project):
        self.dir = project.chats
        self.index = self.dir / "index.json"
        self.timings = self.dir / "timings.json"
        self.trash = self.dir / "trash"
        self.rev = 0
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

    def create(self, type: str, parent: str | None, title: str | None = None) -> dict:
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
        self._commit({**nodes, node_id: node})
        return _view(node)

    def update(self, id: str, *, title=_KEEP, parent=_KEEP, pinned=_KEEP, scope=_KEEP, model=_KEEP,
               effort=_KEEP) -> dict:
        """Rename, move, pin, scope and choose the model and level. A conversation's `updated_at`
        moves only with new entries. `model` and `effort` of None (or "") go back to the default;
        a new model drops the level unless one is given with it."""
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
        if changed != node:
            if node["type"] == "folder":
                changed["updated_at"] = _now()
            self._commit({**self._nodes, id: changed})
        return _view(changed)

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
        return removed

    # --- entries -------------------------------------------------------------------------------

    def entries(self, cid: str) -> list[dict]:
        self._node(cid, "chat")
        return self._read(cid)

    def append(self, cid: str, entry: dict) -> dict:
        """Add one exchange, on disk before this returns. Gives back the conversation's node."""
        node = self._node(cid, "chat")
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
        return _view(changed)

    def name_from_question(self, cid: str, question: str) -> dict:
        """When the first question is asked: an untitled, empty conversation takes its name."""
        node = self._node(cid, "chat")
        title = _first_title(question)
        if node["titled"] or node["count"] or not title or title == node["title"]:
            return _view(node)
        changed = {**node, "title": title}
        self._commit({**self._nodes, cid: changed})
        return _view(changed)

    def history(self, cid: str) -> list[dict]:
        """What the next question sees: the last exchanges that have a digest, oldest first."""
        told = [(_asked(e), str(e["digest"]))
                for e in self.entries(cid) if e.get("digest")][-HISTORY_EXCHANGES:]
        while told and sum(len(q) + len(a) for q, a in told) > HISTORY_CHARS:
            del told[0]
        return [message for question, answer in told for message in
                ({"role": "user", "content": question}, {"role": "assistant", "content": answer})]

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

    def search(self, q: str) -> list[dict]:
        """Title hits, then message hits (one per exchange), newest conversation first."""
        q = q.strip() if isinstance(q, str) else ""
        if not 1 <= len(q) <= MAX_QUERY:
            raise ChatError(400, f"검색어는 1~{MAX_QUERY}자여야 합니다.")
        needle = unicodedata.normalize("NFC", q).casefold()
        chats = _newest(self._nodes)
        hits: list[dict] = []

        def add(node: dict, entry: str | None, at, found: tuple[str, str, str]) -> bool:
            before, match, after = found
            hits.append({"chat": node["id"], "title": node["title"], "entry": entry, "at": at,
                         "before": before, "match": match, "after": after})
            return len(hits) >= MAX_HITS

        for node in chats:
            found = _find(node["title"], needle)
            if found and add(node, None, node["updated_at"], found):
                return hits
        for node in chats:
            for entry in reversed(self._read(node["id"])):
                found = _find(entry.get("question"), needle) or _find(entry.get("text"), needle)
                if found and add(node, entry.get("id"), entry.get("at"), found):
                    return hits
        return hits

    def export_markdown(self, cid: str, sql: bool = True) -> str:
        node = self._node(cid, "chat")
        return markdown_of(node["title"], self._read(cid), sql)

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
        self._nodes, self.rev = nodes, rev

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


def _seen(node: dict) -> int:
    seen = node.get("seen")
    return seen if type(seen) is int else node["count"]


def _view(node: dict) -> dict:
    """A copy to hand out. A conversation carries `seen`, `last` and `scope` even when the index
    (one written by 0.6, say) does not; reading never writes them. `model` and `effort` are there
    only when chosen: their absence means the project's default."""
    if node["type"] != "chat":
        return dict(node)
    return {**node, "seen": _seen(node), "last": node.get("last"), "scope": list(node.get("scope") or [])}


def _newest(nodes: dict[str, dict]) -> list[dict]:
    return sorted((n for n in nodes.values() if n["type"] == "chat"),
                  key=lambda n: (n["updated_at"], n["id"]), reverse=True)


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
    return _clean(lines[0])[:AUTO_TITLE].strip() if lines else ""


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


def _asked(entry: dict) -> str:
    """An earlier question as later ones are told it."""
    question, pictures = str(entry.get("question") or ""), entry.get("images")
    return question + SEEN.format(n=len(pictures)) if isinstance(pictures, list) and pictures else question


def markdown_of(title: str | None, entries: list[dict], sql: bool = True) -> str:
    """Markdown of some of a conversation's exchanges: with its title as the heading, or without when
    `title` is None (one exchange copied out of the middle)."""
    parts = [] if title is None else [f"# {title}"]
    for entry in entries:
        parts += _entry_parts(entry, sql)
    return "\n\n".join(parts) + "\n"


def _entry_parts(entry: dict, with_sql: bool = True) -> list[str]:
    parts = ["## 질문", str(entry.get("question") or "")]
    if isinstance(entry.get("images"), list) and entry["images"]:
        parts.append(f"(사진 {len(entry['images'])}장 첨부 — 내보낸 파일에는 들어 있지 않습니다)")
    parts += ["### 답"]
    if entry.get("text"):
        parts.append(str(entry["text"]))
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
    if with_sql and entry.get("sql"):
        sql = str(entry["sql"]).strip()
        fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`{3,}", sql))])
        parts.append(f"{fence}sql\n{sql}\n{fence}")
    if entry.get("evidence"):
        parts += ["**근거**", "\n".join(_evidence(e, with_sql) for e in entry["evidence"] if isinstance(e, dict))]
    if entry.get("sources"):
        parts += ["**참고한 파일**", "\n".join(_source(s) for s in entry["sources"])]
    seconds = entry.get("seconds")
    meta = [entry.get("at"), entry.get("backend"), entry.get("model"),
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
    more = len(rows) - EXPORT_ROWS
    if more > 0:  # a truncated result had more rows than were kept
        lines.append(f"\n… 외 {more}행{' 이상' if result.get('truncated') else ''}")
    return "\n".join(lines)


def _line(entry: dict) -> str:
    """One entry as a JSON line within the size limits. The caller's dict is left alone."""
    if isinstance(entry.get("text"), str) and len(entry["text"]) > MAX_TEXT:
        entry = {**entry, "text": entry["text"][:MAX_TEXT]}
    line = _dumps(entry)
    result = entry.get("result")
    if len(line.encode("utf-8", errors="replace")) > MAX_LINE and result:
        line = _dumps({**entry, "result": {**result, "rows": result["rows"][:SHORT_ROWS], "truncated": True}})
    return line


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
