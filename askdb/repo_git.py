"""Repository analytics, git side (design repo-analytics §2.1, §2.4, §3.2 steps 1-5).

Pure functions over a repository folder. Every git call goes through `sources.git` or
`sources.git_stream`; nothing here writes to a remote, and nothing a remote or a commit can
influence ever reaches a command line except through the validated forms below (a branch name
checked by `valid_branch`, a 40-hex hash, or the text after `--`). Revisions go to git on stdin,
and only as hashes."""
from __future__ import annotations

import contextlib
import datetime as dt
import os
import re
from pathlib import Path
from typing import Callable, Iterator

from . import ingest, sources

HEX40 = sources.HEX40
BATCH = 2000
MAX_FILES = 5000
MAX_BRANCHES = 1000
SUBJECT_MAX = 500
BODY_MAX = 4000
PATH_MAX = 1000
CUT = "…(잘림)"
AUTH = re.compile(r"Authentication failed|could not read Username|Permission denied \(publickey|returned error: 40[13]"
                  r"|HTTP 40[13]|\b40[13] (?:Unauthorized|Forbidden)|terminal prompts disabled", re.I)
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ANGLE_MAIL = re.compile(r"<[^<>\s]+@[^<>\s]+>")
BARE_MAIL = re.compile(r"[^\s<>()@]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")
MASKED = "(이메일 가림)"


def mask_emails(value: str) -> str:
    """Every address-like token of `value` masked: user@host.tld, <user@host> and user@localhost."""
    for pattern in (ANGLE_MAIL, MAIL, BARE_MAIL):
        value = pattern.sub(MASKED, value)
    return value

# Nothing that makes git write somewhere, run a program or read other settings.
FORBIDDEN = ("--output", "--upload-pack", "--receive-pack", "--exec", "--config")

LANGUAGES: dict[str, str] = {
    ".py": "Python", ".pyi": "Python", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".sql": "SQL", ".md": "Markdown", ".go": "Go",
    ".rs": "Rust", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++",
    ".hh": "C++", ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".scala": "Scala",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".bat": "Batch", ".ps1": "PowerShell",
    ".yml": "YAML", ".yaml": "YAML", ".json": "JSON", ".xml": "XML", ".html": "HTML",
    ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".less": "Less", ".vue": "Vue",
    ".svelte": "Svelte", ".dart": "Dart", ".r": "R", ".ipynb": "Jupyter", ".gradle": "Gradle",
    ".properties": "Properties", ".toml": "TOML", ".ini": "INI", ".cfg": "INI",
    ".txt": "텍스트", ".csv": "CSV", ".lua": "Lua", ".pl": "Perl", ".m": "Objective-C",
    ".groovy": "Groovy", ".tf": "Terraform", ".proto": "Protocol Buffers", ".rst": "reStructuredText",
    ".vb": "Visual Basic", ".jsp": "JSP", ".ex": "Elixir", ".exs": "Elixir", ".hs": "Haskell",
    ".sol": "Solidity", ".dockerfile": "Dockerfile",
}
NAMES = {"Dockerfile": "Dockerfile", "Makefile": "Makefile", "Jenkinsfile": "Groovy",
         "CMakeLists.txt": "CMake", "Gemfile": "Ruby", "Rakefile": "Ruby", "Vagrantfile": "Ruby"}
OTHER = "기타"

CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all but \n and \t
ANY_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def path_parts(path: str) -> tuple[str, str, str, str]:
    """(folder, top_folder, ext, language) of a path; "" where there is none."""
    folder, _, name = path.rpartition("/")
    top = folder.split("/", 1)[0]
    ext = os.path.splitext(name)[1].lower()
    return folder, top, ext, NAMES.get(name) or LANGUAGES.get(ext, OTHER)


def clean(text: str, cap: int) -> str:
    """Text from a commit: control characters removed (not \\n, \\t), secrets redacted, capped."""
    text = ingest.redact(CONTROL.sub("", text))[0]
    return text if len(text) <= cap else text[:cap - len(CUT)] + CUT


def clean_name(name: str) -> str:
    """A branch name for display: no control characters, at most 200 characters."""
    return ANY_CONTROL.sub("", name)[:200]


def git_calls_ok(args: list[str]) -> bool:
    """No forbidden option anywhere and no `-c` after the sub-command."""
    return not any(a.startswith(FORBIDDEN) for a in args) and "-c" not in args[1:]


