"""Pages that JavaScript draws: read with the Edge or Chrome already on this PC (rendered mode).

Nothing is installed or downloaded. The browser runs headless with a throw-away profile in a temporary
folder (removed afterwards), without extensions, sync or sign-in, and is driven over the Chrome
DevTools Protocol (a private pipe or a Windows loopback port) so that every request of the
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
from functools import cached_property
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from . import __version__, osdep, website

ENV = "ASKDB_BROWSER_BIN"
PAGE_TIME = 40.0  # seconds: the limit of one page, after browser startup, by default (설정 '웹 페이지 하나 읽기')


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
# Windows: a managed PC scans a new msedge.exe and its fresh profile first; 10 s was seen to be too short.
# Settable (설정 › 실시간 웹, `browser_start_seconds`); one retry may take as long again.
START_DEFAULT = 30.0 if osdep.WINDOWS else START_TIME
START_MIN, START_MAX = 5, 120
CHOICES = ("edge", "chrome")  # 설정 › 실시간 웹 › 사용할 브라우저 (`render_browser`); None: Edge first
RECENT = 300.0  # seconds a failed start is not tried again for the next pages (a crawl would wait for each)
# A rate-limited "지금 읽어 보기" is a fresh test even after a previous crawl could not launch a browser.
MANUAL_CHECK = contextvars.ContextVar("askdb_manual_browser_check", default=False)
DIAGNOSE_HINT = "설정 › 실시간 웹 › 브라우저 진단"
ORIGIN = "http://127.0.0.1"  # sent only by the variant that allows it with --remote-allow-origins
DUMP_GRACE = 2.0  # seconds a `--dump-dom` browser has to close its output once the whole DOM came
WAIT_DEFAULT, WAIT_MIN, WAIT_MAX = 5000, 1000, 20000  # ms the page may take to settle after loading
QUIET = 0.6  # seconds without requests or DOM changes that count as "drawn"
MAX_HTML = website.MAX_BODY  # characters of the serialised DOM
MAX_MESSAGE = 24_000_000  # bytes of one protocol message
MAX_REQUESTS, MAX_BYTES = 400, 30_000_000  # requests and received bytes of one page
MAX_HOSTS = 20  # hosts a person may add
POOL = 3  # browser processes at most per askdb process (a warm idle one counts); env ASKDB_RENDER_POOL, 1..4
POOL_ENV = "ASKDB_RENDER_POOL"
CONCURRENCY = POOL  # kept for callers that read it
IDLE = 30.0  # seconds a warm browser may wait for the next page before it is ended
MAX_PAGES = 20  # pages one warm browser draws before it is ended
MAX_AGE = 120.0  # seconds a warm browser lives at most (the pinned addresses of its host rules must stay fresh)
MIN_FREE_MB = 1500  # below this much free memory: one browser at a time and no warm one is kept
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


class ProfileError(RenderError):
    """Neither the system temp folder nor the optional short location is usable."""


PROFILE_ERROR = "브라우저 임시 폴더를 만들지 못했습니다. 임시 폴더의 쓰기 권한과 디스크 여유 공간을 확인하세요."


class Busy(RenderError):
    """A browser check is already running."""


def _settings() -> dict:
    """settings.json, read lazily (backends imports much; a broken file means the defaults)."""
    try:
        from . import backends

        return backends.load_settings()[0]
    except Exception:
        return {}


def start_seconds() -> float:
    """How long the browser may take to answer at all (`browser_start_seconds`, else START_DEFAULT)."""
    value = _settings().get("browser_start_seconds")
    if type(value) is int and START_MIN <= value <= START_MAX:
        return float(value)
    return START_DEFAULT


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

    @property
    def choice(self) -> str:
        return "edge" if self.name == "Microsoft Edge" else "chrome" if self.name == "Google Chrome" else ""

    @property
    def major(self) -> int:
        head = self.version.split(".")[0]
        return int(head) if head.isdigit() else 0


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
    """The browser to use: ASKDB_BROWSER_BIN, else the one chosen in the settings when it is installed, else the
    first one installed. None without any."""
    if _FOUND and not fresh:
        return _FOUND[0]
    chosen = None
    wanted = os.environ.get(ENV, "").strip().strip('"')
    if wanted:
        if os.path.isabs(wanted) and os.path.isfile(wanted):
            chosen = Browser(wanted, _name_of(wanted))
    else:
        paths = [p for p in candidates() if os.path.isfile(p)]
        choice = _settings().get("render_browser")
        path = next((p for p in paths if choice in CHOICES and Browser(p, _name_of(p)).choice == choice),
                    paths[0] if paths else None)
        chosen = Browser(path, _name_of(path)) if path else None
    if chosen:
        chosen.version = _version(chosen.path)
    _FOUND[:] = [chosen]
    return chosen


def installed() -> list[Browser]:
    """Every installed browser, one per name (Edge, Chrome, Chromium), best first."""
    out: list[Browser] = []
    for path in candidates():
        name = _name_of(path)
        if os.path.isfile(path) and all(b.name != name for b in out):
            out.append(Browser(path, name, _version(path)))
    return out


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
_SWEPT: list[bool] = []
_STATS = {"launches": 0, "reuses": 0, "reaped": 0, "peak": 0}
_MEM: list = []  # [time, free MB] of the last look at the memory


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


_WIN_PIPE_START = threading.Lock()


def _windows_pipe_process(args: list[str], options: dict) -> tuple[subprocess.Popen, tuple[int, int]]:
    """Chromium on Windows accepts the read and write HANDLEs of two anonymous pipes, in that order.
    Only those two extra handles may cross CreateProcess. Close the child ends immediately afterwards
    so an early exit is seen as EOF, including for concurrent launches and the packaged desktop app.
    """
    with contextlib.ExitStack() as parent, contextlib.ExitStack() as child:
        read_in, send = os.pipe()
        child.callback(os.close, read_in)
        parent.callback(os.close, send)
        receive, write_out = os.pipe()
        parent.callback(os.close, receive)
        child.callback(os.close, write_out)
        handles = [osdep.handle_of_fd(fd) for fd in (read_in, write_out)]
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
        command = [*args, f"--remote-debugging-io-pipes={handles[0]},{handles[1]}"]
        # os.pipe() starts non-inheritable. Keep the inheritance window short and disjoint.
        with _WIN_PIPE_START:
            try:
                for handle in handles:
                    os.set_handle_inheritable(handle, True)
                proc = subprocess.Popen(command, startupinfo=startup, close_fds=True, **options)
            finally:
                child.close()
        parent.pop_all()
        return proc, (send, receive)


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


def path_trouble(path: str) -> str:
    """Why a profile path may trouble a browser started from here: letters other than ASCII (a Korean user name),
    a short 8.3 name or a long path. "" when it looks plain."""
    if any(ord(c) > 127 for c in path):
        return "경로에 영문이 아닌 글자가 있음"
    if re.search(r"~\d", path):
        return "경로에 짧은(8.3) 이름이 있음"
    if len(path) > 80:
        return f"경로가 김({len(path)}자)"
    return ""


def _short_root() -> Path | None:
    """Windows: %LOCALAPPDATA%\\askdb\\tmp, for profiles when the temp folder's path is not plain; when that is
    not plain either (a Korean user name), %ProgramData%\\askdb\\tmp. None elsewhere or without a plain one."""
    if not osdep.WINDOWS:
        return None
    for name in ("LOCALAPPDATA", "ProgramData"):
        base = os.environ.get(name, "")
        if base and os.path.isabs(base) and not path_trouble(str(Path(base) / "askdb" / "tmp" / (PREFIX + "x" * 8))):
            return Path(base) / "askdb" / "tmp"
    return None


def _default_temp() -> str:
    try:
        return tempfile.gettempdir()
    except OSError:
        return ""


def _safe_short(root: Path) -> bool:
    # The two app-owned directories can be under the shared ProgramData folder.
    return not (osdep.unsafe_destination(root.parent) or osdep.unsafe_destination(root))


def _new_profile(root: Path | None) -> Path:
    """Try the preferred location, then the other one. Only create askdb's directories.
    Every attempt gets a unique profile, never an existing browser's user data.
    """
    for folder in dict.fromkeys((root, None) if root else (None, _short_root())):
        try:
            if folder is None:
                return Path(tempfile.mkdtemp(prefix=PREFIX))
            if not _safe_short(folder):
                continue
            folder.parent.mkdir(mode=0o700, exist_ok=True)
            folder.mkdir(mode=0o700, exist_ok=True)
            if _safe_short(folder):
                return Path(tempfile.mkdtemp(prefix=PREFIX, dir=str(folder)))
        except OSError:
            continue
    raise ProfileError(PROFILE_ERROR)


def _roots() -> list[Path]:
    temp = _default_temp()
    out = [Path(temp)] if temp else []
    short = _short_root()
    if short and _safe_short(short) and short.is_dir():
        out.append(short)
    return out


def _kill_leftovers() -> int:
    """Windows: browsers still running with a profile of ours whose askdb is gone (or that this askdb no longer
    tracks). Only processes whose command line names one of our profile folders are ended. Returns how many."""
    if not osdep.WINDOWS:
        return 0
    shell = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0",
                         "powershell.exe")
    script = ("Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\" | "
              "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
    try:
        out = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                             text=True, timeout=15, errors="replace", stdin=subprocess.DEVNULL,
                             **osdep.hidden_options()).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    with _LIVE_LOCK:
        live = {str(run.profile).lower() for run in _LIVE.values()}
    roots = [str(r).lower() for r in _roots()]
    ended = 0
    for line in out.splitlines():
        pid, _, command = line.partition("\t")
        found = re.search(r"--user-data-dir=\"?([^\"]+?)\"?(?:\s--|$)", command)
        folder = found[1].strip().lower() if found else ""
        if not (pid.strip().isdigit() and PREFIX in folder and any(folder.startswith(r) for r in roots)):
            continue
        if folder in live:
            continue
        with contextlib.suppress(OSError, ValueError, IndexError):
            owner = int((Path(found[1].strip()) / "askdb-owner").read_text("ascii").split()[0])
            if owner != os.getpid() and _alive(owner):
                continue
        osdep.kill_tree(int(pid), True)
        ended += 1
    return ended


def sweep(older: float = 120.0) -> int:
    """Profiles of renders whose askdb process is gone (killed, power cut): the browser that still
    uses one is ended - only after its command line was seen to name that folder - and the folder
    removed. Returns the number of folders removed."""
    removed = 0
    folders = []
    for root in _roots():
        with contextlib.suppress(OSError):
            folders += list(root.glob(PREFIX + "*"))
    for folder in folders:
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

    def __init__(self, browser: Browser, flags: list[str], transport: str, url: str | None = None,
                 root: Path | None = None):
        # This also protects direct launches (screenshots and explicit dump mode). A forced
        # UserDataDir overrides the temporary profile even when --user-data-dir was supplied.
        hard, _ = blocking(policies(browser))
        if hard:
            raise RenderError(policy_sentence(hard[0], browser.label))
        self.browser, self.transport = browser, transport
        self.started = time.monotonic()
        self.profile = _new_profile(root)
        self.proc = self.job = None
        self.ours: tuple[int, int] | None = None
        self.pipe: PipeChannel | None = None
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
            if transport == "pipe" and osdep.WINDOWS:
                self.proc, self.ours = _windows_pipe_process(args, options)
            elif transport == "pipe":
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
            code = getattr(exc, "winerror", None)
            known = {1260: "그룹 정책이 이 프로그램을 막음", 5: "접근 거부", 2: "파일 없음", 193: "실행 파일이 아님"}
            what = f"{known.get(code, type(exc).__name__)}, {code}" if code else type(exc).__name__
            raise RenderError(f"브라우저를 시작하지 못했습니다: {browser.name} ({what})") from None
        finally:
            if err is not None:
                err.close()
            if self.proc is None:  # Windows cannot remove the profile with its stderr file open.
                self.close()
        self.job = _job_object(self.proc)
        with contextlib.suppress(OSError):
            (self.profile / "askdb-owner").write_text(f"{os.getpid()} {self.proc.pid}", "ascii", newline="\n")
        with _LIVE_LOCK:
            _LIVE[id(self)] = self
            _STATS["peak"] = max(_STATS["peak"], len(_LIVE))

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
        if self.pipe is not None:
            self.pipe.close()
            self.pipe.reader.join(timeout=1)
            self.pipe = None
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


# --- the pool of warm browsers -----------------------------------------------------------------

def _free_mb() -> float | None:
    """Free (available) memory of the machine in MB, None when it cannot be told. Looked at every few seconds."""
    now = time.monotonic()
    if _MEM and now - _MEM[0] < 3.0:
        return _MEM[1]
    value = None
    with contextlib.suppress(Exception):
        if osdep.WINDOWS:
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                           [(n, ctypes.c_ulonglong) for n in ("total", "avail", "ptotal", "pavail", "vtotal", "vavail", "ext")]

            status = Status()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                value = status.avail / 1048576
        elif hasattr(os, "sysconf") and "SC_AVPHYS_PAGES" in os.sysconf_names:
            value = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1048576
        elif osdep.macos():
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=3, errors="replace").stdout
            size = int(re.search(r"page size of (\d+)", out)[1])
            pages = sum(int(m[1]) for m in re.finditer(r"Pages (?:free|inactive|speculative):\s+(\d+)", out))
            value = pages * size / 1048576
    _MEM[:] = [now, value]
    return value


def _low_memory() -> bool:
    free = _free_mb()
    return free is not None and free < MIN_FREE_MB


def _cap() -> int:
    """Browsers at most at once: POOL (env ASKDB_RENDER_POOL, 1..4), one when the memory is low."""
    size = POOL
    with contextlib.suppress(ValueError):
        if os.environ.get(POOL_ENV, "").strip():
            size = int(os.environ[POOL_ENV])
    size = min(max(int(size), 1), 4)
    return 1 if _low_memory() else size


def _drain(channel: Channel) -> bool:
    """Drop what the browser said to a finished page. False when the connection itself is gone."""
    clean = True
    while True:
        try:
            message = channel.inbox.get_nowait()
        except queue.Empty:
            return clean
        if isinstance(message, Exception):
            clean = False


class _Warm:
    """A browser that has drawn a page and waits for the next one with the same launch configuration."""

    def __init__(self, run: Run, channel: Channel, key: tuple):
        self.run, self.channel, self.key = run, channel, key
        self.born = self.idle_since = time.monotonic()
        self.pages = 0

    def dead(self) -> bool:
        return self.run.proc is None or self.run.proc.poll() is not None

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.channel.close()
        with contextlib.suppress(Exception):
            self.run.close()


class _Pool:
    """Places for browser processes (busy + warm idle + being ended <= the cap) and the warm idle ones. A browser draws
    one page at a time; `acquire`/`release` are the old semaphore calls (a place for a browser that is not pooled)."""

    def __init__(self):
        self.cond = threading.Condition()
        self.idle: list[_Warm] = []
        self.busy = self.dying = 0
        self.reaper: threading.Thread | None = None

    def take(self, timeout: float | None, key: tuple | None) -> tuple[bool, "_Warm | None"]:
        """A place, and a warm browser of `key` when there is one. (False, None): no place within `timeout`."""
        end = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            while True:
                if key is not None:
                    for warm in sorted(self.idle, key=lambda w: -w.idle_since):
                        if warm.key == key:
                            self.idle.remove(warm)
                            if warm.dead() or time.monotonic() - warm.born >= MAX_AGE:
                                self.busy += 1  # its place becomes ours; a fresh browser takes it
                                self._close_unlocked(warm)
                                return True, None
                            self.busy += 1
                            _STATS["reuses"] += 1
                            return True, warm
                if self.busy + len(self.idle) + self.dying < _cap():
                    self.busy += 1
                    return True, None
                if self.idle:  # the place of the browser that has waited longest goes to a page of another kind
                    victim = min(self.idle, key=lambda w: w.idle_since)
                    self.idle.remove(victim)
                    self.busy += 1
                    _STATS["reaped"] += 1
                    self._close_unlocked(victim)
                    return True, None
                left = None if end is None else end - time.monotonic()
                if left is not None and left <= 0:
                    return False, None
                self.cond.wait(left)

    def _close_unlocked(self, warm: _Warm) -> None:
        self.cond.release()
        try:
            warm.close()
        finally:
            self.cond.acquire()

    def give(self, warm: "_Warm | None" = None) -> None:
        """Give the place back; `warm`, a browser that may serve the next page, waits (when it still may)."""
        if warm is not None:
            warm.pages += 1
            if (warm.pages >= MAX_PAGES or time.monotonic() - warm.born >= MAX_AGE or warm.dead()
                    or _low_memory() or IDLE <= 0):
                warm.close()  # its process ends before its place is free: never more than the cap
                warm = None
        with self.cond:
            self.busy -= 1
            if warm is not None:
                warm.idle_since = time.monotonic()
                self.idle.append(warm)
                self._start_reaper()
            self.cond.notify_all()

    def acquire(self, timeout: float | None = None) -> bool:
        return self.take(timeout, None)[0]

    def release(self) -> None:
        self.give(None)

    def _start_reaper(self) -> None:
        if self.reaper is None or not self.reaper.is_alive():
            self.reaper = threading.Thread(target=self._reap, name="askdb-render-reaper", daemon=True)
            self.reaper.start()

    def _reap(self) -> None:
        with self.cond:
            while True:
                now = time.monotonic()
                gone = [w for w in self.idle if now - w.idle_since >= IDLE or now - w.born >= MAX_AGE or w.dead()]
                if gone:
                    for warm in gone:
                        self.idle.remove(warm)
                    self.dying += len(gone)
                    _STATS["reaped"] += len(gone)
                    self.cond.release()
                    try:
                        for warm in gone:
                            warm.close()
                    finally:
                        self.cond.acquire()
                        self.dying -= len(gone)
                        self.cond.notify_all()
                    continue
                if not self.idle:
                    self.reaper = None
                    return
                self.cond.wait(max(min(min(w.idle_since + IDLE, w.born + MAX_AGE) for w in self.idle) - now, 0.05))

    def close_idle(self) -> int:
        with self.cond:
            gone, self.idle = self.idle, []
            self.dying += len(gone)
            _STATS["reaped"] += len(gone)
        for warm in gone:
            warm.close()
        with self.cond:
            self.dying -= len(gone)
            self.cond.notify_all()
        return len(gone)


_GATE = _Pool()


def close_idle() -> int:
    """End every warm browser that waits for a page now. Returns how many."""
    return _GATE.close_idle()


def stats() -> dict:
    """Counts for the profiler: launches (browsers started for pages), reuses (pages drawn by a warm one), reaped (warm
    ones ended while idle or to give their place), warm (waiting now), alive (browser processes of this askdb now)."""
    with _GATE.cond:
        warm = len(_GATE.idle)
    with _LIVE_LOCK:
        alive = len(_LIVE)
    return {**_STATS, "warm": warm, "alive": alive}


def reset_failures() -> None:
    _RECENT.clear()


# --- the protocol -----------------------------------------------------------------------------

class Gone(Exception):
    """The browser closed the connection or sent something that is not the protocol. `detail`: what was seen
    (e.g. the status line of a refused handshake), for the message to the person."""

    def __init__(self, what: str = "", detail: str = ""):
        super().__init__(what)
        self.detail = detail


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
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def write(self, data: bytes) -> None:
        data += b"\0"
        with self.lock:
            if self.wfd is None:
                raise Gone("closed")
            try:
                while data:
                    data = data[os.write(self.wfd, data):]
            except OSError:
                raise Gone("write") from None

    def close(self) -> None:
        with self.lock:
            if self.wfd is not None:
                with contextlib.suppress(OSError):
                    os.close(self.wfd)
                self.wfd = None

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
        finally:
            # The reader owns this fd. Closing it from another thread during a blocking CRT
            # read can deadlock on Windows. Ending the browser releases the other end.
            with contextlib.suppress(OSError):
                os.close(self.rfd)
            self.inbox.put(Gone("closed"))


class SocketChannel(Channel):
    """A minimal WebSocket client for the browser's loopback DevTools port (Windows)."""

    def __init__(self, port: int, path: str, deadline: float, origin: str | None = None):
        super().__init__()
        # The literal address, never a name and never a proxy: nothing of the environment (HTTP_PROXY, a PAC
        # file, a hosts entry for localhost) is in the way. No Origin header unless a variant needs it: Chromium
        # refuses a WebSocket only when one is sent that --remote-allow-origins does not list.
        self.sock = socket.create_connection(("127.0.0.1", port), max(deadline - time.monotonic(), 0.5))
        try:
            self._handshake(path, port, origin)
        except BaseException:
            self.close()
            raise

    def _handshake(self, path: str, port: int, origin: str | None) -> None:
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        extra = f"Origin: {origin}\r\n" if origin else ""
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n{extra}"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk or len(head) > 65536:
                raise Gone("handshake", "답 없이 끊김" if not head else _status(head))
            head += chunk
        if not head.startswith(b"HTTP/1.1 101"):
            with contextlib.suppress(OSError):  # the reason Chromium gives is in the body that follows
                self.sock.settimeout(0.5)
                head += self.sock.recv(2048)
            raise Gone("handshake", _status(head))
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


