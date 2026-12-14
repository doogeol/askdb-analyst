"""Repository analytics, the job (design repo-analytics §2.2, §3.2 steps 1-10).

`run` fetches a source's repository into askdb's own clone, reads every new commit into the private
store, and only then moves the branch watermarks, in one transaction. A killed job loses at most
the batch it was writing; the next run finds the rest again and goes on. Nothing from git's error
text, a URL or an address is ever written to status.json, to the progress lines or to an exception
that leaves this module: errors are classified into one Korean sentence first."""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import shutil
import time

from . import config, osdep, repo_git, repo_store, sources
from .repo_store import Store

CLONE_DEPTH = 2000
COMMIT_CAP = 500_000
FILE_CAP = 5_000_000
BRANCH_COMMITS_CAP = 20_000
ORPHAN_DAYS = 7
GB = 1024 ** 3
RESERVE = 2 * GB  # free disk wanted on top of twice the clone
SIZE_EVERY = 10  # seconds between measurements of the clone while fetching
TREE_WAIT = 30  # seconds to wait for tree.lock
FILES_DIFF_CAP = 200_000  # difference rows kept per non-default branch; more: none, and files_cut
BLOB_BATCH = 5000  # blobs read and written per transaction

NO_SETTINGS = "분석 설정이 없습니다"
BUSY = "저장소를 이미 받는 중입니다."
NEEDS_RESET = "설정이 바뀌어 캐시를 지우고 다시 받아야 합니다."
AUTH_MESSAGE = "인증이 필요합니다. 이 컴퓨터의 git 로그인 정보를 확인한 뒤 다시 확인을 누르세요."
NO_SINCE = "지정한 날짜 이후 커밋이 없습니다."
REMOTE_MESSAGE = "원격 저장소에서 받지 못했습니다. 연결을 확인하고 다시 시도하세요."
DISK_MESSAGE = "디스크 공간이 부족합니다. 남은 공간을 늘린 뒤 다시 받으세요."
COMMITS_MESSAGE = "커밋이 너무 많습니다(50만 개 초과). 기간이나 최근 N개로 줄이세요."
FILES_MESSAGE = "변경된 파일 기록이 너무 많습니다(500만 건 초과). 기간이나 최근 N개로 줄이세요."
NO_BRANCHES = "받을 브랜치가 없습니다. 저장소가 비어 있거나 지정한 브랜치가 없습니다."
NO_DEFAULT = "원격 저장소의 기본 브랜치를 알 수 없습니다. 브랜치를 직접 지정하세요."
PARTIAL = "시간 한도에 도달해 일부만 받았습니다. 다음 확인 때 이어서 받습니다."
STOPPED = "중지했습니다."
TREE_BUSY = "작업 폴더를 쓰는 중이라 갱신하지 못했습니다. 잠시 뒤 다시 시도하세요."
INTERNAL = "내부 오류로 중지했습니다. 다시 시도하세요."


class Stopped(BaseException):
    """Raised in the main thread by the SIGTERM handler of `askdb repo`. Not an Exception, so that no
    `except Exception` of git or store code can swallow it."""


class Busy(RuntimeError):
    pass


class NeedsReset(RuntimeError):
    pass


class JobError(RuntimeError):
    """What leaves the job on failure: the classified sentence and the state written to status.json."""

    def __init__(self, message: str, state: str = "failed"):
        super().__init__(message)
        self.message, self.state = message, state


class OutOfTime(Exception):
    pass


class OverLimit(Exception):
    pass


def classify(text: str) -> tuple[str, str]:
    """(message, state) for the text of a git failure. The text itself goes nowhere."""
    if repo_git.AUTH.search(text):
        return AUTH_MESSAGE, "auth"
    if "no commits selected for shallow" in text:
        return NO_SINCE, "failed"
    return REMOTE_MESSAGE, "failed"


def settings_hash(settings: dict) -> str:
    """The hash of the settings that shape the store (what a change of needs a new store)."""
    return hashlib.sha256(json.dumps(
        {k: settings[k] for k in ("branches", "history", "emails")}, sort_keys=True).encode()).hexdigest()


