"""Pages that JavaScript draws: read with the Edge or Chrome already on this PC (rendered mode).

Nothing is installed or downloaded. The browser runs headless with a throw-away profile in a temporary
folder (removed afterwards), without extensions, sync or sign-in, and is driven over the Chrome
DevTools Protocol (a pipe on macOS/Linux, a loopback port on Windows) so that every request of the
page is checked here before it is sent. Only the source's own origin and a short list of hosts
(well-known script CDNs and what the person added) can be reached: every other name - this
machine, the intranet, an IP literal - is mapped to "not found" with `--host-resolver-rules`, and
the allowed names are pinned to addresses that `website.addresses` checked. The DOM that comes back
goes through the same extractor as an ordinary page (`website._document`); robots.txt, scope and caps
are applied by the caller before a page is rendered.

The page's scripts run in the browser. That is why this is off unless the person turns it on for a
source (`render` in project.yaml, with the time of consent), and why a page is rendered only after
the plain fetch of the same address passed robots.txt, scope and the address checks.
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import contextvars
import datetime as dt
import http.client
import json
import os
import plistlib
import queue
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import __version__, osdep, website

ENV = "ASKDB_BROWSER_BIN"
PAGE_TIME = 40.0  # seconds: the limit of one page, browser start included, by default (설정 '웹 페이지 하나 읽기')


def late_page() -> str:
    from . import waits

    return "시간 초과: 페이지의 스크립트가 제한 시간 안에 끝나지 않습니다. " + waits.message("web_page", page_time())


def page_time() -> float:
    """The person's '웹 페이지 하나 읽기' (제한 없음: a week); `PAGE_TIME` while it is the default."""
    from . import waits

    value = waits.get("web_page")
    if value == waits.DEFAULTS["web_page"]:
        return PAGE_TIME
    return float(value or waits.MOST)
START_TIME = 10.0  # seconds for the browser to answer at all
DUMP_GRACE = 2.0  # seconds a `--dump-dom` browser has to close its output once the whole DOM came
WAIT_DEFAULT, WAIT_MIN, WAIT_MAX = 5000, 1000, 20000  # ms the page may take to settle after loading
QUIET = 0.6  # seconds without requests or DOM changes that count as "drawn"
MAX_HTML = website.MAX_BODY  # characters of the serialised DOM
MAX_MESSAGE = 24_000_000  # bytes of one protocol message
MAX_REQUESTS, MAX_BYTES = 400, 30_000_000  # requests and received bytes of one page
MAX_HOSTS = 20  # hosts a person may add
CONCURRENCY = 2
PREFIX = "askdb-render-"
MODES = ("auto", "always")
# Script and style hosts that SPA documentation sites commonly load from. Only names that serve
# public files: none of them can be pointed at this machine or the intranet.
CDNS = ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "ajax.googleapis.com",
        "fonts.googleapis.com", "fonts.gstatic.com", "code.jquery.com", "cdn.tailwindcss.com",
        "stackpath.bootstrapcdn.com", "maxcdn.bootstrapcdn.com")
BLOCKED_TYPES = {"Image", "Media", "Font", "Manifest", "Ping", "CSPViolationReport", "Prefetch",
                 "SignedExchange"}  # nothing of the text is in them
CONSENT = ("이 사이트의 스크립트가 이 PC의 Edge·Chrome 안에서 실행됩니다. 쿠키·로그인이 없는 임시 프로필을 쓰고 "
           "끝나면 지웁니다. 브라우저가 사이트의 다른 호스트(CDN·API)에 접속할 수 있습니다(허용한 호스트만).")
NO_BROWSER = ("이 PC에서 Edge나 Chrome을 찾지 못해 자바스크립트로 그려진 페이지는 읽을 수 없습니다. "
              f"Edge·Chrome이 다른 곳에 설치되어 있다면 그 실행 파일의 전체 경로를 환경 변수 {ENV} 에 적으세요.")
DRAWN = "자바스크립트로 그려진 페이지: 브라우저로 열어 읽음"  # the 근거 line of a page read this way
# What the page may send: reading only. A form post, an API write or a beacon is refused inside the browser
# (Fetch domain) for every host, so drawing a page never changes anything on a site (github.com included).
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
FLAG_FEATURES = ("Translate,OptimizationHints,OptimizationGuideModelDownloading,MediaRouter,"
                 "DialMediaRouteProvider,AutofillServerCommunication,CertificateTransparencyComponentUpdater,"
                 "InterestFeedContentSuggestions,PrivacySandboxSettings4,SafeBrowsingEnhancedProtection,"
                 "msEdgeShopping,msEdgeSidebarV2,msUndersideButton,msEdgeTranslate")

# Runs in every frame before the page's own scripts: no dialogs, pop-ups, sockets or service workers,
# and a counter of DOM changes that tells when the page stopped drawing. Writable, so that a page that
# assigns its own (strict mode) does not break; the originals are gone either way. This is a courtesy
# layer: what may be reached is decided by the host rules and the request checks.
GUARD = r"""(() => {
  const none = () => undefined;
  for (const [k, v] of [["alert", none], ["confirm", () => false], ["prompt", () => null], ["print", none],
                        ["open", () => null], ["showModalDialog", none]]) {
    try { Object.defineProperty(window, k, { value: v, configurable: false, writable: true }); } catch (e) {}
  }
  for (const k of ["WebSocket", "WebTransport", "RTCPeerConnection", "webkitRTCPeerConnection", "SharedWorker",
                   "RTCDataChannel"]) {
    try { Object.defineProperty(window, k, { value: undefined, configurable: false, writable: true }); } catch (e) {}
  }
  try { Object.defineProperty(Navigator.prototype, "serviceWorker", { get: () => undefined, configurable: false }); } catch (e) {}
  let changes = 0;
  try { Object.defineProperty(window, "__askdbChanges", { get: () => changes, configurable: false }); } catch (e) {}
  try {
    new MutationObserver((list) => { changes += list.length; })
      .observe(document, { subtree: true, childList: true, characterData: true });
  } catch (e) {}
})();"""
EXTRACT = r"""(() => {
  const root = document.documentElement;
  let html = root ? root.outerHTML : "";
  const cut = html.length > %d;
  if (cut) html = html.slice(0, %d);
  return { html, cut, url: String(location.href), title: String(document.title || "").slice(0, 500) };
})()""" % (MAX_HTML, MAX_HTML)
WORKER_GUARD = "try { self.WebSocket = undefined; self.WebTransport = undefined; } catch (e) {}"