def _status(head: bytes) -> str:
    """The status line of a refused handshake and the first line of its body, printable and short."""
    text = head.decode("latin-1", "replace")
    status = text.split("\r\n", 1)[0]
    body = text.split("\r\n\r\n", 1)[1].strip().split("\n", 1)[0] if "\r\n\r\n" in text else ""
    out = status + (f" ({body})" if body else "")
    return "".join(c for c in out if c.isprintable())[:240]


@dataclass
class Rendered:
    html: str
    url: str
    browser: str
    cut: bool = False
    blocked: list[str] = field(default_factory=list)  # hosts the page tried and was not allowed
    requests: int = 0  # requests the page sent (allowed ones): they count in the live budget
    launch_ms: int = 0  # milliseconds spent starting the browser for this page (0: a warm one was reused)

    @cached_property
    def document(self) -> website.Extracted:
        """Reuse the same bounded DOM parse for the readiness check and the caller."""
        base = urlunsplit(urlsplit(self.url)._replace(fragment=""))
        return website._document(response_of(self.html), base)[0]


class Session:
    """One page load over the protocol, with the checks of every request."""

    def __init__(self, channel: Channel, plan_: Plan, deadline: float, user_agent: str):
        self.ch, self.plan, self.deadline, self.ua = channel, plan_, deadline, user_agent
        self.replies: dict[int, dict] = {}
        self.page: str | None = None  # session id
        self.target: str | None = None
        self.context: str | None = None  # the browser context of this page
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

    def finish(self) -> bool:
        """After a page on a browser that goes on to serve another: close its target and dispose its context (cookies,
        storage and cache of the page go with it), then drop what is still on the way. False: not clean, end the browser."""
        self.deadline = min(self.deadline, time.monotonic() + 3.0)
        try:
            if self.target:
                self.call("Target.closeTarget", {"targetId": self.target})
            if self.context:
                self.call("Target.disposeBrowserContext", {"browserContextId": self.context})
        except (Gone, TimeoutError, OSError, RenderError):
            return False
        return _drain(self.ch)

    def open(self, url: str, wait_ms: int) -> Rendered:
        version = self.call("Browser.getVersion")
        ua = self.ua or re.sub(r"HeadlessChrome", "Chrome", str(version.get("userAgent") or "")) \
            + f" askdb/{__version__}"
        context = self.call("Target.createBrowserContext", {"disposeOnDetach": True}).get("browserContextId")
        self.context = context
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
        inspected = None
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
            expired = time.monotonic() >= budget
            if not expired and (not self.loaded or not quiet or count == inspected):
                continue
            got = self.call("Runtime.evaluate", {"expression": EXTRACT, "returnByValue": True, "timeout": 10000}, s)
            value = (got.get("result") or {}).get("value") or {}
            if not isinstance(value, dict) or not isinstance(value.get("html"), str):
                raise RenderError("그린 페이지를 읽지 못했습니다")
            drawn = Rendered(value["html"][:MAX_HTML], str(value.get("url") or url), "", bool(value.get("cut")),
                             self.blocked, self.requests)
            # A timer may start fetching text *after* load and network idle. Keep pumping the same
            # guarded session only for a shell, never past the chosen wait or with a second navigation.
            if expired or drawn.cut or drawn.document.has_body or drawn.document.noindex:
                return drawn
            inspected = count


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
           f"--host-resolver-rules={', '.join(plan_.rules)}",
           # What the browser says about itself goes to stderr, which is a file of the profile (`Run.log`):
           # on Windows nothing is written anywhere without this, and a browser that ends at once says why there.
           "--enable-logging=stderr"]
    if plan_.proxy:
        out.append(f"--proxy-server=http://{plan_.proxy.shown}")
    else:
        out.append("--no-proxy-server")
    if wait_ms is not None:
        out.append(f"--virtual-time-budget={wait_ms}")
    return out