def _checked(args: list[str]) -> list[str]:
    if not git_calls_ok(args):
        raise RuntimeError(f"허용하지 않는 git 인자: {args[0]}")
    return args


def _git(args: list[str], cwd: Path | None = None, timeout: float = 600, input: bytes | None = None) -> str:
    return sources.git(_checked(args), cwd=cwd, timeout=timeout, **({} if input is None else {"input": input}))


def _stream(args: list[str], cwd: Path | None, input: bytes | None = None, **kwargs) -> Iterator[bytes]:
    return sources.git_stream(_checked(args), cwd, **({} if input is None else {"input": input}), **kwargs)


def _hash_lines(values: list[str], prefix: str = "") -> list[str]:
    """Every value must be a 40-hex hash: nothing else ever goes to git's stdin."""
    for value in values:
        if not isinstance(value, str) or not HEX40.fullmatch(value):
            raise ValueError("커밋은 40자리 해시여야 합니다.")
    return [prefix + v for v in values]


# --- remote ---------------------------------------------------------------------------------------

def default_branch(url: str) -> str | None:
    """The remote's HEAD branch, or None when it is detached or unknown."""
    out = _git(["ls-remote", "--symref", "--", url, "HEAD"], timeout=30)
    first = out.split("\n", 1)[0]
    found = re.match(r"ref: refs/heads/(.+?)\tHEAD$", first)
    return found[1] if found else None


def remote_heads(url: str, names: list[str] | None = None) -> dict[str, str]:
    """{branch: sha} of the remote; `names` filters here, never on the command line."""
    out = _git(["ls-remote", "--heads", "--", url], timeout=30)
    found = {}
    for line in out.split("\n"):
        sha, _, ref = line.partition("\t")
        if HEX40.fullmatch(sha) and ref.startswith("refs/heads/"):
            found[ref.removeprefix("refs/heads/")] = sha
    return found if names is None else {n: found[n] for n in names if n in found}


def valid_branch(name: str) -> bool:
    """The rule `sources.fetch_branch` applies to a branch name that goes on a command line."""
    return not (not sources.BRANCH.fullmatch(name) or any(part in name for part in ("..", "//", "@{"))
                or name.endswith(("/", ".", ".lock")))


def fetch_args(root: Path, settings: dict, names: list[str] | None) -> list[str]:
    """The `fetch` argument list. Pure: names are validated, history options rebuilt from values."""
    history = settings.get("history", "all")
    if history == "all":
        extra = ["--unshallow"] if (root / ".git" / "shallow").is_file() else []
    elif isinstance(history, dict) and "last" in history:
        last = history["last"]
        if type(last) is not int or last < 1:
            raise ValueError("history.last 는 1 이상의 정수입니다")
        extra = ["--depth", str(last)]
    elif isinstance(history, dict) and "since" in history:
        since = str(history["since"])
        try:
            if not DATE.fullmatch(since):
                raise ValueError
            dt.date.fromisoformat(since)
        except ValueError:
            raise ValueError("history.since 는 YYYY-MM-DD 형식의 날짜입니다") from None
        extra = [f"--shallow-since={since}"]
    else:
        raise ValueError("history 는 all, {last: N}, {since: 날짜} 중 하나입니다")
    if names is None:
        refspecs = ["+refs/heads/*:refs/remotes/origin/*"]
    else:
        bad = [n for n in names if not valid_branch(n)]
        if bad:
            raise ValueError("브랜치 이름이 올바르지 않습니다.")
        refspecs = [f"+refs/heads/{n}:refs/remotes/origin/{n}" for n in names]
    tags = bool(settings.get("tags"))
    return ["fetch", *([] if tags else ["--no-tags"]), "--no-recurse-submodules", "--prune", "--progress",
            *extra, "origin", *refspecs, *(["+refs/tags/*:refs/tags/*"] if tags else [])]


def fetch_all(root: Path, settings: dict, names: list[str] | None = None, progress=None, check=None,
              stall: float = 300, limit: float = 6 * 3600) -> None:
    """Fetch into askdb's own clone. A `--shallow-since` newer than every commit fails here
    ("no commits selected for shallow requests"); the caller words that."""
    args = fetch_args(root, settings, names)
    for _ in _stream(args, root, progress=progress, check=check, stall=stall, limit=limit):
        pass


# --- local refs -----------------------------------------------------------------------------------

