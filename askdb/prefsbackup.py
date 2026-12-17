"""The settings backup: the account folder's preferences in one zip, apart from any project backup.

In it (`account.FILES` of kind "settings"): `settings.json` (AI connections, default models, consents,
the tests, the paths of the programs, the proxy), `location.json`, `ui.json`, `share.json`,
`app-wider.json`, `desktop.json`. Not in it: `app-usage.json` (counters askdb keeps), logs, and the
values of `vault.json` (API keys). Those go in only when the person ticks 비밀 저장소 포함 and gives a
passphrase: then `vault.enc` holds the file encrypted with AES-256-GCM under a key from scrypt
(hashlib's, the standard library) and that passphrase (`cryptography`, which askdb already depends
on through `mcp`). Nothing else is encrypted: the rest holds no secret.

Restoring (`preview`, then `restore`):
- the archive is checked first: its own format, its schema, and the askdb version that made it (one
  from a newer askdb is refused); each member is a known name of a bounded size;
- on the PC that made it (`machine()`), everything comes back as it was;
- on another PC the consents are cleared, so the person agrees again there: the consent of each app
  connection, its environment consent, the direct connection's consent, the wider-use switches, the
  connection tests and the "use anyway" marks. The share address (this PC's own) is cleared too, the
  PC-to-PC switch and consent are cleared, and the paired PCs are dropped (the identity key is not here);
- a program path (Claude Code and the others) that is not a file on this PC is cleared, on any PC;
- the storage location (`location.json`) is applied only when the person says so (`apply_location`):
  the paths are shown first. Otherwise this PC's own stays;
- a copy of what is replaced is written first (`settings.before-restore-<time>.json`, 0600), then
  every file is written to a temporary name and all are put in place together; if one fails, those
  already replaced are put back from that copy.
"""
from __future__ import annotations

import base64
import contextlib
import getpass
import hashlib
import io
import json
import os
import platform
import re
import zipfile
from pathlib import Path

from . import __version__, account, osdep

FORMAT = "askdb-settings"
SCHEMA = 1
MANIFEST = "askdb-settings.json"
VAULT = "vault.enc"
FILE_NAME = re.compile(r"askdb-settings-(\d{8}-\d{6})(?:-\d+)?\.zip")
IN_ARCHIVE = tuple(name for name, (_, kind) in account.FILES.items() if kind == "settings")
MEMBER_MAX = 2 * 1024 * 1024
TOTAL_MAX = 16 * 1024 * 1024
MIN_PASSPHRASE = 8
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
AAD = b"askdb-settings-vault/1"
LEFT_OUT = ["app-usage.json (사용 횟수 기록)", "share-log.jsonl, app.log, peer-audit.jsonl (기록)", "migration.json",
            "peer/ (이 PC의 연결용 키와 초대)"]


class ArchiveError(RuntimeError):
    """Its message is for the person."""


def machine() -> str:
    """This PC and account, without naming them: a digest of the computer's name, the account and its
    home folder. A restore compares it with the archive's."""
    try:
        user = getpass.getuser()
    except Exception:  # no account name in the environment
        user = ""
    text = f"{platform.node()}|{user}|{Path.home()}|{osdep.family()}"
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]


def _version(text) -> tuple[int, ...]:
    parts = re.findall(r"\d+", str(text or ""))[:3]
    return tuple(int(part) for part in parts) or (0,)


def crypto_available() -> bool:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
    except ImportError:
        return False
    return hasattr(hashlib, "scrypt")


def _key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=128 * 1024 * 1024)


