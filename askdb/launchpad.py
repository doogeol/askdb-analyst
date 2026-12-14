"""The server of the desktop app's own page, 연결 선택: the launcher's files and the app's style
sheets and scripts, read only, on a loopback port of its own. It holds no data and takes no request
that does anything: what the page asks goes to the app through its window (`shim.js`)."""
from __future__ import annotations

import http.server
import mimetypes
import socket
import threading
from pathlib import Path

from . import osdep

STATIC = Path(__file__).parent / "static"
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; base-uri 'none'; "
          "form-action 'none'; frame-ancestors 'none'")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8"}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def do_GET(self) -> None:
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self._say(400, b"bad host")
        path = self.path.split("?")[0].split("#")[0]
        name = "launcher.html" if path == "/" else path.removeprefix("/static/")
        if "/" in name or name not in self.server.names:  # only the names that are there
            return self._say(404, b"not found")
        kind = TYPES.get(Path(name).suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._say(200, (STATIC / name).read_bytes(), kind)

    def _say(self, status: int, body: bytes, kind: str = "text/plain") -> None:
        self.send_response(status)
        for header, value in (("Content-Type", kind), ("Content-Length", str(len(body))),
                              ("Content-Security-Policy", POLICY), ("X-Content-Type-Options", "nosniff"),
                              ("Cache-Control", "no-cache"), ("Referrer-Policy", "no-referrer")):
            self.send_header(header, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        osdep.claim_port(self.socket)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()

    def __init__(self):
        self.names = {path.name for path in STATIC.iterdir() if path.is_file()}
        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/"

    def start(self) -> "Server":
        threading.Thread(target=self.serve_forever, name="askdb-launcher", daemon=True).start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
