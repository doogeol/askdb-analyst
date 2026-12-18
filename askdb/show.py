"""Show block: the one way an answer shows a diff, photo, video or link (design 0.7b §1, §3.1).

The model only points with a ```show block; `resolve` fills each line in with the existing
modules. Git is reached through `diffs.compare_git` and `sources.refs` alone and is never
written to; no address is ever requested.
"""
from __future__ import annotations

import re
import sys
import time
import traceback
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from . import diffs, files, gitview, md, sources, web_diff
from .config import Project, slug
from .db import QueryError
from .ingest import lit, q
from .web_material import ATTACHMENTS

MAX_LINES = 8  # requests resolved per answer
BUDGET_SECONDS, BUDGET_CHARS = 30, 200_000  # of one answer, and of its patch text
MAX_PATCHES, MAX_PATCH_LINES, MAX_LISTED = 10, 20_000, 300
MAX_BRANCHES, MAX_URL = 20, 2000
KEYS = ("diff", "git", "commit", "log", "code", "file", "link")
VIEWS = ("diff", "log", "code")  # items that already show what was asked of a repository
IMAGES, VIDEOS = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}, {"mp4", "m4v", "webm"}
TOO_MANY = "한 답에 8개까지 보여 줍니다"
NO_MEDIA = "동기화하면 사진과 동영상을 볼 수 있습니다"
MISSING = "이 파일은 지금 자료에 없습니다"

DIFF = re.compile(
    r"(?i)(?<![A-Za-z])diff(?![A-Za-z])|디프|브랜치|(?<![A-Za-z])branch|커밋|(?<![A-Za-z])commit"
    r"|(?:파일|코드|소스|[\w-]+\.[A-Za-z]{1,5}(?![A-Za-z])).{0,40}(?:비교|차이|바뀐|달라진|변경)"
    r"|(?:비교|차이|바뀐|달라진|변경).{0,40}(?:파일|코드|소스)")
_THING = "사진|이미지|스크린샷|동영상|영상|비디오|링크|사이트|홈페이지|웹페이지|url|https?://\\S+"
_DO = "열어|띄워|보여|틀어|재생|open"
OPEN = re.compile(rf"(?i)(?:{_THING}).{{0,30}}(?:{_DO})|(?:{_DO}).{{0,30}}(?:{_THING})")

SHOW_NOTE = (
    "[보여 주기] 사용자가 diff·사진·동영상·파일·링크를 보여 달라고 하면 answer 에 ```show 블록을 넣는다. 한 줄에 하나:\n"
    "diff: 자료/경로 -> 자료/경로 · git: 자료 브랜치 -> 브랜치 · file: 자료/경로 · link: https://주소\n"
    "commit: 자료 커밋 · log: 자료 브랜치 -- 경로 · code: 자료 브랜치 -- 경로 (Git 저장소의 커밋 변경·이력·파일 전체. 브랜치와 -- 경로는 생략 가능)\n"
    "내용은 프로그램이 채워 화면에 그린다. diff 내용이나 파일 내용을 직접 옮겨 적지 마라. "
    "사진·동영상 목록은 docs.media (source, path) 에 있다.")

TOKEN = re.compile(r"[\w./@-]{3,200}", re.ASCII)
ADDRESS = re.compile(r"https?://[\x21-\x7e]+")


def wanted(question: str) -> set[str]:
    """What the question asks to be shown: "diff", "open"."""
    found = set()
    if DIFF.search(question):
        found.add("diff")
    if OPEN.search(question):
        found.add("open")
    return found


# --- the block ------------------------------------------------------------------------------------

@dataclass
class Request:
    kind: str  # diff git file link error
    line: str
    left: str = ""  # diff: file; git: "{source} {rev}"; file: its name; link: the address
    right: str = ""  # diff: file; git: "{rev}" or "{rev} -- {path}"
    message: str = ""  # of an error


def parse(body: str) -> list[Request]:
    """One request per non-empty line; what cannot be one is an `error` request. Pure."""
    found = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        key, colon, rest = line.partition(":")
        key, rest = key.strip().lower(), rest.strip()
        if len(found) >= MAX_LINES:
            found.append(Request("error", line, message=TOO_MANY))
        elif not colon or key not in KEYS or not rest:
            found.append(Request("error", line, message="알 수 없는 줄입니다. diff, git, commit, log, code, file, link 중 하나로 시작하세요"))
        elif key in ("file", "link", "commit", "log", "code"):
            found.append(Request(key, line, left=rest))
        else:
            left, arrow, right = rest.partition(" -> ")
            left, right = left.strip(), right.strip()
            if not arrow or not left or not right:
                found.append(Request("error", line, message="‘왼쪽 -> 오른쪽’ 형식이어야 합니다"))
            else:
                found.append(Request(key, line, left=left, right=right))
    return found


