"""Categories of a project's sources, kept in `<project>/categories.yml`.

Not in project.yaml: editing that marks the warehouse stale, and a category changes nothing
in it. No file means every source is unfiled; it is written only when something is filed or
a category is made. Every change takes the `sha` the caller last saw (None: no check) and a
file that does not validate is left alone until `reset`.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import tempfile
import unicodedata
from dataclasses import dataclass, field

import yaml

from . import osdep
from .config import Project

MAX_CATEGORIES, MAX_DEPTH, MAX_NAME = 100, 3, 30
ID = re.compile(r"k[0-9a-f]{8}")
HEADER = "# askdb 가 관리하는 분류 파일입니다.\n"
KEEP = object()  # "leave as it is", since None is a meaningful parent


class CategoryError(RuntimeError):
    def __init__(self, status: int, message: str, code: str):
        super().__init__(message)
        self.status, self.code = status, code


@dataclass
class Cats:
    sha: str = ""  # of the bytes read; "" when there is no file
    error: str | None = None  # why the file is not used (and not overwritten)
    categories: list[dict] = field(default_factory=list)  # {"id", "name", "parent"}
    sources: dict[str, str] = field(default_factory=dict)  # source name -> category id

    def find(self, cid) -> dict | None:
        return next((c for c in self.categories if c["id"] == cid), None)

    def chain(self, cid: str) -> list[dict]:
        """The category and those above it, top first; [] when there is none."""
        chain, node = [], self.find(cid)
        while node is not None and len(chain) <= len(self.categories):  # a cycle ends here
            chain.append(node)
            node = self.find(node["parent"])
        return chain[::-1]

    def path(self, cid: str) -> str:
        return " / ".join(c["name"] for c in self.chain(cid))

    def below(self, cid: str) -> set[str]:
        """`cid` and everything under it."""
        return {c["id"] for c in self.categories if any(up["id"] == cid for up in self.chain(c["id"]))}


# --- reading and writing ------------------------------------------------------------------------

def _name(value) -> str:
    name = unicodedata.normalize("NFC", value).strip() if isinstance(value, str) else ""
    if (not 1 <= len(name) <= MAX_NAME or "/" in name
            or any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in name)):
        raise CategoryError(400, f"분류 이름은 1~{MAX_NAME}자이며 '/' 와 제어 문자를 쓸 수 없습니다.", "bad_name")
    return name


def _check(cats: Cats) -> None:
    """The rules every file and every change must satisfy."""
    if len(cats.categories) > MAX_CATEGORIES:
        raise CategoryError(409, f"분류는 {MAX_CATEGORIES}개까지 만들 수 있습니다.", "too_many")
    ids = [c["id"] for c in cats.categories]
    if len(set(ids)) != len(ids):
        raise CategoryError(409, "분류 id 가 겹칩니다.", "invalid")
    siblings = set()
    for node in cats.categories:
        if node["parent"] is not None and node["parent"] not in ids:
            raise CategoryError(404, "상위 분류를 찾을 수 없습니다.", "not_found")
        seen, up = set(), node
        while up is not None:
            if up["id"] in seen:
                raise CategoryError(409, "분류를 자기 아래로 옮길 수 없습니다.", "cycle")
            seen.add(up["id"])
            up = cats.find(up["parent"])
        if len(seen) > MAX_DEPTH:
            raise CategoryError(409, f"분류는 {MAX_DEPTH}단계까지 만들 수 있습니다.", "too_deep")
        key = (node["parent"], node["name"].casefold())
        if key in siblings:
            raise CategoryError(409, f"같은 위치에 이미 있는 이름입니다: {node['name']}", "exists")
        siblings.add(key)
    if any(cid not in ids for cid in cats.sources.values()):
        raise CategoryError(404, "분류를 찾을 수 없습니다.", "not_found")


def _parse(text: str) -> Cats:
    data = yaml.safe_load(text)
    data = {} if data is None else data
    if not isinstance(data, dict) or set(data) - {"version", "categories", "sources"} or data.get("version", 1) != 1:
        raise ValueError("형식이 다릅니다")
    listed, sources = data.get("categories"), data.get("sources")
    listed, sources = [] if listed is None else listed, {} if sources is None else sources
    if not isinstance(listed, list) or not isinstance(sources, dict):
        raise ValueError("categories 는 목록, sources 는 매핑이어야 합니다")
    nodes = []
    for item in listed:
        if not (isinstance(item, dict) and set(item) <= {"id", "name", "parent"}
                and isinstance(item.get("id"), str) and ID.fullmatch(item["id"])
                and (item.get("parent") is None or isinstance(item["parent"], str))):
            raise ValueError("분류 항목이 잘못되었습니다")
        nodes.append({"id": item["id"], "name": _name(item.get("name")), "parent": item.get("parent")})
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in sources.items()):
        raise ValueError("sources 항목이 잘못되었습니다")
    cats = Cats(categories=nodes, sources=dict(sources))
    _check(cats)
    return cats


def load(project: Project) -> Cats:
    try:
        raw = project.categories.read_bytes()
    except FileNotFoundError:
        return Cats()
    except OSError as exc:
        return Cats(error=f"categories.yml 을 읽을 수 없습니다: {exc.strerror}")
    sha = hashlib.sha256(raw).hexdigest()
    try:
        cats = _parse(raw.decode("utf-8-sig"))
    except (ValueError, yaml.YAMLError, RecursionError, CategoryError) as exc:
        return Cats(sha=sha, error=f"categories.yml 형식 오류: {str(exc)[:300]}")
    cats.sha = sha
    return cats


def save(project: Project, cats: Cats, force: bool = False) -> str:
    """Write the whole file, if it is still the one `cats` was read from. `force` replaces a
    file that does not validate. Returns the new sha, which `cats` then holds too."""
    current = load(project)
    if current.sha != cats.sha:
        raise CategoryError(409, "파일이 바뀌었습니다. 새로 고친 뒤 다시 시도하세요.", "stale")
    if current.error and not force:
        raise CategoryError(409, current.error, "damaged")
    _check(cats)
    data = {"version": 1, "categories": cats.categories, "sources": cats.sources}
    raw = (HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)).encode("utf-8")
    path = project.categories
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o644
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
        os.chmod(temp, mode)
        osdep.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    cats.sha, cats.error = hashlib.sha256(raw).hexdigest(), None
    return cats.sha


def _open(project: Project, sha: str | None) -> Cats:
    """The file as a change may start from it."""
    cats = load(project)
    if sha is not None and sha != cats.sha:
        raise CategoryError(409, "파일이 바뀌었습니다. 새로 고친 뒤 다시 시도하세요.", "stale")
    if cats.error:
        raise CategoryError(409, cats.error, "damaged")
    return cats


# --- changes ------------------------------------------------------------------------------------

def _found(cats: Cats, cid) -> dict:
    node = cats.find(cid)
    if node is None:
        raise CategoryError(404, "분류를 찾을 수 없습니다.", "not_found")
    return node


def reset(project: Project, sha: str | None = None) -> str:
    """"새로 만들기": replace a file that does not validate by an empty one."""
    cats = load(project)
    if sha is not None and sha != cats.sha:
        raise CategoryError(409, "파일이 바뀌었습니다. 새로 고친 뒤 다시 시도하세요.", "stale")
    if not cats.error:
        raise CategoryError(409, "분류 파일에 문제가 없어 새로 만들지 않습니다.", "not_damaged")
    return save(project, Cats(sha=cats.sha), force=True)


def create(project: Project, name: str, parent: str | None = None, sha: str | None = None) -> tuple[dict, Cats]:
    cats = _open(project, sha)
    cid = "k" + secrets.token_hex(4)
    while cats.find(cid):
        cid = "k" + secrets.token_hex(4)
    node = {"id": cid, "name": _name(name), "parent": parent}
    cats.categories.append(node)
    save(project, cats)
    return node, cats


def update(project: Project, cid: str, name=KEEP, parent=KEEP, sha: str | None = None) -> tuple[dict, Cats]:
    """Rename and/or move, as one write."""
    cats = _open(project, sha)
    node = _found(cats, cid)
    before = dict(node)
    if name is not KEEP:
        node["name"] = _name(name)
    if parent is not KEEP:
        node["parent"] = parent
    if node != before:
        save(project, cats)
    return node, cats


def rename(project: Project, cid: str, name: str, sha: str | None = None) -> tuple[dict, Cats]:
    return update(project, cid, name=name, sha=sha)


def move(project: Project, cid: str, parent: str | None, sha: str | None = None) -> tuple[dict, Cats]:
    return update(project, cid, parent=parent, sha=sha)


def delete(project: Project, cid: str, sha: str | None = None) -> str:
    """Its categories and sources go to its parent (unfiled at the top). No material is removed."""
    cats = _open(project, sha)
    gone = _found(cats, cid)
    parent = gone["parent"]
    cats.categories.remove(gone)
    for node in cats.categories:
        if node["parent"] == cid:
            node["parent"] = parent
    for name, filed in list(cats.sources.items()):
        if filed == cid:
            if parent is None:
                del cats.sources[name]
            else:
                cats.sources[name] = parent
    return save(project, cats)  # refused when a moved child meets a sibling of the same name


def assign(project: Project, source: str, cid: str | None, sha: str | None = None) -> str:
    """Put `source` under the category `cid`; None is unfiled. Returns the file's sha."""
    cats = _open(project, sha) if cid is not None or sha is not None else load(project)
    if cid is not None:
        _found(cats, cid)
    if cats.error or cats.sources.get(source) == cid:  # unfiling writes nothing without need
        return cats.sha
    if cid is None:
        del cats.sources[source]
    else:
        cats.sources[source] = cid
    return save(project, cats)


def forget(project: Project, source: str) -> None:
    """Drop what is recorded about a removed source. A damaged file is left as it is."""
    assign(project, source, None)


# --- questions about it -------------------------------------------------------------------------

def names(project: Project) -> list[str]:
    """The sources project.yaml has, in its order."""
    return [str(s["name"]) for s in project.load().get("sources") or []]


def sources_in(project: Project, ids: list[str], cats: Cats | None = None) -> list[str]:
    """The sources filed under any of `ids` or below. Unknown ids and sources are dropped."""
    cats = cats or load(project)
    wanted = set().union(*(cats.below(cid) for cid in ids))
    return [name for name in names(project) if cats.sources.get(name) in wanted]


def path(project: Project, cid: str) -> str:
    """"제품 / 백엔드", or "" for an unknown id."""
    return load(project).path(cid)