# A meter of one drawing set by the caller (live.py): {"requests": the most the page may send, "used": requests
# sent, "bytes": bytes received}. The session writes the counts as it goes, so a drawing that fails or runs out of
# time is still charged to the question's budget.
METER: contextvars.ContextVar = contextvars.ContextVar("askdb_render_meter", default=None)


class RenderError(Exception):
    """The page could not be drawn. The text is safe to show (no address details beyond the host)."""


# --- settings of a source ---------------------------------------------------------------------

def check_hosts(value) -> list[str]:
    """Extra hosts a person allows: names, or `*.example.com` for every name under one."""
    items = value if isinstance(value, list) else re.split(r"[,\s]+", value or "") if isinstance(value, str) else None
    if items is None:
        raise ValueError("허용할 호스트는 이름의 목록입니다.")
    out = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("허용할 호스트는 이름의 목록입니다.")
        name = item.strip().lower().rstrip(".")
        if not name:
            continue
        star = name.startswith("*.")
        bare = name[2:] if star else name
        try:
            bare = bare.encode("idna").decode()
        except UnicodeError:
            raise ValueError(f"호스트 이름이 올바르지 않습니다: {item[:80]}") from None
        if (not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", bare)
                or re.fullmatch(r"[\d.]+", bare) or website._loopback(bare)):
            raise ValueError(f"호스트 이름만 적을 수 있습니다(IP 주소·localhost 는 안 됨): {item[:80]}")
        name = f"*.{bare}" if star else bare
        if name not in out:
            out.append(name)
    if len(out) > MAX_HOSTS:
        raise ValueError(f"허용할 호스트는 {MAX_HOSTS}개까지입니다.")
    return out


def check_settings(data) -> dict:
    """The `render` entry of a source from what the person sent: mode, hosts, wait (ms)."""
    if not isinstance(data, dict):
        raise ValueError("render: 설정 객체여야 합니다.")
    mode = data.get("mode", "auto")
    if mode not in MODES:
        raise ValueError("render.mode: auto(본문이 없을 때만) 또는 always(항상) 입니다.")
    wait = data.get("wait", WAIT_DEFAULT)
    if type(wait) is not int or not WAIT_MIN <= wait <= WAIT_MAX:
        raise ValueError(f"render.wait: {WAIT_MIN}~{WAIT_MAX} 밀리초입니다.")
    return {"mode": mode, "hosts": check_hosts(data.get("hosts") or []), "wait": wait}


def settings(source: dict) -> dict | None:
    """The rendered mode of a source, or None when it is off. On only with the time of consent; a
    hand-edited entry without it reads as off, and anything malformed falls back to the defaults."""
    entry = source.get("render") if isinstance(source, dict) else None
    if not (isinstance(entry, dict) and entry.get("mode") in MODES and isinstance(entry.get("agreed"), str)
            and entry["agreed"]):
        return None
    try:
        return {**check_settings(entry), "agreed": entry["agreed"]}
    except ValueError:
        return {"mode": entry["mode"], "hosts": [], "wait": WAIT_DEFAULT, "agreed": entry["agreed"]}


def entry_of(data: dict) -> dict:
    """What project.yaml keeps: the checked settings and the time of consent."""
    return {**check_settings(data), "agreed": dt.datetime.now().isoformat(timespec="seconds")}


# --- the browser ------------------------------------------------------------------------------

@dataclass
class Browser:
    path: str
    name: str
    version: str = ""

    @property
    def label(self) -> str:
        major = self.version.split(".")[0]
        return f"{self.name} {major}" if major else self.name


def _name_of(path: str) -> str:
    low = path.lower()
    return ("Microsoft Edge" if "edge" in low else "Chromium" if "chromium" in low
            else "Google Chrome" if "chrome" in low else Path(path).stem)


def candidates() -> list[str]:
    """Where Edge, Chrome or Chromium may be, best first. Nothing is run to find them."""
    found: list[str] = []
    if osdep.WINDOWS:
        # Edge first (every Windows 10/11 has it), in Program Files (x86) and Program Files, then Chrome.
        roots = [os.environ.get(n, "") for n in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432", "LOCALAPPDATA")]
        roots += [r"C:\Program Files (x86)", r"C:\Program Files"]
        for exe, parts in (("msedge.exe", ("Microsoft", "Edge", "Application", "msedge.exe")),
                           ("chrome.exe", ("Google", "Chrome", "Application", "chrome.exe"))):
            found += [os.path.join(root, *parts) for root in roots if root and os.path.isabs(root)]
            for hive in ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER"):
                with contextlib.suppress(Exception):
                    found += osdep.registry_values(
                        hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}", "")
            found += list(filter(None, [osdep.which(exe[:-4])]))
        found += [os.path.join(root, "Chromium", "Application", "chrome.exe") for root in roots
                  if root and os.path.isabs(root)]
    elif osdep.macos():
        folders = ("/Applications", os.path.expanduser("~/Applications"))
        found += [os.path.join(folder, f"{name}.app", "Contents", "MacOS", name)
                  for name in ("Microsoft Edge", "Google Chrome", "Chromium") for folder in folders]
    else:
        found += list(filter(None, (osdep.which(n) for n in (
            "microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
            "chromium", "chromium-browser"))))
    return [p.strip().strip('"') for p in found if p and os.path.isabs(p.strip().strip('"'))]


def _version(path: str) -> str:
    """The version without starting the browser on Windows (msedge --version opens a window there)."""
    with contextlib.suppress(Exception):
        if osdep.WINDOWS:
            folder = Path(path).parent
            versions = [p.name for p in folder.iterdir() if p.is_dir() and re.fullmatch(r"\d+(\.\d+){3}", p.name)]
            return max(versions, key=lambda v: tuple(map(int, v.split("."))), default="")
        if osdep.macos() and ".app/Contents/MacOS/" in path:
            info = Path(path.split("/Contents/MacOS/")[0]) / "Contents" / "Info.plist"
            with info.open("rb") as handle:
                return str(plistlib.load(handle).get("CFBundleShortVersionString") or "")
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL, errors="replace").stdout
        found = re.search(r"\d+(\.\d+){1,3}", out)
        return found[0] if found else ""
    return ""


