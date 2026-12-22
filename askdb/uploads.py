"""Files added from the browser, kept in bundles: `<project>/uploads/<dir>/<relative path>`.

A bundle is a source of type `files`; sync reads it like a folder. No path from the browser is
joined as it is: it is rebuilt segment by segment inside one bundle. Originals are never served.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fnmatch
import hashlib
import os
import re
import secrets
import shutil
import stat
import time
import unicodedata
import zipfile
from pathlib import Path

from . import extract, ingest, mail, osdep
from .config import Project, slug
from .db import QueryError, run_query

MAX_FILE, MAX_ZIP = 50_000_000, 200_000_000  # as the body rules of web.py
MAX_BUNDLE_FILES, MAX_BUNDLE_BYTES = 5000, 2_000_000_000
MAX_DROP = 2000  # files of one drop; kept by the browser
MIN_FREE = 500_000_000  # free disk that must stay after an upload
MAX_ENTRIES, MAX_UNPACKED, UNZIP_SECONDS = 5000, 500_000_000, 120
MAX_SEGMENTS, MAX_PATH, MAX_STEM = 8, 240, 80

OFFICE = {".xlsx", ".docx", ".pptx", ".hwpx"}
TEXT = ingest.TEXT_EXT | ingest.CSV_EXT | ingest.JSON_EXT
ACCEPTED = TEXT | OFFICE | ingest.MEDIA_EXT | (ingest.PICTURE_EXT - {".heic", ".heif"}) | {".parquet", ".pdf", ".hwp", ".msg", ".eml"}
TEXT_NAMES = {"Dockerfile", "Makefile"}
DEVICES = {"con", "prn", "aux", "nul", *(f"{port}{n}" for port in ("com", "lpt") for n in range(1, 10))}
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIPPED = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

UNSUPPORTED = "지원하지 않는 형식"
SECRET = "비밀값 파일로 보이는 이름은 올릴 수 없습니다"
TOO_LARGE = "파일이 너무 큽니다"
MISMATCH = "내용이 확장자와 다릅니다"


def media_matches(ext: str, head: bytes) -> bool:
    """Whether the first 16 bytes are those of the family of a photo or video extension.
    One rule for the upload and for the media route (design 0.7b §2.2)."""
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == ".bmp":
        return head.startswith(b"BM")
    if ext in (".mp4", ".m4v"):
        return head[4:8] == b"ftyp"
    if ext == ".webm":
        return head.startswith(b"\x1a\x45\xdf\xa3")
    return False


class Refused(Exception):
    """One file (or one zip) that is not stored; str() is the Korean reason."""


class NoSpace(RuntimeError):
    pass


# --- folders ------------------------------------------------------------------------------------

def _linked(path: Path) -> bool:
    return os.path.lexists(path) and osdep.is_link(path)


def _folder(path: Path) -> Path:
    """`path` as a real folder directly inside its parent, made when missing."""
    wrong = f"올린 파일 폴더를 쓸 수 없습니다(링크이거나 폴더가 아님): {path}"
    if _linked(path):
        raise RuntimeError(wrong)
    try:
        path.mkdir(exist_ok=True)
    except FileExistsError:
        raise RuntimeError(wrong) from None
    if path.resolve().parent != path.parent.resolve():
        raise RuntimeError(wrong)
    return path


def _uploads(project: Project) -> Path:
    folder = _folder(project.uploads)
    ignore = folder / ".gitignore"
    if not os.path.lexists(ignore):
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    return folder


def bundle_dir(project: Project, source: dict) -> Path:
    """The folder of a `files` source. project.yaml may come from someone else."""
    folder = str(source.get("dir", ""))
    if not re.fullmatch(r"[\w-]+", folder):
        raise RuntimeError(f"올린 파일 폴더 이름이 올바르지 않습니다: {folder}")
    return _folder(_uploads(project) / folder)


def new_bundle(project: Project, config: dict, name: str | None,
               exclude: list[str] | None = None, include: list[str] | None = None) -> dict:
    """The project.yaml entry of a new bundle, whose empty folder is made here."""
    names = {s["name"] for s in config["sources"]}
    base = slug(name or "files")
    candidate, n = base, 2
    while candidate in names:
        candidate, n = f"{base}_{n}", n + 1
    stem = slug(candidate)[:40]
    if stem in DEVICES:
        stem = f"_{stem}"
    taken = {str(s.get("dir")) for s in config["sources"] if s.get("type") == "files"}
    folder, n = stem, 2
    # A folder left behind by a hand-edited project.yaml must not show up in a new bundle.
    while folder in taken or os.path.lexists(project.uploads / folder):
        folder, n = f"{stem[:36]}_{n}", n + 1
    entry = {"name": candidate, "type": "files", "dir": folder}
    if exclude:
        entry["exclude"] = exclude
    if include:
        entry["include"] = include
    bundle_dir(project, entry)
    return entry


def drop_bundle(project: Project, source: dict) -> None:
    """Delete the bundle's folder; anything that is not a real folder of ours is left alone."""
    folder = str(source.get("dir", ""))
    bundle = project.uploads / folder
    if (re.fullmatch(r"[\w-]+", folder) and not _linked(project.uploads) and not _linked(bundle)
            and bundle.is_dir() and bundle.resolve().parent == project.root / "uploads"):
        osdep.rmtree(bundle)


