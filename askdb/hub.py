"""The optional hub's store (design agent §13, contract Phase 4): who is a member, which sealed packages and
envelopes wait, and the quotas, expiry and backup around them.

It keeps metadata and bytes it cannot read. Everything sits in one data folder: `hub.sqlite3` (rollback
journal, no WAL), `blobs/<2 hex>/<sha256>`, `identity.json` (0600, with the TLS files made from it),
`hub.log` and `serve.lock` (one listener per folder). `admin.json` beside them belongs to `hub_admin`.

The administrator's screen, `askdb hub` and the listener (`hub_server`) all go through `Hub`. Imports the
standard library, `cryptography` (via `peer_wire`/`peer_tls`), `netaddr` and `osdep` only.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import ipaddress
import json
import os
import secrets
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import netaddr, osdep, peer_box, peer_tls, peer_wire

DB, IDENTITY, ADMIN, BLOBS, LOG, LOCK = "hub.sqlite3", "identity.json", "admin.json", "blobs", "hub.log", "serve.lock"
CERT, KEY = "tls-cert.pem", "tls-key.pem"
DATA_NAMES = (DB, IDENTITY, BLOBS, LOG)  # any of these: the folder holds a hub
FILES = (DB, DB + "-journal", IDENTITY, ADMIN, CERT, KEY, LOG, LOG + ".1", LOG + ".2", LOG + ".3", LOCK,
         "admin.lock")
MB = 1024 * 1024
LOG_MAX, LOG_FILES = 1_000_000, 3
ALL = "all"
NAME_MOST, HOST_MOST = 40, peer_wire.HOST_MOST
INVITE_HOURS = (1, 24, 168)
INVITE_FAILS, INVITE_MOST = 5, 50
PENDING_MOST, MEMBERS_MOST = 50, 500
RECIPIENTS_MOST = 500
PAGE = 50
ORPHAN_AGE = 3600
BACKUP_MOST = 1024 * MB

# The contract's HubSettings: name -> (default, lowest, highest); words and flags are checked apart.
NUMBERS = {"member_mb": (1024, 1, 1_000_000), "package_mb": (200, 1, 2048), "box_kb": (64, 1, 1024),
           "box_waiting": (500, 1, 100_000), "per_minute": (120, 1, 100_000), "free_floor_mb": (1024, 0, 10_000_000),
           "keep_days": (30, 1, 3650), "unseen_days": (180, 1, 3650)}
DIRECTORY = ("open", "closed")

FIREWALL_NOTE = "askdb는 방화벽 설정을 바꾸지 않습니다. 필요하면 관리자가 직접 여세요."
ALREADY = "다른 askdb가 이 폴더의 중계 서버를 이미 실행하고 있습니다."

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, name TEXT NOT NULL, public_key BLOB NOT NULL,
  box_key BLOB NOT NULL, cert_sha256 TEXT NOT NULL, host TEXT NOT NULL, ips TEXT NOT NULL, port INTEGER NOT NULL,
  state TEXT NOT NULL, digits TEXT NOT NULL, joined REAL NOT NULL, last_seen REAL, keys_sig TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invites(id TEXT PRIMARY KEY, secret BLOB NOT NULL, expires INTEGER NOT NULL,
  fails INTEGER NOT NULL, used INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS packages(id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, share TEXT NOT NULL,
  seq INTEGER NOT NULL, full INTEGER NOT NULL, size INTEGER NOT NULL, sha TEXT NOT NULL, at REAL NOT NULL,
  UNIQUE(sender, share, seq));
CREATE TABLE IF NOT EXISTS package_to(package INTEGER NOT NULL, recipient TEXT NOT NULL, fetched REAL,
  PRIMARY KEY(package, recipient));
CREATE TABLE IF NOT EXISTS box(id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, recipient TEXT NOT NULL,
  at REAL NOT NULL, size INTEGER NOT NULL, sha TEXT NOT NULL, data BLOB NOT NULL);
"""


