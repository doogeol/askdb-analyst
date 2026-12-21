"""Register local folders, GitHub repositories and websites as sources."""
from __future__ import annotations

import contextlib
import hashlib
import os
import queue
import re
import subprocess
import threading
import time
from datetime import datetime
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
    if parts and parts[-1].lower().endswith(".wiki") and len(parts[-1]) > 5:
        parts[-1] = parts[-1][:-5]  # the wiki's own address (<repo>.wiki.git) adds the repository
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


# Public code hosts whose `/owner/repo/wiki/...` pages are a repository's wiki, not a site to crawl.
CODE_HOSTS = ("gitlab.com", "bitbucket.org", "codeberg.org", "gitea.com")


def looks_like_repo(url: str) -> bool:
    """An http address that is a repository rather than a website to crawl; a repository's wiki
    page (`.../wiki`, GitLab's `.../-/wikis/...`, `<repo>.wiki.git`) counts as its repository."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in ("github.com", "www.github.com"):
        return parse_repo(url) is not None
    path = parts.path.rstrip("/")
    wiki = "/-/wikis" in path or (host.removeprefix("www.") in CODE_HOSTS
                                  and re.search(r"^/[^/]+/[^/]+/wiki(?:/|$)", path) is not None)
    return (path.endswith(".git") or wiki) and parse_repo(url) is not None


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
# without keeping that true (`reset` works on askdb's own clone only; `reset`, `log`, `diff`,
# `for-each-ref`, `ls-tree` and `cat-file` never connect: `ls-tree` and `cat-file` only read
# objects already on this computer).
READ_ONLY = frozenset({"clone", "fetch", "ls-remote", "log", "reset", "diff", "for-each-ref",
                       "ls-tree", "cat-file"})
NO_PUSH = "remote.origin.pushurl=no-push://askdb-reads-only"


def git_env() -> dict:
    """The environment every git call gets."""
    # GCM_INTERACTIVE: a background sync must not open Git Credential Manager's sign-in window.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
           "GIT_LITERAL_PATHSPECS": "1", "GIT_PAGER": "cat",  # a path is a name, never a pattern
           "GIT_NO_LAZY_FETCH": "1",  # a partial clone of the user's own must not fetch on `diff`
           "GIT_LFS_SKIP_SMUDGE": "1"}  # an installed LFS filter must not download on checkout
    env.pop("GIT_EXTERNAL_DIFF", None)  # would run a program of the user's choice on `diff`
    env.pop("GIT_DIFF_OPTS", None)
    return env


CONFIG_OPTION = re.compile(r"[a-z][a-z0-9.-]*=[A-Za-z0-9_./:-]*")


def _git_command(args: list[str], options: list[str] | None = None) -> list[str]:
    """The full command line; refuses what is not read only. `options`: more `-c name=value`
    pairs before the command (gitwiki: file URLs refused)."""
    if args[0] not in READ_ONLY:
        raise RuntimeError(f"askdb 는 저장소를 읽기만 합니다. 허용하지 않는 git 명령: {args[0]}")
    options = list(options or [])
    if len(options) % 2 or any(flag != "-c" or not CONFIG_OPTION.fullmatch(value)
                               for flag, value in zip(options[::2], options[1::2])):
        raise RuntimeError("git 설정 옵션이 올바르지 않습니다")
    executable = osdep.which("git")  # a full path: Windows would run a git.exe in the current folder
    if not executable:
        raise GitMissing(NO_GIT)
    return [executable, *SAFE_GIT, *options, *args]


def git(args: list[str], cwd: Path | None = None, timeout: float = 600,
        input: str | bytes | None = None, options: list[str] | None = None) -> str:
    command = _git_command(args, options)
    options = {} if isinstance(input, bytes) else {"encoding": "utf-8", "errors": "replace"}
    try:
        done = subprocess.run(command, cwd=cwd, env=git_env(), capture_output=True, input=input,
                              timeout=timeout, **options)
    except FileNotFoundError:
        raise GitMissing(NO_GIT) from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} 시간 초과({timeout}초)") from None
    out, err = done.stdout, done.stderr
    if isinstance(out, bytes):
        out, err = out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} 실패: {err.strip()[:500]}")
    return out


PROGRESS = re.compile(r"^(?:remote: )?([A-Za-z][A-Za-z ]*?):\s+(\d{1,3})%")


def _pump_stdin(pipe, data: bytes) -> None:
    """Feed stdin from its own thread, so that a large input can never deadlock the reads."""
    try:
        view = memoryview(data)
        while view:  # an unbuffered pipe may take only part of it
            view = view[pipe.write(view[:65536]) or 0:]
        pipe.close()
    except (OSError, ValueError):  # git exited or was killed first
        pass


def _put(chunks: queue.Queue, item, stop: threading.Event) -> None:
    """Bounded queue: a slow consumer holds git back; gives up when the consumer is gone."""
    while not stop.is_set():
        try:
            chunks.put(item, timeout=0.5)
            return
        except queue.Full:
            continue


def _pump_stdout(pipe, chunks: queue.Queue, active: list, stop: threading.Event) -> None:
    try:
        while chunk := pipe.read(65536):
            active[0] = time.monotonic()
            _put(chunks, chunk, stop)
    except (OSError, ValueError):
        pass
    finally:
        _put(chunks, None, stop)


def _pump_stderr(pipe, tail: bytearray, active: list, progress) -> None:
    """Keep the last 16 000 bytes and report `--progress` lines (they end with \\r or \\n)."""
    line, last = b"", None
    try:
        while chunk := pipe.read(4096):
            active[0] = time.monotonic()
            tail += chunk
            del tail[:-16000]
            parts = re.split(rb"[\r\n]", line + chunk)
            line = parts.pop()
            for part in parts:
                found = PROGRESS.match(part.decode("utf-8", "replace"))
                if found and progress is not None and (found[1], found[2]) != last:
                    last = found[1], found[2]
                    progress(found[1], min(int(found[2]), 100))
    except (OSError, ValueError):
        pass


def _stderr_text(tail: bytearray) -> str:
    """The last meaningful stderr lines, progress lines left out."""
    lines = [x.strip() for x in re.split(r"[\r\n]+", bytes(tail).decode("utf-8", "replace")) if x.strip()]
    lines = [x for x in lines if not PROGRESS.match(x)] or lines
    return " ".join(lines[-3:])[-500:]


def git_stream(args: list[str], cwd: Path | None = None, *, input: bytes | None = None,
               stall: float = 300, limit: float = 6 * 3600, progress=None, check=None):
    """Run a long git command and yield its stdout as raw chunks (<= 64 KiB).

    `progress(stage, percent)` follows git's `--progress` lines. `check()` runs about once a second;
    when it raises, the process tree is killed and the exception propagates. Killed too: when no
    byte arrives for `stall` seconds, past `limit`, or when the consumer stops early. The command
    is refused (or git missing) at the call; the process starts with the first chunk asked for."""
    return _stream_run(_git_command(args), args, cwd, input, stall, limit, progress, check)


def _stream_run(command: list[str], args: list[str], cwd, input, stall, limit, progress, check):
    try:
        proc = subprocess.Popen(command, cwd=cwd, env=git_env(), bufsize=0,
                                stdin=subprocess.PIPE if input else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **osdep.group_options())
    except FileNotFoundError:
        raise GitMissing(NO_GIT) from None
    started = time.monotonic()
    active, tail, stop = [started], bytearray(), threading.Event()
    chunks: queue.Queue = queue.Queue(maxsize=64)
    threads = [threading.Thread(target=_pump_stdout, args=(proc.stdout, chunks, active, stop), daemon=True),
               threading.Thread(target=_pump_stderr, args=(proc.stderr, tail, active, progress), daemon=True)]
    if input:
        threads.append(threading.Thread(target=_pump_stdin, args=(proc.stdin, input), daemon=True))
    for thread in threads:
        thread.start()
    checked = started
    try:
        while True:
            try:
                chunk = chunks.get(timeout=1)
            except queue.Empty:
                chunk = b""
            now = time.monotonic()
            if chunk:  # time the consumer spent is not git's silence
                active[0] = now
            if check is not None and now - checked >= 1:
                checked = now
                check()
            if chunk is None:
                break
            if not chunk and now - active[0] > stall:
                raise RuntimeError(f"git {args[0]} 응답 없음({int(stall)}초)")
            if now - started > limit:
                raise RuntimeError(f"git {args[0]} 시간 초과")
            if chunk:
                yield chunk
        proc.wait()
        threads[1].join(5)
        if proc.returncode != 0:
            raise RuntimeError(f"git {args[0]} 실패: {_stderr_text(tail)}")
    finally:
        stop.set()
        if proc.poll() is None:
            osdep.kill_tree(proc.pid, True)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            proc.wait(10)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe:
                with contextlib.suppress(OSError, ValueError):
                    pipe.close()


DEFAULT_PAGES = 50  # pages a website source collects when its entry names none


def pages_of(entry: dict) -> int:
    """The pages a website source collects: its `max_pages`, else DEFAULT_PAGES (a hand-written entry may leave it
    out), kept within 1-500. Raises ValueError for a value that is not a number."""
    return min(max(int(entry.get("max_pages") or DEFAULT_PAGES), 1), 500)


def add(project: Project, target: str, name: str | None = None,
        exclude: list[str] | None = None, include: list[str] | None = None,
        verify: bool = True, max_pages: int | None = None, kind: str | None = None,
        analytics: bool | None = None, proxy: bool = True, live: bool = False, agreed: bool = False,
        render: dict | None = None, mail_scope: dict | None = None, mail_copy: bool = False) -> dict:
    """`live` reads the site at question time (design-live-web §3); turning it on needs `agreed`.
    `render` (a website only): the settings of reading JavaScript-drawn pages with the PC's browser
    (webrender.check_settings), given only after the person agreed to it.
    `kind="files"` makes an empty bundle for uploaded files; `target` is then not used.
    `analytics` turns repository analytics on for a repository (every branch, full history), so that
    branches made or deleted on the server follow without a further step; False records that this
    was declined."""
    config = project.load()
    if name is not None and slug(name) == "wiki":
        raise SystemExit("wiki 는 위키가 쓰는 이름입니다. 다른 이름을 지정하세요 (--name).")
    if kind == "files":
        from . import uploads  # uploads -> ingest -> sources

        entry = uploads.new_bundle(project, config, name, exclude, include)
        config["sources"].append(entry)
        project.save(config)
        return entry
    target = target.strip().strip("\"'")
    site = target.startswith(("http://", "https://")) and not looks_like_repo(target)
    if max_pages is not None and not site:
        raise SystemExit("--max-pages 는 웹사이트에만 쓸 수 있습니다")
    if live and not site:
        raise SystemExit(NOT_LIVE)
    if live and not agreed:
        raise SystemExit(NEED_AGREED)
    if render is not None and not site:
        raise SystemExit(NOT_RENDER)
    local = Path("." if site else target).expanduser()
    try:
        exists = local.exists()
    except OSError as exc:  # an unreachable network share raises on Windows (Python 3.11)
        raise SystemExit(f"폴더에 접근할 수 없습니다: {target} ({exc.strerror})") from None
    mailbox_file = exists and local.is_file() and local.suffix.lower() in (".pst", ".ost")
    if exists and not local.is_dir() and not mailbox_file:
        raise SystemExit(f"폴더가 아닙니다: {target}")
    if not site and not local.is_dir() and not mailbox_file and not REMOTE.match(target):
        # `data/sales` also reads as owner/repo; a mistyped path must not become a repository.
        if (target.startswith(("/", ".", "~")) or WINDOWS_PATH.match(target)
                or Path(target.split("/")[0]).is_dir()):
            raise SystemExit(f"폴더가 없습니다: {target}  "
                             "(GitHub 저장소라면 https://github.com/owner/repo 형식으로 적으세요)")
    if site:
        if include:
            raise SystemExit("웹사이트에는 include 를 쓸 수 없습니다 (--exclude 를 쓰세요)")
        entry, default = _site(target, verify, DEFAULT_PAGES if max_pages is None else max_pages, proxy, render)
    elif mailbox_file:  # an Outlook data file: read by itself, its folder is not walked (mailbox.py)
        if include:
            raise SystemExit("Outlook 데이터 파일에는 include 를 쓸 수 없습니다")
        full = local.resolve()
        entry = {"type": "folder", "path": str(full.parent), "file": full.name}
        entry.update(mail_options(full, mail_scope, mail_copy))
        default = full.stem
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
        if analytics is not None:
            entry["analytics"] = {} if analytics else False  # {}: the defaults of `config.ANALYTICS_DEFAULTS`
        default = url.removesuffix(".git").rsplit("/", 1)[-1]
    used = {"wiki", *(s["name"] for s in config["sources"])}  # a folder called wiki becomes wiki_2
    base = slug(name or default)
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    entry = {"name": candidate, **entry}
    if live:
        if not live_capable(entry):
            raise SystemExit(NOT_LIVE)
        entry.update(live=True, live_agreed=_now())
    if exclude:
        entry["exclude"] = exclude
    if include:
        entry["include"] = include
    config["sources"].append(entry)
    project.save(config)
    return entry


OUTLOOK_LIVE = "outlook-live"


def add_outlook_live(project: Project, store: str | None = None, name: str | None = None, consent: bool = False,
                     windows: bool | None = None, options: dict | None = None, *, file_path: str | None = None) -> dict:
    """Register mail read through the running classic Outlook (outlook_live.py; experimental). Refused
    without `consent` (the time of it is recorded on the source) and off Windows. `store`: the
    display name of one Outlook store (data file or mailbox), or None for every store. `options`:
    folders, months or since, attachments (outlook_live.settings). A path selects one open PST or OST
    by its file name and directory, regardless of its Outlook display name."""
    from . import outlook_live

    try:
        values = outlook_live.settings(options or {})
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if consent is not True:
        raise SystemExit(outlook_live.NO_CONSENT)
    if not (outlook_live.on_windows() if windows is None else windows):
        raise SystemExit(outlook_live.NOT_WINDOWS)
    store = " ".join(str(store or "").split())[:200] or None
    config = project.load()
    if name is not None and slug(name) == "wiki":
        raise SystemExit("wiki 는 위키가 쓰는 이름입니다. 다른 이름을 지정하세요 (--name).")
    def same_store(source: dict) -> bool:
        existing = source.get("outlook_file")
        if file_path:
            return bool(existing) and osdep.path_key(existing, "windows") == osdep.path_key(file_path, "windows")
        return not existing and (source.get("store") or None) == store

    if any(s.get("type") == OUTLOOK_LIVE and same_store(s) for s in config["sources"]):
        raise SystemExit("같은 Outlook 저장소를 읽는 자료가 이미 있습니다.")
    used = {"wiki", *(s["name"] for s in config["sources"])}
    label = Path(file_path).stem if file_path else store
    base = slug(name or (f"outlook_{label}" if label else "outlook"))
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    entry = outlook_live.apply({"name": candidate, "type": OUTLOOK_LIVE, "consent": True, "consent_at": _now()}, values)
    if file_path:
        entry["outlook_file"] = file_path
    elif store:
        entry["store"] = store
    config["sources"].append(entry)
    project.save(config)
    return entry


def set_outlook_live(project: Project, name: str, options: dict) -> dict:
    """Change the folders, the date window or the attachment reading of an 'outlook-live' source."""
    from . import outlook_live

    try:
        values = outlook_live.settings(options)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    if entry.get("type") != OUTLOOK_LIVE:
        raise SystemExit("Outlook 앱에서 읽는 자료가 아닙니다.")
    outlook_live.apply(entry, values)
    project.save(config)
    return entry


def add_bundle_in_step(project: Project, name: str) -> dict:
    """Add an empty bundle of uploaded files without making a warehouse look out of date: it holds
    nothing yet, so a quick sync may still read only what is added to it. A warehouse that was
    already behind `project.yaml` stays so."""
    try:
        before, built = project.config_path.stat(), project.warehouse.stat().st_mtime_ns
    except OSError:  # no warehouse yet: the first sync reads everything anyway
        return add(project, "", name, kind="files")
    entry = add(project, "", name, kind="files")
    if before.st_mtime_ns <= built:
        os.utime(project.config_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    return entry


def adopt_repositories(project: Project) -> list[str]:
    """Turn analytics on for repositories registered by an earlier version, which recorded no
    choice. One that was switched off says `analytics: false` and stays off. The file's time is
    kept, so that the warehouse is not reported as out of date by this alone."""
    config = project.load()
    found = [s for s in config["sources"] if s.get("type") == "github" and "analytics" not in s]
    if not found:
        return []
    before = project.config_path.stat()
    for source in found:
        source["analytics"] = {}
    project.save(config)
    os.utime(project.config_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    return [source["name"] for source in found]


class NeedsRender(SystemExit):
    """The start page is drawn by JavaScript: it can be read only with rendered mode turned on.
    `short`: the words for the screen, which offers the switch itself."""

    def __init__(self, message: str, short: str):
        super().__init__(message)
        self.short = short


NOT_RENDER = "브라우저로 그려 읽기는 웹사이트 자료에만 쓸 수 있습니다."


def _site(target: str, verify: bool, max_pages: int, proxy: bool = True,
          render: dict | None = None) -> tuple[dict, str]:
    """The project.yaml entry of a website and its default name."""
    from . import website, webrender  # website -> ingest -> sources

    if type(max_pages) is not int or not 1 <= max_pages <= 500:
        raise SystemExit("--max-pages 는 1에서 500 사이의 정수입니다")
    extra: dict = {}
    if render is not None:
        try:
            extra["render"] = webrender.entry_of(render)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
    # An SPA route after the address (#!/page, #/page) is kept for drawing the start page; the
    # address itself, its scope and its file names stay without it.
    fragment = target.strip().partition("#")[2]
    if fragment and re.fullmatch(r"[!/][^\s#]{0,400}", fragment):
        extra["fragment"] = "#" + fragment
    with website.direct_only(not proxy):
        try:
            url = website.normalize(target)
            parts = urlsplit(url)
            host = parts.hostname
            # DNS only, even without verification: records whether this is an intranet host.
            network = website.probe(host, parts.port or (443 if parts.scheme == "https" else 80),
                                    parts.scheme)
        except (ValueError, RuntimeError, website.Unresolvable) as exc:
            raise SystemExit(str(exc)) from None
        if verify:
            try:
                url = website.check(url, network, extra or None)
            except website.JsOnly as exc:
                raise NeedsRender(f"웹사이트를 확인할 수 없습니다: {exc}. 이 주소는 페이지를 JavaScript로 그립니다"
                                  " - 이 PC의 Edge/Chrome으로 그려 읽으려면 --render auto 를 붙여 다시 추가하세요",
                                  f"웹사이트를 확인할 수 없습니다: {exc}") from None
            except RuntimeError as exc:
                raise SystemExit(f"웹사이트를 확인할 수 없습니다: {exc}  "
                                 "(확인 없이 추가하려면 --no-verify)") from None
    folder = f"{slug(host)[:40]}_{hashlib.sha1(url.encode()).hexdigest()[:8]}"
    return {"type": "site", "url": url, "dir": folder, "network": network,
            "max_pages": max_pages, **({} if proxy else {"proxy": False}), **extra}, host


NOT_LIVE = "실시간으로 읽기는 웹사이트 자료에만 쓸 수 있습니다."
NEED_AGREED = "동의가 필요합니다."


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def live_capable(entry: dict) -> bool:
    """Only a website that is not a code host (design-live-web §3; checked again here in code)."""
    if entry.get("type") != "site":
        return False
    host = (urlsplit(str(entry.get("url") or "")).hostname or "").lower()
    return bool(host) and not (host == "github.com" or host.endswith(".github.com")) \
        and not looks_like_repo(str(entry.get("url") or ""))


def live_agreed(entry: dict) -> bool:
    """On only with the consent time recorded; a hand-edited `live: true` alone reads as off."""
    return entry.get("live") is True and isinstance(entry.get("live_agreed"), str) and bool(entry["live_agreed"]) \
        and live_capable(entry)


def set_live(project: Project, name: str, live: bool, agreed: bool = False) -> dict:
    """Switch `live` of one website source. On needs `agreed`; off needs nothing and drops both keys."""
    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    if not live_capable(entry):
        raise SystemExit(NOT_LIVE)
    if live:
        if not agreed:
            raise SystemExit(NEED_AGREED)
        if not live_agreed(entry):
            entry["live"], entry["live_agreed"] = True, _now()
    else:
        entry.pop("live", None)
        entry.pop("live_agreed", None)
    project.save(config)
    return entry


LIVE_NUMBERS = {"live_pages": (1, 100), "live_requests": (1, 200), "live_seconds": (10, 600), "live_mb": (1, 100)}
LIVE_WORDS = {"live_pages": "쪽수", "live_requests": "요청 수", "live_seconds": "시간(초)", "live_mb": "용량(MB)"}


def set_live_options(project: Project, name: str, options: dict) -> dict:
    """The search address and the budgets of live reading of one website source (design-live-web §14).
    `None` removes a value (the default applies). Raises ValueError in Korean."""
    from . import live

    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    if not live_capable(entry):
        raise ValueError(NOT_LIVE)
    for key, value in options.items():
        if key == "search":
            if value is None or value == "":
                entry.pop("search", None)
            else:
                entry["search"] = live.check_template(entry, value)
        elif key in LIVE_NUMBERS:
            low, high = LIVE_NUMBERS[key]
            if value is None:
                entry.pop(key, None)
            elif type(value) is int and low <= value <= high:
                entry[key] = value
            else:
                raise ValueError(f"{LIVE_WORDS[key]}는 {low}에서 {high} 사이의 정수입니다.")
        else:
            raise ValueError(f"바꿀 수 없는 항목입니다: {key[:40]}")
    project.save(config)
    return entry


def set_render(project: Project, name: str, render: dict | None) -> dict:
    """Turn reading JavaScript-drawn pages of one website on (settings already agreed to) or off."""
    from . import webrender

    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    if entry.get("type") != "site":
        raise SystemExit(NOT_RENDER)
    if render is None:
        entry.pop("render", None)
    else:
        try:
            now = webrender.entry_of(render)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        before = webrender.settings(entry)
        entry["render"] = {**now, "agreed": before["agreed"]} if before else now
    project.save(config)
    return entry


def mail_options(path: Path, mail_scope, mail_copy: bool) -> dict:
    """What of an Outlook data file is read: `mail_scope` (mailbox.scope_of) when one was picked,
    `mail_copy` only for a file a snapshot may be made of (pst_open.COPY_CEILING)."""
    from . import mailbox, pst_open

    found = {}
    if mail_scope is not None:
        found["mail_scope"] = mailbox.scope_of(mail_scope)
    if mail_copy:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if not pst_open.copy_allowed(size):
            raise SystemExit(pst_open.COPY_TOO_BIG.format(ceiling=pst_open.sized(pst_open.COPY_CEILING),
                                                          size=pst_open.sized(size)))
        found["mail_copy"] = True
    return found


def set_mail_scope(project: Project, name: str, mail_scope, mail_copy: bool = False) -> dict:
    """Change the folders and period (and the snapshot option) of a registered Outlook data file."""
    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    if entry.get("type") != "folder" or not entry.get("file"):
        raise SystemExit("Outlook 데이터 파일(.pst/.ost) 자료가 아닙니다")
    found = mail_options(Path(entry["path"]) / entry["file"], mail_scope, mail_copy)
    entry.pop("mail_scope", None)
    entry.pop("mail_copy", None)
    entry.update(found)
    project.save(config)
    return entry


def remove(project: Project, name: str) -> dict:
    """Drop one entry from project.yaml. Files, including a clone cache, are left alone; the
    uploaded files of a `files` bundle and the wiki copy of a repository (gitwiki) are deleted."""
    config = project.load()
    entry = next((s for s in config["sources"] if s["name"] == name), None)
    if entry is None:
        raise SystemExit(f"없는 대상입니다: {name}")
    config["sources"].remove(entry)
    if entry.get("type") == "github" and not any(
            s.get("type") == "github" and s.get("dir") == entry.get("dir") for s in config["sources"]):
        from . import gitwiki

        gitwiki.forget(project, entry)  # askdb's copy of the wiki goes with it (the code's clone stays)
    if entry.get("type") == "files" and not any(
            s.get("type") == "files" and s.get("dir") == entry.get("dir") for s in config["sources"]):
        from . import uploads

        uploads.drop_bundle(project, entry)  # first: if it fails the source stays and can be retried
    project.save(config)
    if entry.get("file") or entry.get("type") == OUTLOOK_LIVE:  # what was read of mail is not kept for a source that is gone
        from . import mailbox

        mailbox.forget(project.root / mailbox.STORE_DIR, name)
    return entry


def resolve(project: Project, source: dict, pull: bool = True, progress=None,
            report=None) -> Path:
    """Return the directory to ingest, cloning, updating or crawling remote sources."""
    if source["type"] == "folder":
        path = Path(source["path"])
        if not path.is_dir():
            raise RuntimeError(f"폴더가 없습니다: {path}")
        if source.get("file") and not (path / str(source["file"])).is_file():
            raise RuntimeError(f"파일이 없습니다: {path / str(source['file'])}")
        return path
    if source["type"] == "files":
        from . import uploads

        return uploads.bundle_dir(project, source)
    if source["type"] == OUTLOOK_LIVE:  # no folder: ingest reads it through outlook_live
        raise RuntimeError("Outlook 앱에서 읽는 자료에는 폴더가 없습니다")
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
        git(["fetch", "--depth", "2000", "--no-recurse-submodules", "origin"], cwd=target)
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


# --- comparing revisions (read-only; design 0.7 §5.2) -------------------------------------------

HEX40 = re.compile(r"[0-9a-f]{40}")
BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}")
# Nothing a repository or the user's git settings name may run: no external diff, no textconv.
DIFF = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--ignore-submodules=all"]
REF_KINDS = {"refs/heads/": "branch", "refs/remotes/": "remote", "refs/tags/": "tag"}


def git_root(project: Project, source: dict) -> Path | None:
    """Where the repository behind a source is: askdb's clone, or the registered folder when it
    is one itself. None when there is none to compare in."""
    if source.get("type") == "github":
        folder = str(source.get("dir", ""))
        if not re.fullmatch(r"[\w][\w.-]*", folder) or ".." in folder:
            return None
        root = project.repos / folder
    elif source.get("type") == "folder":
        root = Path(source["path"])
    else:
        return None
    try:
        return root if (root / ".git").exists() else None
    except OSError:  # an unreachable network share
        return None


def local_root(project: Project, source: dict) -> Path | None:
    """Where the files of a source are on disk now, for reading only: no clone, fetch, reset or
    git call. None for a website, a clone that is not there, or a bad folder name."""
    kind = source.get("type")
    if kind == "folder":
        return Path(source["path"])
    if kind == "files":
        from . import uploads

        try:
            return uploads.bundle_dir(project, source)
        except RuntimeError:
            return None
    if kind == "github":
        folder = str(source.get("dir", ""))
        if not re.fullmatch(r"[\w][\w.-]*", folder) or ".." in folder:
            return None
        return project.repos / folder
    return None


def refs(root: Path) -> list[dict]:
    """Branches, remote branches and tags as {"name", "kind", "sha"}."""
    out = git(["for-each-ref", "--count=500", "--format=%(objectname)%00%(refname)",
               "refs/heads", "refs/remotes", "refs/tags"], cwd=root, timeout=60)
    found = []
    for line in out.split("\n"):
        sha, _, full = line.partition("\0")
        for prefix, kind in REF_KINDS.items():
            if full.startswith(prefix) and not (kind == "remote" and full.endswith("/HEAD")):
                found.append({"name": full[len(prefix):], "kind": kind, "sha": sha})
    return found


def _revisions(a: str, b: str) -> list[str]:
    if not (HEX40.fullmatch(a) and HEX40.fullmatch(b)):  # so none can be read as an option
        raise RuntimeError("커밋은 40자리 해시여야 합니다.")
    return [a, b]


def changed(root: Path, a: str, b: str) -> list[dict]:
    """The files that differ between two commits: {"path", "status", "added", "deleted", "binary"}."""
    revisions = [*_revisions(a, b), "--"]
    status = git([*DIFF, "--name-status", "-z", *revisions], cwd=root, timeout=60).split("\0")
    counts = {}
    for record in git([*DIFF, "--numstat", "-z", *revisions], cwd=root, timeout=60).split("\0"):
        if record:
            added, deleted, path = record.split("\t", 2)
            counts[path] = added, deleted
    found = []
    for letter, path in zip(status[::2], status[1::2]):
        added, deleted = counts.get(path, ("0", "0"))
        found.append({"path": path, "status": letter if letter in ("A", "D") else "M",
                      "added": int(added) if added.isdigit() else 0,
                      "deleted": int(deleted) if deleted.isdigit() else 0, "binary": added == "-"})
    return found


def patch(root: Path, a: str, b: str, path: str, context: int) -> str:
    """The unified diff of one file; `path` is one that `changed` listed."""
    out = git([*DIFF, f"--unified={context}", *_revisions(a, b), "--", path], cwd=root, timeout=60)
    # Where a file became a folder the pathspec takes what is inside too, which may be hidden:
    # only the leading section(s) of this very file are kept (a type change has two).
    sections = re.split(r"(?m)^(?=diff --git )", out)
    first = next((s for s in sections if s), "")
    header = first.split("\n", 1)[0]
    return "".join(s for s in sections if s.split("\n", 1)[0] == header)


def remote_branches(url: str) -> list[str]:
    """Branch names of a remote repository; reads it, writes nothing."""
    out = git(["ls-remote", "--heads", "--", url], timeout=60)
    names = [line.split("\t", 1)[1].removeprefix("refs/heads/") for line in out.split("\n") if "\t" in line]
    return names[:500]


def fetch_branch(root: Path, branch: str) -> None:
    """Bring one remote branch into askdb's own clone (never a folder of the user's)."""
    if (not BRANCH.fullmatch(branch) or any(part in branch for part in ("..", "//", "@{"))
            or branch.endswith(("/", ".", ".lock"))):
        raise RuntimeError("브랜치 이름이 올바르지 않습니다.")
    # The refspec starts with "+refs/heads/", so the name can never be read as an option.
    # An analytics clone (deeper or complete) is never made shallow again: --depth only on a shallow one.
    depth = ["--depth", "2000"] if (root / ".git" / "shallow").is_file() else []
    git(["fetch", *depth, "--no-tags", "--no-recurse-submodules", "origin",
         f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], cwd=root)
