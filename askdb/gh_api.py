"""Paging, rate limits and the ETag cache over `gh_http`. Reads only."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator
from urllib.parse import urlencode, urlsplit

from . import gh_http
from .gh_http import GhError

# A scope that is not here is a write scope (design D3).
READ_SCOPES = frozenset({"read:org", "read:user", "user:email", "read:project", "read:discussion", "read:packages",
                         "read:public_key", "read:gpg_key", "read:ssh_signing_key", "read:repo_hook",
                         "read:enterprise", "read:audit_log"})
RESERVE_TOKEN, RESERVE_ANON = 50, 3
PACE = 0.25          # seconds between two requests: never more than 240 a minute (secondary limits)
MAX_ETAGS = 60
_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_LAST = re.compile(r'<([^>]+)>\s*;\s*rel="last"')


class Limited(Exception):
    """No further request is made now. `until`: epoch seconds when it ends (None: the run's own budget)."""

    def __init__(self, until: float | None = None, reason: str = "rate"):
        self.until, self.reason = until, reason
        super().__init__("한도에 도달했습니다")


@dataclass
class Budget:
    requests: int = 4000
    seconds: float = 6 * 3600
    issues: int = 5000
    comments: int = 20000
    spent: int = 0
    issues_done: int = 0
    comments_done: int = 0
    began: float = field(default_factory=time.monotonic)

    def check(self) -> None:
        if self.spent >= self.requests or time.monotonic() - self.began > self.seconds:
            raise Limited(None, "budget")

    def room(self, kind: str) -> bool:
        return getattr(self, kind) > getattr(self, kind + "_done")


def scope_state(scopes) -> str:
    """"ok" | "write_scopes" | "unknown_scopes": X-OAuth-Scopes is absent for a fine-grained token."""
    if scopes is None:
        return "unknown_scopes"
    return "ok" if all(s in READ_SCOPES for s in scopes) else "write_scopes"


def write_scopes(scopes) -> list[str]:
    return [s for s in scopes or [] if s not in READ_SCOPES]


def _epoch(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class Client:
    def __init__(self, api, token, state: dict, budget: Budget, stop=None):
        self.api, self.token, self.state, self.budget, self.stop = api, token, state, budget, stop
        self.scopes: list[str] | None = None
        self.scopes_seen = False
        self.unchanged = False
        self.rate: dict = state.setdefault("rate", {})
        self._began = False

    # --- bookkeeping -----------------------------------------------------------------------------------

    def _before(self, resource: str) -> None:
        if gh_http._stopped(self.stop):
            raise gh_http.Stopped()
        self.budget.check()
        info = self.rate.get(resource) or {}
        reserve = RESERVE_TOKEN if self.token else RESERVE_ANON
        left, reset = info.get("remaining"), info.get("reset")
        if isinstance(left, int) and isinstance(reset, (int, float)) and left <= reserve and reset > time.time():
            raise Limited(float(reset))
        if self._began:
            gh_http.nap(PACE)
        self._began = True
        self.budget.spent += 1

    def _after(self, names: dict, resource: str = "core") -> None:
        if "x-oauth-scopes" in names:
            self.scopes_seen = True
            self.scopes = [s.strip() for s in names["x-oauth-scopes"].split(",") if s.strip()]
        left, reset = names.get("x-ratelimit-remaining", ""), names.get("x-ratelimit-reset", "")
        if left.isdigit() and reset.isdigit():
            self.rate[resource] = {"remaining": int(left), "reset": int(reset)}

    def _run(self, call, resource: str = "core"):
        self._before(resource)
        try:
            reply = call()
        except GhError as exc:
            if exc.headers:
                self._after(exc.headers, resource)
            if exc.kind == "rate_limited":
                raise Limited(exc.until) from None
            raise
        self._after(reply.headers, resource)
        return reply

    # --- requests --------------------------------------------------------------------------------------

    def one(self, path: str, params: dict | None = None, cached: bool = False):
        """The parsed answer; None when `cached` and the server says 304 (nothing changed)."""
        key = path + ("?" + urlencode(sorted((params or {}).items())) if params else "")
        etags = self.state.setdefault("etags", {})
        etag = etags.get(key) if cached else None
        reply = self._run(lambda: gh_http.get(self.api, path, params, token=self.token, etag=etag, stop=self.stop))
        self.unchanged = reply.status == 304
        if cached and reply.headers.get("etag"):
            if key not in etags and len(etags) >= MAX_ETAGS:
                etags.pop(next(iter(etags)))
            etags[key] = reply.headers["etag"]
        return None if self.unchanged else reply.data

    def probe(self, path: str) -> int:
        """The status of a GET that is not followed (a moved issue is 301); 404/410 as numbers."""
        try:
            reply = self._run(lambda: gh_http.get(self.api, path, token=self.token, follow=False, stop=self.stop))
        except GhError as exc:
            if exc.kind in ("not_found", "gone"):
                return exc.status or (404 if exc.kind == "not_found" else 410)
            raise
        return reply.status

    def pages(self, path: str, params: dict | None = None, cached: bool = False) -> Iterator[tuple[list, int | None]]:
        """Each page of a list (100 a page) and a guess of the total from rel="last". With `cached` the first
        page may answer 304: nothing is yielded and `unchanged` is True."""
        params = {**(params or {}), "per_page": 100}
        self.unchanged = False
        first = self.api.rest + path + "?" + urlencode(sorted(params.items()))
        url, total, number = first, None, 0
        etags = self.state.setdefault("etags", {})
        while url:
            etag = etags.get(first) if cached and number == 0 else None
            reply = self._run(lambda: gh_http.send("GET", url, api=self.api, token=self.token, etag=etag, stop=self.stop))
            if reply.status == 304:
                self.unchanged = True
                return
            if number == 0 and cached and reply.headers.get("etag"):
                if first not in etags and len(etags) >= MAX_ETAGS:
                    etags.pop(next(iter(etags)))
                etags[first] = reply.headers["etag"]
            if not isinstance(reply.data, list):
                raise GhError("bad_answer")
            link = reply.headers.get("link", "")
            if number == 0:
                last = _LAST.search(link)
                found = re.search(r"[?&]page=(\d+)", last[1]) if last else None
                total = int(found[1]) * 100 if found else len(reply.data)
            number += 1
            nxt = _NEXT.search(link)
            url = self._same_origin(nxt[1]) if nxt else None
            yield reply.data, total

    def _same_origin(self, url: str) -> str:
        new, old = urlsplit(url), urlsplit(self.api.rest)
        if (new.scheme, new.hostname, new.port) != (old.scheme, old.hostname, old.port) \
                or not (url.startswith(self.api.rest + "/")):
            raise GhError("redirect")
        return url

    def query(self, name: str, variables: dict) -> dict:
        """One fixed GraphQL query; its rateLimit block is booked."""
        def call():
            data = gh_http.graphql(self.api, name, variables, token=self.token, stop=self.stop)
            return gh_http.Response(200, {}, data)
        data = self._run(call, "graphql").data
        info = data.get("rateLimit") if isinstance(data, dict) else None
        if isinstance(info, dict) and isinstance(info.get("remaining"), int):
            reset = _epoch(info.get("resetAt"))
            if reset:
                self.rate["graphql"] = {"remaining": info["remaining"], "reset": int(reset)}
        return data
