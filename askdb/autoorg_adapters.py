"""The trees `autoorg` organises, each behind `autoorg.TreeAdapter`. Every change goes through the tree's own
mutation code (the chat store, `wiki_fs`, `categories`), never around it, so its checks, link rewriting, pins,
drafts and limits all hold.

- chats: `chats.ChatStore` (folder and chat ids are stable; a removed folder goes to the chat trash and comes
  back under its id).
- wiki: `wiki_fs` (ids are paths; a move or rename rewrites links through `wiki_fs.move` / `wiki_fs.rename`;
  a page with unsaved text or an open draft is `busy` and is never moved). Notes cannot sit at `wiki/` itself:
  the default folder 노트 is the wiki's unfiled place (`inbox`).
- sources: `categories` (source names are the items, category ids the folders).
- dashboards: `DashboardAdapter`, a stub the dashboard-tree branch plugs a backend into.
"""
from __future__ import annotations

import os
import unicodedata
from pathlib import Path

from .autoorg import UNTITLED, Folder, Item, OrganiseError, TreeAdapter, View


def _untitled(title: str) -> bool:
    return " ".join(unicodedata.normalize("NFC", str(title or "")).split()).casefold() in UNTITLED


class ChatsAdapter(TreeAdapter):
    tree = "chats"
    titles = True

    def __init__(self, store, busy_ids=(), holding=None):
        """`holding() -> (items, folders)`: what the person's windows have open now (`aijobs.held`), read at each look."""
        from . import chats
        self.store, self.busy_ids, self.chats = store, set(busy_ids), chats
        self.holding = holding or (lambda: (set(), set()))

    @property
    def held_folders(self) -> frozenset:
        return frozenset(self.holding()[1])
        self.max_depth = min(3, chats.MAX_DEPTH)

    def list_items(self) -> list[Item]:
        out, busy = [], self.busy_ids | set(self.holding()[0])
        for node in self.store.tree()[1]:
            if node["type"] != "chat":
                continue
            first = ""
            try:
                for entry in self.store._read(node["id"]):
                    first = " ".join(str(entry.get("question") or "").split())
                    break
            except Exception:  # an unreadable conversation is organised by its title
                first = ""
            out.append(Item(id=node["id"], title=node["title"], parent=node["parent"], text=first[:800],
                            updated=node.get("updated_at", ""), busy=node["id"] in busy,
                            untitled=not node.get("titled", False) and node.get("count", 0) > 0
                            or _untitled(node["title"])))
        return out

    def list_folders(self) -> list[Folder]:
        return [Folder(n["id"], n["title"], n["parent"]) for n in self.store.tree()[1] if n["type"] == "folder"]

    def move(self, item_id, folder_id, etag=None) -> str:
        self.store.update(item_id, parent=folder_id)
        return item_id

    def create_folder(self, name, parent) -> str:
        return self.store.create("folder", parent, name)["id"]

    def rename_folder(self, folder_id, name) -> str:
        self.store.update(folder_id, title=name)
        return folder_id

    def move_folder(self, folder_id, parent) -> str:
        self.store.update(folder_id, parent=parent)
        return folder_id

    def delete_folder(self, folder_id) -> None:
        nodes = self.store.tree()[1]
        if any(n["parent"] == folder_id for n in nodes):
            raise OrganiseError(409, "비어 있지 않은 폴더는 지우지 않습니다.", "not_empty")
        self.store.delete(folder_id, self.busy_ids)

    def restore_folder(self, folder_id, name, parent) -> str:
        try:
            self.store.restore([folder_id])
            return folder_id
        except self.chats.ChatError:
            return self.create_folder(name, parent)

    def set_title(self, item_id, title, etag=None) -> str:
        self.store.update(item_id, title=title)
        return item_id


