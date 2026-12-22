"""A website as a source: crawl one origin into a folder of text files.

The existing folder ingestion reads that folder, so everything about addresses, HTTP,
HTML, robots.txt and the cache is here. URLs, DNS answers, headers and pages are untrusted.
"""
from __future__ import annotations

import base64
import codecs
import contextlib
import contextvars
import csv
import datetime as dt
import hashlib
import http.client
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import unicodedata
import urllib.request
import zlib
from collections import Counter, deque
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from html.parser import HTMLParser
from ipaddress import IPv4Address, ip_address, ip_network
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, unquote_plus, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from . import __version__, netconf, osdep, winproxy
from .ingest import decode_text, item_reporter, redact, sensitive_column

DELAY, TIMEOUT, RESPONSE_TIME, CRAWL_TIME = 1.0, 10, 30, 900  # seconds
MAX_BODY, MAX_STORED, MAX_TOTAL, MAX_ROBOTS = 2_000_000, 900_000, 100_000_000, 500_000
MAX_URL, MAX_LINKS, MAX_VARIANTS, MAX_HOPS, MAX_FAILS = 500, 1000, 20, 5, 5
MAX_TABLES, MAX_COLUMNS, MAX_ROWS = 5, 50, 5000
MAX_NAME = 93  # stem; with ".t5.csv" a file name stays within 100 characters (Windows paths)
METADATA = {"169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254"}
PRIVATE = [ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                   "100.64.0.0/10", "198.18.0.0/15", "fc00::/7")]
NAT64, LOW6 = ip_network("64:ff9b::/96"), ip_network("::/8")
PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
# Read and then judged by the body: servers that send a page without a type, or with a generic one
# (an extensionless address, a .php/.aspx/.jsp/.do page behind a misconfigured server).
SNIFFED = ("", "application/octet-stream", "binary/octet-stream", "application/unknown", "text/x-html",
           "application/html", "application/x-httpd-php", "text/xml", "application/xml")
HTML_START = re.compile(rb"\s*(?:<\?xml[^>]{0,200}>\s*)?(?:<!--.{0,2000}?-->\s*)*"
                        rb"<(?:!doctype\s+html|html[\s>]|head[\s>]|body[\s>])", re.I | re.S)
NOT_PAGES = set(".pdf .zip .hwp .hwpx .docx .xlsx .pptx .png .jpg .jpeg .gif .svg .webp .ico "
                ".css .js .json .xml .mp3 .mp4 .exe .dmg .gz .tar .7z".split())
TRACKING = {"fbclid", "gclid", "phpsessid", "jsessionid", "sid", "sessionid", "session_id"}
TEXT_CODECS = ("utf", "cp", "iso", "euc", "shift", "big5", "gb", "ascii", "koi8", "mac", "tis")
SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "nav", "footer"}
HIDDEN_TAGS = SKIP_TAGS - {"nav", "footer"}
BLOCK_TAGS = set("p div br li tr h1 h2 h3 h4 h5 h6 ul ol table section article header aside main "
                 "blockquote pre dl dt dd hr form figure figcaption caption address".split())
JS_ONLY = "JavaScript로 그리는 페이지(본문 없음)"
FRAME_HINT = "페이지 안에 다른 화면(프레임)이 있습니다. 본문이 있는 페이지 주소를 직접 등록하세요."
JS_HINT = (" - 자료 설정에서 'JavaScript로 그리는 페이지 읽기(이 PC의 Edge/Chrome 사용)'를 켜면 "
           "브라우저로 그려서 읽습니다")
WHOLE = "(사이트 전체)"
COLUMNS = ["url", "path", "title", "fetched_at", "state"]
_TLS: contextvars.ContextVar = contextvars.ContextVar("askdb_tls", default=None)
_PROXY: contextvars.ContextVar = contextvars.ContextVar("askdb_proxy", default=None)  # settings being tried


def normalize(url: str) -> str:
    """Canonical form of an address. Syntax and secret rules only, no network."""
    if any(c.isspace() or ord(c) < 32 or c in "\\\x7f" for c in url):
        raise ValueError("주소에 공백·제어 문자·역슬래시를 쓸 수 없습니다")
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("http 또는 https 주소만 쓸 수 있습니다")
    if "@" in parts.netloc:
        raise ValueError("아이디·비밀번호가 들어간 주소는 쓸 수 없습니다")
    try:
        host, port = parts.hostname, parts.port
        if host and ":" not in host:
            host = host.encode("idna").decode().lower()
    except ValueError:  # includes UnicodeError
        host = port = None
    if not host or port == 0 or not re.fullmatch(r"[a-z0-9._~-]+|[0-9a-f:.]*:[0-9a-f:.]*", host):
        raise ValueError("주소의 호스트 이름 또는 포트가 올바르지 않습니다")
    netloc = f"[{host}]" if ":" in host else host
    if port and port != (443 if scheme == "https" else 80):
        netloc += f":{port}"
    segments: list[str] = []
    raw = [s.split(";")[0] for s in (parts.path or "/").split("/")[1:]]
    for i, segment in enumerate(raw):
        dots = segment.lower().replace("%2e", ".")
        if dots == "..":
            del segments[-1:]
        if dots not in (".", ".."):
            segments.append(segment)
        elif i == len(raw) - 1:
            segments.append("")
    safe = "/%:@!$&'()*+,;=-._~?[]"
    path = quote("/" + "/".join(segments), safe=safe)
    pairs = []
    for pair in parts.query.split("&"):
        key = unquote_plus(pair.split("=")[0])
        if not pair or key.lower().startswith("utm_") or key.lower() in TRACKING:
            continue
        if sensitive_column(key) or key.lower() in ("sig", "signature", "auth"):
            raise ValueError("비밀값으로 보이는 항목이 있는 주소는 쓸 수 없습니다")
        pairs.append((key, quote(pair, safe=safe)))
    query = "&".join(pair for _, pair in sorted(pairs, key=lambda p: p[0]))
    out = f"{scheme}://{netloc}{path}" + (f"?{query}" if query else "")
    if len(out) > MAX_URL:
        raise ValueError(f"주소가 너무 깁니다({MAX_URL}자 초과)")
    if redact(url)[0] != url or redact(out)[0] != out:
        raise ValueError("비밀값으로 보이는 문자열이 있는 주소는 쓸 수 없습니다")
    return out


def classify(ip) -> str | None:
    """"public", "private", or None for an address that is never contacted."""
    ip = ip_address(str(ip).split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in NAT64:
            ip = IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip.sixtofour:  # 6to4 carries an IPv4 address; Python versions disagree on is_global
            ip = ip.sixtofour
        elif ip.teredo:
            return None
        elif ip in LOW6:
            return None
    if str(ip) in METADATA:
        return None
    if any(ip in network for network in PRIVATE):
        return "private"
    return "public" if ip.is_global and not ip.is_multicast else None


def lookup(host: str, port: int) -> list[str]:
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in found))


