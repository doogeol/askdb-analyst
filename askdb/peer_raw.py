"""원본 자료 in a 묶음 (design agent §7.5, contract "Phase 3b"): off by default, added one at a time after the
list of what would be copied was confirmed. Two kinds:

- `source_docs`: the extracted text of the documents of one source, as they were listed when confirmed,
  read from the warehouse read-only and masked again with `ingest.redact`.
- `table_snapshot`: one warehouse table frozen into CSV files under `local/peer/raw/<sid>/` (CSV because it
  opens anywhere and stays readable as text), at most ROW_CAP rows, without the columns the source masks.

Never offered: SQL, the warehouse file, a source's location or credentials, repositories, mail, sources
marked masked or secret, and what another PC gave. A raw item is read-only for every level (RAW_LEVEL).
"""
from __future__ import annotations

import csv
import datetime as dt
import fnmatch
import hashlib
import io
import itertools
import json
import re
import secrets
import shutil
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path

import duckdb

from . import account, db, mail, peer_shares, sources, wiki
from .config import Project
from .ingest import q, redact, sensitive_column

SharingError = peer_shares.SharingError

KINDS = ("source_docs", "table_snapshot")
RAW_ID = re.compile(r"r[0-9a-f]{10}")
MAX_RAW = 10  # raw entries of one 묶음
MAX_DOCS = 2000  # documents of one `source_docs`
ROW_CAP = 100_000
MAX_COLUMNS = 200
MAX_RAW_BYTES = 200_000_000  # of one entry, all its files together
SOURCE_TYPES = ("folder", "files", "site")
MAIL_EXT = tuple(mail.FORMATS | mail.ARCHIVES)
FORMULA = ("=", "+", "-", "@", "\t", "\r")  # a spreadsheet would run a cell that starts so

NOT_REPO = "저장소는 넣지 않습니다."
NOT_MAIL = "메일 자료는 넣지 않습니다."
NOT_SECRET = "가림·비밀로 표시한 자료는 넣지 않습니다."
NOT_PEER = "다른 PC에서 받은 자료는 다시 나누지 않습니다."
NOT_KIND = "넣을 수 없는 종류입니다."
NOT_SYNCED = "동기화한 글이 없습니다."
GONE = "고른 자료를 찾을 수 없습니다."
STALE = "목록이 그 사이 바뀌었습니다. 목록을 다시 확인해 주세요."

_built: OrderedDict = OrderedDict()  # (project, share, entries, stamps) -> items: hashing documents is slow
_BUILT_MOST = 20


# --- what may be offered --------------------------------------------------------------------------------

def _configured(project: Project) -> dict[str, dict]:
    try:
        found = project.load().get("sources") or []
    except (SystemExit, OSError, ValueError):
        return {}
    return {s["name"]: s for s in found if isinstance(s, dict) and isinstance(s.get("name"), str)}


def _warehouse(project: Project):
    """(documents {source: [(path, ext, has key)]}, tables [(name, source, origin, rows)])."""
    from .sched_wiki import warehouse

    docs: dict = {}
    tables: list = []
    if not project.warehouse.is_file():
        return docs, tables
    try:
        with warehouse(project) as con:
            for source, path, ext, key in con.execute(
                    "SELECT source, path, ext, has_private_key FROM docs.files ORDER BY 1, 2").fetchall():
                docs.setdefault(source, []).append((path, (ext or "").lower(), bool(key)))
            tables = con.execute(
                "SELECT table_name, source, origin, row_count FROM agents.tables "
                "WHERE source IS NOT NULL AND table_name LIKE 'model.%' ORDER BY 1").fetchall()
    except duckdb.Error:
        return {}, []
    return docs, [(name.removeprefix("model."), source, origin or "", rows) for name, source, origin, rows in tables]


def _received(path: Path, project: Project) -> bool:
    """The folder is (in) what askdb keeps for itself: copies of other PCs, or this project's `local`."""
    if path.is_relative_to(project.local):
        return True
    return any(p.name == "subscribed" and (p.parent / "project.yaml").is_file() for p in (path, *path.parents))