def _session_channel(run: Run, deadline: float, attempt: "Attempt | None" = None, origin: str | None = None,
                     wait: float | None = None) -> Channel:
    """The connection to a started browser: its pipe, or (Windows) the loopback port it writes to the
    DevToolsActivePort file of its profile once it listens. Waits `wait` seconds from the start at most."""
    if run.transport == "pipe":
        run.pipe = PipeChannel(*run.ours)
        run.ours = None  # ownership moved to the channel, including cleanup after a failed first call
        return run.pipe
    file = run.profile / "DevToolsActivePort"
    until = min(deadline, run.started + (start_seconds() if wait is None else wait))  # once: not re-computed
    while time.monotonic() < until:
        if run.proc.poll() is not None:
            raise Gone("exited")
        with contextlib.suppress(OSError, ValueError, IndexError):
            lines = file.read_text("ascii").splitlines()
            port = int(lines[0])
            if 0 < port <= 65535 and lines[1].startswith("/devtools/"):
                break
        time.sleep(0.05)
    else:
        raise Gone("no port")
    if attempt is not None:
        attempt.port_after = time.monotonic() - run.started
    # A port file may precede the listener by a moment. Do not swallow a denied connection
    # as if the file had never appeared, or spend the whole page budget on a silent handshake.
    retry_until = min(until, time.monotonic() + 0.5)
    while True:
        try:
            return SocketChannel(port, lines[1].strip(), until, origin)
        except ConnectionRefusedError:
            if time.monotonic() >= retry_until:
                raise
            time.sleep(0.05)


