"""Work goes on during a sync (docs/design-work-during-sync.md §6, §7): the short list of changes that wait for
the sync to end (`local/after-sync.json`), what runs when it ends, and the follow-up sync.

A change that would pull files from under the running sync (removing a source, deleting a file of a bundle)
is written down here and applied by `apply` once the sync is over, one at a time, under `hub.edit`. Nothing in
this module starts a process: the follow-up sync is started through the `begin` the server gives.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import secrets
import traceback

from .config import Project, write_atomic

FILE = "after-sync.json"
PIN = "sync-pin.json"
KINDS = ("delete_file", "remove_source", "wiki_index")  # the order they are applied in
MAX_ITEMS = 500
MAX_TEXT = 300


def stamp() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def path_of(project: Project):
    return project.local / FILE


def load(project: Project) -> dict:
    """{"follow_up": bool, "items": [...]}; a missing or damaged file is the empty list."""
    try:
        data = json.loads(path_of(project).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    items = [i for i in data.get("items", []) if isinstance(i, dict) and isinstance(i.get("id"), str)
             and i.get("kind") in KINDS] if isinstance(data.get("items"), list) else []
    return {"follow_up": data.get("follow_up", True) is not False, "items": items}


def save(project: Project, data: dict) -> None:
    project.local.mkdir(parents=True, exist_ok=True)
    write_atomic(path_of(project), json.dumps(data, ensure_ascii=False))


def enqueue(project: Project, kind: str, label: str, source: str, path: str | None = None) -> dict:
    """Write one item down. The same kind, source and path twice is one item (its error is forgotten:
    asking again is asking for another try)."""
    data = load(project)
    for item in data["items"]:
        if (item["kind"], item.get("source"), item.get("path")) == (kind, source, path):
            if item.pop("error", None):
                save(project, data)
            return shown(item)
    item = {"id": secrets.token_hex(6), "kind": kind, "label": label[:MAX_TEXT], "at": stamp(), "source": source,
            **({"path": path} if path is not None else {})}
    data["items"] = [*data["items"], item][-MAX_ITEMS:]
    save(project, data)
    return shown(item)


def cancel(project: Project, item_id: str) -> bool:
    data = load(project)
    kept = [i for i in data["items"] if i["id"] != item_id]
    if len(kept) == len(data["items"]):
        return False
    save(project, {**data, "items": kept})
    return True


def set_follow_up(project: Project, on: bool) -> None:
    data = load(project)
    save(project, {**data, "follow_up": bool(on)})


def shown(item: dict) -> dict:
    """An item as the page gets it: every key present."""
    return {"id": item["id"], "kind": item["kind"], "label": str(item.get("label") or ""), "source": item.get("source"),
            "at": item.get("at"), "error": item.get("error"), **({"path": item["path"]} if "path" in item else {})}


def pin_record(project: Project) -> dict | None:
    """`local/sync-pin.json` of the last sync that built or patched the warehouse: which settings it was made from."""
    try:
        data = json.loads((project.local / PIN).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("sha"), str) else None


def config_stale(project: Project) -> bool:
    try:
        built = project.warehouse.stat().st_mtime
    except OSError:
        return False
    return any(p.exists() and p.stat().st_mtime > built for p in (project.config_path, project.overrides))


def needs_sync(project: Project) -> bool:
    """The settings are not the ones the warehouse was made from. Without a record (made by an older version):
    the times of the files, as `warehouse_state` always said."""
    found = pin_record(project)
    if found is None:
        return config_stale(project)
    return project.digest() != found["sha"]


def pending_of(project: Project, hub, names: list[str]) -> dict[str, str | None]:
    """`pending` of each source name: "remove" (a removal is waiting), "sync" (not in the last sync), or None."""
    found = pin_record(project)
    asked = {i.get("source") for i in load(project)["items"] if i["kind"] == "remove_source"}
    known = set(found.get("sources") or []) if found is not None else None
    running = hub.sync.get("pinned") if hub is not None and hub.sync.get("running") else None
    if isinstance(running, list):  # what the running sync reads: a source added since waits for the next one
        known = set(running)
    return {name: "remove" if name in asked else "sync" if known is not None and name not in known else None
            for name in names}


def payload(project: Project, state: dict, synced_at: str | None) -> dict:
    """`sync_work` from the same snapshot as the project payload's `sync`."""
    data = load(project)
    return {"syncing": bool(state["running"]), "auto": bool(state["running"] and state.get("auto")),
            "swapping": bool(state.get("swapping")), "applying": bool(state.get("applying")),
            "synced_at": synced_at, "swapped_at": state.get("swapped_at"), "follow_up": data["follow_up"],
            "needs_sync": needs_sync(project), "pending": [shown(i) for i in data["items"]]}


def idle_items(project: Project) -> bool:
    """No item waits (one with an error does not count: it stays until the person decides)."""
    return not any("error" not in i for i in load(project)["items"])


