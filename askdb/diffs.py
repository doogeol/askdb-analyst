"""Comparisons as unified diff text (design 0.7 §5.2).

Two texts (registered files, pasted text) are compared with `difflib`; two revisions with
`git diff` through `sources`. Whatever leaves this module is redacted, and files that ingest
would not load are listed but never shown.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from . import diffcache, files, sources
from .config import Project
from .ingest import BARE_SECRETS, SECRET_FILES, SECRET_PATTERNS, SKIP_DIRS, matches, redact

MAX_LINES = 20_000  # of one side, or of added and deleted lines of one git patch
MAX_PAIRS = 25_000_000  # differing lines of one side times the other's, beyond which none are matched
MAX_PATCH = 2_000_000  # characters of one patch
ALL = 1_000_000_000  # "all" lines of context
TOO_DIFFERENT = "차이가 커서 줄을 맞추지 않고 표시합니다"
BINARY = "바이너리 파일은 내용을 보여 주지 않습니다"
SECRET_REASON, EXCLUDED_REASON = "비밀값 파일", "자료에서 제외한 경로"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # what a first commit is compared with
# What can be part of a key whose first or last line is outside the hunk.
KEY_LIKE = re.compile(r"PRIVATE KEY|[A-Za-z0-9+/]{48}")
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
# Never legal in a ref name, or never needed in one; a hash can be given instead.
NOT_A_REV = re.compile(r"^-|[\x00-\x20\x7f;|&$<>'\"`\\~^:?*\[]|\.\.|@\{")


class DiffError(Exception):
    def __init__(self, status: int, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.status, self.code = status, code


def span(before: int, length: int) -> str:
    """One side of a hunk header, as git and difflib write it."""
    return f"{before + 1}" if length == 1 else f"{before + 1 if length else before},{length}"


def cut(text: str, limit: int | None = None) -> tuple[str, bool]:
    """At most `limit` characters, ending with a whole line; and whether something was left out."""
    limit = MAX_PATCH if limit is None else limit
    if len(text) <= limit:
        return text, False
    end = text.rfind("\n", 0, limit + 1)
    return text[:end if end > 0 else limit], True


# --- two texts ------------------------------------------------------------------------------------

def unified(a: str, b: str, a_name: str, b_name: str, context: int | str = 3,
            project: Project | None = None) -> dict:
    """{"text", "note", "truncated", "added", "deleted"} of two texts, both redacted first."""
    if project is None:
        return unified_of(a, b, a_name, b_name, context)
    key = diffcache.key_of(project.root, "text", diffcache.text_hash(a), diffcache.text_hash(b),
                           a_name, b_name, context)
    kept = diffcache.STORE.get(project, key)
    if kept is None:
        kept = unified_of(a, b, a_name, b_name, context)
        diffcache.STORE.put(project, key, kept)
    return kept


def unified_of(a: str, b: str, a_name: str, b_name: str, context: int | str = 3,
               most_lines: int | None = MAX_LINES) -> dict:
    """`most_lines`: None for no limit on the lines of a side (a wiki note: only what differs is matched,
    and MAX_PAIRS still bounds that)."""
    if most_lines is not None and max(len(a.splitlines()), len(b.splitlines())) > most_lines:
        raise DiffError(413, f"한쪽이 {MAX_LINES:,}줄을 넘어 비교할 수 없습니다.", "too_large")
    a, b = redact(a)[0].splitlines(), redact(b)[0].splitlines()
    n = max(len(a), len(b)) if context == "all" else context
    shortest = min(len(a), len(b))
    head = 0
    while head < shortest and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < shortest - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    rest_a, rest_b = a[head:len(a) - tail], b[head:len(b) - tail]
    skipped, dropped = max(head - n, 0), max(tail - n, 0)  # common lines no hunk can show
    note, body = None, []
    if len(rest_a) * len(rest_b) > MAX_PAIRS:
        note = TOO_DIFFERENT
        before = a[skipped:head]
        after = a[len(a) - tail:len(a) - dropped]
        around = len(before) + len(after)
        body = [f"@@ -{span(skipped, around + len(rest_a))} +{span(skipped, around + len(rest_b))} @@",
                *(" " + line for line in before), *("-" + line for line in rest_a),
                *("+" + line for line in rest_b), *(" " + line for line in after)]
    else:
        found = difflib.unified_diff(a[skipped:len(a) - dropped], b[skipped:len(b) - dropped],
                                     n=n, lineterm="")
        for number, line in enumerate(found):
            if number < 2:  # the "---" and "+++" lines
                continue
            if line.startswith("@@"):  # numbers of the trimmed texts back to those of the whole ones
                line = re.sub(r"([-+])(\d+)", lambda m: f"{m[1]}{int(m[2]) + skipped}", line)
            body.append(line)
    added = sum(line.startswith("+") for line in body)
    deleted = sum(line.startswith("-") for line in body)
    text, truncated = cut("\n".join([f"--- {a_name}", f"+++ {b_name}", *body]) if body else "")
    return {"text": text, "note": note, "truncated": truncated, "added": added, "deleted": deleted}


def file_text(project: Project, source: str, path: str) -> str:
    """A registered file as the warehouse holds it (already redacted)."""
    if not project.warehouse.is_file():
        raise DiffError(409, "먼저 동기화하세요.", "no_warehouse")
    lines: list[str] = []
    while True:
        page = files.read(project, source, path, len(lines) + 1, files.MAX_COUNT)
        if page is None:
            raise DiffError(404, "이 파일은 지금 자료에 없습니다", "not_found")
        if page["lines"] > MAX_LINES:
            raise DiffError(413, f"한쪽이 {MAX_LINES:,}줄을 넘어 비교할 수 없습니다.", "too_large")
        if page["to"] >= page["from"]:
            lines += page["text"].split("\n")
        if not lines or page["to"] >= page["lines"]:
            return "".join(line + "\n" for line in lines)


# --- two revisions --------------------------------------------------------------------------------

def hidden(path: str, source: dict, own: str | None = None) -> str | None:
    """Why a file of a repository may be listed but not shown, by the rules ingest loads by.
    `own` is where askdb's project lies inside the source, if it does."""
    parts = path.split("/")
    name = parts[-1].lower()
    if name in BARE_SECRETS or matches(name, name, SECRET_FILES):
        return SECRET_REASON
    include = source.get("include")
    if (any(p.lower() in SKIP_DIRS or p.lower().startswith(".git") for p in parts)
            or (own and path.startswith(own + "/"))
            or matches(path, parts[-1], source.get("exclude") or [])
            or (include and not matches(path, parts[-1], include))):
        return EXCLUDED_REASON
    return None