_FOUND: list = []


def find(fresh: bool = False) -> Browser | None:
    """The browser to use: ASKDB_BROWSER_BIN, else the first one installed. None without any."""
    if _FOUND and not fresh:
        return _FOUND[0]
    chosen = None
    wanted = os.environ.get(ENV, "").strip().strip('"')
    if wanted:
        if os.path.isabs(wanted) and os.path.isfile(wanted):
            chosen = Browser(wanted, _name_of(wanted))
    else:
        path = next((p for p in candidates() if os.path.isfile(p)), None)
        chosen = Browser(path, _name_of(path)) if path else None
    if chosen:
        chosen.version = _version(chosen.path)
    _FOUND[:] = [chosen]
    return chosen


def describe() -> str:
    """One line for 진단: which browser, or why there is none and what to do."""
    wanted = os.environ.get(ENV, "").strip()
    browser = find(fresh=True)
    if wanted and browser is None:
        return f"{ENV} 가 가리키는 파일이 없습니다(전체 경로여야 합니다). {NO_BROWSER}"
    if browser is None:
        return NO_BROWSER
    where = osdep.quote(browser.path) if not wanted else f"{ENV}: {browser.path}"
    # The major version only: four numbers would read as an address to the doctor's redaction.
    return f"{browser.label if browser.version else browser.name + ' (버전 모름)'} · {where}"


# --- what the page may reach ------------------------------------------------------------------

