"""This account's side of 내 구독 and 내 작업 공유 (design agent §3, §6.2-§6.6): identity, settings, paired PCs,
invites, pairing requests and the audit log. All of it lives in the account folder.

`peer.json` and `peers.json` are preferences (in the settings backup, cleared on another PC); the folder `peer/`
(identity, invites, pending, send queue) is a secret of this PC and never goes into a backup or an export.

`cryptography` is imported only inside functions: without it askdb still starts and the screen says why
(`available`), and nothing listens.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import secrets
import socket
import threading
import time
from pathlib import Path

from . import account, ports

FOLDER = "peer"
SETTINGS_FILE, PEERS_FILE, AUDIT_FILE = "peer.json", "peers.json", "peer-audit.jsonl"
NAME_MOST = 40
INVITE_HOURS = (1, 24, 168)
INVITE_FAILS, INVITE_MOST = 5, 20
PENDING_MOST = 10
PENDING_KEEP = {"waiting": 7 * 86400, "approved": 30 * 86400, "refused": 7 * 86400}
QUEUE_MOST = 200
AUDIT_MAX, AUDIT_FILES = 5_000_000, 3
AUDIT_FIELDS = ("project", "peer", "name", "action", "share", "title", "bytes", "code", "sha", "count", "address")
NO_CRYPTO = ("이 askdb에는 암호화에 쓸 라이브러리(cryptography)가 없어 다른 PC와 연결할 수 없습니다. "
             "암호화 없이는 열지 않습니다.")

# The text a person agrees to before anything listens; raising the version voids earlier consents.
CONSENT_VERSION = 1
CONSENT_TEXT = [
    "켜면 내가 고른 묶음의 위키 노트·그림·보고서를, 승인한 같은 네트워크의 다른 PC가 가져갈 수 있습니다.",
    "구독(2단계) 이상으로 허용한 내용은 상대 PC에 사본이 남습니다. 권한을 거두어도 이미 가져간 사본은 되돌릴 수 없습니다.",
    "알 수 있는 모양의 비밀값은 가리고 보내지만, 모양을 알 수 없는 비밀값과 그림 속 내용은 가릴 수 없습니다. "
    "보내기 전에 미리보기로 확인하세요.",
    "상대 PC는 같은 네트워크에서 이 PC의 주소로 연결합니다. 이 PC가 켜져 있고 askdb가 실행 중일 때만 가져갈 수 있습니다.",
    "방화벽이 막으면 상대가 연결할 수 없습니다. askdb는 방화벽 설정을 바꾸지 않고, 필요한 명령을 보여 주기만 합니다.",
]

_lock = threading.RLock()


def available() -> tuple[bool, str | None]:
    try:
        from . import peer_tls  # noqa: F401
    except ImportError:
        return False, NO_CRYPTO
    return True, None


def folder() -> Path:
    return account.folder() / FOLDER


def _read(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return default
    return data if isinstance(data, dict) else default


def _write(path: Path, data: dict) -> None:
    account.write_private(path, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def _secure_folder() -> Path:
    where = folder()
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(where, 0o700)
    return where


# --- identity --------------------------------------------------------------------------------------

def identity_path() -> Path:
    return folder() / "identity.json"


def cert_paths() -> tuple[Path, Path]:
    return folder() / "tls-cert.pem", folder() / "tls-key.pem"


def identity(create: bool = False) -> dict | None:
    """This PC's keys; made on first use when `create`. A damaged file is never overwritten on its own."""
    from . import peer_tls

    with _lock:
        path = identity_path()
        found = _read(path, {}) if path.is_file() else None
        if found is not None and not peer_tls.well_formed(found):
            raise ValueError("이 PC의 연결용 키 파일(peer/identity.json)이 손상되었습니다. 지우면 새로 만들고, 다시 짝지어야 합니다.")
        if found is None:
            if not create:
                return None
            _secure_folder()
            found = peer_tls.new_identity()
            _write(path, found)
        for file, key in zip(cert_paths(), ("tls_cert", "tls_key")):
            data = found[key].encode("ascii")
            if not (file.is_file() and file.read_bytes() == data):
                _secure_folder()
                account.write_private(file, data)
        return found


# --- settings (peer.json) ---------------------------------------------------------------------------

def default_name() -> str:
    name = "".join(c for c in socket.gethostname().split(".")[0] if c.isprintable()).strip()
    return name[:NAME_MOST] or "내 PC"


def clean_name(text, fallback: str | None = None) -> str:
    """A PC's display name as given: printable, one line, cut; `fallback` or ValueError when empty."""
    name = " ".join("".join(c for c in str(text or "") if c.isprintable()).split())[:NAME_MOST]
    if name:
        return name
    if fallback is not None:
        return fallback
    raise ValueError("이름을 적어 주세요.")


def settings() -> dict:
    """A damaged or missing file means off."""
    data = _read(account.folder() / SETTINGS_FILE, {})
    port = data.get("port")
    consent = data.get("consent")
    return {"on": data.get("on") is True,
            "address": data["address"] if isinstance(data.get("address"), str) else None,
            "port": port if ports.valid(port) else ports.PEER,
            "name": clean_name(data.get("name"), default_name()),
            "consent": consent if isinstance(consent, dict) and type(consent.get("text")) is int else None,
            "hubs": data["hubs"] if isinstance(data.get("hubs"), list) else []}


