"""Large input: a guided build that is too big for one run is split into batches the person can tick (design wiki guide
§5.5, slice 2). A batch is a set of documents to read (all the parts of them the guide's lens and depth leave) and the
outline items whose pages it writes; every document is in exactly one batch, so the batches together are the whole
build and nothing is read twice.

The split depends on the structure only (documents, their parts, the outline), never on what is cached: the ids stay
the same when a stopped build is continued. What the cache already holds shows in `calls_*`, which count only the parts
not read yet.

- With an outline: items are taken in the order kind (용어, 규칙, 주제), form, title; the documents an item names
  (`hints`, `doc`) and, for a small input, the ones holding its title or an alias, go with it. Batches are filled
  while their upper estimate stays within the ceiling. The documents no item reached follow as batches by source.
- Without one (or for what no item reached): by source, then by folder, then, in a folder too big for one batch, by
  runs of documents in path order.
- A document or an item whose own upper estimate is over the ceiling is a batch of its own, flagged `big`.
"""
from __future__ import annotations

import math

from . import wiki, wiki_build

KIND_ORDER = {"term": 0, "rule": 1, "topic": 2}
KIND_WORDS = {"term": "용어", "rule": "규칙", "topic": "주제"}
MATCH_BUDGET = 2_000_000  # title-in-text tests (terms x parts) made to find the documents of an item that names none
LISTED = 20  # folders a batch lists


def _high(parts: int, items: int, closed: bool, cap: int) -> int:
    """The upper estimate of reading `parts` and writing `items` (and, in an open outline, the pages the notes bring)."""
    pages = items if closed else min(cap, items + math.ceil(parts / 4))
    return parts + 4 * pages


def _label(items: list[dict], position: dict) -> str:
    out = []
    for kind in KIND_WORDS:
        ranks = [position[item["id"]] for item in items if item["kind"] == kind]
        if ranks:
            out.append(f"{KIND_WORDS[kind]} {ranks[0]}" + (f"~{ranks[-1]}" if len(ranks) > 1 else ""))
    return " · ".join(out)


def _folder_of(where: tuple) -> str:
    return where[1].rsplit("/", 1)[0] if "/" in where[1] else ""


def _source_groups(docs: list, parts_of, fits) -> list[tuple[str, list, bool]]:
    """[(label, documents, big)] of `docs` (in path order): by source, then folders, then runs of documents, each
    group the biggest that `fits` (a function of the number of parts), or a single document flagged big."""
    out: list = []

    def within(label: str, group: list, depth: int) -> None:
        total = sum(parts_of(where) for where in group)
        if fits(total) or len(group) == 1:
            out.append((label if fits(total) else f"{group[0][0]}/{group[0][1]}", group, not fits(total)))
            return
        names: dict = {}
        for where in group:
            pieces = where[1].split("/")
            names.setdefault(pieces[depth] if len(pieces) > depth + 1 else "", []).append(where)
        if len(names) > 1 or "" not in names:  # folders to go into (the files directly here stay together)
            for name, found in names.items():
                within(f"{label}/{name}" if name else label, found, depth + 1)
            return
        runs: list = [[]]  # only files here: runs of documents in path order
        for where in group:
            if runs[-1] and not fits(sum(map(parts_of, runs[-1])) + parts_of(where)):
                runs.append([])
            runs[-1].append(where)
        first = 1
        for run in runs:
            if len(run) == 1:
                out.append((f"{run[0][0]}/{run[0][1]}", run, not fits(parts_of(run[0]))))
            else:
                out.append((label if len(runs) == 1 else f"{label} 문서 {first}~{first + len(run) - 1}", run, False))
            first += len(run)

    by_source: dict = {}
    for where in docs:
        by_source.setdefault(where[0], []).append(where)
    for source, group in by_source.items():
        within(source, group, 0)
    return out