def heads(root: Path, names: list[str] | None = None) -> tuple[dict[str, tuple[str, int]], int]:
    """({branch: (sha, committer unix time)}, branches seen) from the clone's remote-tracking refs,
    the newest MAX_BRANCHES kept. One more ref than the cap is read so that "more than the cap" shows
    (the slot `origin/HEAD` takes is allowed for)."""
    out = _git(["for-each-ref", "--sort=-committerdate", f"--count={MAX_BRANCHES + 2}",
                "--format=%(objectname)%00%(committerdate:unix)%00%(refname)", "refs/remotes/origin"],
               cwd=root, timeout=60)
    found: dict[str, tuple[str, int]] = {}
    seen = 0
    for line in out.split("\n"):
        sha, _, rest = line.partition("\0")
        stamp, _, ref = rest.partition("\0")
        branch = ref.removeprefix("refs/remotes/origin/")
        if not HEX40.fullmatch(sha) or branch == ref or branch == "HEAD":
            continue
        seen += 1
        if seen <= MAX_BRANCHES and (names is None or branch in names):
            found[branch] = (sha, int(stamp) if stamp.isdigit() else 0)
    return found, seen


def is_ancestor(root: Path, old: str, new: str) -> bool | None:
    """True when `old` is reachable from `new`; None when `old` is not in the clone."""
    _hash_lines([old, new])
    try:
        out = _git(["log", "-1", "--format=%H", old, "--not", new, "--"], cwd=root, timeout=60)
    except sources.GitMissing:
        raise
    except RuntimeError:
        return None
    return not out.strip()


def classify(root: Path, stored: dict[str, str], current: dict[str, str]) -> dict[str, str]:
    """created / same / advanced / rewritten / deleted for every branch of either side."""
    result = {}
    for branch, sha in current.items():
        old = stored.get(branch)
        if old is None:
            result[branch] = "created"
        elif old == sha:
            result[branch] = "same"
        else:
            result[branch] = "advanced" if is_ancestor(root, old, sha) else "rewritten"
    for branch in stored:
        if branch not in current:
            result[branch] = "deleted"
    return result


def new_hashes(root: Path, heads: list[str], exclude: list[str], check=None) -> list[str]:
    """Commits reachable from `heads` but not from `exclude`, parents first. Only hashes go to
    stdin. Every excluded hash must exist in the clone (git fails on an unknown one): the caller
    passes only watermarks it has verified."""
    lines = _hash_lines(heads) + _hash_lines(exclude, "^")
    if not heads:
        return []
    found: dict[str, None] = {}
    rest = b""
    stream = _stream(["log", "--format=%H", "--topo-order", "--reverse", "--stdin"], root,
                     input=("\n".join(lines) + "\n").encode(), check=check)
    with contextlib.closing(stream):
        for chunk in stream:
            *done, rest = (rest + chunk).split(b"\n")
            for line in done:
                if HEX40.fullmatch(text := line.decode("ascii", "replace")):
                    found[text] = None
    if HEX40.fullmatch(text := rest.decode("ascii", "replace")):
        found[text] = None
    return list(found)


def shallow_set(root: Path) -> set[str]:
    """The boundary commits of a shallow clone (`.git/shallow`)."""
    try:
        text = (root / ".git" / "shallow").read_text("ascii", "replace")
    except OSError:
        return set()
    return {line for line in text.split() if HEX40.fullmatch(line)}


# --- commit records -------------------------------------------------------------------------------

FORMAT = "--format=%x1e%H%x1f%P%x1f%aN%x1f%aE%x1f%cN%x1f%cE%x1f%ad%x1f%cd%x1f%s%x1f%b%x1f"
LOG = ["log", "--no-walk=unsorted", "--stdin", "-z", "--no-abbrev", "--no-ext-diff", "--no-textconv",
       "--use-mailmap", "--date=raw", FORMAT]
EPOCH = dt.datetime(1970, 1, 1)


def split_records(chunks: Iterator[bytes], expected: list[str]) -> Iterator[tuple[str, bytes]]:
    """(hash, bytes after its marker) per commit. The order is known, so a record ends exactly at
    `\\x1e<next expected hash>\\x1f`; a bare \\x1e inside a message splits nothing. At most one record
    plus one chunk is held."""
    markers = [b"\x1e" + h.encode() + b"\x1f" for h in expected]
    buf, index, scan = bytearray(), -1, 0
    for chunk in chunks:
        buf += chunk
        while expected:
            if index < 0:
                if len(buf) < len(markers[0]):
                    break
                if not buf.startswith(markers[0]):
                    raise RuntimeError("git log 출력을 해석하지 못했습니다")
                index, scan = 0, len(markers[0])
            if index + 1 >= len(markers):
                break
            nxt = markers[index + 1]
            pos = buf.find(nxt, scan)
            if pos < 0:
                scan = max(scan, len(buf) - len(nxt) + 1)
                break
            yield expected[index], bytes(buf[len(markers[index]):pos])
            del buf[:pos]
            index, scan = index + 1, len(nxt)
    if expected:
        if index != len(expected) - 1:
            raise RuntimeError("git log 가 일부 커밋을 돌려주지 않았습니다")
        yield expected[index], bytes(buf[len(markers[index]):])


