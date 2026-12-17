"""Sends that wait for the other PC (design agent §6.8): `bye`, address notices (Phase 3 adds proposals and
writes). One file a send, with an idempotency key the receiver remembers for 30 days; the same backoff as
pulls; after 30 days it is shown as 보내지 못했습니다. Two boxes: a project's (`local/peer/outbox`) and the
account's (`peer/outbox`, sends that belong to no project).
"""
from __future__ import annotations

import datetime as dt
import json
import random
import re
import secrets
import time
from pathlib import Path

from . import account, peer_transport, wiki

OUTBOX_ID = re.compile(r"o[0-9a-f]{12}")
MOST, MOST_BYTES = 200, 50_000_000
KEEP_SECONDS = 30 * 86400
STEPS = (60, 300, 900, 3600)
KINDS = {"bye": "구독 끊기 알림", "addresses": "새 주소 알림", "proposal": "제안", "edit": "편집"}
FAILED_WORD = "보내지 못했습니다"


def backoff(fails: int, rng=random.random) -> float:
    """1m, 5m, 15m, 1h, then hourly, each ±10 % (§6.8)."""
    delay = STEPS[min(max(fails, 1), len(STEPS)) - 1]
    return delay * (0.9 + 0.2 * rng())


def iso(moment: float) -> str:
    return dt.datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


def target(record: dict) -> dict:
    """What a send needs of a peer, kept with it (the peer may be removed meanwhile)."""
    back = record.get("return") if isinstance(record.get("return"), dict) else None
    return {"id": record.get("id") or record.get("peer"), "name": record.get("name"),
            "public_key": record.get("public_key"), "cert_sha256": record.get("cert_sha256"),
            "host": (back or record).get("host") or "",
            "addresses": (back.get("ips") if back else record.get("addresses")) or [],
            "port": (back or record).get("port")}


class Outbox:
    def __init__(self, folder: Path, now=time.time, rng=random.random, hook=None, current=None):
        """`hook(entry, answer, failure)` is told of a `proposal` or `edit` send; "done" drops it, "failed"
        keeps it as 보내지 못했습니다, None waits and tries again. `current(to)`: where the PC is now."""
        self.folder, self.now, self.rng = folder, now, rng
        self.hook, self.current = hook, current

    def entries(self) -> list[dict]:
        if not self.folder.is_dir():
            return []
        found = []
        for path in self.folder.glob("o*.json"):
            if OUTBOX_ID.fullmatch(path.stem):
                data = wiki.read_json(path)
                if data.get("id") == path.stem and isinstance(data.get("to"), dict):
                    found.append(data)
        return sorted(found, key=lambda e: (e.get("created", 0), e["id"]))

    def _save(self, entry: dict) -> None:
        account.write_private(self.folder / f"{entry['id']}.json",
                              json.dumps(entry, ensure_ascii=False).encode("utf-8", "replace"))

    def drop(self, oid: str) -> None:
        if OUTBOX_ID.fullmatch(oid):
            (self.folder / f"{oid}.json").unlink(missing_ok=True)

    def get(self, oid) -> dict | None:
        return next((e for e in self.entries() if e["id"] == oid), None)

    def retry(self, oid) -> bool:
        entry = self.get(oid)
        if entry is None:
            return False
        self._save({**entry, "state": "waiting", "created": self.now(), "fails": 0, "next_try": self.now()})
        return True

    def add(self, kind: str, to: dict, path: str, body: dict, key: str | None = None,
            method: str = "POST", more: dict | None = None) -> dict | None:
        """None when the box is full (200 items, 50 MB)."""
        held = self.entries()
        entry = {**(more or {}), "id": "o" + secrets.token_hex(6), "kind": kind, "to": to, "method": method, "path": path,
                 "body": {**body, "key": key or secrets.token_hex(16)}, "created": self.now(), "fails": 0,
                 "next_try": self.now(), "state": "waiting"}
        size = sum(len(json.dumps(e, ensure_ascii=False)) for e in held) + len(json.dumps(entry, ensure_ascii=False))
        if len(held) >= MOST or size > MOST_BYTES:
            return None
        self._save(entry)
        return entry

    async def flush(self, client: peer_transport.Client, force: bool = False) -> int:
        """Send what is due. A `bye` the other side no longer recognises is delivered (it has forgotten us)."""
        sent = 0
        for entry in self.entries():
            now = self.now()
            if entry["state"] == "failed":
                if now - entry.get("created", 0) > 2 * KEEP_SECONDS:
                    self.drop(entry["id"])
                continue
            if now - entry.get("created", 0) > KEEP_SECONDS:
                self._save({**entry, "state": "failed"})
                continue
            if not force and entry.get("next_try", 0) > now:
                continue
            to = self.current(entry["to"]) if self.current else entry["to"]
            try:
                answer = await client.call(to, entry["method"], entry["path"], body=entry["body"])
            except peer_transport.Failed as exc:
                if self.get(entry["id"]) is None:  # a late answer settled it while this try waited
                    continue
                if not self.settle(entry, failure=exc):
                    fails = entry.get("fails", 0) + 1
                    self._save({**entry, "fails": fails, "next_try": self.now() + backoff(fails, self.rng),
                                "error": exc.text})
                continue
            self.settle(entry, answer)
            sent += 1
        return sent

    def settle(self, entry: dict, answer=None, failure: peer_transport.Failed | None = None) -> bool:
        """What the other PC's answer, direct or late from a box, does to a send; False: it goes on waiting."""
        told = self.hook if self.hook and entry["kind"] in ("proposal", "edit") else None
        if failure is None:
            if told:
                told(entry, answer, None)
        elif told and (verdict := told(entry, None, failure)):
            if verdict == "failed":
                self._save({**entry, "state": "failed", "error": failure.text})
                return True
        elif not (entry["kind"] == "bye" and failure.code in ("unauthorized", "revoked", "not_found")):
            return False
        self.drop(entry["id"])
        return True

    def views(self) -> list[dict]:
        out = []
        for entry in self.entries():
            failed = entry["state"] == "failed"
            who = entry["to"].get("name") or ""
            out.append({"id": entry["id"], "sid": entry.get("sid"),
                        "title": f"{who}에게 {KINDS.get(entry['kind'], '전송')}".strip(), "kind": entry["kind"],
                        "action": entry["path"], "state": entry["state"],
                        "state_word": FAILED_WORD if failed else "상대 PC를 기다리는 중",
                        "next_try": None if failed else iso(entry.get("next_try", self.now()))})
        return out