class WikiAdapter(TreeAdapter):
    tree = "wiki"
    titles = True

    def __init__(self, project, holding=None):
        """`holding() -> (items, folders)`: notes a window has open (the editor, a tab) and the folder the new-note
        dialog chose, read at each look (`aijobs.held`). Neither is moved or renamed."""
        from . import wiki, wiki_fs
        self.project, self.wiki, self.fs = project, wiki, wiki_fs
        self.holding = holding or (lambda: (set(), set()))
        self.inbox = wiki_fs.DEFAULT_FOLDER
        self.max_depth = wiki.MAX_DEPTH

    @property
    def held_folders(self) -> frozenset:
        return frozenset(self.wiki.nfc(f) for f in self.holding()[1])

    def list_items(self) -> list[Item]:
        wiki, fs = self.wiki, self.fs
        pages = [p for p in wiki.pages(self.project)
                 if p.kind == "note" and p.rel != "index.md" and not fs.system(p.rel.split("/")[0])]
        names: dict[str, int] = {}
        held = {wiki.nfc(h) for h in self.holding()[0]}
        for page in pages:
            names[page.rel.rsplit("/", 1)[-1]] = names.get(page.rel.rsplit("/", 1)[-1], 0) + 1
        out = []
        for page in pages:
            base = page.rel.rsplit("/", 1)[-1]
            meta = page.meta or {}
            body = page.before or ""
            title = page.title
            out.append(Item(
                id=page.rel, title=title, parent=page.folder or None, text=body[:800],
                key=base if names[base] == 1 else page.rel,
                tags=tuple(str(t) for t in meta.get("tags", []) if isinstance(t, (str, int)))
                if isinstance(meta.get("tags"), list) else (),
                kind=page.kind, updated=str(meta.get("updated", "")),
                readonly=bool(meta.get("built_from")) or bool(page.big) or meta.get("status") == "archived",
                sensitive=bool(meta.get("sensitive") or meta.get("private")),
                busy=page.rel in held or fs.draft_info(self.project, page.rel) is not None,
                untitled=_untitled(title) or (not meta.get("title") and _untitled(page.name)),
                etag=wiki.sha(page.raw)))
        return out

    def list_folders(self) -> list[Folder]:
        out = []
        for entry in self.fs.tree(self.project):
            path = entry["path"]
            parent, _, name = path.rpartition("/")
            out.append(Folder(path, name, parent or None, system=entry["system"] or path == self.inbox))
        return out

    def move(self, item_id, folder_id, etag=None) -> str:
        to = folder_id if folder_id is not None else self.inbox
        if to == self.inbox and not (self.project.wiki / to).is_dir():
            self.fs.new_folder(self.project, None, to)
        return self.fs.move(self.project, item_id, "page", to, etag, True, False)["path"]

    def create_folder(self, name, parent) -> str:
        return self.fs.new_folder(self.project, parent, name)

    def rename_folder(self, folder_id, name) -> str:
        return self.fs.rename(self.project, folder_id, "folder", name, None, True, False)["path"]

    def move_folder(self, folder_id, parent) -> str:
        return self.fs.move(self.project, folder_id, "folder", parent or "", None, True, False)["path"]

    def delete_folder(self, folder_id) -> None:
        with self.wiki.lock(self.project):
            folder = self.fs.locate(self.project, folder_id, "folder")
            left = [name for name in os.listdir(folder) if name not in (".DS_Store", "Thumbs.db", "desktop.ini")]
            if left:
                raise OrganiseError(409, "비어 있지 않은 폴더는 지우지 않습니다.", "not_empty")
            for name in os.listdir(folder):
                os.unlink(folder / name)
            os.rmdir(folder)

    def restore_folder(self, folder_id, name, parent) -> str:
        if parent is not None and not (self.project.wiki / parent).is_dir():  # the parent is gone too
            parent = None
        return self.fs.new_folder(self.project, parent, name)

    def set_title(self, item_id, title, etag=None) -> str:
        return self.fs.rename(self.project, item_id, "page", title, etag, True, False)["path"]