def save_settings(changes: dict) -> dict:
    with _lock:
        conf = {**settings(), **changes}
        _write(account.folder() / SETTINGS_FILE, conf)
        return conf


def consent_current(conf: dict) -> bool:
    return bool(conf.get("consent")) and conf["consent"]["text"] == CONSENT_VERSION


def consent_record() -> dict:
    return {"text": CONSENT_VERSION, "at": account.now()}


# --- paired PCs (peers.json) --------------------------------------------------------------------------

def all_peers() -> list[dict]:
    items = _read(account.folder() / PEERS_FILE, {}).get("peers")
    return [p for p in items if isinstance(p, dict) and isinstance(p.get("id"), str)] \
        if isinstance(items, list) else []


def active_peers() -> list[dict]:
    return [p for p in all_peers() if p.get("state") == "active"]


def get_peer(peer: str) -> dict | None:
    return next((p for p in all_peers() if p["id"] == peer), None)


def _save_peers(items: list[dict]) -> None:
    _write(account.folder() / PEERS_FILE, {"version": 1, "peers": items})


def save_peer(record: dict) -> dict:
    """Add a paired PC, or update the record of the same id (a PC that both shares and subscribes)."""
    with _lock:
        items = all_peers()
        old = next((p for p in items if p["id"] == record["id"]), None)
        merged = {**(old or {}), **record}
        _save_peers([merged if p["id"] == record["id"] else p for p in items] if old else [*items, merged])
        return merged


def update_peer(peer: str, **fields) -> dict | None:
    with _lock:
        if get_peer(peer) is None:
            return None
        return save_peer({"id": peer, **fields})


# --- invites (peer/invites.json) ----------------------------------------------------------------------

def _invites(now: float) -> list[dict]:
    items = _read(folder() / "invites.json", {}).get("invites")
    return [i for i in items or [] if isinstance(i, dict) and type(i.get("expires")) in (int, float)
            and i["expires"] > now]


def _save_invites(items: list[dict]) -> None:
    _secure_folder()
    _write(folder() / "invites.json", {"version": 1, "invites": items})


def invites(now: float | None = None) -> list[dict]:
    """Open invites (expired ones are gone; used ones stay until they expire, shown as used)."""
    return _invites(time.time() if now is None else now)


def create_invite(hours: int, port: int, host: str, ips: list[str], now: float | None = None) -> tuple[dict, str]:
    """(record, code). The secret is kept (0600) because the proof's HMAC needs it."""
    from . import peer_tls, peer_wire

    if hours not in INVITE_HOURS:
        raise ValueError("초대 코드의 기한은 1시간, 1일, 7일 중 하나입니다.")
    now = time.time() if now is None else now
    with _lock:
        items = _invites(now)
        if len(items) >= INVITE_MOST:
            raise ValueError(f"초대 코드는 한 번에 {INVITE_MOST}개까지입니다. 쓰지 않는 코드를 지우세요.")
        ident = identity(create=True)
        found, code = peer_wire.make_invite(peer_tls.cert_sha256(ident), port, host, ips, int(now) + hours * 3600)
        record = {"id": found.invite, "secret": base64.b64encode(found.secret).decode("ascii"),
                  "expires": found.expires, "fails": 0, "used": False}
        _save_invites([*items, record])
        return record, code


def open_invite(invite: str, now: float) -> dict | None:
    """The invite that may still pair: unused, unexpired, fewer than the allowed wrong proofs."""
    return next((i for i in _invites(now) if i.get("id") == invite and not i.get("used")
                 and i.get("fails", 0) < INVITE_FAILS), None)


def invite_secret(record: dict) -> bytes:
    return base64.b64decode(record["secret"])


def invite_failed(invite: str, now: float) -> None:
    with _lock:
        items = _invites(now)
        for item in items:
            if item.get("id") == invite:
                item["fails"] = item.get("fails", 0) + 1
        _save_invites(items)


def delete_invite(invite: str, now: float | None = None) -> bool:
    with _lock:
        items = _invites(time.time() if now is None else now)
        kept = [i for i in items if i.get("id") != invite]
        _save_invites(kept)
        return len(kept) != len(items)


# --- pairing requests waiting for the person (peer/pending.json) ----------------------------------------

def _pending(now: float) -> list[dict]:
    items = _read(folder() / "pending.json", {}).get("requests")
    return [r for r in items or [] if isinstance(r, dict) and r.get("state") in PENDING_KEEP
            and now - r.get("at", 0) < PENDING_KEEP[r["state"]]]


def _save_pending(items: list[dict]) -> None:
    _secure_folder()
    _write(folder() / "pending.json", {"version": 1, "requests": items})


def pending(now: float | None = None) -> list[dict]:
    """The requests that wait for 승인 or 거절."""
    return [r for r in _pending(time.time() if now is None else now) if r["state"] == "waiting"]


