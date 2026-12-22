"""What the desktop app keeps in the config folder (docs/design-desktop-app.md §5, §8):
`desktop.json` (the connections, what to open at start, where each window was; no secret) and
`desktop.lock`, by which one app runs per account and a second start is told to the first."""
from __future__ import annotations

import contextlib
import hmac
import json
import os
import secrets
import socket
import threading
from pathlib import Path

from . import __version__, link, osdep

FILE, LOCK = "desktop.json", "desktop.lock"
LOCAL_ID = "local"
BAD = {"label": "이름은 1~60자로 적으세요.", "port": "포트는 1~65535 의 숫자입니다. 비워 두면 ssh 설정대로 접속합니다."}


class Config:
    """`desktop.json`. Keys it does not know are kept; a field that cannot be read means its default."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / FILE
        self.first_run = not self.path.exists()
        self.lock = threading.RLock()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            assert isinstance(data, dict)
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError, AssertionError, RecursionError):
            data = {}  # a damaged file: kept beside the new one at the first save
            self.first_run = True
            with contextlib.suppress(OSError):
                os.replace(self.path, self.path.with_suffix(".damaged"))
        self.data = data

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_name(f"{FILE}.{os.getpid()}.tmp")
            fresh.unlink(missing_ok=True)
            with os.fdopen(osdep.create_exclusive(fresh, 0o600), "w", encoding="utf-8", newline="\n") as out:
                json.dump({**self.data, "version": 1}, out, ensure_ascii=False, indent=1)
            osdep.replace(fresh, self.path)

    # --- settings -------------------------------------------------------------------------------

    @property
    def ask_at_start(self) -> bool:
        return self.data.get("ask_at_start", True) is not False

    @property
    def login_start(self) -> bool:
        return self.data.get("login_start") is True

    def set(self, **values) -> None:
        with self.lock:
            self.data.update(values)
            self.save()

    def remembered(self) -> list[str]:
        """The connections to open at start, those that still exist."""
        known = {entry["id"] for entry in self.connections()}
        found = self.data.get("open")
        return [ident for ident in found if ident in known] if isinstance(found, list) else []

    # --- connections ----------------------------------------------------------------------------

    def servers(self) -> list[dict]:
        found = self.data.get("connections")
        return [entry for entry in found if isinstance(entry, dict) and entry.get("kind") == "ssh"
                and isinstance(entry.get("id"), str) and isinstance(entry.get("host"), str)] \
            if isinstance(found, list) else []

    def connections(self) -> list[dict]:
        return [{"id": LOCAL_ID, "kind": "local"}, *self.servers()]

    def get(self, ident: str) -> dict | None:
        return next((entry for entry in self.connections() if entry["id"] == ident), None)

    def put(self, given: dict) -> dict:
        """Add a server connection, or change the one with `given["id"]`. ValueError says what is wrong."""
        entry = check(given)
        with self.lock:
            servers = self.servers()
            old = next((item for item in servers if item["id"] == given.get("id")), None)
            if old is None:
                entry = {"id": secrets.token_hex(6), "kind": "ssh", **entry}
                servers.append(entry)
            else:
                if any(old.get(key) != entry[key] for key in ("host", "port", "askdb")):
                    old.pop("socket", None)  # learnt from the server it named before
                    old.pop("version", None)
                old.update(entry)
                entry = old
            self.data["connections"] = servers
            self.save()
        return entry

    def update(self, ident: str, **values) -> None:
        """What a connection learnt (port, socket, version)."""
        with self.lock:
            servers = self.servers()
            for entry in servers:
                if entry["id"] == ident:
                    entry.update(values)
                    self.data["connections"] = servers
                    self.save()

    def remove(self, ident: str) -> None:
        """Only the entry: nothing on the server is touched."""
        with self.lock:
            self.data["connections"] = [entry for entry in self.servers() if entry["id"] != ident]
            if isinstance(self.data.get("open"), list):
                self.data["open"] = [item for item in self.data["open"] if item != ident]
            self.places().pop(ident, None)
            self.save()

    # --- where windows were -----------------------------------------------------------------------

    def places(self) -> dict:
        found = self.data.get("places")
        if not isinstance(found, dict):
            found = self.data["places"] = {}
        return found

    def place(self, ident: str) -> dict:
        """{size, place, zoom} for `winlayer.open`, only what was saved and makes sense."""
        found = self.places().get(ident)
        out: dict = {}
        if isinstance(found, dict):
            def number(name, low, high):
                value = found.get(name)
                return value if isinstance(value, (int, float)) and low <= value <= high else None
            width, height = number("width", 200, 20000), number("height", 200, 20000)
            x, y = number("x", -20000, 40000), number("y", -20000, 40000)
            if width and height:
                out["size"] = (int(width), int(height))
            if x is not None and y is not None:
                out["place"] = (int(x), int(y))
            if number("zoom", 0.5, 3.0):
                out["zoom"] = float(found["zoom"])
        return out

    def keep_place(self, ident: str, geometry: dict | None, zoom: float) -> None:
        if geometry is None:
            return
        with self.lock:
            self.places()[ident] = {**geometry, "zoom": zoom}
            self.save()


def check(given: dict) -> dict:
    """The fields of a server connection as a form sends them."""
    label = str(given.get("label") or "").strip()
    host = str(given.get("host") or "").strip()
    askdb = str(given.get("askdb") or "").strip() or link.DEFAULT_ASKDB
    port = given.get("port")
    if port in ("", None):
        port = None
    elif not (str(port).isdigit() and 0 < int(port) < 65536):
        raise ValueError(BAD["port"])
    if not 0 < len(label) <= 60:
        raise ValueError(BAD["label"])
    if not link.HOST.fullmatch(host):
        raise ValueError(link.BAD_HOST)
    if not link.ASKDB_PATH.fullmatch(askdb):
        raise ValueError(link.BAD_PATH)
    return {"label": label, "host": host, "port": int(port) if port else None, "askdb": askdb,
            "keep_running": given.get("keep_running") is True}


class DifferentVersion(Exception):
    """The active desktop would show another version's UI and use its server."""