def _files(bundle: Path) -> dict[str, Path]:
    """Every file of a bundle by its relative path; links are not followed."""
    found = {}
    for folder, dirs, files in os.walk(bundle, followlinks=False):
        dirs[:] = [d for d in dirs if not osdep.is_link(Path(folder) / d)]
        for name in files:
            path = Path(folder) / name
            if not osdep.is_link(path):
                found[path.relative_to(bundle).as_posix()] = path
    return dict(sorted(found.items()))


def usage(project: Project, source: dict) -> dict:
    sizes = [path.stat().st_size for path in _files(bundle_dir(project, source)).values()]
    return {"files": len(sizes), "bytes": sum(sizes)}


# --- names --------------------------------------------------------------------------------------

def _blocked(segment: str) -> bool:
    low = segment.strip().rstrip(". ").lower()
    return low in ingest.SKIP_DIRS or low.startswith(".git")


def _secret(name: str) -> bool:
    low = name.strip().rstrip(". ").lower()
    return low in ingest.BARE_SECRETS or any(fnmatch.fnmatchcase(low, p) for p in ingest.SECRET_FILES)


def _clean(segment: str) -> str:
    # Leading underscores stay: `__init__.py` and `_app.tsx` are ordinary source files.
    name = re.sub(r"[^\w .()\-]+", "_", segment).lstrip(" .").rstrip(" .")
    if len(name) > MAX_STEM:
        suffix = os.path.splitext(name)[1]
        suffix = suffix if len(suffix) <= 16 else ""
        name = name[:MAX_STEM - len(suffix)].rstrip(" .") + suffix
    name = name or "파일"
    return f"_{name}" if name.split(".")[0].rstrip().lower() in DEVICES else name


def clean_path(rel: str) -> list[str]:
    """The segments a browser's relative path is stored under, or `Refused`."""
    text = unicodedata.normalize("NFC", rel).replace("\\", "/")
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in text):
        raise Refused("이름에 제어 문자가 있습니다")
    if len(text) > MAX_PATH:
        raise Refused(f"경로가 {MAX_PATH}자를 넘습니다")
    if text.startswith("/") or re.match(r"[A-Za-z]:", text):
        raise Refused("절대 경로는 올릴 수 없습니다")
    parts = text.split("/")
    if len(parts) > MAX_SEGMENTS:
        raise Refused(f"폴더가 너무 깊습니다 ({MAX_SEGMENTS}단계까지)")
    if any(part in ("", ".", "..") for part in parts):
        raise Refused("올바르지 않은 경로입니다")
    cleaned = [_clean(part) for part in parts]
    if any(map(_blocked, [*parts, *cleaned])):
        raise Refused("올리지 않는 폴더 또는 Git 파일입니다")
    if _secret(parts[-1]) or _secret(cleaned[-1]):
        raise Refused(SECRET)
    if len("/".join(cleaned)) > MAX_PATH:
        raise Refused(f"경로가 {MAX_PATH}자를 넘습니다")
    name = cleaned[-1]
    extension = os.path.splitext(name)[1].lower()
    if extension in mail.ARCHIVES:
        raise Refused(mail.UPLOAD_REASON)
    if extension and extension not in ACCEPTED:
        raise Refused(UNSUPPORTED)
    return cleaned