def moment(stamp: str) -> tuple[dt.datetime, dt.datetime]:
    """(UTC, wall clock) of git's raw date `<epoch> <+hhmm>`; both naive."""
    epoch, _, zone = stamp.partition(" ")
    try:
        utc = EPOCH + dt.timedelta(seconds=int(epoch))
        sign = -1 if zone.startswith("-") else 1
        offset = dt.timedelta(hours=int(zone[1:3]), minutes=int(zone[3:5])) * sign if len(zone) == 5 else dt.timedelta()
        return utc, utc + offset
    except (ValueError, OverflowError):
        return EPOCH, EPOCH


def entries(trailer: bytes, numstat: bool) -> list[tuple]:
    """(status, path, old_path, additions, deletions) per changed file of one record's tail:
    raw entries first, then (if present) the numstat entries in the same order."""
    if trailer.startswith(b"\n"):
        trailer = trailer[1:]
    tokens = trailer.split(b"\0")
    while tokens and not tokens[-1]:
        tokens.pop()
    raws, i = [], 0
    while i < len(tokens) and tokens[i].startswith(b":"):
        status = tokens[i].split()[-1].decode("ascii", "replace")
        count = 2 if status[:1] in ("R", "C") else 1
        paths = [t.decode("utf-8", "replace") for t in tokens[i + 1:i + 1 + count]]
        if len(paths) != count:
            raise RuntimeError("git log 출력을 해석하지 못했습니다")
        raws.append((status[:1], paths))
        i += 1 + count
    counts = []
    while numstat and i < len(tokens):
        added, _, rest = tokens[i].partition(b"\t")
        deleted, _, path = rest.partition(b"\t")
        if path:
            names, i = [path.decode("utf-8", "replace")], i + 1
        else:
            names, i = [t.decode("utf-8", "replace") for t in tokens[i + 1:i + 3]], i + 3
        counts.append((added, deleted, names))
    if numstat and len(counts) != len(raws):
        raise RuntimeError("git log 출력을 해석하지 못했습니다")
    result = []
    for n, (change, paths) in enumerate(raws):
        if numstat:
            added, deleted, names = counts[n]
            if names[-1] != paths[-1]:
                raise RuntimeError("git log 출력을 해석하지 못했습니다")
            binary = added == b"-"
            plus = None if binary else int(added)
            minus = None if binary else int(deleted)
        else:
            plus = minus = None
        result.append((change, paths[-1], paths[0] if len(paths) == 2 else None, plus, minus))
    return result


def file_row(entry: tuple, numstat: bool) -> dict:
    change, path, old, plus, minus = entry
    path = path[:PATH_MAX]
    folder, top, ext, language = path_parts(path)
    return {"path": path, "old_path": old[:PATH_MAX] if old else None, "change": change,
            "additions": plus, "deletions": minus, "is_binary": numstat and plus is None,
            "folder": folder, "top_folder": top, "ext": ext, "language": language}


def keyed(prefix: str, values: dict) -> dict:
    """The store's identity fields under `author_` / `committer_` (given with or without prefix)."""
    return {prefix + k.removeprefix("author_").removeprefix("committer_"): v for k, v in values.items()}


