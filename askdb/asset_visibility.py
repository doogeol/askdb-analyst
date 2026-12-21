"""Reversible exclusions of answer pictures and reconstructed tables.

An output mask belongs to one answer. A catalog mask follows an image's bytes or a
document table's position and preview hash. Neither edits the stored chat or source file.
Only identifiers and local audit metadata are written here, never the removed content.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import threading
import uuid
from pathlib import Path

from . import osdep, relpics

_WRITE = threading.Lock()


def _path(root: Path) -> Path:
    return root / "local" / "asset-visibility.json"


def load(root: Path) -> dict:
    path = _path(root)
    if any(os.path.lexists(p) and osdep.is_link(p) for p in (path.parent, path)):
        raise OSError("제외 기록의 경로를 확인하세요.")
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"hidden": {}, "history": [], "revision": 0}
    if not isinstance(state, dict) or not isinstance(state.get("hidden"), dict):
        raise ValueError("제외 기록을 읽을 수 없습니다.")
    return state


def _save(root: Path, state: dict) -> None:
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(state, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        osdep.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def asset_id(item: dict) -> str:
    if item.get("kind") == "image":
        return "image:" + str(item.get("sha"))
    doc = item.get("doc") or {}
    coords = [doc.get("source"), doc.get("path"), item.get("table"), item.get("hash")]
    return "table:" + hashlib.sha256(json.dumps(coords).encode()).hexdigest()


def _key(cid, eid, item, scope) -> str:
    return asset_id(item) if scope == "source" else f"output:{cid}:{eid}:{item['id']}"


def visible(root: Path, cid: str, entries: list[dict]) -> list[dict]:
    """Called on a newly decoded list. Share, Markdown and wiki read the same list as chat."""
    if not any(e.get("related") for e in entries):
        return entries
    hidden = load(root)["hidden"]
    if not hidden:
        return entries
    for entry in entries:
        removed, kept = [], []
        for item in relpics.stored(entry):
            record = hidden.get(asset_id(item)) or hidden.get(_key(cid, entry["id"], item, "output"))
            if not record:
                kept.append(item)
                continue
            removed.append({k: record[k] for k in ("scope", "kind", "actor", "at")} | {"id": item["id"]})
        if not removed:
            continue
        entry["related"], entry["related_hidden"] = kept, removed
        entry["asset_revision"] = hashlib.sha256(json.dumps(removed).encode()).hexdigest()[:16]
        ids = {r["id"] for r in removed}
        if entry.get("text"):
            entry["text"] = relpics.MARKER.sub(
                lambda m: "" if relpics.short(next(v for v in m.groups() if v).lower()) in ids else m[0], entry["text"])
    return entries


def impact(project, store, item: dict) -> dict:
    key = asset_id(item)
    answers = sum(any(asset_id(i) == key for i in relpics.stored(entry))
                  for node in store.tree()[1] if node["type"] == "chat" for entry in store._read(node["id"]))
    uses = 0
    if project.warehouse.is_file():
        with relpics._connect(project.warehouse) as con:
            if item["kind"] == "image":
                uses = con.execute("SELECT count(*) FROM docs.image_uses WHERE image_sha=?", [item["sha"]]).fetchone()[0]
            else:
                uses = int(_matches(con, item))
    return {"answers": answers, "uses": uses}


def _matches(con, item: dict) -> bool:
    """An unrelated table inserted at a previously excluded position must stay visible."""
    source, path = item["doc"]["source"], item["doc"]["path"]
    args = [source, path, item["table"]]
    where = "WHERE source=? AND path=? AND table_id=?"
    row = con.execute("SELECT header FROM docs.tables " + where, args).fetchone()
    if not row:
        return False
    cells = con.execute(f"SELECT cells FROM docs.table_rows {where} ORDER BY row_no LIMIT {relpics.TABLE_ROWS}",
                        args).fetchall()
    return relpics.preview(row[0], cells)[2] == item["hash"]


def apply(con, hidden: dict) -> None:
    """Remove only derived records. Originals and extraction ledgers remain available for restore."""
    pictures, chunks = [], set()
    for record in hidden.values():
        if record["scope"] != "source":
            continue
        if record["kind"] == "image":
            pictures.append(record["sha"])
            continue
        if not _matches(con, record):
            continue
        source, path, number = record["doc"]["source"], record["doc"]["path"], record["table"]
        chunks.update(c for c, in con.execute(
            "SELECT chunk_id FROM docs.chunks WHERE source=? AND path=? AND ends_with(content, ?)",
            [source, path + "#tables", f"\n(표 id: {number})"]).fetchall())
        for table in ("docs.tables", "docs.table_rows"):
            con.execute(f"DELETE FROM {table} WHERE source=? AND path=? AND table_id=?", [source, path, number])
    if pictures:
        chunks.update(c for c, in con.execute(
            "SELECT chunk_id FROM docs.image_uses WHERE image_sha IN (SELECT unnest(?)) AND chunk_id IS NOT NULL",
            [pictures]).fetchall())
        con.execute("UPDATE docs.tables SET images=list_filter(images, lambda x: NOT list_contains(?, x)) "
                    "WHERE list_has_any(images, ?)", [pictures, pictures])
        for table in ("docs.images", "docs.image_facts", "docs.image_uses"):
            con.execute(f"DELETE FROM {table} WHERE image_sha IN (SELECT unnest(?))", [pictures])
    if chunks:
        from . import model

        for table in ("docs.chunks", "docs.chunk_meta", "docs.terms", "docs.chunk_keys"):
            if relpics._has(con, table):
                con.execute(f"DELETE FROM {table} WHERE chunk_id IN (SELECT unnest(?))", [sorted(chunks)])
        if relpics._has(con, "docs.idf"):
            con.execute(model.IDF_SQL)


def change(project, cid, eid, item: dict, scope: str, hidden: bool) -> dict:
    """Persist before patching the catalog so an in-flight reader also sees the exclusion."""
    from . import model

    key = _key(cid, eid, item, scope)
    catalog = scope == "source"
    with _WRITE, model.locked(project) if catalog else contextlib.nullcontext():
        state = load(project.root)
        if hidden == (key in state["hidden"]):
            return {"changed": False}
        event = {"scope": scope, "id": item["id"], "kind": item["kind"], "actor": "로컬 사용자",
                 "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "hidden": hidden}
        old = dict(state["hidden"])
        if hidden:
            record = dict(event)
            if catalog:
                if item["kind"] == "image":
                    record["sha"] = item["sha"]
                else:
                    record.update(table=item["table"], hash=item["hash"],
                                  doc={k: item["doc"][k] for k in ("source", "path")})
            state["hidden"][key] = record
        else:
            del state["hidden"][key]
        state["history"].append(dict(event, key=key))
        state["revision"] += int(catalog)
        _save(project.root, state)
        if hidden and catalog and project.warehouse.is_file():
            try:
                model.patch_locked(project, lambda con: apply(con, {key: record}))
            except Exception:
                state["hidden"] = old
                state["history"].pop()
                state["revision"] -= 1
                _save(project.root, state)
                raise
    return {"changed": True, "sync_needed": catalog and not hidden}


def catalog(root: Path) -> dict:
    """A source exclusion remains recoverable even after its initiating chat was deleted."""
    state = load(root)

    def public(event):
        return {k: event[k] for k in ("id", "scope", "kind", "actor", "at", "hidden")}

    return {"items": [dict(public(record), token=key) for key, record in state["hidden"].items()
                      if record["scope"] == "source"],
            "history": [public(event) for event in reversed(state["history"][-100:])]}