class Instance:
    """One app per account. The holder of `desktop.lock` listens on a loopback port; the file (0600)
    names the port and a nonce, which a second start sends back with what it wants shown."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / LOCK
        self.handle = self.listener = None
        self.nonce = ""

    def acquire(self, on_show) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.fdopen(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600), "r+b")
        try:
            osdep.lock(handle)  # byte 0: Windows refuses reads of it, so the note starts at byte 1
        except BlockingIOError:
            handle.close()
            return False
        listener = socket.socket()
        osdep.claim_port(listener)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        self.handle, self.listener, self.nonce = handle, listener, secrets.token_hex(16)
        handle.seek(0)
        note = {"port": listener.getsockname()[1], "nonce": self.nonce, "version": __version__}
        handle.write(b"\n" + json.dumps(note).encode())
        handle.truncate()
        handle.flush()
        threading.Thread(target=self._listen, args=(listener, on_show), daemon=True).start()
        return True

    def _listen(self, listener, on_show) -> None:
        while True:
            try:
                found, _ = listener.accept()
            except OSError:
                return
            with found:
                try:
                    found.settimeout(2)
                    message = json.loads(found.recv(1000).decode("utf-8"))
                    given, show = str(message["nonce"]), str(message["show"])
                except (OSError, ValueError, KeyError, TypeError, RecursionError):
                    continue
                if hmac.compare_digest(given.encode(), self.nonce.encode()):
                    with contextlib.suppress(OSError):
                        found.sendall(b"ok")
                    on_show(show)

    def hand_over(self, show: str = "launcher") -> bool:
        """Tell only a matching app. Older releases did not write a version."""
        try:
            with open(self.path, "rb") as note:
                note.seek(1)
                found = json.loads(note.read(400).decode("utf-8"))
            if not isinstance(found, dict):
                return False
            if found.get("version") != __version__:
                raise DifferentVersion
            with socket.create_connection(("127.0.0.1", int(found["port"])), timeout=3) as sock:
                sock.sendall(json.dumps({"nonce": found["nonce"], "show": show}).encode())
                return sock.recv(2) == b"ok"
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def release(self) -> None:
        if self.listener is not None:
            with contextlib.suppress(OSError):
                self.listener.shutdown(socket.SHUT_RDWR)
            self.listener.close()
        if self.handle is not None:
            with contextlib.suppress(OSError, ValueError):
                osdep.unlock(self.handle)
            self.handle.close()
        self.handle = self.listener = None
