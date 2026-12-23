"""대화 세션 유지, the running part (docs/design-keep-session.md §5, §6, §6.5): the kept sessions, the pool of
OpenCode servers, the resume proof of Codex and the retry on the one-shot path when a resume is rejected.

`keepsession` (pure) decides and remembers; this module runs programs. A kept session is today's
`OneShotSession`/`CliSession` in a stable run folder with the session flags added: every guard of a run is
inherited. With the setting off, or no unit in context, nothing here changes what askdb does.
"""
from __future__ import annotations

import asyncio
import atexit
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import weakref
from pathlib import Path

import duckdb

from . import __version__, agent, apps, backends, ctxwindow, ext_runtime, keepsession, live, osdep, retry, scoped, timing
from .config import Project

REJECT = "이어가기를 거절함"  # run.violation of a resumed run stopped before anything of it is used
RESUME_FAILED = "이어가기 실패"

_disabled: set = set()  # (backend, stat_key) switched off in this process: a resumed run announced too much
_proofs: dict = {}  # checked_key -> bool: Codex `exec resume` against the stand-in
_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # event loop -> {(area, key): Lock}
_clock = time.monotonic


def unit_lock(mark) -> asyncio.Lock:
    """One run at a time per session."""
    return _locks.setdefault(asyncio.get_running_loop(), {}).setdefault(mark, asyncio.Lock())


def _root_of(project):
    """The root of a Project or a path, as it is (not resolved: argv of a one-shot run must not change)."""
    return project if isinstance(project, (str, os.PathLike)) else project.root


# --- the pool of OpenCode servers (§6.3) -----------------------------------------------------------------

def _limits() -> dict:
    with contextlib.suppress(Exception):
        return keepsession.check(backends.load_settings()[0].get("keep_session"))
    return dict(keepsession.DEFAULTS)


def _psutil():
    try:
        import psutil
    except ImportError:
        return None
    return psutil


def _processes() -> dict[int, tuple[int, int]]:
    """pid -> (parent, resident bytes) of every process, by `ps`; {} where there is none."""
    if osdep.WINDOWS:
        return {}
    try:
        text = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,rss="], capture_output=True, text=True,
                              timeout=10, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            found[int(parts[0])] = (int(parts[1]), int(parts[2]) * 1024)
    return found


def tree_bytes(pids: list[int]) -> dict[int, int]:
    """Resident bytes of each process and everything below it; what cannot be read counts 0."""
    psutil = _psutil()
    if psutil:
        out = {}
        for pid in pids:
            total = 0
            with contextlib.suppress(Exception):
                proc = psutil.Process(pid)
                for each in (proc, *proc.children(recursive=True)):
                    with contextlib.suppress(Exception):
                        total += each.memory_info().rss
            out[pid] = total
        return out
    if osdep.WINDOWS:  # the process alone: without psutil its children are not known
        return {pid: _tasklist(pid) for pid in pids}
    table = _processes()
    children: dict[int, list[int]] = {}
    for pid, (parent, _) in table.items():
        children.setdefault(parent, []).append(pid)
    out = {}
    for pid in pids:
        total, todo, seen = 0, [pid], set()
        while todo:
            each = todo.pop()
            if each in seen or each not in table:
                continue
            seen.add(each)
            total += table[each][1]
            todo += children.get(each, [])
        out[pid] = total
    return out


def _tasklist(pid: int) -> int:
    try:
        text = subprocess.run([os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "tasklist.exe"),
                               "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                              timeout=10, stdin=subprocess.DEVNULL).stdout
        cell = text.strip().split('","')[-1]
        return int("".join(c for c in cell if c.isdigit()) or 0) * 1024
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


def _available() -> tuple[int, int] | None:
    """(available, total) bytes of the PC; None when unknown."""
    psutil = _psutil()
    if psutil:
        with contextlib.suppress(Exception):
            seen = psutil.virtual_memory()
            return seen.available, seen.total
    try:
        if osdep.macos():
            text = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10,
                                  stdin=subprocess.DEVNULL).stdout
            page = int(text.split("page size of ")[1].split()[0])
            pages = {line.split(":")[0]: int(line.split(":")[1].strip(" .")) for line in text.splitlines()[1:]
                     if ":" in line and line.split(":")[1].strip(" .").isdigit()}
            free = sum(pages.get(f"Pages {name}", 0) for name in ("free", "inactive", "speculative"))
            return free * page, os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        found = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        return int(found["MemAvailable"].split()[0]) * 1024, int(found["MemTotal"].split()[0]) * 1024
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        return None


def low_memory() -> bool:
    """Less than 10 % of the PC's memory, or less than 1 GB, is available."""
    seen = _available()
    return bool(seen) and (seen[0] < seen[1] * 0.10 or seen[0] < 1 << 30)


