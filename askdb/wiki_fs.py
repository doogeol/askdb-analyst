"""The wiki's folders and notes: names, locating, create / rename / move / duplicate, the trash and
the pins (design wiki editor §2, §6.5).

Every request path reaches the disk through `locate`: its segments are compared with the entries of
a `os.scandir` listing, a request's string is never joined into a path, and links or junctions are
never followed. Names askdb builds come from `wiki.file_name`. Every write holds `wiki.lock`.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

from . import osdep, wiki, wiki_assets, wiki_history, wiki_limits, wiki_links
from . import statlog
from .config import Project

MAX_FOLDERS, MAX_REL, MAX_ABS, MAX_PINS, MAX_TITLE, MAX_SCAN = 200, 120, 240, 20, 120, 100_000
DEFAULT_FOLDER = "노트"
TRASH = ".trash"
TRASH_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
HIDDEN = {"assets", "index"}  # top-level names that are never a folder to the screen
TEXT = {
    "bad_name": "이름에 쓸 수 없는 글자가 있거나 비어 있습니다.",
    "reserved": "이 이름은 askdb가 씁니다. 다른 이름을 쓰세요.",
    "too_deep": "폴더는 세 단계까지 만들 수 있습니다.",
    "too_long": "경로가 너무 깁니다. 이름을 줄이세요.",
    "folder": "이 폴더는 askdb가 관리합니다.",
    "index": "목차는 askdb가 만듭니다.",
    "built_move": "AI가 만든 문서는 제자리에 둡니다. 복사본을 만들어 옮기세요.",
    "page": "문서를 찾을 수 없습니다.",
    "dir": "폴더를 찾을 수 없습니다.",
    "exists": "같은 이름의 문서(폴더)가 이미 있습니다.",
    "full": "위키 문서 수 한도에 도달해 더 만들 수 없습니다.",
    "folders": "폴더가 200개여서 더 만들 수 없습니다.",
    "locked": "다른 프로그램이 파일을 쓰고 있어 바꾸지 못했습니다. 잠시 뒤 다시 하세요.",
    "target": "폴더를 자기 안으로 옮길 수 없습니다.",
    "stale": "그 사이 문서가 바뀌었습니다. 다시 불러오세요.",
    "mdx_reserved": "MDX 노트는 이 폴더에 둘 수 없습니다.",
    "same": "이미 그 형식입니다.",
}


def error(status: int, code: str, text: str) -> wiki.WikiError:
    exc = wiki.WikiError(text)
    exc.status, exc.code = status, code
    return exc


def missing(want: str) -> wiki.WikiError:
    return error(404, "not_found", TEXT["page" if want == "page" else "dir"])


@contextlib.contextmanager
def writing():
    """What the operating system says about a file somebody else holds, in the user's words."""
    try:
        yield
    except PermissionError:
        raise error(409, "locked", TEXT["locked"]) from None
    except FileNotFoundError:
        raise error(404, "not_found", TEXT["page"]) from None


# --- names ------------------------------------------------------------------------------------

def check_name(segment, top: bool) -> str:
    """A name a person may give (design §2.2); `top`: it would stand directly in `wiki/`."""
    name = wiki.nfc(segment) if isinstance(segment, str) else ""
    if name in ("", ".", "..") or re.search(r"[\x00-\x1f\x7f\\/]", name):
        raise error(400, "bad_name", TEXT["bad_name"])
    if (name.startswith(".") or name.split(".")[0].upper() in wiki.DEVICES
            or top and name.casefold() in wiki.TOP_RESERVED):
        raise error(400, "reserved", TEXT["reserved"])
    if name != wiki.file_name(name):
        raise error(400, "bad_name", TEXT["bad_name"])
    return name


def title_of(text) -> str:
    title = wiki.nfc(" ".join(wiki.CONTROL.sub("", text).split())) if isinstance(text, str) else ""
    if not 1 <= len(title) <= MAX_TITLE:
        raise error(400, "bad_name", TEXT["bad_name"])
    return title


def folder_name(text) -> str:
    """A folder name as typed: askdb builds the real one (`wiki.file_name`)."""
    if not isinstance(text, str) or not wiki.CONTROL.sub("", text).strip():
        raise error(400, "bad_name", TEXT["bad_name"])
    return wiki.file_name(text)


def units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def fits(project: Project, rel: str) -> None:
    if units(rel) > MAX_REL or len(str(project.wiki)) + 1 + len(rel) > MAX_ABS:
        raise error(400, "too_long", TEXT["too_long"])


# --- locating ---------------------------------------------------------------------------------

def plain(segment: str) -> bool:
    return bool(segment) and not segment.startswith(".") and not re.search(r"[\x00-\x1f\x7f\\/]", segment)


def entry(folder: Path, name: str) -> Path | None:
    """The entry of `folder` whose NFC name is `name`, taken from the listing."""
    with os.scandir(folder) as found:
        for item in sorted(found, key=lambda item: item.name):
            if wiki.nfc(item.name) == name:
                return Path(item.path)
    return None


def names_in(folder: Path) -> set[str]:
    """The names (NFC, case folded) a new entry of `folder` may not take. A page also holds the name
    it would have with the other extension: `x.md` and `x.mdx` are one name (design D2)."""
    with os.scandir(folder) as found:
        taken = set()
        for item in found:
            name = wiki.nfc(item.name).casefold()
            taken.add(name)
            ext = wiki.page_ext(name)
            if ext:
                taken.update(name[:-len(ext)] + other for other in wiki.PAGE_EXTS)
        return taken


def locate(project: Project, rel, want: str):
    """`rel` ("a/b/c.md") to a path on disk. want "page" / "folder": that file or folder (a folder
    "" is `wiki/`); "parent": (the folder that holds `rel`, the validated last name) for something
    that does not exist yet. Anything else is a 404 that does not say why."""
    wrong = missing(want)
    if not isinstance(rel, str) or len(rel) > 400 or not wiki.real_folder(project.wiki, project.root):
        raise wrong
    rel = wiki.nfc(rel)
    if want == "folder" and rel == "":
        return project.wiki
    segments = rel.split("/")
    last = None
    if want == "parent":
        segments, last = segments[:-1], segments[-1]
    if not all(plain(segment) for segment in segments):
        raise wrong
    folders = len(segments) - (want == "page")
    if want == "page" and (not segments or len(segments) == 1 and segments[0] != "index.md"):
        raise wrong  # `wiki/` holds no page but index.md
    if folders > wiki.MAX_DEPTH or segments[0:1] and segments[0].casefold() in HIDDEN:
        raise wrong
    if folders > 1 and segments[0] in wiki.KINDS:  # the four folders are flat
        raise wrong
    path = project.wiki
    with writing():
        for number, segment in enumerate(segments):
            found = entry(path, segment)
            if found is None:
                raise wrong
            if want == "page" and number == len(segments) - 1:
                valid = wiki.real_file(found) and wiki.page_ext(segment) is not None
            else:
                valid = wiki.real_folder(found, path)
            if not valid:
                raise wrong
            path = found
    if want == "parent":
        check_name(wiki.stem(last), top=not segments)
        return path, wiki.nfc(last)
    return path