@dataclass
class Plan:
    """The hosts of one render and how they are reached."""
    origin: tuple[str, str, int]
    rules: list[str] = field(default_factory=list)
    allowed: set = field(default_factory=set)  # (host, port)
    wildcards: list[str] = field(default_factory=list)  # ".example.com"
    proxy: website.Proxy | None = None
    notes: list[str] = field(default_factory=list)

    def permits(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
            host, port = (parts.hostname or "").rstrip(".").lower(), parts.port
        except ValueError:
            return False
        if parts.scheme not in ("http", "https") or not host:
            return False
        port = port or (443 if parts.scheme == "https" else 80)
        if (host, port) == self.origin[1:] and parts.scheme == self.origin[0]:
            return True
        if (host, port) in self.allowed:
            return True
        return port in (80, 443) and any(host.endswith(w) for w in self.wildcards)


def _hostport(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def plan(url: str, network: str, extra=(), cdns=CDNS) -> Plan:
    """Check the start address and the allowed hosts the way the crawler does, and pin them.
    Raises RenderError when the source's own host may not be contacted."""
    scheme, host, port = website._origin(url)
    out = Plan((scheme, host, port))
    proxy = website.proxy_for(scheme, host, port) if network == "public" else None
    out.proxy = proxy
    try:
        ips = website.addresses(host, port, network, proxied=proxy is not None)
    except (RuntimeError, website.Unresolvable) as exc:
        raise RenderError(str(exc)) from None
    if not ips and proxy is None:
        raise RenderError(f"주소를 찾을 수 없습니다: {host}")
    if ips:
        out.rules.append(f"MAP {_hostport(host, port)} {_hostport(ips[0], port)}")
    if proxy:  # the proxy's own name is the one other name this browser resolves
        try:
            pips = website.lookup(proxy.host, proxy.port)
        except OSError:
            pips = []
        if pips:
            out.rules.append(f"MAP {_hostport(proxy.host, proxy.port)} {_hostport(pips[0], proxy.port)}")
        else:
            out.rules.append(f"EXCLUDE {proxy.host}")
    for name in [*cdns, *extra]:
        if name.startswith("*."):
            if network != "private":  # not pinned: a name under it could point at this machine or the intranet
                out.notes.append(f"{name}: 공개 사이트에는 '*.' 형식을 쓰지 않습니다(이름마다 적으세요)")
                continue
            out.wildcards.append(name[1:])
            out.rules.insert(0, f"EXCLUDE {name}")  # not pinned: see the README; the check here is by name
            continue
        if name == host:
            continue
        for number in (443, 80):
            out.allowed.add((name, number))
        try:
            found = website.addresses(name, 443, network if network == "private" else "public",
                                      proxied=proxy is not None)
        except (RuntimeError, website.Unresolvable, OSError) as exc:
            out.notes.append(f"{name}: {str(exc)[:120]}")
            for number in (443, 80):
                out.allowed.discard((name, number))
            continue
        if found:
            out.rules += [f"MAP {_hostport(name, n)} {_hostport(found[0], n)}" for n in (443, 80)]
    out.rules.append("MAP * ~NOTFOUND")  # everything else, IP literals and localhost included
    return out


# --- processes --------------------------------------------------------------------------------

_LIVE: dict[int, "Run"] = {}
_LIVE_LOCK = threading.Lock()
_GATE = threading.BoundedSemaphore(CONCURRENCY)
_SWEPT: list[bool] = []


def pipe_shell() -> str:
    """The shell that puts the pipe ends at 3 and 4: bash where there is one. Debian's and Ubuntu's /bin/sh (dash)
    takes only one-digit descriptors, and ours are 10 and up ("Bad fd number")."""
    return next((path for path in ("/bin/bash", "/usr/bin/bash", "/usr/local/bin/bash") if os.path.isfile(path)),
                "/bin/sh")


def _high(*fds: int) -> list[int]:
    """Copies numbered 10 and up, so that putting them at 3 and 4 in the child never overwrites one."""
    out = []
    for fd in fds:
        out.append(osdep.dup_high(fd, 10))
        os.close(fd)
    return out


def _job_object(proc):
    """Windows: a job that kills the browser and every process it starts when it is closed, and when
    askdb itself ends for any reason. None elsewhere or when it cannot be made."""
    if not osdep.WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Counters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rt", "wt", "ot")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Counters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            return None
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
            kernel.CloseHandle(job)
            return None
        return (kernel, job)
    except Exception:
        return None


def _said(log: Path) -> str:
    """The line of the browser's own output that says most about a failure: the last FATAL, else the last
    ERROR, else the last line; without Chromium's [pid:tid:time:LEVEL:file(line)] prefix, printable, short."""
    try:
        with open(log, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(handle.tell() - 8192, 0))
            lines = [line.strip() for line in handle.read().decode("utf-8", "replace").splitlines() if line.strip()]
    except OSError:
        return ""
    line = next((x for level in ("FATAL", "ERROR") for x in reversed(lines) if f":{level}:" in x or level in x[:12]),
                lines[-1] if lines else "")
    line = re.sub(r"^\[[^\]]{0,120}\]\s*", "", line)
    return "".join(c for c in line if c.isprintable())[:200]


def _alive(pid: int) -> bool:
    if osdep.WINDOWS:
        # The job object ends a browser with its askdb, but the profile of a render of another askdb that
        # still runs must not be swept away under it.
        try:
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5  # access denied: it exists; else (87) no such process
            try:
                code = wintypes.DWORD()
                if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel.CloseHandle(handle)
        except Exception:
            return True  # cannot tell: keep the folder (a later sweep takes it)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def sweep(older: float = 120.0) -> int:
    """Profiles of renders whose askdb process is gone (killed, power cut): the browser that still
    uses one is ended - only after its command line was seen to name that folder - and the folder
    removed. Returns the number of folders removed."""
    removed = 0
    root = Path(tempfile.gettempdir())
    with contextlib.suppress(OSError):
        for folder in root.glob(PREFIX + "*"):
            try:
                if not folder.is_dir() or time.time() - folder.stat().st_mtime < older:
                    continue
                owner = (folder / "askdb-owner").read_text("ascii").split()
                mine, browser = int(owner[0]), int(owner[1]) if len(owner) > 1 else 0
            except (OSError, ValueError, IndexError):
                owner, mine, browser = None, 0, 0
            if mine and mine != os.getpid() and _alive(mine):
                continue
            if browser and _alive(browser) and not osdep.WINDOWS:
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    line = subprocess.run(["ps", "-o", "command=", "-p", str(browser)], capture_output=True,
                                          text=True, timeout=5, errors="replace").stdout
                    if f"--user-data-dir={folder}" in line:
                        osdep.kill_tree(browser, True)
            osdep.rmtree(folder, ignore_errors=True)
            removed += not folder.exists()
    return removed


def _sweep_once() -> None:
    if not _SWEPT:
        _SWEPT.append(True)
        with contextlib.suppress(Exception):
            sweep()


@atexit.register
def _end_all() -> None:
    with _LIVE_LOCK:
        runs = list(_LIVE.values())
    for run in runs:
        with contextlib.suppress(Exception):
            run.close()


class Run:
    """One browser process and its profile folder."""

    def __init__(self, browser: Browser, flags: list[str], transport: str, url: str | None = None):
        self.browser, self.transport = browser, transport
        self.profile = Path(tempfile.mkdtemp(prefix=PREFIX))
        self.proc = self.job = None
        self.ours: tuple[int, int] | None = None
        args = [browser.path, f"--user-data-dir={self.profile}", *flags]
        if transport == "pipe":
            args.append("--remote-debugging-pipe")
        elif transport == "port":
            args.append("--remote-debugging-port=0")
        if url:
            args.append(url)
        # What the browser writes about itself goes to a file of the profile: a browser that cannot start says
        # why there (e.g. Linux: "No usable sandbox"), and the message to the person names it (`why`).
        self.log = self.profile / "askdb-stderr.txt"
        try:
            err = open(self.log, "wb")
        except OSError:
            err = None
        options = {"stdin": subprocess.DEVNULL, "stderr": err or subprocess.DEVNULL,
                   "stdout": subprocess.PIPE if transport == "dump" else subprocess.DEVNULL}
        options.update(osdep.hidden_options())  # its own group (no window): the whole tree ends with one signal
        try:
            if transport == "pipe":
                # The browser reads fd 3 and writes fd 4. A shell puts the pipe ends there and then
                # becomes the browser (exec), without a preexec_fn in a threaded process.
                to_child, from_parent = _high(*os.pipe())
                to_parent, from_child = _high(*os.pipe())
                self.ours = (from_parent, to_parent)
                shell = f'exec "$0" "$@" 3<&{to_child} 4>&{from_child} {to_child}<&- {from_child}>&-'
                try:
                    self.proc = subprocess.Popen([pipe_shell(), "-c", shell, *args],
                                                 pass_fds=(to_child, from_child), **options)
                finally:
                    os.close(to_child)
                    os.close(from_child)
            else:
                self.proc = subprocess.Popen(args, **options)
        except OSError as exc:
            self.close()
            raise RenderError(f"브라우저를 시작하지 못했습니다: {browser.name} ({type(exc).__name__})") from None
        finally:
            if err is not None:
                err.close()
        self.job = _job_object(self.proc)
        with contextlib.suppress(OSError):
            (self.profile / "askdb-owner").write_text(f"{os.getpid()} {self.proc.pid}", "ascii", newline="\n")
        with _LIVE_LOCK:
            _LIVE[id(self)] = self

    def why(self) -> str:
        """Why the browser could not be driven, as far as it can be told: that it ended at once (with its
        exit code) and the line it wrote about it. Read before `close` (which removes the profile)."""
        parts = []
        code = None
        if self.proc is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                code = self.proc.wait(0.3)  # its pipe may close a moment before it can be seen to have ended
        if code is not None:
            parts.append(f"브라우저가 바로 끝남, 종료 코드 {code}")
        line = _said(self.log)
        if line:
            parts.append(f"브라우저 메시지: {line}")
        return ", ".join(parts)

    def kill(self) -> None:
        proc = self.proc
        if proc is None:
            return
        if self.job:
            kernel, job = self.job
            self.job = None
            with contextlib.suppress(Exception):
                kernel.TerminateJobObject(job, 1)
                kernel.CloseHandle(job)
        # POSIX: the group, which outlives the browser while a helper lives; Windows: taskkill /T
        osdep.kill_tree(proc.pid, proc.poll() is None)
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            proc.wait(10)

    def close(self) -> None:
        """End the whole tree and remove the profile. Safe to call twice."""
        self.kill()
        for fd in self.ours or ():
            with contextlib.suppress(OSError):
                os.close(fd)
        self.ours = None
        if self.proc and self.proc.stdout:
            with contextlib.suppress(OSError):
                self.proc.stdout.close()
        for _ in range(20):  # Windows may hold a file of the profile for a moment after the kill
            osdep.rmtree(self.profile, ignore_errors=True)
            if not self.profile.exists():
                break
            time.sleep(0.1)
        with _LIVE_LOCK:
            _LIVE.pop(id(self), None)


# --- the protocol -----------------------------------------------------------------------------

class Gone(Exception):
    """The browser closed the connection or sent something that is not the protocol."""


class Channel:
    """Messages to and from the browser; a reader thread fills `inbox`."""

    def __init__(self):
        self.inbox: queue.Queue = queue.Queue()
        self.next_id = 0
        self.lock = threading.Lock()

    def send(self, method: str, params: dict | None = None, session: str | None = None) -> int:
        with self.lock:
            self.next_id += 1
            number = self.next_id
        message = {"id": number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.write(json.dumps(message).encode())
        return number

    def write(self, data: bytes) -> None:
        raise NotImplementedError

    def _put(self, raw: bytes) -> None:
        try:
            self.inbox.put(json.loads(raw))
        except ValueError:
            self.inbox.put(Gone("protocol"))

    def close(self) -> None:
        pass


class PipeChannel(Channel):
    def __init__(self, write_fd: int, read_fd: int):
        super().__init__()
        self.wfd, self.rfd = write_fd, read_fd
        threading.Thread(target=self._read, daemon=True).start()

    def write(self, data: bytes) -> None:
        data += b"\0"
        try:
            while data:
                data = data[os.write(self.wfd, data):]
        except OSError:
            raise Gone("write") from None

    def _read(self) -> None:
        buffer = bytearray()
        try:
            while True:
                chunk = os.read(self.rfd, 1 << 16)
                if not chunk:
                    break
                buffer += chunk
                while (end := buffer.find(b"\0")) >= 0:
                    self._put(bytes(buffer[:end]))
                    del buffer[:end + 1]
                if len(buffer) > MAX_MESSAGE:
                    break
        except OSError:
            pass
        self.inbox.put(Gone("closed"))


class SocketChannel(Channel):
    """A minimal WebSocket client for the browser's loopback DevTools port (Windows)."""

    def __init__(self, port: int, path: str, deadline: float):
        super().__init__()
        self.sock = socket.create_connection(("127.0.0.1", port), max(deadline - time.monotonic(), 0.5))
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk or len(head) > 65536:
                raise Gone("handshake")
            head += chunk
        if not head.startswith(b"HTTP/1.1 101"):
            raise Gone("handshake")
        self.rest = head.split(b"\r\n\r\n", 1)[1]
        self.sock.settimeout(None)
        self.wlock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def write(self, data: bytes, opcode: int = 1) -> None:
        mask = secrets.token_bytes(4)
        size = len(data)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", size)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", size)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        try:
            with self.wlock:
                self.sock.sendall(head + mask + body)
        except OSError:
            raise Gone("write") from None

    def _exact(self, n: int) -> bytes:
        while len(self.rest) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise Gone("closed")
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def _read(self) -> None:
        message = bytearray()
        try:
            while True:
                first, second = self._exact(2)
                opcode, size = first & 0x0F, second & 0x7F
                if size == 126:
                    size = struct.unpack(">H", self._exact(2))[0]
                elif size == 127:
                    size = struct.unpack(">Q", self._exact(8))[0]
                mask = self._exact(4) if second & 0x80 else None
                if size + len(message) > MAX_MESSAGE:
                    break
                payload = self._exact(size)
                if mask:
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                if opcode == 8:
                    break
                if opcode == 9:
                    self.write(payload, 10)
                    continue
                if opcode in (0, 1, 2):
                    message += payload
                    if first & 0x80:
                        self._put(bytes(message))
                        message = bytearray()
        except (OSError, Gone, struct.error):
            pass
        self.inbox.put(Gone("closed"))

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


@dataclass
class Rendered:
    html: str
    url: str
    browser: str
    cut: bool = False
    blocked: list[str] = field(default_factory=list)  # hosts the page tried and was not allowed
    requests: int = 0  # requests the page sent (allowed ones): they count in the live budget


class Session:
    """One page load over the protocol, with the checks of every request."""

    def __init__(self, channel: Channel, plan_: Plan, deadline: float, user_agent: str):
        self.ch, self.plan, self.deadline, self.ua = channel, plan_, deadline, user_agent
        self.replies: dict[int, dict] = {}
        self.page: str | None = None  # session id
        self.target: str | None = None
        self.inflight: dict[str, str] = {}
        self.loaded = False
        self.requests = self.bytes = 0
        self.blocked: list[str] = []
        self.last_change = time.monotonic()
        self.auth_tries = 0
        self.refused_writes = 0
        self.meter = METER.get()
        self.most = MAX_REQUESTS if self.meter is None else max(min(int(self.meter["requests"]), MAX_REQUESTS), 1)

    # -- plumbing

    def pump(self, until: float, wanted: int | None = None) -> None:
        """Handle what arrives until `until` (monotonic), the deadline, or the reply `wanted`."""
        while wanted is None or wanted not in self.replies:
            left = min(until, self.deadline) - time.monotonic()
            if left <= 0:
                return
            try:
                message = self.ch.inbox.get(timeout=left)
            except queue.Empty:
                return
            self.handle(message)

    def handle(self, message) -> None:
        if isinstance(message, Exception):
            raise Gone(str(message))
        if "id" in message:
            self.replies[message["id"]] = message
            return
        method, params, session = message.get("method"), message.get("params") or {}, message.get("sessionId")
        handler = getattr(self, "on_" + str(method).replace(".", "_"), None)
        if handler:
            handler(params, session)

    def call(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        number = self.ch.send(method, params, session)
        while number not in self.replies:
            if time.monotonic() >= self.deadline:
                raise TimeoutError
            self.pump(self.deadline, number)
        reply = self.replies.pop(number)
        if "error" in reply:
            raise RenderError(f"브라우저가 요청을 거절했습니다: {method} ({str(reply['error'].get('message'))[:120]})")
        return reply.get("result") or {}

    def fire(self, method: str, params: dict | None = None, session: str | None = None) -> None:
        with contextlib.suppress(Gone):
            self.ch.send(method, params, session)

    # -- events

    def on_Fetch_requestPaused(self, params, session) -> None:
        request, rid = params.get("request") or {}, params.get("requestId")
        url, kind = str(request.get("url") or ""), params.get("resourceType")
        ok = self.plan.permits(url)
        if str(request.get("method") or "GET").upper() not in READ_METHODS:  # read only: no posts, no writes
            self.refused_writes += 1
            self.fire("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"}, session)
            return
        if ok and kind == "Document" and self.target and params.get("frameId") == self.target:
            ok = website._origin(url) == self.plan.origin  # the page itself never leaves the origin
        if ok and kind in BLOCKED_TYPES:
            self.fire("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"}, session)
            return
        if ok:
            self.requests += 1
            if self.meter is not None:
                self.meter["used"] = self.requests
        if not ok or self.requests > self.most or self.bytes > MAX_BYTES:
            if not ok:
                with contextlib.suppress(ValueError):
                    host = urlsplit(url).hostname or url.split(":", 1)[0]
                    if host not in self.blocked and len(self.blocked) < 20:
                        self.blocked.append(str(host)[:100])
            self.fire("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"}, session)
            return
        self.fire("Fetch.continueRequest", {"requestId": rid}, session)

    def on_Fetch_authRequired(self, params, session) -> None:
        challenge = params.get("authChallenge") or {}
        proxy = self.plan.proxy
        response = {"response": "CancelAuth"}
        if challenge.get("source") == "Proxy" and proxy and proxy.auth and self.auth_tries < 3:
            self.auth_tries += 1
            user, _, password = base64.b64decode(proxy.auth.split(" ", 1)[1]).decode("utf-8", "replace").partition(":")
            response = {"response": "ProvideCredentials", "username": user, "password": password}
        self.fire("Fetch.continueWithAuth", {"requestId": params.get("requestId"), "authChallengeResponse": response},
                  session)

    def on_Network_requestWillBeSent(self, params, session) -> None:
        if params.get("type") not in ("EventSource", "WebSocket"):
            self.inflight[params.get("requestId")] = params.get("type") or ""
            self.last_change = time.monotonic()

    def _done(self, params) -> None:
        if self.inflight.pop(params.get("requestId"), None) is not None:
            self.last_change = time.monotonic()

    def on_Network_loadingFinished(self, params, session) -> None:
        self._done(params)

    def on_Network_loadingFailed(self, params, session) -> None:
        self._done(params)

    def on_Network_dataReceived(self, params, session) -> None:
        self.bytes += int(params.get("dataLength") or 0)
        if self.meter is not None:
            self.meter["bytes"] = self.bytes

    def on_Page_loadEventFired(self, params, session) -> None:
        if session == self.page:
            self.loaded = True
            self.last_change = time.monotonic()

    def on_Page_fileChooserOpened(self, params, session) -> None:
        pass  # intercepted: no file chooser ever opens, and nothing answers it

    def on_Page_downloadWillBegin(self, params, session) -> None:
        pass  # downloads are denied for the context

    def on_Page_javascriptDialogOpening(self, params, session) -> None:
        self.fire("Page.handleJavaScriptDialog", {"accept": False}, session)

    def on_Target_targetCreated(self, params, session) -> None:
        info = params.get("targetInfo") or {}
        if info.get("type") == "page" and info.get("targetId") != self.target and self.target:
            self.fire("Target.closeTarget", {"targetId": info.get("targetId")})

    def on_Target_attachedToTarget(self, params, session) -> None:
        """A worker of the page: the same request checks, no sockets, then it may run."""
        child = params.get("sessionId")
        info = params.get("targetInfo") or {}
        if info.get("type") in ("worker", "shared_worker", "service_worker"):
            self.fire("Fetch.enable", {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}, child)
            self.fire("Runtime.evaluate", {"expression": WORKER_GUARD}, child)
            self.fire("Network.enable", {}, child)
            # its own workers attach (paused) the same way, to any depth
            self.fire("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                               "flatten": True}, child)
        if info.get("type") in ("iframe", "page") and info.get("targetId") != self.target:
            self.fire("Fetch.enable", {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}, child)
            self.fire("Page.addScriptToEvaluateOnNewDocument", {"source": GUARD}, child)
            self.fire("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                               "flatten": True}, child)
        self.fire("Runtime.runIfWaitingForDebugger", {}, child)

    # -- the load

    def open(self, url: str, wait_ms: int) -> Rendered:
        version = self.call("Browser.getVersion")
        ua = self.ua or re.sub(r"HeadlessChrome", "Chrome", str(version.get("userAgent") or "")) \
            + f" askdb/{__version__}"
        context = self.call("Target.createBrowserContext", {"disposeOnDetach": True}).get("browserContextId")
        with contextlib.suppress(RenderError):
            self.call("Browser.setDownloadBehavior", {"behavior": "deny", "browserContextId": context})
        self.call("Target.setDiscoverTargets", {"discover": True})
        self.target = self.call("Target.createTarget", {"url": "about:blank", "browserContextId": context})["targetId"]
        self.page = self.call("Target.attachToTarget", {"targetId": self.target, "flatten": True})["sessionId"]
        s = self.page
        self.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}, s)
        self.call("Network.enable", {"maxTotalBufferSize": 1_000_000, "maxResourceBufferSize": 500_000}, s)
        self.call("Network.setUserAgentOverride", {"userAgent": ua, "acceptLanguage": "ko-KR,ko;q=0.9,en;q=0.8"}, s)
        with contextlib.suppress(RenderError):
            self.call("Network.setBypassServiceWorker", {"bypass": True}, s)
        self.call("Page.enable", {}, s)
        with contextlib.suppress(RenderError):  # no file chooser: the page cannot ask for a file
            self.call("Page.setInterceptFileChooserDialog", {"enabled": True}, s)
        self.call("Page.addScriptToEvaluateOnNewDocument", {"source": GUARD}, s)
        self.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}, s)
        started = time.monotonic()
        went = self.call("Page.navigate", {"url": url}, s)
        if went.get("errorText"):
            raise RenderError(f"페이지를 열지 못했습니다 ({str(went['errorText'])[:80]})")
        budget = started + wait_ms / 1000
        seen = -1
        while True:
            now = time.monotonic()
            if now >= self.deadline:
                raise TimeoutError
            self.pump(now + 0.2)
            try:
                count = self.call("Runtime.evaluate", {"expression": "window.__askdbChanges|0", "returnByValue": True,
                                                       "timeout": 2000}, s).get("result", {}).get("value")
            except RenderError:
                count = seen
            if count != seen:
                seen, self.last_change = count, max(self.last_change, time.monotonic())
            quiet = time.monotonic() - self.last_change >= QUIET and not self.inflight
            if (self.loaded and quiet) or time.monotonic() >= budget:
                break
        got = self.call("Runtime.evaluate", {"expression": EXTRACT, "returnByValue": True, "timeout": 10000}, s)
        value = (got.get("result") or {}).get("value") or {}
        if not isinstance(value, dict) or not isinstance(value.get("html"), str):
            raise RenderError("그린 페이지를 읽지 못했습니다")
        return Rendered(value["html"][:MAX_HTML], str(value.get("url") or url), "", bool(value.get("cut")),
                        self.blocked, self.requests)


