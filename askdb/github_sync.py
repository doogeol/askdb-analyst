"""The GitHub issues, pull requests and Projects of a `github` source: settings, token, runs, status, ingest hook.

Read-only (see `gh_http`). The token lives in the vault only (ref `github:<host>`); this module's files
(`state.json`, `auth.json`) hold none. Everything fetched is written under `<repos>/_gh/<dir>/out/` as
Markdown, which the normal ingest reads with the prefix `github/`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from . import gh_fetch, gh_http, gh_render, osdep, sources, vault
from .gh_api import Budget, Client, write_scopes
from .gh_fetch import Target
from .gh_http import GhError

KEYS = ("issues", "pulls", "projects", "comments", "releases")
ON_GITHUB = {"issues": True, "pulls": False, "projects": True, "comments": True, "releases": False}
ON_OTHER = {key: False for key in KEYS}
LABEL, LABEL_OK = "github", "github:write-ok"
STALE_LOCK = 15 * 60
WORDS = {"issues": "이슈", "pulls": "PR", "projects": "프로젝트", "comments": "댓글 포함", "releases": "릴리스"}
_jobs: dict[str, "Job"] = {}
_jobs_lock = threading.Lock()


# --- settings and target ---------------------------------------------------------------------------------------

def target(entry) -> Target | None:
    """Host, owner and repository of a `github` source whose address is exactly owner/repo; else None."""
    if not isinstance(entry, dict) or entry.get("type") != "github" or not isinstance(entry.get("url"), str):
        return None
    found = sources.REMOTE.match(entry["url"].strip())
    if not found:
        return None
    parts = found["path"].strip("/").removesuffix(".git").split("/")
    if len(parts) != 2 or not all(sources.SEGMENT.fullmatch(p) and ".." not in p for p in parts):
        return None
    host = found["host"].lower()
    if found["ssh"] and host.count(":") == 1 and not host.startswith("["):
        host = host.split(":")[0]  # an ssh port is not the web port
    api = gh_http.api_for(host, "http" if (found["web"] or "").startswith("http://") else "https")
    return Target(api.host, parts[0], parts[1], api, gh_http.ref_of(api))


def normalise(value) -> dict:
    """The switches of a `github:` setting; only the given keys. ValueError (Korean) for anything else."""
    if not isinstance(value, dict):
        raise ValueError("github 설정은 켜기/끄기 항목의 묶음이어야 합니다.")
    unknown = [str(key) for key in value if key not in KEYS]
    if unknown:
        raise ValueError(f"알 수 없는 GitHub 설정입니다: {', '.join(unknown)}")
    for key, one in value.items():
        if type(one) is not bool:
            raise ValueError(f"GitHub 설정 '{WORDS[key]}' 은(는) 켜기 또는 끄기여야 합니다.")
    return dict(value)


def settings_of(entry) -> dict:
    """Every switch, filled with the default of its host (github.com: 이슈·댓글·프로젝트 on; elsewhere all off)."""
    found = target(entry)
    base = dict(ON_GITHUB if found is None or found.host == "github.com" else ON_OTHER)
    if isinstance(entry, dict) and "github" in entry:
        try:
            base.update(normalise(entry["github"]))
        except ValueError:
            pass
    return base


CACHE_FOLDER = "_gh"  # under project.repos; a clone folder always holds "__", so no repository is ever named so


def cache_dir(project, entry) -> Path:
    folder = str(entry.get("dir", ""))
    if not re.fullmatch(r"[\w][\w.-]*", folder) or ".." in folder:
        raise ValueError("캐시 폴더 이름이 올바르지 않습니다.")
    new = project.repos / CACHE_FOLDER / folder
    _migrate(project.repos / f"{folder}.gh", new)
    return new


def _migrate(old: Path, new: Path) -> None:
    """Move a cache of an earlier version (`repos/<dir>.gh`, a name a clone of `<repo>.gh` can also have) to
    `repos/_gh/<dir>`, only when it is not a git clone and holds the cache's own files."""
    try:
        if new.exists() or not old.is_dir() or osdep.is_link(old) or (old / ".git").exists():
            return
        if not any((old / mark).exists() for mark in ("auth.json", "state.json", "out")):
            return
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new)
    except OSError:
        pass