def _check_content(name: str, path: Path) -> None:
    """A renamed file is refused here, not silently skipped by the next sync."""
    extension = os.path.splitext(name)[1].lower()
    with path.open("rb") as handle:
        head = handle.read(4096)
    if reason := extract.locked(path, extension):
        raise Refused(reason)
    if extension in OFFICE:
        if head.startswith(OLE):
            raise Refused(MISMATCH)
        if not head.startswith(b"PK\x03\x04"):
            raise Refused(MISMATCH)
    elif extension == ".hwp":
        if head.startswith(b"HWP Document File V"):
            raise Refused("HWP 3.x 이하 형식은 지원하지 않습니다")
        if not head.startswith(OLE):
            raise Refused(MISMATCH)
    elif extension == ".msg":
        if not head.startswith(OLE):
            raise Refused(MISMATCH)
    elif extension == ".pdf":
        if b"%PDF-" not in head[:1029]:
            raise Refused(MISMATCH)
    elif extension == ".parquet":
        if not head.startswith(b"PAR1"):
            raise Refused(MISMATCH)
    elif extension in ingest.MEDIA_EXT:
        if not media_matches(extension, head[:16]):
            raise Refused(UNSUPPORTED)
    elif extension in ingest.PICTURE_EXT:
        from . import imgtools

        if not (head.startswith(b"\x1f\x8b") and extension in (".emz", ".wmz")) and imgtools.sniff(head) is None:
            raise Refused(UNSUPPORTED)
    else:
        if head.startswith((*ZIPPED, OLE, b"%PDF", b"MZ", b"\x7fELF")):
            raise Refused(UNSUPPORTED)
        if b"\0" in head and not head.startswith(ingest.UTF16_BOMS):
            raise Refused(UNSUPPORTED)
        if not extension and name not in TEXT_NAMES and not ingest.is_utf8_text(path):
            raise Refused(UNSUPPORTED)


# --- storing ------------------------------------------------------------------------------------

def _need(project: Project, length: int) -> None:
    if shutil.disk_usage(project.uploads).free - length < MIN_FREE:
        raise NoSpace("디스크 여유 공간이 부족합니다.")


class Temp:
    """A new file in `uploads/.tmp`, counted while written, removed when left."""

    def __init__(self, project: Project, limit: int):
        self.path = _folder(_uploads(project) / ".tmp") / secrets.token_hex(16)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        self.handle = os.fdopen(os.open(self.path, flags, 0o600), "wb")
        self.limit, self.size, self.hash = limit, 0, hashlib.sha256()

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > self.limit:
            raise Refused(TOO_LARGE)
        self.hash.update(chunk)
        self.handle.write(chunk)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.handle.close()
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


def receive(project: Project, length: int, limit: int) -> Temp:
    _uploads(project)
    _need(project, length)
    return Temp(project, limit)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _place(bundle: Path, parts: list[str], temp: Temp, totals: list[int]) -> dict:
    """Move a written temp file to its place. `totals` is [files, bytes] of the bundle, kept up."""
    temp.handle.close()
    _check_content(parts[-1], temp.path)
    result = {"path": "/".join(parts), "bytes": temp.size, "duplicate": False, "replaced": False}
    try:
        folder = bundle
        for part in parts[:-1]:
            folder = folder / part
            if os.path.lexists(folder) and (osdep.is_link(folder) or not folder.is_dir()):
                raise Refused("같은 이름의 파일이 있어 폴더를 만들 수 없습니다")
        target = folder / parts[-1]
        old = None
        if os.path.lexists(target):
            if osdep.is_link(target) or not target.is_file():
                raise Refused("같은 이름의 폴더가 있습니다")
            old = target.stat().st_size
            if old == temp.size and _sha(target) == temp.hash.hexdigest():
                return {**result, "duplicate": True}
        files, size = totals[0] + (old is None), totals[1] - (old or 0) + temp.size
        if files > MAX_BUNDLE_FILES:
            raise Refused(f"묶음 하나의 파일은 {MAX_BUNDLE_FILES}개까지입니다")
        if size > MAX_BUNDLE_BYTES:
            raise Refused(f"묶음 하나의 크기는 {MAX_BUNDLE_BYTES / 1e9:g}GB까지입니다")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.parent.resolve().is_relative_to(bundle.resolve()):
            raise Refused("올바르지 않은 경로입니다")
        osdep.replace(temp.path, target)
    except OSError as exc:
        raise Refused(f"저장하지 못했습니다: {exc.strerror}") from None
    totals[:] = files, size
    return {**result, "replaced": old is not None}