class HubError(Exception):
    """A request the hub will not do: `code` for the wire, a sentence for a person."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def is_share(text) -> bool:
    return isinstance(text, str) and len(text) == 11 and text[0] == "h" and set(text[1:]) <= peer_wire.HEX64


def defaults() -> dict:
    return {**{name: spec[0] for name, spec in NUMBERS.items()},
            "directory": "open", "mailbox": True, "approve": "manual"}


def check_settings(changes: dict) -> dict:
    """The accepted subset of HubSettings, or `HubError("bad_request")` naming the field."""
    if not isinstance(changes, dict):
        raise HubError("bad_request", "설정이 올바르지 않습니다.")
    out = {}
    for name, value in changes.items():
        if name in NUMBERS:
            _, low, high = NUMBERS[name]
            if type(value) is not int or not low <= value <= high:
                raise HubError("bad_request", f"{name}: {low}~{high} 사이의 정수입니다.")
        elif name == "directory":
            if value not in DIRECTORY:
                raise HubError("bad_request", "directory: open 또는 closed 입니다.")
        elif name == "mailbox":
            if type(value) is not bool:
                raise HubError("bad_request", "mailbox: true 또는 false 입니다.")
        elif name == "approve":
            if value != "manual":
                raise HubError("bad_request", "등록은 항상 승인해야 합니다.")
        else:
            raise HubError("bad_request", f"알 수 없는 설정입니다: {name[:40]}")
        out[name] = value
    return out


def check_address(address: str) -> str:
    """An address this PC may listen on: loopback, private, Tailscale or all. Never link-local or public."""
    if address in (ALL, "0.0.0.0"):
        return ALL
    try:
        found = ipaddress.ip_address(address)
    except ValueError:
        raise HubError("bad_request", "주소가 올바르지 않습니다.") from None
    if found.is_loopback or netaddr.kind_of(str(found)) in ("lan", "tailscale"):
        return str(found)
    raise HubError("bad_request", "이 PC의 같은 네트워크(사설)·Tailscale 주소나 127.0.0.1만 쓸 수 있습니다.")


def is_loopback(address: str) -> bool:
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(address).is_loopback
    return False


def candidates() -> list[dict]:
    """The addresses the screen and `askdb hub` offer."""
    found = [{"address": "127.0.0.1", "label": "이 PC 안에서만 (127.0.0.1)"}]
    found += [{"address": i["ip"], "label": i["label"]} for i in netaddr.candidates() if i.get("usable")
              and not is_loopback(i["ip"])]
    if len(found) > 1:
        found.append({"address": ALL, "label": "모든 어댑터 (0.0.0.0)"})
    return found


def shown_ips(address: str) -> list[str]:
    """The IPs written into codes and `X-Peer-Addresses` when listening on `address`."""
    if address != ALL:
        return [address]
    return [i["ip"] for i in netaddr.candidates() if i.get("usable") and not is_loopback(i["ip"])] or ["127.0.0.1"]


def host_name(address: str) -> str:
    """The PC's name for codes, when it fits and the hub is not only for this PC."""
    name = socket.gethostname()
    fits = 0 < len(name.encode()) <= HOST_MOST and name.isascii() and all(c > " " for c in name)
    return name if fits and not is_loopback(address) else ""


def firewall(port: int) -> dict:
    """The command for this system; shown only, never run."""
    if osdep.WINDOWS:
        return {"os": "windows", "note": "관리자 권한의 명령 프롬프트에서 실행합니다. " + FIREWALL_NOTE,
                "command": f'netsh advfirewall firewall add rule name="askdb hub {port}" dir=in action=allow '
                           f"protocol=TCP localport={port}"}
    if osdep.macos():
        return {"os": "macos", "command": "",
                "note": "macOS가 처음 받을 때 '들어오는 네트워크 연결' 허용 창을 띄울 수 있습니다. 막혀 있으면 시스템 "
                        f"설정 › 네트워크 › 방화벽에서 askdb(또는 python)를 허용하세요. (포트 {port}) " + FIREWALL_NOTE}
    return {"os": "linux", "command": f"sudo ufw allow {port}/tcp",
            "note": f"firewalld를 쓰면: sudo firewall-cmd --add-port={port}/tcp --permanent 다음 "
                    "sudo firewall-cmd --reload. " + FIREWALL_NOTE}


def _private(path: Path, data: bytes) -> None:
    """A 0600 file, put in place whole."""
    temp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "wb") as out:
            osdep.make_private(out.fileno())
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        osdep.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise


def has_data(folder: Path) -> bool:
    return any((Path(folder) / name).exists() for name in DATA_NAMES)


def clean_name(value) -> str:
    name = "".join(c for c in str(value or "") if c.isprintable()).strip()[:NAME_MOST]
    return name or "이름 없는 PC"


def clean_addresses(host, ips, port) -> tuple[str, list[str], int]:
    """What a member says of its own address: kept only when well formed."""
    host = str(host or "").strip()
    if not (host.isascii() and host.isprintable() and len(host) <= HOST_MOST and " " not in host and "," not in host):
        host = ""
    found = []
    for text in (ips if isinstance(ips, list) else [])[:peer_wire.ADDRESSES_MOST]:
        with contextlib.suppress(ValueError, TypeError):
            found.append(str(ipaddress.ip_address(text)))
    return host, found, port if type(port) is int and 0 < port < 65536 else 0


