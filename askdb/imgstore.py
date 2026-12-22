"""The picture store (design spec images §2.1, §2.3; contract: docs/images-contract.md).

L0: every picture a sync meets (a file of the folder, a bitmap in a PDF, a picture of a slide) is listed once
by its sha256 with its use. L1: the words in it, and where each word is, from the OS's own OCR. No model is
called and nothing leaves this PC. What is read is kept in `<project>/specs/img/<sha>.json`, so that the same
picture is never read twice.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

from . import imgtools, osdep

TABLES = {
    "docs.images": ("image_sha VARCHAR, bytes BIGINT, width INTEGER, height INTEGER, format VARCHAR, file VARCHAR, "
                    "class VARCHAR, class_by VARCHAR, decoration BOOLEAN, ocr_text VARCHAR, ocr_words VARCHAR, "
                    "ocr_engine VARCHAR, description VARCHAR, structured_json VARCHAR, schema VARCHAR, model VARCHAR, "
                    "prompt_rev VARCHAR, read_at TIMESTAMP, confidence DOUBLE, status VARCHAR, why VARCHAR, "
                    "checks VARCHAR, thumb VARCHAR"),
    "docs.image_uses": ("source VARCHAR, path VARCHAR, image_sha VARCHAR, use_id INTEGER, page INTEGER, "
                        "bbox DOUBLE[], figure_id BIGINT, section_id BIGINT, label VARCHAR, caption VARCHAR, "
                        "origin VARCHAR, labels VARCHAR, labels_separate BOOLEAN, chunk_id BIGINT"),
    "docs.image_facts": ("image_sha VARCHAR, fact_no INTEGER, kind VARCHAR, name VARCHAR, a VARCHAR, b VARCHAR, "
                         "label VARCHAR, value_min DOUBLE, value_typ DOUBLE, value_max DOUBLE, unit VARCHAR, "
                         "cond VARCHAR, seen_in_ocr BOOLEAN, agree BOOLEAN"),
}
KINDS = {name: tuple(" ".join(part.split()[1:]) for part in body.split(", ")) for name, body in TABLES.items()}
USE_KEYS = ("source", "path", "origin", "page", "bbox", "figure_id", "section_id", "label", "caption", "labels",
            "labels_separate")
OCR_FORMATS = {"png", "jpg", "gif", "bmp", "tiff", "webp"}
VIA_PNG = {"emf", "wmf"}  # read after the OS turned them into PNG
TIME_BUDGET = 1800.0  # seconds of OCR in one sync; the rest stays `listed` for the next
BATCH = 16  # pictures a child process reads at once
SMALL_SIDE = 300  # a PNG shorter than this is read after being enlarged
CAPTION_CLASS = [("timing", re.compile(r"\btiming\b|타이밍", re.I)), ("flow", re.compile(r"\bflow|state (machine|diagram)|순서도|상태도", re.I)),
                 ("block", re.compile(r"block diagram|블록", re.I)), ("table", re.compile(r"^\W*table\b|표\b", re.I)),
                 ("schematic", re.compile(r"schematic|회로도", re.I)), ("chart", re.compile(r"\bgraph\b|\bchart\b|그래프", re.I))]


L2_STATUSES = ("read", "agreed", "conflict", "failed")
# The first line of a picture's chunk (design §3.5): what the words are and how far they may be trusted.
GRADE = {"read": "모델이 읽은 구조 · 미검증", "agreed": "모델이 읽은 구조 · 기계 대조 통과",
         "conflict": "모델이 읽은 구조 · 원문과 다름(원문이 우선)"}
MARK = "(그림 id: {sha})"  # the last line of a picture's chunk: how an answer's evidence finds the picture


class Limits(NamedTuple):
    image_bytes: int = 20_000_000  # one picture
    per_doc: int = 5000  # pictures one document may hold
    per_doc_bytes: int = 2_000_000_000
    max_pixels: int = imgtools.MAX_PIXELS  # width x height from the header: a decompression bomb is refused
    min_side: int = 48  # a picture narrower or lower than this is an icon, a bullet or a tracker (decoration)
    budget: int = 0  # bytes of originals the folder may hold; 0: no limit
    keep: str = "originals"  # or "thumbs": originals live only for the time of the sync


# --- 설정 › 그림과 표 (`<folder>/settings.json`) ------------------------------------------------------------

THUMB_SIDE = 320  # the longer side of a thumbnail
THUMB_FORMATS = {"png", "jpg", "gif", "bmp", "tiff", "webp"}
THUMBS = "thumbs"
STAMPS = "stamps.json"  # size and time of every picture file: an unchanged one is not opened again
SKIPS = ("too_many_pixels", "budget", "too_big", "write_failed")  # reasons a listed picture has no original
CATALOG = "catalog.json"  # what is known of every picture without its original (keep='thumbs', reused files)
DEFAULTS = {"keep": "originals", "max_bytes": 20_000_000, "max_pixels": imgtools.MAX_PIXELS, "min_side": 48,
            "per_doc": 500, "budget_bytes": 2_000_000_000, "generation": 0}
RANGES = {"max_bytes": (100_000, 100_000_000), "max_pixels": (1_000_000, 200_000_000), "min_side": (1, 1000),
          "per_doc": (1, 5000), "budget_bytes": (10_000_000, 200_000_000_000)}


def folder_of(root: Path, move: bool = False) -> Path:
    """`<project>/pictures` (in the project backup). A store of 0.8.3 (`specs/img`) is moved there by a sync
    (`move`); until then, or when it cannot be moved, the old folder is used as it is."""
    new, old = Path(root) / "pictures", Path(root) / "specs" / "img"
    if old.is_dir() and not new.exists():
        if not move:
            return old
        try:
            os.replace(old, new)
        except OSError:
            return old
    return new


def settings(folder: Path) -> dict:
    try:
        data = json.loads((Path(folder) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    out = dict(DEFAULTS)
    if isinstance(data, dict):
        if data.get("keep") in ("originals", "thumbs"):
            out["keep"] = data["keep"]
        for key, (low, high) in RANGES.items():
            value = data.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
                out[key] = value
        if isinstance(data.get("generation"), int) and data["generation"] >= 0:
            out["generation"] = data["generation"]
    return out


def save_settings(folder: Path, changes: dict) -> dict:
    """Validate and keep; raises ValueError (Korean) for a value out of range."""
    now = settings(folder)
    for key, value in changes.items():
        if key == "keep":
            if value not in ("originals", "thumbs"):
                raise ValueError("저장 방식은 원본 또는 작은 그림만 중에서 고르세요.")
        elif key in RANGES:
            low, high = RANGES[key]
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                raise ValueError(f"{key} 값은 {low:,} 이상 {high:,} 이하여야 합니다.")
        elif key == "generation":
            if not isinstance(value, int) or value < 0:
                raise ValueError("generation")
        else:
            raise ValueError(f"모르는 설정입니다: {key}")
        now[key] = value
    Path(folder).mkdir(parents=True, exist_ok=True)
    _write(Path(folder) / "settings.json", json.dumps(now, ensure_ascii=False).encode("utf-8"))
    return now


def limits_of(found: dict) -> Limits:
    return Limits(image_bytes=found["max_bytes"], per_doc=found["per_doc"], max_pixels=found["max_pixels"],
                  min_side=found["min_side"], budget=found["budget_bytes"], keep=found["keep"])


def extract_key(found: dict) -> list:
    """What decides what a document's pictures and tables become: part of the reuse key of every file."""
    return [found[k] for k in ("keep", "max_bytes", "max_pixels", "min_side", "per_doc", "generation")]