@dataclasses.dataclass
class Pooled:
    server: object
    layer: str = ""
    busy: bool = True
    last_used: float = 0.0


def _kill(server) -> None:
    proc = server.proc
    if proc is not None:
        osdep.kill_tree(proc.pid, proc.returncode is None)
        _unrecord(proc.pid)


# --- servers a crash left behind --------------------------------------------------------------------------
# A pid file (0600, in the sessions area) names every pooled server with its start time and its owner (the askdb
# process that started it). At the next start the servers whose owner is gone are killed, but only a process
# that is still the one recorded (same start time, still an OpenCode `serve`): a reused pid is never touched.

PIDFILE = "servers.json"
_pids_lock = threading.Lock()


def _identity(pid: int) -> tuple[str, str] | None:
    """(start time, command line) of a live process; None when it is gone or cannot be read."""
    psutil = _psutil()
    if psutil:
        try:
            proc = psutil.Process(pid)
            return str(int(proc.create_time())), " ".join(proc.cmdline())
        except Exception:
            return None
    if osdep.WINDOWS:
        return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=,command=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=10, stdin=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    words = out.split(None, 5)
    return (" ".join(words[:5]), words[5] if len(words) > 5 else "") if len(words) >= 5 else None


def _pid_path() -> Path:
    return keepsession.base() / PIDFILE


