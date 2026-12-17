"""Picture reading over the direct connection without OpenCode: one HTTP call per picture, connections kept.

The OpenCode CLI costs seconds of start-up for every picture. For picture reading only, this client posts to
the direct connection's OpenAI-compatible `/chat/completions` itself and keeps up to `pool` idle connections
for the next pictures. The security checks are those of `direct.request`: the resolved-address check, the
optional CA file, no redirects, the key only in its header and never in a message.
"""
from __future__ import annotations

import asyncio
import base64
import email.utils
import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, direct
from .backends import BackendError

MAX_RESPONSE = 4_000_000
RETRY_DEFAULT, RETRY_MAX = 5.0, 120.0
_UNSET = object()
# A reused idle connection the server already closed fails like this before any answer comes.
_STALE = (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError,
          ConnectionAbortedError)


class RateLimited(BackendError):
    """HTTP 429 (or 503 with Retry-After): try again after `retry_after` seconds."""

    def __init__(self, message: str, retry_after: float = RETRY_DEFAULT):
        super().__init__(message)
        self.retry_after = retry_after


def payload(model: str, prompt: str, pictures: list, max_tokens: int, temperature: float) -> dict:
    parts = [{"type": "text", "text": prompt}]
    for picture in pictures:
        url = f"data:{picture.type};base64,{base64.b64encode(picture.data).decode('ascii')}"
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return {"model": model, "messages": [{"role": "user", "content": parts}],
            "temperature": temperature, "max_tokens": max_tokens, "stream": False}


_CLOSED_THINK = re.compile(r"<(think|thinking)>.*?</\1>", re.S | re.I)
_OPEN_THINK = re.compile(r"\s*<(think|thinking)>", re.I)
_LONE_END = re.compile(r"^.*</(?:think|thinking)>", re.S | re.I)


def strip_thinking(text: str) -> str:
    """The answer without the model's <think>/<thinking> blocks, trimmed."""
    text = _CLOSED_THINK.sub("", text or "")
    opened = _OPEN_THINK.match(text)
    if opened:  # never closed: the answer starts at the first '{', if any
        brace = text.find("{", opened.end())
        text = text[brace:] if brace >= 0 else ""
    elif re.search(r"</(?:think|thinking)>", text, re.I):  # the opening tag was dropped by the server
        text = _LONE_END.sub("", text)
    return text.strip()


def retry_after_of(value: str | None) -> float:
    """Seconds from a Retry-After header (seconds or an HTTP date); 5 without one; at most 120."""
    seconds = None
    if value:
        value = value.strip()
        try:
            seconds = float(value)
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(value)
                seconds = when.timestamp() - time.time()
            except (TypeError, ValueError, IndexError, OverflowError):
                seconds = None
    if seconds is None or seconds != seconds:  # NaN
        seconds = RETRY_DEFAULT
    return min(max(seconds, 0.0), RETRY_MAX)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = (part.get("text") if isinstance(part, dict) else part for part in content)
        return "".join(text for text in texts if isinstance(text, str))
    return ""


