"""Real code of a git source: history, one commit, a whole file; and what a plain question asks for.

Everything is read from the local repository through `sources.git` (read only). Files that ingest
would not show for being secret or excluded (`diffs.hidden`) are never read; secrets are masked.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from . import diffs, sources, web_diff
from .config import Project
from .ingest import redact

EMPTY_TREE = diffs.EMPTY_TREE
PAGE = 500  # lines of a file at a time
MAX_FILE_BYTES = 5_000_000
LOG_PAGE, MAX_PATHS = 50, 3000
NEVER = "비밀값이거나 자료에서 제외한 파일은 보여 주지 않습니다"


def root_of(project: Project, source: str):
    """(entry, repository, askdb's own folder inside it)."""
    entry, root = web_diff.repository(project, source)
    return entry, root, web_diff.own_of(project, entry, root)


def resolve_rev(root: Path, rev: str, known: list[dict] | None = None) -> str:
    """The commit of a ref name, `HEAD`, a hash or its start, each optionally with `~n` or `^`."""
    rev = (rev or "HEAD").strip()
    found = re.fullmatch(r"(.*?)((?:~\d{0,4}|\^)*)", rev)
    base, up = found[1], sum(int(n or 1) if mark == "~" else 1
                             for mark, n in re.findall(r"([~^])(\d*)", found[2]))
    diffs.check_rev(base)
    if not (base == "HEAD" or re.fullmatch(r"[0-9a-f]{4,40}", base)):
        known = sources.refs(root) if known is None else known
        listed = {r["name"]: r["sha"] for r in known}
        base = listed.get(base) or listed.get(f"origin/{base}")
        if not base:
            raise diffs.DiffError(404, f"‘{rev}’ 브랜치나 커밋을 찾지 못했습니다", "no_branch")
    try:
        sha = sources.git(["log", "-1", "--no-ext-diff", "--no-textconv", "--format=%H",
                           f"{base}~{up}" if up else base, "--"], cwd=root, timeout=60).strip()
    except sources.GitMissing:
        raise
    except RuntimeError:
        sha = ""
    if not sources.HEX40.fullmatch(sha):
        raise diffs.DiffError(404, f"‘{rev}’ 커밋은 askdb가 받아 둔 범위에 없습니다", "not_in_clone")
    return sha


def log(project: Project, source: str, rev: str = "", path: str = "", skip: int = 0) -> dict:
    """The commits of a branch, or of one file (following renames), newest first."""
    entry, root, own = root_of(project, source)
    if path:
        refuse_hidden(entry, path, own)
    sha = resolve_rev(root, rev)
    out = sources.git(["log", "--no-ext-diff", "--no-textconv", f"--max-count={LOG_PAGE + 1}", f"--skip={int(skip)}",
                       "--format=%x01%H%x00%P%x00%an%x00%cI%x00%s", *(["--follow", "--name-status"] if path else []),
                       sha, "--", *([path] if path else [])], cwd=root, timeout=60)
    commits = []
    for block in out.split("\x01")[1:]:
        head, *rest = block.split("\n")
        full, parents, author, at, subject = head.split("\0", 4)
        item = {"sha": full, "author": redact(author)[0], "at": at, "subject": redact(subject)[0],
                "merge": len(parents.split()) > 1}
        for line in rest:  # the name the file had in that commit
            if "\t" in line:
                item["path"] = line.split("\t")[-1]
        commits.append(item)
    return {"kind": "log", "source": source, "rev": rev, "path": path, "skip": int(skip),
            "commits": commits[:LOG_PAGE], "more": len(commits) > LOG_PAGE,
            "shallow": (root / ".git" / "shallow").is_file()}


def parent_of(root: Path, sha: str) -> tuple[str, str]:
    """(what to compare a commit with, what to say about it)."""
    parents = sources.git(["log", "-1", "--no-ext-diff", "--no-textconv", "--format=%P", sha, "--"],
                          cwd=root, timeout=60).split()
    if parents:
        return parents[0], "병합 커밋입니다. 첫 번째 부모와 비교합니다." if len(parents) > 1 else ""
    shallow = root / ".git" / "shallow"
    if shallow.is_file() and sha in shallow.read_text(encoding="utf-8", errors="replace").split():
        raise diffs.DiffError(409, "받아 둔 범위의 가장 오래된 커밋이라 이전 내용이 없어 변경을 보여 줄 수 없습니다",
                              "not_in_clone")
    return EMPTY_TREE, "첫 커밋입니다. 모든 줄이 추가로 보입니다."


def paths(root: Path, sha: str) -> list[str]:
    out = sources.git(["ls-tree", "-r", "-z", "--name-only", "--full-tree", sha], cwd=root, timeout=60)
    return [p for p in out.split("\0") if p]


def refuse_hidden(entry: dict, path: str, own: str | None) -> None:
    reason = diffs.hidden(path, entry, own)
    if reason:
        raise diffs.DiffError(403, f"{reason}: {NEVER}", "hidden")


def code(project: Project, source: str, path: str, rev: str = "", start: int = 1) -> dict:
    """`PAGE` lines of a file as committed at `rev`, whether or not it was indexed."""
    entry, root, own = root_of(project, source)
    refuse_hidden(entry, path, own)
    sha = resolve_rev(root, rev)
    found = sources.git(["ls-tree", "-z", "--full-tree", sha, "--", path], cwd=root, timeout=60).split("\0")[0]
    meta, _, name = found.partition("\t")
    if name != path or meta.split()[1] != "blob":
        raise diffs.DiffError(404, f"{rev or 'HEAD'} 에 이 파일이 없습니다: {path}", "not_found")
    mode, _, oid = meta.split()
    if mode == "120000":
        raise diffs.DiffError(403, "심볼릭 링크는 내용을 보여 주지 않습니다", "hidden")
    try:
        size = int(sources.git(["cat-file", "-s", oid], cwd=root, timeout=60))
        if size > MAX_FILE_BYTES:
            raise diffs.DiffError(413, f"파일이 {size / 1_000_000:.1f}MB 라 보여 주지 않습니다"
                                       f"(한 파일 {MAX_FILE_BYTES // 1_000_000}MB까지)", "too_large")
        text = sources.git(["cat-file", "blob", oid], cwd=root, timeout=60)
    except RuntimeError as exc:
        if isinstance(exc, sources.GitMissing):
            raise
        raise diffs.DiffError(404, "이 파일의 내용은 받아 둔 저장소에 없습니다", "not_in_clone") from None
    if "\0" in text or text.count("�") > max(20, len(text) // 100):
        raise diffs.DiffError(415, diffs.BINARY, "binary")
    lines = redact(text, keep_lines=True)[0].split("\n")
    if len(lines) > 1 and not lines[-1]:
        lines.pop()
    start = max(1, min(int(start), len(lines)))
    shown = lines[start - 1:start - 1 + PAGE]
    return {"kind": "code", "source": source, "path": path, "rev": rev, "sha": sha, "from": start,
            "to": start + len(shown) - 1, "total": len(lines), "bytes": size, "page": PAGE,
            "text": "\n".join(shown)}


# --- what a plain question asks for ---------------------------------------------------------------

GIT_WORD = re.compile(r"(?i)커밋|브랜치|깃|(?<![a-z])(?:git|commits?|branch(?:es)?|diff)(?![a-z])|디프")
HISTORY = re.compile(r"(?i)히스토리|이력|내역|로그|기록|(?<![a-z])(?:history|log)(?![a-z])|커밋.{0,6}(?:목록|들|리스트)")
CHANGE = re.compile(r"(?i)(?<![a-z])diff(?![a-z])|디프|차이|비교|바뀐|바뀌|바꾼|바꿨|달라|변경|수정|고친|고쳤|changes?(?![a-z])")
CONTENT = re.compile(r"(?i)코드|내용|소스|전체|원문|파일|(?<![a-z])(?:code|source|content|file)(?![a-z])")
SEE = re.compile(r"(?i)보여|보고|볼래|열어|띄워|출력|알려|(?<![a-z])(?:show|open|print|cat)(?![a-z])")
LAST = re.compile(r"(?i)(?:마지막|최근|최신|직전|방금|last|latest).{0,10}(?:커밋|commit)")
FILENAME = re.compile(r"[\w.-]*[\w-]\.[A-Za-z][A-Za-z0-9]{0,7}(?![A-Za-z0-9])", re.ASCII)
WORD = re.compile(r"[\w./@~^-]{2,200}", re.ASCII)


def asks(question: str) -> bool:
    """Whether the question can be about code of a repository. No git is run."""
    q = question or ""
    return bool(GIT_WORD.search(q) or (FILENAME.search(q) and (HISTORY.search(q) or CHANGE.search(q)
                                                                or CONTENT.search(q) or SEE.search(q))))


def words(question: str) -> list[str]:
    found = []
    for word in WORD.findall(re.sub(r"\.{2,}", " ", unicodedata.normalize("NFC", question))):
        word = word.strip(".,;:-/")
        if len(word) >= 2 and word not in found:
            found.append(word)
    return found[:40]


def look(project: Project, entry: dict, question: str, tokens: list[str]) -> dict | None:
    """What of one repository the question names."""
    root = sources.git_root(project, entry)
    if root is None:
        return None
    known = sources.refs(root)
    listed = {r["name"] for r in known}
    refs = []
    for token in tokens:
        name = token if token in listed else f"origin/{token}" if f"origin/{token}" in listed else None
        base = re.sub(r"(?:~\d*|\^)+$", "", token)
        if not name and (base == "HEAD" and base != token or base != token and base in listed):
            name = token
        if not name and re.fullmatch(r"(?=.*\d)[0-9a-f]{7,40}(?:~\d*|\^)*", token):
            try:
                resolve_rev(root, token, known)
                name = token
            except diffs.DiffError:
                pass
        if name and name not in refs:
            refs.append(name)
    files, missing = [], []
    named = [t for t in tokens if t not in refs and (FILENAME.search(t) or "/" in t)]
    if named:
        try:
            every = paths(root, resolve_rev(root, next(iter(refs), "HEAD"), known))
        except diffs.DiffError:
            every = []
        for token in named:
            hits = [p for p in every if p == token] or [p for p in every if p.endswith("/" + token)]
            if not hits:  # a file since deleted or renamed still has a history
                try:
                    if sources.git(["log", "-1", "--no-ext-diff", "--no-textconv", "--format=%H", "HEAD", "--",
                                    token], cwd=root, timeout=60).strip():
                        hits = [token]
                except RuntimeError:
                    pass
            files += [p for p in hits[:3] if p not in files]
            missing += [] if hits else [token]
    return {"name": entry["name"], "refs": refs, "files": files[:3], "missing": missing,
            "default": next((n for n in ("main", "master", "origin/main", "origin/master") if n in listed), None)}


def recognise(project: Project, question: str) -> list[tuple]:
    """Views the question plainly asks for: ("diff", source, a, b, path), ("commit", source, rev, path),
    ("log", source, rev, path), ("code", source, rev, path). Nothing when it is not about a repository."""
    if not (asks(question) or CHANGE.search(question) and len(WORD.findall(question)) >= 2):  # two names
        return []
    tokens = words(question)
    found = []
    for entry in project.load()["sources"]:
        try:
            one = look(project, entry, question, [t for t in tokens if t != entry["name"]])
        except RuntimeError:
            continue
        if one:
            one["said"] = entry["name"] in question
            found.append(one)
    if not found:
        return []
    best = max(found, key=lambda o: (o["said"], len(o["files"]), len(o["refs"])))
    rank = (best["said"], len(best["files"]), len(best["refs"]))
    if sum((o["said"], len(o["files"]), len(o["refs"])) == rank for o in found) > 1:
        return []  # which repository is not certain
    source, refs, files = best["name"], best["refs"], best["files"]
    history, change = HISTORY.search(question), CHANGE.search(question)
    content, see = CONTENT.search(question), SEE.search(question)
    gitword, path = GIT_WORD.search(question), files[0] if files else ""
    commits = [r for r in refs if re.match(r"[0-9a-f]{7}|HEAD[~^]", r)]
    branches = [r for r in refs if r not in commits]
    if len(refs) >= 2 and (change or gitword):
        a, b = refs[:2]
        if b == best["default"]:
            a, b = b, a  # what the other side changed against the main branch
        return [("diff", source, a, b, path)]
    if commits:
        return [("commit", source, commits[0], path)]
    if LAST.search(question) and not (history and not change):
        return [("commit", source, branches[0] if branches else "HEAD", path)]
    if history and (files or branches or gitword):
        return [("log", source, branches[0] if branches else "", p) for p in files or [""]]
    if len(files) + len(best["missing"]) >= 2 and len(files) <= 2 and change and not history and not refs:
        return []  # two files to hold against each other: `show.guess` compares them
    if files and change:
        if branches and best["default"] and branches[0] != best["default"]:
            return [("diff", source, best["default"], branches[0], p) for p in files]
        return [("log", source, "", p) for p in files]
    if files and (content or see):
        return [("code", source, branches[0] if branches else "", p) for p in files]
    if branches and change and best["default"] and branches[0] != best["default"]:
        return [("diff", source, best["default"], branches[0], "")]
    if gitword and (see or change):
        return [("log", source, branches[0] if branches else "", "")]
    return []
