"""imgdirect: picture reading straight over the direct connection, against a local HTTP/1.1 server."""
from __future__ import annotations

import asyncio
import base64
import http.server
import json
import threading
import time

import pytest

from askdb import imgdirect, imgread
from askdb.backends import BackendError

KEY = "test-key"


def _answer(content) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}


class Server:
    """Records each request; `mode` picks the reply."""

    def __init__(self):
        self.requests: list[dict] = []
        self.mode = "ok"
        self.content = '{"a":1}'
        self.lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                with owner.lock:
                    owner.requests.append({"path": self.path, "headers": dict(self.headers),
                                           "body": json.loads(raw), "port": self.client_address[1]})
                mode = owner.mode
                if mode == "sleep":
                    time.sleep(2)
                if mode == "429":
                    return self.send(429, {"error": {"message": "slow down"}}, {"Retry-After": "7"})
                if mode == "500":
                    return self.send(500, {"error": {"message": "boom " + KEY}})
                if mode == "401":
                    return self.send(401, {"error": {"message": f"bad key {KEY}"}})
                if mode == "302":
                    return self.send(302, {}, {"Location": "http://elsewhere.example/v1/chat/completions"})
                self.send(200, _answer(owner.content))
                if mode == "close":
                    self.close_connection = True  # hangs up without saying so

            def do_GET(self):
                with owner.lock:
                    owner.requests.append({"path": self.path, "headers": dict(self.headers), "body": None,
                                           "port": self.client_address[1]})
                self.send(200, _answer("followed"))

            def send(self, status, data, headers=None):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    srv = Server()
    yield srv
    srv.stop()


def _section(port: int, **extra) -> dict:
    return {"base_url": f"http://127.0.0.1:{port}/v1", "models": ["vl"], "model": "vl", "ca_file": None,
            "header": None, "allow_http": True, "effort": False, "consent": None, **extra}


@pytest.fixture
def client(server):
    made = imgdirect.Client(_section(server.port), "vl", key=KEY, timeout=10)
    yield made
    made.close()


PICS = [imgread.Sent("png", b"\x89PNG-one"), imgread.Sent("jpg", b"\xff\xd8-two")]


def test_payload_shape():
    data = imgdirect.payload("vl", "읽어 주세요", PICS, 900, 0.0)
    assert data["model"] == "vl" and data["temperature"] == 0.0 and data["max_tokens"] == 900
    assert data["stream"] is False and "response_format" not in data
    parts = data["messages"][0]["content"]
    assert data["messages"][0]["role"] == "user"
    assert parts[0] == {"type": "text", "text": "읽어 주세요"}
    images = [part for part in parts if part["type"] == "image_url"]
    assert [p["image_url"]["url"] for p in images] == [
        "data:image/png;base64," + base64.b64encode(b"\x89PNG-one").decode(),
        "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8-two").decode()]


def test_request_path_body_and_bearer(server, client):
    assert client.complete("p", PICS, max_tokens=50) == '{"a":1}'
    sent = server.requests[0]
    assert sent["path"] == "/v1/chat/completions"
    assert sent["headers"]["Authorization"] == f"Bearer {KEY}"
    assert sent["headers"]["User-Agent"].startswith("askdb/")
    assert sent["body"]["max_tokens"] == 50 and sent["body"]["temperature"] == 0.0
    assert len([p for p in sent["body"]["messages"][0]["content"] if p["type"] == "image_url"]) == 2


def test_custom_header(server):
    with imgdirect.Client(_section(server.port, header="X-Api-Key"), "vl", key=KEY) as made:
        made.complete("p", PICS)
    headers = server.requests[0]["headers"]
    assert headers["X-Api-Key"] == KEY and "Authorization" not in headers


def test_sequential_requests_reuse_one_connection(server, client):
    for _ in range(5):
        assert client.complete("p", PICS) == '{"a":1}'
    assert len({r["port"] for r in server.requests}) == 1
    assert client.stats["connections_opened"] == 1 and client.stats["requests"] == 5
    assert client.stats["bytes_sent"] > 0 and client.stats["seconds"] > 0