# --- the tree ---------------------------------------------------------------------------------

def people(root: Path):
    """(rel, path) of every person's folder, depth first, names sorted, at most MAX_DEPTH deep."""
    def inside(folder: Path, prefix: str, level: int):
        try:
            names = sorted((p for p in folder.iterdir() if not p.name.startswith(".")), key=lambda p: wiki.nfc(p.name))
        except OSError:
            return
        for sub in names:
            if wiki.real_folder(sub, folder):
                yield f"{prefix}{wiki.nfc(sub.name)}", sub
                if level < wiki.MAX_DEPTH:
                    yield from inside(sub, f"{prefix}{wiki.nfc(sub.name)}/", level + 1)

    try:
        tops = sorted((p for p in root.iterdir() if not p.name.startswith(".")), key=lambda p: wiki.nfc(p.name))
    except OSError:
        return
    for top in tops:
        name = wiki.nfc(top.name).casefold()
        if name not in wiki.TOP_RESERVED and name.split(".")[0].upper() not in wiki.DEVICES \
                and wiki.real_folder(top, root):
            yield wiki.nfc(top.name), top
            yield from inside(top, wiki.nfc(top.name) + "/", 2)


def tree(project: Project) -> list[dict]:
    """The four kind folders (always), then every person's folder, empty ones too (at most 200)."""
    out = [{"path": folder, "system": True} for folder in wiki.FOLDERS.values()]
    if wiki.real_folder(project.wiki, project.root):
        for number, (rel, _) in enumerate(people(project.wiki)):
            if number >= MAX_FOLDERS:
                break
            out.append({"path": rel, "system": False})
    return out


def system(rel: str) -> bool:
    return wiki.nfc(rel) in wiki.KINDS


# --- pins and the files that follow a move ----------------------------------------------------

def pins_path(project: Project) -> Path:
    return project.local / "wiki-pins.json"