def _transport() -> str:
    forced = os.environ.get("ASKDB_RENDER_TRANSPORT", "")
    if forced in ("pipe", "port", "dump"):
        return forced
    return "port" if osdep.WINDOWS else "pipe"


# --- why a start failed, and what the person or IT can do ---------------------------------------

EXIT_CODES = {
    0: "종료 코드 0(정상 종료): 새 프로필로 따로 뜨지 않고 이미 열린 브라우저에 넘겨졌거나 정책이 실행을 멈춤",
    0xC0000022: "종료 코드 0xC0000022(접근 거부): 보안 프로그램이나 실행 제한(AppLocker·WDAC)이 막음",
    0x40010004: "종료 코드 0x40010004: 다른 프로그램이 강제로 끝냄(보안 프로그램일 수 있음)",
    0xC0000409: "종료 코드 0xC0000409: 강제 중단",
    0xC0000005: "종료 코드 0xC0000005: 브라우저 오류로 중단",
    0xC0000135: "종료 코드 0xC0000135: 필요한 파일(DLL)이 없음",
    0xC000013A: "종료 코드 0xC000013A: 종료 요청으로 끝남",
}
STOPPED = {0xC0000022, 0x40010004}  # refused or ended by another program


def exit_text(code: int) -> str:
    unsigned = code & 0xFFFFFFFF
    if unsigned in EXIT_CODES:
        return EXIT_CODES[unsigned]
    if code < 0 and not osdep.WINDOWS:
        return f"신호 {-code}로 끝남"
    return f"종료 코드 {code}" + (f" (0x{unsigned:08X})" if unsigned > 255 else "")


_NOT_HOSTS = r"(?:cc|h|cpp|mm|log|txt|exe|dll|json|js|html?|py|pak|dat|ini|lnk|so|dylib|plist|app)"