def why_not(project: Project, source: dict | None, docs: list, tables: list) -> str:
    """"" when the source may be offered, else why not."""
    if source is None:
        return GONE
    if source.get("type") == "github":
        return NOT_REPO
    if source.get("type") not in SOURCE_TYPES:
        return NOT_KIND
    if source.get("masked") or source.get("secret"):
        return NOT_SECRET
    if str(source.get("file", "")).lower().endswith(tuple(mail.ARCHIVES)) or source.get("outlook_items") \
            or any(ext in MAIL_EXT for _, ext, _ in docs) or any("(메일 목록)" in o for _, _, o, _ in tables):
        return NOT_MAIL
    if source["type"] == "folder":
        root = Path(str(source.get("path", ""))).resolve()
        if _received(root, project):
            return NOT_PEER
        if sources.git_root(project, source) or _nested_repo(root, [p for p, _, _ in docs]):
            return NOT_REPO
    return ""


def _nested_repo(root: Path, paths: list[str]) -> bool:
    """A folder of documents that holds a repository is a repository too."""
    seen: set = set()
    for rel in paths:
        parent = Path(rel).parent
        while parent.parts and parent not in seen:
            seen.add(parent)
            with suppress(OSError):
                if (root / parent / ".git").exists():
                    return True
            parent = parent.parent
    return False


def _checked_source(project: Project, name: str, docs: dict, tables: list) -> dict:
    source = _configured(project).get(name)
    why = why_not(project, source, docs.get(name, []), [t for t in tables if t[1] == name])
    if why:
        raise SharingError(why, 409, "not_offered")
    return source


def _document_paths(docs: list) -> list[str]:
    """The documents of one source that may leave: none with a private key, none another PC gave."""
    return [path for path, ext, key in docs if not key and "subscribed" not in path.split("/")[:-1]]


def options(project: Project) -> dict:
    docs, tables = _warehouse(project)
    configured = _configured(project)
    found = []
    for name, source in configured.items():
        mine = docs.get(name, [])
        count = len(_document_paths(mine))
        why = why_not(project, source, mine, [t for t in tables if t[1] == name])
        if not why and not count:
            why = NOT_SYNCED
        elif not why and count > MAX_DOCS:
            why = f"문서가 {MAX_DOCS}개를 넘습니다."
        found.append({"ref": name, "ok": not why, "reason": why, "documents": count})
    listed = []
    for table, source, origin, rows in tables:
        why = why_not(project, configured.get(source), docs.get(source, []), [t for t in tables if t[1] == source])
        if origin == ".git (commit log)":
            why = NOT_REPO
        listed.append({"ref": table, "source": source, "rows": rows or 0, "ok": not why, "reason": why})
    return {"sources": found, "tables": listed}


# --- source documents -------------------------------------------------------------------------------

def _text(con, source: str, path: str) -> str:
    rows = con.execute("SELECT content FROM docs.chunks WHERE source = ? AND path = ? ORDER BY start_line, chunk_id",
                       [source, path]).fetchall()
    return redact("\n".join(r[0] or "" for r in rows))[0]


def split(data: bytes, most: int) -> list[bytes]:
    """`data` in parts of at most `most` bytes, cut at line ends where a line fits."""
    parts, held = [], b""
    for line in data.splitlines(keepends=True):
        while len(line) > most:  # one line longer than a part: cut between characters
            cut = most
            while cut > 0 and line[cut] & 0xC0 == 0x80:
                cut -= 1
            parts, held, line = parts + ([held] if held else []) + [line[:cut or most]], b"", line[cut or most:]
        if len(held) + len(line) > most:
            parts, held = parts + [held], b""
        held += line
    return parts + [held] if held else parts


def _documents(project: Project, source: str, paths: list[str]):
    """(path, [part bytes]) of each document that still holds text."""
    from .sched_wiki import warehouse

    if not project.warehouse.is_file():
        return
    with warehouse(project) as con:
        for path in paths:
            text = _text(con, source, path)
            if text.strip():
                yield path, split(text.encode("utf-8", "replace"), peer_shares.MAX_ITEM)


# --- table snapshots --------------------------------------------------------------------------------

def _masked(source: dict, table: str, columns: list[str]) -> list[str]:
    """The columns that do not leave: the rule of the sync (`ingest.Loader.register`), as configured now."""
    keep, drop = source.get("keep_columns") or [], source.get("drop_columns") or []

    def listed(column, patterns):
        names = (column.lower(), f"{table}.{column}".lower())
        return any(fnmatch.fnmatch(n, str(p).lower()) for p in patterns for n in names)

    return [c for c in columns if (sensitive_column(c) and not listed(c, keep)) or listed(c, drop)]