class Client:
    """A blocking, thread-safe client of one model on the direct connection."""

    def __init__(self, section: dict, model: str, key=_UNSET, timeout: float | None = None, pool: int = 4):
        try:
            base_url = direct.check_base_url(section.get("base_url"), bool(section.get("allow_http")))
        except ValueError as exc:
            raise BackendError(str(exc)) from None
        if not base_url:
            raise BackendError(direct.NO_ADDRESS)
        self.section = {**section, "base_url": base_url}
        if key is _UNSET:
            try:
                key = direct.stored_key(self.section)
            except direct.DirectError as exc:
                raise BackendError(str(exc)) from None
        if key is not None and (any(ch in key for ch in "\r\n\0") or not key.isascii()):
            raise BackendError("API 키에 HTTP 헤더로 보낼 수 없는 문자가 있습니다.")
        self._key = key or None
        self.model, self.timeout, self.pool = model, float(timeout) if timeout else None, max(int(pool), 1)  # None: no limit
        parts = urllib.parse.urlsplit(base_url)
        self.scheme, self.hostname = parts.scheme, parts.hostname or ""
        self.port = parts.port or (443 if self.scheme == "https" else 80)
        self.host = direct.host_of(base_url)
        self.url = base_url + "/chat/completions"
        self.path = parts.path + "/chat/completions"
        self._proxies = direct.proxies_for(self.url)
        self.proxied = bool(self._proxies.get(self.scheme)) and not urllib.request.proxy_bypass(parts.netloc)
        self._context = None
        if self.scheme == "https":
            self._context = ssl.create_default_context()
            if section.get("ca_file"):
                try:
                    self._context.load_verify_locations(cafile=section["ca_file"])
                except (OSError, ssl.SSLError):
                    raise BackendError("CA 파일을 읽을 수 없습니다. .pem 파일 경로와 내용을 확인하세요.") from None
        self.headers = {"User-Agent": f"askdb/{__version__}", "Accept": "application/json",
                        "Content-Type": "application/json"}
        if self._key:
            header = section.get("header")
            self.headers[header or "Authorization"] = self._key if header else f"Bearer {self._key}"
        self._idle: list = []
        self._lock = threading.Lock()
        self._closed = False
        self.stats = {"requests": 0, "connections_opened": 0, "bytes_sent": 0, "seconds": 0.0}
        if self.proxied:
            self.stats["proxied"] = True

    def __repr__(self) -> str:  # never the key
        return f"<imgdirect.Client {self.host} {self.model}>"

    # --- connections ----------------------------------------------------------------------------

    def _fresh(self):
        if not direct.is_loopback(self.hostname):
            try:
                direct.check_resolved(self.hostname, self.port)
            except direct.DirectError as exc:
                raise BackendError(str(exc)) from None
        if self.scheme == "https":
            conn = http.client.HTTPSConnection(self.hostname, self.port, timeout=self.timeout, context=self._context)
        else:
            conn = http.client.HTTPConnection(self.hostname, self.port, timeout=self.timeout)
        with self._lock:
            self.stats["connections_opened"] += 1
        return conn

    def _take(self):
        with self._lock:
            if self._idle:
                return self._idle.pop(), True
        return self._fresh(), False

    def _give(self, conn) -> None:
        with self._lock:
            if not self._closed and len(self._idle) < self.pool:
                self._idle.append(conn)
                return
        conn.close()

    def close(self) -> None:
        with self._lock:
            self._closed, idle, self._idle = True, self._idle, []
        for conn in idle:
            conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- one exchange ---------------------------------------------------------------------------

    def _exchange(self, conn, body: bytes):
        """(status, headers, body, reusable) of one POST on `conn`."""
        conn.request("POST", self.path, body, self.headers)
        response = conn.getresponse()
        data = response.read(MAX_RESPONSE)
        reusable = response.isclosed() and not response.will_close
        return response.status, response.headers, data, reusable

    def _pooled(self, body: bytes):
        conn, reused = self._take()
        try:
            try:
                status, headers, data, reusable = self._exchange(conn, body)
            except _STALE:
                if not reused:
                    raise
                conn.close()  # the server closed the idle connection: once more on a fresh one
                conn = self._fresh()
                status, headers, data, reusable = self._exchange(conn, body)
        except BaseException:
            conn.close()
            raise
        if reusable:
            self._give(conn)
        else:
            conn.close()
        return status, headers, data

    def _via_proxy(self, body: bytes):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(self._proxies),
                                             urllib.request.HTTPSHandler(context=self._context), direct.NoRedirect)
        request = urllib.request.Request(self.url, body, self.headers, method="POST")
        try:
            with opener.open(request, timeout=self.timeout) as response:
                return response.status, response.headers, response.read(MAX_RESPONSE)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.headers, exc.read(MAX_RESPONSE)
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise exc.reason from None
            raise (exc.reason if isinstance(exc.reason, BaseException) else OSError(str(exc.reason))) from None

    def _clean(self, text: str) -> str:
        return text.replace(self._key, "***") if self._key else text

    def _seconds(self) -> str:
        return f"{self.timeout:g}" if self.timeout else "제한 없이"

    def complete(self, prompt: str, pictures: list, *, max_tokens: int = 1200, temperature: float = 0.0) -> str:
        if self._closed:
            raise BackendError("그림 읽기 연결이 이미 닫혔습니다.")
        body = json.dumps(payload(self.model, prompt, pictures, max_tokens, temperature)).encode()
        started = time.perf_counter()  # not monotonic(): its 15.6 ms step on Windows reads a quick local request as 0 s
        try:
            status, headers, data = (self._via_proxy if self.proxied else self._pooled)(body)
        except BackendError:
            raise
        except (TimeoutError, socket.timeout):
            from . import waits

            raise BackendError(f"모델이 {self._seconds()}초 안에 답하지 않았습니다. " + waits.message("picture", self.timeout)) from None
        except UnicodeEncodeError:
            raise BackendError("API 키에 HTTP 헤더로 보낼 수 없는 문자가 있습니다.") from None
        except OSError as exc:
            raise BackendError(direct.explain_transport(exc, self.host)) from None
        except http.client.HTTPException as exc:
            raise BackendError(f"{self.host} 가 올바른 HTTP 응답을 하지 않았습니다 ({type(exc).__name__}).") from None
        finally:
            with self._lock:
                self.stats["requests"] += 1
                self.stats["bytes_sent"] += len(body)
                self.stats["seconds"] += time.perf_counter() - started
        return self._answer(status, headers, data)

    def _answer(self, status: int, headers, data: bytes) -> str:
        reply = direct.Reply(status, data, headers.get("Location") if headers else None)
        retry = headers.get("Retry-After") if headers else None
        if status == 429 or status == 503 and retry:
            said = self._clean(direct.snippet(reply))
            raise RateLimited(f"HTTP {status}: {said}" if said else f"HTTP {status}", retry_after_of(retry))
        if 300 <= status < 400:
            raise BackendError(self._clean(direct.hint_for(reply, self.host)))
        if status != 200:
            raise BackendError(self._clean(f"HTTP {status}: {direct.snippet(reply)}"))
        try:
            answer = json.loads(data)
        except (ValueError, RecursionError):
            raise BackendError(f"{self.host} 의 응답이 JSON 형식이 아닙니다.") from None
        choices = answer.get("choices") if isinstance(answer, dict) else None
        if not (isinstance(choices, list) and choices and isinstance(choices[0], dict)):
            raise BackendError(self._clean(f"HTTP 200: {direct.snippet(reply)}") if isinstance(answer, dict)
                               and answer.get("error") else f"{self.host} 의 응답에 답(choices)이 없습니다.")
        message = choices[0].get("message")
        text = _text_of(message.get("content")) if isinstance(message, dict) else ""
        return strip_thinking(text)  # reasoning_content alone gives ""; "length" still gives what came

    async def acomplete(self, prompt: str, pictures: list, **kw) -> str:
        return await asyncio.to_thread(self.complete, prompt, pictures, **kw)