def scrub(text: str) -> str:
    """Text that may leave this PC (the report the person pastes): no user name, no home or other folder paths,
    no addresses, host names or mail addresses (company sites included); 127.0.0.1 stays."""
    out = str(text)
    folders = {str(Path.home()), os.environ.get("USERPROFILE", ""), os.environ.get("LOCALAPPDATA", ""),
               _default_temp()}
    for value in sorted(filter(lambda v: len(v) > 3, folders), key=len, reverse=True):
        out = re.sub(re.escape(value), "<폴더>", out, flags=re.I)
    out = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "<메일>", out)
    out = re.sub(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>()]+", "<주소>", out)
    out = re.sub(r"\\\\[^\s\"'<>|]+", "<경로>", out)
    out = re.sub(r"\b[A-Za-z]:[\\/][^\s\"'<>|]*", "<경로>", out)
    out = re.sub(r"(?<![\w.<>])/(?:Users|home|private|var|tmp|Volumes|opt|etc|mnt|root|Applications)/[^\s\"'<>]*",
                 "<경로>", out)
    out = re.sub(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b", "<IP>", out)
    out = re.sub(rf"\b(?:[a-z0-9-]+\.)+(?!{_NOT_HOSTS}\b)[a-z]{{2,24}}\b", "<호스트>", out, flags=re.I)
    names = {os.environ.get("USERNAME", ""), os.environ.get("USER", ""), Path.home().name}
    with contextlib.suppress(Exception):
        import getpass

        names.add(getpass.getuser())
    for name in sorted(filter(lambda n: len(n) >= 3, names), key=len, reverse=True):
        out = re.sub(rf"(?<![\w]){re.escape(name)}(?![\w])", "<사용자>", out, flags=re.I)
    return out


def said_lines(run: Run, most: int = 3) -> list[str]:
    """What the browser wrote that says most about a failure: its FATAL and ERROR lines (else its last lines),
    without Chromium's [pid:tid:time:LEVEL:file(line)] prefix, scrubbed and short."""
    lines: list[str] = []
    for log in (run.log, run.profile / "chrome_debug.log"):
        with contextlib.suppress(OSError):
            with open(log, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(handle.tell() - 16384, 0))
                lines += [x.strip() for x in handle.read().decode("utf-8", "replace").splitlines() if x.strip()]
    loud = [x for x in lines if re.search(r":(FATAL|ERROR):", x) or x[:12].lstrip("[").startswith(("FATAL", "ERROR"))]
    out: list[str] = []
    for line in (loud or lines)[-most * 3:][::-1]:
        line = scrub(re.sub(r"^\[[^\]]{0,120}\]\s*", "", line))
        line = "".join(c for c in line if c.isprintable())[:160]
        if line and line not in out:
            out.append(line)
        if len(out) >= most:
            break
    return out[::-1]


# Windows policies of the browser that bear on rendered mode. Read only: askdb never changes or gets around
# one. Machine policies come before the user's, as the browser applies them.
POLICY_KEYS = {"edge": r"SOFTWARE\Policies\Microsoft\Edge", "chrome": r"SOFTWARE\Policies\Google\Chrome",
               "chromium": r"SOFTWARE\Policies\Chromium"}
POLICY_NAMES = ("RemoteDebuggingAllowed", "DeveloperToolsAvailability", "HeadlessModeEnabled", "HeadlessMode",
                "UserDataDir", "BrowserSignin", "URLBlocklist", "URLAllowlist", "ProxyMode", "ProxyServer",
                "ProxyPacUrl", "ProxySettings")
PRESENCE = {"UserDataDir", "URLBlocklist", "URLAllowlist", "ProxyServer", "ProxyPacUrl", "ProxySettings"}  # paths, hosts
POLICY_WHAT = {"RemoteDebuggingAllowed": "원격 디버깅(이 PC 안에서만 연결)",
               "HeadlessMode": "화면 없는 실행(headless)", "HeadlessModeEnabled": "화면 없는 실행(headless)",
               "DeveloperToolsAvailability": "개발자 도구(원격 디버깅 포함)",
               "UserDataDir": "임시 프로필 폴더로 따로 실행", "BrowserSignin": "로그인 없이 실행"}
POLICY_READER = None  # tests: a function (hive, key, name) -> value or None


def _registry_value(hive: str, key: str, name: str):
    """A policy value, or "set" for a list policy (a subkey of numbered values), or None."""
    import winreg

    root = getattr(winreg, hive)
    with contextlib.suppress(OSError):
        with winreg.OpenKey(root, key) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    with contextlib.suppress(OSError):
        with winreg.OpenKey(root, key + "\\" + name):
            return "set"
    return None


def policies(browser: Browser) -> dict[str, str]:
    """{policy: value} for `browser` on this PC; only whether it is set for those whose value may name a company
    path or host. {} off Windows."""
    reader = POLICY_READER or (_registry_value if osdep.WINDOWS else None)
    if reader is None:
        return {}
    key = POLICY_KEYS["edge" if browser.choice == "edge" else "chromium" if browser.name == "Chromium" else "chrome"]
    out: dict[str, str] = {}
    for hive in ("HKEY_LOCAL_MACHINE", "HKEY_CURRENT_USER"):
        for name in POLICY_NAMES:
            if name in out:
                continue
            try:
                value = reader(hive, key, name)
            except Exception:
                value = None
            if value is not None:
                out[name] = "설정됨" if name in PRESENCE else str(value)[:40]
    return out


def blocking(found: dict) -> tuple[list[str], list[str]]:
    """(policies that stop rendered mode, policies that may) among `found`."""
    hard, maybe = [], []
    if found.get("RemoteDebuggingAllowed") in ("0", "False", "false"):
        hard.append("RemoteDebuggingAllowed")
    if found.get("HeadlessMode") == "2":
        hard.append("HeadlessMode")
    if found.get("HeadlessModeEnabled") in ("0", "False", "false"):
        hard.append("HeadlessModeEnabled")
    if found.get("DeveloperToolsAvailability") == "2":
        hard.append("DeveloperToolsAvailability")
    if "UserDataDir" in found:
        hard.append("UserDataDir")
    if found.get("BrowserSignin") == "2":
        maybe.append("BrowserSignin")
    return hard, maybe


def policy_sentence(name: str, label: str, sure: bool = True) -> str:
    what = POLICY_WHAT.get(name, name)
    head = f"이 PC의 정책({name})이 막고 있습니다" if sure else f"이 PC의 정책({name})이 막고 있을 가능성이 큽니다"
    return (f"{head}: IT 담당자에게 {label}의 {what}을 askdb에 허용해 달라고 요청하세요. "
            "askdb는 정책을 우회하지 않습니다.")


VARIANTS = {"base": "기본 설정", "pipe": "주소 파일 없이 직접 연결(파이프)", "fresh": "새 프로필로 다시", "gpu": "--disable-gpu 없이",
            "headless": "예전 headless 방식", "origin": "Origin 허용(--remote-allow-origins)"}


@dataclass
class Attempt:
    """One start of the browser and what was seen of it."""
    variant: str
    kind: str = ""  # ok, start, profile, exited, no port, handshake, refused, closed, timeout, protocol
    code: int | None = None
    port_after: float | None = None  # seconds until the DevToolsActivePort file was there
    handshake: str = ""
    error: str = ""
    waited: float = 0.0
    said: list = field(default_factory=list)
    path: str = ""  # path_trouble of the profile folder

    @property
    def title(self) -> str:
        return VARIANTS.get(self.variant, self.variant)

    def reason(self) -> str:
        port = f"DevTools 주소 파일은 {self.port_after:.1f}초 만에 생겼지만 " if self.port_after is not None else ""
        text = {
            "ok": "됨",
            "start": f"실행하지 못함: {self.error}",
            "profile": PROFILE_ERROR,
            "exited": f"브라우저가 {self.waited:.1f}초 만에 끝남, {exit_text(self.code or 0)}",
            "no port": f"브라우저는 실행 중이지만 {self.waited:.0f}초 동안 DevTools 주소 파일(DevToolsActivePort)이 생기지 않음",
            "handshake": f"{port}연결이 거절됨: {self.handshake or '이유 없음'}",
            "refused": f"{port}127.0.0.1 연결 실패: {self.error}",
            "closed": f"{port}연결 직후 끊김",
            "timeout": f"{port}{self.waited:.0f}초 동안 답이 없음",
            "protocol": f"{port}알 수 없는 답: {self.error}",
        }.get(self.kind, self.kind or "알 수 없음")
        if self.path:
            text += f", 프로필 {self.path}"
        if self.said and self.kind != "ok":
            text += " · 브라우저 메시지: " + " / ".join(self.said[:2])
        return text


def _socket_error(exc: OSError) -> str:
    code = getattr(exc, "winerror", None) or exc.errno
    known = {10013: "보안 프로그램이나 방화벽이 이 PC 안 연결을 막음", 10061: "연결 거부", 10060: "시간 초과",
             61: "연결 거부", 111: "연결 거부", 13: "권한 없음"}
    return f"{known.get(code, type(exc).__name__)}" + (f"({code})" if code else "")


def _note(attempt: Attempt, exc: BaseException, run: Run) -> None:
    """Fill `attempt` from a failed start, before `run.close` removes the profile with the browser's log."""
    attempt.waited = time.monotonic() - run.started
    code = None
    if run.proc is not None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            code = run.proc.wait(0.3)  # its pipe may close a moment before it can be seen to have ended
    attempt.code = code
    if isinstance(exc, Gone) and str(exc) == "handshake":
        attempt.kind, attempt.handshake = "handshake", scrub(exc.detail)
    elif code is not None:
        attempt.kind = "exited"
    elif isinstance(exc, Gone):
        attempt.kind = {"no port": "no port", "protocol": "protocol"}.get(str(exc), "closed")
    elif isinstance(exc, TimeoutError):
        attempt.kind = "timeout"
    elif isinstance(exc, OSError):
        attempt.kind, attempt.error = "refused", _socket_error(exc)
    else:
        attempt.kind, attempt.error = "protocol", scrub(str(exc))[:160]
    attempt.said = said_lines(run)
    attempt.path = path_trouble(str(run.profile))


def _variant_flags(variant: str, base: list[str]) -> list[str]:
    out = list(base)
    if variant == "gpu":
        out = [f for f in out if f != "--disable-gpu"]
    elif variant == "headless":
        out = ["--headless=old" if f == "--headless=new" else f for f in out]
    elif variant == "origin":
        out.append(f"--remote-allow-origins={ORIGIN}")
    return out


def _follow(attempt: Attempt, browser: Browser, hard) -> list[str]:
    """The variants worth trying after `attempt` failed: none against a policy (nothing gets around one), none
    when Windows refused to run the browser at all or a firewall refused the loopback connection."""
    if hard or attempt.kind in ("start", "refused", "profile") or ((attempt.code or 0) & 0xFFFFFFFF) in STOPPED:
        return []
    if attempt.kind == "exited":
        # each ends at once: cheap to try. Old headless only where the browser still has it (before 132).
        return ["fresh", "gpu"] + (["headless"] if 0 < browser.major < 132 else [])
    if attempt.kind == "handshake":
        return ["origin"] if " 403" in attempt.handshake[:16] else []
    return ["fresh"]  # no port, timeout, closed: once more with a new profile (and leftovers of ours ended)


def _try(browser: Browser, the_plan: Plan, transport: str, variant: str, deadline: float, wait: float,
         session_class=None) -> tuple[Attempt, Run | None, Channel | None, "Session | None"]:
    """Start the browser once with `variant` and ask it its version. On success the run, channel and session are
    the caller's to close; on failure everything is closed and the attempt says why."""
    attempt = Attempt(variant)
    root = None
    if variant in ("fresh", "pipe"):
        if variant == "fresh":
            _kill_leftovers()
        root = _short_root() if path_trouble(_default_temp()) else None
    try:
        run = Run(browser, _variant_flags(variant, flags(the_plan)), transport, root=root)
    except ProfileError:
        attempt.kind = "profile"
        return attempt, None, None, None
    except RenderError as exc:
        attempt.kind, attempt.error = "start", scrub(str(exc).split(": ", 1)[-1])
        return attempt, None, None, None
    channel = None
    try:
        channel = _session_channel(run, deadline, attempt, ORIGIN if variant == "origin" else None, wait)
        session = (session_class or Session)(channel, the_plan, min(deadline, max(run.started + wait,
                                                                                    time.monotonic() + 5)), "")
        session.call("Browser.getVersion")
    except (Gone, TimeoutError, OSError, RenderError) as exc:
        _note(attempt, exc, run)
        if channel:
            channel.close()
        run.close()
        return attempt, None, None, None
    attempt.kind, attempt.waited = "ok", time.monotonic() - run.started
    return attempt, run, channel, session


_GOOD: dict[str, str] = {}  # browser path -> the variant that started last
_RECENT: dict[tuple, _StartFailure] = {}  # short-lived launch failures, per executable and transport


def _start(browser: Browser, the_plan: Plan, transport: str, until: float, attempts: list,
           found=None, *, session_class=None, observe=None):
    """One bounded launch strategy shared by reading and diagnostics. A missing Windows port file
    can be recovered with two private pipes to a new process, before any page is visited."""
    found = policies(browser) if found is None else found
    hard, _ = blocking(found)
    if hard:
        return None
    can_pipe = (osdep.WINDOWS and transport == "port" and browser.choice
                and not os.environ.get("ASKDB_RENDER_TRANSPORT", "").strip() and not _restricted(found))
    preferred = _GOOD.get(browser.path, "base")
    if preferred == "pipe" and not can_pipe:
        preferred = "base"
    order, tried = [preferred], set()
    wait = start_seconds()
    while order:
        variant = order.pop(0)
        if variant in tried:
            continue
        tried.add(variant)
        left = until - time.monotonic()
        if left < 1.0:
            break
        mode = "pipe" if variant == "pipe" else transport
        budget = min(wait, left)
        # Keep time for a second connection and navigation, even in a short live question.
        # The first, default local handshake normally takes less than a second.
        if can_pipe and len(tried) == 1:
            budget = min(budget, 8.0, max(1.0, left / 2))
        attempt, run, channel, session = _try(browser, the_plan, mode, variant, until, budget, session_class)
        attempts.append(attempt)
        if observe:
            observe(attempt)
        if session is not None:
            _GOOD[browser.path] = variant
            return run, channel, session
        follow = _follow(attempt, browser, hard)
        if not follow:
            break
        if can_pipe and variant == "pipe":
            # A remembered pipe stopped working. Recheck the normal startup once.
            order = ["base"] if len(tried) == 1 else []
        elif can_pipe and attempt.kind in ("no port", "exited") and "pipe" not in tried:
            order = ["pipe"]
        else:
            order += [v for v in follow if v not in tried]
    return None


def _cause(browser: Browser, attempts: list, found: dict, offer: bool = True) -> str:
    """The most likely cause in plain words, and what the person or IT can do."""
    hard, _ = blocking(found)
    if hard:
        return policy_sentence(hard[0], browser.label)
    kinds = {a.kind for a in attempts}
    codes = {a.code & 0xFFFFFFFF for a in attempts if a.kind == "exited" and a.code is not None}
    exe = Path(browser.path.replace("\\", "/")).name or browser.name
    if "profile" in kinds:
        return PROFILE_ERROR
    if "start" in kinds:
        out = (f"Windows가 브라우저 실행 자체를 막았습니다(실행 제한 정책이나 보안 프로그램). IT 담당자에게 askdb가 {exe}를 "
               "실행하도록 허용해 달라고 요청하세요.")
    elif kinds == {"exited"} and codes & STOPPED:
        out = ("보안 프로그램(백신·EDR)이나 실행 제한이 원격 디버깅으로 시작한 브라우저를 끝낸 것으로 보입니다. IT 담당자에게 "
               f"askdb가 {exe}를 화면 없이, 이 PC 안 연결(127.0.0.1)로만 제어하도록 허용해 달라고 요청하세요.")
    elif kinds == {"exited"} and 0 in codes:
        out = (f"브라우저가 임시 프로필로 따로 뜨지 않고 바로 끝났습니다. 열린 {browser.name} 창을 모두 닫고 다시 해 보세요. "
               "그래도 같으면 정책이나 보안 프로그램이 막는 것이니 진단 보고서를 IT 담당자에게 보여 주세요.")
    elif kinds == {"exited"}:
        out = "브라우저가 시작하자마자 끝났습니다. 브라우저 메시지와 진단 보고서를 IT 담당자에게 보여 주세요."
    elif "refused" in kinds:
        out = ("보안 프로그램이나 방화벽이 이 PC 안 연결(127.0.0.1)을 막고 있습니다. IT 담당자에게 askdb의 127.0.0.1 연결을 "
               "허용해 달라고 요청하세요.")
    elif "handshake" in kinds:
        out = "브라우저가 DevTools 연결을 거절했습니다. 보안 프로그램이 이 PC 안 연결을 가로채는지 IT 담당자에게 확인해 주세요."
    elif "no port" in kinds and any(a.variant == "pipe" for a in attempts):
        out = "DevTools 주소 파일을 받지 못했고 새 임시 프로필에서도 직접 연결에 실패했습니다. 진단 보고서의 두 시작 결과를 확인하세요."
    elif "no port" in kinds:
        out = ("브라우저는 떴지만 DevTools 연결 주소를 만들지 않았습니다. 느린 PC라면 설정 › 실시간 웹에서 '브라우저 시작을 "
               "기다리는 시간'을 늘려 보세요. 그래도 같으면 정책(RemoteDebuggingAllowed)이나 보안 프로그램이 원격 디버깅을 "
               "막는 것일 가능성이 큽니다.")
    else:
        out = ("브라우저와 연결은 됐지만 제대로 답하지 않았습니다. '브라우저 시작을 기다리는 시간'을 늘려 보고, 그래도 같으면 "
               "진단 보고서를 IT 담당자에게 보여 주세요.")
    others = [b.label for b in installed() if b.name != browser.name and b.choice] if offer else []
    if others:
        out += f" 이 PC에는 {others[0]}도 있습니다: 진단에서 그 브라우저로 바꿔 볼 수 있습니다."
    return out


def explain(browser: Browser, attempts: list, found: dict) -> str:
    """The message of a page that was not drawn because the browser could not be driven: what failed (every
    try), the most likely cause, what to do, and where the diagnosis is."""
    if any(a.kind == "profile" for a in attempts):
        return PROFILE_ERROR
    tried = " · ".join(f"{a.title}: {a.reason()}" for a in attempts) or "시작할 시간이 없었음"
    return (f"{browser.label} 브라우저를 화면 없이 열어 제어하지 못해 이 페이지를 읽지 않았습니다(요청마다 확인할 수 없는 "
            f"방식으로는 읽지 않습니다). 시도: {tried}. {_cause(browser, attempts, found)} 자세히: {DIAGNOSE_HINT}")


def _check_path() -> Path | None:
    with contextlib.suppress(Exception):
        from . import backends

        return backends.settings_path().parent / "browser-check.json"
    return None


def last_check() -> dict | None:
    """The stored last browser check (and `last_failure`, the last page that could not be drawn), or None."""
    path = _check_path()
    try:
        data = json.loads(path.read_text("utf-8")) if path else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data else None


def _store(changes: dict) -> None:
    path = _check_path()
    if path is None:
        return
    with contextlib.suppress(OSError, TypeError, ValueError):
        data = {**(last_check() or {}), **changes}
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8", newline="\n")
        osdep.replace(temp, path)


class _StartupError(RenderError):
    """The detailed failure belongs in diagnostics. The source check and evidence have only 200 characters."""

    def __init__(self, failures: list[_StartFailure], cached: bool):
        detail = " ".join(f.message for f in failures)
        if cached:
            detail += f" (방금 같은 이유로 실패해 {RECENT / 60:g}분 동안은 다시 시작하지 않습니다)"
        super().__init__(detail)
        headline = " · ".join(f.summary for f in failures)
        self.brief = f"{headline[:142]} · {DIAGNOSE_HINT}"


def _restricted(found: dict) -> bool:
    hard, maybe = blocking(found)
    return bool(hard or maybe or (PRESENCE | {"ProxyMode"}).intersection(found))


@dataclass
class _StartFailure:
    at: float
    message: str
    summary: str
    can_switch: bool

    @classmethod
    def capture(cls, browser: Browser, failure: _Fallback):
        attempts, found = failure.attempts, failure.found
        hard, maybe = blocking(found)
        reason = "시작 대기 시간 부족"
        if hard or maybe:
            reason = f"브라우저 정책 {(hard or maybe)[0]} 확인 필요"
        elif attempts:
            last = attempts[-1]
            reason = {
                "no port": f"{last.waited:.0f}초 안에 DevTools 연결 주소를 받지 못했습니다",
                "refused": f"이 PC 안의 연결이 거부됐습니다({last.error})",
                "start": "브라우저를 시작하지 못했습니다. 실행 권한을 확인하세요",
                "profile": "임시 폴더의 쓰기 권한과 남은 공간을 확인하세요",
                "exited": f"시작 중 종료(종료 코드 {last.code})",
                "handshake": "브라우저가 제어 연결을 거절했습니다",
                "timeout": "제어 연결에서 응답을 기다리다 시간이 지났습니다",
                "closed": "제어 연결이 끊겼습니다",
            }.get(last.kind, "브라우저가 올바르게 응답하지 않았습니다")
        summary = f"{browser.label} · {reason}"
        return cls(time.monotonic(), explain(browser, attempts, found), summary, _may_switch(attempts, found))


def _may_switch(attempts: list[Attempt], found: dict) -> bool:
    """Only an unavailable browser, never a policy, security software, or a failed page request."""
    return bool(attempts) and not _restricted(found) and all(
        a.kind in ("exited", "no port", "closed", "timeout", "protocol") and ((a.code or 0) & 0xFFFFFFFF) not in STOPPED
        for a in attempts)


def _alternate(browser: Browser) -> Browser | None:
    """Only the automatic setting allows another installed, unrestricted browser, using the same protocol."""
    if (not browser.choice or os.environ.get(ENV, "").strip() or _settings().get("render_browser") in CHOICES
            or _restricted(policies(browser))):
        return None
    return next((other for other in installed() if other.choice and other.choice != browser.choice
                 and other.path != browser.path and not _restricted(policies(other))), None)


def render(url: str, network: str, hosts=(), wait_ms: int = WAIT_DEFAULT, *, fragment: str = "",
           browser: Browser | None = None, progress=None, seconds: float | None = None) -> Rendered:
    """Draw `url` (+ `fragment`, e.g. "#!/docs") in the PC's browser and return its DOM.
    `url` must already be a normalised address that the crawler fetched and accepted. The browser may take the
    start wait (twice, with one retry) to answer and the page PAGE_TIME after that; `seconds`: a shorter limit for
    the whole (what is left of a live question's time). The process tree is killed at the limit."""
    _sweep_once()
    automatic = browser is None
    browser = browser or find()
    if browser is None:
        raise RenderError(NO_BROWSER)
    wait = start_seconds()
    window = 2 * wait
    limit = window + page_time() if seconds is None else max(min(float(seconds), window + page_time()), 1.0)
    wait_ms = min(max(int(wait_ms), WAIT_MIN), WAIT_MAX, int(min(limit, page_time()) * 1000))
    deadline = time.monotonic() + limit
    the_plan = plan(url, network, hosts)
    if fragment and not re.fullmatch(r"#[!/][^\s#]{0,400}", fragment):
        fragment = ""
    target = url + fragment
    transport = _transport()
    failures: list[_StartFailure] = []
    # A fallback is a second launch, never a second navigation. Keep the same checked addresses,
    # caller's deadline, request meter, consent, and browser pool limits.
    while True:
        fail_key = (browser.path, transport, wait)
        failure = _RECENT.get(fail_key)
        cached = failure is not None and not MANUAL_CHECK.get() and time.monotonic() - failure.at < RECENT
        if not cached:
            key = (browser.path, transport, tuple(flags(the_plan))) if transport != "dump" else None
            got, warm = _GATE.take(max(0.0, deadline - time.monotonic()), key)
            if not got:
                raise RenderError("다른 페이지를 그리는 중이라 기다리다 시간이 지났습니다")
            keep: list[_Warm] = []
            try:
                if transport == "dump":  # only by explicit request, never an automatic fallback
                    if the_plan.proxy:
                        raise RenderError("프록시를 쓰는 사이트는 DevTools 연결로만 그립니다")
                    return _dump(browser, the_plan, target, wait_ms, deadline)
                result = _cdp(browser, the_plan, target, wait_ms, deadline, transport, key, warm, keep)
                _RECENT.pop(fail_key, None)
                return result
            except _Fallback as exc:
                failure = _StartFailure.capture(browser, exc)
                # A question that ran out of time says nothing about the next one's browser.
                if exc.attempts and time.monotonic() < deadline:
                    _RECENT[fail_key] = failure
            finally:
                _GATE.give(keep[0] if keep else None)
        failures.append(failure)
        if automatic and failure.can_switch and time.monotonic() + 1 < deadline:
            other = _alternate(browser)
            if other is not None:
                browser, automatic = other, False
                continue
        error = _StartupError(failures, cached)
        if not cached:
            _store({"last_failure": {"at": dt.datetime.now().isoformat(timespec="seconds"),
                                     "message": scrub(str(error))}})
        raise error


class _Fallback(Exception):
    """The browser could not be driven over the protocol: every try, and the policies found."""

    def __init__(self, attempts: list, found: dict):
        super().__init__("")
        self.attempts, self.found = attempts, found


def _failure(exc: BaseException, run: Run) -> str:
    """One line for a single failed start (appshot): what was seen and what the browser said."""
    attempt = Attempt("base")
    _note(attempt, exc, run)
    return attempt.reason()


def _cdp(browser: Browser, the_plan: Plan, url: str, wait_ms: int, deadline: float, transport: str,
         key: tuple | None = None, warm: "_Warm | None" = None, keep: list | None = None) -> Rendered:
    """Draw one page in a fresh browser context of a browser that is started for it, or of the warm one `warm` (same
    launch configuration). A browser that drew its page cleanly is put in `keep` and is not ended."""
    begun = time.monotonic()
    run = channel = None
    session = None
    found = policies(browser)
    if blocking(found)[0]:
        if warm is not None:
            warm.close()
        raise _Fallback([], found)
    if warm is not None:  # a warm one that does not answer is ended; a fresh one takes its place
        try:
            if not _drain(warm.channel):
                raise Gone("closed")
            session = Session(warm.channel, the_plan, deadline, "")
            session.deadline = min(deadline, time.monotonic() + START_TIME)
            session.call("Browser.getVersion")
            run, channel = warm.run, warm.channel
        except (Gone, TimeoutError, OSError, RenderError):
            warm.close()
            warm = session = None
    launch_ms = 0
    kept = False
    try:
        if warm is None:
            attempts: list[Attempt] = []
            started = _start(browser, the_plan, transport, min(deadline, time.monotonic() + 2 * start_seconds()), attempts,
                             found)
            if started is None:
                raise _Fallback(attempts, found)
            run, channel, session = started
            _STATS["launches"] += 1
            launch_ms = int((time.monotonic() - begun) * 1000)
            warm = _Warm(run, channel, key)
        session.deadline = min(deadline, time.monotonic() + page_time())
        try:
            result = session.open(url, wait_ms)
        except TimeoutError:
            raise RenderError(late_page()) from None
        except Gone:
            raise RenderError(f"{browser.label} 이 도중에 끝났습니다") from None
        result.browser = browser.label
        result.launch_ms = launch_ms
        if keep is not None and key is not None and session.finish():
            keep.append(warm)
            kept = True
        return result
    finally:
        if not kept:
            if channel:
                channel.close()
            if run:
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


# --- 브라우저 진단: a step-by-step self-test the person can run and paste back -----------------------

CHECK_HOST = "askdb-check.test"
CHECK_TEXT = "askdb 시험 문장"
CHECK_PAGES = {
    "/": ("text/html; charset=utf-8", '<!doctype html><html><head><title>askdb</title></head><body><div id="app">'
                                      '</div><script src="/app.js"></script></body></html>'),
    "/app.js": ("text/javascript; charset=utf-8",
                "setTimeout(() => { document.getElementById('app').innerHTML = '<p>%s</p>'; }, 100);" % CHECK_TEXT),
}
DATA_PAGE = "data:text/html;charset=utf-8," + quote(
    "<p id=a>askdb</p><script>document.getElementById('a').textContent += ' 데이터';</script>")
CHECK_TIME = 150.0  # seconds all starts of one check may take
_CHECKING = threading.Lock()


class _CheckSession(Session):
    """`Session` that also lets the data: test page through (it has no host to check)."""

    def on_Fetch_requestPaused(self, params, session) -> None:
        if str((params.get("request") or {}).get("url") or "").startswith("data:"):
            self.fire("Fetch.continueRequest", {"requestId": params.get("requestId")}, session)
            return
        super().on_Fetch_requestPaused(params, session)


def _check_server():
    """A page of this PC drawn by its script, reached as CHECK_HOST (mapped to 127.0.0.1 for this check only)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ctype, body = CHECK_PAGES.get(self.path.split("?")[0], ("text/plain", "없음"))
            data = body.encode()
            self.send_response(200 if self.path.split("?")[0] in CHECK_PAGES else 404)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    return server


def _step(key: str, title: str, ok, detail: str, seconds: float = 0.0) -> dict:
    return {"key": key, "title": title, "ok": ok, "detail": scrub(detail)[:400], "seconds": round(seconds, 1)}


def _where(browser: Browser) -> str:
    if os.environ.get(ENV, "").strip():
        return f"환경 변수 {ENV}"
    low = browser.path.lower().replace("\\", "/")
    if "/program files" in low or low.startswith("/applications/") or low.startswith("/usr/"):
        return "표준 위치"
    return "사용자 폴더" if "appdata" in low or "/users/" in low or "/home/" in low else "다른 위치"


def _page(channel: Channel, the_plan: Plan, url: str, text: str, wait_ms: int = 2000) -> tuple[bool, str, float]:
    began = time.monotonic()
    session = _CheckSession(channel, the_plan, time.monotonic() + 20, "")
    try:
        drawn = session.open(url, wait_ms)
    except TimeoutError:
        return False, "20초 안에 끝나지 않음", time.monotonic() - began
    except Gone:
        return False, "브라우저가 도중에 끝남", time.monotonic() - began
    except RenderError as exc:
        return False, str(exc), time.monotonic() - began
    ok = text in drawn.html
    detail = "스크립트가 그린 글을 읽음" if ok else "글을 읽지 못함(스크립트가 실행되지 않았거나 막힘)"
    if drawn.blocked:
        detail += f", 막힌 호스트 {len(drawn.blocked)}개"
    return ok, detail, time.monotonic() - began


def _close(run, channel) -> None:
    with contextlib.suppress(Exception):
        channel.send("Browser.close")
    with contextlib.suppress(Exception):
        channel.close()
    run.close()


def diagnose(progress=None) -> dict:
    """브라우저 진단: find the browser, read its policies, start it with each launch variant until one answers,
    then draw a data: page and a page of this PC; when the browser fails, try the other installed one (offered,
    not switched to). Stores and returns the result with an anonymised report. Raises Busy when one runs."""
    if not _CHECKING.acquire(blocking=False):
        raise Busy("브라우저 진단이 이미 실행 중입니다.")
    try:
        got, _ = _GATE.take(60, None)
        if not got:
            raise Busy("다른 페이지를 그리는 중이라 진단을 시작하지 못했습니다. 잠시 뒤 다시 해 보세요.")
        try:
            result = _diagnose(progress)
        finally:
            _GATE.give(None)
        _store({key: value for key, value in result.items()})
        return {**result, "last_failure": (last_check() or {}).get("last_failure")}
    finally:
        _CHECKING.release()


def _diagnose(progress=None) -> dict:
    began_all = time.monotonic()
    steps: list[dict] = []

    def add(step: dict) -> None:
        steps.append(step)
        if progress:
            with contextlib.suppress(Exception):
                progress(step)

    _sweep_once()
    every = installed()
    browser = find(fresh=True)
    wait = start_seconds()
    default_transport = _transport()
    if default_transport == "dump":
        default_transport = "port" if osdep.WINDOWS else "pipe"
    transport = default_transport
    attempts: list[Attempt] = []
    found: dict = {}
    alternatives: list[dict] = []
    good = None
    if browser is None:
        add(_step("browser", "브라우저 찾기", False, describe()))
    else:
        others = [b.label for b in every if b.name != browser.name]
        add(_step("browser", "브라우저 찾기", True, f"{browser.label if browser.version else browser.name + ' (버전 모름)'}"
                  f" · {_where(browser)}" + (f" · 이 PC의 다른 브라우저: {', '.join(others)}" if others else "")))
        found = policies(browser)
        hard, maybe = blocking(found)
        listed = ", ".join(f"{k}={v}" for k, v in found.items())
        if not osdep.WINDOWS and POLICY_READER is None:
            add(_step("policy", "브라우저 정책", None, "Windows가 아니라 확인하지 않음"))
        else:
            add(_step("policy", "브라우저 정책", not hard,
                      (policy_sentence(hard[0], browser.label) + " " if hard else "")
                      + (f"찾은 정책: {listed}" if listed else "관련 정책 없음")
                      + (f" · 막을 수 있는 정책: {', '.join(maybe)}" if maybe and not hard else "")))
        temp = _default_temp()
        trouble = path_trouble(temp) if temp else "기본 임시 폴더를 사용할 수 없음"
        short = _short_root()
        add(_step("temp", "임시 폴더", not trouble or short is not None,
                  "문제 없음" if not trouble else f"{trouble}: 다시 시도할 때 짧은 영문 경로를 씀" if short
                  else f"{trouble}: 대신 쓸 짧은 영문 경로가 없음"))
        server = _check_server()
        try:
            port = server.server_address[1]
            the_plan = Plan(("http", CHECK_HOST, port), rules=[f"MAP {CHECK_HOST}:{port} 127.0.0.1:{port}",
                                                               "MAP * ~NOTFOUND"])

            def observe(attempt):
                add(_step(f"start-{attempt.variant}", f"시작: {attempt.title}", attempt.kind == "ok",
                          attempt.reason(), attempt.waited))

            started = _start(browser, the_plan, transport, began_all + CHECK_TIME, attempts, found,
                             session_class=_CheckSession, observe=observe)
            last = attempts[-1] if attempts else None
            if started:
                good = (last, started[0], started[1])
            if last and last.variant == "pipe":
                transport = "pipe"
            if transport == "port" and last is not None:
                add(_step("port", "DevTools 주소 파일", last.port_after is not None,
                          f"{last.port_after:.1f}초 만에 생김" if last.port_after is not None
                          else f"{last.waited:.0f}초 동안 생기지 않음"))
                if last.port_after is not None:
                    shook = last.kind not in ("handshake", "refused")
                    add(_step("handshake", "이 PC 안 연결(127.0.0.1)", shook,
                              "연결됨(Origin 헤더 없음)" if shook else last.reason()))
            if good:
                attempt, run, channel = good
                try:
                    ok, detail, took = _page(channel, the_plan, DATA_PAGE, "askdb 데이터", 1000)
                    add(_step("data", "data: 시험 페이지", ok, detail, took))
                    ok, detail, took = _page(channel, the_plan, f"http://{CHECK_HOST}:{port}/", CHECK_TEXT)
                    add(_step("local", "스크립트로 그리는 시험 페이지(이 PC 안)", ok, detail, took))
                finally:
                    _close(run, channel)
                _RECENT.clear()
            else:
                for key, title in (("data", "data: 시험 페이지"), ("local", "스크립트로 그리는 시험 페이지(이 PC 안)")):
                    add(_step(key, title, None, "브라우저를 제어하지 못해 건너뜀"))
                for other in every if _may_switch(attempts, found) else ():
                    if other.name == browser.name or not other.choice or _restricted(policies(other)):
                        continue
                    left = began_all + CHECK_TIME + 30 - time.monotonic()
                    if left < 3:
                        break
                    a, run, channel, session = _try(other, the_plan, default_transport, "base",
                                                    time.monotonic() + min(wait, left) + 10, min(wait, left),
                                                    _CheckSession)
                    ok, detail = a.kind == "ok", a.reason()
                    if session is not None:
                        try:
                            ok, detail, _ = _page(channel, the_plan, f"http://{CHECK_HOST}:{port}/", CHECK_TEXT)
                        finally:
                            _close(run, channel)
                    add(_step(f"other-{other.choice}", f"다른 브라우저: {other.label}", ok, detail, a.waited))
                    alternatives.append({"choice": other.choice, "label": other.label, "ok": ok})
        finally:
            server.shutdown()
            server.server_close()
    passed = any(s["key"] == "local" and s["ok"] for s in steps)
    advice = ""
    if browser is None:
        advice = NO_BROWSER
    elif not passed:
        if good or (not attempts and not blocking(found)[0]):
            advice = "시험 페이지를 읽지 못했습니다. 보고서를 IT 담당자에게 보여 주세요."
        else:
            advice = _cause(browser, attempts, found, offer=False)
        ready = [a["label"] for a in alternatives if a["ok"]]
        if ready:
            advice += f" {ready[0]}로는 읽을 수 있습니다: '사용할 브라우저'에서 고르세요."
    result = {"at": dt.datetime.now().isoformat(timespec="seconds"), "ok": passed,
              "browser": browser.label if browser else None, "steps": steps, "advice": scrub(advice),
              "alternatives": alternatives}
    result["report"] = report(result, wait, transport)
    return result


def report(result: dict, wait: float, transport: str) -> str:
    """The short anonymised text the person can paste back: versions and what each step saw, nothing that names
    the person, their folders or the company's sites."""
    import platform

    mark = {True: "✓", False: "✗", None: "–"}
    system = f"{platform.system()} {platform.release()} ({platform.version()[:40]}, {platform.machine()})"
    lines = [f"askdb 브라우저 진단 · askdb {__version__} · {result['at'][:16].replace('T', ' ')}",
             f"OS: {system} · 연결: {'포트(127.0.0.1)' if transport == 'port' else '파이프'} · 시작 대기 {wait:g}초",
             f"결과: {'통과' if result['ok'] else '실패'}"]
    lines += [f"{mark.get(s['ok'], '–')} {s['title']}: {s['detail']}" + (f" ({s['seconds']:g}초)" if s["seconds"] else "")
              for s in result["steps"]]
    if result.get("advice"):
        lines.append(f"조언: {result['advice']}")
    return scrub("\n".join(lines))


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
        message = exc.brief if isinstance(exc, _StartupError) else str(exc)
        raise website.Failed(f"브라우저로 읽지 못함: {message}", transient=True) from None
    parts = urlsplit(drawn.url)
    if parts.scheme not in ("http", "https") or website._origin(drawn.url) != website._origin(final):
        raise website.Failed("브라우저로 읽지 못함: 페이지가 다른 주소로 이동했습니다", definite=True)
    doc = drawn.document
    doc.rendered = True
    return doc, drawn


def fragment_of(source: dict) -> str:
    value = source.get("fragment") if isinstance(source, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"#[!/][^\s#]{0,400}", value) else ""