def _value(value):
    value = db.clean(value)
    if value is None:
        return ""
    if isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = redact(text[:db.MAX_CELL])[0]
    return "'" + text if text.startswith(FORMULA) else text


def _line(cells) -> bytes:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerow(cells)
    return out.getvalue().encode("utf-8", "replace")


def snapshot(project: Project, table: str) -> dict:
    """The frozen CSV of one table: {"source", "columns", "left_out", "rows", "rows_cut", "parts"}."""
    from .sched_wiki import warehouse

    docs, tables = _warehouse(project)
    found = next((t for t in tables if t[0] == table and t[2] != ".git (commit log)"), None)
    if found is None:
        raise SharingError(GONE, 404, "not_found")
    source = _checked_source(project, found[1], docs, tables)
    with warehouse(project) as con:
        names = [r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'raw' AND table_name = ? "
            "ORDER BY ordinal_position", [table]).fetchall()]
        left_out = _masked(source, table, names)
        columns = [c for c in names if c not in left_out][:MAX_COLUMNS]
        if not columns:
            raise SharingError("보낼 수 있는 열이 없습니다.", 409, "not_offered")
        head = _line([_value(c) for c in columns])
        cursor = con.execute(f"SELECT {', '.join(map(q, columns))} FROM raw.{q(table)} LIMIT {ROW_CAP + 1}")
        parts, held, size, count = [], [head], len(head), 0
        total = size
        rows = itertools.chain.from_iterable(iter(lambda: cursor.fetchmany(1000), []))
        for row in itertools.islice(rows, ROW_CAP):
            line = _line([_value(v) for v in row])
            if len(head) + len(line) > peer_shares.MAX_ITEM:
                raise SharingError("한 행이 너무 커서 넣을 수 없습니다.", 409, "too_large")
            if size + len(line) > peer_shares.MAX_ITEM:
                parts.append(b"".join(held))
                held, size = [head], len(head)
                total += len(head)
            held.append(line)
            size += len(line)
            total += len(line)
            count += 1
            if total > MAX_RAW_BYTES:
                raise SharingError("표가 너무 커서 넣을 수 없습니다.", 409, "too_large")
        cut = next(rows, None) is not None
        parts.append(b"".join(held))
    return {"source": found[1], "columns": columns, "left_out": left_out, "rows": count, "rows_cut": cut,
            "parts": parts}


def folder(project: Project, sid: str) -> Path:
    return project.local / "peer" / "raw" / sid


def _file(project: Project, sid: str, rid: str, number: int) -> Path:
    return folder(project, sid) / f"{rid}-{number}.csv"


def _freeze(project: Project, sid: str, rid: str, made: dict) -> dict:
    """Write the parts of a snapshot; the fields of its entry."""
    for number, data in enumerate(made["parts"]):
        account.write_private(_file(project, sid, rid, number), data)
    for stale in folder(project, sid).glob(f"{rid}-*.csv"):
        if int(stale.stem.rsplit("-", 1)[1]) >= len(made["parts"]):
            stale.unlink(missing_ok=True)
    return {"id": rid, "kind": "table_snapshot", "source": made["source"], "columns": made["columns"],
            "rows": made["rows"], "rows_cut": made["rows_cut"],
            "parts": [{"size": len(d), "sha": hashlib.sha256(d).hexdigest()} for d in made["parts"]]}


def drop_files(project: Project, sid: str) -> None:
    shutil.rmtree(folder(project, sid), ignore_errors=True)


# --- preview, add, remove, refresh ------------------------------------------------------------------