class Hub:
    """One data folder. Cheap to make; every method opens its own database connection, so it may be
    called from any thread and beside another askdb that reads the same folder."""

    def __init__(self, folder, clock=time.time, overrides: dict | None = None):
        self.folder, self.clock = Path(folder), clock
        self.overrides = dict(overrides or {})  # this run only: `serve --directory`, `--no-mailbox`
        self._log_lock = threading.Lock()

    # --- the folder ----------------------------------------------------------------------------------

    def create(self) -> None:
        """Make the folder, this hub's identity and the database; what is there is kept."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.folder, 0o700)
        if not (self.folder / IDENTITY).is_file():
            _private(self.folder / IDENTITY, json.dumps(peer_tls.new_identity()).encode())
        with self._db(create=True) as db:
            db.executescript(SCHEMA)

    def identity(self) -> dict:
        try:
            found = json.loads((self.folder / IDENTITY).read_text("utf-8"))
        except (OSError, ValueError, RecursionError):
            found = None
        if not peer_tls.well_formed(found):
            raise HubError("broken", "중계 서버의 키 파일(identity.json)을 읽을 수 없습니다. 백업에서 복원하세요.")
        return found

    def tls_files(self) -> tuple[Path, Path]:
        """The certificate and key `ssl` reads, written from the identity."""
        ident = self.identity()
        cert, key = self.folder / CERT, self.folder / KEY
        _private(cert, ident["tls_cert"].encode("ascii"))
        _private(key, ident["tls_key"].encode("ascii"))
        return cert, key

    @contextlib.contextmanager
    def serve_lock(self):
        """Held while something listens for this folder; a second holder is refused."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self.folder / LOCK, "a+b") as handle:
            if not osdep.try_lock(handle):
                raise HubError("busy", ALREADY)
            try:
                yield
            finally:
                osdep.unlock(handle)

    def served(self) -> bool:
        """Some process is listening for this folder."""
        try:
            with self.serve_lock():
                return False
        except HubError:
            return True

    @contextlib.contextmanager
    def _db(self, create: bool = False):
        if not create and not (self.folder / DB).is_file():  # sqlite would make an empty one: not after deletion
            raise HubError("broken", "중계 서버의 데이터가 없습니다.")
        db = sqlite3.connect(self.folder / DB, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=DELETE")
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def _write(self):
        """One transaction, taken at once: two writers never both pass a quota."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def _meta(self, key: str, default=None):
        with self._db() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row[0])

    def _set_meta(self, key: str, value) -> None:
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value)))

    # --- settings, the wish to listen and where it listens -------------------------------------------

    def settings(self) -> dict:
        return {**defaults(), **self._meta("settings", {}), **self.overrides}

    def put_settings(self, changes: dict) -> dict:
        checked = check_settings(changes)
        self._set_meta("settings", {**self._meta("settings", {}), **checked})
        return self.settings()

    def intent(self) -> dict:
        """What the person last started: {"listen", "address", "port"}. Written by an administrator."""
        return {"listen": False, "address": None, "port": None, **self._meta("intent", {})}

    def set_intent(self, **changes) -> None:
        self._set_meta("intent", {**self.intent(), **changes})

    def listening(self) -> dict | None:
        """Where a running listener (this process or another) is, or None."""
        found = self._meta("listening")
        return found if found and self.served() else None

    def set_listening(self, value: dict | None) -> None:
        self._set_meta("listening", value)

    # --- the log: who did what, never any content ----------------------------------------------------

    def log(self, member: str, action: str, size: int = 0, code: str = "") -> None:
        if not (self.folder / DB).is_file():  # a log alone would look like a damaged hub
            return
        with self._log_lock, contextlib.suppress(OSError):
            path = self.folder / LOG
            number = self._last_number(path) + 1
            if path.exists() and path.stat().st_size > LOG_MAX:
                for index in range(LOG_FILES, 0, -1):
                    older = path.with_name(f"{LOG}.{index - 1}") if index > 1 else path
                    if older.exists():
                        osdep.replace(older, path.with_name(f"{LOG}.{index}"))
            line = json.dumps({"n": number, "at": self.clock(), "member": member, "action": action, "bytes": size,
                               "code": code}, ensure_ascii=False)
            with open(path, "a", encoding="utf-8", newline="\n") as out:
                out.write(line + "\n")

    def _lines(self, path: Path) -> list[dict]:
        try:
            raw = path.read_text("utf-8", "replace")
        except OSError:
            return []
        out = []
        for line in raw.splitlines():
            with contextlib.suppress(ValueError, RecursionError):
                found = json.loads(line)
                if isinstance(found, dict) and type(found.get("n")) is int:
                    out.append(found)
        return out

    def _last_number(self, path: Path) -> int:
        for name in (path, path.with_name(f"{LOG}.1")):
            try:
                with open(name, "rb") as handle:
                    handle.seek(max(0, handle.seek(0, os.SEEK_END) - 4096))
                    tail = handle.read().decode("utf-8", "replace").splitlines()
            except OSError:
                continue
            for line in reversed(tail):
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    return int(json.loads(line)["n"])
        return 0

    def read_log(self, after: int = 0, most: int = 200) -> tuple[list[dict], int]:
        """(lines newer than `after`, the last `most` of them; the number to ask after next)."""
        lines = [x for i in range(LOG_FILES, -1, -1)
                 for x in self._lines(self.folder / (f"{LOG}.{i}" if i else LOG)) if x["n"] > after]
        lines = lines[-most:]
        return lines, lines[-1]["n"] if lines else after

    # --- invites and enrolment -------------------------------------------------------------------------

    def create_invite(self, hours: int, port: int, host: str, ips: list[str]) -> tuple[dict, str]:
        """({"id", "expires"}, the `PH1-` code)."""
        if hours not in INVITE_HOURS:
            raise HubError("bad_request", "허브 코드의 기한은 1시간, 1일, 7일 중 하나입니다.")
        now = self.clock()
        found, code = peer_wire.make_invite(peer_tls.cert_sha256(self.identity()), port, host, ips,
                                            int(now) + hours * 3600, peer_wire.HUB)
        with self._write() as db:
            db.execute("DELETE FROM invites WHERE expires<?", (now,))
            if db.execute("SELECT COUNT(*) FROM invites").fetchone()[0] >= INVITE_MOST:
                raise HubError("bad_request", f"허브 코드는 한 번에 {INVITE_MOST}개까지입니다. 쓰지 않는 코드를 지우세요.")
            db.execute("INSERT INTO invites VALUES(?,?,?,0,0)", (found.invite, found.secret, found.expires))
        self.log("", "invite.new")
        return {"id": found.invite, "expires": found.expires}, code

    def invites(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM invites WHERE expires>=? ORDER BY expires", (self.clock(),)).fetchall()
        return [{"id": r["id"], "expires": r["expires"], "used": bool(r["used"])} for r in rows]

    def delete_invite(self, invite: str) -> bool:
        with self._write() as db:
            return db.execute("DELETE FROM invites WHERE id=?", (invite,)).rowcount > 0

    def invite_open(self, invite: str) -> bool:
        return any(i["id"] == invite and not i["used"] for i in self.invites())

    def enrol(self, data: dict) -> dict:
        """The proof of a hub code (§13.2): a pending member, or `HubError("unauthorized")` for anything
        that does not hold. Returns {"state", "digits"}. A PC already known keeps its state (someone who
        only knows its public keys cannot push it back to waiting); other keys under its id are refused."""
        ident = self.identity()
        try:
            invite, nonce = data["invite"], data["nonce"]
            public = peer_wire.unb64(data["public_key"], 32)
            box = peer_wire.unb64(data["box_key"], 32)
            cert = data["cert_sha256"]
            if not (isinstance(invite, str) and isinstance(nonce, str) and len(nonce) == 32
                    and set(nonce) <= peer_wire.HEX64 and peer_wire.is_sha(cert)):
                raise ValueError
            peer_wire.load_public(public)
            signed = data["keys_sig"]
            if not peer_box.keys_ok(public, box, cert, signed):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise HubError("bad_request", "등록 요청이 올바르지 않습니다.") from None
        who = peer_wire.peer_id(public)
        host, ips, port = clean_addresses(data.get("host"), data.get("ips"), data.get("port"))
        with self._write() as db:
            row = db.execute("SELECT * FROM invites WHERE id=? AND used=0 AND expires>=?",
                             (invite, self.clock())).fetchone()
            if row is None:
                raise HubError("unauthorized")
            text = peer_wire.transcript(invite, nonce, peer_tls.public_key(ident), peer_tls.cert_sha256(ident),
                                        public, cert, box)
            if not peer_wire.proof_ok(row["secret"], text, data.get("proof")):
                if row["fails"] + 1 >= INVITE_FAILS:
                    db.execute("DELETE FROM invites WHERE id=?", (invite,))
                else:
                    db.execute("UPDATE invites SET fails=fails+1 WHERE id=?", (invite,))
                failed = True
            else:
                failed = False
                old = db.execute("SELECT * FROM members WHERE id=?", (who,)).fetchone()
                if old is not None and (bytes(old["box_key"]) != box or old["cert_sha256"] != cert):
                    raise HubError("conflict", "이미 등록된 PC입니다. 관리자가 삭제한 뒤 다시 등록하세요.")
                if old is not None and old["state"] == "blocked":
                    raise HubError("blocked", "이 PC는 차단되어 있습니다.")
                if old is None and (db.execute("SELECT COUNT(*) FROM members WHERE state='pending'").fetchone()[0]
                                    >= PENDING_MOST or db.execute("SELECT COUNT(*) FROM members").fetchone()[0]
                                    >= MEMBERS_MOST):
                    raise HubError("busy", "승인을 기다리는 PC가 너무 많습니다.")
                digits = peer_wire.confirm_digits(row["secret"], text)
                state = "pending" if old is None else old["state"]
                if old is None:
                    db.execute("INSERT INTO members VALUES(?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
                               (who, clean_name(data.get("name")), public, box, cert, host, json.dumps(ips), port,
                                digits, self.clock(), self.clock(), signed))
                else:
                    db.execute("UPDATE members SET digits=?, last_seen=? WHERE id=?", (digits, self.clock(), who))
                db.execute("UPDATE invites SET used=1 WHERE id=?", (invite,))
        if failed:
            raise HubError("unauthorized")
        self.log(who, "enrol")
        return {"state": state, "digits": digits}

    # --- members ----------------------------------------------------------------------------------------

    @staticmethod
    def _member(row) -> dict | None:
        if row is None:
            return None
        found = dict(row)
        found["ips"] = json.loads(found["ips"])
        return found

    def member(self, who: str) -> dict | None:
        if not peer_wire.is_id(who):
            return None
        with self._db() as db:
            return self._member(db.execute("SELECT * FROM members WHERE id=?", (who,)).fetchone())

    def members(self) -> list[dict]:
        """Every member, pending first, with the bytes each has stored."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM members ORDER BY state!='pending', name, id").fetchall()
            used = self._stored(db)
        return [{**self._member(r), "bytes": used.get(r["id"], 0)} for r in rows]

    def act(self, who: str, action: str) -> None:
        """approve | reject | block | unblock | remove; `HubError("not_found"/"conflict")` otherwise."""
        allowed = {"approve": ("pending",), "reject": ("pending",), "block": ("pending", "active"),
                   "unblock": ("blocked",), "remove": ("pending", "active", "blocked")}
        if action not in allowed:
            raise HubError("bad_request", "알 수 없는 동작입니다.")
        found = self.member(who)
        if found is None:
            raise HubError("not_found", "그 PC를 찾을 수 없습니다.")
        if found["state"] not in allowed[action]:
            raise HubError("conflict", "지금 상태에서는 할 수 없습니다.")
        if action in ("reject", "remove"):
            self._forget(who)
        else:
            state = {"approve": "active", "block": "blocked", "unblock": "active"}[action]
            with self._write() as db:
                db.execute("UPDATE members SET state=? WHERE id=?", (state, who))
        self.log(who, "member." + action)

    def leave(self, who: str) -> None:
        self._forget(who)
        self.log(who, "leave")

    def _forget(self, who: str) -> None:
        with self._write() as db:
            gone = [r["id"] for r in db.execute("SELECT id FROM packages WHERE sender=?", (who,))]
            shas = self._drop_packages(db, gone)
            db.execute("DELETE FROM package_to WHERE recipient=?", (who,))
            shas += self._drop_packages(db, [r["id"] for r in db.execute(
                "SELECT id FROM packages WHERE id NOT IN (SELECT package FROM package_to)")])
            db.execute("DELETE FROM box WHERE sender=? OR recipient=?", (who, who))
            db.execute("DELETE FROM members WHERE id=?", (who,))
        self._drop_blobs(shas)

    def update_member(self, who: str, data: dict) -> None:
        found = self.member(who)
        name = clean_name(data["name"]) if "name" in data else found["name"]
        host, ips, port = found["host"], found["ips"], found["port"]
        if {"host", "ips", "port"} & set(data):
            host, ips, port = clean_addresses(data.get("host", host), data.get("ips", ips), data.get("port", port))
        with self._write() as db:
            db.execute("UPDATE members SET name=?, host=?, ips=?, port=?, last_seen=? WHERE id=?",
                       (name, host, json.dumps(ips), port, self.clock(), who))

    def touch(self, who: str) -> None:
        with self._write() as db:
            db.execute("UPDATE members SET last_seen=? WHERE id=?", (self.clock(), who))

    def directory(self, caller: str, only: str = "") -> list[dict]:
        """The active members others may pick; with a closed directory only the one asked for by id."""
        if not only and self.settings()["directory"] == "closed":
            raise HubError("closed", "이 중계 서버는 명단을 보여 주지 않습니다. PC 번호로 찾으세요.")
        with self._db() as db:
            rows = db.execute("SELECT * FROM members WHERE state='active' AND id!=? AND (?='' OR id=?) ORDER BY name, id",
                              (caller, only, only)).fetchall()
        out = []
        for row in rows:
            m = self._member(row)
            out.append({"id": m["id"], "name": m["name"], "public_key": peer_wire.b64(m["public_key"]),
                        "box_key": peer_wire.b64(m["box_key"]), "cert_sha256": m["cert_sha256"],
                        "keys_sig": m["keys_sig"], "host": m["host"],
                        "addresses": m["ips"], "port": m["port"], "last_seen": m["last_seen"]})
        return out

    # --- packages --------------------------------------------------------------------------------------

    def blob_path(self, sha: str) -> Path:
        return self.folder / BLOBS / sha[:2] / sha

    def temp_file(self) -> tuple[int, Path]:
        where = self.folder / BLOBS / "tmp"
        where.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(dir=where)
        return handle, Path(name)

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.folder).free

    def check_room(self, size: int) -> None:
        """Refuse uploads that would take the disk below the floor."""
        if self.free_bytes() - size < self.settings()["free_floor_mb"] * MB:
            raise HubError("full", "중계 서버의 디스크에 남은 공간이 부족합니다.")

    @staticmethod
    def _stored(db) -> dict:
        """Bytes each member keeps here: its packages and the envelopes it sent that still wait."""
        used: dict = {}
        for table in ("packages", "box"):
            for row in db.execute(f"SELECT sender, SUM(size) FROM {table} GROUP BY sender"):
                used[row[0]] = used.get(row[0], 0) + row[1]
        return used

    def _check_quota(self, db, sender: str, size: int) -> None:
        if self._stored(db).get(sender, 0) + size > self.settings()["member_mb"] * MB:
            raise HubError("quota", "이 PC가 중계 서버에 둘 수 있는 양을 넘었습니다.")

    def put_package(self, sender: str, share: str, seq: int, full: bool, recipients: list[str], temp: Path,
                    sha: str, size: int) -> dict:
        """Put the uploaded file in place. A sequence number is used once: the same bytes again are fine."""
        settings = self.settings()
        if not (is_share(share) and type(seq) is int and 0 < seq < 2 ** 53):
            raise HubError("bad_request", "묶음 번호나 순번이 올바르지 않습니다.")
        if size > settings["package_mb"] * MB:
            raise HubError("too_large", "한 번에 올릴 수 있는 크기를 넘었습니다.")
        recipients = sorted(set(recipients))
        if not recipients or len(recipients) > RECIPIENTS_MOST or sender in recipients:
            raise HubError("bad_request", "받을 PC가 올바르지 않습니다.")
        self.check_room(0)  # the file is already on the disk
        with self._write() as db:
            old = db.execute("SELECT * FROM packages WHERE sender=? AND share=? AND seq=?",
                             (sender, share, seq)).fetchone()
            if old is not None:
                have = sorted(r[0] for r in db.execute("SELECT recipient FROM package_to WHERE package=?", (old["id"],)))
                if old["sha"] == sha and have == recipients:
                    return {"seq": seq, "bytes": size}
                raise HubError("conflict", "이 순번은 이미 올렸습니다.")
            marks = ",".join("?" * len(recipients))
            active = db.execute(f"SELECT COUNT(*) FROM members WHERE state='active' AND id IN ({marks})",
                                recipients).fetchone()[0]
            if active != len(recipients):
                raise HubError("unknown_recipient", "받을 PC 중에 이 중계 서버에 없는 PC가 있습니다.")
            self._check_quota(db, sender, size)
            target = self.blob_path(sha)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            osdep.replace(temp, target)
            cursor = db.execute("INSERT INTO packages(sender,share,seq,full,size,sha,at) VALUES(?,?,?,?,?,?,?)",
                                (sender, share, seq, int(bool(full)), size, sha, self.clock()))
            db.executemany("INSERT INTO package_to VALUES(?,?,NULL)", [(cursor.lastrowid, r) for r in recipients])
        self.log(sender, "package.put", size)
        return {"seq": seq, "bytes": size}

    def list_packages(self, caller: str, after: int = 0) -> dict:
        with self._db() as db:
            rows = db.execute(
                "SELECT p.* FROM packages p JOIN package_to t ON t.package=p.id WHERE t.recipient=? AND p.id>? "
                "ORDER BY p.id LIMIT ?", (caller, after, PAGE + 1)).fetchall()
        page = rows[:PAGE]
        return {"packages": [{"id": r["id"], "from": r["sender"], "share": r["share"], "seq": r["seq"],
                              "full": bool(r["full"]), "size": r["size"], "sha": r["sha"], "at": r["at"]} for r in page],
                "more": len(rows) > PAGE, "cursor": page[-1]["id"] if page else after}

    def open_package(self, caller: str, sender: str, share: str, seq: int) -> Path:
        """The file, for the sender or a recipient; a recipient is then marked as having fetched it."""
        with self._write() as db:
            row = db.execute("SELECT * FROM packages WHERE sender=? AND share=? AND seq=?",
                             (sender, share, seq)).fetchone()
            path = None
            if row is not None:
                to = db.execute("SELECT 1 FROM package_to WHERE package=? AND recipient=?",
                                (row["id"], caller)).fetchone()
                if to is not None or sender == caller:
                    path = self.blob_path(row["sha"])
                    db.execute("UPDATE package_to SET fetched=? WHERE package=? AND recipient=?",
                               (self.clock(), row["id"], caller))
        if path is None or not path.is_file():
            raise HubError("not_found", "그 자료가 없습니다.")
        self.log(caller, "package.get", row["size"])
        return path

    def delete_packages(self, sender: str, share: str, seq: int | None = None) -> int:
        with self._write() as db:
            ids = [r["id"] for r in db.execute(
                "SELECT id FROM packages WHERE sender=? AND share=? AND (? IS NULL OR seq=?)",
                (sender, share, seq, seq))]
            shas = self._drop_packages(db, ids)
        self._drop_blobs(shas)
        if ids:
            self.log(sender, "package.delete")
        return len(ids)

    @staticmethod
    def _drop_packages(db, ids: list[int]) -> list[str]:
        """Remove the rows; the sha of each, for `_drop_blobs` after the commit."""
        shas = []
        for number in ids:
            row = db.execute("SELECT sha FROM packages WHERE id=?", (number,)).fetchone()
            shas.append(row["sha"])
            db.execute("DELETE FROM package_to WHERE package=?", (number,))
            db.execute("DELETE FROM packages WHERE id=?", (number,))
        return shas

    def _drop_blobs(self, shas: list[str]) -> None:
        if not shas:
            return
        with self._db() as db:
            for sha in set(shas):
                if db.execute("SELECT 1 FROM packages WHERE sha=?", (sha,)).fetchone() is None:
                    with contextlib.suppress(OSError):  # Windows: being sent; cleanup removes it later
                        self.blob_path(sha).unlink()

    # --- boxed envelopes --------------------------------------------------------------------------------

    def put_box(self, sender: str, recipient: str, data: bytes) -> dict:
        settings = self.settings()
        if not data or len(data) > settings["box_kb"] * 1024:
            raise HubError("too_large", "한 통의 크기를 넘었습니다.")
        sha = hashlib.sha256(data).hexdigest()
        self.check_room(len(data))
        with self._write() as db:
            found = db.execute("SELECT state FROM members WHERE id=?", (recipient,)).fetchone()
            if found is None or found["state"] != "active" or recipient == sender:
                raise HubError("unknown_recipient", "받을 PC가 이 중계 서버에 없습니다.")
            old = db.execute("SELECT id FROM box WHERE sender=? AND recipient=? AND sha=?",
                             (sender, recipient, sha)).fetchone()
            if old is not None:
                return {"id": old["id"]}
            if db.execute("SELECT COUNT(*) FROM box WHERE recipient=?", (recipient,)).fetchone()[0] >= settings["box_waiting"]:
                raise HubError("quota", "받을 PC의 우편함이 가득 찼습니다.")
            self._check_quota(db, sender, len(data))
            number = db.execute("INSERT INTO box(sender,recipient,at,size,sha,data) VALUES(?,?,?,?,?,?)",
                                (sender, recipient, self.clock(), len(data), sha, data)).lastrowid
        self.log(sender, "box.put", len(data))
        return {"id": number}

    def list_box(self, caller: str, after: int = 0) -> dict:
        with self._db() as db:
            rows = db.execute("SELECT * FROM box WHERE recipient=? AND id>? ORDER BY id LIMIT ?",
                              (caller, after, PAGE + 1)).fetchall()
        page = rows[:PAGE]
        return {"items": [{"id": r["id"], "from": r["sender"], "at": r["at"], "size": r["size"],
                           "data": peer_wire.b64(r["data"])} for r in page],
                "more": len(rows) > PAGE, "cursor": page[-1]["id"] if page else after}

    def delete_box(self, caller: str, number: int) -> None:
        with self._write() as db:
            if not db.execute("DELETE FROM box WHERE id=? AND recipient=?", (number, caller)).rowcount:
                raise HubError("not_found", "그 우편이 없습니다.")

    # --- usage and cleanup -------------------------------------------------------------------------------

    def usage(self) -> dict:
        with self._db() as db:
            packages = db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM packages").fetchone()
            boxed = db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM box").fetchone()
            waiting = dict(db.execute("SELECT recipient, COUNT(*) FROM box GROUP BY recipient").fetchall())
            used = self._stored(db)
            members = db.execute("SELECT id, name, last_seen, joined FROM members ORDER BY name, id").fetchall()
        settings = self.settings()
        old = self.clock() - settings["unseen_days"] * 86400
        return {"packages": packages[0], "package_bytes": packages[1], "boxed": boxed[0], "boxed_bytes": boxed[1],
                "per_member": [{"id": m["id"], "name": m["name"], "bytes": used.get(m["id"], 0),
                                "boxed": waiting.get(m["id"], 0)} for m in members],
                "unseen": [m["id"] for m in members if (m["last_seen"] or m["joined"]) < old],
                "free_bytes": self.free_bytes(), "settings": settings, "last_cleanup": self._meta("last_cleanup")}

    def cleanup(self) -> dict:
        """§13.4: superseded packages (every recipient has them, or too old), old envelopes, expired codes,
        rows without their file and files without their row. Members are never removed by themselves."""
        now, keep = self.clock(), self.settings()["keep_days"] * 86400
        removed = {"packages": 0, "boxed": 0, "bytes": 0}
        with self._write() as db:
            ids = [r["id"] for r in db.execute(
                "SELECT p.id FROM packages p WHERE "
                "p.seq < (SELECT MAX(seq) FROM packages f WHERE f.sender=p.sender AND f.share=p.share AND f.full=1) "
                "AND (p.at < ? OR NOT EXISTS(SELECT 1 FROM package_to t WHERE t.package=p.id AND t.fetched IS NULL))",
                (now - keep,))]
            ids += [r["id"] for r in db.execute("SELECT id, sha FROM packages")
                    if r["id"] not in ids and not self.blob_path(r["sha"]).is_file()]
            ids += [r["id"] for r in db.execute("SELECT id FROM packages WHERE id NOT IN (SELECT package FROM package_to)")
                    if r["id"] not in ids]
            for number in ids:
                removed["bytes"] += db.execute("SELECT size FROM packages WHERE id=?", (number,)).fetchone()[0]
            shas = self._drop_packages(db, ids)
            removed["packages"] = len(ids)
            row = db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM box WHERE at<?", (now - keep,)).fetchone()
            removed["boxed"], removed["bytes"] = row[0], removed["bytes"] + row[1]
            db.execute("DELETE FROM box WHERE at<?", (now - keep,))
            db.execute("DELETE FROM invites WHERE expires<?", (now,))
            db.execute("INSERT OR REPLACE INTO meta VALUES('last_cleanup',?)", (json.dumps(now),))
        self._drop_blobs(shas)
        self._drop_orphans()
        if removed["packages"] or removed["boxed"]:
            self.log("", "cleanup", removed["bytes"])
        return removed

    def _drop_orphans(self) -> None:
        """Files left by a cut upload or a deletion that could not happen, once they are old."""
        with self._db() as db:
            known = {r[0] for r in db.execute("SELECT sha FROM packages")}
        old = time.time() - ORPHAN_AGE  # file times are the machine's own
        for path in (self.folder / BLOBS).glob("*/*"):
            with contextlib.suppress(OSError):
                if path.name not in known and path.stat().st_mtime < old:
                    path.unlink()

    # --- backup, restore, removal -----------------------------------------------------------------------

    def backup_bytes(self) -> bytes:
        """A zip of the database (sqlite's backup API), `identity.json` and `admin.json`; blobs are left out."""
        with tempfile.TemporaryDirectory(dir=self.folder) as where:
            copy = Path(where) / DB
            with self._db() as source, contextlib.closing(sqlite3.connect(copy)) as target:
                source.backup(target)
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.write(copy, DB)
                for name in (IDENTITY, ADMIN):
                    archive.write(self.folder / name, name)
        self.log("", "backup", len(out.getvalue()))
        return out.getvalue()

    def restore(self, source) -> dict:
        """Replace the database and identity with a backup's (path or file object); returns the backup's
        `admin.json` record for `hub_admin` to apply. The caller has stopped the listener. Packages are not
        in a backup: their rows are dropped and the senders upload again."""
        with self.serve_lock(), tempfile.TemporaryDirectory(dir=self.folder) as where:
            found = read_backup(source, Path(where))
            for name in (DB, IDENTITY):
                osdep.replace(Path(where) / name, self.folder / name)
            with contextlib.suppress(OSError):
                (self.folder / (DB + "-journal")).unlink()
            shutil.rmtree(self.folder / BLOBS, ignore_errors=True)
            with self._write() as db:
                db.execute("DELETE FROM package_to")
                db.execute("DELETE FROM packages")
                db.execute("DELETE FROM meta WHERE key IN ('listening','intent')")
        self.log("", "restore")
        return found

    def delete_data(self) -> None:
        """Every file of a hub in this folder, and the folder when nothing else is in it."""
        with self.serve_lock():
            shutil.rmtree(self.folder / BLOBS, ignore_errors=True)
            for name in FILES:
                if name != LOCK:
                    with contextlib.suppress(FileNotFoundError):
                        (self.folder / name).unlink()
        with contextlib.suppress(OSError):
            (self.folder / LOCK).unlink()
        with contextlib.suppress(OSError):
            self.folder.rmdir()


def read_backup(source, where: Path) -> dict:
    """Unpack a backup into `where` after checking all of it; returns its admin record."""
    bad = HubError("bad_archive", "중계 서버 백업 파일이 아니거나 손상되었습니다.")
    try:
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            if sorted(i.filename for i in infos) != sorted((DB, IDENTITY, ADMIN)) \
                    or sum(i.file_size for i in infos) > BACKUP_MOST:
                raise bad
            for info in infos:
                (where / info.filename).write_bytes(archive.read(info))  # names checked above
        identity = json.loads((where / IDENTITY).read_text("utf-8"))
        admin = json.loads((where / ADMIN).read_text("utf-8"))
        with contextlib.closing(sqlite3.connect(where / DB)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            sound = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except (zipfile.BadZipFile, OSError, ValueError, RecursionError, sqlite3.DatabaseError, KeyError,
            NotImplementedError, RuntimeError):
        raise bad from None
    if not sound or not {"meta", "members", "packages", "package_to", "box", "invites"} <= tables \
            or not peer_tls.well_formed(identity) or not isinstance(admin, dict):
        raise bad
    return admin
