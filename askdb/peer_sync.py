"""내 구독 (design agent §6.7, §6.8, §7.1, §8.3): the subscriptions of a project, their pulls, the retry clock, the
quotas and the sends that wait (`bye`, address notices). `peer_copy` reads what is written here; the routes
are `web_peersubs`.

Everything that changes `subs.json` or a copy runs on the event loop between awaits, so no two writers meet.
A pull: the whole list (manifest pages), compare with the copy, fetch what changed, verify size and hash, write
under a name made from the item's id, drop what is no longer listed. What the other PC sends is data only.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import random
import secrets
import shutil
import time
import traceback
from pathlib import Path

from . import account, peer, peer_copy, peer_join, peer_outbox, peer_transport, peer_wire, sched_when, wiki
from .config import Project

PASS = 30
ITEM_MOST = 20_000_000
QUOTA_MB = 500
CACHE_MOST = 50_000_000  # level 1
CACHE_DAYS = 7
MIN_FREE = 500_000_000  # a pull stops before writing on a disk this full
PAGES_MOST, ITEMS_MOST = 100, 10_000
RATE_TRIES, RATE_WAIT = 30, 10
SUBS_MOST = 100
KINDS = ("note", "picture", "report", "source_doc", "table")
ENDED = ("ended", "unpaired")
WORDS = {"waiting": "상대 PC가 꺼져 있어 기다리는 중", "ended": "공유가 끝났습니다",
         "unpaired": "상대 PC가 연결을 끊었습니다. 다시 짝지어야 합니다", "address": "주소를 찾을 수 없습니다",
         "cert": "상대 PC의 인증서가 바뀌었습니다", "clock": peer_transport.TEXTS[peer_transport.CLOCK],
         "disk": "디스크 공간이 부족해 멈췄습니다", "error": "상대 PC의 답에 문제가 있어 다시 시도합니다"}
NEWER = "상대 askdb가 더 새 버전이라 {n}개를 가져오지 못했습니다"
FULL = "용량 한도({mb}MB)에 닿아 {n}개를 가져오지 못했습니다"
SOME = "{n}개를 가져오지 못했습니다"
HUB_WORD = "상대 PC가 꺼져 있어 중계 서버에 올라온 사본을 가져왔습니다"
HUB_GAP = "중계 서버에 일부 꾸러미가 없어 몇 항목이 오래된 것일 수 있습니다"
NOT_HERE = "원격 서버에서는 다른 PC와 연결하지 않습니다."


class Stopped(Exception):
    """중지 was pressed."""


class DiskFull(Exception):
    pass


@dataclasses.dataclass
class Entry:
    """A pull that runs (the 작업 panel)."""
    name: str
    sid: str
    title: str
    step: str = "manifest"
    done: int = 0
    total: int = 0
    started: str | None = None
    stop: bool = False
    task: asyncio.Task | None = None


def _clean(text, most: int) -> str:
    return wiki.CONTROL.sub("", text)[:most] if isinstance(text, str) else ""


def item_of(raw) -> tuple[dict | None, str]:
    """(a checked record, "") or (None, "bad" | "newer") for one line of a manifest."""
    if not (isinstance(raw, dict) and isinstance(raw.get("id"), str) and peer_copy.ITEM_ID.fullmatch(raw["id"])
            and isinstance(raw.get("kind"), str)):
        return None, "bad"
    if raw["kind"] not in KINDS:
        return None, "newer"
    if not (peer_wire.is_sha(raw.get("sha")) and type(raw.get("size")) is int and raw["size"] >= 0):
        return None, "bad"
    record = {"id": raw["id"], "kind": raw["kind"], "title": _clean(raw.get("title"), 200),
              "path": _clean(raw.get("path"), 300), "sha": raw["sha"], "size": raw["size"],
              "changed": _clean(raw.get("changed"), 40), "have": False}
    if record["kind"] == "picture":
        name = record["path"].rsplit("/", 1)[-1]
        if not peer_copy.PICTURE.fullmatch(name):
            return None, "bad"
        record["name"] = name
    return record, ""


class Engine:
    def __init__(self, ctx, node=None, client: peer_transport.Client | None = None, now=time.time,
                 rng=random.random):
        self.ctx, self.node, self.now, self.rng = ctx, node, now, rng
        self.client = client or peer_transport.Client()
        self.entries: dict[tuple[str, str], Entry] = {}
        self.tasks: set = set()
        self.rate_wait = RATE_WAIT
        self.fallback = None  # async (project, sub, peer record, entry) -> bool: a hub's package (web_peerhub)

    # --- places ------------------------------------------------------------------------------------

    def projects(self):
        for name in self.ctx.project_names():
            yield name, Project(self.ctx.workspace / name)

    def outbox(self, project: Project) -> peer_outbox.Outbox:
        from . import peer_send

        def told(entry, answer, exc):
            return peer_send.hook(self, project, entry, answer, exc)

        return peer_outbox.Outbox(project.local / "peer" / "outbox", self.now, self.rng, told, peer_send.target)

    def after_edit(self, project: Project, sid: str) -> None:
        """A queued write arrived: the copy is brought up to date."""
        if peer_copy.find(project, sid):
            self.start(project.root.name, project, sid)

    def account_outbox(self) -> peer_outbox.Outbox:
        return peer_outbox.Outbox(peer.folder() / "outbox", self.now, self.rng)

    def stamp(self, moment: float | None = None) -> str:
        return peer_outbox.iso(self.now() if moment is None else moment)

    def _moment(self, text) -> float:
        parsed = sched_when.parse(text)
        return 0 if parsed is None else parsed.timestamp()

    def _save(self, project: Project, subs: list[dict]) -> None:
        account.write_private(peer_copy.subs_path(project),
                              json.dumps({"version": 1, "subs": subs}, ensure_ascii=False, indent=1).encode("utf-8", "replace"))

    def update(self, project: Project, sid: str, **fields) -> dict | None:
        subs = peer_copy.load(project)
        found = next((s for s in subs if s["id"] == sid), None)
        if found is not None:
            found.update(fields)
            self._save(project, subs)
        return found

    def _scheduled(self, when: dict) -> str | None:
        """The next slot after now, or None when the schedule is 'by hand'."""
        due = sched_when.next_due(when, dt.datetime.fromtimestamp(self.now()))
        return None if due is None else self.stamp(due.timestamp())

    # --- pulls that run ------------------------------------------------------------------------------

    def listing(self) -> list[Entry]:
        return list(self.entries.values())

    def start(self, name: str, project: Project, sid: str) -> Entry:
        if (name, sid) in self.entries:
            return self.entries[name, sid]
        sub = peer_copy.get(project, sid)
        entry = self.entries[name, sid] = Entry(name, sid, peer_copy.title(sub), started=self.stamp())
        entry.task = asyncio.create_task(self.pull(project, entry))
        entry.task.add_done_callback(lambda task: self.entries.pop((name, sid), None))
        return entry

    async def stop(self, name: str, sid: str) -> None:
        entry = self.entries.get((name, sid))
        if entry is None:
            return
        entry.stop = True
        entry.task.cancel()
        await asyncio.wait([entry.task], timeout=10)
        if entry.task.cancelled():  # cancelled before it began: nothing inside could record it
            self._stopped(Project(self.ctx.workspace / name), sid)

    def _stopped(self, project: Project, sid: str) -> None:
        if sub := peer_copy.find(project, sid):
            self.update(project, sid, stopped=True, next_try=None, next_at=self._scheduled(sub["when"]))

    def background(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def shutdown(self) -> None:
        tasks = [e.task for e in self.entries.values()] + list(self.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    # --- one pull --------------------------------------------------------------------------------------

    async def pull(self, project: Project, entry: Entry) -> None:
        sub = peer_copy.find(project, entry.sid)
        if sub is None:
            return
        try:
            record = peer.get_peer(sub["peer"])
            if record is None or record.get("state") != "active":
                self._end(project, sub, "unpaired")
            else:
                try:
                    await self._pull(project, sub, dict(record), entry)
                except peer_transport.Failed as exc:  # no answer at all: the hub may hold the last package
                    if not (self.fallback and not exc.code and exc.stage in (peer_transport.NAME, peer_transport.CONNECT)
                            and await self.fallback(project, sub, dict(record), entry)):
                        raise
        except peer_transport.Failed as exc:
            self._failed(project, sub, exc)
        except DiskFull:
            self._retry(project, sub, "disk")
        except (Stopped, asyncio.CancelledError):
            if not entry.stop:
                raise  # the program is closing: the next start retries what was due
            self._stopped(project, sub["id"])
        except Exception:
            traceback.print_exc()
            self._retry(project, sub, "error")

    async def _call(self, record: dict, method: str, path: str, query: str = "", body=None):
        """A call that waits out the publisher's rate limit and remembers the addresses it learned."""
        for attempt in range(RATE_TRIES):
            try:
                answer = await self.client.call(record, method, path, query, body)
                break
            except peer_transport.Failed as exc:
                if exc.code != "rate" or attempt == RATE_TRIES - 1:
                    raise
                await asyncio.sleep(self.rate_wait)
        learned = peer_transport.learned(record, answer)
        if (learned["host"], learned["addresses"]) != (record.get("host"), record.get("addresses")):
            record.update(learned)
            peer.update_peer(record["id"], **learned)
        return answer

    async def manifest(self, record: dict, share: str) -> tuple[dict, list, bool]:
        """(the share's {name, level, ai}, the raw item lines, whether the list is whole)."""
        lines: list = []
        info: dict = {}
        after = ""
        for _ in range(PAGES_MOST):
            answer = await self._call(record, "GET", f"/p1/shares/{share}/manifest",
                                      f"after={after}" if after else "")
            page = answer.json()
            if isinstance(page.get("share"), dict):
                sent = answer.header("x-peer-time")  # the publisher's clock: what a hub package is compared with
                info = {**page["share"], "at": int(sent) if sent.isdigit() else 0}
            lines += page.get("items") if isinstance(page.get("items"), list) else []
            if len(lines) > ITEMS_MOST:
                return info, lines[:ITEMS_MOST], False
            if not page.get("more"):
                return info, lines, True
            cursor = page.get("cursor")
            if not (isinstance(cursor, str) and peer_copy.ITEM_ID.fullmatch(cursor) and cursor > after):
                break
            after = cursor
        return info, lines, False

    async def _pull(self, project: Project, sub: dict, record: dict, entry: Entry) -> None:
        info, lines, whole = await self.manifest(record, sub["share"])
        level = info.get("level") if info.get("level") in (1, 2, 3, 4) else sub.get("level_seen", 1)
        allow = "allow" if info.get("ai") == "allow" else "deny"
        fields = {"level_seen": level, "ai": allow, "share_name": peer.clean_name(info.get("name"), sub["share_name"]),
                  "pub_at": info.get("at", 0), "via_hub": False, "hub_error": None, "hub_gap": False}
        if allow != "allow":
            fields.update(to_ai=False, in_search=False, ai_text=0)
        if level == 1:
            answer = await self._call(record, "GET", "/p1/shares")
            found = next((s for s in peer_join.shares_of(answer.json().get("shares")) if s["id"] == sub["share"]), None)
            fields["expires"] = found and found["expires"]
        sub = self.update(project, sub["id"], **fields)
        if sub is None:
            return  # deleted while it ran
        listed, newer, bad = {}, 0, 0
        for raw in lines:
            found, why = item_of(raw)
            if found:
                listed[found["id"]] = found
            else:
                newer += why == "newer"
                bad += why == "bad"
        skipped = await self._apply(project, sub, record, listed, whole, level, entry)
        skipped.update(newer=newer, failed=skipped["failed"] + bad)
        from . import peer_send

        await peer_send.poll(self, project, sub["id"])
        done = self.now()
        self.update(project, sub["id"], last_ok=self.stamp(done), fails=0, next_try=None, state="ok", cursor=None,
                    stopped=False, skipped=skipped, next_at=self._scheduled(sub["when"]))
        peer.audit("sub.pull", peer=record["id"], name=record.get("name"), share=sub["share"],
                   project=project.root.name, count=len(listed))

    def _ensure(self, project: Project, sid: str) -> Path:
        where = peer_copy.folder(project, sid)
        where.mkdir(parents=True, exist_ok=True)
        ignore = where.parent / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8", newline="\n")
        return where

    def _write_manifest(self, project: Project, sid: str, items: dict) -> None:
        self._ensure(project, sid)
        wiki.write_json(peer_copy.folder(project, sid) / "manifest.json", {"version": 1, "items": items})

    def _unlink(self, project: Project, sid: str, iid: str, record: dict, others: dict) -> None:
        path = peer_copy.item_file(project, sid, iid, record)
        if path is None or record.get("kind") == "picture" \
                and any(o.get("name") == record.get("name") for i, o in others.items() if i != iid):
            return
        path.unlink(missing_ok=True)

    async def _apply(self, project: Project, sub: dict, record: dict, listed: dict, whole: bool, level: int,
                     entry: Entry, fetch=None) -> dict:
        """`fetch`: where the bytes come from, `self.fetch` unless a hub package holds them."""
        fetch = fetch or self.fetch
        sid, old = sub["id"], peer_copy.manifest(project, sub["id"])
        self._ensure(project, sid)
        items = {} if whole else dict(old)
        for iid, was in old.items():
            if iid not in listed and whole:
                self._unlink(project, sid, iid, was, listed)
        for iid, new in listed.items():
            was = old.get(iid)
            path = peer_copy.item_file(project, sid, iid, new)
            new["have"] = bool(was and was.get("have") and was.get("sha") == new["sha"] and path.is_file())
            if was and not new["have"] and level == 1:
                self._unlink(project, sid, iid, was, listed)
            items[iid] = new
        skipped = {"quota": 0, "big": 0, "failed": 0}
        if level == 1:  # a cache: fetched when it is looked at
            self._write_manifest(project, sid, items)
            return skipped
        quota = sub.get("quota_mb", QUOTA_MB) * 1_000_000
        held = sum(i["size"] for i in items.values() if i.get("have"))
        entry.step, entry.total = "fetch", len(listed)
        try:
            for number, (iid, new) in enumerate(listed.items()):
                entry.done = number
                if entry.stop:
                    raise Stopped()
                if new["have"]:
                    continue
                was = old.get(iid)
                stale = was if was and was.get("have") else None
                if new["size"] > ITEM_MOST:
                    skipped["big"] += 1
                elif held + new["size"] > quota:
                    skipped["quota"] += 1
                elif shutil.disk_usage(project.root).free - new["size"] < MIN_FREE:
                    raise DiskFull()
                else:
                    if await fetch(project, sub, record, iid, new):
                        held += new["size"]
                        if peer_copy.find(project, sid) is None:
                            raise Stopped()
                        stale = None
                    else:
                        skipped["failed"] += 1
                if stale:  # the earlier copy stays until the new one arrives
                    items[iid] = stale
                    held += stale["size"]
                if number % 20 == 19:
                    self._write_manifest(project, sid, items)
                    self.update(project, sid, cursor=iid)
        finally:
            if peer_copy.find(project, sid) is not None:
                self._write_manifest(project, sid, items)
        return skipped

    async def fetch(self, project: Project, sub: dict, record: dict, iid: str, item: dict) -> bool:
        """One item's bytes: size and hash verified, then written in place. False when they do not match or the
        publisher no longer has it."""
        try:
            answer = await self._call(record, "GET", f"/p1/shares/{sub['share']}/items/{iid}")
        except peer_transport.Failed as exc:
            if exc.code in ("not_found", "too_large"):
                return False
            raise
        if answer.status != 200 or answer.header("x-peer-sha") != item["sha"]:
            return False
        return self.keep(project, sub, iid, item, answer.body)

    def keep(self, project: Project, sub: dict, iid: str, item: dict, data: bytes) -> bool:
        """Write one item's bytes when size, hash (and a picture's name) are what the list said."""
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != item["size"] or digest != item["sha"] \
                or item["kind"] == "picture" and not item["name"].startswith(digest[:20] + "."):
            return False
        self._ensure(project, sub["id"])
        account.write_private(peer_copy.item_file(project, sub["id"], iid, item), data)
        item["have"] = True
        return True

    # --- how it ended ------------------------------------------------------------------------------------

    def _end(self, project: Project, sub: dict, state: str) -> None:
        """A level-1 cache goes with the grant; a copy of level 2 stays and is labelled."""
        if sub.get("level_seen", 1) == 1:
            shutil.rmtree(peer_copy.folder(project, sub["id"]), ignore_errors=True)
        self.update(project, sub["id"], state=state, next_try=None, next_at=None, fails=0, stopped=False)

    def _retry(self, project: Project, sub: dict, state: str) -> None:
        """Backoff (§6.8), at the latest the next slot."""
        fails = sub.get("fails", 0) + 1
        moment = self.now() + peer_outbox.backoff(fails, self.rng)
        slot = self._scheduled(sub["when"])
        if slot and self._moment(slot) > self.now():
            moment = min(moment, self._moment(slot))
        self.update(project, sub["id"], state=state, fails=fails, next_try=self.stamp(moment), next_at=slot,
                    stopped=False)

    def _failed(self, project: Project, sub: dict, exc: peer_transport.Failed) -> None:
        if exc.code in ("revoked", "not_found"):
            self._end(project, sub, "ended")
        elif exc.code == "unauthorized":
            self._end(project, sub, "unpaired")
        else:
            stages = {peer_transport.NAME: "address", peer_transport.CERT: "cert", peer_transport.CLOCK: "clock",
                      peer_transport.SIGNATURE: "error"}
            self._retry(project, sub, stages.get(exc.stage, "waiting"))

    # --- what the screen is told -----------------------------------------------------------------------

    def word(self, sub: dict, running: bool) -> str:
        if running:
            return "가져오는 중"
        if sub.get("stopped"):
            return "중지했습니다"
        if sub.get("hub_error"):
            return sub["hub_error"]
        if found := WORDS.get(sub.get("state")):
            return found
        if sub.get("via_hub"):
            return HUB_GAP if sub.get("hub_gap") else HUB_WORD
        skipped = sub.get("skipped") or {}
        if skipped.get("newer"):
            return NEWER.format(n=skipped["newer"])
        if skipped.get("quota"):
            return FULL.format(mb=sub.get("quota_mb", QUOTA_MB), n=skipped["quota"])
        if number := skipped.get("big", 0) + skipped.get("failed", 0):
            return SOME.format(n=number)
        return ""

    def view(self, name: str, project: Project, sub: dict) -> dict:
        held = peer_copy.manifest(project, sub["id"])
        level = sub.get("level_seen", 1)
        return {"id": sub["id"], "peer": sub["peer"], "peer_name": peer_copy.peer_name(sub["peer"], sub["peer_name"]),
                "share": sub["share"], "share_name": sub["share_name"], "level": level,
                "word": peer_join.LEVELS.get(level, ""), "last_ok": sub.get("last_ok"), "state": sub.get("state"),
                "state_word": self.word(sub, (name, sub["id"]) in self.entries), "next_try": sub.get("next_try"),
                "items": sum(1 for i in held.values() if i.get("kind") != "picture"),
                "bytes": sum(i.get("size", 0) for i in held.values() if i.get("have")),
                "in_search": sub.get("in_search") is True, "to_ai": sub.get("to_ai") is True,
                "ai_allowed": sub.get("ai") == "allow", "when": sub["when"]}

    def detail(self, name: str, project: Project, sid: str) -> dict:
        sub = peer_copy.get(project, sid)
        items = [{key: i.get(key) for key in ("id", "kind", "title", "path", "size", "changed")}
                 for i in peer_copy.manifest(project, sid).values() if i.get("kind") != "picture"]
        waiting = [view for box in (self.outbox(project), self.account_outbox())
                   for entry, view in zip(box.entries(), box.views())
                   if entry["to"].get("id") == sub["peer"] and entry.get("sid") in (None, sid)]
        return {"sub": self.view(name, project, sub), "items": sorted(items, key=lambda i: str(i["path"])),
                "outbox": waiting}

    async def read(self, project: Project, sid: str, iid: str) -> dict:
        """One note or report of the copy; level 1 fetches it on view and keeps it in the cache."""
        sub = peer_copy.get(project, sid)
        record = peer_copy.manifest(project, sid).get(iid) if peer_copy.ITEM_ID.fullmatch(iid) else None
        if not record or record.get("kind") not in peer_copy.TEXT_KINDS:
            raise peer_copy.SubError("항목을 찾을 수 없습니다.", 404, "not_found")
        if sub.get("level_seen") == 1:
            path = peer_copy.item_file(project, sid, iid, record)
            if not (record.get("have") and path.is_file()):
                await self._view_fetch(project, sub, iid, record)
            self.update(project, sid, last_used=self.stamp())
        found = peer_copy.read_item(project, sid, iid)
        if found is None:
            raise peer_copy.SubError("아직 가져오지 못한 항목입니다.", 404, "not_found")
        return {"title": found[0].get("title", ""), "kind": found[0]["kind"], "text": found[1]}

    async def _view_fetch(self, project: Project, sub: dict, iid: str, record: dict) -> None:
        other = peer.get_peer(sub["peer"])
        if sub.get("state") in ENDED or not other or other.get("state") != "active":
            raise peer_copy.SubError(WORDS["ended"], 409, "ended")
        try:
            ok = await self.fetch(project, sub, dict(other), iid, record)
        except peer_transport.Failed as exc:
            if exc.code in ("revoked", "unauthorized"):
                self._failed(project, sub, exc)
            raise peer_copy.SubError(exc.text, 409, "unreachable") from None
        if not ok:
            raise peer_copy.SubError("내용이 바뀌었습니다. '지금 가져오기' 뒤에 다시 보세요.", 409, "changed")
        items = peer_copy.manifest(project, sub["id"])
        items[iid] = record
        self._evict(project, sub["id"], items, iid)
        self._write_manifest(project, sub["id"], items)

    def _evict(self, project: Project, sid: str, items: dict, keep: str) -> None:
        """The cache of level 1 holds at most CACHE_MOST bytes: the oldest files go first."""
        held = []
        for iid, record in items.items():
            if record.get("have") and (path := peer_copy.item_file(project, sid, iid, record)) and path.is_file():
                held.append((path.stat().st_mtime_ns, iid, record, path))
        total = sum(r["size"] for _, _, r, _ in held)
        for _, iid, record, path in sorted(held, key=lambda h: h[0]):
            if total <= CACHE_MOST:
                break
            if iid != keep:
                path.unlink(missing_ok=True)
                record["have"] = False
                total -= record["size"]

    def _expire_cache(self, project: Project, sub: dict) -> None:
        """Level 1: the cache goes when the grant is over or nothing was looked at for 7 days."""
        now = self.now()
        ends = sub.get("expires")
        if ends and self._moment(ends) < now:
            self._end(project, sub, "ended")
            return
        used = self._moment(sub.get("last_used") or sub.get("created"))
        if now - used > CACHE_DAYS * 86400:
            items = peer_copy.manifest(project, sub["id"])
            if any(i.get("have") for i in items.values()):
                for iid, record in items.items():
                    if record.get("have"):
                        self._unlink(project, sub["id"], iid, record, {})
                        record["have"] = False
                self._write_manifest(project, sub["id"], items)

    # --- the clock ---------------------------------------------------------------------------------------

    def recover(self) -> None:
        """At start: a failed pull is tried once right away."""
        for _, project in self.projects():
            with contextlib.suppress(Exception):
                for sub in peer_copy.load(project):
                    if sub.get("next_try") and sub.get("state") not in ENDED:
                        self.update(project, sub["id"], next_try=self.stamp())

    def pass_once(self) -> None:
        """Start the pulls that are due."""
        for name, project in self.projects():
            try:
                for sub in peer_copy.load(project):
                    if (name, sub["id"]) in self.entries or sub.get("state") in ENDED:
                        continue
                    if sub.get("level_seen") == 1:
                        self._expire_cache(project, sub)
                    if self.due(project, sub):
                        self.start(name, project, sub["id"])
            except Exception:
                traceback.print_exc()

    def due(self, project: Project, sub: dict) -> bool:
        if sub.get("state") in ENDED:
            return False
        if sub.get("next_try"):
            return self._moment(sub["next_try"]) <= self.now()
        if sub["when"]["every"] == "off":
            return False
        due = sched_when.parse(sub.get("next_at"))
        moment = dt.datetime.fromtimestamp(self.now())
        what, after = sched_when.decide(sub["when"], due, moment, False)
        if after != due:
            self.update(project, sub["id"], next_at=after and self.stamp(after.timestamp()))
        return what == "run"

    async def flush(self, force: bool = False) -> None:
        """What waits to be sent: the account's (the `bye`s of removed PCs, address notices) and each project's."""
        for send in peer.take_queue():
            to = peer_outbox.target({**send, "id": send.get("peer"), "return": send.get("return")})
            self.account_outbox().add("bye", to, "/p1/bye", send.get("body") or {}, send.get("key"))
        boxes = [self.account_outbox()] + [self.outbox(p) for _, p in self.projects()]
        for box in boxes:
            with contextlib.suppress(Exception):
                await box.flush(self.client, force)

    async def clock(self) -> None:
        while True:
            try:
                if peer.available()[0] and not (self.node and self.node.refused()) \
                        and not self.ctx.maintenance.get("moving"):
                    self.pass_once()
                    await self.flush()
            except Exception:
                traceback.print_exc()
            await asyncio.sleep(PASS)

    def announce(self, host: str, ips: list[str], port: int) -> None:
        """§6.7: tell the PCs that gave a return address when this PC's addresses are not the ones last told."""
        found = {"host": host, "ips": list(ips), "port": port}
        where = peer.folder() / "announced.json"
        if wiki.read_json(where).get("addresses") == found:
            return
        box = self.account_outbox()
        for record in peer.active_peers():
            if not (isinstance(record.get("return"), dict) and record["return"].get("port")):
                continue
            for entry in box.entries():
                if entry["kind"] == "addresses" and entry["to"].get("id") == record["id"]:
                    box.drop(entry["id"])
            box.add("addresses", peer_outbox.target(record), "/p1/addresses", found)
        peer._secure_folder()
        account.write_private(where, json.dumps({"addresses": found}).encode("utf-8"))

    # --- the person's actions ----------------------------------------------------------------------------

    async def create(self, name: str, project: Project, data: dict) -> dict:
        qid, peer_id, share = data.get("join"), data.get("peer"), data.get("share")
        if not (isinstance(share, str) and peer_join.SHARE_ID.fullmatch(share)):
            raise peer_copy.SubError("묶음을 고르세요.")
        if qid is not None:
            join = peer_join.find(qid)
            if join is None or join["state"] != "approved":
                raise peer_copy.SubError("승인된 연결을 찾을 수 없습니다.", 404, "not_found")
            peer_id, found = join["peer"], next((s for s in join["shares"] if s["id"] == share), None)
        record = peer.get_peer(peer_id) if isinstance(peer_id, str) else None
        if record is None or record.get("state") != "active":
            raise peer_copy.SubError("짝지은 PC를 찾을 수 없습니다.", 404, "not_found")
        if qid is None:
            try:
                answer = await self._call(dict(record), "GET", "/p1/shares")
            except peer_transport.Failed as exc:
                raise peer_copy.SubError(exc.text, 409, "unreachable") from None
            found = next((s for s in peer_join.shares_of(answer.json().get("shares")) if s["id"] == share), None)
        if found is None:
            raise peer_copy.SubError("공유받은 묶음이 아닙니다.", 404, "not_found")
        switches = self._switches(data, found["ai_allowed"], found["level"],
                                  {"in_search": False, "to_ai": False, "ai_text": 0})
        try:
            when = sched_when.check(data.get("when") or {"every": "off"})
        except ValueError as exc:
            raise peer_copy.SubError(str(exc)) from None
        subs = peer_copy.load(project)
        if any(s["peer"] == peer_id and s["share"] == share and s.get("state") not in ENDED for s in subs):
            raise peer_copy.SubError("이미 구독하는 묶음입니다.", 409, "exists")
        if len(subs) >= SUBS_MOST:
            raise peer_copy.SubError(f"구독은 {SUBS_MOST}개까지입니다.", 409, "full")
        sid = "s" + secrets.token_hex(5)
        sub = {"id": sid, "peer": peer_id, "peer_name": record.get("name", ""), "share": share,
               "share_name": found["name"], "level_seen": found["level"], "ai": found["ai"],
               "expires": found["expires"], "into": f"subscribed/{sid}", "when": when, "cursor": None,
               "created": self.stamp(), "last_ok": None, "fails": 0, "next_try": self.stamp(),
               "next_at": self._scheduled(when), "state": "new", "quota_mb": QUOTA_MB, "skipped": {}, **switches}
        self._save(project, [*subs, sub])
        if qid is not None:
            peer_join.update(qid, taken=True)
        peer.audit("sub.add", peer=peer_id, name=record.get("name"), share=share, project=name)
        self.start(name, project, sid)
        return sub

    def _switches(self, data: dict, allowed: bool, level: int, now_: dict) -> dict:
        """The two switches of §8.3 after `data`; turning one on needs the current consent."""
        found = {key: data.get(key, now_[key]) for key in ("in_search", "to_ai")}
        if not all(isinstance(v, bool) for v in found.values()):
            raise peer_copy.SubError("in_search, to_ai 는 true 또는 false 입니다.")
        turning = any(found[k] and (not now_[k] or k in data) for k in found)
        if turning:
            if level < 2:  # §5.1: 보기 keeps no copy, so nothing of it feeds a search or a job
                raise peer_copy.SubError("보기 권한으로는 검색이나 AI에 쓸 수 없습니다. 구독 권한이 필요합니다.", 409, "level")
            if not allowed:
                raise peer_copy.SubError("보낸 사람이 받는 쪽 AI로 보내는 것을 허용하지 않아 켤 수 없습니다.", 409, "ai_denied")
            if data.get("consent") != peer_copy.AI_TEXT and now_.get("ai_text") != peer_copy.AI_TEXT:
                raise peer_copy.SubError("AI로 보내는 것에 대한 안내에 동의해야 켤 수 있습니다.", 400, "consent")
        if not any(found.values()):
            return {**found, "ai_text": 0}
        given = data.get("consent")
        return {**found, "ai_text": peer_copy.AI_TEXT if given == peer_copy.AI_TEXT else now_.get("ai_text", 0)}

    def change(self, project: Project, sid: str, data: dict) -> dict:
        sub = peer_copy.get(project, sid)
        fields = self._switches(data, sub.get("ai") == "allow", sub.get("level_seen", 1),
                                {k: sub.get(k, False) for k in ("in_search", "to_ai")} | {"ai_text": sub.get("ai_text", 0)})
        if "when" in data:
            try:
                fields["when"] = sched_when.check(data["when"])
            except ValueError as exc:
                raise peer_copy.SubError(str(exc)) from None
            fields["next_at"] = self._scheduled(fields["when"])
        return self.update(project, sid, **fields)

    async def remove(self, name: str, project: Project, sid: str, keep: bool) -> None:
        """구독 끊기: the copy goes unless kept (a level-1 cache always goes); the publisher is told."""
        sub = peer_copy.get(project, sid)
        await self.stop(name, sid)
        self._save(project, [s for s in peer_copy.load(project) if s["id"] != sid])
        from . import peer_send

        peer_send.forget(self, project, sid)
        if not keep or sub.get("level_seen") == 1:
            shutil.rmtree(peer_copy.folder(project, sid), ignore_errors=True)
        record = peer.get_peer(sub["peer"])
        others = any(s["peer"] == sub["peer"] and s["share"] == sub["share"]
                     for _, p in self.projects() for s in self._loaded(p))
        if record and record.get("state") == "active" and sub.get("state") not in ENDED and not others:
            box = self.outbox(project)
            box.add("bye", peer_outbox.target(record), "/p1/bye", {"share": sub["share"]})
            self.background(box.flush(self.client, True))
        peer.audit("sub.end", peer=sub["peer"], share=sub["share"], project=name)

    def _loaded(self, project: Project) -> list:
        try:
            return peer_copy.load(project)
        except peer_copy.SubError:
            return []

    def set_address(self, name: str, project: Project, sid: str, code) -> dict:
        """§6.7 새 주소 코드: signed by the key already pinned and newer than the last one."""
        sub = peer_copy.get(project, sid)
        record = peer.get_peer(sub["peer"])
        if record is None or record.get("state") != "active":
            raise peer_copy.SubError("짝지은 PC를 찾을 수 없습니다.", 404, "not_found")
        try:
            found = peer_wire.read_address_code(code, peer_wire.unb64(record["public_key"], 32),
                                                record.get("address_at", 0))
        except peer_wire.CodeError as exc:
            raise peer_copy.SubError(str(exc), 400, "code") from None
        peer.update_peer(record["id"], host=found.host, addresses=list(found.ips), port=found.port,
                         address_at=found.at)
        sub = self.update(project, sid, next_try=self.stamp(), state="waiting")
        if sub and sub.get("state") not in ENDED:
            self.start(name, project, sid)
        return peer_copy.get(project, sid)

    async def test(self, project: Project, sid: str) -> dict:
        """연결 시험: names the stage that failed (§6.10)."""
        sub = peer_copy.get(project, sid)
        record = peer.get_peer(sub["peer"])
        if record is None or record.get("state") != "active":
            return {"ok": False, "stage": "권한", "text": WORDS["unpaired"]}
        record = dict(record)
        reason = await self.client.router.reachable(record)
        if not reason.ok:
            return {"ok": False, "stage": peer_transport.STAGES[reason.stage], "text": reason.text}
        try:
            answer = await self._call(record, "GET", "/p1/shares")
        except peer_transport.Failed as exc:
            return {"ok": False, "stage": peer_transport.STAGES[exc.stage], "text": exc.text}
        if not any(s["id"] == sub["share"] for s in peer_join.shares_of(answer.json().get("shares"))):
            return {"ok": False, "stage": "권한", "text": WORDS["ended"]}
        return {"ok": True, "stage": "권한", "text": "연결되었습니다."}