def parse_record(sha: str, record: bytes, shallow: set[str], ident: Callable, numstat: bool,
                 strip_emails: bool = False) -> dict:
    """One commit dict from the bytes after its marker. `strip_emails`: no address stays in the
    names, the subject or the body."""
    head = record.split(b"\x1f", 7)
    if len(head) != 8:
        raise RuntimeError("git log 출력을 해석하지 못했습니다")
    parents, a_name, a_mail, c_name, c_mail, a_date, c_date = (
        p.decode("utf-8", "replace") for p in head[:7])
    # The message ends at the first \x1f\x00 (a message holds no NUL): a \x1f inside it is harmless.
    end = head[7].find(b"\x1f\x00")
    if end < 0:
        raise RuntimeError("git log 출력을 해석하지 못했습니다")
    subject, _, body = head[7][:end].decode("utf-8", "replace").partition("\x1f")
    parent_list = parents.split()
    merge, boundary = len(parent_list) >= 2, sha in shallow
    authored, _ = moment(a_date)
    committed, local = moment(c_date)
    def text(value: str, cap: int) -> str:
        value = clean(value, cap)
        return mask_emails(value) if strip_emails else value

    row = {"commit_sha": sha, "parents": parent_list, "is_merge": merge, "is_boundary": boundary,
           "author": text(a_name, 200), "committer": text(c_name, 200),
           **keyed("author_", ident(a_name, a_mail)), **keyed("committer_", ident(c_name, c_mail)),
           "authored_at": authored, "committed_at": committed, "committed_local": local,
           "subject": text(subject, SUBJECT_MAX), "body": text(body, BODY_MAX).strip(),
           "files_changed": None, "additions": None, "deletions": None, "files_truncated": False,
           "files": []}
    if merge or boundary:
        return row
    found = entries(head[7][end + 2:], numstat)
    row["files_changed"] = len(found)
    if numstat:
        row["additions"] = sum(e[3] or 0 for e in found)
        row["deletions"] = sum(e[4] or 0 for e in found)
    row["files_truncated"] = len(found) > MAX_FILES
    row["files"] = [file_row(e, numstat) for e in found[:MAX_FILES]]
    return row


def partial_clone(root: Path) -> bool:
    """True when this clone left blobs on the server (a filter was used)."""
    try:
        text = (root / ".git" / "config").read_text("utf-8", "replace").lower()
    except OSError:
        return False
    return "promisor" in text or "partialclonefilter" in text


def read_commits(root: Path, hashes: list[str], shallow: set[str], ident: Callable,
                 check=None, strip_emails: bool = False) -> Iterator[dict]:
    """Commit dicts in the order of `hashes`, read in batches of BATCH as a stream.

    `ident(name, email)` returns the identity fields to store (`id`, `domain`, `email`, with or
    without the `author_` prefix); this module never keeps an address. Hashes are validated and
    deduplicated before any git call."""
    unique = list(dict.fromkeys(_hash_lines(hashes)))
    return _commits(root, unique, shallow, ident, check, strip_emails)


def _commits(root: Path, hashes: list[str], shallow: set[str], ident: Callable, check,
             strip_emails: bool = False) -> Iterator[dict]:
    for start in range(0, len(hashes), BATCH):
        batch = hashes[start:start + BATCH]
        done = 0
        try:
            for row in _batch(root, batch, shallow, ident, check, True, strip_emails):
                done += 1
                yield row
        except sources.GitMissing:
            raise
        except RuntimeError as first:
            if not partial_clone(root):
                raise
            # Blobs are not here (and are never fetched): file names and statuses, no line counts.
            try:
                yield from _batch(root, batch[done:], shallow, ident, check, False, strip_emails)
            except RuntimeError:
                raise first from None


def _batch(root: Path, batch: list[str], shallow: set[str], ident: Callable, check,
           numstat: bool, strip_emails: bool = False) -> Iterator[dict]:
    if not batch:
        return
    args = [*LOG, *(["--raw", "--numstat", "-M"] if numstat else ["--raw"])]
    stream = _stream(args, root, input=("\n".join(batch) + "\n").encode(), check=check)
    with contextlib.closing(stream):
        for sha, record in split_records(stream, batch):
            yield parse_record(sha, record, shallow, ident, numstat, strip_emails)


# --- trees and blobs (R2) -------------------------------------------------------------------------

BLOB_READ_MAX = 1_000_000  # larger blobs are never sent to git: bytes only
BINARY_SCAN = 8192
LFS_HEAD = b"version https://git-lfs.github.com/spec/v1"
LFS_MAX = 1024
MODES = {"100644": "file", "100755": "exec", "120000": "link", "160000": "submodule"}


def tree(root: Path, sha: str, check=None) -> Iterator[tuple[str, str, int | None, str]]:
    """(mode word, blob_sha, size, path) of every file of the tree at commit `sha`
    (`ls-tree -r -l -z`). A submodule's blob_sha is its commit and its size None. The path is text
    only: cut at PATH_MAX and never used to open anything. Parsed as a stream on NUL."""
    _hash_lines([sha])
    return _tree(root, sha, check)