def _pid_read() -> list[dict]:
    try:
        data = json.loads(_pid_path().read_text(encoding="utf-8"))["servers"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [e for e in data if isinstance(e, dict) and isinstance(e.get("pid"), int) and isinstance(e.get("owner"), int)]


def _pid_write(entries: list[dict]) -> None:
    path = _pid_path()
    with contextlib.suppress(OSError):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(f"{PIDFILE}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            json.dump({"servers": entries}, file)
        os.replace(tmp, path)


def _record(pid: int) -> None:
    """A pooled server is up: written down with its identity."""
    seen, me = _identity(pid), _identity(os.getpid())
    if seen is None or me is None:
        return
    with _pids_lock:
        kept = [e for e in _pid_read() if e["pid"] != pid]
        _pid_write([*kept, {"pid": pid, "start": seen[0], "owner": os.getpid(), "owner_start": me[0]}])


def _unrecord(pid: int) -> None:
    with _pids_lock:
        entries = _pid_read()
        if any(e["pid"] == pid for e in entries):
            _pid_write([e for e in entries if e["pid"] != pid])


def reap_leftovers() -> int:
    """At start: kill the servers of a crashed askdb. Returns how many were killed."""
    killed = 0
    with _pids_lock:
        keep, entries = [], _pid_read()
        for entry in entries:
            owner = _identity(entry["owner"])
            if entry["owner"] == os.getpid() or (owner is not None and owner[0] == entry.get("owner_start")):
                keep.append(entry)  # its askdb is alive (this one or another): not a leftover
                continue
            seen = _identity(entry["pid"])
            if seen is not None and seen[0] == entry.get("start") and "serve" in seen[1].split():
                osdep.kill_tree(entry["pid"], True)
                killed += 1
        if len(keep) != len(entries):  # nothing on disk at start when there is nothing to reap
            _pid_write(keep)
    return killed


class ServerPool:
    """The live OpenCode servers of one event loop, by (area, session key)."""

    def __init__(self):
        self.entries: dict = {}
        self.task = None

    async def acquire(self, mark, adapter, exe: Path, run_dir: Path, project_root: Path, via) -> object:
        """The unit's server: the live one when its layer is the same and only askdb is connected, else new."""
        layer = hashlib.sha256(json.dumps(
            [backends.mcp_command(project_root, run_dir / "trace.jsonl"), str(exe),
             via.provider if via else None, via.env if via else None], sort_keys=True, default=str).encode()).hexdigest()
        held = self.entries.get(mark)
        if held is not None:
            held.busy = True
            if held.layer == layer and await self._usable(adapter, exe, run_dir, held.server):
                return held.server
            await self.close(mark)
        limits = _limits()
        while len(self.entries) >= limits["servers"] and await self._close_oldest():
            pass
        await self.guard(limits)
        held = self.entries[mark] = Pooled(backends.Server(), layer, True, _clock())
        try:
            await backends.open_server(adapter, exe, run_dir, project_root, held.server, via)
        except BaseException:
            await self.close(mark)
            raise
        if held.server.proc is not None:
            await asyncio.to_thread(_record, held.server.proc.pid)
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._watch())
        return held.server

    async def _usable(self, adapter, exe: Path, run_dir: Path, server) -> bool:
        if not server.ready or server.proc is None or server.proc.returncode is not None:
            return False
        _, out, _ = await backends.capture([str(exe), *adapter.mcp_list_args(server.url)], 20,
                                           cwd=run_dir / "work", env=server.env)
        listed = adapter.parse_mcp_list(out)
        return listed.get("askdb") is True and not any(up for name, up in listed.items() if name != "askdb")

    async def release(self, mark) -> None:
        """The turn ended: a server that did not come up or has died is not kept."""
        held = self.entries.get(mark)
        if held is None:
            return
        if not held.server.ready or held.server.proc is None or held.server.proc.returncode is not None:
            await self.close(mark)
            return
        held.busy, held.last_used = False, _clock()
        limits = _limits()
        while len(self.entries) > limits["servers"] and await self._close_oldest():
            pass

    async def close(self, mark) -> None:
        held = self.entries.pop(mark, None)
        if held is not None:
            await backends.close_server(held.server)
            if held.server.proc is not None:
                await asyncio.to_thread(_unrecord, held.server.proc.pid)

    async def _close_oldest(self) -> bool:
        """Close the least recently used idle server; a running turn's is never closed."""
        idle = sorted((held.last_used, mark) for mark, held in self.entries.items() if not held.busy)
        if not idle:
            return False
        await self.close(idle[0][1])
        return True

    def rss(self) -> dict:
        """(area, key) -> bytes of its process tree."""
        pids = {mark: held.server.proc.pid for mark, held in self.entries.items() if held.server.proc is not None}
        sizes = tree_bytes(list(pids.values()))
        return {mark: sizes.get(pid, 0) for mark, pid in pids.items()}

    async def guard(self, limits: dict | None = None) -> None:
        limit = (limits or _limits())["memory_mb"] * (1 << 20)
        while self.entries:
            used = await asyncio.to_thread(self.rss)
            if sum(used.values()) <= limit and not await asyncio.to_thread(low_memory):
                return
            if not await self._close_oldest():
                return

    async def tick(self) -> None:
        limits = _limits()
        if limits["idle_min"]:
            for mark, held in list(self.entries.items()):
                if not held.busy and _clock() - held.last_used >= limits["idle_min"] * 60:
                    await self.close(mark)
        await self.guard(limits)

    async def _watch(self) -> None:
        try:
            while self.entries:
                await asyncio.sleep(60)
                with contextlib.suppress(Exception):
                    await self.tick()
        except asyncio.CancelledError:  # the loop is ending: its servers cannot outlive it
            await self.close_all(stop_watch=False)
            raise

    def view(self) -> dict:
        used = self.rss()
        return {"count": len(self.entries), "mb": round(sum(used.values()) / (1 << 20)),
                "approx": _psutil() is None}

    async def close_all(self, stop_watch: bool = True) -> None:
        for mark in list(self.entries):
            await self.close(mark)
        if stop_watch and self.task is not None and not self.task.done():
            self.task.cancel()

    def discard(self, mark=None) -> None:
        """Without waiting (a deletion, the end of the program): kill now, tidy up on the loop if it runs."""
        for each in [mark] if mark is not None else list(self.entries):
            held = self.entries.pop(each, None)
            if held is None:
                continue
            _kill(held.server)


_pools: dict = {}  # event loop -> ServerPool


def pool() -> ServerPool:
    loop = asyncio.get_running_loop()
    for old in [each for each in _pools if each.is_closed()]:
        _pools.pop(old).discard()
    return _pools.setdefault(loop, ServerPool())


def view() -> dict:
    """{"count", "mb", "approx"} over every loop's pool."""
    seen = [each.view() for each in list(_pools.values())]
    return {"count": sum(v["count"] for v in seen), "mb": sum(v["mb"] for v in seen), "approx": _psutil() is None}


async def close_all() -> None:
    """모두 종료."""
    current = asyncio.get_running_loop()
    for loop, held in list(_pools.items()):
        if loop is current:
            await held.close_all()
        else:
            held.discard()


def shutdown() -> None:
    """The program ends (web cleanup, desktop quit, atexit): no server of askdb stays alive."""
    for held in list(_pools.values()):
        held.discard()


def _dropped(root, key, reason) -> None:
    """A session was deleted. The pools belong to their event loops: from another thread (a chat deleted in a
    web worker) the entries are touched on the pool's own loop, never from here."""
    mark = (str(keepsession.area(root)), key)

    def discard(held) -> None:
        if mark in held.entries and not (held.entries[mark].busy and reason == "기간이 지남"):
            held.discard(mark)

    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    for loop, held in list(_pools.items()):
        if loop is here or not loop.is_running():
            discard(held)
        else:
            with contextlib.suppress(RuntimeError):  # the loop closed meanwhile: its pool is discarded with it
                loop.call_soon_threadsafe(discard, held)


keepsession.on_drop.append(_dropped)
atexit.register(shutdown)


# --- the kept sessions ------------------------------------------------------------------------------------

class _Kept:
    """What a kept session changes of a session: a stable run folder that stays, the session flags, and a
    watch of the output that stops a resumed run which is not the session asked for."""

    keep: tuple | None = None  # ("start"|"resume", id); None: one-shot flags (a continuation of a cut answer)
    closed = False

    def setup_keep(self, root, key: str, keep: tuple) -> None:
        self.unit_root, self.key, self.keep = root, key, keep

    async def __aenter__(self):
        self.run_dir, self.offset, self.closed = keepsession.run_dir(self.unit_root, self.key), 0, False
        (self.run_dir / "work").mkdir(mode=0o700, exist_ok=True)
        self._truncate()
        try:
            if self.prepare:
                self.prepare(self.run_dir)
            await self.open()
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    def _truncate(self) -> None:
        os.close(os.open(self.run_dir / "trace.jsonl", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        shutil.rmtree(self.run_dir / "pictures", ignore_errors=True)

    async def __aexit__(self, *_) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.close()
            if self.last:
                self.read_trace(self.last)
        finally:
            try:
                if self.last:
                    self.check_files(self.last)
            finally:
                with contextlib.suppress(OSError):
                    self._truncate()  # no company data stays in the unit folder between turns

    def reader(self, run, wake):
        base = super().reader(run, wake)
        adapter = self.adapter
        resumed, ident = bool(self.keep) and self.keep[0] == "resume", self.keep[1] if self.keep else None
        run.session, run.compacted, run.forbidden_call, run.init_rejected = None, False, False, False

        def reject() -> None:
            if run.violation is None:
                run.violation = REJECT
                wake.set()

        def on_line(line: str) -> None:
            event = adapter.parse_event(line) or {}
            names = [*event.get("tools", ()), *([event["tool"]] if "tool" in event else [])]
            if resumed:
                for name in names:
                    if not (adapter.TOOL.match(name) and not self.plain) and name not in getattr(adapter, "HARMLESS", ()):
                        run.forbidden_call = True
                if adapter.NAME == "claude_code" and run.init is None and "init" not in event \
                        and (names or "text" in event) and not run.forbidden_call:
                    reject()  # the first event of a run says what it has
            before = run.violation
            base(line)
            if "compacted" in event:
                run.compacted = True
            if "session" in event:
                if run.session is None:
                    run.session = event["session"]
                if resumed and event["session"] != ident:
                    reject()
            if resumed and "init" in event and before is None and run.violation not in (None, REJECT):
                run.init_rejected = True
            if resumed and "init" in event and before is None and run.violation is None \
                    and apps.always_run(adapter) and adapter.NAME == "claude_code":
                # always-run only notes what an announced run has beyond askdb's: a resumed session is judged as a
                # new run is (0.8.10.2): what is only there (a work PC's plugins and the tool servers they bring) is
                # in a new run too; what would stop a new run (a mode that runs tools unasked) is not taken (§6.4)
                company = apps.env_active(adapter, backends.env_consent_of(adapter))
                tools = event["init"].get("tools") if isinstance(event["init"], dict) else None
                built_in = [t for t in tools if t in adapter.BUILT_IN] if isinstance(tools, list) else []
                if adapter.judge_init(event["init"], company, plain=self.plain)[0] or built_in:  # tools off in a new run
                    run.init_rejected = True
                    reject()

        return on_line


class KeptAppSession(_Kept, backends.OneShotSession):
    """Claude Code or Codex: one program per turn, the transcript kept by the program."""

    def session_flags(self) -> dict:
        return {"session": self.keep} if self.keep else {}


class KeptCliSession(_Kept, backends.CliSession):
    """OpenCode and the direct connection: the unit's server stays up in the pool."""

    async def open(self) -> None:
        self.mark = (str(keepsession.area(self.unit_root)), self.key)
        self.server = await pool().acquire(self.mark, self.adapter, self.exe, self.run_dir, self.project_root, self.via)

    async def close(self) -> None:
        run = self.last
        # A run that was stopped (중지, a budget, a limit, a violation) may still be worked on by the server:
        # only closing it ends the model request, as closing does for a one-shot run.
        if run is not None and (run.code is None or run.budget or run.timed_out or run.violation):
            await pool().close(self.mark)
        else:
            await pool().release(self.mark)
        self.server = backends.Server()

    async def revive(self) -> None:
        if self.server.ready and self.server.proc.returncode is not None:
            await pool().close(self.mark)
            await self.open()

    def command(self, prompt: str):
        adapter = self.adapter
        on_stdin = adapter.PROMPT_VIA == "stdin" or osdep.is_batch(self.exe)
        attached = {"files": tuple(self.picture_files())} if self.pictures else {}
        if self.keep and self.keep[0] == "resume":
            attached["session"] = self.keep[1]
        argv = adapter.run_args(self.model, None if on_stdin else prompt, self.server.url, **attached)
        return [str(self.exe), *argv], self.server.env, prompt if on_stdin else None


def open_session(choice, det: dict, project, *, adapter, model, via=None, plan=None, unit=None):
    """What `_ask_cli`, `ask_plain` and `complete*` enter: today's `app_session`/`CliSession` for a one-shot
    plan (or none), the kept classes for "start" and "resume" of `unit` (default: the one in context)."""
    app = choice.backend in apps.ADAPTERS
    root = _root_of(project)
    base = backends.app_session(choice, det, root) if app else None
    kind = plan.kind if plan else "oneshot"
    unit = unit or keepsession.current()
    if kind == "oneshot" or unit is None:
        return base if app else backends.CliSession(adapter, Path(det["path"]), model, root, via=via)
    if kind == "resume":
        keep = ("resume", plan.entry["session"])
    else:  # Claude Code takes the id we make; Codex and OpenCode say their own
        keep = ("start", str(uuid.uuid4()) if adapter.NAME == "claude_code" else "")
    if app:
        session = KeptAppSession(base.adapter, base.exe, base.model, base.project_root, base.prepare,
                                 base.effort, base.features, base.catalog)
        session.parallel = base.parallel
    else:
        session = KeptCliSession(adapter, Path(det["path"]), model, root, via=via)
    session.setup_keep(unit.project_root, unit.key, keep)
    return session


# --- the resume proof of Codex (§6.2) ----------------------------------------------------------------------

SANDBOX_SAID = re.compile(r"sandbox_mode`?\s*(?:is|=|>)\s*`?\"?([a-z][a-z-]+)")


async def _stand_in(session, requests_url: str, prompt_out: list) -> tuple[int | None, str]:
    """One run of `session`'s arguments against the stand-in; (exit code, output)."""
    adapter = session.adapter
    argv, env, prompt = session.command("확인")
    env = {**env, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    out, proc, drains, code = backends.Tail(backends.CAPTURE_OUTPUT), None, [], None
    try:
        proc = await backends.spawn(adapter.stand_in_args(argv, requests_url), session.run_dir / "work", env, True)
        drains = [asyncio.create_task(backends.drain(proc.stdout, out)),
                  asyncio.create_task(backends.drain(proc.stderr, backends.Tail(backends.CAPTURE_OUTPUT)))]
        await backends.feed(proc.stdin, prompt)
        with contextlib.suppress(asyncio.TimeoutError):
            code = await asyncio.wait_for(proc.wait(), backends.STAND_IN_LIMIT)
    finally:
        await backends.stop(proc, drains)
    return code, out.text()


async def resume_proof(adapter, choice, det: dict) -> bool:
    """`exec` then `exec resume` against a stand-in on this PC (no vendor, no credential): the resumed request
    may offer only askdb's tools and nothing to read, and may not state another sandbox. Once per program."""
    seen = await asyncio.to_thread(backends.checked_key, adapter, det, choice.model)
    if seen in _proofs:
        return _proofs[seen]
    requests: list = []

    async def serve(reader, writer) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            headers = dict(line.lower().split(":", 1) for line in head[1:] if ":" in line)
            length = int(headers.get("content-length", "0"))
            status, reply = "404 Not Found", b""
            if head[0].startswith("POST ") and 0 < length <= backends.MAX_REQUEST:
                requests.append((tuple(headers), await reader.readexactly(length)))
                status, reply = "200 OK", adapter.stand_in_reply(len(requests) - 1).encode()
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/event-stream\r\n"
                         f"Content-Length: {len(reply)}\r\nConnection: close\r\n\r\n".encode() + reply)
            await writer.drain()
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    ok, files = False, []
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    root = Path(tempfile.mkdtemp(prefix="askdb-proof-"))
    try:
        duckdb.connect(str(root / "warehouse.duckdb")).close()
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        base = backends.app_session(choice, det, root)
        session = KeptAppSession(base.adapter, base.exe, base.model, root, None, base.effort, base.features,
                                 base.catalog)
        session.run_dir = backends.new_run_dir()
        try:
            session.keep = ("start", "")
            code, out = await _stand_in(session, url, requests)
            ident = next((found["session"] for line in out.splitlines()
                          if (found := adapter.parse_event(line)) and "session" in found), None)
            if code == 0 and ident:
                work = session.run_dir / "work"
                files = adapter.session_files(adapter.home(), work, ident)
                requests.clear()
                session.keep = ("resume", ident)
                code, _ = await _stand_in(session, url, requests)
                files = adapter.session_files(adapter.home(), work, ident)
                said = [m for _, body in requests for m in SANDBOX_SAID.findall(body.decode("utf-8", "replace"))]
                ok = code == 0 and bool(requests) and adapter.judge(requests) is None \
                    and all(mode == "read-only" for mode in said)
        finally:
            osdep.rmtree(session.run_dir, ignore_errors=True)
    except (OSError, backends.BackendError):
        ok = False
    finally:
        server.close()
        osdep.rmtree(root, ignore_errors=True)
        for path in files:  # the rollout this check made, and nothing else
            with contextlib.suppress(OSError):
                path.unlink()
            with contextlib.suppress(OSError):
                path.parent.rmdir()
    _proofs[seen] = ok
    return ok


# --- what a session was made under (§5) --------------------------------------------------------------------

def _tool_server(plain: bool) -> list[str]:
    """The tool server's command of OpenCode, without what differs from question to question."""
    command = backends.mcp_command(Path("<root>"), Path("<trace>"))
    out, skip = [], False
    for index, part in enumerate(command):
        if skip:
            skip = False
            continue
        if part == "--budget":  # part of the answer mode, which has words of its own
            skip = True
            continue
        out.append(part)
        if part in ("--ext", "--warehouse") and index + 1 < len(command):
            out.append("<folder>")
            skip = True
    return out


def facts_of(choice, det: dict, adapter, settings: dict, unit, *, plain=False, only=None, cite=False,
             followups=False, budget=None, chat=True) -> keepsession.Facts:
    """Not filled: the chat's category and a note's or research's own scope (no layer here knows them);
    the warehouse's `synced_at` (the file actually supplied to the tool server stands for it)."""
    app = choice.backend in apps.ADAPTERS
    rules = hashlib.sha256((agent.SYSTEM_CLI + agent.PLAIN_CLI).encode()).hexdigest() if chat else None
    direct_section = settings.get("direct") or {}
    try:
        supplied = None if plain else scoped.FILE.get()
        stat = (supplied or Project(unit.project_root).warehouse).stat()
        data = [stat.st_mtime_ns, stat.st_size]
        if supplied:
            # A new publication may preserve length and mtime. A held CLI must never
            # resume with the previous server's arguments after such a change.
            data.append(hashlib.sha256(supplied.name.encode()).hexdigest())
    except OSError:
        data = None
    tools = [plain, sorted(live.ALLOWED.get() or []), sorted(ext_runtime.tool_names())]
    if not app:
        tools.append(_tool_server(plain))
    return keepsession.Facts(
        app=[__version__, rules],
        cli={"backend": choice.backend, "program": list(backends.stat_key(det)),
             "direct": direct_section.get("base_url") if choice.backend == "direct" else None},
        model=[choice.model, choice.variant, None if app else backends.cached_default(det["path"])],
        consent=[settings[choice.backend].get("consent"), backends.env_consent_of(adapter), apps.current_purpose()]
        if app else (direct_section.get("consent") if choice.backend == "direct" else None),
        data=data,
        scope=None if only is None else sorted(only),
        tools=tools,
        mode={"budget": budget, "cite": cite, "followups": followups, "visuals": settings.get("visuals"),
              "length": settings.get("length")})


# --- one call of ask_cli / ask_plain / complete -------------------------------------------------------------

class Turn:
    """One kept turn: it holds the unit's lock from the decision until what came of it is recorded."""

    def __init__(self, unit, plan, facts, setting: dict, lock, choice, det, project, adapter, model, via, full: str):
        self.unit, self.plan, self.facts, self.setting, self.lock = unit, plan, facts, setting, lock
        self.choice, self.det, self.project, self.adapter, self.model, self.via = choice, det, project, adapter, model, via
        self.full = full  # today's prompt: what a rejected resume is asked again with
        self.session = self.stack = self.last = None
        self.ran = self.recorded = self.gone = False
        self.dirty_reason = None
        self.ident = None
        self.held = keepsession.hold(unit.project_root, unit.key)
        self.held.__enter__()

    @property
    def resume(self) -> bool:
        return self.plan.kind == "resume"

    @property
    def sent_before(self) -> set:
        return set((self.plan.entry or {}).get("sent", [])) if self.resume else set()

    def mark(self, saved: int | None = None) -> None:
        if self.resume:
            timing.mark_session("resume", None, self.plan.entry.get("turns", 0) + 1, saved)
        else:
            timing.mark_session("start", self.plan.reason, None, None)

    async def enter(self, stack, configure=None):
        """The session of this turn, entered into `stack`; `configure(session)` sets what a run needs."""
        self.stack, self.configure = stack, configure
        self.session = await stack.enter_async_context(
            open_session(self.choice, self.det, self.project, adapter=self.adapter, model=self.model, via=self.via,
                         plan=self.plan, unit=self.unit))
        if configure:
            configure(self.session)
        if isinstance(self.session, _Kept) and self.session.keep:
            self.ident = self.session.keep[1]
        return self.session

    def stop_keeping(self) -> None:
        """A cut answer is continued as a one-shot run with the full prompt; the next turn starts fresh."""
        self.dirty_reason = keepsession.CUT
        if isinstance(self.session, _Kept):
            self.session.keep = None

    async def run(self, prompt: str, on_query=None, deadline: float | None = None, *extra, **more):
        session = self.session
        resumed = isinstance(session, _Kept) and bool(session.keep) and session.keep[0] == "resume"
        kept = isinstance(session, _Kept) and bool(session.keep)
        self.ran = self.ran or kept
        run = await session.run(prompt, on_query, deadline, *extra, **more)
        if resumed and self.rejected(run):
            return await self.fallback(run, on_query, deadline, *extra, **more)
        if kept:
            self.ident = run.session or (session.keep[1] if self.adapter.NAME == "claude_code" else "")
            if session.keep[0] == "start" and self.adapter.NAME == "claude_code" and run.session != session.keep[1]:
                self.ident = ""  # not the session we asked for: nothing to continue
            if self.ident.startswith("-"):  # it becomes an argument of the next run: never one read as a flag
                self.ident = ""
            if run.compacted:
                self.dirty_reason = keepsession.SHRUNK
        self.last = run
        return run

    def rejected(self, run) -> bool:
        """§6.4: the resume did not take. A forbidden tool CALLED or a file in work/ is no rejection."""
        if run.forbidden_call or any(not name.endswith(" (dot)") for name in run.extra_files):
            return False
        if not run.violation and retry.classify(f"{run.error or ''}\n{run.stderr[-2000:]}") == "retry":
            return False  # a timeout or a lost connection is no refusal of the resume: the same turn is tried again (retry.py)
        if run.violation == REJECT or run.init_rejected:
            return True
        if run.violation is not None or run.timed_out:  # NOT_LISTED too: tools ran and nothing said which
            return False
        ident, name = self.session.keep[1], self.adapter.NAME
        if name == "claude_code":
            return run.init is None or run.session != ident or bool(run.missing)
        if name == "codex":
            return not run.listed or run.session != ident
        said = f"{run.error or ''}\n{run.stderr[-2000:]}".lower()
        return run.session != ident or "session not found" in said

    async def fallback(self, run, on_query, deadline, *extra, **more):
        """The same question once more, one-shot, with today's prompt."""
        old, self.gone = self.session, True
        reason = f"{RESUME_FAILED}: " + ("허용되지 않은 도구·서버·권한이 알려짐" if run.init_rejected
                                         else "이어갈 수 없음")
        if run.init_rejected:
            _disabled.add((self.choice.backend, backends.stat_key(self.det)))
        await old.__aexit__(None, None, None)
        keepsession.drop(self.unit.project_root, self.unit.key, RESUME_FAILED)
        timing.mark_session("start", reason, None, None)
        self.session = await self.stack.enter_async_context(
            open_session(self.choice, self.det, self.project, adapter=self.adapter, model=self.model, via=self.via))
        for name in ("pictures", "on_web", "on_report", "on_activity", "max_turns", "max_tools", "on_wait", "on_turn"):
            if hasattr(old, name):
                setattr(self.session, name, getattr(old, name))
        self.last = await self.session.run(self.full, on_query, deadline, *extra, **more)
        return self.last

    def record(self, *, history: list | None = None, sent=(), chars: int = 0) -> None:
        """The turn was answered."""
        self.recorded = True
        if self.gone or not self.ident:
            return
        with contextlib.suppress(OSError, ValueError):  # bookkeeping never costs the answer
            self._record(history, sent, chars)

    def _record(self, history, sent, chars) -> None:
        root, key = self.unit.project_root, self.unit.key
        cli = self.choice.backend
        files = self._files()
        if self.dirty_reason:
            keepsession.mark_dirty(root, self.unit, self.dirty_reason, cli=cli, session=self.ident, files=files)
        else:
            keepsession.record_turn(root, self.unit, cli=cli, session=self.ident, facts=self.facts,
                                    history=history, sent=sent, chars=chars, files=files)
        with contextlib.suppress(Exception):
            keepsession.sweep(root, self.setting)

    def _files(self) -> list:
        finder = getattr(self.adapter, "session_files", None)
        if not finder or not self.ident:
            return []
        work = keepsession.run_dir(self.unit.project_root, self.unit.key) / "work"
        return finder(self.adapter.home(), work, self.ident)

    def finish(self, exc: BaseException | None) -> None:
        try:
            if self.recorded or self.gone or not self.ran:
                return
            root, key = self.unit.project_root, self.unit.key
            last = getattr(self.session, "last", None)
            if not self.ident and isinstance(self.session, _Kept) and self.session.keep and last is not None:
                # stopped (중지) before `run` returned: the session Codex or OpenCode named has a transcript too
                said = getattr(last, "session", None) or ""
                self.ident = "" if said.startswith("-") else said
            if isinstance(exc, backends.Violation):
                if self.ident:  # so that the transcript goes with the entry
                    keepsession.mark_dirty(root, self.unit, keepsession.UNFINISHED, cli=self.choice.backend,
                                           session=self.ident, files=self._files())
                keepsession.drop(root, key, "제한 위반")
                return
            reason = self.dirty_reason or (keepsession.CUT if isinstance(exc, backends.Cut)
                                           else keepsession.UNFINISHED)
            keepsession.mark_dirty(root, self.unit, reason, cli=self.choice.backend, session=self.ident or None,
                                   files=self._files())
        finally:
            self.held.__exit__(None, None, None)
            self.held = contextlib.nullcontext()
            self.lock.release()

    def close(self) -> None:
        """After `record`: give the lock back."""
        if self.lock.locked() and self.recorded:
            self.held.__exit__(None, None, None)
            self.lock.release()


class Scope:
    """Around one call: what its turn holds is given back however the call ends."""

    def __init__(self):
        self.turn: Turn | None = None
        self._setting: dict | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, kind, exc, _) -> None:
        turn, self.turn = self.turn, None
        if turn is None:
            return
        if turn.recorded or turn.gone:
            turn.recorded = True
            turn.close()
        else:
            turn.finish(exc)

    def unit(self, kinds: tuple) -> keepsession.Unit | None:
        """The unit of this call, when the setting is on and this entry point serves it."""
        unit = keepsession.current()
        if unit is None or not (unit.kind in kinds or unit.role != "main" and "wiki" in kinds):
            return None
        self._setting = keepsession.check(backends.load_settings()[0].get("keep_session"))
        return unit if self._setting["on"] else None

    async def begin(self, unit, *, choice, det, project, adapter, model, via, settings, text_mode, history,
                    full: str, question: str = "", on_queued=None, plain=False, only=None, cite=False,
                    followups=False, budget=None, wait: bool = True) -> Turn | None:
        """Decide this turn; None: run one-shot as today (the reason, if there is one, is on the timeline)."""
        setting = self._setting
        mark = (str(keepsession.area(unit.project_root)), unit.key)
        lock = unit_lock(mark)
        if lock.locked():
            if not wait:
                return None
            if on_queued:
                on_queued()
        await lock.acquire()
        try:
            facts = facts_of(choice, det, adapter, settings, unit, plain=plain, only=only, cite=cite,
                             followups=followups, budget=budget, chat=history is not None)
            capable = not text_mode and (choice.backend, backends.stat_key(det)) not in _disabled \
                and await asyncio.to_thread(backends.keep_capable, adapter, det)
            window = None
            with contextlib.suppress(Exception):
                window = ctxwindow.fits(settings, choice.backend, model or choice.model, history or [], question)

            def decide(ok: bool):
                return keepsession.decide(unit.project_root, unit.key, facts, history, setting=setting, capable=ok,
                                          text_mode=text_mode, window_chars=window)

            plan = decide(capable)
            if plan.kind == "resume" and adapter.NAME == "codex" and not await resume_proof(adapter, choice, det):
                # §6.2: off for the process, so later chats do not keep a transcript that is never continued
                _disabled.add((choice.backend, backends.stat_key(det)))
                plan = decide(False)
            if plan.kind == "oneshot":
                if plan.reason:
                    timing.mark_session("start", plan.reason, None, None)
                lock.release()
                return None
            if plan.kind == "start" and plan.entry is not None:
                keepsession.drop(unit.project_root, unit.key, plan.reason)
            turn = Turn(unit, plan, facts, setting, lock, choice, det, project, adapter, model, via, full)
        except OSError:  # the registry or a program file cannot be read: today's way, nothing is lost
            lock.release()
            return None
        except BaseException:
            lock.release()
            raise
        self.turn = turn
        self.turn.mark()
        return self.turn


# --- the seam for sub-agents (§6.5) ------------------------------------------------------------------------

class Handle:
    """A session of a unit. "main" stays; "sub-N" is gone (entry, files, server) once closed."""

    def __init__(self, unit: keepsession.Unit):
        self.unit = unit
        self._token = None

    def open(self, choice, det, project, **kw):
        return open_session(choice, det, project, unit=self.unit, **kw)

    def close(self) -> None:
        if self.unit.role != "main":
            keepsession.drop(self.unit.project_root, self.unit.key, "하위 작업이 끝남")

    def __enter__(self):
        self._token = keepsession.UNIT.set(self.unit)  # calls inside are this session's
        return self

    def __exit__(self, *_) -> None:
        keepsession.UNIT.reset(self._token)
        self.close()


def session_for(unit_id: keepsession.Unit, role: str = "main") -> Handle:
    """The session of `role` ("main", "sub-1".."sub-3") of a unit; ValueError for any other role."""
    if role not in keepsession.ROLES:
        raise ValueError(f"unknown session role: {role!r}")
    return Handle(dataclasses.replace(unit_id, role=role))