def flags(plan_: Plan, wait_ms: int | None = None) -> list[str]:
    # Over the protocol the page gets a fresh browser context (incognito: nothing kept, nothing shared);
    # --incognito itself makes Target.createBrowserContext hang, so only --dump-dom takes the flag.
    out = ["--headless=new", *(["--incognito"] if wait_ms is not None else []), "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--disable-component-extensions-with-background-pages", "--disable-sync",
           "--disable-background-networking", "--disable-default-apps", "--disable-component-update",
           "--disable-domain-reliability", "--disable-breakpad", "--disable-crash-reporter",
           "--disable-client-side-phishing-detection", "--safebrowsing-disable-auto-update", "--no-pings",
           "--metrics-recording-only", "--disable-gpu", "--mute-audio", "--hide-scrollbars",
           "--password-store=basic", "--use-mock-keychain", "--deny-permission-prompts",
           "--block-new-web-contents", "--disable-notifications",
           "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
           "--webrtc-ip-handling-policy=disable_non_proxied_udp",
           f"--disable-features={FLAG_FEATURES}", "--js-flags=--max-old-space-size=512",
           "--window-size=1280,2000", "--lang=ko-KR", "--disable-dev-shm-usage",
           f"--host-resolver-rules={', '.join(plan_.rules)}"]
    if plan_.proxy:
        out.append(f"--proxy-server=http://{plan_.proxy.shown}")
    else:
        out.append("--no-proxy-server")
    if wait_ms is not None:
        out.append(f"--virtual-time-budget={wait_ms}")
    return out