def pins(project: Project) -> list[str]:
    given = wiki.read_json(pins_path(project)).get("paths")
    return [p for p in given if isinstance(p, str)][:MAX_PINS] if isinstance(given, list) else []


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{secrets.token_hex(8)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(text.encode("utf-8", "replace"))
        osdep.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_pins(project: Project, paths: list[str]) -> None:
    write_private(pins_path(project), json.dumps({"version": 1, "paths": paths}, ensure_ascii=False))


def pin(project: Project, path: str, pinned: bool) -> list[str]:
    with wiki.lock(project):
        rel = wiki.nfc(path) if isinstance(path, str) else ""
        paths = pins(project)
        if pinned and rel not in paths:
            locate(project, rel, "page")  # only a page that exists
            if len(paths) >= MAX_PINS:
                raise error(409, "full", "고정은 20개까지 할 수 있습니다.")
            paths.append(rel)
        elif not pinned:
            paths = [p for p in paths if p != rel]
        save_pins(project, paths)
        return paths


def follow(project: Project, old: str, new: str | None, folder: bool) -> None:
    """After a move (`new`) or a delete (None): the keys of `pending.json` and the pins follow."""
    def mapped(rel: str) -> str | None:
        if rel == old or folder and rel.startswith(old + "/"):
            return None if new is None else new + rel[len(old):]
        return rel

    pending = wiki.load_pending(project)
    kept = {target: item for rel, item in pending.items() if (target := mapped(rel)) is not None}
    if kept != pending:
        wiki.write_json(wiki.pending_path(project), kept)
    paths = pins(project)
    moved = [target for rel in paths if (target := mapped(rel)) is not None]
    from . import note_chat, share, wiki_due, wiki_notes   # they build on this module
    share.follow(project, mapped)  # first: a deleted note stops being served
    wiki_due.follow(project, mapped)
    wiki_notes.follow(project, mapped)
    with contextlib.suppress(Exception):   # a chat problem never costs the wiki operation
        note_chat.follow(project, mapped)
    if new is not None:
        wiki_history.follow(project, old, new, folder)
        wiki_assets.page_moved(project, old, new, folder)
    if moved != paths:
        save_pins(project, moved)
    sessions_follow(project, mapped)
    if new is None:
        statlog.emit(project, "wiki.del", name=old)
    else:
        kind = "wiki.rename" if old.rpartition("/")[0] == new.rpartition("/")[0] else "wiki.move"
        statlog.emit(project, kind, name=new, previous=old)


def sessions_follow(project: Project, mapped) -> None:
    """대화 세션 유지: a note's kept session goes with its new path, and is deleted with the note."""
    from . import keepsession

    with contextlib.suppress(OSError, ValueError):  # never costs the move or the deletion
        for entry in list(keepsession.load(project).values()):
            rel = entry.get("unit_id")
            if entry.get("kind") != "wiki" or not isinstance(rel, str):
                continue
            target = mapped(rel)
            if target is None:
                keepsession.drop_unit(project, "wiki", rel)
            elif target != rel:
                root = str(project.root)
                keepsession.rekey(project, keepsession.Unit(root, "wiki", rel), keepsession.Unit(root, "wiki", target))


# --- creating ---------------------------------------------------------------------------------

def parent_for(project: Project, folder, note: bool) -> tuple[Path, str]:
    """The folder a new note (or folder) goes into, and its rel. "" is `노트/` for a note (made if
    missing) and `wiki/` for a folder."""
    rel = wiki.nfc(folder) if isinstance(folder, str) else ""
    root = wiki.folder_for(project, "index")  # makes `wiki/` and its .gitignore
    if rel == "" and not note:
        return root, ""
    if rel == "":
        rel = DEFAULT_FOLDER
        found = entry(root, rel)
        if found is None:
            if len(tree(project)) - len(wiki.FOLDERS) >= MAX_FOLDERS:
                raise error(409, "full", TEXT["folders"])
            found = root / DEFAULT_FOLDER
            found.mkdir()
        elif not wiki.real_folder(found, root):
            raise error(409, "exists", TEXT["exists"])
        return found, rel
    if system(rel):
        if not note:
            raise error(400, "system", TEXT["folder"])
        return wiki.folder_for(project, wiki.KINDS[rel]), rel
    return locate(project, rel, "folder"), rel


def named_folder(project: Project, name: str) -> tuple[Path, str]:
    """The top folder `name` for notes askdb files under one name (`정정`), made if missing."""
    root = wiki.folder_for(project, "index")
    found = entry(root, name)
    if found is None:
        if len(tree(project)) - len(wiki.FOLDERS) >= MAX_FOLDERS:
            raise error(409, "full", TEXT["folders"])
        found = root / name
        with writing():
            found.mkdir()
    elif not wiki.real_folder(found, root):
        raise error(409, "exists", TEXT["exists"])
    return found, name


def count(project: Project) -> int:
    return len(wiki._listing(project.wiki))


def create(project: Project, parent: Path, rel: str, base: str, data: bytes, ext: str = ".md", *, actor="me") -> str:
    """A new page with the first free name `base`, `base-2`, ...; exclusive create."""
    taken, number = names_in(parent), 1
    while True:
        name = f"{base if number == 1 else f'{base}-{number}'}{ext}"
        number += 1
        if name.casefold() in taken:
            continue
        fits(project, f"{rel}/{name}" if rel else name)
        try:
            with writing(), open(parent / name, "xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())   # on the disk before it is said to be made
        except FileExistsError:
            taken.add(name.casefold())
            continue
        made = f"{rel}/{name}" if rel else name
        statlog.emit(project, "wiki.new", name=made, a=actor)
        return made


def new_note(project: Project, folder, title, html: str | None = None, template: str | None = None,
             owner: str = "", type: str = "md") -> str:
    """`html`: the name of a stored document the new note shows (design wiki html §4.1).
    `template`: the id of the template the note starts from (design wiki more §2)."""
    from . import wiki_templates   # it builds on this module
    now = dt.datetime.now()
    if template is not None and isinstance(title, str):
        title = wiki_templates.fill(title, owner=owner, now=now)
    title = title_of(title)
    with wiki.lock(project):
        if html is not None:
            wiki_assets.opened_doc(project, html)   # it must be there
        if wiki.MAX_PAGES is not None and count(project) >= wiki.MAX_PAGES:
            raise error(409, "full", TEXT["full"])
        parent, rel = parent_for(project, folder, note=True)
        if type not in ("md", "mdx"):
            raise wiki.WikiError("type 은 md, mdx 중 하나입니다.")
        if type == "mdx" and rel.split("/")[0] in wiki.KINDS:
            raise error(400, "reserved", TEXT["mdx_reserved"])
        meta = {"title": title, "status": "draft", "updated": dt.date.today().isoformat()}
        if rel.split("/")[0] in wiki.KINDS:
            meta["kind"] = wiki.KINDS[rel.split("/")[0]]
        body = ""
        if template is not None:
            given = wiki_templates.read(project, template)
            if given["review_days"]:
                meta["review_days"] = given["review_days"]
            body = wiki_templates.fill(given["body"], title, owner, now).strip("\n")
            body = "\n" + wiki_templates.placed(body, len(rel.split("/"))) + "\n" if body else ""
        text = f"{wiki.dump_front(meta)}# {title}\n{body}"
        if html is not None:
            alt = " ".join(re.sub(r"[\[\]|\\\r\n]+", " ", title).split())
            text += f"\n![{alt}]({'../' * len(rel.split('/'))}assets/{html})\n"
        return create(project, parent, rel, wiki.file_name(title), text.encode("utf-8"), f".{type}")


def new_folder(project: Project, parent, name) -> str:
    base = folder_name(name)
    with wiki.lock(project):
        folder, rel = parent_for(project, parent, note=False)
        if rel and rel.count("/") + 1 >= wiki.MAX_DEPTH:
            raise error(400, "too_deep", TEXT["too_deep"])
        if not rel:
            check_name(base, top=True)
        if len(tree(project)) - len(wiki.FOLDERS) >= MAX_FOLDERS:
            raise error(409, "full", TEXT["folders"])
        taken, number = names_in(folder), 1
        while True:
            name = base if number == 1 else f"{base}-{number}"
            number += 1
            if name.casefold() in taken:
                continue
            made = f"{rel}/{name}" if rel else name
            fits(project, made)
            try:
                with writing():
                    (folder / name).mkdir()
            except FileExistsError:
                taken.add(name.casefold())
                continue
            return made


def duplicate(project: Project, path: str) -> str:
    with wiki.lock(project):
        file = locate(project, path, "page")
        page = wiki.read_page(wiki.nfc(path), file)
        if page.kind == "index":
            raise error(400, "system", TEXT["index"])
        if page.big:
            raise wiki.WikiError("문서가 너무 커서 여기서는 바꿀 수 없습니다. 편집기에서 고치세요.")
        if wiki.MAX_PAGES is not None and count(project) >= wiki.MAX_PAGES:
            raise error(409, "full", TEXT["full"])
        suffix = " (사본)"
        title = f"{page.title[:MAX_TITLE - len(suffix)]}{suffix}"
        meta = {key: value for key, value in page.meta.items()
                if key not in ("built_from", "auto_sha", "sources", "aliases", "ai_created", "send_id")}
        meta.update(title=title, status="draft", updated=dt.date.today().isoformat())
        rel = wiki.nfc(path).rpartition("/")[0]
        written = wiki.rewrite(page, meta)
        if not page.meta.get("built_from"):
            written = retitle(written, page.title, title)
        data = written.encode("utf-8", "replace")
        return create(project, file.parent, rel, wiki.file_name(title), data, wiki.page_ext(file.name) or ".md")


# --- rename and move --------------------------------------------------------------------------

def checked(page: wiki.Page, sha) -> None:
    if sha is not None and sha != wiki.sha(page.raw):
        raise wiki.Conflict(TEXT["stale"])


def put(old: Path, new: Path) -> None:
    """Move `old` to `new`; a change of case or of Unicode form only goes through a temporary name."""
    with writing():
        if old.name != new.name and wiki.nfc(old.name).casefold() == wiki.nfc(new.name).casefold():
            temporary = old.with_name(f".{secrets.token_hex(8)}.move")
            osdep.replace(old, temporary)
            try:
                osdep.replace(temporary, new)
            except OSError:
                osdep.replace(temporary, old)
                raise
        elif old.name != new.name or old.parent != new.parent:
            osdep.replace(old, new)


def names_in_one(name: str) -> set[str]:
    """`names_in` for one entry."""
    name = wiki.nfc(name).casefold()
    ext = wiki.page_ext(name)
    return {name, *(name[:-len(ext)] + other for other in wiki.PAGE_EXTS)} if ext else {name}


def free(folder: Path, name: str, own: Path | None = None) -> None:
    """409 if `folder` has an entry with this name (case and form folded), `own` aside."""
    taken = set()
    for p in folder.iterdir():
        if own is None or p.name != own.name:
            taken.update(names_in_one(p.name))
    if name.casefold() in taken:
        raise error(409, "exists", TEXT["exists"])


def survey(folder: Path) -> tuple[int, int, int, int]:
    """(pages, bytes, folder levels, longest path below) of a folder; links are not followed."""
    pages = size = longest = seen = 0
    levels = 1
    for here, dirs, names in os.walk(folder):
        depth = len(Path(here).relative_to(folder).parts)
        levels = max(levels, depth + 1)
        for name in names:
            longest = max(longest, units(str(Path(here, name).relative_to(folder))))
            with contextlib.suppress(OSError):
                size += os.lstat(Path(here, name)).st_size
            pages += wiki.page_ext(name) is not None
        seen += len(names) + len(dirs)
        if seen > MAX_SCAN:
            break
    return pages, size, levels, longest


def parts(path: str) -> tuple[str, str]:
    rel = wiki.nfc(path)
    return rel.rpartition("/")[0], rel.rpartition("/")[2]


def rename(project: Project, path: str, type: str, new, sha=None, links: bool = True, dry: bool = False) -> dict:
    """A page's new title (the file follows, unless askdb built the page) or a folder's new name."""
    done = {"path": wiki.nfc(path) if isinstance(path, str) else "", "changed": [], "failed": []}
    with wiki.lock(project):
        if type == "folder":
            new_rel, result = rename_folder(project, path, new, links, dry)
            return {**done, "path": new_rel, **result}
        if type != "page":
            raise wiki.WikiError("type 은 page, folder 중 하나입니다.")
        file = locate(project, path, "page")
        rel = wiki.nfc(path)
        page = wiki.read_page(rel, file)
        if page.kind == "index":
            raise error(400, "system", TEXT["index"])
        checked(page, sha)
        if page.big:
            raise wiki.WikiError("문서가 너무 커서 여기서는 바꿀 수 없습니다. 편집기에서 고치세요.")
        title = title_of(new)
        meta = dict(page.meta) or {"title": page.title}
        meta["title"] = title
        built = bool(page.meta.get("built_from"))
        folder, _ = parts(rel)
        name = file.name if built else f"{wiki.file_name(title)}{wiki.page_ext(file.name) or '.md'}"
        target = file.with_name(name)
        if not built:
            fits(project, f"{folder}/{name}" if folder else name)
            if wiki.nfc(name).casefold() != wiki.nfc(file.name).casefold():
                free(file.parent, wiki.nfc(name).casefold(), file)
        if built:  # the build finds its page by title or alias: the old title stays as an alias
            old = page.title
            if title_key_differs(old, title) and old.casefold() not in {a.casefold() for a in page.aliases}:
                meta["aliases"] = [*page.aliases, old]
        new_rel = f"{folder}/{wiki.nfc(name)}" if folder else wiki.nfc(name)
        moved = {rel: new_rel} if new_rel != rel else {}
        renamed = {rel: (page.title, title)}
        if dry:
            return {**done, "path": new_rel, **relink(project, moved, renamed, links, True)}
        written = wiki.rewrite(page, meta)
        if not built:
            written = retitle(written, page.title, title)
        with writing():
            wiki.write_file(file, written)
        put(file, target)
        result = relink(project, moved, renamed, links, False)  # after the move, before pins and drafts
        drop_drafts(project, rel, moved_to=new_rel)
        if new_rel != rel:
            follow(project, rel, new_rel, folder=False)
        else:
            statlog.emit(project, "wiki.rename", name=rel)
        return {**done, "path": new_rel, **result}


def retitle(text: str, old: str, new: str) -> str:
    """The first non-blank body line, when it is exactly `# <old>`, becomes `# <new>` (line ending kept)."""
    _, head, body = wiki.split_front(text)
    offset = len(head)
    for line in body.splitlines(keepends=True)[:50]:
        stripped = line.rstrip("\r\n")
        if not stripped.strip():
            offset += len(line)
            continue
        if stripped.startswith("# ") and " ".join(wiki.nfc(stripped[2:]).split()) == " ".join(wiki.nfc(old).split()):
            return text[:offset] + "# " + new + line[len(stripped):] + text[offset + len(line):]
        break
    return text


def relink(project: Project, moved: dict, renamed: dict, links: bool, dry: bool) -> dict:
    """The link rewrite of a rename or move (design §5.3): {"changed": [...], "failed": [...]}."""
    if not links or not (moved or renamed):
        return {"changed": [], "failed": []}
    return wiki_links.apply_retarget(project, moved, renamed, dry=dry)


def below(project: Project, rel: str, new_rel: str) -> dict[str, str]:
    """{old rel: new rel} of every page below the folder `rel` that becomes `new_rel`."""
    return {found: new_rel + found[len(rel):] for found, _ in wiki._listing(project.wiki)
            if found.startswith(rel + "/")}


def title_key_differs(old: str, new: str) -> bool:
    return wiki.title_key(old) != wiki.title_key(new)


def rename_folder(project: Project, path, new, links: bool, dry: bool) -> tuple[str, dict]:
    file = locate(project, path, "folder")
    rel = wiki.nfc(path)
    if rel == "" or system(rel):
        raise error(400, "system", TEXT["folder"])
    folder, _ = parts(rel)
    name = folder_name(new)
    if not folder:
        check_name(name, top=True)
    _, _, _, longest = survey(file)
    fits(project, f"{folder}/{name}/" + "x" * longest if folder else f"{name}/" + "x" * longest)
    if name.casefold() != wiki.nfc(file.name).casefold():
        free(file.parent, name.casefold(), file)
    new_rel = f"{folder}/{name}" if folder else name
    moved = below(project, rel, new_rel) if new_rel != rel else {}
    if dry:
        return new_rel, relink(project, moved, {}, links, True)
    put(file, file.with_name(name))
    result = relink(project, moved, {}, links, False)
    if new_rel != rel:
        drop_drafts(project, rel, folder=True, moved_to=new_rel)
        follow(project, rel, new_rel, folder=True)
    return new_rel, result


def move(project: Project, path: str, type: str, to, sha=None, links: bool = True, dry: bool = False) -> dict:
    """A page or a person's folder into another folder (`to`; "" is `wiki/`, for folders only)."""
    done = {"path": wiki.nfc(path) if isinstance(path, str) else "", "changed": [], "failed": []}
    with wiki.lock(project):
        if type not in ("page", "folder"):
            raise wiki.WikiError("type 은 page, folder 중 하나입니다.")
        file = locate(project, path, type)
        rel = wiki.nfc(path)
        to = wiki.nfc(to) if isinstance(to, str) else None
        if to is None:
            raise missing("folder")
        here, name = parts(rel)
        if type == "page":
            new_rel, result = move_page(project, file, rel, to, sha, links, dry)
            return {**done, "path": new_rel, **result}
        if rel == "" or system(rel):
            raise error(400, "system", TEXT["folder"])
        if to == rel or to.startswith(rel + "/"):
            raise error(400, "bad_target", TEXT["target"])
        if system(to.split("/")[0]):
            raise error(400, "system", TEXT["folder"])
        target = locate(project, to, "folder")
        _, _, levels, longest = survey(file)
        if (to.count("/") + 1 if to else 0) + levels > wiki.MAX_DEPTH:
            raise error(400, "too_deep", TEXT["too_deep"])
        if not to:
            check_name(name, top=True)
        new_rel = f"{to}/{name}" if to else name
        fits(project, new_rel + "/" + "x" * longest)
        if to != here:
            free(target, wiki.nfc(file.name).casefold())
        if to == here:
            return {**done, "path": rel}
        moved = below(project, rel, new_rel)
        if dry:
            return {**done, "path": new_rel, **relink(project, moved, {}, links, True)}
        put(file, target / file.name)
        result = relink(project, moved, {}, links, False)
        drop_drafts(project, rel, folder=True, moved_to=new_rel)
        follow(project, rel, new_rel, folder=True)
        return {**done, "path": new_rel, **result}


def move_page(project: Project, file: Path, rel: str, to: str, sha, links: bool, dry: bool) -> tuple[str, dict]:
    page = wiki.read_page(rel, file)
    if page.kind == "index":
        raise error(400, "system", TEXT["index"])
    checked(page, sha)
    here, name = parts(rel)
    if to == "":
        raise error(400, "bad_target", "문서는 폴더 안에 둡니다.")
    if page.meta.get("built_from") and to != here:
        raise error(400, "system", TEXT["built_move"])
    if system(to) and wiki.page_type(rel) == "mdx":
        raise error(400, "reserved", TEXT["mdx_reserved"])
    if system(to):
        target = project.wiki / wiki.FOLDERS[wiki.KINDS[to]]  # a constant, not the request's string
        if not dry and to != here:
            target = wiki.folder_for(project, wiki.KINDS[to])
    else:
        target = locate(project, to, "folder")
    if to == here:
        return rel, {"changed": [], "failed": []}
    if page.big:
        raise wiki.WikiError("문서가 너무 커서 여기서는 바꿀 수 없습니다. 편집기에서 고치세요.")
    new_rel = f"{to}/{name}"
    fits(project, new_rel)
    if target.is_dir():
        free(target, wiki.nfc(file.name).casefold())
    if dry:
        return new_rel, relink(project, {rel: new_rel}, {}, links, True)
    meta = dict(page.meta)
    if system(to):
        meta["kind"] = wiki.KINDS[to]
    else:
        meta.pop("kind", None)
    destination = target / file.name
    put(file, destination)
    if meta != page.meta:
        try:
            with writing():
                wiki.write_file(destination, wiki.rewrite(page, meta))
        except BaseException:
            put(destination, file)
            raise
    result = relink(project, {rel: new_rel}, {}, links, False)  # after the move, before pins and drafts
    drop_drafts(project, rel, moved_to=new_rel)
    follow(project, rel, new_rel, folder=False)
    return new_rel, result


# --- unsaved text (design §6.4) ----------------------------------------------------------------

MAX_DRAFTS, DRAFT_DAYS = 200, 30


def draft_rel(rel) -> str:
    """The page a draft belongs to, as `find` reads it: NFC, with ".md" when it has no page extension."""
    rel = wiki.nfc(rel) if isinstance(rel, str) else ""
    rel = rel if wiki.page_ext(rel.rsplit("/", 1)[-1]) else rel + ".md"
    return "index.md" if rel == "index/index.md" else rel


def drafts_folder(project: Project) -> Path:
    return project.local / "wiki-drafts"


def draft_file(project: Project, rel: str) -> Path:
    """Named by a hash of the rel: a request's string is never part of the path."""
    return drafts_folder(project) / (hashlib.sha256(rel.encode("utf-8", "replace")).hexdigest()[:32] + ".json")


def draft_files(project: Project) -> list[Path]:
    folder = drafts_folder(project)
    if not folder.is_dir() or folder.is_symlink():
        return []
    with os.scandir(folder) as found:
        return [Path(e.path) for e in found if e.name.endswith(".json") and e.is_file(follow_symlinks=False)]


def draft_data(file: Path) -> dict | None:
    data = wiki.read_json(file)
    ok = data.get("version") == 1 and all(isinstance(data.get(k), str) for k in ("rel", "base", "text", "at"))
    return data if ok else None


def draft_put(project: Project, rel, sha, text, hold=None, *, refused=False) -> dict:
    """Keep the text a person has not saved. Not a page: not listed, not indexed, no `hub.edit`."""
    rel = draft_rel(rel)
    # A text over the person's limit must still be kept (it is refused only when saved); only the ceiling holds.
    if not (isinstance(sha, str) and len(sha) <= 64 and isinstance(text, str)):
        raise wiki.WikiError("text: 문자열이어야 합니다.")
    if len(text) * 4 > wiki_limits.CEILING and len(text.encode("utf-8", "replace")) > wiki_limits.CEILING:
        raise wiki.TooLarge(f"저장하지 않은 글이 안전 한도 {wiki_limits.megabytes(wiki_limits.CEILING)}를 넘어 임시 보관하지 않았습니다.")
    with wiki.lock(project):
        locate(project, rel, "page")
        file = draft_file(project, rel)
        if not file.exists() and len(draft_files(project)) >= MAX_DRAFTS:
            raise error(409, "full", "저장하지 않은 글이 너무 많습니다. 저장하거나 버린 뒤 다시 하세요.")
        at = dt.datetime.now().isoformat(timespec="seconds")
        record = {"version": 1, "rel": rel, "base": sha, "text": text, "at": at}
        # A closing tab may send another ordinary draft for the same unresolved edit.
        prior = draft_data(file) if not refused and file.is_file() and not file.is_symlink() else None
        if refused or prior and prior.get("refused") and prior["base"] == sha:
            record["refused"] = True
        if hold == "ai":  # a model's proposal that the person has not saved
            record["hold"] = hold
        write_private(file, json.dumps(record, ensure_ascii=False))
        return {"base": sha, "at": at}


def draft_get(project: Project, rel) -> dict:
    rel = draft_rel(rel)
    data = draft_data(draft_file(project, rel))
    if data is None or data["rel"] != rel:
        raise error(404, "not_found", "저장하지 않은 글이 없습니다.")
    found = {"text": data["text"], "base": data["base"], "at": data["at"]}
    if data.get("hold") == "ai":
        found["hold"] = "ai"
    return found


def draft_info(project: Project, rel: str) -> dict | None:
    try:
        data = draft_get(project, rel)
    except wiki.WikiError:
        return None
    return {"at": data["at"], "base": data["base"]}


def draft_delete(project: Project, rel) -> None:
    with wiki.lock(project), writing():
        draft_file(project, draft_rel(rel)).unlink(missing_ok=True)


def draft_saved(project: Project, rel, base: str, body: str) -> None:
    """After a save of `body`: the draft goes if it holds that text. A draft written on the same
    page with another text stays: it may be what a window closed during a sync left behind, and the
    window that saved drops its own draft itself. (`base` is no reason to drop it.)"""
    rel = draft_rel(rel)
    with wiki.lock(project), writing():
        file = draft_file(project, rel)
        data = draft_data(file)
        kept = data and data["text"].replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        if data and kept == body.rstrip("\n"):
            file.unlink(missing_ok=True)


def draft_refused(project: Project, rel, base: str, text, hold=None) -> None:
    """A save the server turned down (the page changed, a sync runs): the window that sent it may be
    closing, so the text is kept as a draft unless the page already holds it."""
    with wiki.lock(project):
        page = wiki.find(project, draft_rel(rel))
        if isinstance(text, str) and not wiki.same_body(page, wiki.unmasked(page, wiki.saved_body(text), project)):
            draft_put(project, rel, base, text, hold, refused=True)


def drop_drafts(project: Project, rel: str, folder: bool = False, *, moved_to: str | None = None) -> None:
    """Discard routine drafts. An unresolved save conflict must follow its page on a move."""
    rel = wiki.nfc(rel)
    for file in draft_files(project):
        data = draft_data(file)
        there = data["rel"] if data else None
        if there is None or there == rel or folder and there.startswith(rel + "/"):
            with contextlib.suppress(OSError):
                if moved_to is not None and data and data.get("refused"):
                    target = moved_to + there[len(rel):]
                    if target == there:
                        continue
                    data["rel"] = target
                    write_private(draft_file(project, target), json.dumps(data, ensure_ascii=False))
                file.unlink()


def sweep_drafts(project: Project, present: set[str]) -> None:
    """Drafts whose page is gone, that are older than 30 days, or that are not drafts."""
    now = time.time()
    with wiki.lock(project):
        for file in draft_files(project):
            data = draft_data(file)
            try:
                at = dt.datetime.fromisoformat(data["at"]).timestamp() if data else 0
            except ValueError:
                at = 0
            try:
                old = now - (at or file.stat().st_mtime) > DRAFT_DAYS * 86400
            except OSError:
                continue
            if data is None or data["rel"] not in present or old:
                with contextlib.suppress(OSError):
                    file.unlink()


# --- the trash --------------------------------------------------------------------------------

def trash_folder(project: Project, make: bool = False) -> Path | None:
    folder = project.wiki / TRASH
    if not os.path.lexists(folder):
        if not make:
            return None
        folder.mkdir()
    if not wiki.real_folder(folder, project.wiki):
        raise error(409, "locked", "휴지통을 쓸 수 없습니다.")
    return folder


def refresh_index(project: Project) -> None:
    """Refresh an existing automatic 목차. A locked index cannot undo a completed trash operation."""
    with contextlib.suppress(OSError, wiki.WikiError):
        if wiki.real_file(project.wiki / "index.md"):
            wiki.write_index(project, existing_only=True)


def delete(project: Project, path: str, type: str, sha=None, *, defer_index: bool = False) -> str:
    """Into `wiki/.trash/<id>/payload/` (one `osdep.replace`); nothing is removed for good."""
    with wiki.lock(project):
        if type not in ("page", "folder"):
            raise wiki.WikiError("type 은 page, folder 중 하나입니다.")
        file = locate(project, path, type)
        rel = wiki.nfc(path)
        if type == "page":
            page = wiki.read_page(rel, file)
            if page.kind == "index":
                raise error(400, "system", TEXT["index"])
            checked(page, sha)
            title, pages, size = page.title, 1, len(page.raw)
        else:
            if rel == "" or system(rel):
                raise error(400, "system", TEXT["folder"])
            title = file.name
            pages, size, _, _ = survey(file)
        identifier = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        with writing():
            item = trash_folder(project, make=True) / identifier
            item.mkdir()
            try:
                info = {"version": 1, "rel": rel, "type": type, "title": title,
                        "deleted_at": dt.datetime.now().isoformat(timespec="seconds"), "pages": pages,
                        "bytes": size}
                wiki.write_file(item / "item.json", json.dumps(info, ensure_ascii=False))
                (item / "payload").mkdir()
                with wiki_history.trashing(project, identifier, rel, type == "folder"):
                    osdep.replace(file, item / "payload" / file.name)
            except BaseException:
                osdep.rmtree(item, ignore_errors=True)
                raise
        drop_drafts(project, rel, folder=type == "folder")
        from . import note_chat, wiki_notes   # they build on this module
        with contextlib.suppress(OSError):
            wiki_notes.to_trash(project, item, rel)
        with contextlib.suppress(Exception):
            note_chat.to_trash(project, item, rel)
        follow(project, rel, None, folder=type == "folder")
        if not defer_index:
            refresh_index(project)
        return identifier


def items(project: Project) -> list[tuple[str, Path]]:
    """(id, folder) of what the trash holds: listed entries that are real folders with an id's name."""
    folder = trash_folder(project)
    if folder is None:
        return []
    with os.scandir(folder) as found:
        return sorted(((item.name, Path(item.path)) for item in found
                       if TRASH_ID.fullmatch(item.name) and wiki.real_folder(Path(item.path), folder)),
                      reverse=True)


def shown(data: dict, key: str) -> str:
    return wiki.CONTROL.sub("", data[key])[:400] if isinstance(data.get(key), str) else ""


def whole(data: dict, key: str) -> int:
    return data[key] if type(data.get(key)) is int and data[key] >= 0 else 0


def trash(project: Project, unused: bool = True) -> dict:
    """The held items; `unused` (a read of every page) only when the trash dialog asks for it."""
    out = []
    for identifier, folder in items(project):
        data = wiki.read_json(folder / "item.json")  # untrusted: only shown
        out.append({"id": identifier, "path": shown(data, "rel"),
                    "type": data.get("type") if data.get("type") in ("folder", "images") else "page",
                    "title": shown(data, "title") or identifier, "deleted_at": shown(data, "deleted_at"),
                    "pages": whole(data, "pages"), "bytes": whole(data, "bytes"),
                    # only an `.mdx` page says so: a row without `format` is Markdown
                    **({"format": "mdx"} if shown(data, "rel").endswith(".mdx") and data.get("type") == "page" else {})})
    if not unused:
        return {"items": out}
    return {"items": out, "unused": wiki_assets.unused_summary(project),
            "retired": len(wiki_assets.retired(project))}


# An image of markdown that points into assets/; `swap_picture` changes the file name in one.
PICTURE = rb"(!?\[(?:[^\]\\\n]|\\.)*\]\((?:\.\./)*assets/)%s(?=\))"
CODE = re.compile(rb"(?ms)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]{0,3}\1[`~]*[ \t]*\r?$|\Z)"
                  rb"|(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\2(?!`)")


SRC_PICTURE = rb"""(\bsrc=(["'])(?:\.\./)*assets/)%s(?=\2)"""   # `<Image src="../assets/x.png">` of an `.mdx` page


def swapped(raw: bytes, old: str, new: str, mdx: bool = False) -> bytes:
    """`raw` with every picture `old` shown as `new`; code (a fence, a code span) is left as written."""
    code = [found.span() for found in CODE.finditer(raw)]

    def put(found):
        if any(a <= found.start() < b for a, b in code):
            return found[0]
        return found[1] + new.encode("ascii")

    raw = re.sub(PICTURE % re.escape(old.encode("ascii")), put, raw)
    if mdx:
        code = [found.span() for found in CODE.finditer(raw)]
        raw = re.sub(SRC_PICTURE % re.escape(old.encode("ascii")), put, raw)
    return raw


def swap_picture(project: Project, old, new, skip) -> list[str]:
    """Every other page that shows `old` shows `new` (not the trash, not drafts). The text before is
    kept as a version first. Returns the changed pages."""
    changed = []
    with wiki.lock(project):
        names = {e.name for e in wiki_assets._entries(wiki_assets._folder(project, False))}
        if (old == new or old not in names or new not in names
                or not (wiki_assets.NAME.fullmatch(old) and wiki_assets.NAME.fullmatch(new))):
            raise wiki.NotFound(wiki_assets.GONE)
        skip = draft_rel(skip)
        with writing():
            for page in wiki.pages(project):
                page = wiki.whole(page)
                if page.rel == skip or page.big or page.kind == "index":
                    continue
                written = swapped(page.raw, old, new, page.rel.endswith(".mdx"))
                if written == page.raw:
                    continue
                wiki_history.keep(project, page, "picture")
                temporary = page.path.with_name(f".{secrets.token_hex(8)}.tmp")
                temporary.write_bytes(written)
                try:
                    osdep.replace(temporary, page.path)
                finally:
                    temporary.unlink(missing_ok=True)
                changed.append(page.rel)
    return changed


def sweep(project: Project) -> dict:
    """Every picture and document no page and no trashed page mentions goes into the trash as one item."""
    with wiki.lock(project):
        wiki_assets.reap(project)  # what was asked to be erased is erased, not moved
        names = wiki_assets.unused(project)
        folder = wiki_assets._folder(project, False)
        held = {e.name: e for e in wiki_assets._entries(folder)}
        chosen = [held[name] for name in names if name in held]
        if not chosen:
            return {"id": None, "count": 0, "bytes": 0}
        size = sum(wiki_assets._size(e) for e in chosen)
        identifier = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        with writing():
            item = trash_folder(project, make=True) / identifier
            item.mkdir()
            try:
                info = {"version": 1, "rel": "assets", "type": "images",
                        "title": f"쓰지 않는 그림·HTML {len(chosen)}개",
                        "deleted_at": dt.datetime.now().isoformat(timespec="seconds"), "pages": 0,
                        "bytes": size}
                wiki.write_file(item / "item.json", json.dumps(info, ensure_ascii=False))
                (item / "payload").mkdir()
                for found in chosen:
                    osdep.replace(found.path, item / "payload" / found.name)
            except BaseException:
                for back in (item / "payload").iterdir() if (item / "payload").is_dir() else ():
                    if wiki_assets.STORED.fullmatch(back.name):  # put back what was already moved
                        osdep.replace(back, folder / back.name)
                osdep.rmtree(item, ignore_errors=True)
                raise
        return {"id": identifier, "count": len(chosen), "bytes": size}


def restore_images(project: Project, folder: Path) -> str:
    """Put a swept item's files back; only real files with a stored name, none over an existing one."""
    payload = folder / "payload"
    if not wiki.real_folder(payload, folder):
        raise error(404, "not_found", "휴지통에서 찾을 수 없습니다.")
    with os.scandir(payload) as found:
        held = [Path(e.path) for e in found if wiki_assets.STORED.fullmatch(e.name)
                and e.is_file(follow_symlinks=False) and not e.is_symlink()]
    target = wiki_assets._folder(project, True)
    with writing():
        for file in held:
            if not os.path.lexists(target / file.name):
                osdep.replace(file, target / file.name)
        osdep.rmtree(folder, ignore_errors=True)
    return "assets"


def trashed(project: Project, identifier) -> Path:
    """The folder of a trash item: the id must be well formed and in the listing."""
    if isinstance(identifier, str) and TRASH_ID.fullmatch(identifier):
        for name, folder in items(project):
            if name == identifier:
                return folder
    raise error(404, "not_found", "휴지통에서 찾을 수 없습니다.")


def trash_payload(folder: Path, kind: str) -> Path:
    """The one real document or directory held here, without following links."""
    payload = folder / "payload"
    if not wiki.real_folder(payload, folder):
        raise error(404, "not_found", "휴지통에서 찾을 수 없습니다.")
    with os.scandir(payload) as found:
        held = [Path(item.path) for item in found]
    if len(held) != 1 or not (wiki.real_file(held[0]) and wiki.page_ext(held[0].name) if kind == "page"
                              else wiki.real_folder(held[0], payload)):
        raise error(404, "not_found", "휴지통에서 찾을 수 없습니다.")
    return held[0]


def restore(project: Project, identifier) -> str:
    with wiki.lock(project):
        folder = trashed(project, identifier)
        data = wiki.read_json(folder / "item.json")  # untrusted: validated again
        kind, rel = data.get("type"), data.get("rel")
        if kind == "images":
            return restore_images(project, folder)
        if kind not in ("page", "folder") or not isinstance(rel, str) or len(rel) > 400:
            raise error(400, "bad_request", "휴지통의 기록이 올바르지 않습니다.")
        segments = wiki.nfc(rel).split("/")
        held = trash_payload(folder, kind)
        bad = error(400, "bad_request", "휴지통의 기록이 올바르지 않습니다.")
        parents = segments[:-1]
        if not all(plain(segment) for segment in segments) or len(parents) > wiki.MAX_DEPTH:
            raise bad
        if kind == "page" and not parents:
            raise bad
        if parents and (parents[0].casefold() in HIDDEN or parents[0] in wiki.KINDS and
                        (kind == "folder" or len(parents) > 1)):
            raise error(400, "reserved", TEXT["reserved"])
        if kind == "page" and wiki.MAX_PAGES is not None and count(project) >= wiki.MAX_PAGES:
            raise error(409, "full", TEXT["full"])
        if kind == "folder":
            if len(parents) + survey(held)[2] > wiki.MAX_DEPTH:
                raise error(400, "too_deep", TEXT["too_deep"])
            if not parents and wiki.nfc(held.name).casefold() in wiki.TOP_RESERVED:
                raise error(400, "reserved", TEXT["reserved"])
        into = wiki.folder_for(project, "index")
        walked = ""
        for number, segment in enumerate(parents):
            found = entry(into, segment)
            if found is None:  # a missing parent is made, with a name that passes the rules for new ones
                if number == 0 and segment in wiki.KINDS:
                    found = wiki.folder_for(project, wiki.KINDS[segment])
                else:
                    check_name(segment, top=number == 0)
                    if len(tree(project)) - len(wiki.FOLDERS) >= MAX_FOLDERS:
                        raise error(409, "full", TEXT["folders"])
                    found = into / segment  # `segment` passed check_name: it is its own file_name
                    with writing():
                        found.mkdir()
            elif not wiki.real_folder(found, into):
                raise error(409, "exists", TEXT["exists"])
            into, walked = found, f"{walked}/{segment}" if walked else segment
        name, taken, number = wiki.nfc(held.name), names_in(into), 1
        suffix = (wiki.page_ext(name) or ".md") if kind == "page" else ""
        stem = name[:-len(suffix)] if suffix else name
        if suffix == ".mdx" and (not parents or parents[0] in wiki.KINDS):
            raise error(400, "reserved", TEXT["mdx_reserved"])
        while True:
            candidate = f"{stem}{'' if number == 1 else f'-{number}'}{suffix}"
            number += 1
            if candidate.casefold() not in taken:
                break
        new_rel = f"{walked}/{candidate}" if walked else candidate
        fits(project, new_rel)
        with writing():
            osdep.replace(held, into / candidate)
            wiki_history.follow(project, wiki.nfc(rel), new_rel, kind == "folder", trash=identifier)
            from . import note_chat, wiki_notes   # they build on this module
            with contextlib.suppress(OSError):
                wiki_notes.from_trash(project, folder, wiki.nfc(rel), new_rel)
            with contextlib.suppress(Exception):
                note_chat.from_trash(project, folder, wiki.nfc(rel), new_rel)
            osdep.rmtree(folder, ignore_errors=True)
        refresh_index(project)
        return new_rel


def purge(project: Project, identifier=None) -> None:
    """The only permanent delete: one trash item, or all. Only below `wiki/.trash/<id>`."""
    with wiki.lock(project):
        base = trash_folder(project)
        if base is None:
            if identifier is not None:
                trashed(project, identifier)
            return
        chosen = items(project) if identifier is None else [(identifier, trashed(project, identifier))]
        for _, folder in chosen:
            if folder.is_symlink() or not folder.resolve().is_relative_to(base.resolve()):
                continue
            with writing():
                osdep.rmtree(folder)
                wiki_history.purge(project, folder.name)
        wiki_assets.reap(project)  # an original only a trashed page held can go now


# --- a page or a folder proposed in a chat (design chat wiki §1.5) -----------------------------

def segment_name(typed: str, top: bool) -> str:
    """The folder name askdb builds from one typed level ("업무 규칙" is `업무_규칙`, as with 새 폴더),
    after refusing what only looks like a name once it is cleaned: a hidden one, a path, a device."""
    typed = wiki.nfc(typed).strip()
    if (not typed.strip(". _") or typed.startswith(".") or re.search(r"[\x00-\x1f\x7f\\]", typed)
            or typed.split(".")[0].upper() in wiki.DEVICES):
        raise error(400, "bad_name", TEXT["bad_name"])
    return check_name(wiki.file_name(typed), top)


def reach(project: Project, folder: str) -> tuple[Path, str, bool]:
    """(path, rel, whether anything was made) of the people's folder "a/b": each level the one of
    that name in any letter case, or a new one. The caller holds `wiki.lock`."""
    segments = wiki.nfc(folder).split("/")
    if system(segments[0].strip().casefold()):
        raise error(400, "system", TEXT["folder"])
    names = [segment_name(segment, top=not number) for number, segment in enumerate(segments)]
    if len(names) > wiki.MAX_DEPTH:
        raise error(400, "too_deep", TEXT["too_deep"])
    path, rel, made = wiki.folder_for(project, "index"), "", False
    for typed, name in zip(segments, names):
        wanted = {name.casefold(), typed.strip().casefold()}  # a folder made outside askdb may hold spaces
        with os.scandir(path) as listed:
            found = next((item for item in sorted(listed, key=lambda item: item.name)
                          if wiki.nfc(item.name).casefold() in wanted), None)
        if found:
            if not wiki.real_folder(Path(found.path), path):
                raise error(409, "exists", TEXT["exists"])
            name, path = wiki.nfc(found.name), Path(found.path)
        else:
            if len(tree(project)) - len(wiki.FOLDERS) >= MAX_FOLDERS:
                raise error(409, "full", TEXT["folders"])
            fits(project, f"{rel}/{name}" if rel else name)
            path, made = path / name, True
            with writing():
                path.mkdir()
        rel = f"{rel}/{name}" if rel else name
    return path, rel, made


def make_folders(project: Project, folder: str) -> str:
    """A folder by itself; refused when it is there already."""
    with wiki.lock(project):
        _, rel, made = reach(project, folder)
        if not made:
            exc = error(409, "exists", "같은 이름의 폴더가 이미 있습니다.")
            exc.path = rel
            raise exc
        return rel


def new_ai_page(project: Project, folder, title, body: str, job: str, *, status: str | None = None,
                extra: dict | None = None, fallback: str | None = None, planned_depth: int | None = None,
                type: str = "md") -> str:
    """A note the model wrote, saved the moment it was written (no 확정 first: a new note waits for nobody). In the
    folder asked for while it is there (else `노트/`), under a title no other page has (a taken one gets " (2)",
    " (3)"…: two jobs with the same title both keep theirs), created exclusively and flushed to the disk. Marked
    `ai_created` (the job's id), so that the person finds it, reviews it and can undo it from the trash."""
    try:
        base = title_of(title)
    except wiki.WikiError:
        base = "AI 초안"
    with wiki.lock(project):
        if wiki.MAX_PAGES is not None and count(project) >= wiki.MAX_PAGES:
            raise error(409, "full", TEXT["full"])
        taken = {wiki.title_key(page.title) for page in wiki.pages(project)}
        title, number = base, 1
        while wiki.title_key(title) in taken:
            number += 1
            title = f"{base[:MAX_TITLE - 8].rstrip()} ({number})"
        text = f"# {title}\n\n{body.strip(chr(10))}\n"
        if status is None:   # 설정 › 위키 › AI가 만든 새 페이지를 바로 확정 (wiki_confirm)
            from . import wiki_confirm
            status = "reviewed" if wiki_confirm.auto_on() else "draft"
        meta = {"title": title, "status": status if status in wiki.STATUSES else "draft",
                "updated": dt.date.today().isoformat()}
        meta.update({"ai_created": job} if extra is None else extra)
        try:
            parent, rel = parent_for(project, folder if isinstance(folder, str) else "", note=True)
        except wiki.WikiError:   # the folder was renamed or removed meanwhile: `fallback` (made), else 노트/
            try:
                if not fallback:
                    raise
                parent, rel, _ = reach(project, fallback)
            except wiki.WikiError:   # never a lost note
                parent, rel = parent_for(project, "", note=True)
        if planned_depth is not None and planned_depth != rel.count("/") + 1:
            # pictures are linked relative to the note's folder (`../assets/`): the folder it is really in
            text = text.replace("](" + "../" * planned_depth + "assets/", "](" + "../" * (rel.count("/") + 1) + "assets/")
        if rel.split("/")[0] in wiki.KINDS:
            meta["kind"] = wiki.KINDS[rel.split("/")[0]]
        data = (wiki.dump_front(meta) + text).encode("utf-8", "replace")
        # an MDX note follows the type chosen; never in the folders askdb builds (a note is never lost: it becomes Markdown there)
        ext = ".mdx" if type == "mdx" and rel.split("/")[0] not in wiki.KINDS else ".md"
        return create(project, parent, rel, wiki.file_name(title), data, ext, actor="job")


def new_page(project: Project, folder: str, title, body: str, mark: dict | None = None) -> str:
    """A new 초안 with the text `body`; "" is `노트/`. A title another page has is refused (links go
    by title), and everything is checked before a folder is made."""
    title = title_of(title)
    with wiki.lock(project):
        same = next((page for page in wiki.pages(project) if wiki.title_key(page.title) == wiki.title_key(title)), None)
        if same:
            exc = error(409, "exists", "같은 제목의 문서가 이미 있습니다.")
            exc.path = same.rel
            raise exc
        if wiki.MAX_PAGES is not None and count(project) >= wiki.MAX_PAGES:
            raise error(409, "full", TEXT["full"])
        text = f"# {title}\n\n{body.strip(chr(10))}\n"
        wiki.check_size(text)
        meta = {"title": title, "status": "draft", "updated": dt.date.today().isoformat(), **(mark or {})}
        data = (wiki.dump_front(meta) + text).encode("utf-8", "replace")
        if folder:
            parent, rel, _ = reach(project, folder)
        else:
            parent, rel = parent_for(project, "", note=True)
        return create(project, parent, rel, wiki.file_name(title), data)