class SourcesAdapter(TreeAdapter):
    """Sources by what they are: `srcclass` tells a git repository, a website, a mailbox, a folder of documents,
    of tables, of code or of scans from the entry and the file names (never contents), and the person's own
    categories are reused when their name means that kind ('git저장소' is 'Git 저장소'). Only what stays unsure
    goes to the model, as one line of facts."""
    tree = "sources"
    taxonomy = True
    WALK_SECONDS = 6.0  # the walks of one run together; after it, sources are told by kind and name only

    def __init__(self, project):
        from . import categories
        self.project, self.cats = project, categories
        self.max_depth = categories.MAX_DEPTH
        self.entries: dict[str, dict] = {}

    def list_items(self) -> list[Item]:
        cats = self.cats.load(self.project)
        if cats.error:  # a damaged file is left alone: nothing to organise
            return []
        out = []
        self.entries = {}
        for source in self.project.load().get("sources") or []:
            name = str(source.get("name"))
            kind = str(source.get("type") or "")
            self.entries[name] = source
            where = source.get("path") or source.get("dir") or source.get("url") or ""
            hint = os.path.basename(str(where).rstrip("/\\")) if where else ""
            sensitive = bool(source.get("sensitive") or source.get("masked") or source.get("mask")
                             or kind in ("mail", "pst", "mailbox", "outlook-live") or source.get("file"))
            # The kind alone tells some classes at once (no walk): the rest are known after `preclassify`.
            facet = "git" if kind == "github" else "site" if kind == "site" else \
                "talk" if kind == "outlook-live" or source.get("file") else ""
            out.append(Item(id=name, title=name, parent=cats.sources.get(name), text=f"{kind} {hint}".strip(),
                            kind=kind, sensitive=sensitive, readonly=bool(source.get("archived")), facet=facet))
        return out

    # --- the first pass without a model -------------------------------------------------------------------

    def guesses(self, items: list[Item]) -> dict:
        """item id -> (Facts, Guess), the walks bounded by WALK_SECONDS together."""
        import time as _time

        from . import srcclass

        deadline, out = _time.monotonic() + self.WALK_SECONDS, {}
        for item in items:
            entry = self.entries.get(item.id) or {"name": item.id, "type": item.kind}
            facts = srcclass.facts_of(self.project, entry, budget=min(srcclass.SOURCE_SECONDS,
                                                                       max(0.0, deadline - _time.monotonic())))
            out[item.id] = (facts, srcclass.classify(facts))
        return out

    def pin_of(self, state: dict, facts, guess) -> dict | None:
        for rule in state.get("pins") or []:
            value = rule.get("value")
            if rule.get("by") == "host" and value and value in (facts.host, facts.remote):
                return rule
            if rule.get("by") == "class" and value and value == guess.cls:
                return rule
            if rule.get("by") == "path" and value:
                where = str((self.entries.get(facts.name) or {}).get("path") or "")
                if where and (where == value or where.startswith(value.rstrip("/\\") + os.sep)
                              or where.startswith(value.rstrip("/\\") + "/")):
                    return rule
        return None

    def preclassify(self, items, view, state):
        from . import autoorg, srcclass

        known = self.guesses(list(view.items.values()))
        for item in view.items.values():  # every item's kind: the guard, the neighbours and the folders use it
            facts, guess = known[item.id]
            item.facet = guess.cls or item.facet
            item.text = srcclass.facts_line(facts, guess)
        folders = [(f.id, f.name, view.depth(f.id)) for f in view.folders.values()
                   if not f.system and not autoorg.excluded(state, view, f.id)]
        members: dict[str, set[str]] = {}
        for item in view.items.values():
            if not view.unfiled(item) and item.key not in state.get("ai_placed", {}):
                members.setdefault(item.parent, set()).add(item.facet)
        out = {}
        for item in items:
            facts, guess = known[item.id]
            rule = self.pin_of(state, facts, guess)
            if rule and rule.get("folder") in view.folders:
                shown = {"host": f"호스트 {rule['value']}", "class": f"종류 {srcclass.CLASSES.get(rule['value'], '')}",
                         "path": "경로"}.get(rule["by"], "")
                out[item.id] = {"to": rule["folder"], "confidence": 0.99, "by": "rules",
                                "reason": f"직접 정한 규칙 · {shown}"}
                continue
            if not guess.cls:
                continue
            to = srcclass.place(guess.cls, folders, members) or "new:" + guess.name
            out[item.id] = {"to": to, "confidence": guess.confidence, "reason": guess.reason, "by": "rules"}
        return out

    def prompt_tail(self) -> str:
        from . import srcclass

        names = ", ".join(srcclass.CLASSES.values())
        return ("[분류 안내] 이 목록은 자료(폴더, Git 저장소, 웹사이트, 메일, 올린 파일)의 분류입니다. 항목의 '종류', "
                "'호스트', '파일' 과 '추정' 을 먼저 보고 고르세요. 웹사이트가 아닌 자료를 웹사이트 분류에, 저장소가 "
                f"아닌 자료를 저장소 분류에 넣지 마세요. 새 분류가 필요하면 되도록 다음 이름 중 하나를 씁니다: {names}. "
                "맞는 곳이 없으면 INBOX 로 둡니다.\n")

    def refuse(self, item, folder, view, state):
        from . import srcclass

        if not item.facet:
            return None
        name = folder[4:] if folder.startswith("new:") else view.folders[folder].name if folder in view.folders else ""
        meant = srcclass.classes_of_name(name)
        if len(meant) == 1 and item.facet not in meant and "other" not in meant:
            return f"‘{name}’ 은(는) {srcclass.CLASSES[next(iter(meant))]} 분류인데 이 자료는 {srcclass.CLASSES[item.facet]}"
        return None

    def pin_rule(self, state: dict, item_id: str, by: str, folder: str | None) -> dict:
        """'이 자료는 항상 이 분류로': a rule by the source's host, kind or folder, kept in the tree's state."""
        from . import srcclass

        view = View.read(self)
        item = view.items.get(item_id)
        if item is None:
            raise OrganiseError(404, "없는 자료입니다.", "not_found")
        target = folder if folder is not None else (item.parent if not view.unfiled(item) else None)
        if target not in view.folders:
            raise OrganiseError(409, "먼저 분류에 넣은 뒤 규칙을 만드세요.", "unfiled")
        facts, guess = self.guesses([item])[item.id]
        value = {"host": facts.remote or facts.host, "class": guess.cls,
                 "path": str(Path(str(self.entries.get(item.id, {}).get("path") or "")).parent)
                 if self.entries.get(item.id, {}).get("path") else ""}.get(by)
        if by not in ("host", "class", "path") or not value or value == ".":
            raise OrganiseError(400, "이 자료에는 그런 규칙을 만들 수 없습니다.", "bad_request")
        pins = [p for p in state.get("pins") or [] if not (p.get("by") == by and p.get("value") == value)]
        rule = {"by": by, "value": value, "folder": target, "label": srcclass.CLASSES.get(value, value)}
        state["pins"] = [*pins, rule][-50:]
        return rule

    def list_folders(self) -> list[Folder]:
        cats = self.cats.load(self.project)
        return [] if cats.error else [Folder(c["id"], c["name"], c["parent"]) for c in cats.categories]

    def move(self, item_id, folder_id, etag=None) -> str:
        self.cats.assign(self.project, item_id, folder_id)
        return item_id

    def create_folder(self, name, parent) -> str:
        return self.cats.create(self.project, name, parent)[0]["id"]

    def rename_folder(self, folder_id, name) -> str:
        self.cats.rename(self.project, folder_id, name)
        return folder_id

    def move_folder(self, folder_id, parent) -> str:
        self.cats.move(self.project, folder_id, parent)
        return folder_id

    def delete_folder(self, folder_id) -> None:
        cats = self.cats.load(self.project)
        if any(c["parent"] == folder_id for c in cats.categories) or folder_id in cats.sources.values():
            raise OrganiseError(409, "비어 있지 않은 분류는 지우지 않습니다.", "not_empty")
        self.cats.delete(self.project, folder_id)

    def restore_folder(self, folder_id, name, parent) -> str:
        cats = self.cats.load(self.project)
        if cats.error:
            raise OrganiseError(409, cats.error, "damaged")
        if cats.find(folder_id):
            return folder_id
        if parent is not None and not cats.find(parent):
            parent = None
        cats.categories.append({"id": folder_id, "name": self.cats._name(name), "parent": parent})
        self.cats.save(self.project, cats)
        return folder_id


