"""The password gate of 중계 서버 (contract Phase 4, owner requirements): `<data>/admin.json` and the
administrator's sessions.

`admin.json` (0600) holds a salted scrypt hash, `changed`, whether 중계 서버 모드 is on, and the wrong-try
counter. It is the only place that says "on": a settings backup or `settings.json` cannot reach it. The
first setup accepts the initial password once, only in a folder with no hub data at all; when data is there
but the file is missing or unreadable, everything is refused and nothing falls back to a default. Sessions
are random tokens in memory only.

Someone with full access to this PC's files can still delete the hub's data. Imports the standard library
and `osdep`; the store (`hub`) only when a setup makes it.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
from pathlib import Path

from . import osdep

# The owner's initial password, accepted only until it is changed. Never written to a screen, a log,
# a document or a response.
DEFAULT_PASSWORD = "2541"
ADMIN, LOCK = "admin.json", "admin.lock"
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
FREE_TRIES, DELAY_MOST = 5, 3600
IDLE = 30 * 60
NEW_LEAST, PASSWORD_MOST = 4, 1024

DEFAULT_WARNING = "기본 비밀번호를 쓰고 있습니다. 바꿔 주세요."
NOT_LOOPBACK = ("기본 비밀번호를 바꾸기 전에는 이 PC 안(127.0.0.1)에서만 열 수 있습니다. "
                "비밀번호를 바꾼 뒤에 다시 시작하세요.")


class AdminError(Exception):
    """`code` for the screen, a sentence for a person, `wait` seconds before the next try."""

    def __init__(self, code: str, message: str, wait: int = 0):
        super().__init__(message)
        self.code, self.wait = code, wait


def reset_sentence(folder) -> str:
    return ("중계 서버 데이터는 있는데 관리 파일(admin.json)이 없거나 읽을 수 없습니다. 기본 비밀번호로 되돌아가지 "
            f"않습니다. 처음부터 다시 하려면 중계 서버 데이터 폴더를 지우세요: {folder} (등록한 PC는 다시 등록해야 합니다.)")


def _hash(password: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=params["n"], r=params["r"],
                          p=params["p"], dklen=params["dklen"])


def _scrypt_record(password: str) -> dict:
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": _hash(password, salt, SCRYPT).hex(), **SCRYPT}


def well_formed(record) -> bool:
    """A record that holds a password (a counter alone, before the first setup, does not)."""
    try:
        return (isinstance(record, dict) and len(bytes.fromhex(record["salt"])) == 16
                and len(bytes.fromhex(record["hash"])) == record["dklen"] == SCRYPT["dklen"]
                and record["n"] == SCRYPT["n"] and record["r"] == SCRYPT["r"] and record["p"] == SCRYPT["p"]
                and type(record["changed"]) is bool and type(record["on"]) is bool)
    except (KeyError, TypeError, ValueError):
        return False


class HubAdmin:
    """The gate of one data folder. Keep one per process: its sessions live in it."""

    def __init__(self, folder, clock=time.time, monotonic=time.monotonic):
        self.folder, self.clock, self.monotonic = Path(folder), clock, monotonic
        self.sessions: dict = {}  # token -> monotonic time of its last use
        self._lock = threading.RLock()

    # --- the file ---------------------------------------------------------------------------------------

    def _read(self):
        """(exists, record or None when unreadable)."""
        try:
            data = json.loads((self.folder / ADMIN).read_text("utf-8"))
        except FileNotFoundError:
            return False, None
        except (OSError, ValueError, RecursionError):
            return True, None
        return True, data if isinstance(data, dict) else None

    def _write(self, record: dict) -> None:
        from .hub import _private

        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(self.folder / ADMIN, json.dumps(record, indent=1).encode())

    def state(self) -> str:
        """"fresh" (no hub here yet) | "ready" | "broken" (never falls back to the initial password)."""
        from .hub import has_data

        exists, record = self._read()
        if record is not None and well_formed(record):
            return "ready"
        unset = not exists or (record is not None and "hash" not in record)
        return "fresh" if unset and not has_data(self.folder) else "broken"

    def record(self) -> dict | None:
        _, record = self._read()
        return record if record is not None and well_formed(record) else None

    @property
    def on(self) -> bool:
        found = self.record()
        return bool(found and found["on"])

    @property
    def default_password(self) -> bool:
        found = self.record()
        return True if found is None else not found["changed"]

    def wait(self) -> int:
        _, record = self._read()
        next_try = (record or {}).get("next_try", 0)
        if not isinstance(next_try, (int, float)):
            return 0
        return max(0, min(DELAY_MOST, math.ceil(next_try - self.clock())))

    def problem(self) -> str | None:
        return reset_sentence(self.folder) if self.state() == "broken" else None

    @contextlib.contextmanager
    def _exclusive(self):
        """One password check or change at a time, over threads and processes: guesses cannot be
        tried side by side past the delay."""
        with self._lock:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(self.folder / LOCK, "a+b") as handle:
                for _ in range(200):
                    if osdep.try_lock(handle):
                        break
                    time.sleep(0.05)
                else:
                    raise AdminError("busy", "다른 askdb가 비밀번호를 확인하는 중입니다. 다시 해 보세요.")
                try:
                    yield
                finally:
                    osdep.unlock(handle)

    # --- the password ------------------------------------------------------------------------------------

    def _verify(self, password) -> dict:
        """The record when `password` is right (a fresh folder: the initial one, and the setup is made).
        Call inside `_exclusive`."""
        state = self.state()
        if state == "broken":
            raise AdminError("broken", reset_sentence(self.folder))
        wait = self.wait()
        if wait:
            raise AdminError("bad_password", f"비밀번호를 여러 번 틀렸습니다. {wait}초 뒤에 다시 해 보세요.", wait)
        given = password if isinstance(password, str) and len(password) <= PASSWORD_MOST else ""
        _, record = self._read()
        record = record or {}
        if state == "ready":
            right = hmac.compare_digest(_hash(given, bytes.fromhex(record["salt"]), record),
                                        bytes.fromhex(record["hash"]))
        else:
            right = hmac.compare_digest(given.encode("utf-8", "surrogatepass"), DEFAULT_PASSWORD.encode())
        if not right:
            fails = int(record.get("fails", 0) or 0) + 1
            delay = min(2 ** min(fails - FREE_TRIES, 20), DELAY_MOST) if fails > FREE_TRIES else 0
            self._write({**record, "fails": fails, "next_try": self.clock() + delay if delay else 0})
            raise AdminError("bad_password", "비밀번호가 맞지 않습니다.", delay)
        if state == "fresh":
            from .hub import Hub

            record = {**_scrypt_record(given), "changed": False, "on": False}
            self._write({**record, "fails": 0, "next_try": 0})
            Hub(self.folder).create()  # data is there from now on: losing admin.json is noticed
        record = {**record, "fails": 0, "next_try": 0}
        self._write(record)
        return record

    def check(self, password) -> None:
        """Raises `AdminError` unless `password` is right; wrong tries are counted."""
        with self._exclusive():
            self._verify(password)

    def unlock(self, password) -> str:
        """A new session's token."""
        self.check(password)
        return self.new_session()

    def turn_on(self, password) -> str:
        with self._exclusive():
            record = self._verify(password)
            self._write({**record, "on": True})
        return self.new_session()

    def turn_off(self) -> None:
        with self._exclusive():
            record = self.record()
            if record is None:
                raise AdminError("broken", reset_sentence(self.folder))
            self._write({**record, "on": False})

    def change(self, current, new, keep: str | None = None) -> None:
        """A new password; every other session ends."""
        if not isinstance(new, str) or not NEW_LEAST <= len(new) <= PASSWORD_MOST:
            raise AdminError("too_short", f"새 비밀번호는 {NEW_LEAST}자 이상이어야 합니다. 8자 이상을 권합니다.")
        with self._exclusive():
            record = self._verify(current)
            if new == DEFAULT_PASSWORD:
                raise AdminError("too_short", "처음 비밀번호와 다른 것으로 정해 주세요.")
            self._write({**record, **_scrypt_record(new), "changed": True})
        with self._lock:
            self.sessions = {k: v for k, v in self.sessions.items() if k == keep}

    def apply_restored(self, restored: dict) -> None:
        """A backup's record becomes this folder's, keeping this PC's on-state. Restoring never brings
        back the initial password over one that was changed."""
        with self._exclusive():
            current = self.record()
            if not well_formed(restored) or (current and current["changed"] and not restored["changed"]):
                restored = current
            if restored is None:  # nothing usable to keep: never fall back to the initial password
                raise AdminError("broken", reset_sentence(self.folder))
            self._write({**restored, "on": bool(current and current["on"]), "fails": 0, "next_try": 0})
        self.end_sessions()

    def check_listen(self, address: str) -> None:
        """While the initial password is in use the hub listens on this PC only."""
        from .hub import ALL, is_loopback

        if self.default_password and (address == ALL or not is_loopback(address)):
            raise AdminError("default_password", NOT_LOOPBACK)

    # --- sessions -----------------------------------------------------------------------------------------

    def new_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self.sessions[token] = self.monotonic()
        return token

    def session_ok(self, token: str | None) -> bool:
        """True for a live session, which this use keeps alive another 30 minutes."""
        if not token:
            return False
        with self._lock:
            now = self.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if now - v < IDLE}
            found = next((k for k in self.sessions if hmac.compare_digest(k.encode(), token.encode())), None)
            if found is None:
                return False
            self.sessions[found] = now
        return True

    def lock(self, token: str | None) -> None:
        with self._lock:
            self.sessions.pop(token or "", None)

    def end_sessions(self) -> None:
        with self._lock:
            self.sessions = {}
