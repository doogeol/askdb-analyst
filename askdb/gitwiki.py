"""The wiki a git host keeps beside a repository (`<repo>.wiki.git`), read as part of that source.

A clone (`git clone`) gets the code only: GitHub, GitHub Enterprise Server, GitLab, Gitea and
Forgejo keep the wiki in a second repository. askdb reads it too, always, unless the source says
`wiki: false`. Its pages come into the same source under the folder `WIKI` (`(위키)/Home.md`),
so categories, sync, removal, search and citations stay with the repository.

Only read commands (`ls-remote`, `clone`, `fetch`, `reset` of askdb's own copy, `log`) run, with
the same safe settings as the code's clone. A wiki that is absent, empty, denied or unreachable
never fails the sync of the repository: its state is kept next to the copy and shown on the
자료 screen. An absent wiki is asked about again at most once a day (or on `다시 확인`)."""
from __future__ import annotations

import contextlib
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from . import osdep, sources

WIKI = "(위키)"  # the folder of the wiki inside its source: never a name a repository has
PREFIX = WIKI + "/"
FOLDER = "_wikis"  # under project.repos; a repository's cache folder always holds "__"
PROBE_SECONDS = 20
CLONE_SECONDS = 600  # as the code's clone
MAX_BYTES = 500 * 1024 * 1024  # a wiki is pages and a few pictures; a bigger one is not kept
RECHECK = timedelta(days=1)
PAGE_EXT = (".md", ".markdown", ".mdown", ".mkd", ".rst", ".adoc", ".asciidoc", ".org", ".textile",
            ".mediawiki", ".wiki", ".creole", ".rdoc", ".pod", ".txt")
# A file URL may not come in through a host's redirect or the user's `insteadOf`: only the network is read.
NO_FILE = ["-c", "protocol.file.allow=never"]
ALLOW_FILE = False  # tests: the fixtures are local bare repositories
DIR = re.compile(r"[\w][\w.-]*")
SEGMENT = re.compile(r"[A-Za-z0-9_][\w.-]*")
# Azure DevOps keeps one wiki per project, not per repository: not derived (see the release notes).
NO_WIKI_HOSTS = re.compile(r"(?:^|\.)(?:dev\.azure\.com|visualstudio\.com)$", re.I)

STATUS_WORDS = {"ok": "있음", "none": "없음", "denied": "접근할 수 없음", "error": "확인하지 못함", "off": "받지 않음"}
NONE_REASON = "저장소에 위키가 없거나 비어 있습니다"
DENIED_REASON = "권한"
UNSUPPORTED_REASON = "이 서버의 위키 주소를 알 수 없습니다"


def wiki_url_for(url: str) -> str | None:
    """The clone URL of a repository's wiki, or None when there is no rule for it. `url` is a clone
    URL as `sources.parse_repo` makes it (https://, git@host:, ssh://git@host[:port]/)."""
    url = str(url or "").strip()
    if not url or url.startswith("-") or any(c in url for c in " \t\r\n\0\\"):
        return None
    found = re.fullmatch(r"(?P<lead>https://|ssh://git@|git@)(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
                         r"(?::\d{1,5})?)(?P<sep>[:/])(?P<path>[^?#]+?)/?", url)
    if not found:
        return None
    lead, host, sep, path = found["lead"], found["host"], found["sep"], found["path"]
    if (lead == "git@") != (sep == ":"):
        return None
    name = host.split(":")[0].lower()
    if NO_WIKI_HOSTS.search(name):
        return None
    path = path.removesuffix(".git")
    parts = path.split("/")
    if len(parts) < 2 or not all(SEGMENT.fullmatch(p) and ".." not in p for p in parts):
        return None
    if parts[-1].lower().endswith(".wiki") or parts[-1].lower() == "wiki":
        return None  # already a wiki
    if name == "bitbucket.org":  # Bitbucket Cloud: the wiki is `<repo>.git/wiki`
        if len(parts) != 2:
            return None
        return f"{lead}{host}{sep}{path}.git/wiki"
    return f"{lead}{host}{sep}{path}.wiki.git"


def _folder(source: dict) -> str:
    folder = str(source.get("dir", ""))
    if not DIR.fullmatch(folder) or ".." in folder:
        raise RuntimeError(f"캐시 폴더 이름이 올바르지 않습니다: {folder}")
    return folder


def home(project) -> Path:
    return project.repos / FOLDER


def root_of(project, source: dict) -> Path | None:
    """Where the wiki copy of a repository source is (whether there or not); None when the source
    is not a repository or its folder name is not one askdb makes."""
    if source.get("type") != "github":
        return None
    try:
        return home(project) / _folder(source)
    except RuntimeError:
        return None


def _state_path(project, source: dict) -> Path:
    return home(project) / f"{_folder(source)}.json"


def load_state(project, source: dict) -> dict:
    try:
        found = json.loads(_state_path(project, source).read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError):
        return {}
    return found if isinstance(found, dict) else {}