def check_rev(rev: str) -> str:
    """Refuse, before git runs at all, what cannot be a ref name or a hash."""
    if not rev or len(rev) > 250 or NOT_A_REV.search(rev):
        raise DiffError(400, "알 수 없는 커밋이나 브랜치입니다.", "bad_rev")
    return rev


KNOWN: set[tuple[str, str]] = set()  # (repository, commit) pairs git has confirmed


def commit_of(root: Path, rev: str) -> str:
    """The 40-hex commit of a listed ref name or of a full hash. Nothing else reaches `git diff`."""
    if rev == EMPTY_TREE:
        return rev
    if (str(root), rev) in KNOWN:  # a full hash names the same commit for good
        return rev
    if not sources.HEX40.fullmatch(check_rev(rev)):
        rev = next((r["sha"] for r in sources.refs(root) if r["name"] == rev), "")
        if not sources.HEX40.fullmatch(rev):
            raise DiffError(400, "알 수 없는 커밋이나 브랜치입니다.", "bad_rev")
    try:  # also: a tag object gives its commit, a tree or blob gives nothing
        found = sources.git(["log", "-1", "--no-ext-diff", "--no-textconv", "--format=%H", rev, "--"],
                            cwd=root, timeout=60).strip()
    except sources.GitMissing:
        raise
    except RuntimeError:
        raise DiffError(400, "이 커밋은 askdb가 받아 둔 범위(최근 2000개)에 없습니다.", "not_in_clone") from None
    if not sources.HEX40.fullmatch(found):
        raise DiffError(400, "알 수 없는 커밋이나 브랜치입니다.", "bad_rev")
    if len(KNOWN) > 4000:
        KNOWN.clear()
    KNOWN.add((str(root), found))
    return found


def redact_keeping_lines(text: str) -> str:
    """`ingest.redact`, except that a replaced block leaves as many lines as it had."""
    for pattern, replacement in SECRET_PATTERNS:
        def replaced(match: re.Match) -> str:
            new = match.expand(replacement)
            return new + "\n" * (match[0].count("\n") - new.count("\n"))

        text = re.sub(pattern, replaced, text, flags=re.ASCII)
    return text


def hunks(patch: str):
    """("head", line) and ("hunk", (old lines before, new lines before, body)) of a git patch."""
    body = None
    for line in patch.removesuffix("\n").split("\n"):
        found = HUNK.match(line)
        if found or line.startswith("diff --git "):
            if body is not None:
                yield "hunk", (old, new, body)
                body = None
        if found:
            old, new = (int(found[at]) - (found[at + 1] != "0") for at in (1, 3))
            body = []
        elif body is None:
            yield "head", line
        elif line[:1] in ("+", "-", " ", "\\"):
            body.append(line)
        elif not line:  # `diff.suppressBlankEmpty`
            body.append(" ")
        elif body:  # a lone "\r" in a line, which reading git's output turned into a break
            body[-1] += " " + line
    if body is not None:
        yield "hunk", (old, new, body)