def _totals(bundle: Path) -> list[int]:
    files = _files(bundle)
    return [len(files), sum(path.stat().st_size for path in files.values())]


def commit(project: Project, source: dict, parts: list[str], temp: Temp) -> dict:
    """`parts` from `clean_path`."""
    bundle = bundle_dir(project, source)
    return _place(bundle, parts, temp, _totals(bundle))


def store(project: Project, source: dict, rel: str, stream, length: int) -> dict:
    """One file from a binary stream of `length` bytes."""
    parts = clean_path(rel)
    with receive(project, length, MAX_FILE) as temp:
        while chunk := stream.read(1 << 20):
            temp.write(chunk)
        if temp.size != length:
            raise Refused("전송이 중간에 끊겼습니다")
        return commit(project, source, parts, temp)


# --- zip ----------------------------------------------------------------------------------------

def _member_name(info: zipfile.ZipInfo) -> str:
    """Without the UTF-8 flag zipfile reads CP437; macOS writes UTF-8 and Korean Windows CP949."""
    if info.flag_bits & 0x800:
        return info.filename
    for encoding in ("utf-8", "cp949"):
        with contextlib.suppress(UnicodeError):
            return info.filename.encode("cp437").decode(encoding)
    return info.filename


def unpack(project: Project, source: dict, path: Path) -> tuple[list[dict], list[dict]]:
    """(stored, refused) of a zip file. `Refused` when none of it may be unpacked."""
    bundle, end = bundle_dir(project, source), time.monotonic() + UNZIP_SECONDS
    try:
        archive = zipfile.ZipFile(path)
    except Exception:  # a damaged central directory raises several kinds
        raise Refused("zip 파일을 읽을 수 없습니다") from None
    stored: list[dict] = []
    refused: list[dict] = []

    def refuse(name: str, reason: str) -> None:
        refused.append({"path": name[:MAX_PATH], "reason": reason})

    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise Refused(f"압축 파일 안의 항목이 {MAX_ENTRIES}개를 넘습니다")
        if any(info.flag_bits & 1 for info in infos):
            raise Refused(extract.ENCRYPTED)
        declared = sum(info.file_size for info in infos)
        if declared > MAX_UNPACKED:
            raise Refused(f"압축을 풀면 {MAX_UNPACKED // 1_000_000}MB를 넘습니다")
        _need(project, declared)
        members = []
        for info in infos:
            if info.is_dir():
                continue
            name = _member_name(info).replace("\\", "/")
            parts = name.split("/")
            if stat.S_ISLNK(info.external_attr >> 16):
                refuse(name, "링크는 풀지 않습니다")
            elif name.startswith("/") or re.match(r"[A-Za-z]:", name) or ".." in parts:
                refuse(name, "묶음 밖을 가리키는 경로입니다")
            elif parts[0] == "__MACOSX" or parts[-1] == ".DS_Store":
                refuse(name, "macOS 부가 파일")
            else:
                members.append((info, parts))
        tops = {parts[0] for _, parts in members}
        # A folder that may not be uploaded stays in the path, so that its files are refused.
        if len(tops) == 1 and not _blocked(next(iter(tops))) and all(len(p) > 1 for _, p in members):
            members = [(info, parts[1:]) for info, parts in members]
        totals, written = _totals(bundle), 0
        for info, parts in members:
            name = "/".join(parts)
            if time.monotonic() >= end:
                refuse(name, "압축 풀기 시간 초과")
                continue
            try:
                cleaned = clean_path(name)
                if info.file_size > MAX_FILE:
                    raise Refused(TOO_LARGE)
                data = extract.zip_member(archive, info, MAX_FILE)
                written += len(data)
                if len(data) > MAX_FILE or written > MAX_UNPACKED:
                    raise Refused(TOO_LARGE)
                with Temp(project, MAX_FILE) as temp:
                    temp.write(data)
                    stored.append(_place(bundle, cleaned, temp, totals))
            except (Refused, extract.Unreadable) as exc:
                refuse(name, str(exc))
            except Exception:  # bad CRC, broken deflate data: this member only
                refuse(name, "압축을 풀지 못했습니다")
    return stored, refused