def add_request(record: dict, now: float) -> dict:
    """A pairing request that came through a hub (no invite); `Full` when ten wait."""
    with _lock:
        items = _pending(now)
        if len([r for r in items if r["state"] == "waiting"]) >= PENDING_MOST:
            raise Full
        record = {**record, "id": "w" + secrets.token_hex(6), "invite": "", "at": now, "state": "waiting"}
        _save_pending([*[r for r in items if r.get("peer") != record.get("peer")], record])
        return record


def untold(hub: str, now: float) -> list[dict]:
    """Decided requests of this hub whose sender has not been told."""
    return [r for r in _pending(now) if r.get("via_hub") == hub and r["state"] != "waiting" and not r.get("told")]


def told(rid: str, now: float) -> None:
    with _lock:
        items = _pending(now)
        for item in items:
            if item["id"] == rid:
                item["told"] = True
        _save_pending(items)


def pending_for_invite(invite: str, peer: str, now: float) -> dict | None:
    """A request of any state: the other PC polls it."""
    return next((r for r in _pending(now) if r.get("invite") == invite and r.get("peer") == peer), None)


class Full(Exception):
    """Ten requests already wait."""


def add_pending(invite: str, record: dict, now: float) -> dict:
    """Store a pairing request and use the invite up, in one step; `Full` when ten wait, KeyError when the
    invite can no longer pair."""
    with _lock:
        items = _pending(now)
        if len([r for r in items if r["state"] == "waiting"]) >= PENDING_MOST:
            raise Full
        books = _invites(now)
        found = next((i for i in books if i.get("id") == invite and not i.get("used")
                      and i.get("fails", 0) < INVITE_FAILS), None)
        if found is None:
            raise KeyError(invite)
        found["used"] = True
        record = {**record, "id": "w" + secrets.token_hex(6), "invite": invite, "at": now, "state": "waiting"}
        _save_invites(books)
        _save_pending([*[r for r in items if r.get("peer") != record.get("peer")], record])
        return record


def waiting_request(rid: str, now: float | None = None) -> dict | None:
    return next((r for r in pending(now) if r["id"] == rid), None)


def decide(rid: str, state: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        items = _pending(now)
        for item in items:
            if item["id"] == rid:
                item.update(state=state, at=now)
        _save_pending(items)


# --- sends that wait for the sync worker (peer/queue.json) ---------------------------------------------

def queued() -> list[dict]:
    items = _read(folder() / "queue.json", {}).get("sends")
    return items if isinstance(items, list) else []


def take_queue() -> list[dict]:
    """The queued sends, removed from the queue (the sync worker moves them into its outbox)."""
    with _lock:
        found = [i for i in queued() if isinstance(i, dict) and isinstance(i.get("return"), dict)]
        if queued():
            _write(folder() / "queue.json", {"version": 1, "sends": []})
    return found


def queue_bye(record: dict, now: float | None = None) -> bool:
    """Queue `POST /p1/bye` to a PC that has a listener of its own (`return`); False when it has none (it
    learns of the end from its next pull: 401)."""
    back = record.get("return")
    if not isinstance(back, dict) or not back.get("port"):
        return False
    with _lock:
        item = {"key": secrets.token_hex(16), "at": time.time() if now is None else now, "method": "POST",
                "path": "/p1/bye", "body": {}, "peer": record["id"], "name": record.get("name"),
                "cert_sha256": record.get("cert_sha256"), "public_key": record.get("public_key"), "return": back}
        _secure_folder()
        _write(folder() / "queue.json", {"version": 1, "sends": [*queued(), item][-QUEUE_MOST:]})
    return True


# --- the audit log (§6.6) -----------------------------------------------------------------------------

def audit_path() -> Path:
    return account.folder() / AUDIT_FILE


def audit(action: str, **fields) -> None:
    """One JSON line: time, who, what; never content or a key. Rotated at 5 MB, three files kept."""
    line = {"at": account.now(), "action": action}
    line.update({k: v for k, v in fields.items() if k in AUDIT_FIELDS and v not in (None, "")})
    text = (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8", "replace")
    with _lock, contextlib.suppress(OSError):
        path = audit_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size + len(text) > AUDIT_MAX:
            for number in range(AUDIT_FILES - 1, 0, -1):
                older = path.with_name(f"{path.name}.{number}")
                newer = path if number == 1 else path.with_name(f"{path.name}.{number - 1}")
                if newer.exists():
                    os.replace(newer, older)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as out:
            out.write(text)


def audit_lines(project: str | None = None, peer: str | None = None, most: int = 200) -> list[dict]:
    """Newest first. With `project`: that project's lines and those of no project (pairing)."""
    out = []
    path = audit_path()
    for file in (path, *(path.with_name(f"{path.name}.{n}") for n in range(1, AUDIT_FILES))):
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for row in reversed(text.splitlines()):
            try:
                line = json.loads(row)
            except ValueError:
                continue
            if not isinstance(line, dict) or (project is not None and line.get("project") not in (None, project)) \
                    or (peer is not None and line.get("peer") != peer):
                continue
            out.append(line)
            if len(out) >= most:
                return out
    return out
