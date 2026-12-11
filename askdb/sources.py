"""Register local folders, GitHub repositories and websites as sources."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from .config import Project, slug

GITHUB = re.compile(
    r"^(?:https://github\.com/|git@github\.com:)?(?P<owner>[A-Za-z0-9][\w-]*)/"
    r"(?P<repo>[A-Za-z0-9_.][\w.-]*?)(?:\.git)?/?$")

# Never let a repository's own config run programs while we read it.
SAFE_GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "protocol.ext.allow=never",
            "-c", "log.showSignature=false"]


def git(args: list[str], cwd: Path | None = None, timeout: float = 600) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(SAFE_GIT + args, cwd=cwd, env=env, capture_output=True,
                              text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} 시간 초과({timeout}초)") from None
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} 실패: {done.stderr.strip()[:500]}")
    return done.stdout


def add(project: Project, target: str, name: str | None = None,
        exclude: list[str] | None = None, include: list[str] | None = None,
        verify: bool = True, max_pages: int | None = None) -> dict:
    config = project.load()
    site = target.startswith(("http://", "https://")) and not GITHUB.match(target)
    if max_pages is not None and not site:
        raise SystemExit("--max-pages 는 웹사이트에만 쓸 수 있습니다")
    local = Path("." if site else target).expanduser()
    if local.exists() and not local.is_dir():
        raise SystemExit(f"폴더가 아닙니다: {target}")
    if not site and not local.is_dir() and not target.startswith(
            ("https://github.com/", "git@github.com:")):
        # `data/sales` also reads as owner/repo; a mistyped path must not become a repository.
        if target.startswith(("/", ".", "~")) or Path(target.split("/")[0]).is_dir():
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
        match = GITHUB.match(target)
        if not match:
            raise SystemExit(f"폴더도 GitHub 저장소(owner/repo 또는 URL)도 아닙니다: {target}")
        owner, repo = match["owner"], match["repo"]
        url = (f"git@github.com:{owner}/{repo}.git" if target.startswith("git@")
               else f"https://github.com/{owner}/{repo}.git")
        if verify:
            try:
                git(["ls-remote", "--exit-code", "--", url, "HEAD"], timeout=30)
            except RuntimeError as exc:
                raise SystemExit(f"저장소에 접근할 수 없습니다: {url} ({exc})  "
                                 "(확인 없이 추가하려면 --no-verify)") from None
        entry = {"type": "github", "url": url, "dir": f"{owner}__{repo}"}
        default = repo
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
    except (ValueError, RuntimeError) as exc:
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
    if source["type"] == "site":
        from . import website

        target = project.sites / source["dir"]
        if pull or not (target / "pages.csv").is_file():
            website.crawl(source, target, progress, report)
        return target
    target = project.repos / source["dir"]
    if not target.exists():
        project.repos.mkdir(parents=True, exist_ok=True)
        git(["clone", "--depth", "2000", "--no-recurse-submodules", "--",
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