def _session_channel(run: Run, deadline: float) -> Channel:
    if run.transport == "pipe":
        return PipeChannel(*run.ours)
    file = run.profile / "DevToolsActivePort"
    while time.monotonic() < min(deadline, time.monotonic() + START_TIME):
        if run.proc.poll() is not None:
            raise Gone("exited")
        with contextlib.suppress(OSError, ValueError, IndexError):
            lines = file.read_text("ascii").split("\n")
            if lines[0].strip().isdigit() and lines[1].startswith("/devtools/"):
                return SocketChannel(int(lines[0]), lines[1].strip(), deadline)
        time.sleep(0.05)
    raise Gone("no port")


def _transport() -> str:
    forced = os.environ.get("ASKDB_RENDER_TRANSPORT", "")
    if forced in ("pipe", "port", "dump"):
        return forced
    return "port" if osdep.WINDOWS else "pipe"


def render(url: str, network: str, hosts=(), wait_ms: int = WAIT_DEFAULT, *, fragment: str = "",
           browser: Browser | None = None, progress=None, seconds: float | None = None) -> Rendered:
    """Draw `url` (+ `fragment`, e.g. "#!/docs") in the PC's browser and return its DOM.
    `url` must already be a normalised address that the crawler fetched and accepted. `seconds`: a shorter
    limit than PAGE_TIME (what is left of a live question's time); the process tree is killed at the limit."""
    _sweep_once()
    browser = browser or find()
    if browser is None:
        raise RenderError(NO_BROWSER)
    most = page_time()
    limit = most if seconds is None else max(min(float(seconds), most), 1.0)
    wait_ms = min(max(int(wait_ms), WAIT_MIN), WAIT_MAX, int(limit * 1000))
    deadline = time.monotonic() + limit
    the_plan = plan(url, network, hosts)
    if fragment and not re.fullmatch(r"#[!/][^\s#]{0,400}", fragment):
        fragment = ""
    target = url + fragment
    if not _GATE.acquire(timeout=limit):
        raise RenderError("다른 페이지를 그리는 중이라 기다리다 시간이 지났습니다")
    try:
        transport = _transport()
        if transport != "dump":
            try:
                return _cdp(browser, the_plan, target, wait_ms, deadline, transport)
            except _Fallback as exc:
                # Without the protocol nothing checks each request (methods included): reading only could not be
                # kept. `--dump-dom` is used only when ASKDB_RENDER_TRANSPORT=dump asks for it.
                why = f" - {exc}" if str(exc) else ""
                raise RenderError(f"{browser.label} 을 DevTools 로 제어하지 못했습니다(요청마다 확인할 수 없는 "
                                  f"방식으로는 읽지 않습니다){why}") from None
        if the_plan.proxy:
            raise RenderError("프록시를 쓰는 사이트는 DevTools 연결로만 그립니다")
        return _dump(browser, the_plan, target, wait_ms, deadline)
    finally:
        _GATE.release()