class Budget:
    """Time and patch characters of one answer."""

    def __init__(self):
        self.stop, self.chars = time.monotonic() + BUDGET_SECONDS, BUDGET_CHARS

    def late(self) -> bool:
        return time.monotonic() > self.stop

    def check(self) -> None:
        if self.late():
            raise diffs.DiffError(408, f"시간 제한({BUDGET_SECONDS}초)을 넘어 보여 주지 못했습니다", "timeout")
        if self.chars <= 0:
            raise diffs.DiffError(413, f"한 답에 보여 줄 수 있는 양({BUDGET_CHARS:,}자)을 넘었습니다", "too_large")

    def fit(self, patch: dict) -> dict:
        """The patch within what is left of the characters."""
        text, cut = diffs.cut(patch["text"], self.chars)
        patch["text"], patch["truncated"] = text, bool(patch["truncated"] or cut)
        self.chars -= len(text)
        return patch


def error(line: str, message: str) -> dict:
    return {"kind": "error", "line": line[:200], "message": message}


# --- resolving ------------------------------------------------------------------------------------

def names_of(project: Project) -> list[str]:
    return [s["name"] for s in project.load()["sources"]]


def split_name(name: str, names: list[str]) -> tuple[str, str]:
    """(source, path) of `{source}/{path}`, the source being the longest configured name."""
    for source in sorted(names, key=len, reverse=True):
        if name.startswith(source + "/") and len(name) > len(source) + 1:
            return source, name[len(source) + 1:]
    raise diffs.DiffError(400, f"자료 이름/경로 형식이어야 합니다: {name[:100]}", "bad_name")


def side(source: str, path: str) -> dict:
    return {"kind": "file", "source": source, "path": path}


def resolve_diff(project: Project, request: Request, names: list[str], budget: Budget) -> dict:
    a, b = (side(*split_name(n, names)) for n in (request.left, request.right))
    budget.check()
    found = web_diff.text_result(project, a, b, 3)
    return {"kind": "diff", "by": "files", "title": found["title"], "files": found["files"],
            "patches": [budget.fit(found["patch"])], "left": 0, "sides": {"a": a, "b": b}}


def pick_rev(rev: str, known: list[dict], entry: dict) -> str:
    """A listed ref name, `origin/` + it when only that is listed, or a full hash."""
    if sources.HEX40.fullmatch(rev):
        return rev
    listed = {r["name"] for r in known}
    for name in (rev, f"origin/{rev}"):
        if name in listed:
            return name
    branches = [r["name"] for r in known if r["kind"] == "branch"] or [r["name"] for r in known]
    more = " …" if len(branches) > MAX_BRANCHES else ""
    message = f"브랜치 ‘{rev}’를 찾지 못했습니다. 있는 브랜치: {', '.join(branches[:MAX_BRANCHES])}{more}"
    if entry.get("type") == "github":  # nothing is brought in from the chat
        message += ". 원격에만 있는 브랜치라면 자료 › 비교 › 원격 브랜치 불러오기 로 먼저 받아 두세요"
    raise diffs.DiffError(404, message, "no_branch")


def resolve_git(project: Project, request: Request, budget: Budget) -> dict:
    parts = request.left.rsplit(None, 1)  # a source name may hold spaces, a rev cannot
    source, first = (parts[0].strip(), parts[1]) if len(parts) == 2 else ("", "")
    second, _, path = request.right.partition(" -- ")
    second, path = second.strip(), path.strip()
    if not source or not first or not second:
        raise diffs.DiffError(400, "‘git: 자료 브랜치 -> 브랜치’ 형식이어야 합니다", "bad_name")
    return git_diff(project, source, first, second, path, budget)


def git_diff(project: Project, source: str, first: str, second: str, path: str, budget: Budget) -> dict:
    for rev in (first, second):  # before git runs at all
        diffs.check_rev(re.sub(r"(?:~\d{0,4}|\^)+$", "", rev))
    entry, root = web_diff.repository(project, source)
    budget.check()
    known = sources.refs(root)

    def pick(rev: str) -> str:
        if rev.startswith("HEAD") or "~" in rev or "^" in rev or re.fullmatch(r"(?=.*\d)[0-9a-f]{4,39}", rev):
            return gitview.resolve_rev(root, rev, known)
        diffs.check_rev(rev)
        return pick_rev(rev, known, entry)

    return diff_item(project, source, pick(first), pick(second), path, budget)