def clone_bytes(path) -> int:
    """Bytes under a folder (links not followed); 0 when it is missing."""
    total, stack = 0, [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def stamp(moment: dt.datetime | None = None) -> str:
    return (moment or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def remove_clone(project, folder: str) -> None:
    """Delete askdb's clone of one source: the name re-checked, and the path must be a folder
    inside project.repos (never a link, never the folder itself)."""
    if not repo_store.DIR.fullmatch(folder) or ".." in folder:
        raise RuntimeError("캐시 폴더 이름이 올바르지 않습니다")
    target = project.repos / folder
    if osdep.is_link(target) or not target.resolve().is_relative_to(project.repos.resolve()) \
            or target.resolve() == project.repos.resolve():
        raise RuntimeError("캐시 폴더 이름이 올바르지 않습니다")
    osdep.rmtree(target)


def run(project, source: dict, progress=None, check=None, budget: float | None = None,
        reset: bool = False) -> dict:
    """One job run for a source with `analytics:`. Raises Busy (another run holds job.lock),
    NeedsReset (settings changed, `reset` not given), JobError (classified failure), ValueError
    (no settings, a folder source, bad settings). A caller's `check()` may raise anything: it stops
    the run and propagates."""
    settings = config.analytics(source)
    if settings is None:
        raise ValueError(NO_SETTINGS)
    if source.get("type") == "folder":
        raise ValueError("폴더로 등록한 저장소는 받거나 바꾸지 않고 읽기만 합니다.")
    if not isinstance(source.get("url"), str) or not source["url"]:
        raise ValueError("저장소 주소가 없습니다.")
    paths = repo_store.paths(project, source)
    repo_store.prepare(project)
    paths.data.mkdir(parents=True, exist_ok=True)
    with open(paths.job_lock, "a+", newline="\n") as lock:
        try:
            osdep.lock(lock)
        except BlockingIOError:
            raise Busy(BUSY) from None
        try:
            return Job(project, source, settings, paths, progress, check, budget).go(reset)
        finally:
            osdep.unlock(lock)


class Job:
    def __init__(self, project, source, settings, paths, progress, check, budget):
        self.project, self.source, self.settings, self.p = project, source, settings, paths
        self.url = source["url"]
        self.progress, self.check = progress, check
        self.deadline = time.monotonic() + budget if budget else None
        self.expired = False
        self.caller_exc: BaseException | None = None
        self.size_at = 0.0
        self.wrote_at = 0.0
        self.phase = None
        self.new_commits = 0
        self.extracted = 0
        self.settings_hash = settings_hash(settings)
        self.history = json.dumps(settings["history"], sort_keys=True)

    # --- reporting ----------------------------------------------------------------------------

    def say(self, **event) -> None:
        if self.progress is not None:
            self.progress(event)

    def status(self, **fields) -> None:
        repo_store.write_status(self.p, **fields)

    def fail(self, message: str, state: str = "failed"):
        self.status(state=state, phase=None, percent=None, message=message, finished_at=stamp(),
                    checked_at=stamp())
        raise JobError(message, state) from None

    def git_progress(self, stage: str, percent: int) -> None:
        self.say(phase=self.phase, percent=percent)
        if time.monotonic() - self.wrote_at >= 1:
            self.wrote_at = time.monotonic()
            self.status(percent=percent)

    # --- watchdogs ----------------------------------------------------------------------------

    def _caller(self) -> None:
        if self.check is not None:
            try:
                self.check()
            except BaseException as exc:
                self.caller_exc = exc
                raise

    def watch(self, size: bool = False, soft: bool = False) -> None:
        """The `check` handed to git: the caller's, the time budget (`soft` only marks it, so that
        a batch being written is finished first) and the size of the clone."""
        self._caller()
        if self.deadline is not None and time.monotonic() > self.deadline:
            if not soft:
                raise OutOfTime()
            self.expired = True
        if size and time.monotonic() - self.size_at >= SIZE_EVERY:
            self.size_at = time.monotonic()
            self.over_limit()

    def over_limit(self) -> None:
        if clone_bytes(self.p.clone / ".git") > self.settings["max_gb"] * GB:
            raise OverLimit()

    def fetch_check(self) -> None:
        self.watch(size=True)

    def soft_check(self) -> None:
        self.watch(soft=True)

    def hard_check(self) -> None:
        self.watch()

    # --- the run ------------------------------------------------------------------------------

    def go(self, reset: bool) -> dict:
        try:
            return self.body(reset)
        except (Busy, NeedsReset, JobError):
            raise
        except OutOfTime:
            return self.partial()
        except OverLimit:
            self.fail(f"한도 {self.settings['max_gb']:g} GB를 넘어 중지했습니다. 한도를 올리거나 기간을 줄이세요.", "limit")
        except BaseException as exc:
            if exc is self.caller_exc or isinstance(exc, Stopped):
                self.status(state="stopped", phase=None, message=STOPPED, finished_at=stamp())
                raise
            if isinstance(exc, sources.GitMissing):
                self.fail(str(exc))
            if isinstance(exc, RuntimeError):
                self.fail(*classify(str(exc)))
            if isinstance(exc, Exception):
                self.status(state="failed", phase=None, message=INTERNAL, finished_at=stamp())
            raise

    def partial(self) -> dict:
        with Store(self.p.store) as store:
            counts = store.counts()
        self.status(state="partial", phase=None, percent=None, message=PARTIAL, finished_at=stamp(),
                    checked_at=stamp(), commits=counts["commits"], files=counts["files"],
                    branches=counts["branches"], new_commits=self.extracted, complete=False)
        return {"changed": True, "complete": False, "new_commits": self.extracted}

    def body(self, reset: bool) -> dict:
        p, settings = self.p, self.settings
        self.settings_check(reset)
        with Store(p.store) as store:
            first = store.meta_get("complete") != "1"
            self.status(state="fetching", phase="check", percent=None, done=None, total=None, started_at=stamp(),
                        finished_at=None, message=None, new_commits=0, rewritten=0)
            self.say(phase="check")
            default_name = repo_git.default_branch(self.url)
            names = self.names(default_name)
            remote = repo_git.remote_heads(self.url, names)
            stored = store.branches()
            if self.unchanged(store, stored, remote, default_name):
                self.status(state="ready", phase=None, percent=None, message=None, checked_at=stamp(),
                            finished_at=stamp(), complete=True)
                return {"changed": False}

            self.update_clone(names)
            current, _ = repo_git.heads(p.clone, names)
            cut = 0 if names is not None else max(0, len(remote) - len(current))
            if not current:
                self.fail(NO_BRANCHES)
            default = self.pick_default(default_name, store.meta_get("default_branch"), current)

            kinds = repo_git.classify(p.clone, {b: r["head_sha"] for b, r in stored.items()},
                                      {b: v[0] for b, v in current.items()})
            hashes, stale = self.new_commits_of(store, stored, current, kinds)
            self.new_commits = len(hashes) - len(stale)
            self.status(new_commits=self.new_commits, branches_cut=cut)
            self.extract(store, hashes)

            dsha = self.finish(store, stored, current, kinds, default, first)
            self.delete(store, current, first)
            self.trees(store, current, default, dsha)
            self.reset_tree(dsha)
            self.say(phase="snapshot")
            self.status(state="finishing", phase="snapshot")
            ident = repo_store.snapshot(p, store)
        with Store(p.store) as store:
            store.meta_set(snapshot_pending=None)
            counts = store.counts()
        cache = clone_bytes(p.clone) + sum(f.stat().st_size for f in (p.store, p.snapshot) if f.exists())
        self.status(state="ready", phase=None, percent=None, done=None, total=None, message=None,
                    branches=counts["branches"], branches_cut=cut, remote_branches=len(remote),
                    commits=counts["commits"],
                    files=counts["files"], cache_bytes=cache, snapshot_id=ident, new_commits=self.new_commits,
                    rewritten=sum(1 for k in kinds.values() if k == "rewritten"), complete=True,
                    finished_at=stamp(), checked_at=stamp())
        return {"changed": True, "complete": True, "new_commits": self.new_commits,
                "branches": counts["branches"], "commits": counts["commits"], "files": counts["files"],
                "snapshot_id": ident}

    # --- step 0: settings ---------------------------------------------------------------------

    def settings_check(self, reset: bool) -> None:
        p = self.p
        old_hash = old_history = None
        if p.store.exists():
            with Store(p.store) as store:
                old_hash, old_history = store.meta_get("settings_hash"), store.meta_get("history")
        if old_hash is not None and old_hash != self.settings_hash and not reset:
            self.status(state="failed", phase=None, percent=None, message=NEEDS_RESET, finished_at=stamp())
            raise NeedsReset(NEEDS_RESET)
        if reset:
            for path in (p.store, p.store.with_name(p.store.name + ".wal"), p.snapshot,
                         p.snapshot.with_name(p.snapshot.name + ".wal"), p.status):
                path.unlink(missing_ok=True)
            if old_history is not None and old_history != self.history:
                remove_clone(self.project, p.data.name)

    def names(self, default_name: str | None) -> list[str] | None:
        branches = self.settings["branches"]
        if branches == "all":
            return None
        if branches == "default":
            if not default_name:
                self.fail(NO_DEFAULT)
            return [default_name]
        return list(branches)

    # --- step 1: compare ----------------------------------------------------------------------

    def unchanged(self, store, stored: dict, remote: dict, default_name: str | None) -> bool:
        cut = repo_store.read_status(self.p).get("branches_cut") or 0
        heads = {b: r["head_sha"] for b, r in stored.items()}
        if cut:
            same = all(remote.get(b) == sha for b, sha in heads.items()) and \
                len(remote) == repo_store.read_status(self.p).get("remote_branches")
        else:
            same = heads == remote
        if not same or (default_name and default_name != store.meta_get("default_branch")):
            return False
        if store.meta_get("complete") != "1" or any(
                store.meta_get(key) == "1" for key in ("dirty", "snapshot_pending", "orphans_due")):
            return False
        if store.meta_get("trees_done") != repo_store.TREES_VERSION or store.trees_pending():
            return False  # an older store without trees, or trees still owed
        return not self.stale_boundaries(store)

    def stale_boundaries(self, store) -> set[str]:
        """Stored boundary commits that the clone no longer holds as a boundary: they were read
        without counts and must be read again."""
        found = store.boundaries()
        if found and (self.p.clone / ".git" / "HEAD").is_file():
            return found - repo_git.shallow_set(self.p.clone)
        return set()

    # --- step 2: clone and fetch --------------------------------------------------------------

    def update_clone(self, names: list[str] | None) -> None:
        p = self.p
        if p.clone.exists() and not (p.clone / ".git" / "HEAD").is_file():
            remove_clone(self.project, p.clone.name)  # a killed clone
        if not p.clone.exists():
            self.project.repos.mkdir(parents=True, exist_ok=True)
            self.phase = "clone"
            self.status(state="cloning", phase="clone", percent=None)
            self.say(phase="clone")
            stream = sources.git_stream(
                ["clone", "-c", sources.NO_PUSH, "--depth", str(CLONE_DEPTH), "--no-recurse-submodules",
                 "--no-tags", "--progress", "--", self.url, str(p.clone)], None, progress=self.git_progress,
                check=self.fetch_check)
            with contextlib.closing(stream):
                for _ in stream:
                    pass
        if shutil.disk_usage(self.project.repos).free < 2 * clone_bytes(p.clone) + RESERVE:
            self.fail(DISK_MESSAGE, "limit")
        self.phase = "fetch"
        self.status(state="fetching", phase="fetch", percent=None)
        self.say(phase="fetch")
        repo_git.fetch_all(p.clone, self.settings, names, progress=self.git_progress, check=self.fetch_check)
        self.over_limit()

    @staticmethod
    def pick_default(remote_default: str | None, stored_default: str | None, current: dict) -> str:
        """The remote's HEAD branch; if it is not among the tracked ones: the stored one, main,
        master, else the most recently committed."""
        for name in (remote_default, stored_default, "main", "master"):
            if name in current:
                return name
        return max(current, key=lambda b: current[b][1])

    # --- step 4: what is new ------------------------------------------------------------------

    def new_commits_of(self, store, stored: dict, current: dict, kinds: dict) -> tuple[list[str], set[str]]:
        p = self.p
        heads = sorted({current[b][0] for b, k in kinds.items() if k not in ("same", "deleted")})
        exclude = {current[b][0] for b, k in kinds.items() if k == "same"}
        for branch, kind in kinds.items():
            old = stored[branch]["head_sha"] if branch in stored else None
            if kind == "advanced" or (kind == "rewritten" and repo_git.is_ancestor(p.clone, old, old) is not None):
                exclude.add(old)
        found = repo_git.new_hashes(p.clone, heads, sorted(exclude), check=self.hard_check)
        known = store.known(found)
        stale = self.stale_boundaries(store)
        hashes = sorted(stale) + [h for h in found if h not in known and h not in stale]
        if store.counts()["commits"] + len(hashes) - len(stale) > COMMIT_CAP:
            self.fail(COMMITS_MESSAGE)
        return hashes, stale

    # --- step 5: extract ----------------------------------------------------------------------

    def extract(self, store, hashes: list[str]) -> None:
        if not hashes:
            return
        store.meta_set(dirty=1)
        for key, value in (("settings_hash", self.settings_hash), ("history", self.history)):
            if store.meta_get(key) is None:
                store.meta_set(**{key: value})
        total, done = len(hashes), 0
        files = store.counts()["files"]
        ident = repo_store.ident_for(repo_store.salt(self.project), self.settings["emails"])
        self.phase = "extract"
        self.status(state="extracting", phase="extract", percent=None, done=0, total=total)
        self.say(phase="extract", done=0, total=total)
        buffer: list[dict] = []

        def flush() -> None:
            nonlocal done, files
            if not buffer:
                return
            files += sum(len(row["files"]) for row in buffer)
            if files > FILE_CAP:
                self.fail(FILES_MESSAGE)
            store.add_commits(buffer)
            done += len(buffer)
            self.extracted = done
            buffer.clear()
            self.status(done=done, total=total)
            self.say(phase="extract", done=done, total=total)
            self.soft_check()  # the caller's check and the time budget, once per committed batch

        rows = repo_git.read_commits(self.p.clone, hashes, repo_git.shallow_set(self.p.clone), ident,
                                     check=self.soft_check, strip_emails=self.settings["emails"] != "plain")
        with contextlib.closing(rows):
            for row in rows:
                buffer.append(row)
                if len(buffer) >= repo_git.BATCH:
                    flush()
                    if self.expired:
                        raise OutOfTime()
            flush()  # everything is read: finishing is short, so a budget that ran out is let go

    # --- step 6: finish -----------------------------------------------------------------------

    def log_hashes(self, *revisions: str, cap: int | None = None) -> list[str]:
        """`git log --format=%H` of validated hashes, streamed."""
        repo_git._hash_lines([r for r in revisions if r != "--not"])
        args = ["log", "--format=%H", *([f"-n{cap}"] if cap else []), *revisions, "--"]
        found, rest = [], b""
        stream = repo_git._stream(args, self.p.clone, check=self.soft_check)
        with contextlib.closing(stream):
            for chunk in stream:
                *lines, rest = (rest + chunk).split(b"\n")
                found.extend(x.decode("ascii", "replace") for x in lines if x)
        if rest:
            found.append(rest.decode("ascii", "replace"))
        return [h for h in found if repo_git.HEX40.fullmatch(h)]

    def ahead_behind(self, current: dict, dsha: str, default: str, refresh: set[str]) -> dict[str, tuple[int, int]]:
        clone = self.p.clone
        repo_git._hash_lines([dsha])
        try:
            out = repo_git._git(["for-each-ref", f"--format=%(objectname)%00%(refname)%00%(ahead-behind:{dsha})",
                                 "refs/remotes/origin"], cwd=clone, timeout=300)
            result = {}
            for line in out.split("\n"):
                _, _, rest = line.partition("\0")
                ref, _, counts = rest.partition("\0")
                branch = ref.removeprefix("refs/remotes/origin/")
                ahead, _, behind = counts.partition(" ")
                if branch in current and ahead.isdigit() and behind.isdigit():
                    result[branch] = (int(ahead), int(behind))
            if set(result) != set(current):
                raise RuntimeError("ahead-behind")
            return result
        except sources.GitMissing:
            raise
        except RuntimeError as exc:
            if exc is self.caller_exc:
                raise
        result = {}
        for branch in refresh:
            sha = current[branch][0]
            if branch == default:
                result[branch] = (0, 0)
                continue
            result[branch] = (len(self.log_hashes(sha, "--not", dsha)), len(self.log_hashes(dsha, "--not", sha)))
        return result

    def finish(self, store, stored: dict, current: dict, kinds: dict, default: str, first: bool) -> str:
        """Everything the watermarks move with, computed with git first, then written at once."""
        self.phase = "finish"
        self.status(state="finishing", phase="finish", percent=None, done=None, total=None)
        self.say(phase="finish")
        moment = now()
        dsha = current[default][0]
        old_default = store.meta_get("default_branch")
        old_dsha = stored[old_default]["head_sha"] if old_default in stored else None
        default_moved = old_default != default or old_dsha != dsha
        changed = {b for b, k in kinds.items() if k in ("created", "advanced", "rewritten")}
        refresh = set(current) if default_moved else changed

        counts = self.ahead_behind(current, dsha, default, refresh)
        authors = store.authors([v[0] for v in current.values()])
        rows = []
        for branch, (sha, committed) in current.items():
            old, kind = stored.get(branch), kinds[branch]
            ahead, behind = counts[branch] if branch in counts else (old["ahead"], old["behind"])
            rows.append({
                "branch": branch, "name": repo_git.clean_name(branch), "head_sha": sha,
                "head_at": repo_git.EPOCH + dt.timedelta(seconds=committed), "head_author": authors.get(sha),
                "is_default": branch == default, "ahead": ahead, "behind": behind,
                "merged": ahead == 0 and branch != default,
                "first_seen_at": old["first_seen_at"] if old else moment,
                "changed_at": moment if kind != "same" or not old else old["changed_at"],
                "rewritten": ((old["rewritten"] or 0) if old else 0) + (1 if kind == "rewritten" else 0)})
        deleted = [b for b, k in kinds.items() if k == "deleted"]

        events = []
        for branch, kind in kinds.items():
            if kind == "same":
                continue
            old = stored[branch]["head_sha"] if branch in stored else None
            new = current[branch][0] if branch in current else None
            added = None
            if kind == "advanced":
                added = len(self.log_hashes(new, "--not", old))
            events.append({"branch": branch, "at": moment, "kind": kind, "old_sha": old, "new_sha": new,
                           "commits_added": added})

        membership = {}
        for branch in refresh:
            ahead = counts[branch][0] if branch in counts else 0
            membership[branch] = [] if branch == default or not ahead else self.log_hashes(
                current[branch][0], "--not", dsha, cap=BRANCH_COMMITS_CAP)

        add = every = None
        if old_default == default and old_dsha == dsha:
            pass
        elif old_default == default and old_dsha and repo_git.is_ancestor(self.p.clone, old_dsha, dsha):
            add = self.log_hashes(dsha, "--not", old_dsha)
        else:
            every = self.log_hashes(dsha)

        meta = {"complete": 1, "dirty": None, "default_branch": default, "settings_hash": self.settings_hash,
                "history": self.history, "snapshot_pending": 1}
        if any(k in ("rewritten", "deleted") for k in kinds.values()):
            meta["orphans_due"] = 1
        # Trees (step 8) are owed for every branch whose head moved, for all of them when the default
        # moved (the differences are relative to it) or when no tree was ever registered; a branch
        # still owed from an earlier, interrupted run stays owed.
        if default_moved or store.meta_get("trees_done") != repo_store.TREES_VERSION:
            owed = set(current)
        else:
            owed = (changed | set(store.trees_pending())) & set(current)
        store.finish(branches=rows, deleted=deleted, events=events, membership=membership, meta=meta,
                     on_default_all=every, on_default_add=add or [], trees_pending=sorted(owed))
        return dsha

    # --- step 8: trees ------------------------------------------------------------------------

    def trees(self, store, current: dict, default: str, dsha: str) -> None:
        """`git_files` and `git_blobs` for every branch in `trees_pending`: the default branch in
        full, any other as its differences from the default (design §1.2). A branch leaves the
        pending list only after its rows are written, so an interrupted run redoes it."""
        owed = [b for b in store.trees_pending() if b in current]
        if not owed:
            store.prune_blobs()
            return
        order = sorted(owed, key=lambda b: (b != default, b))
        self.phase = "tree"
        self.status(state="finishing", phase="tree", percent=None, done=0, total=len(order))
        self.say(phase="tree", done=0, total=len(order))
        base = None
        for done, branch in enumerate(order, 1):
            entries = self.read_tree(current[branch][0])
            if branch == default:
                base = {path: (blob, mode) for mode, blob, _, path in entries}
                rows, changed, same, cut = self.tree_rows(entries), entries, None, False
            else:
                if base is None:
                    base = {path: (blob, mode) for mode, blob, _, path in self.read_tree(dsha)}
                changed, removed, same = self.tree_diff(entries, base)
                cut = len(changed) + len(removed) > FILES_DIFF_CAP
                rows = [] if cut else self.tree_rows(changed) + self.tree_rows(
                    [(None, None, None, path) for path in removed])
                changed = [] if cut else changed
            self.add_blobs(store, self.blob_wanted(changed))
            store.replace_files(branch, rows)
            store.set_tree_stats(branch, same, cut)
            self.status(done=done, total=len(order))
            self.say(phase="tree", done=done, total=len(order))
        store.prune_blobs()

    def read_tree(self, sha: str) -> list[tuple]:
        """(mode, blob_sha, size, path) of a head, one entry per distinct path."""
        found: dict[str, tuple] = {}
        stream = repo_git.tree(self.p.clone, sha, check=self.hard_check)
        with contextlib.closing(stream):
            for mode, blob, size, path in stream:
                found.setdefault(path, (mode, blob, size, path))
        return list(found.values())

    @staticmethod
    def tree_rows(entries: list[tuple]) -> list[dict]:
        rows = []
        for mode, blob, _, path in entries:
            folder, top, ext, _ = repo_git.path_parts(path)
            rows.append({"path": path, "blob_sha": blob, "mode": mode, "folder": folder,
                         "top_folder": top, "ext": ext})
        return rows

    @staticmethod
    def tree_diff(entries: list[tuple], base: dict) -> tuple[list[tuple], list[str], int]:
        """(entries that differ from the default's tree, default paths the branch lacks, count of
        paths equal to the default). A changed mode counts as a difference."""
        changed, same, seen = [], 0, set()
        for entry in entries:
            seen.add(entry[3])
            if base.get(entry[3]) == (entry[1], entry[0]):
                same += 1
            else:
                changed.append(entry)
        return changed, sorted(base.keys() - seen), same

    @staticmethod
    def blob_wanted(entries: list[tuple]) -> dict[str, tuple[int, str]]:
        """{blob_sha: (size, language)} of the files (never a submodule), the first path naming the language."""
        found: dict[str, tuple[int, str]] = {}
        for mode, blob, size, path in entries:
            if mode != "submodule" and size is not None:
                found.setdefault(blob, (size, repo_git.path_parts(path)[3]))
        return found

    def add_blobs(self, store, wanted: dict[str, tuple[int, str]]) -> None:
        """Read the blobs the store does not have yet, `BLOB_BATCH` at a time (each one transaction)."""
        have = store.known_blobs(wanted)
        new = [sha for sha in wanted if sha not in have]
        for start in range(0, len(new), BLOB_BATCH):
            items = [(sha, wanted[sha][0]) for sha in new[start:start + BLOB_BATCH]]
            stream = repo_git.blobs(self.p.clone, items, check=self.hard_check)
            with contextlib.closing(stream):
                rows = [{**row, "language": wanted[row["blob_sha"]][1]} for row in stream]
            store.add_blobs(rows)

    # --- step 7: deletion ---------------------------------------------------------------------

    def delete(self, store, current: dict, first: bool) -> None:
        """Remove commits that no current head reaches, when branches were rewritten or deleted (or
        once a week). Only on a complete listing; any failure leaves everything as it is."""
        checked = store.meta_get("orphans_checked")
        due = store.meta_get("orphans_due") == "1"
        if checked is None and first:
            store.meta_set(orphans_checked=stamp())
        elif checked is None:
            due = True
        else:
            try:
                due = due or dt.datetime.strptime(checked, "%Y-%m-%dT%H:%M:%SZ") < now() - dt.timedelta(days=ORPHAN_DAYS)
            except ValueError:
                due = True
        if not due:
            return
        if self.settings["history"] == "all" and (self.p.clone / ".git" / "shallow").exists():
            return  # a complete history asked for but the clone is still shallow: nothing is deleted
        try:
            reachable = set(repo_git.new_hashes(self.p.clone, sorted({v[0] for v in current.values()}), [],
                                                check=self.soft_check))
        except sources.GitMissing:
            raise
        except RuntimeError as exc:
            if exc is self.caller_exc:
                raise
            return
        if reachable:
            store.delete_unreachable(reachable)
            store.meta_set(orphans_checked=stamp(), orphans_due=None)

    # --- step 9: the working tree -------------------------------------------------------------

    def reset_tree(self, sha: str) -> None:
        repo_git._hash_lines([sha])
        with open(self.p.tree_lock, "a+", newline="\n") as lock:
            end = time.monotonic() + TREE_WAIT
            while True:
                try:
                    osdep.lock(lock)
                    break
                except BlockingIOError:
                    if time.monotonic() > end:
                        self.fail(TREE_BUSY)
                    time.sleep(0.5)
            try:
                repo_git._git(["reset", "--hard", sha], cwd=self.p.clone, timeout=600)
            finally:
                osdep.unlock(lock)