def _plan(project: Project, sid: str, kind, ref) -> tuple[dict, object]:
    """(what the person is shown, with its confirm hash; what `add` stores)."""
    if kind not in KINDS or not isinstance(ref, str) or not ref or len(ref) > 400:
        raise SharingError("넣을 자료를 고르세요.")
    peer_shares.find(peer_shares.load(project), sid)
    if kind == "source_docs":
        docs, tables = _warehouse(project)
        _checked_source(project, ref, docs, tables)
        paths = _document_paths(docs.get(ref, []))
        if len(paths) > MAX_DOCS:
            raise SharingError(f"문서가 {MAX_DOCS}개를 넘어 넣을 수 없습니다.", 409, "too_large")
        files, held, total = [], [], 0
        for path, parts in _documents(project, ref, paths):
            size = sum(map(len, parts))
            total += size
            if total > MAX_RAW_BYTES:
                raise SharingError("글이 너무 커서 넣을 수 없습니다.", 409, "too_large")
            files.append({"name": path, "size": size, "parts": len(parts)})
            held.append([path, [hashlib.sha256(p).hexdigest() for p in parts]])
        if not files:
            raise SharingError(NOT_SYNCED, 409, "not_offered")
        shown = {"documents": len(files)}
        stored = [path for path, _ in held]
    else:
        made = snapshot(project, ref)
        many = len(made["parts"])
        files = [{"name": f"{ref}.csv" + (f" ({n}/{many})" if many > 1 else ""), "size": len(d)}
                 for n, d in enumerate(made["parts"], 1)]
        held = [hashlib.sha256(d).hexdigest() for d in made["parts"]]
        total = sum(map(len, made["parts"]))
        shown = {k: made[k] for k in ("columns", "left_out", "rows", "rows_cut")}
        stored = made
    confirm = hashlib.sha256(json.dumps([sid, kind, ref, held], ensure_ascii=False).encode("utf-8", "replace"))
    return {"kind": kind, "ref": ref, "files": files, "bytes": total, "confirm": confirm.hexdigest(), **shown}, stored


def preview(project: Project, sid: str, kind, ref) -> dict:
    return _plan(project, sid, kind, ref)[0]


def add(project: Project, sid: str, data: dict) -> dict:
    """Add one raw entry, only with the hash of the list the person saw."""
    kind, ref, confirm = data.get("kind"), data.get("ref"), data.get("confirm")
    if not isinstance(confirm, str) or not confirm:
        raise SharingError("보낼 목록을 확인해야 넣을 수 있습니다.", 400, "confirm")
    shown, stored = _plan(project, sid, kind, ref)
    if confirm != shown["confirm"]:
        raise SharingError(STALE, 409, "stale")
    with wiki.lock(project):
        book = peer_shares.load(project)
        made = peer_shares.find(book, sid)
        held = made.get("raw") or []
        if any(r["kind"] == kind and r["ref"] == ref for r in held):
            raise SharingError("이미 넣은 자료입니다.", 409, "exists")
        if len(held) >= MAX_RAW:
            raise SharingError(f"원본 자료는 {MAX_RAW}개까지입니다.", 409, "full")
        rid = "r" + secrets.token_hex(5)
        fields = _freeze(project, sid, rid, stored) if kind == "table_snapshot" \
            else {"id": rid, "kind": kind, "paths": stored}
        entry = {**fields, "ref": ref, "at": _now(), "bytes": shown["bytes"]}
        made["raw"] = [*held, entry]
        peer_shares.save(project, book)
    return entry


def _entry(made: dict, rid: str) -> dict:
    found = next((r for r in made.get("raw") or [] if r["id"] == rid), None)
    if found is None:
        raise SharingError(GONE, 404, "not_found")
    return found


def remove(project: Project, sid: str, rid: str) -> dict:
    with wiki.lock(project):
        book = peer_shares.load(project)
        made = peer_shares.find(book, sid)
        entry = _entry(made, rid)
        made["raw"] = [r for r in made["raw"] if r is not entry]
        peer_shares.save(project, book)
        for file in folder(project, sid).glob(f"{entry['id']}-*.csv"):
            file.unlink(missing_ok=True)
    return entry


def refresh(project: Project, sid: str, rid: str) -> dict:
    """다시 만들기: freeze a table again."""
    entry = _entry(peer_shares.find(peer_shares.load(project), sid), rid)
    if entry["kind"] != "table_snapshot":
        raise SharingError("표만 다시 만들 수 있습니다.")
    made = snapshot(project, entry["ref"])
    with wiki.lock(project):
        book = peer_shares.load(project)
        share = peer_shares.find(book, sid)
        old = _entry(share, rid)
        new = {**_freeze(project, sid, rid, made), "ref": old["ref"], "at": _now(),
               "bytes": sum(map(len, made["parts"]))}
        share["raw"] = [new if r is old else r for r in share["raw"]]
        peer_shares.save(project, book)
    return new


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _usable(project: Project, entry: dict, docs: dict, tables: list) -> str:
    """Why an added entry is not sent now ("" when it is): the source may have changed since."""
    name = entry["ref"] if entry["kind"] == "source_docs" else entry.get("source")
    source = _configured(project).get(name)
    why = why_not(project, source, docs.get(name, []), [t for t in tables if t[1] == name])
    if not why and entry["kind"] == "table_snapshot" and _masked(source, entry["ref"], entry.get("columns", [])):
        why = "가리는 열이 바뀌었습니다. 다시 만들기를 누르세요."
    return why