def diff_item(project: Project, source: str, first: str, second: str, path: str, budget: Budget) -> dict:
    """The card of two revisions: every changed file listed, the first patches with it (the screen
    asks for the others one by one)."""
    a, b = ({"kind": "git", "source": source, "rev": r} for r in (first, second))
    found = web_diff.git_result(project, a, b, path or None, 3)
    listed = found["files"]
    patches = []
    if path:
        patches = [budget.fit(found["patch"])]
        listed = [f for f in listed if f["path"] == path]
        left = 0
    else:
        for f in listed[:MAX_LISTED]:
            if len(patches) >= MAX_PATCHES or budget.late() or budget.chars <= 0:
                break
            if f["hidden"] or f["binary"] or f["added"] + f["deleted"] > MAX_PATCH_LINES:
                continue
            try:
                one = web_diff.git_result(project, a, b, f["path"], 3)["patch"]
            except diffs.DiffError:
                continue
            if patches and len(one["text"]) > budget.chars:
                break
            patches.append(budget.fit(one))
        left = len(listed) - len(patches)
    item = {"kind": "diff", "by": "git", "title": found["title"], "files": listed[:MAX_LISTED],
            "patches": patches, "left": left, "sides": {"a": a, "b": b}}
    if len(listed) > MAX_LISTED:
        item["more"] = len(listed) - MAX_LISTED
    return item


def commit_item(project: Project, source: str, rev: str, path: str, budget: Budget) -> dict:
    """What one commit changed."""
    _, root = web_diff.repository(project, source)
    sha = gitview.resolve_rev(root, rev)
    parent, note = gitview.parent_of(root, sha)
    item = diff_item(project, source, parent, sha, path, budget)
    subject = sources.git(["log", "-1", "--no-ext-diff", "--no-textconv", "--format=%s", sha, "--"],
                          cwd=root, timeout=60).strip()
    item["title"] = f"{source}: {sha[:7]} {gitview.redact(subject)[0]}" + (f" · {path}" if path else "")
    if path and not item["files"]:
        note = f"이 커밋은 {path} 를 바꾸지 않았습니다."
    if note:
        item["note"] = note
    return item


def repo_item(project: Project, kind: str, source: str, rest: tuple, budget: Budget) -> dict:
    if kind == "diff":
        return git_diff(project, source, *rest, budget)
    if kind == "commit":
        return commit_item(project, source, *rest, budget)
    budget.check()
    if kind == "log":
        return gitview.log(project, source, *rest)
    rev, path = rest
    return gitview.code(project, source, path, rev)


def resolve_repo(project: Project, request: Request, names: list[str], budget: Budget) -> dict:
    """`commit: 자료 rev [-- path]`, `log:`/`code: 자료 [rev] [-- path]`."""
    head, _, path = f"{request.left} ".partition(" -- ")
    head, path = head.strip(), path.strip()
    source = next((n for n in sorted(names, key=len, reverse=True) if head == n or head.startswith(n + " ")), None)
    if source is None:
        raise diffs.DiffError(404, f"없는 자료입니다: {head[:100]}", "not_found")
    rev = head[len(source):].strip()
    if request.kind == "code" and not path:
        raise diffs.DiffError(400, "‘code: 자료 브랜치 -- 경로’ 형식이어야 합니다", "bad_name")
    return repo_item(project, request.kind, source, (rev or ("HEAD" if request.kind == "commit" else ""), path), budget)


def rows(project: Project, sql: str, most: int = 2) -> list:
    return files.rows(project, sql, most)


def kind_of(path: str) -> str | None:
    ext = PurePosixPath(path).suffix[1:].lower()
    return "image" if ext in IMAGES else "video" if ext in VIDEOS else None