def disk_use(folder: Path) -> dict:
    """{"originals": bytes, "thumbs": bytes, "files": n} of the store on disk."""
    out = {"originals": 0, "thumbs": 0, "readings": 0, "files": 0}
    for place, key in ((Path(folder), "originals"), (Path(folder) / THUMBS, "thumbs")):
        try:
            entries = list(os.scandir(place))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file(follow_symlinks=False) or not SHA_FILE.fullmatch(entry.name):
                continue
            size = entry.stat(follow_symlinks=False).st_size
            if entry.name.endswith(".json"):
                out["readings"] += size
            else:
                out[key] += size
                out["files"] += 1
    return out


SHA_FILE = re.compile(r"[0-9a-f]{64}\.[a-z0-9]{2,5}")


class Added(NamedTuple):
    sha: str
    status: str
    why: str | None
    is_new: bool
    width: int | None
    height: int | None
    format: str | None


def imgtools_formats() -> set:
    return {"png", "jpg", "gif", "webp", "bmp", "tiff", "svg", "emf", "wmf", "jp2", "heic"}


def create(con) -> None:
    for name, body in TABLES.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {name} ({body})")


def insert(con, rows: dict) -> None:
    from .ingest import insert_rows

    for name, found in rows.items():
        insert_rows(con, name, KINDS[name], found)


def _redact(text: str | None) -> str | None:
    if not text:
        return text
    from .ingest import redact

    return redact(text, keep_lines=True)[0]


def _s(value) -> str | None:
    return None if value is None else str(value)[:300]