def clean_patch(patch: str, context: int) -> str:
    """A git patch redacted side by side, without the `+`/`-` column the patterns would trip
    on, and with `context` lines around each change. Hunk headers lose git's function line."""
    out: list[str] = []
    for kind, value in hunks(patch):
        if kind == "head":
            out.append(redact(value)[0])
            continue
        old, new, body = value
        sides = []
        for marks in (" -", " +"):
            text = "\n".join(line[1:] for line in body if line[0] in marks)
            sides.append(iter(redact_keeping_lines(text).split("\n")))
        lines = []
        for line in body:
            mark, rest = line[0], line[1:]
            if mark == "\\":
                lines.append(line)
                continue
            left = next(sides[0]) if mark != "+" else rest
            right = next(sides[1]) if mark != "-" else rest
            lines.append(mark + (right if right != rest else left))
        keep = [False] * len(lines)
        for order in (range(len(lines)), reversed(range(len(lines)))):  # after a change, and before
            since = context + 1
            for at in order:
                since = 0 if lines[at][0] in "+-" else since + 1
                keep[at] = keep[at] or since <= context
        for at, line in enumerate(lines):  # "\ No newline at end of file" goes with its line
            if line[0] == "\\" and at:
                keep[at] = keep[at - 1]
        group: list[str] = []
        start = (old, new)
        for line, wanted in zip([*lines, ""], [*keep, False]):
            if wanted:
                if not group:
                    start = (old, new)
                group.append(line)
            elif group:
                lengths = [sum(x[0] in marks for x in group) for marks in (" -", " +")]
                out += [f"@@ -{span(start[0], lengths[0])} +{span(start[1], lengths[1])} @@", *group]
                group = []
            old += line[:1] in (" ", "-")
            new += line[:1] in (" ", "+")
    return "\n".join(out)


def git_patch(root: Path, a: str, b: str, path: str, context: int | str) -> str:
    """The redacted patch of one file between two commits."""
    n = ALL if context == "all" else context
    raw = sources.patch(root, a, b, path, max(n, 3))
    # A key block is only recognised whole, as it is in the warehouse: where a hunk shows what
    # may be a part of one, the whole file is redacted and the context cut afterwards.
    if n != ALL and any(kind == "hunk" and KEY_LIKE.search("\n".join(value[2])) for kind, value in hunks(raw)):
        raw = sources.patch(root, a, b, path, ALL)
    return clean_patch(raw, n)


def compare_git(root: Path, entry: dict, a_rev: str, b_rev: str, path: str | None,
                context: int | str, own: str | None = None, project: Project | None = None) -> dict:
    """{"files", "patch"}: the files that differ, and with `path` that file's patch. With
    `project`, what was calculated for the same two commits is kept (see `diffcache`)."""
    check_rev(a_rev), check_rev(b_rev)  # both, before the first git call
    a, b = commit_of(root, a_rev), commit_of(root, b_rev)
    store = diffcache.STORE if project is not None else None
    base = (str(root), a, b)
    raw = store.get(project, diffcache.key_of(project.root, "list", *base)) if store else None
    if raw is None:
        raw = sources.changed(root, a, b)
        if store:
            store.put(project, diffcache.key_of(project.root, "list", *base), raw)
    listed = [{**f, "hidden": hidden(f["path"], entry, own)} for f in raw]  # rules may change: never kept
    if path is None:
        return {"files": listed, "patch": None}
    found = next((f for f in listed if f["path"] == path), None)
    if found is None:
        raise DiffError(404, "이 비교에 없는 파일입니다.", "not_found")
    if found["hidden"]:
        raise DiffError(403, f"{found['hidden']}: 내용을 보여 주지 않습니다.", "hidden")
    if found["added"] + found["deleted"] > MAX_LINES:
        raise DiffError(413, f"바뀐 줄이 {MAX_LINES:,}줄을 넘어 보여 줄 수 없습니다.", "too_large")
    key = diffcache.key_of(project.root, "patch", *base, path, context) if store else None
    kept = store.get(project, key) if store else None
    if kept is None:
        text, truncated = ("", False) if found["binary"] else cut(git_patch(root, a, b, path, context))
        kept = {"path": path, "text": text, "truncated": truncated, "note": BINARY if found["binary"] else None}
        if store:
            store.put(project, key, kept)
    return {"files": listed, "patch": dict(kept)}
