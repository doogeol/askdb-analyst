#!/usr/bin/env python3
"""Copy the wiki pages of this repository (docs/wiki) into a clone of the GitHub wiki repository.

Usage:
    python scripts/sync_wiki.py <wiki clone dir> [--src docs/wiki] [--dry-run]

What it does, in order:
  1. Refuses when the source folder is missing or holds no page.
  2. Refuses when the destination is not the top folder of a git repository, is this repository itself,
     or has local changes (`git status --porcelain` prints anything).
  3. Checks every link of every page: wiki links `[text](Page)`, `[[Page]]` and `[[text|Page]]` must name
     a page of the source folder; links to this repository's files
     (https://github.com/doogeol/askdb-analyst/blob/main/<path>, .../tree/main/<path>) and raw images
     (https://raw.githubusercontent.com/doogeol/askdb-analyst/main/<path>) must exist in the repository.
     Refuses when any link is broken and lists them.
  4. Copies every *.md of the source folder except PUBLISH.md (the publishing guide is not a wiki page).
  5. Removes the *.md pages at the top of the destination that no longer exist in the source. It never
     touches .git, subfolders or files that are not *.md. Removed pages are listed.
  6. Prints a summary. With --dry-run it prints the same summary and changes nothing.

It never commits, pushes or contacts the network: review with `git -C <dir> status` and `git -C <dir> diff`,
then commit and push yourself (docs/wiki/PUBLISH.md).

Exit codes:
  0  done (or, with --dry-run, nothing wrong found)
  2  wrong command line (argparse)
  3  the source folder is missing or holds no *.md page
  4  the destination is not the top folder of a git repository, or is this repository itself
  5  the destination has local changes
  6  broken links in the source pages

Standard library only; Python 3.11 or later.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_BLOB = "https://github.com/doogeol/askdb-analyst/blob/main/"
REPO_TREE = "https://github.com/doogeol/askdb-analyst/tree/main/"
REPO_RAW = "https://raw.githubusercontent.com/doogeol/askdb-analyst/main/"
WIKI_URL = "https://github.com/doogeol/askdb-analyst/wiki"
NOT_A_PAGE = {"PUBLISH.md"}

OK, USAGE, NO_SOURCE, NOT_A_REPO, DIRTY, BROKEN = 0, 2, 3, 4, 5, 6

FENCE = re.compile(r"^\s*(```+|~~~+)")
CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1")
COMMENT = re.compile(r"<!--.*?-->", re.S)
MD_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
WIKI_LINK = re.compile(r"\[\[([^\[\]]+)\]\]")
IMG_SRC = re.compile(r"<img\b[^>]*\bsrc=\"([^\"]+)\"", re.I)


class Refused(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Plan:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


# --- links ---------------------------------------------------------------------------------------

def prose(text: str) -> list[tuple[int, str]]:
    """The lines outside fenced code, with code spans and HTML comments taken out."""
    text = COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    out, fence = [], None
    for n, line in enumerate(text.splitlines(), 1):
        m = FENCE.match(line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark
                continue
            if mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip()[len(mark):].strip():
                fence = None
                continue
        if fence is None:
            out.append((n, CODE_SPAN.sub("", line)))
    return out


def targets(text: str) -> list[tuple[int, str, str]]:
    """(line, kind, target) for every link: kind is "md" for [x](target) and <img src>, "wiki" for [[...]]."""
    found = []
    for n, line in prose(text):
        for m in MD_LINK.finditer(line):
            found.append((n, "md", m.group(1)))
        for m in IMG_SRC.finditer(line):
            found.append((n, "md", m.group(1)))
        for m in WIKI_LINK.finditer(line):
            inner = m.group(1)
            found.append((n, "wiki", inner.split("|", 1)[1] if "|" in inner else inner))
    return found


def page_name(text: str) -> str:
    """How GitHub names the page a link points at: spaces become hyphens."""
    return urllib.parse.unquote(text.split("#", 1)[0]).strip().replace(" ", "-")


def why_broken(kind: str, target: str, pages: set[str], root: Path) -> str | None:
    """None when the link leads somewhere this script can vouch for, else the reason."""
    target = target.strip()
    if kind == "wiki":
        name = page_name(target)
        return None if name in pages else f"no page {name!r} in the source folder"
    for prefix in (REPO_BLOB, REPO_TREE, REPO_RAW):
        if target.startswith(prefix):
            rel = urllib.parse.unquote(target[len(prefix):].split("#", 1)[0].split("?", 1)[0])
            path = (root / rel).resolve()
            if not rel or root.resolve() not in (path, *path.parents):
                return "not a path inside the repository"
            return None if path.exists() else f"{rel} does not exist in the repository"
    if target.startswith(WIKI_URL):
        name = page_name(target[len(WIKI_URL):].strip("/")) or "Home"
        return None if name in pages else f"no page {name!r} in the source folder"
    if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
        return None  # the web, mail, an anchor of the same page: not ours to check
    bare = target.split("#", 1)[0].split("?", 1)[0]
    if bare.endswith(".md"):
        return "a wiki link has no .md (write the page name only)"
    if "/" in bare:
        return f"a wiki page cannot reach a repository path; use {REPO_BLOB}<path>"
    name = page_name(bare)
    return None if name in pages else f"no page {name!r} in the source folder"


def broken_links(src: Path, root: Path) -> list[str]:
    pages = {p.stem for p in src.glob("*.md") if p.name not in NOT_A_PAGE}
    bad = []
    for page in sorted(src.glob("*.md")):
        if page.name in NOT_A_PAGE:
            continue
        for n, kind, target in targets(page.read_text(encoding="utf-8")):
            reason = why_broken(kind, target, pages, root)
            if reason:
                bad.append(f"{page.name}:{n}: {target} ({reason})")
    return bad


# --- the destination -----------------------------------------------------------------------------

def git(dest: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(dest), *args], capture_output=True, text=True, encoding="utf-8")


def check_dest(dest: Path, src: Path, root: Path) -> None:
    if not dest.is_dir():
        raise Refused(NOT_A_REPO, f"{dest} is not a folder")
    try:
        top = git(dest, "rev-parse", "--show-toplevel")
    except FileNotFoundError:
        raise Refused(NOT_A_REPO, "git was not found") from None
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != dest.resolve():
        raise Refused(NOT_A_REPO, f"{dest} is not the top folder of a git repository (clone the wiki first)")
    if dest.resolve() == root.resolve() or dest.resolve() in (src.resolve(), *src.resolve().parents):
        raise Refused(NOT_A_REPO, f"{dest} is this repository (or holds the source); give the wiki clone")
    if not is_wiki(dest):
        raise Refused(NOT_A_REPO, f"{dest} is not a wiki clone (no Home.md and no remote ending in .wiki.git)")
    status = git(dest, "status", "--porcelain")
    if status.returncode != 0:
        raise Refused(NOT_A_REPO, f"git status failed in {dest}: {status.stderr.strip()}")
    if status.stdout.strip():
        raise Refused(DIRTY, f"{dest} has local changes; commit or discard them first:\n{status.stdout.rstrip()}")


def is_wiki(dest: Path) -> bool:
    """A clone of a wiki: it has a Home page, or a remote whose address ends in `.wiki.git`. Every
    other top-level *.md is deleted by a sync, so another repository must never pass."""
    if (dest / "Home.md").is_file():
        return True
    remotes = git(dest, "config", "--get-regexp", r"^remote\..*\.url$").stdout
    return any(line.rstrip().rstrip("/").endswith(".wiki.git") for line in remotes.splitlines())


def plan(src: Path, dest: Path) -> Plan:
    out = Plan()
    wanted = sorted(p for p in src.glob("*.md") if p.name not in NOT_A_PAGE)
    names = {p.name for p in wanted}
    for page in wanted:
        there = dest / page.name
        if not there.exists():
            out.added.append(page.name)
        elif there.read_bytes() != page.read_bytes():
            out.updated.append(page.name)
        else:
            out.unchanged.append(page.name)
    out.removed = sorted(p.name for p in dest.glob("*.md") if p.is_file() and p.name not in names)
    return out


def apply(src: Path, dest: Path, todo: Plan) -> None:
    for name in [*todo.added, *todo.updated]:
        shutil.copyfile(src / name, dest / name)
    for name in todo.removed:
        (dest / name).unlink()


def run(dest: Path, src: Path, dry_run: bool, root: Path = ROOT) -> int:
    if not src.is_dir() or not any(p.name not in NOT_A_PAGE for p in src.glob("*.md")):
        raise Refused(NO_SOURCE, f"source folder {src} is missing or holds no *.md page")
    check_dest(dest, src, root)
    bad = broken_links(src, root)
    if bad:
        raise Refused(BROKEN, f"{len(bad)} broken link(s); nothing was copied:\n" + "\n".join(bad))
    todo = plan(src, dest)
    if not dry_run:
        apply(src, dest, todo)
    head = "dry run, nothing changed" if dry_run else "copied"
    print(f"sync_wiki: {head}: {src} -> {dest}")
    print(f"  added {len(todo.added)}, updated {len(todo.updated)}, unchanged {len(todo.unchanged)}, "
          f"removed {len(todo.removed)}")
    for word, names in (("add", todo.added), ("update", todo.updated), ("remove", todo.removed)):
        for name in names:
            print(f"  {word}: {name}")
    if not dry_run and (todo.added or todo.updated or todo.removed):
        print(f"next: git -C {dest} status, git -C {dest} diff, then commit and push yourself")
    return OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy docs/wiki into a clone of the GitHub wiki repository.")
    parser.add_argument("dest", type=Path, help="the folder of the wiki clone (git clone …/askdb-analyst.wiki.git)")
    parser.add_argument("--src", type=Path, default=ROOT / "docs" / "wiki", help="the pages (default: docs/wiki)")
    parser.add_argument("--dry-run", action="store_true", help="check and report, change nothing")
    args = parser.parse_args(argv)
    try:
        return run(args.dest, args.src, args.dry_run)
    except Refused as exc:
        print(f"sync_wiki: refused: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