def view(project: Project, made: dict) -> list[dict]:
    held = made.get("raw") or []
    if not held:
        return []
    docs, tables = _warehouse(project)
    out = []
    for entry in held:
        why = _usable(project, entry, docs, tables)
        more = {"count": len(entry.get("paths", []))} if entry["kind"] == "source_docs" \
            else {"rows": entry.get("rows", 0), "rows_cut": bool(entry.get("rows_cut")),
                  "count": len(entry.get("parts", []))}
        out.append({"id": entry["id"], "kind": entry["kind"], "ref": entry["ref"], "at": entry.get("at"),
                    "bytes": entry.get("bytes", 0), "ok": not why, "reason": why, **more})
    return out


# --- the items of a 묶음 ------------------------------------------------------------------------------

def _stamp(path: Path) -> tuple:
    try:
        found = path.stat()
    except OSError:
        return ()
    return found.st_mtime_ns, found.st_size


def entries(project: Project, sid: str, made: dict) -> dict:
    """{table key: (kind, title, display path, ref, sha, size, changed)} of the raw part of a 묶음."""
    held = made.get("raw") or []
    if not held:
        return {}
    cache = (str(project.root), sid, json.dumps(held, sort_keys=True), made["hide_sources"],
             peer_shares.MAX_ITEM, _stamp(project.warehouse), _stamp(project.config_path))
    if cache in _built:
        _built.move_to_end(cache)
        return _built[cache]
    docs, tables = _warehouse(project)
    found: dict = {}
    number = 0  # what a hidden name is called
    for entry in held:
        if _usable(project, entry, docs, tables):
            continue
        rid, hide, at = entry["id"], made["hide_sources"], entry.get("at", "")
        if entry["kind"] == "source_docs":
            here = set(_document_paths(docs.get(entry["ref"], [])))
            listed = [p for p in entry["paths"] if p in here]
            for path, parts in _documents(project, entry["ref"], listed):
                number += 1
                shown = f"자료 {number}" if hide else redact(f"{entry['ref']}/{path}")[0]
                for part, data in enumerate(parts):
                    tail = f" ({part + 1}/{len(parts)})" if len(parts) > 1 else ""
                    found[f"rawdoc:{rid}:{path}:{part}"] = (
                        "source_doc", shown.rsplit("/", 1)[-1] + tail, f"원본/{shown}{tail}",
                        f"{rid}/{entry['paths'].index(path)}/{part}", hashlib.sha256(data).hexdigest(), len(data), at)
        else:
            number += 1
            name = f"표 {number}" if hide else redact(entry["ref"])[0]
            for part, info in enumerate(entry.get("parts", [])):
                tail = f" ({part + 1}/{len(entry['parts'])})" if len(entry["parts"]) > 1 else ""
                found[f"rawtable:{rid}:{part}"] = ("table", name + tail, f"원본/{name}{tail}.csv",
                                                   f"{rid}/{part}", info["sha"], info["size"], at)
    _built[cache] = found
    while len(_built) > _BUILT_MOST:
        _built.popitem(last=False)
    return found


def data(project: Project, sid: str, made: dict, ref: str) -> bytes | None:
    """The bytes of one raw item, by the ref `entries` gave it."""
    rid, *rest = ref.split("/")
    entry = next((r for r in made.get("raw") or [] if r["id"] == rid and RAW_ID.fullmatch(rid)), None)
    if entry is None:
        return None
    try:
        if entry["kind"] == "table_snapshot":
            return _file(project, sid, rid, int(rest[0])).read_bytes()
        for _, parts in _documents(project, entry["ref"], [entry["paths"][int(rest[0])]]):
            return parts[int(rest[1])]
    except (OSError, IndexError, ValueError, duckdb.Error):
        return None
    return None