class Unresolvable(OSError):
    """The name did not resolve (offline, VPN down): an outage, not a refusal."""


def _judge(host: str, port: int) -> tuple[list[str], str | None]:
    """The host's addresses and the first private one; refuses the host if any is forbidden."""
    try:
        ips = lookup(host, port)
    except (OSError, UnicodeError):
        ips = []
    if not ips:
        raise Unresolvable(f"주소를 찾을 수 없습니다: {host}")
    private = None
    for ip in ips:
        kind = classify(ip)
        if kind is None:
            raise RuntimeError(f"연결하지 않는 주소입니다: {host} -> {ip} "
                               "(루프백·링크 로컬·클라우드 메타데이터·예약 주소)")
        if kind == "private":
            private = private or ip
    return ips, private


class ProxyError(OSError):
    """The failure was at the proxy. The text names its host and port, never its credentials."""


@dataclass
class Proxy:
    host: str
    port: int
    auth: str | None = field(default=None, repr=False)  # Proxy-Authorization value

    @property
    def shown(self) -> str:
        return f"[{self.host}]:{self.port}" if ":" in self.host else f"{self.host}:{self.port}"

    def headers(self) -> dict:
        return {"Proxy-Authorization": self.auth} if self.auth else {}


NO_NTLM = "NTLM·Kerberos(Negotiate) 프록시 인증은 지원하지 않습니다"
PROXY_HINT = " (바깥 접속에 프록시가 필요한 조직이라면 설정 › 네트워크에 적거나 HTTPS_PROXY 를 설정하세요)"


def _loopback(host: str) -> bool:
    name = host.rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        ip = ip_address(name.split("%")[0])
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def proxy_for(scheme: str, host: str, port: int) -> Proxy | None:
    """The proxy for this address: the one typed in 설정 › 네트워크, else (자동) what the HTTP(S)_PROXY
    variables or the Windows/macOS system settings name. PAC scripts are not evaluated. Loopback never
    goes through a proxy."""
    config = _PROXY.get() or netconf.current()
    if config["mode"] == "off" or _loopback(host):
        return None
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    if netconf.bypassed(host, port, config["no_proxy"]):
        return None
    manual = config["mode"] == "manual"
    if manual:
        value = config["address"]
    else:
        value = winproxy.lookup(scheme, host, port)[0]  # Windows: what a PAC script or 자동 검색 says
        if value is None:
            value = (urllib.request.getproxies().get(scheme) or "").strip()
            if value and urllib.request.proxy_bypass(target):
                return None
    if not value:
        return None
    try:
        parts = urlsplit(value if "://" in value else "http://" + value)
        kind, name, number = parts.scheme.lower(), parts.hostname, parts.port or 80
        user, password = parts.username, parts.password
        if "@" in parts.path + parts.query + parts.fragment:  # an unencoded / ? # in a password:
            raise ValueError  # the "host" would be a piece of it
    except ValueError:  # the value may hold a password: never quote it
        kind, name = "", None
    # "https://" is what people and old Windows settings write for an ordinary HTTP proxy
    if kind not in ("http", "https") or not name or not re.fullmatch(r"[\w.:-]+", name):
        raise ProxyError("프록시 설정을 읽을 수 없습니다. HTTP(S)_PROXY 는 http://호스트:포트 형식이어야 "
                         "합니다(SOCKS 는 지원하지 않습니다)")
    pair = config["userpass"] if manual else None
    if not manual and user is not None:
        pair = f"{unquote(user)}:{unquote(password or '')}"
    auth = "Basic " + base64.b64encode(pair.encode()).decode() if pair else None
    return Proxy(name, number, auth)


def _no_proxy_hint(scheme: str, host: str, port: int) -> str:
    """What to add to a failure of a direct connection."""
    config = _PROXY.get() or netconf.current()
    if config["mode"] != "auto":
        return ""
    note = winproxy.lookup(scheme, host, port)[1]
    return f" ({note})" if note else PROXY_HINT


@contextlib.contextmanager
def direct_only(wanted: bool):
    """A source registered without "Windows 프록시 설정 사용": no proxy at all while this is open."""
    token = _PROXY.set({**netconf.defaults(), "mode": "off", "userpass": None}) if wanted else None
    try:
        yield
    finally:
        if token:
            _PROXY.reset(token)


def _refused(proxy: Proxy, status: int) -> ProxyError:
    if status == 407:
        return ProxyError(f"프록시 {proxy.shown} 가 인증을 요구하거나 거절했습니다 (407). "
                          f"설정 › 네트워크에 아이디·비밀번호를 적으세요(자동이면 HTTPS_PROXY=http://아이디:비밀번호@호스트:포트). "
                          f"Basic 인증만 쓸 수 있고 "
                          f"{NO_NTLM}")
    return ProxyError(f"프록시 {proxy.shown} 가 연결을 거부했습니다 (HTTP {status})")


def probe(host: str, port: int, scheme: str = "https") -> str:
    try:
        return "private" if _judge(host, port)[1] else "public"
    except Unresolvable as exc:  # behind a proxy this computer may not resolve outside names
        if proxy_for(scheme, host, port) is None:
            raise Unresolvable(f"{exc}{_no_proxy_hint(scheme, host, port)}") from None
        addresses(host, port, "public", proxied=True)
        return "public"


def addresses(host: str, port: int, network: str, proxied: bool = False) -> list[str]:
    """Every address a request may connect to. The ONLY place that judges addresses.
    Policy changes (e.g. an allowlist) belong here and nowhere else.
    `proxied`: the proxy resolves and connects, so this only refuses what can be seen here,
    and a name that does not resolve here gives [] instead of an outage."""
    try:
        ips, private = _judge(host, port)
    except Unresolvable:
        if not proxied:
            raise
        if re.fullmatch(r"0x[0-9a-f]*|\d+", host.rstrip(".").rsplit(".", 1)[-1]):  # an IP in disguise
            raise RuntimeError(f"연결하지 않는 주소입니다: {host}") from None
        return []
    if private and network != "private":
        raise RuntimeError(f"{host} 는 공개 주소로 등록됐는데 내부 주소({private})로 바뀌었습니다. "
                           "의도한 변경이면 이 자료를 지우고 다시 추가하세요.")
    return ips