def _tree(root: Path, sha: str, check) -> Iterator[tuple[str, str, int | None, str]]:
    stream = _stream(["ls-tree", "-r", "-l", "-z", sha], root, check=check)
    rest = b""
    with contextlib.closing(stream):
        for chunk in stream:
            *records, rest = (rest + chunk).split(b"\0")
            for record in records:
                found = _tree_entry(record)
                if found:
                    yield found
    if rest:
        raise RuntimeError("git ls-tree 출력을 해석하지 못했습니다")


def _tree_entry(record: bytes) -> tuple[str, str, int | None, str] | None:
    head, tab, path = record.partition(b"\t")
    fields = head.split()
    if not tab or len(fields) != 4:
        raise RuntimeError("git ls-tree 출력을 해석하지 못했습니다")
    mode, kind, blob, size = (f.decode("ascii", "replace") for f in fields)
    if kind not in ("blob", "commit") or not HEX40.fullmatch(blob):
        return None
    return (MODES.get(mode, "file"), blob, int(size) if size.isdigit() else None,
            path.decode("utf-8", "replace")[:PATH_MAX])


def blobs(root: Path, items: list[tuple[str, int]], check=None) -> Iterator[dict]:
    """{blob_sha, bytes, lines, is_binary, is_lfs_pointer} per distinct blob of `items`
    ((blob_sha, size from ls-tree)). Blobs over BLOB_READ_MAX are not sent to git (bytes only,
    lines NULL). The rest go through one `cat-file --batch`, hashes on stdin, and are counted as
    they stream by: no content is kept or written. A hash git does not have is skipped."""
    sizes: dict[str, int] = {}
    for sha, size in items:
        _hash_lines([sha])
        sizes.setdefault(sha, int(size))
    return _blobs(root, sizes, check)


def _blobs(root: Path, sizes: dict[str, int], check) -> Iterator[dict]:
    wanted = []
    for sha, size in sizes.items():
        if size > BLOB_READ_MAX:
            yield {"blob_sha": sha, "bytes": size, "lines": None, "is_binary": False, "is_lfs_pointer": False}
        else:
            wanted.append(sha)
    if not wanted:
        return
    stream = _stream(["cat-file", "--batch"], root, input=("\n".join(wanted) + "\n").encode(), check=check)
    buf, cur = bytearray(), None
    broken = "git cat-file 출력을 해석하지 못했습니다"
    with contextlib.closing(stream):
        for chunk in stream:
            buf += chunk
            while True:
                if cur is None:
                    end = buf.find(b"\n")
                    if end < 0:
                        if len(buf) > 200:
                            raise RuntimeError(broken)
                        break
                    parts = bytes(buf[:end]).split(b" ")
                    del buf[:end + 1]
                    if len(parts) == 2 and parts[1] == b"missing":
                        continue
                    sha = parts[0].decode("ascii", "replace")
                    if len(parts) != 3 or parts[1] != b"blob" or not parts[2].isdigit() or sha not in sizes:
                        raise RuntimeError(broken)
                    cur = {"sha": sha, "size": int(parts[2]), "left": int(parts[2]), "seen": 0, "lines": 0,
                           "nul": False, "last": None, "head": bytearray()}
                if cur["left"] > 0:
                    if not buf:
                        break
                    part = bytes(buf[:cur["left"]])
                    del buf[:len(part)]
                    _count(cur, part)
                    if cur["left"] > 0:
                        break
                if not buf:
                    break
                if buf[0] != 0x0A:
                    raise RuntimeError(broken)
                del buf[:1]
                yield _counted(cur)
                cur = None
    if cur is not None or buf:
        raise RuntimeError(broken)


def _count(cur: dict, part: bytes) -> None:
    if cur["seen"] < BINARY_SCAN and b"\0" in part[:BINARY_SCAN - cur["seen"]]:
        cur["nul"] = True
    if len(cur["head"]) < len(LFS_HEAD):
        cur["head"] += part[:len(LFS_HEAD) - len(cur["head"])]
    cur["lines"] += part.count(b"\n")
    cur["last"] = part[-1]
    cur["seen"] += len(part)
    cur["left"] -= len(part)


def _counted(cur: dict) -> dict:
    binary = cur["nul"]
    lines = None if binary else cur["lines"] + (1 if cur["size"] and cur["last"] != 0x0A else 0)
    return {"blob_sha": cur["sha"], "bytes": cur["size"], "lines": lines, "is_binary": binary,
            "is_lfs_pointer": cur["size"] < LFS_MAX and bytes(cur["head"]) == LFS_HEAD}
