"""The small version history of wiki pages (design wiki autosave §7): autosave has no "do not
save", so the text as it was before a save is kept for a while in `local/wiki-history/`.

One folder per page (a hash of its path: a request's string is never part of a path), one file per
version. A version is never written back to a page from here: the screen puts its text into the
editor, and what is saved goes the usual way."""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

from . import osdep, wiki
from .config import Project
from .ingest import redact

PER_PAGE, DAYS, GAP = 20, 30, 600
# Bytes of all versions together; the newest version of each page is kept even past it, so that a long note
# (no cap but wiki_limits.CEILING) always has its last version.
TOTAL = 300_000_000
WHY = ("edit", "session", "overwrite", "ai", "restore", "mine", "picture", "request", "job", "peer", "convert")
NAME = re.compile(r"(\d{8}T\d{12})-[0-9a-f]{8}\.json")
STAMP = "%Y%m%dT%H%M%S%f"


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def root(project: Project) -> Path:
    return project.local / "wiki-history"


def folder_of(project: Project, rel: str) -> Path:
    return root(project) / hashlib.sha256(rel.encode("utf-8", "replace")).hexdigest()[:32]


def real(folder: Path) -> bool:
    return folder.is_dir() and not folder.is_symlink()


def versions(folder: Path) -> list[Path]:
    """The version files of one page, the oldest first (the name starts with the time)."""
    if not real(folder):
        return []
    with os.scandir(folder) as found:
        return sorted((Path(e.path) for e in found if NAME.fullmatch(e.name) and e.is_file(follow_symlinks=False)),
                      key=lambda p: p.name)


def folders(project: Project) -> list[Path]:
    if not real(root(project)):
        return []
    with os.scandir(root(project)) as found:
        return [Path(e.path) for e in found if e.is_dir(follow_symlinks=False)]


def read_version(file: Path) -> dict | None:
    data = wiki.read_json(file)
    ok = data.get("version") == 1 and all(isinstance(data.get(k), str) for k in ("rel", "at", "sha", "why", "text"))
    return data if ok else None


def stamp_of(file: Path) -> dt.datetime:
    try:
        return dt.datetime.strptime(NAME.fullmatch(file.name)[1], STAMP).replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def body_of(data: dict) -> str:
    """The text of a version as the editor holds it: without the front matter."""
    return data["text"] if data.get("body") else wiki.split_front(data["text"].replace("\r\n", "\n"))[2]


def write(project: Project, rel: str, text: str, why: str, **extra) -> bool:
    from .wiki_fs import write_private  # wiki_fs imports this module

    folder = folder_of(project, rel)
    held = versions(folder)
    sha = wiki.sha(text)
    last = read_version(held[-1]) if held else None
    if last and last["sha"] == sha:  # never the same text twice in a row
        return False
    moment = now()
    if held and moment <= stamp_of(held[-1]):  # a coarse or stepped-back clock: the order holds
        moment = stamp_of(held[-1]) + dt.timedelta(microseconds=1)
    record = {"version": 1, "rel": rel, "at": moment.isoformat(timespec="seconds"), "sha": sha,
              "why": why, "text": text, **extra}
    write_private(folder / f"{moment.strftime(STAMP)}-{sha[:8]}.json", json.dumps(record, ensure_ascii=False))
    prune(project, folder)
    return True


def keep(project: Project, page: wiki.Page, why: str) -> bool:
    """The page as it is, before it is written over. `edit` keeps one only when the newest is older
    than GAP; the other reasons always do."""
    if page.big or why not in WHY:
        return False
    if why == "edit":
        held = versions(folder_of(project, page.rel))
        if held and (now() - stamp_of(held[-1])).total_seconds() < GAP:
            return False
    return write(project, page.rel, page.raw.decode("utf-8", "replace"), why,
                 status=page.status, origin=page.origin)


def keep_text(project: Project, rel: str, body: str, why: str = "mine") -> bool:
    """A text that is in no file: what the person gives up when taking the newer page."""
    return write(project, rel, body, why, body=True)


def remove(file: Path) -> None:
    with contextlib.suppress(OSError):
        file.unlink()


def prune(project: Project, folder: Path) -> None:
    """Age and count of one page, then the size of the whole project (the oldest go)."""
    horizon = now() - dt.timedelta(days=DAYS)
    held = versions(folder)
    for i, file in enumerate(held):
        if i < len(held) - PER_PAGE or stamp_of(file) < horizon:
            remove(file)
    everything = []
    for each in folders(project):
        for file in versions(each)[:-1]:  # the newest one stays
            with contextlib.suppress(OSError):
                everything.append((file.name, file.stat().st_size, file))
    size = sum(item[1] for item in everything)
    for _, bytes_, file in sorted(everything):
        if size <= TOTAL:
            break
        remove(file)
        size -= bytes_


