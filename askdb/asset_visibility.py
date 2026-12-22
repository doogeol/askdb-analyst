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
    if not any(e.get("related") or any(isinstance(x, dict) and x.get("image") for x in e.get("evidence") or [])
               for e in entries):
        return entries
    hidden = load(root)["hidden"]
    if not hidden:
        return entries
    for entry in entries:
        removed, kept, pictures = [], [], set()
        for position, item in enumerate(relpics.stored(entry), 1):
            record = hidden.get(asset_id(item)) or hidden.get(_key(cid, entry["id"], item, "output"))
            if not record:
                kept.append(item)
                continue
            info = {k: record[k] for k in ("scope", "kind", "actor", "at")}
            removed.append({**info, "id": item["id"], "position": position})
            if item.get("kind") == "image":
                pictures.add(item.get("sha"))
        # Evidence and slide export can otherwise fetch the same picture independently.
        # Preserve the source text, citation numbers, and the user's own uploaded files.
        suppressed = []
        for proof in entry.get("evidence") or []:
            sha = proof.get("image") if isinstance(proof, dict) else None
            if isinstance(sha, str) and (sha in pictures or "image:" + sha in hidden):
                suppressed.append(proof.pop("image"))
        if removed or suppressed:
            revision = json.dumps([removed, suppressed]).encode()
            entry["asset_revision"] = hashlib.sha256(revision).hexdigest()[:16]
        else:
            continue
        if removed:
            entry["related"], entry["related_hidden"] = kept, removed
            if isinstance(entry.get("related_found"), int):
                entry["related_found"] = max(0, entry["related_found"] - len(pictures))
        ids = {r["id"] for r in removed} | {relpics.short(sha) for sha in suppressed}
        if entry.get("text"):
            entry["text"] = relpics.MARKER.sub(
                lambda m: "" if relpics.short(next(v for v in m.groups() if v).lower()) in ids else m[0], entry["text"])
    return entries


def impact(project, store, item: dict) -> dict:
    return impact_many(project, store, [item])


def impact_many(project, store, items: list[dict]) -> dict:
    """A single pass counts each affected answer only once, even if several pictures match."""
    keys = {asset_id(i) for i in items}

    def matches(entry):
        return (any(asset_id(i) in keys for i in relpics.stored(entry)) or
                any(isinstance(i, dict) and "image:" + str(i.get("image")) in keys for i in entry.get("evidence") or []))

    answers = sum(matches(entry) for node in store.tree()[1] if node["type"] == "chat"
                  for entry in store._backwards(node["id"]))
    uses = 0
    if project.warehouse.is_file():
        with relpics._connect(project.warehouse) as con:
            shas = [i["sha"] for i in items if i["kind"] == "image"]
            if shas:
                uses = con.execute("SELECT count(*) FROM docs.image_uses WHERE image_sha IN (SELECT unnest(?))",
                                   [shas]).fetchone()[0]
            uses += sum(_matches(con, i) for i in items if i["kind"] == "table")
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
    return change_many(project, cid, eid, [item], scope, hidden)


def change_many(project, cid, eid, items: list[dict], scope: str, hidden: bool) -> dict:
    """One state update and at most one warehouse copy, even for a full answer of pictures."""
    from . import model

    catalog = scope == "source"
    with _WRITE, model.locked(project) if catalog else contextlib.nullcontext():
        old = load(project.root)
        state = {**old, "hidden": old["hidden"].copy(), "history": old["history"].copy()}
        changes = {}
        at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        for item in items:
            key = _key(cid, eid, item, scope)
            if hidden == (key in state["hidden"]):
                continue
            event = {"scope": scope, "id": item["id"], "kind": item["kind"], "actor": "로컬 사용자",
                     "at": at, "hidden": hidden}
            record = dict(event)
            if hidden:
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
            changes[key] = record
        if not changes:
            return {"changed": False, "changed_ids": [], "sync_needed": False}
        state["revision"] += int(catalog)
        _save(project.root, state)
        if hidden and catalog and project.warehouse.is_file():
            try:
                model.patch_locked(project, lambda con: apply(con, changes))
            except Exception:
                _save(project.root, old)
                raise
    return {"changed": True, "changed_ids": [r["id"] for r in changes.values()], "sync_needed": catalog and not hidden}


def catalog(root: Path) -> dict:
    """A source exclusion remains recoverable even after its initiating chat was deleted."""
    state = load(root)

    def public(event):
        return {k: event[k] for k in ("id", "scope", "kind", "actor", "at", "hidden")}

    return {"items": [dict(public(record), token=key) for key, record in state["hidden"].items()
                      if record["scope"] == "source"],
            "history": [public(event) for event in reversed(state["history"][-100:])]}
