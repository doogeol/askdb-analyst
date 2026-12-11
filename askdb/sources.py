"""Register local folders, GitHub repositories and websites as sources."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from . import osdep
from .config import Project, slug

GITHUB = re.compile(
    r"^(?:https://github\.com/|git@github\.com:)?(?P<owner>[A-Za-z0-9][\w-]*)/"
    r"(?P<repo>[A-Za-z0-9_.][\w.-]*?)(?:\.git)?/?$")

REMOTE = re.compile(
    r"^(?:(?P<web>https?://(?:www\.)?)|(?P<ssh>ssh://git@|git@))"
    r"(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?)(?(ssh)[:/]|/)(?P<path>[^?#\s]+)")
SEGMENT = re.compile(r"[A-Za-z0-9_][\w.-]*")


def parse_repo(target: str) -> tuple[str, str] | None:
    """(clone URL, cache folder name) of what a person pastes: owner/repo, a browser address
    (also .../tree/main), a clone URL, `git clone <url>`, on github.com or a company server."""
    text = re.sub(r"^git\s+clone\s+", "", target.strip().strip("<>\"'")).strip()
    remote = REMOTE.match(text)
    if remote:
        host, path = remote["host"], remote["path"]
        path = re.split(r"/(?:-|tree|blob|pull|pulls|issues|commit|commits|actions|releases|wiki)(?:/|$)", path)[0]
        ssh = bool(remote["ssh"])
    else:
        short = GITHUB.match(text)
        if not short:
            return None
        host, path, ssh = "github.com", f"{short['owner']}/{short['repo']}", False
    parts = path.strip("/").removesuffix(".git").split("/")
    github = host.lower() == "github.com"
    if len(parts) < 2 or not all(SEGMENT.fullmatch(p) and ".." not in p for p in parts):
        return None
    if github:
        parts = parts[:2]
    joined = "/".join(parts)
    if ssh:
        url = f"ssh://git@{host}/{joined}.git" if ":" in host else f"git@{host}:{joined}.git"
    else:  # plain http is upgraded: the repository may be private
        url = f"https://{host}/{joined}.git"
    folder = "__".join(parts if github else [re.sub(r"[^\w.-]", "_", host), *parts])
    return url, folder[:120]


def looks_like_repo(url: str) -> bool:
    """An http address that is a repository rather than a website to crawl."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in ("github.com", "www.github.com"):
        return parse_repo(url) is not None
    return parts.path.rstrip("/").endswith(".git") and parse_repo(url) is not None


WINDOWS_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\")  # C:\... or \\server\share

# Never let a repository's own config run programs while we read it.
SAFE_GIT = ["-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
            "-c", "protocol.ext.allow=never",
            "-c", "log.showSignature=false",
            # Deep repositories on Windows; and the committed bytes, so documents hash alike everywhere.
            "-c", "core.longpaths=true", "-c", "core.autocrlf=false"]
NO_GIT = "git을 찾지 못했습니다. Windows는 Git for Windows를 설치하세요."


class GitMissing(RuntimeError):
    pass


# Company rule: remote repositories are only ever read. Nothing else may be added here
# without keeping that true (`reset` and `log` work on askdb's own clone and never connect).
READ_ONLY = frozenset({"clone", "fetch", "ls-remote", "log", "reset"})
NO_PUSH = "remote.origin.pushurl=no-push://askdb-reads-only"


def git(args: list[str], cwd: Path | None = None, timeout: float = 600) -> str:
    if args[0] not in READ_ONLY:
        raise RuntimeError(f"askdb 는 저장소를 읽기만 합니다. 허용하지 않는 git 명령: {args[0]}")
    # GCM_INTERACTIVE: a background sync must not open Git Credential Manager's sign-in window.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    executable = osdep.which("git")  # a full path: Windows would run a git.exe in the current folder
    if not executable:
        raise GitMissing(NO_GIT)
    try:
        done = subprocess.run([executable, *SAFE_GIT, *args], cwd=cwd, env=env, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise GitMissing(NO_GIT) from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} 시간 초과({timeout}초)") from None
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} 실패: {done.stderr.strip()[:500]}")
    return done.stdout