def test_server_closing_each_connection_still_works(server, client):
    server.mode = "close"
    for _ in range(4):
        assert client.complete("p", PICS) == '{"a":1}'
    assert len(server.requests) == 4
    assert len({r["port"] for r in server.requests}) == 4


def test_429_is_rate_limited_with_retry_after(server, client):
    server.mode = "429"
    with pytest.raises(imgdirect.RateLimited) as caught:
        client.complete("p", PICS)
    assert caught.value.retry_after == 7
    assert isinstance(caught.value, BackendError)


def test_retry_after_forms():
    assert imgdirect.retry_after_of(None) == 5
    assert imgdirect.retry_after_of("999") == 120
    assert imgdirect.retry_after_of("nonsense") == 5
    import email.utils
    later = email.utils.formatdate(time.time() + 30, usegmt=True)
    assert 25 <= imgdirect.retry_after_of(later) <= 30


def test_500_is_backend_error(server, client):
    server.mode = "500"
    with pytest.raises(BackendError) as caught:
        client.complete("p", PICS)
    assert "HTTP 500" in str(caught.value) and not isinstance(caught.value, imgdirect.RateLimited)


def test_redirect_is_not_followed(server, client):
    server.mode = "302"
    with pytest.raises(BackendError) as caught:
        client.complete("p", PICS)
    assert "따라가지 않습니다" in str(caught.value)
    assert [r["path"] for r in server.requests] == ["/v1/chat/completions"]  # no GET to the new place


def test_key_never_in_error_message(server, client):
    for mode in ("500", "401"):
        server.mode = mode
        with pytest.raises(BackendError) as caught:
            client.complete("p", PICS)
        assert KEY not in str(caught.value)
        assert KEY not in repr(client)


def test_thinking_is_stripped(server, client):
    server.content = '<think>let me look</think>{"a":1}'
    assert client.complete("p", PICS) == '{"a":1}'
    server.content = '<think>blah {"a":1}'
    assert client.complete("p", PICS) == '{"a":1}'


def test_strip_thinking_cases():
    assert imgdirect.strip_thinking('<thinking>x\ny</thinking>\n {"a":1} ') == '{"a":1}'
    assert imgdirect.strip_thinking("<think>no answer at all") == ""
    assert imgdirect.strip_thinking('reasoning</think>{"b":2}') == '{"b":2}'
    assert imgdirect.strip_thinking('{"plain":true}') == '{"plain":true}'


def test_list_of_parts_is_joined(server, client):
    server.content = [{"type": "text", "text": '{"a":'}, {"type": "text", "text": "1}"}]
    assert client.complete("p", PICS) == '{"a":1}'


def test_reasoning_only_gives_empty(server, client):
    server.content = ""
    assert client.complete("p", PICS) == ""


def test_concurrent_threads_share_the_pool(server, client):
    results, errors = [], []

    def work():
        try:
            for _ in range(3):
                results.append(client.complete("p", PICS))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors and results == ['{"a":1}'] * 12
    assert client.stats["connections_opened"] <= 4 and client.stats["requests"] == 12


def test_timeout_is_backend_error(server):
    server.mode = "sleep"
    with imgdirect.Client(_section(server.port), "vl", key=KEY, timeout=0.5) as made:
        started = time.monotonic()
        with pytest.raises(BackendError) as caught:
            made.complete("p", PICS)
    assert "0.5초 안에 답하지 않았습니다" in str(caught.value)
    assert time.monotonic() - started < 1.9


def test_acomplete_under_asyncio(server, client):
    async def main():
        return await asyncio.gather(*(client.acomplete("p", PICS, max_tokens=10) for _ in range(3)))

    assert asyncio.run(main()) == ['{"a":1}'] * 3


def test_bad_base_url_is_backend_error():
    with pytest.raises(BackendError):
        imgdirect.Client(_section(1, base_url="http://10.0.0.1/v1", allow_http=False), "vl", key=KEY)
    with pytest.raises(BackendError):
        imgdirect.Client(_section(1, base_url="http://169.254.169.254/v1"), "vl", key=KEY)