class _Fallback(Exception):
    """The browser could not be driven over the protocol; the text says why (for the person and the log)."""


def _failure(exc: BaseException, run: Run) -> str:
    seen = {"exited": "", "no port": f"DevTools 주소가 {START_TIME:g}초 안에 나오지 않음",
            "handshake": "DevTools 연결이 거절됨", "closed": "DevTools 연결이 끊김", "write": "DevTools 연결이 끊김",
            "protocol": "DevTools 가 알 수 없는 답을 보냄"}
    if isinstance(exc, Gone):
        first = seen.get(str(exc), str(exc))
    elif isinstance(exc, TimeoutError):
        first = f"DevTools 가 {START_TIME:g}초 안에 답하지 않음"
    elif isinstance(exc, OSError):
        first = f"DevTools 연결 실패({type(exc).__name__})"
    else:
        first = str(exc)
    return ", ".join(x for x in (first, run.why()) if x)


def _cdp(browser: Browser, the_plan: Plan, url: str, wait_ms: int, deadline: float, transport: str) -> Rendered:
    run = Run(browser, flags(the_plan), transport)
    channel = None
    try:
        try:
            channel = _session_channel(run, deadline)
            session = Session(channel, the_plan, deadline, "")
            session.deadline = min(deadline, time.monotonic() + START_TIME)
            session.call("Browser.getVersion")
        except (Gone, TimeoutError, OSError, RenderError) as exc:
            raise _Fallback(_failure(exc, run)) from None
        session.deadline = deadline
        try:
            result = session.open(url, wait_ms)
        except TimeoutError:
            raise RenderError(late_page()) from None
        except Gone:
            raise RenderError(f"{browser.label} 이 도중에 끝났습니다") from None
        with contextlib.suppress(Exception):
            channel.send("Browser.close")
        result.browser = browser.label
        return result
    finally:
        if channel:
            channel.close()
        run.close()