def resolve_file(project: Project, request: Request, names: list[str]) -> dict:
    source, path = split_name(request.left, names)
    where = f"source = {lit(source)} AND path = {lit(path)}"
    media_missing = False
    try:
        found = rows(project, f"SELECT path, bytes FROM docs.media WHERE {where} LIMIT 1", 1)
    except QueryError:  # a warehouse of before the sync knew photos
        found, media_missing = [], True
    if found and kind_of(found[0][0]):
        return {"kind": kind_of(found[0][0]), "source": source, "path": found[0][0], "bytes": found[0][1]}
    try:
        found = rows(project, f"SELECT path, lines FROM docs.files WHERE {where} LIMIT 1", 1)
    except QueryError:
        found = []
    if found:
        return {"kind": "file", "source": source, "path": found[0][0], "lines": found[0][1]}
    try:  # not indexed: the committed file of a repository
        return gitview.code(project, source, path)
    except diffs.DiffError as exc:
        if exc.code not in ("not_git", "not_found", "no_branch"):
            raise
    raise diffs.DiffError(404, NO_MEDIA if media_missing else MISSING, "not_found")


# --- links (design §3.1) ----------------------------------------------------------------------------

def known_site(project: Project, url: str) -> bool:
    """Whether `url` is a page of a registered website: no request, the crawl's own table."""
    for source in project.load()["sources"]:
        if source.get("type") != "site":
            continue
        try:
            if rows(project, f"SELECT 1 FROM raw.{q(slug(source['name']) + '__pages')} WHERE url = {lit(url)} LIMIT 1", 1):
                return True
        except QueryError:
            continue
    return False


def typed(question: str) -> set[str]:
    """The addresses typed in the question, whole: a shorter address (`http://a` of `http://a.b/`)
    is not one the user typed. Closing punctuation that ends a sentence is not part of it."""
    return {found.rstrip(".,;:!?)]}>'\"」』、。") for found in re.findall(r"https?://[^\s<>\"'`]+", question or "")}


def link(project: Project, question: str, url: str) -> dict:
    """A link item, or an error item; nothing is looked up on the network."""
    url = url.strip()
    if len(url) > MAX_URL:
        return error(url, f"주소가 {MAX_URL:,}자를 넘습니다")
    if any(c.isspace() or unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in url):
        return error(url, "공백이나 보이지 않는 문자가 있는 주소는 열지 않습니다")
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return error(url, "주소 형식이 올바르지 않습니다")
    if parts.scheme.lower() not in ("http", "https"):
        return error(url, "http, https 주소만 엽니다")
    if "@" in parts.netloc:
        return error(url, "주소에 계정 정보가 있어 열지 않습니다")
    if not host:
        return error(url, "주소에 호스트가 없습니다")
    known = "question" if url in typed(question) else "source" if known_site(project, url) else None
    return {"kind": "link", "url": url, "host": host, "known": known}


# --- the answer -----------------------------------------------------------------------------------

def run(project: Project, request: Request, question: str, names: list[str], budget: Budget) -> dict:
    """One item for one request; a request that fails is an error item."""
    try:
        if request.kind == "error":
            return error(request.line, request.message)
        if request.kind == "diff":
            return resolve_diff(project, request, names, budget)
        if request.kind == "git":
            return resolve_git(project, request, budget)
        if request.kind == "file":
            return resolve_file(project, request, names)
        if request.kind in ("commit", "log", "code"):
            return resolve_repo(project, request, names, budget)
        item = link(project, question, request.left)
        return error(request.line, item["message"]) if item["kind"] == "error" else item
    except diffs.DiffError as exc:
        return error(request.line, str(exc))
    except (RuntimeError, QueryError, OSError) as exc:  # git missing or failing, a locked warehouse
        return error(request.line, str(exc).splitlines()[0][:200] if str(exc) else "보여 주지 못했습니다")
    except Exception:
        traceback.print_exc()
        return error(request.line, "보여 주지 못했습니다")


def resolve(project: Project, hub, text: str, question: str, attachments: list) -> list[dict]:
    """`entry.shows`: a group for each top-level `show` fence in order, then a guessed one when
    the question asked and the answer did not show anything itself."""
    bodies = [body for lang, body, _ in md.fences(text or "") if lang == "show"]
    names, budget, used, groups = names_of(project), Budget(), 0, []

    def items(requests: list[Request]) -> list[dict]:
        nonlocal used
        out = []
        for request in requests:
            used += 1
            out.append(error(request.line, TOO_MANY) if used > MAX_LINES
                       else run(project, request, question, names, budget))
        return out

    for body in bodies:
        groups.append({"guessed": False, "items": items(parse(body))})
    shown = any(item["kind"] in VIEWS for group in groups for item in group["items"])
    asked = [] if shown or attachments else repo_views(project, question, budget)
    if asked:
        groups.append({"guessed": True, "items": asked})
    elif not bodies and wanted(question):
        lines = guess(project, question, attachments)
        if lines:
            groups.append({"guessed": True, "items": items(parse("\n".join(lines)))})
    return groups


