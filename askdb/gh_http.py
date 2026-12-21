"""The gate of the GitHub feature: the ONLY code of it that opens a connection.

Read-only by construction. `send` refuses every method but GET (and a GET with a body), except one
POST: to exactly the GraphQL address, with a body made by `graphql` from the frozen `QUERIES`.
`graphql` refuses any text that holds the words for writing or subscribing, and user text travels
only in `variables`. The token goes in the Authorization header to the API origin and nowhere else
(a redirect to another origin is never followed). Texts that leave this module pass `vault.scrub`.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import threading
import time
import zlib
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import SplitResult, quote, urlencode, urljoin, urlsplit

from . import vault, website

TIMEOUT = 30          # seconds per read
DEADLINE = 90         # seconds for one request
MAX_BODY = 8 * 1024 * 1024
MAX_ERROR_BODY = 64 * 1024
BACKOFF = (2, 8, 30)  # network errors and 5xx
MAX_WAIT = 60         # a Retry-After up to this is waited for in place
HOPS = 3
LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Plain http to a loopback host is for the tests' fake GitHub only (its fixture turns this on); in the app
# every address is https and is judged by `website.addresses` like any other site.
ALLOW_HTTP_LOOPBACK = False
KINDS = ("auth", "sso", "forbidden", "not_found", "gone", "rate_limited", "network", "too_large",
         "redirect", "refused", "bad_answer")
MESSAGES = {
    "auth": "토큰이 올바르지 않습니다.",
    "sso": "SSO 승인이 필요합니다.",
    "forbidden": "접근이 거부되었습니다 (권한 또는 IP 허용 목록).",
    "not_found": "저장소가 없거나 권한이 없습니다.",
    "gone": "삭제된 항목입니다.",
    "rate_limited": "GitHub 요청 한도에 도달했습니다.",
    "network": "GitHub에 연결하지 못했습니다 (프록시·인증서는 설정 › 네트워크).",
    "too_large": "응답이 너무 커서 받지 않았습니다.",
    "redirect": "다른 주소로 넘어가 중단했습니다.",
    "refused": "읽기 전용이 아닌 요청은 보내지 않습니다.",
    "bad_answer": "GitHub 서버가 아닌 것 같습니다.",
}


def nap(seconds: float) -> None:
    """Every wait goes through here (tests replace it)."""
    time.sleep(seconds)


class GhError(Exception):
    """`kind` is one of KINDS; `message` is Korean, scrubbed and never holds a URL query."""

    def __init__(self, kind: str, message: str | None = None, until: float | None = None,
                 status: int | None = None, headers: dict | None = None):
        self.kind = kind
        self.message = vault.scrub(message or MESSAGES.get(kind, kind))
        self.until, self.status, self.headers = until, status, headers or {}
        super().__init__(self.message)


class Stopped(Exception):
    """The stop flag was raised during a wait or between requests."""


@dataclass(frozen=True)
class Api:
    host: str      # "github.com", "ghe.example.com" or "127.0.0.1:8123": the vault ref is made of it
    origin: str    # where the token may go
    rest: str
    graphql: str


@dataclass
class Response:
    status: int
    headers: dict   # lower-case names
    data: object    # parsed JSON; None for 304, 204 and a redirect


def api_for(host: str, scheme: str = "https") -> Api:
    """github.com has its own API host; any other host is a GitHub Enterprise server. `http` is kept only
    for a loopback host (the tests' fake server); `send` checks it again."""
    host = host.lower()
    if host in ("github.com", "www.github.com"):
        return Api("github.com", "https://api.github.com", "https://api.github.com", "https://api.github.com/graphql")
    if scheme != "http" or _name(host) not in LOOPBACK:
        scheme = "https"
    origin = f"{scheme}://{host}"
    return Api(host, origin, f"{origin}/api/v3", f"{origin}/api/graphql")


def _name(host: str) -> str:
    """The host name without a port."""
    if host.startswith("["):
        return host[1:].split("]")[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def ref_of(api: Api) -> str:
    return f"github:{api.host}"


def token_of(api: Api) -> str | None:
    """The token kept for this API origin, or None (none, or it was given for another origin)."""
    try:
        value = vault.get(ref_of(api), api.origin)
    except vault.VaultError:
        return None
    return value


# --- GraphQL: fixed documents only ------------------------------------------------------------------------

_FIELD = "field { ... on ProjectV2FieldCommon { name } }"

_TEXTS = {
    "REPO_PROJECTS": """query RepoProjects($owner: String!, $name: String!) {
  rateLimit { cost remaining resetAt }
  repository(owner: $owner, name: $name) {
    projectsV2(first: 20) {
      nodes {
        id number title shortDescription updatedAt closed url
        fields(first: 50) {
          nodes {
            __typename
            ... on ProjectV2Field { id name dataType }
            ... on ProjectV2SingleSelectField { id name dataType options { id name } }
            ... on ProjectV2IterationField {
              id name dataType
              configuration {
                iterations { id title startDate duration }
                completedIterations { id title startDate duration }
              }
            }
          }
        }
        views(first: 20) { nodes { name layout } }
      }
    }
  }
}""",
    "PROJECT_ITEMS": """query ProjectItems($id: ID!, $after: String) {
  rateLimit { cost remaining resetAt }
  node(id: $id) {
    ... on ProjectV2 {
      items(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id type isArchived
          content {
            __typename
            ... on Issue { number title state url repository { nameWithOwner } }
            ... on PullRequest { number title state url repository { nameWithOwner } }
            ... on DraftIssue { title body }
          }
          fieldValues(first: 30) {
            nodes {
              __typename
              ... on ProjectV2ItemFieldSingleSelectValue { name FIELD }
              ... on ProjectV2ItemFieldTextValue { text FIELD }
              ... on ProjectV2ItemFieldNumberValue { number FIELD }
              ... on ProjectV2ItemFieldDateValue { date FIELD }
              ... on ProjectV2ItemFieldIterationValue { title startDate duration FIELD }
              ... on ProjectV2ItemFieldUserValue { users(first: 10) { nodes { login } } FIELD }
              ... on ProjectV2ItemFieldLabelValue { labels(first: 20) { nodes { name } } FIELD }
              ... on ProjectV2ItemFieldMilestoneValue { milestone { title } FIELD }
              ... on ProjectV2ItemFieldRepositoryValue { repository { nameWithOwner } FIELD }
            }
          }
        }
      }
    }
  }
}""".replace("FIELD", _FIELD),
}
QUERIES = MappingProxyType(_TEXTS)
_WRITING = re.compile("mutation|subscription", re.I)


class _Body:
    """The body of a GraphQL POST. Only `graphql` makes one; `send` accepts nothing else."""
    __slots__ = ("raw", "name")

    def __init__(self, raw: bytes, name: str, _key=None):
        if _key is not _ISSUER:
            raise GhError("refused")
        self.raw, self.name = raw, name


_ISSUER = object()


def _sound(text: str) -> bool:
    return isinstance(text, str) and not _WRITING.search(text)


def graphql(api: Api, name: str, variables: dict, *, token: str | None, stop=None) -> dict:
    """Run one of the fixed queries; returns its `data`. A document is never made from caller text."""
    text = _TEXTS.get(name) if isinstance(name, str) else None
    if text is None or not _sound(name) or not _sound(text):
        raise GhError("refused")
    if not isinstance(variables, dict):
        raise GhError("refused")
    raw = json.dumps({"query": text, "variables": variables}, ensure_ascii=True).encode("ascii")
    body = _Body(raw, name, _ISSUER)
    reply = send("POST", api.graphql, api=api, token=token, body=body, stop=stop)
    payload = reply.data
    if not isinstance(payload, dict):
        raise GhError("bad_answer")
    errors = payload.get("errors")
    data = payload.get("data")
    if errors:
        kinds = {str(e.get("type", "")) for e in errors if isinstance(e, dict)}
        first = next((e for e in errors if isinstance(e, dict)), {})
        text = str(first.get("message", ""))[:200]
        if "RATE_LIMITED" in kinds:
            raise GhError("rate_limited", until=time.time() + 900)
        if kinds & {"FORBIDDEN", "INSUFFICIENT_SCOPES"}:
            raise GhError("forbidden", text or None)
        if kinds & {"NOT_FOUND"} and not data:
            raise GhError("not_found", text or None)
        if not isinstance(data, dict) or not any(v is not None for v in data.values()):
            raise GhError("bad_answer", text or None)
    if not isinstance(data, dict):
        raise GhError("bad_answer")
    return data


# --- the connection -----------------------------------------------------------------------------------------

_context: ssl.SSLContext | None = None
_context_lock = threading.Lock()


def _tls() -> ssl.SSLContext:
    """Built once per process (it may read the system keychains)."""
    global _context
    with _context_lock:
        if _context is None:
            _context = website.tls_context()
        return _context


def _stopped(stop) -> bool:
    if stop is None:
        return False
    return bool(stop() if callable(stop) else stop.is_set())


def wait(seconds: float, stop=None) -> None:
    """Wait; the stop flag is looked at every half second."""
    left = float(seconds)
    while left > 0:
        if _stopped(stop):
            raise Stopped()
        step = min(0.5, left)
        nap(step)
        left -= step
    if _stopped(stop):
        raise Stopped()


def _gate(method, url, api, body) -> SplitResult:
    """Refuse everything that is not a plain read of this API (design D1, D5)."""
    if not isinstance(url, str):
        raise GhError("refused")
    if method == "GET":
        if body is not None or not (url.startswith(api.rest + "/") or url == api.rest):
            raise GhError("refused")
    elif method == "POST":
        sound = isinstance(body, _Body) and url == api.graphql
        if sound:
            try:
                query = json.loads(body.raw)["query"]
            except (ValueError, KeyError, TypeError):
                query = None
            sound = _TEXTS.get(body.name) == query and _sound(query)
        if not sound:
            raise GhError("refused")
    else:
        raise GhError("refused")
    parts = urlsplit(url)
    if parts.username or parts.password or not parts.hostname:
        raise GhError("refused")
    if parts.scheme != "https" and not (ALLOW_HTTP_LOOPBACK and parts.scheme == "http" and parts.hostname in LOOPBACK):
        raise GhError("refused", "https 주소만 쓸 수 있습니다. http 로는 GitHub에 연결하지 않습니다.")
    return parts


def _open(parts) -> http.client.HTTPConnection:
    host = parts.hostname
    https = parts.scheme == "https"
    port = parts.port or (443 if https else 80)
    try:
        context = _tls() if https else None
        proxy = website.proxy_for("https", host, port) if https else None
        if proxy:
            website.addresses(host, port, "private", proxied=True)
            connection = website.Tunneled(host, port, proxy, context)
            connection.connect()
        elif not https and ALLOW_HTTP_LOOPBACK and host in LOOPBACK:  # the fake GitHub of the tests
            connection = website.Pinned(host, port, "::1" if host == "::1" else "127.0.0.1", None)
            connection.connect()
        else:  # internal servers (GitHub Enterprise) are fine; loopback, link-local and metadata addresses are not
            error: OSError | None = None
            for ip in website.addresses(host, port, "private"):
                connection = website.Pinned(host, port, ip, context)
                try:
                    connection.connect()
                    break
                except OSError as exc:
                    error = exc
            else:
                raise error or OSError("no address")
    except RuntimeError as exc:  # an address that is never contacted
        raise GhError("refused", f"{MESSAGES['network']} ({exc})") from None
    except (OSError, ssl.SSLError) as exc:  # ProxyError is an OSError and names no credentials
        raise GhError("network", f"{MESSAGES['network']} ({type(exc).__name__})") from None
    if connection.sock is not None:
        connection.sock.settimeout(TIMEOUT)
    return connection


def _read(raw, deadline: float, limit: int, encoding: str) -> bytes:
    """The body, at most `limit` bytes (after unpacking); a hanging server ends at the deadline."""
    out = bytearray()
    unpack = zlib.decompressobj(47) if "gzip" in encoding else None
    while True:
        if time.monotonic() > deadline:
            raise GhError("network", f"{MESSAGES['network']} (시간 초과)")
        chunk = raw.read(65536)
        if not chunk:
            break
        if unpack:
            chunk = unpack.decompress(chunk, limit + 1 - len(out))
            while unpack.unconsumed_tail and len(out) + len(chunk) <= limit:
                chunk += unpack.decompress(unpack.unconsumed_tail, limit + 1 - len(out) - len(chunk))
        out += chunk
        if len(out) > limit:
            raise GhError("too_large")
    return bytes(out)


def _once(method: str, url: str, parts, headers: dict, body) -> tuple[int, dict, bytes]:
    connection = _open(parts)
    deadline = time.monotonic() + DEADLINE

    def abort() -> None:
        try:
            socket.socket.shutdown(connection.sock, socket.SHUT_RDWR)
        except (OSError, TypeError, AttributeError):
            pass
    watchdog = threading.Timer(DEADLINE, abort)
    watchdog.daemon = True
    watchdog.start()
    try:
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        connection.request(method, target, body=body.raw if body else None, headers=headers)
        with connection.getresponse() as raw:
            status = raw.status
            names = {key.lower(): value for key, value in raw.getheaders()}
            if status in (204, 304) or 300 <= status < 400:
                return status, names, b""
            limit = MAX_BODY if status < 300 else MAX_ERROR_BODY
            try:
                data = _read(raw, deadline, limit, names.get("content-encoding", ""))
            except GhError as exc:
                if status >= 300 and exc.kind == "too_large":
                    data = b""
                else:
                    raise
            return status, names, data
    except (OSError, http.client.HTTPException, zlib.error, ValueError) as exc:
        raise GhError("network", f"{MESSAGES['network']} ({type(exc).__name__})") from None
    finally:
        watchdog.cancel()
        connection.close()


def _headers(token, etag, body) -> dict:
    out = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
           "User-Agent": "askdb", "Accept-Encoding": "gzip", "Connection": "close"}
    if token:
        out["Authorization"] = f"Bearer {token}"
    if etag:
        out["If-None-Match"] = etag
    if body:
        out["Content-Type"] = "application/json"
    return out


def _retry_after(names: dict) -> float | None:
    value = names.get("retry-after", "")
    return float(value) if re.fullmatch(r"\d{1,7}(?:\.\d+)?", value or "") else None


def _limited(status: int, names: dict, data: bytes) -> float | None:
    """When a 403/429 is a rate limit, the epoch time it ends (else None)."""
    now = time.time()
    after = _retry_after(names)
    if after is not None:
        return now + after
    if names.get("x-ratelimit-remaining") == "0":
        reset = names.get("x-ratelimit-reset", "")
        return float(reset) if reset.isdigit() else now + 60
    if status in (403, 429) and re.search(rb"rate limit|abuse", data[:4000], re.I):
        return now + 60
    return None


def send(method: str, url: str, *, api: Api, token: str | None = None, etag: str | None = None,
         body=None, follow: bool = True, stop=None) -> Response:
    """The one request function. Checks, in order: method and body, address, scheme; then asks."""
    parts = _gate(method, url, api, body)
    if token:
        vault.remember(token)
    origin = (parts.scheme, parts.hostname, parts.port)
    hops, tries, waited = 0, 0, 0
    while True:
        if _stopped(stop):
            raise Stopped()
        try:
            status, names, data = _once(method, url, parts, _headers(token, etag, body), body)
        except GhError as exc:
            if exc.kind != "network" or tries >= len(BACKOFF):
                raise
            wait(BACKOFF[tries], stop)
            tries += 1
            continue
        if status >= 500:
            if tries >= len(BACKOFF):
                raise GhError("network", f"{MESSAGES['network']} (서버 오류 {status})", status=status)
            wait(BACKOFF[tries], stop)
            tries += 1
            continue
        if status in (301, 302, 303, 307, 308):
            if not follow:
                return Response(status, names, None)
            target = urljoin(url, names.get("location", ""))
            new = urlsplit(target)
            if (new.scheme, new.hostname, new.port) != origin:
                raise GhError("redirect", status=status)
            hops += 1
            if hops > HOPS:
                raise GhError("redirect", "주소가 너무 많이 넘어갑니다.", status=status)
            if method != "GET":  # a read is never repeated as anything else
                raise GhError("redirect", status=status)
            url, parts = target, _gate("GET", target, api, None)
            continue
        if status in (403, 429):
            until = _limited(status, names, data)
            if until is not None:
                after = _retry_after(names)
                if after is not None and after <= MAX_WAIT and waited < 2:
                    waited += 1
                    wait(after, stop)
                    continue
                raise GhError("rate_limited", until=until, status=status, headers=names)
            if status == 403 and "x-github-sso" in names:
                raise GhError("sso", status=status, headers=names)
        if status == 401:
            raise GhError("auth", status=status, headers=names)
        if status == 403:
            raise GhError("forbidden", status=status, headers=names)
        if status == 404:
            raise GhError("not_found", status=status, headers=names)
        if status == 410:
            raise GhError("gone", status=status, headers=names)
        if status >= 400:
            raise GhError("bad_answer", f"{MESSAGES['bad_answer']} ({status})", status=status, headers=names)
        if status in (204, 304) or not data:
            return Response(status, names, None)
        try:
            parsed = json.loads(data)
        except (ValueError, RecursionError):
            raise GhError("bad_answer", status=status, headers=names) from None
        return Response(status, names, parsed)


def get(api: Api, path: str, params: dict | None = None, *, token: str | None = None, etag: str | None = None,
        follow: bool = True, stop=None) -> Response:
    """GET api.rest + path (path starts with "/"; each segment of it is quoted by the caller)."""
    if not isinstance(path, str) or not path.startswith("/") or "?" in path or "#" in path:
        raise GhError("refused")
    query = urlencode(sorted((params or {}).items()))
    return send("GET", api.rest + path + (f"?{query}" if query else ""), api=api, token=token, etag=etag,
                follow=follow, stop=stop)


def seg(value) -> str:
    """One path segment (an owner, a repository)."""
    return quote(str(value), safe="")