def encrypt_vault(data: bytes, passphrase: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt, nonce = os.urandom(16), os.urandom(12)
    sealed = AESGCM(_key(passphrase, salt, **SCRYPT)).encrypt(nonce, data, AAD)
    b64 = lambda raw: base64.b64encode(raw).decode("ascii")  # noqa: E731
    return json.dumps({"kdf": "scrypt", **SCRYPT, "aead": "AES-256-GCM", "salt": b64(salt), "nonce": b64(nonce),
                       "data": b64(sealed)}).encode("utf-8")


def decrypt_vault(blob: bytes, passphrase: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        box = json.loads(blob.decode("utf-8"))
        if box.get("kdf") != "scrypt" or box.get("aead") != "AES-256-GCM":
            raise ValueError
        n, r, p = (int(box[name]) for name in ("n", "r", "p"))
        if not (2 ** 10 <= n <= 2 ** 20 and 1 <= r <= 16 and 1 <= p <= 4):
            raise ValueError
        salt, nonce, sealed = (base64.b64decode(box[name]) for name in ("salt", "nonce", "data"))
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise ArchiveError("비밀 저장소 부분이 깨졌습니다.") from None
    try:
        key = _key(passphrase, salt, n, r, p)
    except (ValueError, MemoryError):  # parameters this PC will not spend the memory on
        raise ArchiveError("비밀 저장소 부분이 깨졌습니다.") from None
    try:
        return AESGCM(key).decrypt(nonce, sealed, AAD)
    except (InvalidTag, ValueError):
        raise ArchiveError("암호가 맞지 않습니다. 비밀 저장소를 복원하지 않았습니다.") from None


# --- making one -----------------------------------------------------------------------------------

def _current(name: str) -> bytes | None:
    with contextlib.suppress(FileNotFoundError):
        return (account.folder() / name).read_bytes()
    return None


def build(include_vault: bool = False, passphrase: str | None = None) -> tuple[bytes, dict]:
    """(zip bytes, manifest)."""
    files: dict[str, bytes] = {}
    for name in IN_ARCHIVE:
        data = _current(name)
        if data is None:
            continue
        try:
            json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ArchiveError(f"{name} 을(를) 읽을 수 없어 설정 백업을 만들지 않았습니다. 파일을 확인하세요.") from None
        files[name] = data
    vault = None
    if include_vault:
        if not crypto_available():
            raise ArchiveError("이 askdb에는 암호화에 쓸 라이브러리가 없어 비밀 저장소를 넣을 수 없습니다. 비밀 저장소 없이 만드세요.")
        if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE:
            raise ArchiveError(f"비밀 저장소를 넣으려면 {MIN_PASSPHRASE}자 이상의 암호가 필요합니다.")
        raw = _current("vault.json")
        if raw is not None:
            vault = encrypt_vault(raw, passphrase)
    manifest = {
        "format": FORMAT, "schema": SCHEMA, "app_version": __version__, "created_at": account.now(),
        "machine": machine(), "platform": osdep.family(),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "vault": "encrypted" if vault is not None else ("empty" if include_vault else "left_out"),
        "left_out": [*LEFT_OUT, *([] if vault is not None else ["vault.json (API 키)"])],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        for name, data in files.items():
            out.writestr(f"files/{name}", data)
        if vault is not None:
            out.writestr(VAULT, vault)
    return buffer.getvalue(), manifest


def create(folder: Path, include_vault: bool = False, passphrase: str | None = None) -> Path:
    """Write `askdb-settings-<time>.zip` into `folder` (0600) and return its path."""
    data, _ = build(include_vault, passphrase)
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = f"askdb-settings-{account.stamp()}"
    target, number = folder / f"{base}.zip", 1
    while target.exists():
        number += 1
        target = folder / f"{base}-{number}.zip"
    account.write_private(target, data)
    return target


def listing(folders: list[Path]) -> list[dict]:
    found = []
    for folder in folders:
        with contextlib.suppress(OSError):
            for entry in os.scandir(folder):
                if FILE_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    found.append({"file": entry.name, "folder": str(folder), "bytes": info.st_size,
                                  "created_at": _stamp_iso(FILE_NAME.fullmatch(entry.name)[1])})
    found.sort(key=lambda item: item["file"], reverse=True)
    return found[:200]


def _stamp_iso(text: str) -> str:
    return f"{text[0:4]}-{text[4:6]}-{text[6:8]}T{text[9:11]}:{text[11:13]}:{text[13:15]}"


# --- reading one ----------------------------------------------------------------------------------

def read(path: Path) -> tuple[dict, dict[str, bytes], bytes | None]:
    """(manifest, files, vault blob). ArchiveError for anything that is not a settings backup this askdb
    can restore."""
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise ArchiveError("설정 백업 파일(zip)을 열 수 없습니다.") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > 20 or sum(info.file_size for info in infos) > TOTAL_MAX:
            raise ArchiveError("설정 백업이 아닙니다 (파일이 너무 많거나 큽니다).")
        names = {info.filename: info for info in infos}
        if MANIFEST not in names:
            raise ArchiveError("설정 백업이 아닙니다 (askdb-settings.json 이 없습니다). 프로젝트 백업은 프로젝트 복원에서 엽니다.")
        allowed = {MANIFEST, VAULT, *(f"files/{name}" for name in IN_ARCHIVE)}
        strange = [name for name in names if name not in allowed]
        if strange:
            raise ArchiveError(f"설정 백업에 알 수 없는 항목이 있습니다: {', '.join(strange)[:200]}")
        if any(info.file_size > MEMBER_MAX for info in infos):
            raise ArchiveError("설정 백업의 항목이 너무 큽니다.")
        try:
            manifest = json.loads(archive.read(MANIFEST).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, zipfile.BadZipFile):
            raise ArchiveError("설정 백업의 설명 파일이 깨졌습니다.") from None
        check_manifest(manifest)
        files = {}
        for name in IN_ARCHIVE:
            if f"files/{name}" in names:
                data = archive.read(f"files/{name}")
                expected = (manifest.get("files") or {}).get(name)
                if expected != hashlib.sha256(data).hexdigest():
                    raise ArchiveError(f"설정 백업의 {name} 이(가) 깨졌습니다.")
                try:
                    parsed = json.loads(data.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise ArchiveError(f"설정 백업의 {name} 을(를) 읽을 수 없습니다.") from None
                if not isinstance(parsed, dict):
                    raise ArchiveError(f"설정 백업의 {name} 형식이 잘못됐습니다.")
                files[name] = data
        missing = [name for name in (manifest.get("files") or {}) if name not in files]
        if missing:
            raise ArchiveError(f"설정 백업에 빠진 파일이 있습니다: {', '.join(missing)}")
        vault = archive.read(VAULT) if VAULT in names else None
    return manifest, files, vault


def check_manifest(manifest) -> None:
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ArchiveError("askdb 설정 백업이 아닙니다.")
    schema = manifest.get("schema")
    if type(schema) is not int or schema < 1:
        raise ArchiveError("설정 백업의 형식 번호가 잘못됐습니다.")
    made_by = manifest.get("app_version")
    if schema > SCHEMA or _version(made_by) > _version(__version__):
        raise ArchiveError(f"더 새 askdb({made_by})에서 만든 설정 백업입니다. askdb를 {made_by} 이상으로 올린 뒤 복원하세요. "
                           f"지금 askdb는 {__version__}입니다.")
    if not isinstance(manifest.get("files"), dict):
        raise ArchiveError("설정 백업의 파일 목록이 잘못됐습니다.")


# --- what a restore would write -------------------------------------------------------------------

def _runnable(path) -> bool:
    return isinstance(path, str) and os.path.isabs(path) and os.path.isfile(path)


def plan(manifest: dict, files: dict[str, bytes], apply_location: bool) -> tuple[dict[str, bytes], dict]:
    """(what to write, notes). Applies the rules of the module's doc: consents on another PC, program
    paths, the storage location."""
    from . import apps

    same = manifest.get("machine") == machine()
    notes: dict = {"same_pc": same, "cleared": [], "paths_cleared": [], "location": None, "kept_here": []}
    out: dict[str, bytes] = {}
    for name, data in files.items():
        value = json.loads(data.decode("utf-8"))
        if name == "settings.json":
            for adapter in apps.ADAPTERS:
                section = value.get(adapter)
                if not isinstance(section, dict):
                    continue
                if not same:
                    for field, word in (("consent", "앱 연결 동의"), ("env", "환경 변수 동의")):
                        if section.get(field):
                            section[field] = None
                            notes["cleared"].append(f"{adapter}: {word}")
                if section.get("bin") and not _runnable(section["bin"]):
                    notes["paths_cleared"].append({"connection": adapter, "path": section["bin"]})
                    section["bin"], section["found"] = None, None
            direct = value.get("direct")
            if not same and isinstance(direct, dict) and direct.get("consent"):
                direct["consent"] = None
                notes["cleared"].append("direct: 직접 연결 동의")
            api = value.get("claude_api")
            if not same and isinstance(api, dict) and api.get("consent"):
                api.pop("consent", None)
                notes["cleared"].append("claude_api: Claude API 전송 동의")
            if not same:
                if value.get("proofs"):
                    value["proofs"] = []
                    notes["cleared"].append("연결 테스트 기록")
                if value.get("proof_override"):
                    value["proof_override"] = {}
                    notes["cleared"].append("확인 실패에도 쓰기 표시")
        elif name == "app-wider.json" and not same:
            for app, section in list(value.items()):
                features = section.get("features") if isinstance(section, dict) else None
                if isinstance(features, dict) and any(isinstance(f, dict) and f.get("on") for f in features.values()):
                    section["features"] = {}
                    notes["cleared"].append(f"{app}: 더 넓게 쓰기 동의")
        elif name == "share.json" and not same:
            if value.get("address") or value.get("enabled"):
                value["address"], value["enabled"] = None, False
                notes["cleared"].append("공유: 이 PC의 주소 (다른 PC의 것이라 끕니다)")
        elif name == "peer.json" and not same:
            if value.get("consent") or value.get("on") or value.get("address"):
                value["consent"], value["on"], value["address"] = None, False, None
                notes["cleared"].append("다른 PC와 연결: 동의와 주소 (이 PC에서 다시 켜야 합니다)")
        elif name == "peers.json" and not same:
            if value.get("peers"):
                value["peers"] = []
                notes["cleared"].append("다른 PC와 연결: 짝지은 PC (키가 이 PC에 없어 다시 짝지어야 합니다)")
        elif name == "location.json":
            here = _json(_current(name)) or {}
            notes["location"] = {"archive": value.get("workspace"), "here": here.get("workspace"),
                                 "archive_backup": (value.get("backup") or {}).get("folder")
                                 if isinstance(value.get("backup"), dict) else None,
                                 "applied": apply_location}
            if not apply_location:
                notes["kept_here"].append("location.json")
                continue
            value = {**here, **{key: value[key] for key in ("workspace", "workspace_id", "set_at", "recent", "backup")
                                if key in value}, "version": value.get("version", 1)}
            value.pop("move", None)  # a move of the PC that made the archive is not one of this PC's
            value.pop("previous", None)
            if here.get("previous"):
                value["previous"] = here["previous"]
        out[name] = (json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") if value != json.loads(data)
                     else data)
    return out, notes


def _json(data: bytes | None):
    if data is None:
        return None
    with contextlib.suppress(ValueError, UnicodeDecodeError):
        return json.loads(data.decode("utf-8"))
    return None


def _flat(value, prefix: str = "", depth: int = 0) -> dict:
    if isinstance(value, dict) and depth < 2:
        out = {}
        for key, item in value.items():
            out.update(_flat(item, f"{prefix}{key}.", depth + 1))
        return out or {prefix.rstrip("."): "{}"}
    return {prefix.rstrip("."): json.dumps(value, sort_keys=True, ensure_ascii=False)}


def diff(name: str, new: bytes) -> dict:
    """Which keys a file's restore adds, changes or removes; never their values."""
    old = _json(_current(name))
    new_value = _json(new)
    if old is None:
        return {"name": name, "holds": account.FILES[name][0], "state": "new", "added": [], "changed": [], "removed": []}
    a, b = _flat(old), _flat(new_value)
    added = sorted(key for key in b if key not in a)
    removed = sorted(key for key in a if key not in b)
    changed = sorted(key for key in b if key in a and a[key] != b[key])
    state = "same" if not (added or removed or changed) else "changed"
    return {"name": name, "holds": account.FILES[name][0], "state": state, "added": added[:50],
            "changed": changed[:50], "removed": removed[:50]}


def _validate(writes: dict[str, bytes]) -> None:
    from . import backends

    if "settings.json" in writes:
        try:
            backends.validate(json.loads(writes["settings.json"].decode("utf-8")))
        except ValueError as exc:
            raise ArchiveError(f"설정 백업의 settings.json 을 이 askdb가 받아들이지 않습니다: {exc}") from None
    if "ui.json" in writes:
        try:
            account.check_ui((json.loads(writes["ui.json"].decode("utf-8")) or {}).get("prefs", {}))
        except (ValueError, AttributeError) as exc:
            raise ArchiveError(f"설정 백업의 ui.json 형식이 잘못됐습니다: {exc}") from None


def preview(path: Path, apply_location: bool = False) -> dict:
    manifest, files, vault = read(path)
    writes, notes = plan(manifest, files, apply_location)
    _validate(writes)
    return {
        "file": Path(path).name, "created_at": manifest.get("created_at"), "app_version": manifest.get("app_version"),
        "platform": manifest.get("platform"), "same_pc": notes["same_pc"], "vault": manifest.get("vault"),
        "has_vault": vault is not None, "crypto": crypto_available(),
        "changes": [diff(name, data) for name, data in writes.items()],
        "cleared": notes["cleared"], "paths_cleared": notes["paths_cleared"], "location": notes["location"],
        "kept_here": notes["kept_here"], "left_out": manifest.get("left_out", []),
    }


# --- restoring ------------------------------------------------------------------------------------

def restore(path: Path, apply_location: bool = False, passphrase: str | None = None) -> dict:
    """Apply a settings backup; see the module's doc. Returns {"safety", "written", **preview}."""
    manifest, files, vault = read(path)
    writes, notes = plan(manifest, files, apply_location)
    _validate(writes)
    if vault is not None and passphrase:
        if not crypto_available():
            raise ArchiveError("이 askdb에는 복호화에 쓸 라이브러리가 없어 비밀 저장소를 복원할 수 없습니다.")
        plain = decrypt_vault(vault, passphrase)
        try:
            parsed = json.loads(plain.decode("utf-8"))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("items", {}), dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            raise ArchiveError("비밀 저장소 부분의 형식이 잘못됐습니다.") from None
        writes["vault.json"] = plain
    folder = account.ensure_writable()
    shown = preview(path, apply_location)  # what it said before; read again, nothing was written yet
    # 1. A copy of everything that will be replaced, in one file only this account can read. The API keys are
    # never put in a plain copy that stays behind: the old vault is kept in memory for the rollback only.
    raw = {name: _current(name) for name in writes}
    before = {name: _json(data) for name, data in raw.items() if name != "vault.json"}
    safety = folder / f"settings.before-restore-{account.stamp()}.json"
    number = 1
    while safety.exists():
        number += 1
        safety = folder / f"settings.before-restore-{account.stamp()}-{number}.json"
    account.write_private(safety, json.dumps({"format": "askdb-settings-safety", "made_at": account.now(),
                                              "files": before}, ensure_ascii=False, indent=1).encode("utf-8"))
    # 2. Every file to a temporary name first, then all into place.
    temps: dict[str, Path] = {}
    done: list[str] = []
    try:
        for name, data in writes.items():
            temp = folder / f".{name}.restore-{os.getpid()}.tmp"
            handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "wb") as out:
                osdep.make_private(out.fileno())
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            temps[name] = temp
        for name, temp in temps.items():
            osdep.replace(temp, folder / name)
            done.append(name)
        with contextlib.suppress(OSError):
            osdep.fsync_dir(folder)
    except OSError as exc:
        for name in done:  # put back what was replaced
            with contextlib.suppress(OSError):
                if raw[name] is None:
                    (folder / name).unlink()
                else:  # the very bytes it had, a file that was not JSON included
                    account.write_private(folder / name, raw[name])
        raise ArchiveError(f"설정을 복원하지 못했습니다 ({exc.strerror or type(exc).__name__}). 원래 설정 그대로입니다. "
                           f"원래 설정의 사본: {safety}") from None
    finally:
        for temp in temps.values():
            with contextlib.suppress(OSError):
                temp.unlink()
    from . import backends

    backends.forget()
    return {**shown, "safety": str(safety), "written": sorted(writes),
            "vault_restored": "vault.json" in writes, "restart": "location.json" in writes}