def sweep(project: Project) -> None:
    """Versions past their age (of deleted pages too), and folders left empty."""
    horizon = now() - dt.timedelta(days=DAYS)
    for folder in folders(project):
        for file in versions(folder):
            if stamp_of(file) < horizon:
                remove(file)
        with contextlib.suppress(OSError):
            folder.rmdir()  # only an empty one goes


def listing(project: Project, rel: str) -> list[dict]:
    """Newest first."""
    out = []
    horizon = now() - dt.timedelta(days=DAYS)
    for file in reversed(versions(folder_of(project, rel))):
        data = read_version(file)
        if data and data["rel"] == rel and stamp_of(file) >= horizon:
            out.append({"id": file.name[:-5], "at": data["at"], "why": data["why"],
                        "status": data.get("status") or "", "chars": len(body_of(data))})
    return out


def read(project: Project, rel: str, identifier: str) -> dict:
    """One version. `identifier` is compared with the folder's listing, never joined into a path."""
    for file in versions(folder_of(project, rel)):
        if file.name[:-5] == identifier:
            data = read_version(file)
            if data and data["rel"] == rel:
                return {"id": identifier, "at": data["at"], "why": data["why"],
                        "text": redact(body_of(data), keep_lines=True)[0]}
    raise wiki.NotFound("이전 버전을 찾을 수 없습니다.")


def find_sha(project: Project, rel: str, sha: str) -> str | None:
    """The whole text of the kept version of `rel` with this sha, the newest one."""
    for file in reversed(versions(folder_of(project, rel))):
        data = read_version(file)
        if data and data["rel"] == rel and data["sha"] == sha and not data.get("body"):
            return data["text"]
    return None


def plain(data: dict) -> str:
    """A version's body as `wiki.held_body` gives one: never served, only used to find a secret."""
    body = body_of(data).replace("\r\n", "\n").replace("\r", "\n")
    return wiki.CONTROL.sub("", body).rstrip("\n") + "\n"


def raw_body(project: Project, rel: str, identifier: str) -> str:
    for file in versions(folder_of(project, rel)):
        if file.name[:-5] == identifier:
            data = read_version(file)
            if data and data["rel"] == rel:
                return plain(data)
    raise wiki.NotFound("이전 버전을 찾을 수 없습니다.")


def raw_bodies(project: Project, rel: str) -> list[str]:
    """The page's versions, newest first."""
    out = []
    for file in reversed(versions(folder_of(project, rel))):
        data = read_version(file)
        if data and data["rel"] == rel and not data.get("body"):
            out.append(plain(data))
    return out


def _affected(project: Project, old: str, folder: bool, trash: str | None):
    # Keep trashed versions in local/ so exports never include private edit history.
    prefix = f"trash-{trash}-" if trash else ""
    if not real(root(project)):
        return
    if folder:
        candidates = folders(project)
    else:
        # A single-page operation need not open the latest version of every other page.
        candidates = [root(project) / (prefix + folder_of(project, old).name)]
    for held in candidates:
        if not held.name.startswith(prefix) or not re.fullmatch("[0-9a-f]{32}", held.name[len(prefix):]):
            continue
        files = versions(held)
        data = next((d for d in map(read_version, reversed(files)) if d), None)
        rel = data["rel"] if data else None
        if rel is not None and (rel == old or folder and rel.startswith(old + "/")):
            yield held, files, rel


@contextlib.contextmanager
def trashing(project: Project, identifier: str, old: str, folder: bool):
    """Detach whole version folders before freeing the path. Roll back if the page move fails."""
    moved = []
    try:
        for held, _, _ in _affected(project, old, folder, None):
            target = held.with_name(f"trash-{identifier}-{held.name}")
            osdep.replace(held, target)
            moved.append((held, target))
        yield
    except BaseException:
        for held, target in reversed(moved):
            osdep.replace(target, held)
        raise


def purge(project: Project, identifier: str) -> None:
    for held in folders(project):
        if held.name.startswith(f"trash-{identifier}-"):
            for file in versions(held):
                remove(file)
            with contextlib.suppress(OSError):
                held.rmdir()


def follow(project: Project, old: str, new: str, folder: bool, *, trash: str | None = None) -> None:
    """After a rename or a move the versions go with the page. Best effort: nothing here may fail
    what has already been done."""
    from .wiki_fs import write_private

    for held, files, rel in _affected(project, old, folder, trash):
        target = new + rel[len(old):]
        destination = folder_of(project, target)
        if destination == held:
            continue
        with contextlib.suppress(OSError):
            if target == rel and not os.path.lexists(destination):
                osdep.replace(held, destination)
                continue
            destination.mkdir(parents=True, exist_ok=True)
            for file in files:
                record = read_version(file)
                if record is None:
                    continue
                record["rel"] = target
                write_private(destination / file.name, json.dumps(record, ensure_ascii=False))
                remove(file)
            held.rmdir()