def tls_context() -> ssl.SSLContext:
    """Verifying context; on macOS also trusts the admin-managed System keychains."""
    context = ssl.create_default_context()
    for keychain in ("/Library/Keychains/System.keychain",
                     "/System/Library/Keychains/SystemRootCertificates.keychain"):
        # Only macOS: elsewhere these paths (and /usr/bin/security) could be anyone's files.
        if not (osdep.macos() and Path(keychain).is_file()):
            continue
        try:
            out = subprocess.run(["/usr/bin/security", "find-certificate", "-a", "-p", keychain],
                                 timeout=10, capture_output=True, text=True, encoding="utf-8",
                                 errors="replace").stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for block in re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----",
                                out, re.S):
            with contextlib.suppress(ssl.SSLError):
                context.load_verify_locations(cadata=block)
    return context


class Failed(Exception):
    """A requested page that is not stored. `definite`: the site really answered "not this".
    `refused`: the address may not be contacted at all."""

    def __init__(self, reason: str, definite=False, transient=False, stop=False, elsewhere=False,
                 refused=False):
        super().__init__(reason)
        self.reason, self.definite, self.transient = reason, definite, transient
        self.stop, self.elsewhere, self.refused = stop, elsewhere, refused


@dataclass
class Response:
    status: int
    headers: http.client.HTTPMessage
    ctype: str
    body: bytes | None  # None: a type that is not read


class Pinned(http.client.HTTPConnection):
    """Connects to an address that was already checked; Host and TLS still use the name."""

    def __init__(self, host: str, port: int, ip: str, context: ssl.SSLContext | None):
        if context:
            self.default_port = 443
        super().__init__(host, port)
        self.ip, self.context = ip, context

    def connect(self) -> None:
        sock = socket.create_connection((self.ip, self.port), TIMEOUT)
        try:
            self.sock = (self.context.wrap_socket(sock, server_hostname=self.host)
                         if self.context else sock)
        except BaseException:
            sock.close()
            raise


class Tunneled(Pinned):
    """Through the proxy: CONNECT for https (TLS to the real name inside), else a plain request."""

    def __init__(self, host: str, port: int, proxy: Proxy, context: ssl.SSLContext | None):
        super().__init__(host, port, "", context)
        self.proxy = proxy

    def connect(self) -> None:
        try:
            sock = socket.create_connection((self.proxy.host, self.proxy.port), TIMEOUT)
        except OSError as exc:
            raise ProxyError(f"프록시 {self.proxy.shown} 에 연결하지 못했습니다 "
                             f"({type(exc).__name__})") from None
        try:
            if self.context:
                self._connect_tunnel(sock)
                sock = self.context.wrap_socket(sock, server_hostname=self.host)
            self.sock = sock
        except BaseException:
            sock.close()
            raise

    def _connect_tunnel(self, sock: socket.socket) -> None:
        name = f"[{self.host}]" if ":" in self.host else self.host
        lines = [f"CONNECT {name}:{self.port} HTTP/1.1", f"Host: {name}:{self.port}",
                 f"User-Agent: askdb/{__version__} (site crawler)",
                 *(f"{k}: {v}" for k, v in self.proxy.headers().items())]
        try:
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            with http.client.HTTPResponse(sock, method="CONNECT") as reply:
                reply.begin()
                status = reply.status
        except (OSError, http.client.HTTPException) as exc:
            raise ProxyError(f"프록시 {self.proxy.shown} 가 응답하지 않습니다 "
                             f"({type(exc).__name__})") from None
        if status != 200:
            raise _refused(self.proxy, status)


def _abort(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):  # unblocks a read that a trickling server keeps alive
        socket.socket.shutdown(sock, socket.SHUT_RDWR)