class DashboardAdapter(TreeAdapter):
    """The dashboard tree, once the dashboard branch has folders. `backend` is any object with:
    `boards() -> [{"id", "title", "folder", "text"?, "readonly"?}]`, `folders() -> [{"id", "name", "parent"}]`,
    `move_board(id, folder)`, `create_folder(name, parent) -> id`, `rename_folder(id, name)`,
    `move_folder(id, parent)`, `delete_folder(id)` and optionally `restore_folder(id, name, parent) -> id`.
    Without one the tree is not available and lists nothing."""
    tree = "dashboards"

    def __init__(self, backend=None):
        self.backend = backend
        self.available = backend is not None

    def _need(self):
        if self.backend is None:
            raise OrganiseError(409, "대시보드 폴더가 아직 없습니다.", "unavailable")
        return self.backend

    def list_items(self) -> list[Item]:
        if self.backend is None:
            return []
        return [Item(id=str(b["id"]), title=str(b.get("title") or ""), parent=b.get("folder"),
                     text=str(b.get("text") or ""), readonly=bool(b.get("readonly")))
                for b in self.backend.boards()]

    def list_folders(self) -> list[Folder]:
        if self.backend is None:
            return []
        return [Folder(str(f["id"]), str(f["name"]), f.get("parent")) for f in self.backend.folders()]

    def move(self, item_id, folder_id, etag=None) -> str:
        self._need().move_board(item_id, folder_id)
        return item_id

    def create_folder(self, name, parent) -> str:
        return str(self._need().create_folder(name, parent))

    def rename_folder(self, folder_id, name) -> str:
        self._need().rename_folder(folder_id, name)
        return folder_id

    def move_folder(self, folder_id, parent) -> str:
        self._need().move_folder(folder_id, parent)
        return folder_id

    def delete_folder(self, folder_id) -> None:
        backend = self._need()
        if any(f.get("parent") == folder_id for f in backend.folders()) or any(
                b.get("folder") == folder_id for b in backend.boards()):
            raise OrganiseError(409, "비어 있지 않은 폴더는 지우지 않습니다.", "not_empty")
        backend.delete_folder(folder_id)

    def restore_folder(self, folder_id, name, parent) -> str:
        backend = self._need()
        if parent is not None and not any(str(f["id"]) == str(parent) for f in backend.folders()):
            parent = None  # the parent is gone too
        if hasattr(backend, "restore_folder"):
            return str(backend.restore_folder(folder_id, name, parent))
        return self.create_folder(name, parent)


def dashboard_backend(project):
    """The dashboard tree's backend when the dashboard branch provides one (`boards.autoorg_backend(project)`),
    else None."""
    try:
        from . import boards
    except ImportError:
        return None
    make = getattr(boards, "autoorg_backend", None)
    return make(project) if callable(make) else None