# --- files of the cache -------------------------------------------------------------------------------------------

def _auth(cache: Path) -> dict:
    try:
        data = json.loads((cache / "auth.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_auth(cache: Path, data: dict) -> None:
    gh_render.write_if_changed(cache / "auth.json", json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1))


def _item(t: Target) -> dict:
    """The vault item of this host (no value is returned from here)."""
    item = vault.load().get(t.ref)
    return item if isinstance(item, dict) and item.get("origin") == t.api.origin and item.get("value") else {}


class _Lock:
    def __init__(self, path: Path):
        self.path, self.held = path, False

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                except OSError:
                    continue
                if age <= STALE_LOCK:
                    return False
                try:
                    os.unlink(self.path)
                except OSError:
                    return False
                continue
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.write(f"{os.getpid()} {int(time.time())}")
            self.held = True
            return True
        return False

    def touch(self) -> None:
        try:
            os.utime(self.path)
        except OSError:
            pass

    def release(self) -> None:
        if self.held:
            self.held = False
            try:
                os.unlink(self.path)
            except OSError:
                pass


def _busy(cache: Path) -> bool:
    try:
        return time.time() - (cache / "lock").stat().st_mtime <= STALE_LOCK
    except OSError:
        return False


# --- one run ------------------------------------------------------------------------------------------------------------

class Job:
    def __init__(self):
        self.stop = threading.Event()
        self.progress: dict | None = None
        self.began = time.monotonic()
        self.thread: threading.Thread | None = None


def _execute(project, entry, budget: Budget, stop=None, on_progress=None, full: bool = False):
    """Fetch under the lock. Returns the Result, or None when nothing was done (all off, or another run holds the lock)."""
    t, settings = target(entry), settings_of(entry)
    if t is None or not any(settings.values()):
        return None
    cache = cache_dir(project, entry)
    if (cache / ".git").exists():
        return gh_fetch.Result(complete=False, errors=[{"kind": "failed", "text": "이 폴더는 git 저장소여서 쓰지 않습니다."}])
    lock = _Lock(cache / "lock")
    if not lock.acquire():
        return None
    try:
        state = gh_fetch.load_state(cache)
        auth = _auth(cache)
        item = _item(t)
        token = item.get("value") if item else None
        made = item.get("created_at") if item else None
        if token:
            vault.remember(token)
        if auth.get("token_at") != made:  # a new token: what was known of the old one is gone
            auth = {"token_at": made, "kind": "unknown", "scopes": None, "write": False, "lost": False, "sso": False}
        if token and (auth.get("lost") or auth.get("sso")):
            kind = "sso" if auth.get("sso") else "auth"
            res = gh_fetch.Result(complete=False, errors=[{"kind": kind, "text": gh_http.MESSAGES[kind]}])
            state["errors"], state["last"] = res.errors, {"at": datetime.now().isoformat(timespec="seconds"),
                                                          "ok": False, "complete": False, "error": res.error}
            gh_fetch.save_state(cache, state)
            return res
        client = Client(t.api, token, state, budget, stop)

        def progress(info: dict) -> None:
            lock.touch()
            if on_progress:
                on_progress(info)
        res = gh_fetch.run(client, t, settings, cache, progress, item.get("label") == LABEL_OK, full)
        if token:
            if res.scope:
                auth.update({"scopes": res.scopes, "write": res.scope == "write_scopes",
                             "kind": "classic" if res.scopes is not None else "fine"})
            kinds = {e["kind"] for e in res.errors}
            auth["lost"], auth["sso"] = "auth" in kinds, "sso" in kinds
        _save_auth(cache, auth)
        return res
    finally:
        lock.release()


def _small() -> Budget:
    return Budget(requests=100, seconds=60, issues=5000, comments=20000)


def _failure(cache: Path, text: str) -> None:
    """A run that broke: say so in the state (never raise to the caller)."""
    try:
        state = gh_fetch.load_state(cache)
        error = {"kind": "failed", "text": vault.scrub(text)[:250]}
        state["errors"], state["last"] = [error], {"at": datetime.now().isoformat(timespec="seconds"),
                                                   "ok": False, "complete": False, "error": error}
        gh_fetch.save_state(cache, state)
    except Exception:
        pass


def start(project, entry, full: bool = False) -> bool:
    """A background run (up to 4,000 requests, 5,000 issues, 20,000 comments). False when one is running."""
    if target(entry) is None:
        return False
    cache = cache_dir(project, entry)
    key = str(cache)
    with _jobs_lock:
        old = _jobs.get(key)
        if (old and old.thread and old.thread.is_alive()) or _busy(cache):
            return False
        job = Job()
        _jobs[key] = job

        def main() -> None:
            def progress(info: dict) -> None:
                done, total = info.get("done") or 0, info.get("total")
                eta = None
                spent = time.monotonic() - job.began
                if total and done > 0 and total > done and spent > 1:
                    eta = int(spent / done * (total - done))
                job.progress = {"phase": info.get("phase"), "done": done, "total": total, "eta_s": eta}
            try:
                _execute(project, entry, Budget(), job.stop, progress, full)
            except Exception as exc:  # a thread must not die with the text of a token in it
                _failure(cache, f"가져오기가 중단되었습니다 ({type(exc).__name__})")
            finally:
                job.progress = None
        job.thread = threading.Thread(target=main, name="github-fetch", daemon=True)
        job.thread.start()
    return True


def stop(project, entry) -> bool:
    with _jobs_lock:
        job = _jobs.get(str(cache_dir(project, entry)))
    if job and job.thread and job.thread.is_alive():
        job.stop.set()
        return True
    return False


def forget(project, entry) -> None:
    """Remove `_gh/<dir>` (the settings are all off). A running job is asked to stop first."""
    cache = cache_dir(project, entry)
    stop(project, entry)
    job = _jobs.get(str(cache))
    if job and job.thread and job.thread.is_alive():
        job.thread.join(5)
    base = (project.repos / CACHE_FOLDER).resolve()
    if cache.is_dir() and not osdep.is_link(cache) and not (cache / ".git").exists() and cache.resolve().parent == base:
        shutil.rmtree(cache, ignore_errors=True)


# --- the token -----------------------------------------------------------------------------------------------------------

def _check_token(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[\x21-\x7e]{1,400}", value.strip()):
        raise ValueError("토큰은 공백과 줄바꿈이 없는 한 줄(400자까지)이어야 합니다.")
    return value.strip()


def _probe(project, entry, t: Target, token: str, made: str | None) -> None:
    """One read of the repository to learn what the token is (never a write, never a scope test)."""
    cache = cache_dir(project, entry)
    cache.mkdir(parents=True, exist_ok=True)
    state = gh_fetch.load_state(cache)
    client = Client(t.api, token, state, Budget(requests=3, seconds=60))
    auth = {"token_at": made, "kind": "unknown", "scopes": None, "write": False, "lost": False, "sso": False}
    error = None
    try:
        client.one(f"/repos/{gh_http.seg(t.owner)}/{gh_http.seg(t.repo)}")
        auth.update({"scopes": client.scopes, "kind": "classic" if client.scopes is not None else "fine",
                     "write": bool(write_scopes(client.scopes))})
    except GhError as exc:
        error = {"kind": exc.kind, "text": exc.message}
        auth["lost"], auth["sso"] = exc.kind == "auth", exc.kind == "sso"
    except Exception as exc:  # Limited and the like
        error = {"kind": "failed", "text": f"토큰을 확인하지 못했습니다 ({type(exc).__name__})"}
    state["errors"] = [error] if error else []
    if not error and (state.get("last") or {}).get("error"):  # a token that works clears an old complaint
        state["last"] = {**state["last"], "error": None, "ok": True}
    if error:
        state["last"] = {"at": datetime.now().isoformat(timespec="seconds"), "ok": False, "complete": False, "error": error}
    gh_fetch.save_state(cache, state)
    _save_auth(cache, auth)


def set_token(project, entry, token) -> dict:
    """Keep the token in the vault (label `github`: a new token has no confirmation) and read the repository once."""
    t = target(entry)
    if t is None:
        raise ValueError("GitHub 저장소 주소가 아닙니다.")
    value = _check_token(token)
    vault.put(t.ref, "bearer", t.api.origin, value, use="github", label=LABEL)
    vault.remember(value)
    _probe(project, entry, t, value, _item(t).get("created_at"))
    return status(project, entry)


def drop_token(project, entry) -> dict:
    t = target(entry)
    if t is not None:
        vault.drop(t.ref)
        cache = cache_dir(project, entry)
        if cache.is_dir():
            _save_auth(cache, {"token_at": None, "kind": "unknown", "scopes": None, "write": False, "lost": False, "sso": False})
    return status(project, entry)


def confirm_write(project, entry) -> dict:
    """The person accepts a token that may write: the vault item is kept again with the label `github:write-ok`."""
    t = target(entry)
    if t is not None and _item(t):
        value = _item(t)["value"]
        vault.put(t.ref, "bearer", t.api.origin, value, use="github", label=LABEL_OK)
        cache = cache_dir(project, entry)
        auth = _auth(cache)
        if auth:
            auth["token_at"] = _item(t).get("created_at")  # the same token, kept again
            _save_auth(cache, auth)
    return status(project, entry)


# --- status ------------------------------------------------------------------------------------------------------------------

def _shared(project, t: Target) -> int:
    try:
        rows = project.load().get("sources") or []
    except (SystemExit, Exception):
        return 1
    return max(1, sum(1 for row in rows if (found := target(row)) is not None and found.ref == t.ref))


def status(project, entry) -> dict:
    """The JSON of the screen. No network; safe to poll."""
    t = target(entry)
    if t is None:
        return {"available": False}
    settings = settings_of(entry)
    cache = cache_dir(project, entry)
    state, auth = gh_fetch.load_state(cache), _auth(cache)
    item = _item(t)
    present = bool(item)
    described = vault.describe(t.ref) if present else {"present": False, "last4": None}
    matches = present and auth.get("token_at") == item.get("created_at")
    value = item.get("value") or ""
    kind = "classic" if value.startswith(("ghp_", "gho_", "ghu_")) else "fine" if value.startswith("github_pat_") \
        else (auth.get("kind") if matches and auth.get("kind") in ("classic", "fine") else "unknown")
    confirmed = item.get("label") == LABEL_OK
    with _jobs_lock:
        job = _jobs.get(str(cache))
    running = bool(job and job.thread and job.thread.is_alive())
    last = state.get("last") or {}
    limited = state.get("limited_until")
    now = time.time()
    if running:
        word = "running"
    elif matches and auth.get("write") and not confirmed:
        word = "write_scopes"
    elif matches and auth.get("lost"):
        word = "auth"
    elif matches and auth.get("sso"):
        word = "sso"
    elif isinstance(limited, (int, float)) and limited > now:
        word = "limited"
    elif last.get("error") and not last.get("ok"):
        word = "failed"
    else:
        word = "idle"
    try:
        ingested = (cache / "ingested").read_text(encoding="utf-8").strip()
    except OSError:
        ingested = ""
    counts = state.get("counts") or {}
    rate = (state.get("rate") or {}).get("core")
    return {
        "available": True, "host": t.host, "repo": f"{t.owner}/{t.repo}", "enterprise": t.host != "github.com",
        "settings": settings, "effective": {"projects": bool(settings["projects"] and present)},
        "token": {"present": present, "last4": described.get("last4"), "kind": kind,
                  "write": bool(matches and auth.get("write")), "write_confirmed": bool(present and confirmed),
                  "scopes": auth.get("scopes") if matches else None, "shared_with": _shared(project, t) if present else 0},
        "state": word, "counts": {"issues": counts.get("issues", 0), "pulls": counts.get("pulls", 0),
                                  "projects": counts.get("projects", 0)},
        "last_sync": last.get("at"), "complete": bool(last.get("complete")),
        "pending_ingest": bool(last.get("at") and (counts.get("issues") or counts.get("pulls") or counts.get("projects"))
                               and ingested < last["at"]),
        "rate": rate if isinstance(rate, dict) else None,
        "limited_until": limited if isinstance(limited, (int, float)) and limited > now else None,
        "progress": job.progress if running else None,
        "errors": [{"kind": e.get("kind"), "text": vault.scrub(str(e.get("text")))}
                   for e in state.get("errors") or [] if isinstance(e, dict)]}


# --- the ingest hook ----------------------------------------------------------------------------------------------------------

def _listed(project, source, cache: Path, settings: dict) -> list[tuple]:
    out = cache / "out"
    if not out.is_dir() or (cache / ".git").exists():
        return []
    folder = str(source.get("dir", ""))
    prefix = "github-api/" if (project.repos / folder / "github").exists() else "github/"
    t = target(source)
    top = {"issues": settings["issues"], "pulls": settings["pulls"],
           "projects": bool(settings["projects"] and t and _item(t))}
    roots = {"README-issues.md": settings["issues"] or settings["pulls"], "milestones.md": settings["issues"] or settings["pulls"],
             "releases.md": settings["releases"]}
    found = []
    for path in sorted(out.rglob("*.md")):
        rel = path.relative_to(out).as_posix()
        first = rel.split("/")[0]
        wanted = roots.get(rel) if "/" not in rel else top.get(first)
        if wanted and path.is_file() and not osdep.is_link(path):
            found.append((path, prefix + rel, None))
    return found


def used(project, source) -> bool:
    """Whether the person has turned this on for the source (changed a switch, kept a token or fetched once).
    Until then a sync never contacts the GitHub API: an existing source gets no new traffic by itself."""
    if isinstance(source, dict) and "github" in source:
        return True
    try:
        return cache_dir(project, source).is_dir()
    except ValueError:
        return False


def ingest_entries(project, source, pull, progress, report) -> list[tuple]:
    """Entries (path, rel, reason) of the fetched documents of a `github` source, for `ingest.load_configured`.
    With `pull` a small incremental fetch runs first (≤ 100 requests, ≤ 60 s) once the feature is `used`;
    it never raises."""
    t = target(source)
    if t is None:
        return []
    settings = settings_of(source)
    if not any(settings.values()):
        return []
    try:
        cache = cache_dir(project, source)
    except ValueError:
        return []
    if pull and used(project, source):
        try:
            res = _execute(project, source, _small())
            if res is None and _busy(cache):
                report("(GitHub)", "다른 작업이 GitHub 내용을 가져오는 중이라 지금 있는 내용을 읽었습니다")
            elif res is not None:
                for error in res.errors:
                    report("(GitHub)", vault.scrub(f"GitHub 가져오기 실패: {error.get('text')}")[:250])
                if res.limited_until:
                    report("(GitHub)", "GitHub 요청 한도에 도달해 다음 동기화에서 이어서 가져옵니다")
                elif not res.complete and not res.errors:
                    report("(GitHub)", "GitHub 내용을 일부만 가져왔습니다. 다음 동기화에서 이어집니다")
        except Exception as exc:
            report("(GitHub)", vault.scrub(f"GitHub 가져오기 실패: {type(exc).__name__}")[:250])
    try:
        found = _listed(project, source, cache, settings)
        if found:
            gh_render.write_if_changed(cache / "ingested", datetime.now().isoformat(timespec="seconds"))
        return found
    except OSError:
        return []