def add(project: Project, target: str, name: str | None = None,
        exclude: list[str] | None = None, include: list[str] | None = None,
        verify: bool = True, max_pages: int | None = None) -> dict:
    config = project.load()
    target = target.strip().strip("\"'")
    site = target.startswith(("http://", "https://")) and not looks_like_repo(target)
    if max_pages is not None and not site:
        raise SystemExit("--max-pages 는 웹사이트에만 쓸 수 있습니다")
    local = Path("." if site else target).expanduser()
    try:
        exists = local.exists()
    except OSError as exc:  # an unreachable network share raises on Windows (Python 3.11)
        raise SystemExit(f"폴더에 접근할 수 없습니다: {target} ({exc.strerror})") from None
    if exists and not local.is_dir():
        raise SystemExit(f"폴더가 아닙니다: {target}")
    if not site and not local.is_dir() and not REMOTE.match(target):
        # `data/sales` also reads as owner/repo; a mistyped path must not become a repository.
        if (target.startswith(("/", ".", "~")) or WINDOWS_PATH.match(target)
                or Path(target.split("/")[0]).is_dir()):
            raise SystemExit(f"폴더가 없습니다: {target}  "
                             "(GitHub 저장소라면 https://github.com/owner/repo 형식으로 적으세요)")
    if site:
        if include:
            raise SystemExit("웹사이트에는 include 를 쓸 수 없습니다 (--exclude 를 쓰세요)")
        entry, default = _site(target, verify, 50 if max_pages is None else max_pages)
    elif local.is_dir():
        entry = {"type": "folder", "path": str(local.resolve())}
        default = local.resolve().name
    else:
        found = parse_repo(target)
        if not found:
            raise SystemExit(f"폴더도 저장소(owner/repo 또는 URL)도 아닙니다: {target}")
        url, folder = found
        if verify:
            try:
                git(["ls-remote", "--exit-code", "--", url, "HEAD"], timeout=30)
            except RuntimeError as exc:
                raise SystemExit(f"저장소에 접근할 수 없습니다: {url} ({exc})  "
                                 "(확인 없이 추가하려면 --no-verify)") from None
        entry = {"type": "github", "url": url, "dir": folder}
        default = url.removesuffix(".git").rsplit("/", 1)[-1]
    used = {s["name"] for s in config["sources"]}
    base = slug(name or default)
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    entry = {"name": candidate, **entry}
    if exclude:
        entry["exclude"] = exclude
    if include:
        entry["include"] = include
    config["sources"].append(entry)
    project.save(config)
    return entry


def _site(target: str, verify: bool, max_pages: int) -> tuple[dict, str]:
    """The project.yaml entry of a website and its default name."""
    from . import website  # website -> ingest -> sources

    if type(max_pages) is not int or not 1 <= max_pages <= 500:
        raise SystemExit("--max-pages 는 1에서 500 사이의 정수입니다")
    try:
        url = website.normalize(target)
        parts = urlsplit(url)
        host = parts.hostname
        # DNS only, even without verification: records whether this is an intranet host.
        network = website.probe(host, parts.port or (443 if parts.scheme == "https" else 80))
    except (ValueError, RuntimeError, website.Unresolvable) as exc:
        raise SystemExit(str(exc)) from None
    if verify:
        try:
            url = website.check(url, network)
        except RuntimeError as exc:
            raise SystemExit(f"웹사이트를 확인할 수 없습니다: {exc}  "
                             "(확인 없이 추가하려면 --no-verify)") from None
    folder = f"{slug(host)[:40]}_{hashlib.sha1(url.encode()).hexdigest()[:8]}"
    return {"type": "site", "url": url, "dir": folder, "network": network,
            "max_pages": max_pages}, host


def remove(project: Project, name: str) -> dict:
    """Drop one entry from project.yaml. Files, including a clone cache, are left alone."""
    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    config["sources"].remove(entry)
    project.save(config)
    return entry


def resolve(project: Project, source: dict, pull: bool = True, progress=None,
            report=None) -> Path:
    """Return the directory to ingest, cloning, updating or crawling remote sources."""
    if source["type"] == "folder":
        path = Path(source["path"])
        if not path.is_dir():
            raise RuntimeError(f"폴더가 없습니다: {path}")
        return path
    # project.yaml may come from someone else, and the cache folder is removed, reset and renamed.
    folder = str(source.get("dir", ""))
    pattern = r"[\w-]+" if source["type"] == "site" else r"[\w][\w.-]*"
    if not re.fullmatch(pattern, folder) or ".." in folder:
        raise RuntimeError(f"캐시 폴더 이름이 올바르지 않습니다: {folder}")
    if source["type"] == "site":
        from . import website

        target = project.sites / folder
        if pull or not (target / "pages.csv").is_file():
            website.crawl(source, target, progress, report)
        return target
    target = project.repos / folder
    if not target.exists():
        project.repos.mkdir(parents=True, exist_ok=True)
        git(["clone", "-c", NO_PUSH, "--depth", "2000", "--no-recurse-submodules", "--",
             source["url"], str(target)])
    elif pull:
        # This clone is askdb's own cache, so resetting it loses nothing of the user's.
        git(["fetch", "--depth", "2000", "origin"], cwd=target)
        git(["reset", "--hard", "FETCH_HEAD"], cwd=target)
    return target


def commits(root: Path, limit: int = 5000) -> list[dict]:
    """Commit history of a source directory, if it is itself a git repository."""
    if not (root / ".git").exists():
        return []
    try:
        out = git(["log", f"-n{limit}", "--no-ext-diff", "--no-textconv", "--numstat",
                   "--date=iso-strict", "--pretty=format:%x1e%H%x1f%an%x1f%ad%x1f%s"], cwd=root)
    except GitMissing:
        raise  # worth telling the user; any other failure just means no history
    except RuntimeError:
        return []
    rows = []
    for block in out.split("\x1e")[1:]:
        head, *stats = block.splitlines()
        sha, author, date, subject = head.split("\x1f", 3)
        files = insertions = deletions = 0
        for line in stats:
            parts = line.split("\t")
            if len(parts) == 3:
                files += 1
                insertions += int(parts[0]) if parts[0].isdigit() else 0
                deletions += int(parts[1]) if parts[1].isdigit() else 0
        rows.append({"sha": sha, "author": author, "committed_at": date, "subject": subject,
                     "files_changed": files, "insertions": insertions, "deletions": deletions})
    return rows
