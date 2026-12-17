"""What a paired PC can do here, one method per row of design agent §6.5 (the rows a publisher serves in
Phase 2). Everything takes the verified peer id and opaque ids only: a share id is looked up in the projects'
books, an item id in the list the grant's 묶음 covers right now. No path from a peer is ever used.

Refusals are `peer_wire.Refused(code)`: `not_found`, `revoked`, `unauthorized`, `busy`, `bad_request`.
"""
from __future__ import annotations

import base64
import json
import time
import traceback

from . import account, netaddr, peer, peer_edit, peer_inbox, peer_shares, peer_tls, peer_wire, share, wiki
from .config import Project

FEATURES = ["shares", "manifest", "items", "addresses", "bye", "proposals", "write"]
PAGE_ITEMS = 200
SEEN_EVERY = 60  # seconds between writes of a peer's `last_seen`
KEYS_FILE, KEEP_KEYS, KEYS_MOST = "keys.json", 30 * 86400, 500
THROTTLE = 10  # seconds between two identical audit lines of a flooding caller


def no(code: str) -> peer_wire.Refused:
    return peer_wire.Refused(code)


class PeerPort:
    def __init__(self, projects, addresses=lambda: ("", [], 0), clock: share.Clock | None = None, now=time.time,
                 edit=None):
        """`edit(project, function)`: runs a change to a project's pages under the app's edit lock and tells
        the index; the web layer gives it (this object is called in worker threads and has no hubs)."""
        self.edit = edit or (lambda project, function: function())
        self.projects = projects  # () -> [Project]
        self.addresses = addresses  # () -> (host, ips, port) of this PC's listener
        self.clock, self.wall = clock, now
        self.cache = peer_shares.Cache()
        self.reads: dict[tuple, list] = {}  # (peer, share) -> [count, bytes, project]
        self.seen: dict[str, float] = {}
        self.noted: dict[tuple, float] = {}

    # --- who -------------------------------------------------------------------------------------

    def peer_key(self, peer_id: str) -> bytes | None:
        """The public key of an active paired PC."""
        record = peer.get_peer(peer_id)
        if record is None or record.get("state") != "active":
            return None
        try:
            return peer_wire.unb64(record["public_key"], 32)
        except (KeyError, ValueError):
            return None

    def pair_key(self, invite: str, peer_id: str) -> bytes | None:
        """The public key of the pairing request a poll is signed with."""
        record = peer.pending_for_invite(invite, peer_id, self.wall())
        try:
            return peer_wire.unb64(record["public_key"], 32) if record else None
        except (KeyError, ValueError):
            return None

    def touch(self, peer_id: str) -> None:
        now = self.wall()
        if now - self.seen.get(peer_id, 0) >= SEEN_EVERY:
            self.seen[peer_id] = now
            peer.update_peer(peer_id, last_seen=peer_shares.iso(now))

    def _now(self) -> float:
        return peer_shares.now(self.clock)

    # --- audit -----------------------------------------------------------------------------------

    def _name(self, peer_id: str) -> str:
        record = peer.get_peer(peer_id) if peer_id else None
        return record.get("name", "") if record else ""

    def audit(self, action: str, peer_id: str = "", **fields) -> None:
        fields.setdefault("name", self._name(peer_id))
        peer.audit(action, peer=peer_id, **fields)

    def refused(self, code: str, peer_id: str = "", address: str = "") -> None:
        """One line per refusal; a flood of the same one is written once in ten seconds."""
        now = self.wall()
        key = (peer_id or address, code)
        if code == "rate" and now - self.noted.get(key, 0) < THROTTLE:
            return
        if len(self.noted) > 2000:
            self.noted.clear()
        self.noted[key] = now
        self.audit("refused", peer_id, code=code, address=address)

    def flush(self) -> None:
        """Write the pulls counted since the last time (one line a share, not one a file)."""
        reads, self.reads = self.reads, {}
        for (peer_id, sid), (count, size, project) in reads.items():
            self.audit("read.item", peer_id, share=sid, count=count, bytes=size, project=project)

    # --- before pairing ---------------------------------------------------------------------------

    def hello(self, invite: str = "") -> dict:
        """Protocol and features; nothing about the PC or the person (§6.5). Only a caller that names an open
        invite (it holds the code) also gets the public keys it needs to compute the pairing proof."""
        found = {"proto": [peer_wire.PROTO], "features": FEATURES}
        if isinstance(invite, str) and len(invite) == 16 and peer.open_invite(invite, self.wall()) is not None:
            mine = peer.identity(create=True)
            found.update(id=mine["id"], public_key=peer_wire.b64(peer_tls.public_key(mine)),
                         box_key=peer_wire.b64(peer_tls.box_public(mine)))
        return found

    @staticmethod
    def _pair_body(body: dict) -> dict:
        try:
            out = {"invite": body["invite"], "nonce": body["nonce"], "proof": body["proof"],
                   "public_key": peer_wire.unb64(body["public_key"], 32),
                   "box_key": peer_wire.unb64(body["box_key"], 32), "cert_sha256": body["cert_sha256"]}
            assert isinstance(out["invite"], str) and len(out["invite"]) == 16 and set(out["invite"]) <= peer_wire.HEX64
            assert isinstance(out["nonce"], str) and len(out["nonce"]) == 32 and set(out["nonce"]) <= peer_wire.HEX64
            assert peer_wire.is_sha(out["proof"]) and peer_wire.is_sha(out["cert_sha256"])
            out["name"] = peer.clean_name(body["name"], "이름 없는 PC")
            back = body.get("return")
            out["return"] = _addresses(back) if back is not None else None
        except (KeyError, TypeError, ValueError, AssertionError):
            raise no("bad_request") from None
        return out

    def pair(self, body: dict, address: str) -> dict:
        """§6.3 step 2-3: a valid invite and a right proof store a request that waits for the person."""
        data, now = self._pair_body(body), self.wall()
        invite = peer.open_invite(data["invite"], now)
        if invite is None:
            raise no("unauthorized")
        mine = peer.identity(create=True)
        their_id = peer_wire.peer_id(data["public_key"])
        text = peer_wire.transcript(data["invite"], data["nonce"], peer_tls.public_key(mine),
                                    peer_tls.cert_sha256(mine), data["public_key"], data["cert_sha256"],
                                    data["box_key"])
        secret = peer.invite_secret(invite)
        if their_id == mine["id"] or not peer_wire.proof_ok(secret, text, data["proof"]):
            peer.invite_failed(data["invite"], now)
            raise no("unauthorized")
        digits = peer_wire.confirm_digits(secret, text)
        try:
            peer.add_pending(data["invite"], {
                "peer": their_id, "name": data["name"], "public_key": peer_wire.b64(data["public_key"]),
                "box_key": peer_wire.b64(data["box_key"]), "cert_sha256": data["cert_sha256"],
                "return": data["return"], "address": address, "digits": digits}, now)
        except peer.Full:
            raise no("busy") from None
        except KeyError:
            raise no("unauthorized") from None
        self.audit("pair.request", their_id, name=data["name"], address=address)
        host, ips, port = self.addresses()
        return {"state": "waiting", "digits": digits, "id": mine["id"], "name": peer.settings()["name"],
                "public_key": peer_wire.b64(peer_tls.public_key(mine)),
                "box_key": peer_wire.b64(peer_tls.box_public(mine)), "cert_sha256": peer_tls.cert_sha256(mine),
                "addresses": [host, *ips] if host else ips, "port": port}

    def pair_state(self, invite: str, peer_id: str) -> dict:
        record = peer.pending_for_invite(invite, peer_id, self.wall())
        if record is None:
            raise no("not_found")
        found = {"state": record["state"]}
        if record["state"] == "approved":
            found["shares"] = self.shares(peer_id)["shares"] if self.peer_key(peer_id) else []
        return found

    # --- what is granted -------------------------------------------------------------------------

    def _books(self):
        for project in self.projects():
            try:
                yield project, peer_shares.load(project)
            except peer_shares.SharingError:
                continue  # a damaged book gives nothing

    def shares(self, peer_id: str) -> dict:
        now, out = self._now(), []
        for _, book in self._books():
            by_id = {s["id"]: s for s in book["shares"]}
            for grant in book["grants"]:
                made = by_id.get(grant.get("share"))
                if grant.get("peer") == peer_id and made and peer_shares.live(grant, now):
                    out.append({"id": made["id"], "name": made["name"], "level": grant["level"], "ai": made["ai"],
                                "expires": peer_shares.view_grant(grant)["expires"]})
        return {"shares": out}

    def _granted(self, peer_id: str, sid: str) -> tuple[Project, dict, dict]:
        """(project, 묶음, grant) the caller may use now. A share it never had is `not_found`; one that
        ended is `revoked`."""
        now = self._now()
        for project, book in self._books():
            made = next((s for s in book["shares"] if s["id"] == sid), None)
            grant = next((g for g in book["grants"] if g.get("share") == sid and g.get("peer") == peer_id), None)
            if grant is None:
                continue
            if made is None or not peer_shares.live(grant, now):
                raise no("revoked")
            return project, made, grant
        raise no("not_found")

    def _items(self, project: Project, sid: str, grant: dict) -> list:
        now = self._now()
        return sorted((i for i in peer_shares.build_items(project, sid, self.cache)
                       if peer_shares.effective_item(grant, i, now) >= 1), key=lambda i: i.id)

    def manifest(self, peer_id: str, sid: str, after: str = "") -> dict:
        """§7.1: the whole list in pages of 200 by item id (the caller drops what is not listed), plus the
        ids that left the 묶음 on the first page."""
        if after and not peer_shares.ITEM_ID.fullmatch(after):
            raise no("not_found")
        project, made, grant = self._granted(peer_id, sid)
        items = self._items(project, sid, grant)
        removed = peer_shares.gone(project, sid, [i.id for i in items]) if not after else []
        rest = [i for i in items if i.id > after]
        page = rest[:PAGE_ITEMS]
        if not after:
            self.flush()
            self.audit("read.manifest", peer_id, share=sid, count=len(items), project=project.root.name)
        more = len(rest) > len(page)
        return {"share": {"name": made["name"], "level": grant["level"], "ai": made["ai"]},
                "items": [{"id": i.id, "kind": i.kind, "title": i.title, "path": i.path, "sha": i.sha,
                           "size": i.size, "changed": i.changed} for i in page],
                "removed": removed, "more": more, "cursor": page[-1].id if more else None}

    def item(self, peer_id: str, sid: str, iid: str, have: str = "") -> tuple[bytes | None, str, str]:
        """(bytes or None when the caller has them, content type, sha)."""
        if not peer_shares.ITEM_ID.fullmatch(iid):
            raise no("not_found")
        project, _, grant = self._granted(peer_id, sid)
        found = next((i for i in self._items(project, sid, grant) if i.id == iid), None)
        if found is None:
            raise no("not_found")
        kind = {"note": "text/markdown; charset=utf-8", "report": "application/json",
                "source_doc": "text/plain; charset=utf-8", "table": "text/csv; charset=utf-8",
                "picture": "application/octet-stream"}[found.kind]
        if have == found.sha:
            return None, kind, found.sha
        data = peer_shares.item_data(project, sid, found, self.cache)
        if data is None or len(data) > peer_shares.MAX_ITEM:
            raise no("not_found")
        count = self.reads.setdefault((peer_id, sid), [0, 0, project.root.name])
        count[0] += 1
        count[1] += len(data)
        if count[0] >= PAGE_ITEMS:
            self.flush()
        return data, kind, found.sha

    # --- the other PC speaks of itself -------------------------------------------------------------

    # --- idempotency: a repeated send is answered with the first result (§6.8) ---------------------------

    def _repeated(self, peer_id: str, body: dict) -> bool:
        key = body.get("key")
        if not (isinstance(key, str) and len(key) == 32 and set(key) <= peer_wire.HEX64):
            return False
        return key in self._keys().get(peer_id, {})

    def _keys(self) -> dict:
        data = wiki.read_json(peer.folder() / KEYS_FILE).get("keys")
        horizon = self.wall() - KEEP_KEYS
        return {who: {k: at for k, at in held.items() if at > horizon} for who, held in data.items()
                if isinstance(held, dict)} if isinstance(data, dict) else {}

    def _remember(self, peer_id: str, body: dict) -> None:
        key = body.get("key")
        if not (isinstance(key, str) and len(key) == 32 and set(key) <= peer_wire.HEX64):
            return
        found = self._keys()
        held = {**found.get(peer_id, {}), key: self.wall()}
        found[peer_id] = dict(list(held.items())[-KEYS_MOST:])
        peer._secure_folder()
        account.write_private(peer.folder() / KEYS_FILE, json.dumps({"keys": found}).encode("utf-8"))

    def addresses_changed(self, peer_id: str, body: dict) -> dict:
        if self._repeated(peer_id, body):
            return {"ok": True}
        try:
            found = _addresses(body)
        except (KeyError, TypeError, ValueError):
            raise no("bad_request") from None
        record = peer.get_peer(peer_id) or {}
        fields = {"host": found["host"], "addresses": found["ips"], "port": found["port"]}
        if record.get("return"):
            fields["return"] = found
        peer.update_peer(peer_id, **fields)
        self._remember(peer_id, body)
        return {"ok": True}

    def bye(self, peer_id: str, body: dict) -> dict:
        """The caller ends one subscription (`share`) or the pairing."""
        if self._repeated(peer_id, body):
            return {"ok": True}
        sid = body.get("share")
        if sid is not None:
            if not (isinstance(sid, str) and peer_shares.SHARE_ID.fullmatch(sid)):
                raise no("not_found")
            project, _, _ = self._granted(peer_id, sid)
            peer_shares.set_grant(project, peer_id, sid, 0, None, by="peer")
            self.audit("grant.revoke", peer_id, share=sid, project=project.root.name)
            self._remember(peer_id, body)
            return {"ok": True}
        for project in self.projects():
            try:
                for held in peer_shares.revoke_peer(project, peer_id):
                    self.audit("grant.revoke", peer_id, share=held, project=project.root.name)
            except peer_shares.SharingError:
                pass
        peer.update_peer(peer_id, state="removed")
        self._remember(peer_id, body)
        return {"ok": True}

    # --- 제안 and 편집 (§7.2, §7.3) -----------------------------------------------------------------------

    def proposal(self, peer_id: str, sid: str, body: dict) -> dict:
        project, made, grant = self._granted(peer_id, sid)
        items = self._items(project, sid, grant)
        return peer_inbox.receive(project, made, grant, peer_id, body, items, self.projects(), self._now())

    def proposal_state(self, peer_id: str, pid: str) -> dict:
        return peer_inbox.state_of(self.projects(), peer_id, pid, self._now())

    def put_item(self, peer_id: str, sid: str, iid: str, body: dict) -> dict:
        def write() -> dict:  # the grant and the item are read under the lock the write holds
            project, made, grant = self._granted(peer_id, sid)
            found = next((i for i in self._items(project, sid, grant) if i.id == iid and i.kind == "note"), None)
            if found is None or peer_shares.effective(grant, iid, self._now()) < 4:
                raise no("not_found")
            try:
                return peer_edit.write(project, self.projects(), made, peer_id, found.ref, body, self._now())
            except wiki.WikiError:
                traceback.print_exc()
                raise no("bad_request") from None

        return self.edit(self._granted(peer_id, sid)[0], write)


def _addresses(given) -> dict:
    """{"host", "ips", "port"} from a caller: private or Tailscale addresses only; ValueError otherwise."""
    if not isinstance(given, dict):
        raise ValueError("addresses")
    host = given.get("host") or ""
    host = netaddr.clean_host(host) if host else ""
    ips = given.get("ips", [])
    if not isinstance(ips, list) or len(ips) > peer_wire.ADDRESSES_MOST:
        raise ValueError("addresses")
    ips = [ip for ip in ips if isinstance(ip, str) and netaddr.kind_of(ip) in ("lan", "tailscale")]
    port = given.get("port")
    if type(port) is not int or not 0 < port < 65536:
        raise ValueError("port")
    return {"host": host, "ips": ips, "port": port}