def repo_views(project: Project, question: str, budget: Budget) -> list[dict]:
    """What askdb itself shows of a repository for this question, whatever the model answered."""
    try:
        views = gitview.recognise(project, question)
    except Exception:
        traceback.print_exc()
        return []
    out = []
    for kind, source, *rest in views:
        line = " ".join([kind, source, *filter(None, rest)])
        try:
            out.append(repo_item(project, kind, source, tuple(rest), budget))
        except (diffs.DiffError, RuntimeError, QueryError, OSError) as exc:
            out.append(error(line, str(exc).split("\n")[0][:200]))
        except Exception:
            traceback.print_exc()
            out.append(error(line, "보여 주지 못했습니다"))
    return out


# --- guess (design §1.4) ----------------------------------------------------------------------------

def tokens(question: str) -> list[str]:
    """Words of the question that may name a file or a ref, once each, in order."""
    found = []
    for token in TOKEN.findall(question):
        token = token.rstrip(".,;:-")
        if len(token) >= 3 and token not in found:
            found.append(token)
    return found[:40]


def named_once(project: Project, table: str, token: str) -> tuple[str, str] | None:
    """The one row of `docs.files`/`docs.media` that `token` names: `source/path`, else a base
    name that only one file has."""
    path, whole = lit(token), f"source || '/' || path = {lit(token)}"
    for where in (whole, f"path = {path} OR ends_with(path, {lit('/' + token)})"):
        found = None
        for wait in (0.0, 0.3, 1.0, 2.0):  # a warehouse busy for a moment (an index job writing) is asked again
            time.sleep(wait)
            try:
                found = rows(project, f"SELECT source, path FROM docs.{table} WHERE {where} LIMIT 2", 2)
                break
            except QueryError as exc:
                if "lock" not in str(exc).lower() and "conflicting" not in str(exc).lower():
                    return None
        if found is None:
            return None
        if found:
            return tuple(found[0]) if len(found) == 1 else None
    return None


def guess_files(project: Project, table: str, words: list[str]) -> list[tuple[str, str]]:
    found = []
    for token in words:
        row = named_once(project, table, token)
        if row and row not in found:
            found.append(row)
    return found


def guess_git(project: Project, words: list[str]) -> list[str]:
    """Two ref names of one git-backed source."""
    found: dict[str, list[str]] = {}
    for entry in project.load()["sources"]:
        root = sources.git_root(project, entry)
        if root is None:
            continue
        try:
            listed = {r["name"] for r in sources.refs(root)}
        except RuntimeError:
            continue
        for token in words:
            if token in listed or f"origin/{token}" in listed:
                found.setdefault(token, []).append(entry["name"])
    owners = [(token, sources_[0]) for token, sources_ in found.items() if len(sources_) == 1]
    if len(owners) == 2 and owners[0][1] == owners[1][1]:
        return [f"git: {owners[0][1]} {owners[0][0]} -> {owners[1][0]}"]
    return []


def guess(project: Project, question: str, attachments: list) -> list[str]:
    """Show lines for what the question plainly names; nothing when it is not certain."""
    asked, lines = wanted(question), []
    words = tokens(question)
    if "diff" in asked:
        if len(attachments) == 2:
            lines = [f"diff: {ATTACHMENTS}/{attachments[0]} -> {ATTACHMENTS}/{attachments[1]}"]
        else:
            pair = guess_files(project, "files", words)
            if len(pair) != 2:  # said in the server's output: which names were looked for and what was found
                print(f"show: diff guess found {len(pair)} file(s) for {len(words)} name(s)", file=sys.stderr, flush=True)
            if len(pair) == 2:
                lines = [f"diff: {a[0]}/{a[1]} -> {b[0]}/{b[1]}" for a, b in [pair]]
            else:
                lines = guess_git(project, words)
    if "open" in asked:
        urls = []
        for url in ADDRESS.findall(question):
            url = url.rstrip(".,;:!?)]}>'\"")
            if url not in urls:
                urls.append(url)
        lines += [f"link: {url}" for url in urls[:4]]
        lines += [f"file: {s}/{p}" for s, p in guess_files(project, "media", words)]
    return lines