# --- listing and deleting -----------------------------------------------------------------------

def _column(project: Project, name: str, select: str, table: str) -> list:
    """Every row of one source as one list, past the row limit of a query."""
    sql = f"SELECT list({select}) FROM {table} WHERE source = {ingest.lit(name)}"
    return run_query(project.warehouse, sql)["rows"][0][0] or []


def listing(project: Project, source: dict) -> dict:
    files = _files(bundle_dir(project, source))
    loaded: set[str] = set()
    notes: dict[str, list[str]] = {}
    synced = 0.0
    ledger = {}
    try:
        synced = project.warehouse.stat().st_mtime
        name = source["name"]
        loaded = set(_column(project, name, "path", "docs.files"))
        with contextlib.suppress(QueryError):  # a warehouse built before 0.7b has no docs.media
            loaded |= set(_column(project, name, "path", "docs.media"))
        loaded |= {origin.split("#")[0] for origin in _column(project, name, "origin", "agents.tables")}
        for path, reason in _column(project, name, "[path, reason]", "agents.skipped"):
            # `file`, `file:lines`, `file:column` or `file#sheet`; stored names hold no : or #.
            key = path if path in files else re.split(r"[#:]", path, maxsplit=1)[0]
            notes.setdefault(key, []).append(reason)
        with contextlib.suppress(QueryError):  # older warehouses have no upload ledger
            # run_query returns nanoseconds as exact decimal text. A failed stat leaves a null stamp.
            fields = "struct_pack(path := path, bytes := bytes, mtime_ns := mtime_ns)"
            ledger = {row["path"]: (row["bytes"], int(row["mtime_ns"]) if row["mtime_ns"] is not None else None)
                      for row in _column(project, name, fields, "agents.uploads")}
    except (OSError, QueryError):
        synced, loaded, notes = 0.0, set(), {}  # no warehouse yet, or one that cannot be read
    rows = []
    for rel, path in files.items():
        info = path.stat()
        # A replacement can arrive during a sync, before the new warehouse is published.
        # The ledger records the precise version seen on opening the file, even for an empty sheet.
        old = ledger[rel] == (info.st_size, info.st_mtime_ns) if rel in ledger else info.st_mtime <= synced
        if old and rel in ledger and rel not in loaded and not notes.get(rel):
            notes[rel] = ["읽을 수 있는 내용이 없습니다."]
        state = "ready" if old and rel in loaded else "failed" if old and rel in notes else "pending"
        rows.append({"path": rel, "bytes": info.st_size, "state": state, "notes": notes.get(rel, []) if old else [],
                     "added_at": dt.datetime.fromtimestamp(info.st_mtime).isoformat(timespec="seconds")})
    return {"files": rows, "limits": {"file": MAX_FILE, "zip": MAX_ZIP, "bundle_files": MAX_BUNDLE_FILES,
                                      "bundle_bytes": MAX_BUNDLE_BYTES, "drop_files": MAX_DROP}}


def delete(project: Project, source: dict, rel: str) -> bool:
    """False when the bundle lists no such file. `rel` is only ever looked up, never joined."""
    bundle = bundle_dir(project, source)
    path = _files(bundle).get(rel)
    if path is None:
        return False
    path.unlink()
    for folder in path.parents:
        if folder == bundle:
            break
        try:
            folder.rmdir()
        except OSError:  # not empty
            break
    return True