def _f(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _when(text):
    import datetime as dt

    try:
        return dt.datetime.fromisoformat(text).replace(tzinfo=None) if isinstance(text, str) else None
    except ValueError:
        return None


def _write(target: Path, data: bytes) -> None:
    temp = target.with_name(target.name + ".tmp")
    temp.write_bytes(data)
    osdep.replace(temp, target)


class Store:
    def __init__(self, folder: Path, tmp: Path | None = None, limits: Limits = Limits(), engine=None):
        self.folder, self.tmp, self.limits, self.engine = Path(folder), tmp, limits, engine
        self.excluded: set[str] = set()
        self.images: dict[str, dict] = {}
        self.uses: list[dict] = []
        self.pages: dict[tuple, int] = {}
        self.docs: dict[tuple, list[int]] = {}  # (source, path) -> [pictures, bytes]
        self.seen: set[tuple] = set()  # (source, path) that were added to this build
        self.marked = False
        # Where originals are written: the store, or (keep='thumbs') a folder of this sync only.
        self.orig = self.folder
        if limits.keep == "thumbs":
            self.orig = Path(tempfile.mkdtemp(prefix="askdb-orig-", dir=tmp))
        self.used = disk_use(self.folder)["originals"] if limits.budget and self.orig == self.folder else 0
        self.thumbs = {"made": 0, "failed": 0, "kept": 0}
        self.stamps: dict[str, list] = {}  # "source\0path" -> [size, mtime_ns, sha] of picture files listed now
        self.old_stamps = self._read_stamps()
        self.unread = 0  # picture files known by their stamp: not opened again

    @classmethod
    def for_sync(cls, root: Path, folder: Path, tmp: Path, settings: dict) -> Store:
        """Snapshot exclusions under the sync lock. Keep the uses and originals for undo."""
        from . import asset_visibility

        hidden = asset_visibility.load(root)["hidden"]
        store = cls(folder, tmp, limits_of(settings))
        store.excluded = {record["sha"] for record in hidden.values()
                          if record["scope"] == "source" and record["kind"] == "image"}
        return store

    def original(self, row: dict) -> Path | None:
        """The original of a listed picture, wherever this sync keeps it."""
        if not row.get("file"):
            return None
        for place in (self.orig, self.folder):
            if (place / row["file"]).is_file():
                return place / row["file"]
        return None

    # --- L0 ---------------------------------------------------------------------------------------------

    def set_pages(self, source: str, path: str, pages: int) -> None:
        self.pages[(source, path)] = pages

    def add(self, data: bytes | Path, use: dict | None = None) -> Added:
        """List one picture. A picture that cannot be taken (too big, not a picture) is listed as `skipped`
        with the reason; nothing here raises for a bad picture."""
        use = {k: v for k, v in (use or {}).items() if k in USE_KEYS}
        key = (use.get("source"), use.get("path"))
        if use:
            self.seen.add(key)
        if isinstance(data, Path):
            try:
                size = data.stat().st_size
                if size > self.limits.image_bytes:
                    return self._skip(hashlib.sha256(f"{data}:{size}".encode()).hexdigest(), size, "too_big", use)
                data = data.read_bytes()
            except OSError:
                return Added("", "skipped", "unreadable", False, None, None, None)
        unzipped = imgtools.unzip_metafile(data)
        if unzipped is not None:
            data = unzipped
        sha = hashlib.sha256(data).hexdigest()
        counts = self.docs.setdefault(key, [0, 0])
        if len(data) > self.limits.image_bytes:
            return self._skip(sha, len(data), "too_big", use)
        if counts[0] >= self.limits.per_doc or counts[1] + len(data) > self.limits.per_doc_bytes:
            return self._skip(sha, len(data), "too_big", use)
        counts[0] += 1
        counts[1] += len(data)
        known = self.images.get(sha)
        if known is None:
            known = self._new(sha, data)
            is_new = True
        else:
            is_new = False
        if use:
            self._use(sha, use)
        return Added(sha, known["status"], known["why"], is_new, known["width"], known["height"], known["format"])

    def _read_stamps(self) -> dict:
        try:
            found = json.loads((self.folder / STAMPS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def add_file(self, path: Path, use: dict) -> Added:
        """A picture file of a folder. One whose size and modification time are what they were at the last sync,
        and whose picture is still known, is not opened again."""
        key = f"{use.get('source')}\0{use.get('path')}"
        try:
            info = path.stat()
        except OSError:
            return Added("", "skipped", "unreadable", False, None, None, None)
        known = self.old_stamps.get(key)
        if (isinstance(known, list) and len(known) == 3 and known[:2] == [info.st_size, info.st_mtime_ns]
                and isinstance(known[2], str) and re.fullmatch(r"[0-9a-f]{64}", known[2])):
            sha = known[2]
            if sha in self.images or self._known_catalog(sha):
                row = self.images[sha]
                clean = {k: v for k, v in use.items() if k in USE_KEYS}
                self.seen.add((clean.get("source"), clean.get("path")))
                self._use(sha, clean)
                self.stamps[key] = known
                self.unread += 1
                return Added(sha, row["status"], row["why"], False, row["width"], row["height"], row["format"])
        added = self.add(path, use)
        if self.limits.keep == "thumbs" and added.sha in self.excluded:
            return added  # no original or thumbnail to reuse when the exclusion is lifted
        if added.sha and added.status != "skipped" or added.why in ("too_many_pixels", "budget"):
            self.stamps[key] = [info.st_size, info.st_mtime_ns, added.sha]
        return added

    def _skip(self, sha: str, size: int, why: str, use: dict) -> Added:
        if sha not in self.images:
            self.images[sha] = self._blank(sha, size, None, None, None, "skipped", why)
        if use:
            self._use(sha, use)
        return Added(sha, "skipped", why, False, None, None, None)

    @staticmethod
    def _blank(sha: str, size: int, fmt, width, height, status: str, why: str | None) -> dict:
        return {"sha": sha, "bytes": size, "width": width, "height": height, "format": fmt, "file": None,
                "class": None, "class_by": None, "decoration": False, "text": None, "words": None, "engine": None,
                "status": status, "why": why, "group": sha, "thumb": None}

    def _new(self, sha: str, data: bytes) -> dict:
        known = imgtools.sniff(data)
        if known is None:
            row = self._blank(sha, len(data), None, None, None, "skipped", "unsupported")
            self.images[sha] = row
            return row
        row = self._blank(sha, len(data), known.format, known.width, known.height, "listed", None)
        self.images[sha] = row
        if known.width and known.height and known.width * known.height > self.limits.max_pixels:
            row["status"], row["why"] = "skipped", "too_many_pixels"  # a decompression bomb is never decoded
            return row
        row["file"] = f"{sha}.{known.format}"
        target = self.orig / row["file"]
        try:
            if not target.is_file() and not (self.folder / row["file"]).is_file():
                if self.limits.budget and self.orig == self.folder and self.used + len(data) > self.limits.budget:
                    row["status"], row["why"], row["file"] = "skipped", "budget", None
                    return row
                self.orig.mkdir(parents=True, exist_ok=True)
                _write(target, data)
                if self.orig == self.folder:
                    self.used += len(data)
        except OSError:
            row["status"], row["why"], row["file"] = "skipped", "write_failed", None
            return row
        row["decoration"] = self._decoration(data, known)
        if known.format == "png" and len(data) <= 2_000_000:
            row["group"] = imgtools.dhash(data) or sha  # nearly the same pictures count together
        if sha in self.excluded:
            return row
        if known.format == "svg":
            text, words = imgtools.svg_words(data)
            self._set_ocr(row, _redact(text), words, "svg")
        else:
            self._from_cache(row)
        self._from_l2(row)
        return row

    def _from_l2(self, row: dict) -> None:
        """What a picture-reading model said of it (imgread, L2), as the cache keeps it."""
        l2 = self._read_json(row["sha"]).get("l2")
        if isinstance(l2, dict) and l2.get("status") in L2_STATUSES:
            row["l2"] = l2

    def _decoration(self, data: bytes, known) -> bool:
        w, h, least = known.width, known.height, self.limits.min_side
        if w and h and (w < least or h < least or max(w, h) / max(min(w, h), 1) > 20):
            return True
        if len(data) < 2048:
            return True
        return known.format == "png" and bool(imgtools.is_flat(data)) if len(data) <= 4_000_000 else False

    def _use(self, sha: str, use: dict) -> None:
        use = {**use, "sha": sha}
        use.setdefault("labels_separate", False)
        self.uses.append(use)
        self.marked = False

    # --- the cache of what was read ---------------------------------------------------------------------

    def _json(self, sha: str) -> Path:
        return self.folder / f"{sha}.json"

    def _read_json(self, sha: str) -> dict:
        try:
            data = json.loads(self._json(sha).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _from_cache(self, row: dict) -> None:
        ocr = self._read_json(row["sha"]).get("ocr")
        if isinstance(ocr, dict) and isinstance(ocr.get("text"), str) and isinstance(ocr.get("words"), list):
            self._set_ocr(row, ocr["text"], ocr["words"], str(ocr.get("engine") or ""))
            row["cached"] = True

    def _save_ocr(self, row: dict) -> None:
        """Keep what was read; the `l2` part (piece 3) of the file stays as it is."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            data = self._read_json(row["sha"])
            data.update({"v": 1, "ocr": {"engine": row["engine"], "text": row["text"], "words": row["words"],
                                         "width": row["width"], "height": row["height"]}})
            _write(self._json(row["sha"]), json.dumps(data, ensure_ascii=False).encode("utf-8"))
        except OSError:
            pass

    @staticmethod
    def _set_ocr(row: dict, text: str | None, words: list, engine: str) -> None:
        kept = [w for w in words if _redact(w.get("t")) == w.get("t")]
        row.update(text=text or "", words=kept, engine=engine, status="ocr", why=None)

    def restore(self, reused) -> None:
        """The uses of files that this build did not read again (reuse.py): from the ledger of the last."""
        try:
            ledger = json.loads((self.folder / "uses.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for place in reused:
            # The document is the unit of replay. Its first picture must not hide subsequent ones.
            if place in self.seen:
                continue
            for use in ledger.get("\0".join(place), []) if isinstance(ledger, dict) else []:
                sha = use.get("sha") if isinstance(use, dict) else None
                if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
                    continue
                if sha not in self.images and not self._known_file(sha) and not self._known_catalog(sha):
                    continue
                self.seen.add(place)
                self.uses.append({**use, "source": place[0], "path": place[1]})

    def _known_file(self, sha: str) -> bool:
        for target in self.folder.glob(f"{sha}.*"):
            if target.suffix != ".json" and not target.name.endswith(".tmp"):
                try:
                    data = target.read_bytes()
                except OSError:
                    return False
                if hashlib.sha256(data).hexdigest() == sha:
                    row = self._new(sha, data)
                    return row["status"] != "skipped"
        return False

    def _catalog(self) -> dict:
        if not hasattr(self, "_cat"):
            try:
                found = json.loads((self.folder / CATALOG).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                found = {}
            self._cat = found if isinstance(found, dict) else {}
        return self._cat

    def _known_catalog(self, sha: str) -> bool:
        """A picture whose original is not kept (keep='thumbs'), as the last sync knew it."""
        known = self._catalog().get(sha)
        if not (isinstance(known, list) and len(known) == 6):
            return False
        size, fmt, width, height, decoration, why = known
        if not isinstance(size, int) or fmt not in imgtools_formats():
            return False
        why = why if isinstance(why, str) else None
        row = self._blank(sha, size, fmt, width if isinstance(width, int) else None,
                          height if isinstance(height, int) else None, "skipped" if why in SKIPS else "listed", why)
        row["decoration"] = bool(decoration)
        if (self.folder / f"{sha}.{fmt}").is_file():
            row["file"] = f"{sha}.{fmt}"
        self.images[sha] = row
        if sha not in self.excluded:
            self._from_cache(row)
            self._from_l2(row)
        return True

    def save_ledger(self, merge: bool = False) -> None:
        """`merge` (a quick sync): the places of this sync are added to what the ledgers hold."""
        catalog = dict(self._catalog()) if merge else {}
        catalog.update({sha: [r["bytes"], r["format"], r["width"], r["height"], bool(r["decoration"]), r["why"]]
                        for sha, r in self.images.items() if r["format"]})
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            _write(self.folder / CATALOG, json.dumps(catalog).encode("utf-8"))
        except OSError:
            pass
        stamps = {**(self.old_stamps if merge else {}), **self.stamps}
        try:
            _write(self.folder / STAMPS, json.dumps(stamps, ensure_ascii=False).encode("utf-8"))
        except OSError:
            pass
        by: dict[str, list] = {}
        if merge:
            try:
                old = json.loads((self.folder / "uses.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old = {}
            if isinstance(old, dict):
                by = {k: v for k, v in old.items() if tuple(k.split("\0", 1)) not in self.seen}
        for use in self.uses:
            if use.get("source") is not None:
                by.setdefault(f"{use['source']}\0{use['path']}", []).append(
                    {k: v for k, v in use.items() if k not in ("source", "path", "chunk_id")})
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            _write(self.folder / "uses.json", json.dumps(by, ensure_ascii=False).encode("utf-8"))
        except OSError:
            pass

    # --- cropping -----------------------------------------------------------------------------------------

    def crop(self, sha: str, box: tuple[int, int, int, int], use: dict | None = None) -> Added | None:
        """A region (x, y, w, h in pixels) of a stored picture as a picture of its own; None when this PC has
        no tool that crops that format."""
        row = self.images.get(sha)
        if not row or not row["file"]:
            return None
        try:
            out = imgtools.crop((self.original(row) or self.folder / row["file"]).read_bytes(), box, self.tmp)
        except OSError:
            return None
        return self.add(out, use) if out else None

    # --- repeats ------------------------------------------------------------------------------------------

    def mark_repeats(self) -> None:
        """A picture on 5 or more pages of a document (or on 30% of them) is a logo or a watermark."""
        if self.marked:
            return
        pages: dict[tuple, set] = {}
        for use in self.uses:
            image = self.images.get(use["sha"])
            if image and use.get("page") is not None:
                pages.setdefault((use.get("source"), use.get("path"), image["group"]), set()).add(use["page"])
        for (source, path, group), shown in pages.items():
            total = self.pages.get((source, path))
            if len(shown) >= 5 or (total and len(shown) >= 3 and len(shown) / total >= 0.3):
                for image in self.images.values():
                    if image["group"] == group:
                        image["decoration"] = True
        self.marked = True

    # --- L1 -----------------------------------------------------------------------------------------------

    def read_text(self, progress=None, deadline: float | None = None) -> dict:
        """The words of every picture that is not read yet. Counts: read, cached, failed, skipped."""
        from . import wiki_ocr

        self.mark_repeats()
        count = {"read": 0, "cached": 0, "failed": 0, "skipped": 0}
        count["cached"] = sum(1 for r in self.images.values() if r.get("cached"))
        todo = [r for r in self.images.values() if r["status"] == "listed" and not r["decoration"] and r["file"]
                and r["sha"] not in self.excluded and self.original(r) is not None]
        if not todo:
            return count
        engine = self.engine
        if engine is None:
            engine, why = wiki_ocr.pick()
            if engine is None:
                for row in todo:
                    row["why"] = "no_engine"
                count["skipped"] = len(todo)
                return count
        deadline = deadline if deadline is not None else time.monotonic() + TIME_BUDGET
        limit = int(getattr(engine, "max_side", 8000))
        work = Path(tempfile.mkdtemp(prefix="askdb-ocr-", dir=self.tmp))
        try:
            for start in range(0, len(todo), BATCH):
                if time.monotonic() > deadline:
                    break
                plans = []
                for row in todo[start:start + BATCH]:
                    plan = self._plan(row, work, limit)
                    if plan is None:
                        count["skipped"] += 1
                    else:
                        plans.append((row, plan))
                paths = [p for _, plan in plans for _, p, _ in plan]
                try:
                    got = engine.read_words(paths) if paths else {}
                except wiki_ocr.Failed as exc:
                    got = {p: exc for p in paths}
                for row, plan in plans:
                    self._finish(row, plan, got, engine, count)
                if progress:
                    progress(min(start + BATCH, len(todo)), len(todo))
        finally:
            import shutil

            shutil.rmtree(work, ignore_errors=True)
        return count

    def _plan(self, row: dict, work: Path, limit: int):
        """[(tile (x, y, w, h), path to read, factor)] for a picture, or None (and why) when it cannot be."""
        fmt = row["format"]
        source = self.original(row) or self.folder / row["file"]
        if fmt not in OCR_FORMATS | VIA_PNG:
            row["why"] = "no_decoder"
            return None
        try:
            data = source.read_bytes()
        except OSError:
            row["why"] = "unreadable"
            return None
        if fmt in VIA_PNG:
            data = imgtools.to_png(data, self.tmp)
            if data is None:
                row["why"] = "no_decoder"
                return None
            fmt = "png"
            got = imgtools.sniff(data)
            if got:
                row["width"], row["height"] = row["width"] or got.width, row["height"] or got.height
        width, height = row["width"], row["height"]
        if not width or not height:
            if fmt == "webp" and width is None:
                row["why"] = "no_decoder"
                return None
            return [((0, 0, width or 0, height or 0), self._file(work, row, data), 1)]
        plan = []
        for x, y, w, h in imgtools.tiles(width, height, limit):
            piece = data
            if (w, h) != (width, height):
                piece = imgtools.crop(data, (x, y, w, h), self.tmp)
                if piece is None:
                    row["why"] = "no_decoder"
                    return None
            factor = 1
            if fmt == "png" and max(w, h) < SMALL_SIDE and min(w, h) > 0:
                factor = 3 if max(w, h) < 150 else 2
                bigger = imgtools.png_scale_up(piece, factor)
                if bigger is None:
                    factor = 1
                else:
                    piece = bigger
            plan.append(((x, y, w, h), self._file(work, row, piece), factor))
        return plan

    @staticmethod
    def _file(work: Path, row: dict, data: bytes) -> Path:
        known = imgtools.sniff(data)
        fmt = {"tiff": "tif"}.get(known.format, known.format) if known else "bin"
        path = work / f"{row['sha'][:16]}-{len(list(work.iterdir()))}.{fmt}"
        path.write_bytes(data)
        return path

    def _finish(self, row: dict, plan: list, got: dict, engine, count: dict) -> None:
        from . import wiki_ocr

        words, texts = [], []
        for (x, y, w, h), path, factor in plan:
            reading = got.get(path)
            if not isinstance(reading, wiki_ocr.Reading):
                row["why"] = (str(reading)[:80] or "failed") if reading is not None else "no reply"
                count["failed"] += 1
                return
            texts.append(reading.text)
            for word in reading.words:
                box = {"t": word["t"], "x": x + round(word["x"] / factor), "y": y + round(word["y"] / factor),
                       "w": max(round(word["w"] / factor), 1), "h": max(round(word["h"] / factor), 1)}
                if not any(o["t"] == box["t"] and abs(o["x"] - box["x"]) < max(box["w"] // 2, 2)
                           and abs(o["y"] - box["y"]) < max(box["h"] // 2, 2) for o in words[-400:]):
                    words.append(box)
        self._set_ocr(row, _redact("\n".join(t for t in texts if t)), words, getattr(engine, "name", "ocr"))
        self._save_ocr(row)
        count["read"] += 1

    # --- rows and chunks --------------------------------------------------------------------------------

    def chunks(self, first_id: int) -> tuple[list[tuple], list[tuple]]:
        """One `docs.chunks` row and one `docs.chunk_meta` row (kind 'image') for every use of a picture that
        was read and has something to find; numbered from first_id + 1. Sets each use's `chunk_id`."""
        self.mark_repeats()
        chunks, meta, next_id = [], [], first_id
        for use in self.uses:
            image = self.images.get(use["sha"])
            l2 = image.get("l2") if image else None
            read = bool(l2 and l2["status"] != "failed")
            # A picture nobody read yet is still found by its alt text, caption and heading (no model, no OCR).
            listed = bool(image) and image["status"] in ("listed", "skipped") and bool(image["format"])
            if (not image or use["sha"] in self.excluded or image["decoration"]
                    or (image["status"] != "ocr" and not read and not listed)
                    or use.get("source") is None):
                use["chunk_id"] = None
                continue
            caption = _redact(use.get("caption") or "") or ""
            said = "\n".join(p for p in (_redact(l2.get("description")), _redact(l2.get("text"))) if p) if read else ""
            body = "\n".join(p for p in (caption, image["text"] or "", said) if p)
            if not body.strip():
                use["chunk_id"] = None
                continue
            next_id += 1
            use["chunk_id"] = next_id
            path = use["path"] if use.get("origin") in (None, "file") else f"{use['path']}#images"
            name = use.get("label") or os.path.basename(use["path"])
            page = use.get("page")
            how = "그림 속 글자(원문)" if image["engine"] == "svg" else "그림 속 글자(글자 인식)"
            if image["status"] != "ocr" and not read:
                how = "대체 글·캡션"
            if read:
                how = GRADE[l2["status"]]
            head = f"[그림 {name}" + (f" · {page}쪽" if page else "") + f" · {how}]"
            body = f"{head}\n{body[:6000]}\n{MARK.format(sha=use['sha'])}"
            chunks.append((next_id, use["source"], path, 0, 0, body))
            meta.append((use["source"], path, next_id, use.get("section_id"), page, None, "image", 1, 1, head))
        return chunks, meta

    def rows(self) -> dict[str, list[tuple]]:
        self.mark_repeats()
        out = {"docs.images": [], "docs.image_uses": [], "docs.image_facts": []}
        captions = {}
        for use in self.uses:
            if use.get("caption"):
                captions.setdefault(use["sha"], use["caption"])
        for sha, r in self.images.items():
            kind = None
            if r["decoration"]:
                kind = "decoration"
            else:
                text = captions.get(sha) or ""
                kind = next((name for name, pattern in CAPTION_CLASS if pattern.search(text)), None)
            l2 = r.get("l2") or {}
            by = "rule" if kind else None
            status, why = r["status"], r["why"]
            if l2:
                if l2["status"] == "failed":
                    why = "l2_failed"
                else:
                    status = l2["status"]
                    if l2.get("class") and kind != "decoration":
                        if kind and kind != l2["class"]:
                            l2.setdefault("checks", {})["class"] = "differs"
                        kind, by = l2["class"], "model"
            out["docs.images"].append((
                sha, r["bytes"], r["width"], r["height"], r["format"],
                r["file"] if self.limits.keep == "originals" else None, kind,
                by, r["decoration"], r["text"],
                json.dumps(r["words"], ensure_ascii=False) if r["words"] is not None else None, r["engine"],
                _redact(l2.get("description")) if l2 else None,
                json.dumps(l2.get("structured"), ensure_ascii=False) if l2.get("structured") is not None else None,
                l2.get("schema"), l2.get("model"), l2.get("prompt_rev"), _when(l2.get("read_at")),
                l2.get("confidence"), status, why,
                json.dumps(l2.get("checks"), ensure_ascii=False) if l2.get("checks") else None,
                r.get("thumb")))
            if l2 and l2["status"] != "failed":
                for n, fact in enumerate(l2.get("facts") or [], 1):
                    if isinstance(fact, dict):
                        out["docs.image_facts"].append((
                            sha, n, str(fact.get("kind") or "")[:40], _redact(str(fact.get("name") or "")[:200]),
                            _redact(_s(fact.get("a"))), _redact(_s(fact.get("b"))), _redact(_s(fact.get("label"))),
                            _f(fact.get("min")), _f(fact.get("typ")), _f(fact.get("max")), _s(fact.get("unit")),
                            _redact(_s(fact.get("cond"))), bool(fact.get("seen")), fact.get("agree")))
        numbers: dict = {}
        for use in self.uses:
            if use.get("source") is None:
                continue
            key = (use["source"], use["path"])
            numbers[key] = numbers.get(key, 0) + 1
            out["docs.image_uses"].append((
                use["source"], use["path"], use["sha"], numbers[key], use.get("page"), use.get("bbox"),
                use.get("figure_id"), use.get("section_id"), _redact(use.get("label")), _redact(use.get("caption")),
                use.get("origin") or "file", _redact(use.get("labels")), bool(use.get("labels_separate")),
                use.get("chunk_id")))
        return out

    # --- thumbnails (no model; made by the worker process, EXIF and other metadata left behind) ----------

    def thumb_jobs(self) -> list[list]:
        """[[original, thumbnail path without extension, side, max pixels]] of every picture worth a thumbnail
        that has none yet; pictures that have one get `thumb` set."""
        place = self.folder / THUMBS
        jobs = []
        for sha, row in self.images.items():
            if sha in self.excluded or row["decoration"] or row["format"] not in THUMB_FORMATS:
                continue
            have = next((name for name in (f"{sha}.png", f"{sha}.jpg") if (place / name).is_file()), None)
            if have:
                row["thumb"] = have
                self.thumbs["kept"] += 1
                continue
            source = self.original(row)
            if source is not None:
                jobs.append([str(source), str(place / sha), THUMB_SIDE, self.limits.max_pixels])
        return jobs

    def make_thumbs(self, reader=None, size: int = 0) -> None:
        jobs = self.thumb_jobs()
        if not jobs:
            return
        (self.folder / THUMBS).mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="askdb-thumb-", dir=self.tmp))
        try:
            for start in range(0, len(jobs), THUMB_BATCH):
                part = jobs[start:start + THUMB_BATCH]
                job = work / f"job{start}.json"
                job.write_text(json.dumps(part), encoding="utf-8", newline="\n")
                try:
                    got = (reader.parse("thumbs", job, sum(os.path.getsize(j[0]) for j in part), work)
                           if reader is not None else make_thumbs(job, work))
                except Exception:  # a worker that died on a picture: those of this batch have none
                    got = {"made": [], "failed": len(part)}
                for name in got.get("made", []):
                    if isinstance(name, str) and SHA_FILE.fullmatch(name) and name[:64] in self.images:
                        self.images[name[:64]]["thumb"] = name
                        self.thumbs["made"] += 1
                self.thumbs["failed"] += int(got.get("failed", 0))
        finally:
            import shutil

            shutil.rmtree(work, ignore_errors=True)

    def prune(self) -> int:
        """Originals and thumbnails of pictures no document uses any more go; with keep='thumbs' every original
        goes. What was read of a picture (`<sha>.json`: OCR, the model's reading) stays. Returns files removed."""
        removed = 0
        for place, originals in ((self.folder, True), (self.folder / THUMBS, False)):
            try:
                entries = list(os.scandir(place))
            except OSError:
                continue
            for entry in entries:
                name = entry.name
                if not SHA_FILE.fullmatch(name) or name.endswith(".json") or not entry.is_file(follow_symlinks=False):
                    continue
                sha = name[:64]
                stale = sha not in self.images or (originals and self.limits.keep == "thumbs")
                if not originals and sha in self.images and self.images[sha].get("thumb") not in (None, name):
                    stale = True
                if stale:
                    try:
                        os.unlink(entry.path)
                        removed += 1
                    except OSError:
                        pass
        return removed

    def stats(self) -> dict:
        shown = [r for r in self.images.values() if not r["decoration"] and r["format"]]
        return {"pictures": len(shown), "uses": sum(1 for u in self.uses if u.get("source") is not None),
                "decorations": sum(1 for r in self.images.values() if r["decoration"]),
                "skipped": sum(1 for r in self.images.values() if r["status"] == "skipped"),
                "thumbs_made": self.thumbs["made"], "thumbs": self.thumbs["made"] + self.thumbs["kept"]}

    def attach_figures(self, source: str, path: str, figures: list) -> None:
        """Tie a PDF's bitmaps to its figure captions (`docs.figures` rows of specstore.build): a bitmap on a
        page with exactly one captioned figure is that figure's picture."""
        by_page: dict[int, list] = {}
        for figure in figures:
            by_page.setdefault(figure[6], []).append(figure)
        for use in self.uses:
            if use.get("source") == source and use.get("path") == path and use.get("origin") == "pdf_bitmap":
                found = by_page.get(use.get("page"), [])
                if len(found) == 1 and use.get("figure_id") is None:
                    f = found[0]
                    use.update(figure_id=f[2], section_id=f[3], label=f[4], caption=f[5])


def finish_append(store: Store, con, first_chunk_id: int, reader=None) -> int:
    """A quick sync (only new files were read): their pictures join the tables the last full build made; a
    picture already listed keeps its row. Returns how many chunks were made."""
    store.read_text()
    store.mark_repeats()
    store.make_thumbs(reader)
    chunks, meta = store.chunks(first_chunk_id)
    from .ingest import insert_rows

    create(con)
    if chunks:
        insert_rows(con, "docs.chunks", ("BIGINT", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"), chunks)
        from . import specstore

        specstore.insert(con, {"docs.chunk_meta": meta})
    rows = store.rows()
    known = {sha for sha, in con.execute("SELECT image_sha FROM docs.images").fetchall()}
    rows["docs.images"] = [r for r in rows["docs.images"] if r[0] not in known]
    rows["docs.image_facts"] = [r for r in rows["docs.image_facts"] if r[0] not in known]
    insert(con, rows)
    store.save_ledger(merge=True)
    if store.orig != store.folder:
        import shutil

        shutil.rmtree(store.orig, ignore_errors=True)
    return len(chunks)


THUMB_BATCH = 200  # pictures one worker request makes thumbnails of


def make_thumbs(job: Path, tmp: Path | None = None) -> dict:
    """In the worker (isolate): thumbnails of the pictures a job file names. Pillow (which python-pptx brings)
    when it is there, else the OS tool (PNG). The header is checked against the pixel cap before anything is
    decoded; nothing but pixels is written (no EXIF, no comments). {"made": [file names], "failed": n}."""
    import io

    try:
        from PIL import Image, ImageOps
    except ImportError:  # pragma: no cover - Pillow comes with python-pptx
        Image = ImageOps = None
    made, failed = [], 0
    for source, target, side, most in json.loads(Path(job).read_text(encoding="utf-8")):
        try:
            data = Path(source).read_bytes()
            known = imgtools.sniff(data)
            if not known or (known.width and known.height and known.width * known.height > most):
                failed += 1
                continue
            out, ext = None, "png"
            if Image is not None:
                Image.MAX_IMAGE_PIXELS = most
                with Image.open(io.BytesIO(data)) as picture:
                    picture.draft("RGB", (side, side))
                    shown = ImageOps.exif_transpose(picture)
                    shown.thumbnail((side, side))
                    ext = "jpg" if known.format == "jpg" else "png"
                    if ext == "jpg":
                        shown = shown.convert("RGB")
                    elif shown.mode not in ("RGB", "RGBA", "L", "LA"):
                        shown = shown.convert("RGBA")
                    buffer = io.BytesIO()
                    shown.save(buffer, "JPEG" if ext == "jpg" else "PNG", quality=82, optimize=True)
                    out = buffer.getvalue()
            else:
                out = imgtools.scale(data, side, tmp)
            if not out:
                failed += 1
                continue
            final = Path(f"{target}.{ext}")
            _write(final, out)
            made.append(final.name)
        except Exception:
            failed += 1
    return {"made": made, "failed": failed}


def finish(store: Store, con, first_chunk_id: int, reused=(), progress=None, deadline: float | None = None,
           reader=None, prune: bool = False) -> int:
    """End of a sync: bring in the uses of files that were not read again, read what is not read, make the
    thumbnails, write the tables and the chunks. Returns how many chunks were made (the caller moves its chunk
    counter by that). `reader`: the isolate worker that decodes pictures; `prune`: drop files no use names."""
    store.restore(reused)
    store.read_text(progress, deadline)
    store.mark_repeats()
    store.make_thumbs(reader)
    chunks, meta = store.chunks(first_chunk_id)
    from .ingest import insert_rows

    create(con)
    if chunks:
        insert_rows(con, "docs.chunks", ("BIGINT", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "VARCHAR"), chunks)
        from . import specstore

        specstore.insert(con, {"docs.chunk_meta": meta})
    insert(con, store.rows())
    store.save_ledger()
    if prune:
        store.prune()
    if store.orig != store.folder:
        import shutil

        shutil.rmtree(store.orig, ignore_errors=True)
    return len(chunks)


# --- the self-check for the company PC ---------------------------------------------------------------------

SAMPLES = ["RESET CLOCK 1234", "SIGNAL T3 READY", "TIMING DIAGRAM 2"]


def _bmp(width: int, height: int, gray: bytes) -> bytes:
    """A 24-bit BMP from grey pixels (top row first): a format that needs the OS to decode."""
    pad = (-width * 3) % 4
    rows = b"".join(b"".join(bytes([gray[y * width + x]] * 3) for x in range(width)) + b"\x00" * pad
                    for y in range(height - 1, -1, -1))
    head = b"BM" + struct.pack("<IHHI", 54 + len(rows), 0, 0, 54)
    return head + struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(rows), 2835, 2835, 0, 0) + rows


def _pdf(text: str) -> bytes:
    """A one-page PDF with `text` in Helvetica 40 pt: for the page render check."""
    stream = f"BT /F1 40 Tf 40 120 Td ({text}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 200] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def _norm(word: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", word.upper())


def _near(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) < 5 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _found(expected: str, words: list) -> tuple[int, int]:
    tokens = [_norm(t) for t in expected.split()]
    seen = [_norm(w["t"]) for w in words]
    return sum(any(_near(t, s) for s in seen) for t in tokens), len(tokens)


def selfcheck(engine=None, tmp: Path | None = None) -> list[dict]:
    """What works on this PC, one dict a check: {name, ok, detail}. Run on the company PC to learn whether
    Windows' own OCR (with word boxes), pixel tools and PDF page rendering run there. Never raises.
    `ok` None means "not tried" (an earlier check it depends on failed)."""
    from . import wiki_ocr

    results: list[dict] = []

    def report(name: str, ok: bool | None, detail: str) -> None:
        results.append({"name": name, "ok": ok, "detail": detail})

    work = Path(tempfile.mkdtemp(prefix="askdb-selfcheck-", dir=tmp))
    try:
        if engine is None:
            engine, why = wiki_ocr.pick()
        else:
            why = ""
        if engine is None:
            report("글자 인식(OCR) 엔진", False, why)
        else:
            report("글자 인식(OCR) 엔진", True, getattr(engine, "label", engine.name))
        paths = []
        for k, text in enumerate(SAMPLES):
            paths.append(work / f"sample{k}.png")
            paths[-1].write_bytes(imgtools.png_font_text(text, 5))
        if engine is None:
            report("낱말 위치(합성 그림 3장)", None, "글자 인식 엔진이 없어 해 보지 못했습니다")
        else:
            try:
                got = engine.read_words(paths)
            except Exception as exc:
                got = {p: exc for p in paths}
            hit = total = boxes = 0
            problems = []
            for text, path in zip(SAMPLES, paths):
                reading = got.get(path)
                if not isinstance(reading, wiki_ocr.Reading):
                    problems.append(f"{path.name}: {str(reading)[:60] or '읽지 못함'}")
                    total += len(text.split())
                    continue
                a, b = _found(text, reading.words or [{"t": t} for t in reading.text.split()])
                hit, total = hit + a, total + b
                size = imgtools.sniff(path.read_bytes())
                boxes += sum(1 for w in reading.words if w["w"] > 0 and w["h"] > 0 and 0 <= w["x"] < size.width
                             and 0 <= w["y"] < size.height)
            ok = total > 0 and hit / total >= 0.7
            report("글자를 읽음(합성 그림 3장)", ok, f"낱말 {hit}/{total} 맞음" + ("; " + "; ".join(problems) if problems else ""))
            report("낱말 상자(위치)", boxes > 0, f"그림 안에 있는 상자 {boxes}개" if boxes else
                   "엔진이 글자는 주지만 낱말의 위치를 주지 않았습니다")
        png = paths[0].read_bytes()
        crop = imgtools.crop(png, (10, 5, 40, 20))
        report("그림 오리기(PNG, 이 프로그램 안에서)", bool(crop) and imgtools.sniff(crop)[1:] == (40, 20),
               "됨" if crop else "안 됨")
        kind = imgtools.backend()
        if kind is None:
            report("그림 바꾸기·줄이기(OS 도구)", False, "이 PC에는 그림을 오리거나 줄이는 도구가 없습니다: 그림을 통째로 씁니다")
        else:
            info = imgtools.sniff(png)
            gray = imgtools.png_decode(png)[3]
            bmp = _bmp(info.width, info.height, gray)
            converted = imgtools.to_png(bmp, tmp)
            report(f"그림 바꾸기(BMP→PNG, {kind})", bool(converted), "됨" if converted else "안 됨: Windows PowerShell 의 이미지 기능을 열지 못했습니다")
            small = imgtools.scale(bmp, 50, tmp)
            report("그림 줄이기", bool(small) and max(imgtools.sniff(small)[1:]) <= 50, "됨" if small else "안 됨")
        pdf = work / "page.pdf"
        pdf.write_bytes(_pdf("RESET CLOCK"))
        page = imgtools.render_pdf_page(pdf, 1, 1200, tmp)
        if not page:
            report("PDF 쪽 렌더링", False, "안 됨" + ("" if kind else ": 이 PC에는 쪽을 그리는 도구가 없습니다")
                   + (" (Windows.Data.Pdf 를 열지 못했습니다)" if kind == "windows" else ""))
        else:
            report("PDF 쪽 렌더링", True, f"{imgtools.sniff(page).width}x{imgtools.sniff(page).height} 그림이 됨")
            if engine is not None:
                target = work / "page.png"
                target.write_bytes(page)
                try:
                    got = engine.read_words([target])[target]
                    a, b = _found("RESET CLOCK", got.words) if isinstance(got, wiki_ocr.Reading) else (0, 2)
                except Exception:
                    a, b = 0, 2
                report("렌더링한 쪽에서 글자 읽음", a == b, f"낱말 {a}/{b}")
        report("EMF/WMF → PNG(GDI+)", None, "자동 시험 그림이 없습니다: 실제 .emf 파일로 확인해야 합니다")
    except Exception as exc:  # a self-check that fails by itself is also an answer
        report("자가 점검", False, f"점검 중 오류: {type(exc).__name__}: {str(exc)[:100]}")
    finally:
        import shutil

        shutil.rmtree(work, ignore_errors=True)
    return results


def render_selfcheck(results: list[dict]) -> str:
    lines = ["그림 읽기 자가 점검 (이 PC 에서만 알 수 있는 것)"]
    for r in results:
        mark = {True: "됨  ", False: "안 됨", None: "-    "}[r["ok"]]
        lines.append(f"  [{mark}] {r['name']}: {r['detail']}")
    bad = [r for r in results if r["ok"] is False]
    lines.append("결과: 모두 됨" if not bad else f"결과: {len(bad)}가지가 안 됩니다. 위 이유를 소유자에게 알려 주세요.")
    return "\n".join(lines)


def main() -> int:
    results = selfcheck()
    print(render_selfcheck(results))
    return 1 if any(r["ok"] is False for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