def fetch(url: str, network: str, deadline: float, accept: tuple = PAGE_TYPES, reader=None) -> Response:
    """ONE request on a new connection; redirects are not followed. `accept`: the content types whose body is
    read; `reader(raw, deadline) -> bytes` reads it instead of `_read` (a sitemap is parsed while it streams)."""
    parts = urlsplit(url)
    https = parts.scheme == "https"
    host, port = parts.hostname, parts.port or (443 if https else 80)
    context = (_TLS.get() or tls_context()) if https else None
    # a site registered as internal is always fetched directly
    proxy = proxy_for(parts.scheme, host, port) if network == "public" else None
    if proxy:
        addresses(host, port, network, proxied=True)
        connection = Tunneled(host, port, proxy, context)
        connection.connect()
    else:
        error: OSError | None = None
        for ip in addresses(host, port, network):
            connection = Pinned(host, port, ip, context)
            try:
                connection.connect()
                break
            except OSError as exc:
                error = exc
        else:
            raise error
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    extra = {}
    if proxy and not https:  # a proxy takes the whole address
        target, extra = f"http://{parts.netloc}{target}", proxy.headers()
    watchdog = threading.Timer(max(deadline - time.monotonic(), 0.1), _abort, [connection.sock])
    watchdog.daemon = True
    watchdog.start()
    try:
        connection.request("GET", target, headers={
            "User-Agent": f"askdb/{__version__} (site crawler)",
            "Accept-Encoding": "gzip", "Connection": "close", **extra})
        with connection.getresponse() as raw:
            ctype = (raw.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if proxy and not https and raw.status == 407:
                raise _refused(proxy, 407)
            if raw.status != 200:
                return Response(raw.status, raw.headers, ctype, b"")
            if accept is not PAGE_TYPES or reader is not None:  # a sitemap: its own types and reader
                if ctype not in accept and parts.path != "/robots.txt":
                    return Response(raw.status, raw.headers, ctype, None)
                return Response(raw.status, raw.headers, ctype, (reader or _read)(raw, deadline))
            if ctype not in PAGE_TYPES and ctype not in SNIFFED and parts.path != "/robots.txt":
                return Response(raw.status, raw.headers, ctype, None)
            body = _read(raw, deadline)
            if parts.path != "/robots.txt":
                ctype = sniff(ctype, body)
                if ctype not in PAGE_TYPES:
                    return Response(raw.status, raw.headers, ctype or "", None)
            return Response(raw.status, raw.headers, ctype, body)
    finally:
        watchdog.cancel()
        connection.close()


def sniff(ctype: str, body: bytes) -> str:
    """The type a page is read as. A body that starts like HTML is HTML whatever the server called it
    (no type, octet-stream, XML, or text/plain from a misconfigured server). Anything else keeps its
    type, and one without a type is not read (it may be any file)."""
    if ctype in ("text/html", "application/xhtml+xml"):
        return ctype
    if HTML_START.match(body[:4096].lstrip(b"\xef\xbb\xbf")):
        return "text/html"
    return ctype if ctype == "text/plain" else ""


def _read(raw: http.client.HTTPResponse, deadline: float) -> bytes:
    """The body, inflated, with both sizes capped while reading."""
    encoding = (raw.headers.get("Content-Encoding") or "").strip().lower()
    if encoding not in ("", "identity", "gzip"):
        raise Failed(f"지원하지 않는 압축 방식: {encoding[:40]}")
    if raw.length is not None and raw.length > MAX_BODY:
        raise Failed("크기 초과")
    inflate = zlib.decompressobj(47) if encoding == "gzip" else None
    body, received = bytearray(), 0
    while True:
        chunk = raw.read1(65536)
        if time.monotonic() > deadline:
            raise TimeoutError
        if not chunk:
            break
        received += len(chunk)
        if inflate is None:
            body += chunk
        while inflate and chunk and len(body) <= MAX_BODY:
            try:
                body += inflate.decompress(chunk, MAX_BODY + 1 - len(body))
            except zlib.error:
                raise Failed("압축 해제 실패") from None
            chunk = inflate.unconsumed_tail
        if received > MAX_BODY or len(body) > MAX_BODY:
            raise Failed("크기 초과")
    if raw.length or (inflate and not inflate.eof):
        raise OSError("응답이 중간에 끊겼습니다")
    return bytes(body)


@dataclass
class Extracted:
    title: str = ""
    text: str = ""
    links: list[str] = field(default_factory=list)
    anchors: list[str] = field(default_factory=list)  # the words of each link, beside `links`
    tables: list[list[list[str]]] = field(default_factory=list)
    noindex: bool = False
    nofollow: bool = False
    has_script: bool = False
    app_root: bool = False  # a mount point of a script app (#root, #app, __NEXT_DATA__, "enable JavaScript")
    error: bool = False
    has_body: bool = False  # actual text beyond a title, site header or loading indicator
    login: bool = False  # evidence of a sign-in screen, not a guess from the length
    has_frame: bool = False
    rendered: bool = False


# Signs that a script draws the page: the mount points of React, Vue, Next, Nuxt, Gatsby, Angular, Svelte,
# and a <noscript> that asks for JavaScript. With little text such a page is drawn in the browser.
APP_IDS = {"root", "app", "__next", "__nuxt", "___gatsby", "q-app", "svelte", "react-root", "main-app", "application"}
APP_DATA = {"__NEXT_DATA__", "__NUXT_DATA__", "__NUXT__"}
APP_ATTRS = {"ng-app", "data-reactroot", "ng-version", "data-server-rendered", "data-v-app"}
NOSCRIPT_ASK = re.compile(r"(enable|turn on|need|requires?)\W+(\w+\W+){0,3}javascript|javascript\W+(\w+\W+){0,3}"
                          r"(required|enabled|disabled|needed)|자바\s*스크립트|javascript\s*(를|을|가|이)", re.I)
APP_TEXT = 600  # characters: an app root with less text than this is a shell
HEADINGS = {"header", "h1", "h2", "h3", "h4", "h5", "h6"}
LOADING = re.compile(r"(?:loading(?:,? please wait)?|please wait|잠시만? 기다려 ?주세요|"
                     r"(?:페이지를? |데이터를? |내용을? )?(?:로딩|(?:불러오는|로딩|처리|준비) ?중(?:입니다)?))", re.I)
SIGN_IN = re.compile(r"(?:로그인(?:이 필요(?:합니다)?|해 ?주세요)?|(?:please )?(?:log ?in|sign ?in)"
                     r"(?: required| to continue)?)[ .!]*", re.I)


def js_drawn(doc: Extracted) -> bool:
    """A page whose text was not in the HTML the server sent: scripts and almost no text, or the mount point of
    a script app with little text. Such a page is read by drawing it in the browser (webrender)."""
    if doc.rendered:  # a mounted app keeps its scripts even after drawing a short answer
        return not doc.has_body
    return (doc.has_script and len(doc.text) < 200) or (doc.app_root and len(doc.text) < APP_TEXT)


def body_hint(doc: Extracted, blocked: list[str]) -> str:
    """An empty DOM alone is not evidence of a login requirement."""
    if doc.login:
        return "로그인 화면이 표시됐습니다. 실시간 읽기는 로그인하지 않은 임시 브라우저를 사용합니다."
    if doc.has_frame:
        return FRAME_HINT
    if blocked:
        return "브라우저로 열었지만 본문이 없습니다. 차단된 요청이 있습니다. 브라우저로 읽기 설정에서 허용한 호스트를 확인하세요."
    return "브라우저로 열었지만 본문이 없습니다. 브라우저로 읽기 설정에서 그리기를 기다리는 최대 시간을 늘려 보세요."


def _squash(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.doc = Extracted()
        self.out: list[str] = []
        self.title: list[str] = []
        self.hrefs: list[str] = []
        self.base: str | None = None
        self.skip, self.in_title = 0, False
        self.heading = self.form = 0
        self.form_body = False
        self.hidden = 0  # inside script, style ...: no words of a link come from there
        self.noscript = 0
        self.words: list[list[str]] = []  # the words of each link of `hrefs`
        self.anchor: list[str] | None = None
        self.open: list[dict] = []  # nested tables, innermost last

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        self.in_title = tag == "title" and not self.skip and not self.title
        self.doc.has_script |= tag == "script"
        self.noscript += tag == "noscript"
        if (a.get("id") in APP_IDS and tag in ("div", "main", "section", "body", "app-root")) \
                or (tag == "script" and a.get("id") in APP_DATA) or tag == "app-root" \
                or any(k in APP_ATTRS for k in a):
            self.doc.app_root = True
        self.skip += tag in SKIP_TAGS
        self.hidden += tag in HIDDEN_TAGS
        self.heading += tag in HEADINGS
        self.form += tag == "form"
        if not self.skip:
            self.doc.has_frame |= tag in ("frame", "iframe")
            self.doc.login |= tag == "input" and a.get("type", "").lower() == "password"
        link = a.get("href") if tag == "a" else a.get("src") if tag in ("frame", "iframe") else None
        if link and len(self.hrefs) < MAX_LINKS and "nofollow" not in a.get("rel", "").lower():
            self.hrefs.append(link.strip())
            self.anchor = [a["title"][:200] + " "] if a.get("title") else []
            self.words.append(self.anchor)
            if tag != "a":
                self.anchor = None
        elif tag == "base" and self.base is None:
            self.base = a.get("href")
        elif tag == "meta" and a.get("name", "").lower() == "robots":
            rules = a.get("content", "").lower()
            self.doc.noindex |= "noindex" in rules or "none" in rules
            self.doc.nofollow |= "nofollow" in rules or "none" in rules
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.out.append("\n")
        if tag[0] == "h" and tag[1:] in "123456" and len(tag) == 2:
            self.out.append("#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("- ")
        self.table_start(tag, a)

    def table_start(self, tag, a):
        if tag == "table":
            if self.open:
                self.open[-1]["bad"] = True
            self.open.append({"rows": [], "row": None, "cell": None, "bad": False})
        elif tag in ("tr", "td", "th") and self.open:
            table = self.open[-1]
            if tag == "tr" or table["row"] is None:
                table["row"], table["cell"] = [], None
                table["bad"] |= len(table["rows"]) > MAX_ROWS
                if len(table["rows"]) <= MAX_ROWS:
                    table["rows"].append(table["row"])
            if tag != "tr":
                if table["row"]:
                    self.out.append("\0")  # cell boundary, shown as " | "
                table["cell"] = []
                table["bad"] |= "colspan" in a or "rowspan" in a or len(table["row"]) > MAX_COLUMNS
                if len(table["row"]) <= MAX_COLUMNS:
                    table["row"].append((tag, table["cell"]))

    def handle_endtag(self, tag):
        self.in_title = False
        if tag in HEADINGS:
            self.heading = max(self.heading - 1, 0)
        if tag == "form":
            self.form = max(self.form - 1, 0)
        if tag == "noscript":
            self.noscript = max(self.noscript - 1, 0)
        if tag == "a":
            self.anchor = None
        if tag in SKIP_TAGS:
            self.skip = max(self.skip - 1, 0)
        if tag in HIDDEN_TAGS:
            self.hidden = max(self.hidden - 1, 0)
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.out.append("\n")
        if tag in ("td", "th", "tr") and self.open:
            self.open[-1]["cell"] = None
        elif tag == "table" and self.open:
            self.finish(self.open.pop())

    def finish(self, table):
        rows = [row for row in table["rows"] if row]
        if table["bad"] or len(self.doc.tables) >= MAX_TABLES or not 3 <= len(rows) <= MAX_ROWS + 1:
            return
        width = len(rows[0])
        values = [[_squash(cell) for _, cell in row] for row in rows]
        if (2 <= width <= MAX_COLUMNS and all(len(row) == width for row in rows)
                and all(tag == "th" for tag, _ in rows[0]) and all(values[0])):
            self.doc.tables.append(values)

    def handle_data(self, data):
        data = data.replace("\0", "")
        if self.noscript and not self.doc.app_root and NOSCRIPT_ASK.search(data[:2000]):
            self.doc.app_root = True
        if self.anchor is not None and not self.hidden and sum(map(len, self.anchor)) < 300:
            self.anchor.append(data)
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            words = " ".join(data.split())
            if words and not self.doc.has_body and not self.heading:
                candidate = words.strip(" .…\u200b\ufeff")
                if SIGN_IN.fullmatch(candidate):
                    self.doc.login = True
                elif candidate and not LOADING.fullmatch(candidate):
                    if self.form:
                        self.form_body = True
                    else:
                        self.doc.has_body = True
            if data[:1].isspace():
                words = " " + words
            if data[-1:].isspace() and words != " ":
                words += " "
            self.out.append(words)
            if self.open and self.open[-1]["cell"] is not None:
                self.open[-1]["cell"].append(data)


def extract(html: str, base: str) -> Extracted:
    parser = _Parser()
    try:
        # Never close(): it is quadratic on hostile input. The newline flushes trailing text.
        parser.feed(html + "\n")
    except Exception:
        parser.doc.error = True
    doc = parser.doc
    doc.has_body |= parser.form_body and not doc.login
    cells = "".join(parser.out).split("\0")
    text = " | ".join(part.strip(" \n") for part in cells)
    doc.text = "\n".join(filter(None, (" ".join(line.split()) for line in text.split("\n"))))
    doc.title = _squash(parser.title)
    with contextlib.suppress(ValueError):
        base = urljoin(base, parser.base or "")
    for href, words in zip(parser.hrefs, parser.words):
        with contextlib.suppress(ValueError):
            doc.links.append(urljoin(base, href))
            doc.anchors.append(_squash(words)[:200])
    return doc


def converted(path, root=None, **kw):
    """A local page that a PDF converter wrote (pdf2htmlEX, poppler, Acrobat, Word, MHTML ...), read like
    the PDF: htmlpdf.Result, or None for an ordinary page. The entry point of docs/design-spec-images.md §1."""
    from . import htmlpdf

    return htmlpdf.read(path, root, **kw)


def _decode(body: bytes, charset: str | None) -> tuple[str, str | None]:
    """BOM, HTTP charset, <meta> charset, then the same guess as for local files."""
    bom = body.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    if not charset and not bom:
        found = re.search(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?\s*([\w.:-]{1,40})",
                          body[:2048], re.I)
        charset = found[1].decode("ascii") if found else None
        if charset and charset.lower().startswith(("utf-16", "utf-32")):
            charset = "utf-8"  # a <meta> that could be read as ASCII is not UTF-16
    if charset and not bom:
        label = charset.strip().lower()
        try:
            name = "cp949" if label in ("x-windows-949", "ms949") else codecs.lookup(label).name
            if name.startswith(TEXT_CODECS):
                return body.decode("cp949" if name == "euc_kr" else name), None
        except (LookupError, ValueError):
            pass
    try:
        return decode_text(body)
    except UnicodeError:
        return body.decode("utf-8", "replace"), "인코딩 불명: 일부 문자 깨짐"


def _document(response: Response, url: str) -> tuple[Extracted, str | None]:
    text, note = _decode(response.body, response.headers.get_content_charset())
    text = text.replace("\0", "")
    if response.ctype == "text/plain":
        return Extracted(text=text.replace("\r\n", "\n").strip()), note
    return extract(text, url), note


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def _robots_path(text: str) -> str:
    """One spelling for a path of a rule and of an address: the same percent-encoding on both."""
    return quote(unquote(text), safe="/?=&*$:;,@!'()+")


def _matches(pattern: str, path: str) -> bool:
    """`*` is any run, a last `$` the end. No regular expression: a hostile file cannot make it backtrack."""
    anchored = pattern.endswith("$")
    first, *rest = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    last = rest.pop() if anchored and rest else None
    for piece in rest:
        found = path.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    if last is not None:
        return len(path) - len(last) >= at and path.endswith(last)
    return not anchored or at == len(path)


class Robots(RobotFileParser):
    """robots.txt as RFC 9309 reads it: the longest matching rule wins and `Allow` wins a tie. The
    standard library takes the first rule that matches, so `Disallow: /` followed by `Allow: /latest/`
    closed the whole site. `crawl_delay` stays the standard library's."""

    def __init__(self):
        super().__init__()
        self.groups: dict[str, list[tuple[str, bool]]] = {}

    def parse(self, lines) -> None:
        lines = list(lines)
        super().parse(lines)
        self.groups, agents, ruled = {}, [], False
        for line in lines:
            key, colon, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not colon:
                continue
            if key == "user-agent":
                if ruled:
                    agents, ruled = [], False
                agents.append(value.split("/")[0].lower())
                self.groups.setdefault(agents[-1], [])
            elif key in ("allow", "disallow"):
                ruled = True
                if value:  # `Disallow:` with nothing closes nothing
                    for agent in agents:
                        self.groups[agent].append((_robots_path(value), key == "allow"))

    def can_fetch(self, useragent: str, url: str) -> bool:
        parts = urlsplit(url)
        path = _robots_path((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        if path == "/robots.txt":
            return True
        rules = self.groups.get(useragent.lower(), self.groups.get("*", []))
        found = [(len(pattern), allow) for pattern, allow in rules if _matches(pattern, path)]
        return max(found)[1] if found else True


def _delay(robots: RobotFileParser) -> float:
    asked = robots.crawl_delay("askdb")
    return DELAY if asked is None else max(DELAY, min(float(asked), 10))


class _Crawl:
    """Requests of one crawl: pacing, limits, the origin lock, scope and robots.txt."""

    def __init__(self, url: str, network: str, max_pages: int = 1, exclude=()):
        self.start, self.network, self.exclude = url, network, list(exclude or [])
        self.via = ""
        self.origin = _origin(url)
        self.robots = Robots()
        self.robots.parse([])
        self.scope(url)
        self.requests, self.limit, self.bytes = 0, 2 * max_pages + 5, 0
        self.delay, self.last, self.end = DELAY, float("-inf"), time.monotonic() + CRAWL_TIME

    def scope(self, url: str) -> None:
        self.start = url
        path = urlsplit(url).path
        if "." in path.rsplit("/", 1)[1]:  # a file: its folder
            self.section, self.prefix = None, path.rsplit("/", 1)[0] + "/"
        else:
            self.section = path.rstrip("/")
            self.prefix = self.section + "/"

    def in_scope(self, url: str) -> bool:
        path = urlsplit(url).path
        if _origin(url) != self.origin:
            return False
        name = unquote(path)[1:].lower()  # case-insensitive, like the file filters
        if url != self.start and any(fnmatchcase(name, p.lower()) for p in self.exclude):
            return False
        return url == self.start or path == self.section or path.startswith(self.prefix)

    def wanted(self, url: str) -> bool:
        return self.in_scope(url) and self.robots.can_fetch("askdb", url)

    def request(self, url: str, accept: tuple = PAGE_TYPES, reader=None) -> Response:
        wait = self.last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()
        return self.send(url, min(self.end, self.last + RESPONSE_TIME), accept, reader)

    def send(self, url: str, deadline: float, accept: tuple = PAGE_TYPES, reader=None) -> Response:
        """One request, paced by the caller, with the crawl's proxy choice and its Korean reasons."""
        via, hint = "", ""
        try:
            if self.network == "public":
                parts = urlsplit(url)
                proxy = proxy_for(parts.scheme, parts.hostname,
                                  parts.port or (443 if parts.scheme == "https" else 80))
                if proxy:
                    via = f" (프록시 {proxy.shown} 경유)"
                else:
                    hint = _no_proxy_hint(parts.scheme, parts.hostname,
                                          parts.port or (443 if parts.scheme == "https" else 80))
            extra = {} if accept is PAGE_TYPES and reader is None else {"accept": accept, "reader": reader}
            response = fetch(url, self.network, deadline, **extra)
        except ssl.SSLCertVerificationError as exc:
            raise Failed(f"인증서를 확인할 수 없습니다: {exc.verify_message} "
                         f"(사내 인증서라면 README 6절 참고){via}", transient=True) from None
        except ProxyError as exc:  # every other page would fail the same way
            raise Failed(str(exc), transient=True, stop=True) from None
        except TimeoutError:
            raise Failed(f"시간 초과{via or hint}", transient=True) from None
        except Unresolvable as exc:  # an outage: the previous copy stays usable
            raise Failed(str(exc), transient=True, stop=True) from None
        except RuntimeError as exc:  # refused address
            raise Failed(str(exc), transient=True, stop=True, refused=True) from None
        except (OSError, http.client.HTTPException) as exc:
            # Windows reports a read that ran past its deadline as an aborted connection, not as a timeout.
            if time.monotonic() >= deadline:
                raise Failed(f"시간 초과{via or hint}", transient=True) from None
            raise Failed(f"네트워크 오류: {type(exc).__name__}{via or hint}", transient=True) from None
        if via and response.status >= 400:  # the proxy or the site may have said this
            self.via = via
        self.bytes += len(response.body or b"")
        return response

    def pace(self) -> None:
        """The politeness delay before a page is drawn in the browser, which then counts as a request."""
        wait = self.last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()

    def redirect(self, url: str, response: Response) -> tuple[str | None, str]:
        """The normalised target if it is usable, and a name for it that is safe to show."""
        try:
            joined = urljoin(url, response.headers.get("Location") or "")
            parts = urlsplit(joined)
            shown = f"{parts.scheme}://{parts.hostname}"
        except ValueError:
            return None, "(잘못된 주소)"
        try:
            target = normalize(joined)
        except ValueError:
            return None, shown
        return target, target

    def load_robots(self) -> None:
        parts = urlsplit(self.start)
        url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        try:
            for _ in range(MAX_HOPS + 1):
                response = self.request(url)
                status = response.status
                if status not in (301, 302, 303, 307, 308):
                    break
                url = self.redirect(url, response)[0]
                if url is None or _origin(url) != self.origin:
                    status = 404  # robots.txt elsewhere is not requested
                    break
            else:
                raise Failed("리디렉션이 너무 많습니다")
            if status in (401, 403):
                raise Failed(f"robots.txt 접근이 거부되어 수집하지 않습니다 (HTTP {status})")
            if status != 200 and (status == 429 or not 400 <= status < 500):
                raise Failed(f"HTTP {status}{self.via}")
            if status == 200 and len(response.body or b"") > MAX_ROBOTS:
                raise Failed("크기 초과")
        except Failed as exc:
            raise Failed(f"robots.txt 를 읽을 수 없습니다: {exc.reason}", refused=exc.refused) from None
        if status == 200:
            self.robots = Robots()
            self.robots.parse((response.body or b"").decode("utf-8-sig", "replace").splitlines())
        self.delay = _delay(self.robots)

    def get(self, url: str, first: bool = False, accept: tuple = PAGE_TYPES, reader=None,
            within=None) -> tuple[str, Response]:
        """A page after redirects within the origin; the start page may also change scope. `within(url)`
        replaces the scope check of a redirect (a sitemap may sit outside the prefix, on the same origin)."""
        for _ in range(MAX_HOPS + 1):
            if not self.robots.can_fetch("askdb", url):
                raise Failed("robots.txt 가 수집을 금지합니다", definite=True)
            if self.requests >= self.limit:
                raise Failed("요청 수 한도 도달", transient=True, stop=True)
            self.requests += 1
            response = self.request(url, accept, reader)
            status = response.status
            if status not in (301, 302, 303, 307, 308):
                break
            target, shown = self.redirect(url, response)
            if first and (target is None or _origin(target) != self.origin):
                raise Failed(f"다른 주소로 이동합니다: {shown}", elsewhere=True)
            if target is None or not (first or (within or self.in_scope)(target)):
                raise Failed("범위 밖으로 이동", definite=True)
            url = target
        else:
            raise Failed(f"리디렉션이 {MAX_HOPS}회를 넘습니다")
        if status == 200 and response.body is not None:
            return url, response
        if status == 200:
            raise Failed(f"지원하지 않는 형식: {response.ctype[:60] or '없음'}", definite=True)
        if status in (401, 403):
            raise Failed(f"로그인이 필요하거나 접근이 거부된 페이지입니다 (HTTP {status})")
        raise Failed(f"HTTP {status}{'' if status in (404, 410) else self.via}", definite=status in (404, 410),
                     transient=status == 429 or status >= 500, stop=status == 429)


@contextlib.contextmanager
def _trust(url: str):
    """Build the TLS context once for all requests of a crawl or check."""
    token = _TLS.set(tls_context() if url.startswith("https:") else None)
    try:
        yield
    finally:
        _TLS.reset(token)


class JsOnly(RuntimeError):
    """The start page has no text without its scripts; rendered mode could read it."""


def check(url: str, network: str, source: dict | None = None) -> str:
    """robots.txt and the start page; returns the final URL or raises RuntimeError. `source`: the
    entry being added, whose `render` settings (consented) let the page be drawn in the PC's browser."""
    from . import webrender

    with _trust(url):
        job = _Crawl(url, network)
        try:
            job.load_robots()
            final, response = job.get(url, first=True)
        except Failed as exc:
            hint = " - 그 주소로 다시 추가하세요" if exc.elsewhere else ""
            raise RuntimeError(exc.reason + hint) from None
        doc = _document(response, final)[0]
        if doc.error:
            raise RuntimeError("HTML 해석 실패")
        if source and webrender.wanted(source, doc):
            job.pace()
            try:
                doc, drawn = webrender.draw(source, final, network, webrender.fragment_of(source))
            except Failed as exc:
                raise RuntimeError(exc.reason) from None
            if not doc.has_body:
                raise RuntimeError(body_hint(doc, drawn.blocked))
            return final
    if js_drawn(doc):
        raise JsOnly(JS_ONLY)
    return final


class Namer:
    """Flat, unique file stems that every file system accepts."""

    def __init__(self):
        self.used: set[str] = set()

    def __call__(self, url: str) -> str:
        parts = urlsplit(url)
        segments = (re.sub(r"[^\w.-]+", "_", unquote(s)).lstrip(".")[:60]
                    for s in parts.path.split("/"))
        stem = "__".join(filter(None, segments)).rstrip(". ") or "index"
        if parts.query:
            stem += "__q" + hashlib.sha1(parts.query.encode()).hexdigest()[:8]
        if re.fullmatch(r"(?i)(con|prn|aux|nul|(com|lpt)[1-9¹²³])(\..*)?", stem):
            stem = "_" + stem

        def key(name: str) -> str:  # macOS and Windows fold case; macOS also the Unicode form
            return unicodedata.normalize("NFC", name).casefold()

        if len(stem) > MAX_NAME or len(stem.encode()) > 200 or key(stem) in self.used:
            cut = stem[:MAX_NAME - 14]  # room for the hash and a counter
            while len(cut.encode()) > 180:
                cut = cut[:-1]
            stem = base = f"{cut}_{hashlib.sha1(url.encode()).hexdigest()[:8]}"
            n = 2
            while key(stem) in self.used:
                stem, n = f"{base}_{n}", n + 1
        self.used.add(key(stem))
        return stem


def _write_csv(path: Path, rows) -> None:
    with path.open("w", encoding="utf-8", errors="replace", newline="") as handle:
        csv.writer(handle, quoting=csv.QUOTE_ALL).writerows(rows)


def _previous(folder: Path) -> list[dict] | None:
    """Pages of the current copy, or None if there is none."""
    if not (folder / "pages.csv").is_file():
        return None
    try:
        with (folder / "pages.csv").open(encoding="utf-8", newline="") as handle:
            return [row for row in csv.DictReader(handle) if all(row.get(c) for c in ("url", "path"))]
    except (csv.Error, UnicodeError):
        return []


def _replace(source: Path, target: Path) -> None:
    """Rename a folder; on Windows a scanner or viewer may hold a file for a moment."""
    osdep.replace(source, target, wait=0.5)


def _rmtree(path: Path) -> None:
    osdep.rmtree(path, ignore_errors=True)


def _swap(new: Path, current: Path, old: Path) -> None:
    _rmtree(old)
    try:
        if current.exists():
            _replace(current, old)
        _replace(new, current)
    except OSError:  # a folder cannot be renamed while a file in it is open: copy over it
        if old.exists() and not current.exists():
            _replace(old, current)
        current.mkdir(exist_ok=True)
        for path in new.iterdir():
            with contextlib.suppress(OSError):  # so a name that differs only in case is renewed
                (current / path.name).unlink()
            shutil.copyfile(path, current / path.name)
        for path in current.iterdir():
            if not (new / path.name).exists():
                try:
                    path.unlink()
                except OSError:
                    path.write_bytes(b"")
        _rmtree(new)
    _rmtree(old)


def crawl(source: dict, target: Path, progress=None, report=None) -> None:
    """Replace `target` with the site's pages, keeping old copies of what cannot be reached."""
    report = report or (lambda path, reason: None)
    if not re.fullmatch(r"[\w-]+", target.name):  # this folder gets removed and renamed
        raise RuntimeError(f"캐시 폴더 이름이 올바르지 않습니다: {target.name}")
    try:
        url = normalize(str(source["url"]))
        from .sources import pages_of  # sources -> website at import time: not at the top

        max_pages = pages_of(source)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    new, old = target.with_name(target.name + ".new"), target.with_name(target.name + ".old")
    if not target.exists() and old.exists():
        _replace(old, target)
    previous = _previous(target)
    network = "private" if source.get("network") == "private" else "public"
    with _trust(url), direct_only(source.get("proxy") is False):
        job = _Crawl(url, network, max_pages, source.get("exclude"))
        try:
            job.load_robots()
            start, response = job.get(url, first=True)
            first = (start, response, _document(response, start))
            if first[2][0].error:
                raise Failed("HTML 해석 실패")
        except Failed as exc:
            if exc.refused or previous is None:  # a refusal is not an outage to paper over
                raise RuntimeError(exc.reason) from None
            when = max((row.get("fetched_at") or "" for row in previous), default="") or "이전"
            report(WHOLE, f"갱신 실패: 이전 사본 사용 ({when} 수집) - {exc.reason}")
            return
        job.scope(start)
        _rmtree(new)
        new.mkdir(parents=True)  # fails if a leftover could not be removed
        _collect(job, source, max_pages, first, previous, target, new, progress, report)
    _swap(new, target, old)


def _collect(job, source, max_pages, first, previous, target, new, progress, report) -> None:
    from . import webrender

    namer, stored, counts, variants = Namer(), {}, Counter(), Counter()
    drawing = webrender.settings(source)
    drawn = {"n": 0, "failed": 0, "browser": "", "blocked": set()}
    seen, settled, hashes = {first[0]}, set(), set()
    queue: deque[str] = deque()
    stop = incomplete = None
    fails = 0
    show = item_reporter(progress)

    def offer(link: str) -> None:
        try:
            link = normalize(link)
        except ValueError:
            return
        if link in seen or not job.in_scope(link):
            return
        parts = urlsplit(link)
        if max(Counter(filter(None, parts.path.split("/"))).values(), default=0) >= 3:
            return
        if PurePosixPath(unquote(parts.path)).suffix.lower() in NOT_PAGES:
            counts["files"] += 1
        elif not job.robots.can_fetch("askdb", link):
            counts["robots"] += 1
        elif parts.query and variants[parts.path] >= MAX_VARIANTS:
            return
        else:
            variants[parts.path] += bool(parts.query)
            queue.append(link)
        seen.add(link)

    def draw(final: str, doc: Extracted) -> Extracted:
        """The page drawn in the PC's browser when the source allows it and the HTML had no text."""
        if not drawing or doc.error or doc.noindex or not webrender.wanted(source, doc):
            return doc
        if drawn["failed"] >= MAX_FAILS:  # the browser is missing or keeps failing: plain pages only
            return doc
        job.pace()
        try:
            page, result = webrender.draw(source, final, job.network,
                                          webrender.fragment_of(source) if final == first[0] else "")
        except Failed as exc:
            drawn["failed"] += 1
            report(final, exc.reason)
            return doc
        finally:
            job.last = time.monotonic()  # the next request waits the delay after the drawing ended
        drawn["n"], drawn["browser"] = drawn["n"] + 1, result.browser
        drawn["blocked"].update(result.blocked)
        if result.cut:
            report(final, "그린 페이지가 커서 앞부분만 읽음")
        return page

    def handle(final: str, response: Response, parsed) -> None:
        doc, note = parsed or _document(response, final)
        if note:
            report(final, note)
        if doc.error:
            report(final, "HTML 해석 실패")
            return
        doc = draw(final, doc)
        if not doc.nofollow and max_pages > 1:
            for link in doc.links:
                offer(link)
        digest = hashlib.sha256(doc.text.encode("utf-8", "replace")).hexdigest()
        if doc.noindex:
            report(final, "noindex")
        elif js_drawn(doc):
            report(final, JS_ONLY + ("" if drawing else JS_HINT))
        elif digest in hashes:
            counts["same"] += 1
        else:
            hashes.add(digest)
            stem = namer(final)
            title = doc.title[:500]
            data = f"# {title or final}\nURL: {final}\n\n{doc.text}\n".encode("utf-8", "replace")
            if len(data) > MAX_STORED:
                data = data[:MAX_STORED].decode("utf-8", "ignore").encode()
                report(final, "본문 잘림")
            (new / f"{stem}.md").write_bytes(data)
            for k, rows in enumerate(doc.tables, 1):
                _write_csv(new / f"{stem}.t{k}.csv", rows)
            now = dt.datetime.now().isoformat(timespec="seconds")
            stored[final] = [final, f"{stem}.md", title, now, "fresh"]
            # The title, else the last part of the path: never the address, its login or its query.
            show(title if title and "://" not in title else unquote(urlsplit(final).path.rstrip("/").rsplit("/", 1)[-1]))

    def step(url: str, result) -> None:
        nonlocal stop, incomplete, fails
        try:
            final, response = result[:2] if result else job.get(url)
        except Failed as exc:
            report(url, exc.reason)
            if exc.definite:
                settled.add(url)
            if not exc.transient:
                fails = 0
                return
            fails, incomplete = fails + 1, incomplete or exc.reason
            if exc.stop or fails >= MAX_FAILS:
                stop = exc.reason
            return
        fails = 0
        settled.update((url, final))
        seen.add(final)
        if final not in stored:
            handle(final, response, result[2] if result else None)

    def advanced() -> None:
        if progress:
            line = {"render": f"렌더링 {drawn['n']}/{max_pages} · {drawn['browser']}"} if drawn["n"] else {}
            progress({"stage": "crawl", "source": source["name"], "done": len(stored), "total": max_pages, **line})

    step(first[0], first)
    advanced()
    while queue and len(stored) < max_pages and not stop:
        if time.monotonic() >= job.end:
            stop = "시간 한도 도달"
        elif job.bytes >= MAX_TOTAL:
            stop = "받은 용량 한도 도달"
        else:
            step(queue.popleft(), None)
            advanced()
    incomplete = stop or incomplete
    if drawn["n"]:
        report(WHOLE, f"브라우저로 그려 읽은 페이지 {drawn['n']}쪽 ({drawn['browser']})")
    if drawn["blocked"]:
        report(WHOLE, "브라우저가 막은 다른 호스트: " + ", ".join(sorted(drawn["blocked"])[:10])
               + " (필요하면 자료 설정의 허용 호스트에 추가)")
    if queue and len(stored) >= max_pages:
        report(WHOLE, f"페이지 한도(max_pages={max_pages}) 도달: 남은 링크 {len(queue)}개")
    for key, what in (("robots", "robots.txt 에서 금지한 링크"), ("same", "내용이 같은 페이지"),
                      ("files", "페이지가 아닌 파일 링크")):
        if counts[key]:
            report(WHOLE, f"{what} {counts[key]}개 제외")
    if incomplete:
        kept = 0
        for row in previous or []:
            url = row["url"]
            old = target / Path(row["path"]).name
            with contextlib.suppress(ValueError):
                if (len(stored) < max_pages and url not in settled and url not in stored
                        and job.wanted(url) and old.suffix == ".md" and old.is_file()):
                    stem = namer(url)
                    shutil.copyfile(old, new / f"{stem}.md")
                    for k in range(1, MAX_TABLES + 1):
                        table = old.with_name(f"{old.stem}.t{k}.csv")
                        if table.is_file():
                            shutil.copyfile(table, new / f"{stem}.t{k}.csv")
                    stored[url] = [url, f"{stem}.md", row.get("title") or "",
                                   row.get("fetched_at") or "", "stale"]
                    kept += 1
        report(WHOLE, f"갱신 불완전: 이전 사본 {kept}쪽 유지 ({incomplete})")
    _write_csv(new / "pages.csv", [COLUMNS, *stored.values()])