def _save_state(project, source: dict, state: dict) -> dict:
    path = _state_path(project, source)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8", newline="\n")
    os.replace(temporary, path)
    return state


def enabled(source: dict) -> bool:
    """`위키도 받기`: on unless the source says `wiki: false`."""
    return source.get("type") == "github" and source.get("wiki") is not False


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _git(args: list[str], cwd: Path | None = None, timeout: float = CLONE_SECONDS) -> str:
    """A read command against the wiki (sources.git with file URLs refused)."""
    return sources.git(args, cwd=cwd, timeout=timeout, options=[] if ALLOW_FILE else NO_FILE)


def classify(message: str) -> tuple[str, str]:
    """(status, reason) of a failed `ls-remote` or `clone` of a wiki."""
    text = str(message)
    low = text.lower()
    if any(word in low for word in ("authentication failed", "could not read username", "could not read password",
                                    "terminal prompts disabled", "access denied", "permission denied",
                                    "403", "401", "unauthorized", "forbidden", "invalid credentials")):
        return "denied", DENIED_REASON
    if any(word in low for word in ("not found", "404", "does not appear to be a git repository",
                                    "does not exist", "no such repository", "repository not exported",
                                    "could not find remote", "wiki is disabled")):
        return "none", NONE_REASON
    if "git을 찾지 못했습니다" in text:
        return "error", text[:200]
    detail = re.sub(r"https?://[^\s'\"]+", "(주소)", text)  # an address may carry a user name
    return "error", detail[:200] or "알 수 없는 오류"


def probe(url: str) -> tuple[str, str]:
    """Whether the wiki is there: ('ok', ''), ('none', why), ('denied', why) or ('error', why).
    A repository that answers with no branch at all is a wiki never written: 'none'."""
    try:
        out = _git(["ls-remote", "--", url], timeout=PROBE_SECONDS)
    except sources.GitMissing as exc:
        return "error", str(exc)
    except RuntimeError as exc:
        return classify(str(exc))
    return ("ok", "") if out.strip() else ("none", NONE_REASON)


def _size(root: Path) -> int:
    total = 0
    for folder, _, files in os.walk(root, followlinks=False):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(Path(folder) / name).st_size
    return total


def _pages(root: Path) -> int:
    count = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not d.lower().startswith(".git")]
        count += sum(1 for name in files if name.lower().endswith(PAGE_EXT))
    return count


def _last_change(root: Path) -> str | None:
    try:
        return _git(["log", "-1", "--format=%cI"], cwd=root, timeout=30).strip() or None
    except RuntimeError:
        return None


def _drop(project, target: Path) -> None:
    """Delete one wiki copy: only a real folder inside repos/_wikis."""
    base = home(project)
    if not os.path.lexists(target):
        return
    if osdep.is_link(target) or not target.resolve().is_relative_to(base.resolve()) \
            or target.resolve() == base.resolve():
        raise RuntimeError("위키 캐시 폴더가 올바르지 않습니다")
    osdep.rmtree(target)


def _due(state: dict, url: str, force: bool) -> bool:
    if force or not state or state.get("url") != url:
        return True
    try:
        checked = datetime.fromisoformat(str(state.get("checked_at")))
    except ValueError:
        return True
    return datetime.now() - checked >= RECHECK


def sync(project, source: dict, pull: bool = True, progress=None, force: bool = False) -> Path | None:
    """Bring the wiki of a repository source up to date; the folder to read, or None. Never raises:
    whatever goes wrong is kept in the wiki's state (`describe`) and the repository is read as it is."""
    try:
        return _sync(project, source, pull, progress, force)
    except Exception as exc:  # the wiki is an addition: the repository stands without it
        with contextlib.suppress(Exception):
            state = load_state(project, source)
            _save_state(project, source, {**state, "status": "error", "checked_at": _now(),
                                          "reason": classify(str(exc))[1]})
        target = root_of(project, source)
        return target if target is not None and (target / ".git").is_dir() and enabled(source) else None