def succeeded(state: dict) -> bool:
    return not state["cancelled"] and not state.get("error") and state.get("result") is not None


def _changed_during_sync(project: Project, state: dict) -> bool:
    """Only the pin reported by this run proves that an edit happened while it ran.
    The saved pin can be stale if writing it failed. Using that record to start a
    follow-up could repeat the same successful sync indefinitely."""
    pinned = state.get("config_sha")
    return bool(pinned) and project.digest() != pinned


def hold(project: Project, hub, state: dict) -> bool:
    """Called as the sync ends, with no await: marks `applying` when `apply` has anything to do, so that nothing
    sees a gap between the end of the sync and the start of the list. Returns whether it is needed."""
    if state.get("applying"):
        return False
    wanted = not idle_items(project) or (succeeded(state) and state.get("kind") != "publish"
                                         and load(project)["follow_up"] and _changed_during_sync(project, state))
    if wanted:
        state["applying"] = True
    return wanted


async def index_pages(ctx, hub, project: Project) -> bool:
    """`wiki.index` after a page changed: now, or while a sync runs (it reads the pages itself, and the index
    cannot run beside it) as the one `wiki_index` item. Whether the warehouse was replaced."""
    from . import model, wiki

    try:
        if hub.sync["running"]:
            await ctx.blocking(enqueue, project, "wiki_index", "위키 검색 색인 갱신", "")
            return False
        return await ctx.blocking(wiki.index, project)
    except model.Busy:  # a command-line sync holds the warehouse and reads pages itself
        return False
    except Exception:  # the change already succeeded, and the next sync can rebuild the index
        traceback.print_exc()
        return False



async def run_item(ctx, project: Project, hub, item: dict) -> None:
    runner = ctx.queue_runners.get(item["kind"])
    if runner is None:
        raise RuntimeError("알 수 없는 작업입니다.")
    await runner(project, hub, item)


def reason_of(exc: BaseException) -> str:
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text[:MAX_TEXT]


async def apply_items(ctx, project: Project, hub) -> tuple[bool, int]:
    """Steps 1-3: delete files, remove sources, one wiki index. (whether a source was removed, how many failed)
    A failing item keeps `error` and stays; the others still run. The caller holds `hub.edit`."""
    removed, failed = False, 0
    for kind in KINDS:
        for item in [i for i in load(project)["items"] if i["kind"] == kind and not i.get("error")]:
            try:
                await run_item(ctx, project, hub, item)
            except (Exception, SystemExit) as exc:  # SystemExit: a library's way of saying why
                if not isinstance(exc, (SystemExit, OSError)):
                    traceback.print_exc()
                failed += 1
                data = load(project)
                for held in data["items"]:
                    if held["id"] == item["id"]:
                        held["error"] = reason_of(exc)
                save(project, data)
                continue
            if kind == "remove_source":
                removed = True
            data = load(project)
            save(project, {**data, "items": [i for i in data["items"] if i["id"] != item["id"]]})
    return removed, failed


async def apply(ctx, project: Project, hub, state: dict, follow: bool, begin) -> None:
    """When a sync is over (design §6). `state["applying"]` is set already (`hold`). `follow`: a follow-up may
    start (not after a server restart). `begin(project, hub, follow_up=True)` starts it, or raises."""
    again = False
    try:
        async with hub.edit:
            removed, _ = await apply_items(ctx, project, hub)
            again = follow and succeeded(state) and load(project)["follow_up"] and state.get("kind") != "publish" and (
                removed or _changed_during_sync(project, state))
    finally:
        state.pop("applying", None)
    if again:  # no await since the lock was let go: what `begin` checks still holds
        with contextlib.suppress(Exception, SystemExit):  # something else runs: the banner offers 다시 동기화
            begin(project, hub, follow_up=True)


TASKS: set = set()  # the running `apply` tasks: held here, so that none is dropped half way


def spawn(ctx, project: Project, hub, state: dict, follow: bool, begin) -> None:
    """Start `apply` as a task of its own; `begin` is the server's `begin_sync`."""
    def start(project, hub, follow_up=True):
        begin(project, hub, True, False, False, follow_up=follow_up)

    task = asyncio.create_task(apply(ctx, project, hub, state, follow, start))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


async def retry(ctx, project: Project, hub, item: dict) -> dict:
    """다시 시도 of one item, with `hub.edit` held: {"done": id}, or {"item": ..., "error"} when it fails again."""
    try:
        await run_item(ctx, project, hub, item)
    except (Exception, SystemExit) as exc:
        data = load(project)
        for held in data["items"]:
            if held["id"] == item["id"]:
                held["error"] = reason_of(exc)
                item = held
        save(project, data)
        return {"item": shown(item)}
    data = load(project)
    save(project, {**data, "items": [i for i in data["items"] if i["id"] != item["id"]]})
    return {"done": item["id"]}