def layout(project, data: dict, guide: dict, outline: dict | None, est: dict, ceiling: int | None = None, *,
           sources=None, prepared=None) -> list[dict]:
    """The batches with their documents (`docs`, internal): what `plan_batches` shows and a build runs. [] when the
    upper estimate of the whole build is within `ceiling`."""
    ceiling = ceiling or wiki_build.AUTO_CALLS
    if est["calls_high"] <= ceiling:
        return []
    chosen = set(wiki_build.selection(project, data, sources))
    run, view = prepared[:2] if prepared else wiki_build.prepare(project, data, guide, outline, chosen, None,
                                                                 est["seconds_per_call"], est["workers"])[:2]
    cap, closed = guide["character"]["page_cap"], run.closed
    have = wiki_build.cached_keys(project)
    documents = {where: doc["parts"] for where, doc in view["documents"].items() if where[0] in chosen and doc["parts"]}
    order = {where: number for number, where in enumerate(documents)}
    fits = lambda parts, items=0: _high(parts, items, closed, cap) <= ceiling  # noqa: E731
    parts_of = lambda where: len(documents[where])  # noqa: E731
    claimed: set = set()
    batches: list[dict] = []

    items = sorted(run.items, key=lambda item: (KIND_ORDER.get(item["kind"], 9), item["form"], wiki.title_key(item["title"]),
                                                item["id"]))
    position: dict = {}  # the place of an item among those of its kind
    counted: dict = {}
    for item in items:
        counted[item["kind"]] = counted.get(item["kind"], 0) + 1
        position[item["id"]] = counted[item["kind"]]
    named = {wiki.nfc(f"{where[0]}/{where[1]}"): where for where in documents}
    hinted = {}
    for item in items:
        names = [wiki.nfc(h) for h in item["hints"]]
        if item.get("doc"):
            names.append(wiki.nfc(f"{item['doc']['source']}/{item['doc']['path']}"))
        hinted[item["id"]] = {named[name] for name in names if name in named}
    terms = {item["id"]: [t for t in {wiki.nfc(x).casefold() for x in (item["title"], *item["aliases"])} if len(t) >= 2]
             for item in items}
    if items and sum(map(len, terms.values())) * sum(map(len, documents.values())) <= MATCH_BUDGET:
        for where, found in documents.items():  # one document's text at a time
            texts = [wiki.nfc(part["text"]).casefold() for part in found]
            for item in items:
                if any(t in text for t in terms[item["id"]] for text in texts):
                    hinted[item["id"]].add(where)

    def close(group: list, docs: list, kind: str, label: str, big: bool) -> None:
        batches.append({"kind": kind, "label": label, "group": group, "docs": docs, "big": big})

    current: list = []  # items and documents of the batch being filled
    docs_now: list = []
    for item in items:
        docs = sorted(hinted[item["id"]] - claimed, key=order.get)
        if current and not fits(sum(map(parts_of, docs_now)) + sum(map(parts_of, docs)), len(current) + 1):
            close(current, docs_now, "outline", _label(current, position), False)
            current, docs_now = [], []
        current.append(item)
        docs_now += docs
        claimed.update(docs)
        if len(current) == 1 and not fits(sum(map(parts_of, docs_now)), 1):  # one item alone over the ceiling
            close(current, docs_now, "outline", _label(current, position), True)
            current, docs_now = [], []
    if current:
        close(current, docs_now, "outline", _label(current, position), False)

    rest = [where for where in documents if where not in claimed]
    small: list = []  # the documents no item reached, in groups that are filled up to the ceiling

    def flush() -> None:
        found = [where for _, group in small for where in group]
        close(None, found, "source", small[0][0] if len(small) == 1 else f"{small[0][0]} 외 {len(small) - 1}곳", False)
        small.clear()

    for label, group, big in _source_groups(rest, parts_of, fits) if rest else []:
        total = sum(map(parts_of, group))
        if small and (big or not fits(sum(parts_of(where) for _, found in small for where in found) + total)):
            flush()
        if big:
            close(None, group, "source", label, True)
        else:
            small.append((label, group))
    if small:
        flush()

    seconds, workers = est["seconds_per_call"], max(1, est["workers"])
    for number, batch in enumerate(batches, 1):
        parts = [part for where in batch["docs"] for part in documents[where]]
        fresh = sum(part["key"] not in have for part in parts)
        count = len(batch["group"] or ())
        pages = count if closed else min(cap, count + math.ceil(len(parts) / 4))
        high, low = fresh + 4 * pages, fresh + 2 * count
        batch.update(id=f"b{number:02}", parts=len(parts), parts_uncached=fresh, documents=len(batch["docs"]),
                     calls_low=low, calls_high=high, minutes_high=round(high * seconds / 60 / workers, 1),
                     item_ids=[item["id"] for item in batch["group"] or ()])
    return batches


def shown(batch: dict) -> dict:
    """A batch as the screen gets it: ids and counts, no document list."""
    out = {key: batch[key] for key in ("id", "label", "kind", "documents", "parts", "parts_uncached", "calls_low",
                                       "calls_high", "minutes_high", "big")}
    if batch["kind"] == "outline":
        out["items"] = batch["item_ids"]
    else:
        folders: dict = {}
        for where in batch["docs"]:
            folders[where[0], _folder_of(where)] = folders.get((where[0], _folder_of(where)), 0) + 1
        out["sources"] = [{"source": source, "folder": folder, "documents": count}
                          for (source, folder), count in list(folders.items())[:LISTED]]
        out["sources_more"] = max(0, len(folders) - LISTED)
    return out


def plan_batches(project, data: dict, guide: dict, outline: dict | None, est: dict, ceiling: int | None = None, *,
                 sources=None, prepared=None) -> list[dict]:
    """[{id, label, kind: "outline"|"source", items | sources, documents, parts, parts_uncached, calls_low, calls_high,
    minutes_high, big}], or [] when the estimate's `calls_high` is within `ceiling` (default `wiki_build.AUTO_CALLS`).
    `prepared`: the (run, view) `wiki_build.prepare` made, when the caller has them."""
    return [shown(batch) for batch in layout(project, data, guide, outline, est, ceiling, sources=sources,
                                             prepared=prepared)]