def _dump(browser: Browser, the_plan: Plan, url: str, wait_ms: int, deadline: float) -> Rendered:
    """Without the protocol: `--dump-dom` after a virtual time budget. The host rules still apply."""
    run = Run(browser, [*flags(the_plan, wait_ms), "--dump-dom"], "dump", url)
    out = bytearray()
    try:
        stream = run.proc.stdout
        done, whole = threading.Event(), threading.Event()

        def drain():
            with contextlib.suppress(OSError, ValueError):
                while chunk := stream.read1(1 << 16):
                    out.extend(chunk)
                    if out[-64:].rstrip().lower().endswith(b"</html>"):
                        whole.set()
                    if len(out) > MAX_HTML * 4:
                        break
            done.set()

        threading.Thread(target=drain, daemon=True).start()
        # The DOM is printed in one piece at the end. A browser whose helper processes still hold the pipe (seen
        # on Windows) does not close it at once: a whole document is taken after a short grace, not timed out.
        while not done.is_set() and time.monotonic() < deadline:
            if whole.is_set():
                done.wait(min(DUMP_GRACE, max(deadline - time.monotonic(), 0.0)))
                break
            done.wait(min(0.1, max(deadline - time.monotonic(), 0.0)))
        if not (done.is_set() or whole.is_set()):
            raise RenderError(late_page())
        why = "" if out.strip() else run.why()
    finally:
        run.close()
    html = out.decode("utf-8", "replace")[:MAX_HTML]
    if not html.strip():
        raise RenderError("브라우저가 페이지를 돌려주지 않았습니다" + (f" - {why}" if why else ""))
    return Rendered(html, url, browser.label, len(out) > MAX_HTML)


# --- for the crawl, the check and the live reader ----------------------------------------------

def response_of(html: str) -> website.Response:
    headers = http.client.HTTPMessage()
    headers["Content-Type"] = "text/html; charset=utf-8"
    return website.Response(200, headers, "text/html", html.encode("utf-8", "replace"))


def empty(doc: website.Extracted) -> bool:
    """A page whose text was not in the HTML the server sent (the `JS_ONLY` rule of website.py)."""
    return website.js_drawn(doc)


def wanted(source: dict, doc: website.Extracted) -> bool:
    found = settings(source)
    return bool(found) and (found["mode"] == "always" or empty(doc))


def draw(source: dict, final: str, network: str, fragment: str = "",
         seconds: float | None = None) -> tuple[website.Extracted, Rendered]:
    """The page drawn, read by the same extractor as a fetched one. Raises website.Failed."""
    found = settings(source) or {"hosts": [], "wait": WAIT_DEFAULT}
    try:
        drawn = render(final, network, found["hosts"], found["wait"], fragment=fragment, seconds=seconds)
    except RenderError as exc:
        raise website.Failed(f"브라우저로 읽지 못함: {exc}", transient=True) from None
    parts = urlsplit(drawn.url)
    if parts.scheme not in ("http", "https") or website._origin(drawn.url) != website._origin(final):
        raise website.Failed("브라우저로 읽지 못함: 페이지가 다른 주소로 이동했습니다", definite=True)
    doc, _ = website._document(response_of(drawn.html), urlunsplit(parts._replace(fragment="")))
    doc.app_root = False  # drawn: the mount point stays in the DOM; only its text decides now
    return doc, drawn


def fragment_of(source: dict) -> str:
    value = source.get("fragment") if isinstance(source, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"#[!/][^\s#]{0,400}", value) else ""