def _sync(project, source: dict, pull: bool, progress, force: bool) -> Path | None:
    if not enabled(source):
        return None
    target = home(project) / _folder(source)
    there = (target / ".git").is_dir()
    url = wiki_url_for(str(source.get("url", "")))
    state = load_state(project, source)
    if url is None:
        if not state or state.get("status") != "none" or state.get("reason") != UNSUPPORTED_REASON:
            _save_state(project, source, {"status": "none", "reason": UNSUPPORTED_REASON, "checked_at": _now()})
        return None
    if not pull and not force:
        return target if there and state.get("url") == url else None
    if there and state.get("url") != url:  # the repository's address changed: a copy of another wiki
        _drop(project, target)
        there = False
    if not there and not _due(state, url, force):
        return None
    if progress:
        progress({"stage": "pull", "source": source["name"], "wiki": True})
    if there:
        try:
            _git(["fetch", "--depth", "1", "--no-tags", "--no-recurse-submodules", "origin"], cwd=target)
            _git(["reset", "--hard", "FETCH_HEAD"], cwd=target)
        except RuntimeError as exc:
            status, reason = classify(str(exc))
            # Gone or denied now: the old pages are not read any more. Offline: the copy is.
            if status in ("none", "denied"):
                _drop(project, target)
                _save_state(project, source, {"url": url, "status": status, "reason": reason, "checked_at": _now()})
                return None
            _save_state(project, source, {**state, "url": url, "status": "error", "reason": reason,
                                          "checked_at": _now(), "stale": True})
            return target
    else:
        status, reason = probe(url)
        if status != "ok":
            _save_state(project, source, {"url": url, "status": status, "reason": reason, "checked_at": _now()})
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(target):  # a clone that was killed half way
            _drop(project, target)
        try:
            _git(["clone", "-c", sources.NO_PUSH, "--depth", "1", "--no-tags", "--no-recurse-submodules",
                  "--", url, str(target)])
        except RuntimeError as exc:
            with contextlib.suppress(Exception):
                _drop(project, target)
            status, reason = classify(str(exc))
            _save_state(project, source, {"url": url, "status": status, "reason": reason, "checked_at": _now()})
            return None
    if _size(target) > MAX_BYTES:
        _drop(project, target)
        _save_state(project, source, {"url": url, "status": "error", "checked_at": _now(),
                                      "reason": f"위키가 너무 큽니다({MAX_BYTES // (1024 * 1024)}MB 넘음)"})
        return None
    _save_state(project, source, {"url": url, "status": "ok", "reason": "", "checked_at": _now(),
                                  "pages": _pages(target), "updated_at": _last_change(target)})
    return target


def describe(project, source: dict) -> dict | None:
    """The wiki line of a repository source for the 자료 screen; reads the state file only."""
    if source.get("type") != "github":
        return None
    if not enabled(source):
        return {"status": "off", "word": STATUS_WORDS["off"], "fetch": False}
    state = load_state(project, source)
    if not state:
        return {"status": "unknown", "word": "아직 확인 전", "fetch": True}
    status = state.get("status") if state.get("status") in STATUS_WORDS else "error"
    found = {"status": status, "word": STATUS_WORDS[status], "fetch": True, "checked_at": state.get("checked_at"),
             "reason": str(state.get("reason") or "")[:200]}
    if status == "ok" or state.get("stale"):
        found.update(pages=int(state.get("pages") or 0), updated_at=state.get("updated_at"))
    if state.get("stale"):
        found["stale"] = True
    return found


def forget(project, source: dict) -> None:
    """Delete the wiki copy and its state, with the source."""
    target = root_of(project, source)
    if target is None:
        return
    _drop(project, target)
    with contextlib.suppress(OSError, RuntimeError):
        _state_path(project, source).unlink()


def set_fetch(project, name: str, fetch: bool) -> dict:
    """The switch `위키도 받기` of one repository source (on is the default: the key is dropped)."""
    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    if entry.get("type") != "github":
        raise SystemExit("위키는 git 저장소 자료에만 있습니다.")
    if fetch:
        entry.pop("wiki", None)
    else:
        entry["wiki"] = False
    project.save(config)
    return entry


def entries(project, source: dict, root: Path, report) -> list[tuple]:
    """The files of a wiki copy as entries of its source (`ingest.walk`), under `(위키)/`; the
    source's `exclude` and `include` apply to those paths."""
    from . import ingest  # ingest imports this module

    exclude = list(source.get("exclude", []))
    unreadable: list[tuple[str, str]] = []
    found = []
    for path, rel, reason in ingest.walk(root, [], unreadable):
        shown = PREFIX + rel
        if reason is None and ingest.matches(shown, path.name, exclude):
            reason = "excluded"
        found.append((path, shown, reason))
    for rel, reason in unreadable:
        report(PREFIX + rel, reason)
    include = source.get("include")
    if include:
        wanted = [e for e in found if ingest.matches(e[1], e[0].name, include)]
        if len(wanted) < len(found):
            report(f"{PREFIX}(include)", f"include 에 맞지 않아 제외: {len(found) - len(wanted)}개")
        found = wanted
    return found


def split(project, source: dict, path: str) -> tuple[Path, str] | None:
    """(the wiki copy, the path inside it) of a source path under `(위키)/`; None otherwise."""
    if not str(path).startswith(PREFIX):
        return None
    root = root_of(project, source)
    return (root, path[len(PREFIX):]) if root is not None else None


def title_of(rel: str) -> str:
    """A wiki page's name from its file name: `Getting-Started.md` -> `Getting Started`."""
    name = rel.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem.replace("-", " ").strip() or name


def due_now(project, source: dict) -> bool:
    """Whether the next sync will ask the server about this wiki (for tests and the screen)."""
    url = wiki_url_for(str(source.get("url", "")))
    return bool(url) and enabled(source) and _due(load_state(project, source), url, False)
