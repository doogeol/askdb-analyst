"""The trial build and the retrofit of a wiki built without a guide (design wiki guide §4.5, §4.7).

A sample reads only the documents three outline items point at and writes and checks those three pages with the very
keys and prompts of the guided build, so the full build that follows makes no call for them. Nothing is written under
`wiki/`: the pages are kept as `artifacts/wiki/sample/<hash>/sample.json` and in the build's own caches.
`adopt_notes` copies the notes an unguided build cached to the keys a guided build looks for, with no model.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import shutil

from . import wiki, wiki_build, wiki_guide
from .config import Project

SAMPLE_ITEMS = 3  # pages of a sample
MOST_ITEMS = 6  # items a request may name
MOST_PARTS = 12  # parts read per item
KEEP_SAMPLES = 5  # sample folders kept (the newest)
FILE = "sample.json"
QUICK = ("shorter", "longer", "easier", "expert", "polite", "plain", "brief", "stricter")
LENGTHS = ("short", "normal", "long")
LADDER = ("newcomer", "staff", "analyst")  # easier to more expert
QUOTE_STEP = 60  # characters more of a quoted passage at "stricter"
NO_OUTLINE = "시험 빌드는 개요에 문서가 있어야 합니다. 개요를 먼저 만드세요."
CARD_FILE = "wiki-guide.json"


class SampleError(wiki.WikiError):
    status, code = 409, "sample"


def folder(project: Project):
    return project.artifacts / "wiki" / "sample"


# --- the pick ------------------------------------------------------------------------------------

def hinted(item: dict, data: dict | None) -> list[tuple]:
    """The documents of the data that an item names (its hints, and its own document under `group_by: document`)."""
    names = [wiki.nfc(h) for h in item.get("hints") or ()]
    if item.get("doc"):
        names.append(wiki.nfc(f"{item['doc']['source']}/{item['doc']['path']}"))
    if data is None:
        return []
    named = set(names)
    return [where for where in data["documents"] if wiki.nfc(f"{where[0]}/{where[1]}") in named]


def pick(guide: dict, outline: dict | None, data: dict | None, n: int = SAMPLE_ITEMS) -> list[str]:
    """The ids of the items a sample writes, no model: 꼭 필요 first, then the most hinted documents, one item per form
    where there are enough forms; ties by the item's place in the outline, then its id."""
    items = list((outline or {}).get("items") or ())
    order = sorted(range(len(items)), key=lambda i: (not items[i]["must"], -len(hinted(items[i], data)), i, items[i]["id"]))
    chosen, forms = [], set()
    for number in order:
        if len(chosen) < n and items[number]["form"] not in forms:
            chosen.append(number)
            forms.add(items[number]["form"])
    chosen += [number for number in order if number not in chosen][:max(0, n - len(chosen))]
    return [items[number]["id"] for number in chosen]


# --- the run -------------------------------------------------------------------------------------

class _Calls:
    """What `read_parts` and `write_guided` ask of their calls: `call`, `failed`. One call is `call(prompt)`, retried
    once; a prompt that is too long, or a call that failed twice, is None. Three failures in a row stop the sample."""

    def __init__(self, call):
        self.call_of, self.made, self.streak, self.failed, self.error = call, 0, 0, set(), None

    async def call(self, prompt: str) -> str | None:
        if len(prompt) > wiki_build.MAX_PROMPT:
            return None
        why = ""
        for _ in (1, 2):
            self.made += 1
            try:
                reply = await self.call_of(prompt)
            except Exception as exc:  # a cancel is not an Exception
                why = str(exc)
                continue
            self.streak = 0
            return reply
        self.streak += 1
        if self.streak >= wiki_build.FAILURES:
            self.error = f"{wiki_build.GAVE_UP} ({why[:300]})"
            raise wiki_build.Stop("errors")
        return None


def item_parts(item: dict, view: dict, data: dict, chosen: set) -> list[dict]:
    """The parts a sample reads for one item: those of its hinted documents that the guide's lens and depth take
    (the very parts, keys included, of the full build), else the parts that name the item. At most MOST_PARTS."""
    wanted = [where for where in hinted(item, data) if where in view["documents"] and where[0] in chosen]
    parts = [part for where in wanted for part in view["documents"][where]["parts"]]
    if not parts:
        names = [wiki.nfc(name).casefold() for name in (item["title"], *item["aliases"]) if name]
        parts = [part for where, doc in view["documents"].items() if where[0] in chosen for part in doc["parts"]
                 if any(name in wiki.nfc(part["text"]).casefold() for name in names)]
    return parts[:MOST_PARTS]


def facet_of(guide: dict) -> str:
    found = wiki_guide.hashes(guide)
    return wiki.sha("\0".join((found["read"], found["write"], found["check"])))[:12]


def text_of(page: dict) -> str:
    """The page as the build would write its block, without its links."""
    return page["block"](lambda wanted: None)


async def run_sample(project: Project, choice, guide: dict, outline: dict | None, items: list[str] | None, say,
                     call, *, snapshot=None) -> dict:
    """Read, write and check the pages of `items` (ids; None: `pick`), keep the result. `call(prompt)` is the model
    (a coroutine); `say(stage, progress)` tells what is done. Raises `SampleError` when nothing could be done."""
    began = dt.datetime.now(dt.timezone.utc)
    data = await wiki_build.read_documents(project, True, snapshot)
    if not (outline and outline.get("items")):
        raise SampleError(NO_OUTLINE, "no_outline")
    by_id = {item["id"]: item for item in outline["items"]}
    ids = pick(guide, outline, data) if items is None else list(dict.fromkeys(items))
    if not ids or any(i not in by_id for i in ids):
        raise SampleError("시험할 개요 항목을 찾을 수 없습니다.", "no_item")
    chosen = set(wiki_build.selection(project, data))
    run, view, _ = await asyncio.to_thread(wiki_build.prepare, project, data, guide, outline, chosen, choice)
    wanted = [part for i in ids for part in item_parts(by_id[i], view, data, chosen)]
    needed = list({part["key"]: part for part in wanted if wiki_build.cached_notes(project, part) is None}.values())
    calls = _Calls(call)
    existing = wiki.pages(project)
    titles = [wiki.clean(p.title) for p in existing if p.kind in ("term", "rule", "topic") and p.status != "rejected"]
    titles = list({wiki.title_key(t): t for t in [*(i["title"] for i in run.items), *titles]}.values())

    def emit(event: dict) -> None:
        say(event["stage"], {"done": event["done"], "total": event["total"], "item": event["item"]})

    result = {"parts": {"done": 0, "cached": 0, "failed": 0, "left": 0}, "dropped": 0}

    def routed() -> list[dict]:
        found = [s for s in wiki_build.route(run, wiki_build.notes_of(project, view)[0], existing)
                 if s["item"] and s["item"]["id"] in ids]
        return sorted(found, key=lambda s: ids.index(s["item"]["id"]))

    try:
        await wiki_build.read_parts(project, calls, needed, result, titles, emit, run)
        await wiki_build.write_guided(project, calls, run, routed(), chosen, emit)
    except wiki_build.Stop:  # the model failed three times in a row
        pass
    specs = routed()
    if calls.error and not specs_done(project, run, specs):
        raise SampleError(calls.error, "ai")
    if needed and not specs:
        raise SampleError("AI가 읽을 수 있는 답을 내지 않았습니다. 다시 시도하세요.", "ai")
    say("save", None)
    pages = []
    for spec in specs:
        page = wiki_build.guided_page(project, run, spec, calls.failed)
        key = wiki_build.spec_key(run, spec)
        check = wiki.read_json(wiki_build.cache_path(project, "checks", wiki_build.check_key(run, key)))
        meta = page["meta"]
        pages.append({"item": spec["item"]["id"], "title": spec["title"], "form": spec["form"], "text": text_of(page),
                      "flags": meta["guide_flags"], "check": ({"grounded": check["grounded"], "guide": check["guide"]}
                                                              if check else None),
                      "sentences": check.get("sentences") or {} if check else {}, "notes": len(spec["notes"]),
                      "documents": sorted({f"{n['source']}/{n['path']}" for n in spec["notes"]}),
                      "pending": bool(page["tentative"])})
    found = {p["item"] for p in pages}
    body = {"version": 1, "guide": guide["id"], "guide_version": guide["version"], "hashes": wiki_guide.hashes(guide),
            "outline_version": outline["version"], "made_at": began.isoformat(timespec="milliseconds"), "calls": calls.made,
            "items": ids, "pages": pages,
            "missing": [{"item": i, "title": by_id[i]["title"]} for i in ids if i not in found],
            "reading": {"parts": len(wanted), "read": result["parts"]["done"], "failed": result["parts"]["failed"]}}
    where = folder(project) / facet_of(guide)
    wiki.write_json(where / FILE, body)
    prune(project, where.name)
    return {"kind": "sample", "calls": calls.made, "pages": len(pages), "missing": len(body["missing"])}


def specs_done(project: Project, run, specs: list) -> bool:
    """Whether the stop of a failing model left a usable sample: every page it was to make has its body cached."""
    return bool(specs) and all(wiki.read_json(wiki_build.cache_path(project, "pages", wiki_build.spec_key(run, s)))
                               for s in specs if len(s["notes"]) > 1)


def prune(project: Project, keep: str) -> None:
    """Only the newest KEEP_SAMPLES folders stay."""
    try:
        found = sorted((p for p in folder(project).iterdir() if p.is_dir() and p.name != keep),
                       key=lambda p: wiki.read_json(p / FILE).get("made_at") or "", reverse=True)
    except OSError:
        return
    for old in found[KEEP_SAMPLES - 1:]:
        shutil.rmtree(old, ignore_errors=True)


# --- what the guide shows --------------------------------------------------------------------------

def latest(project: Project, current: dict | None = None) -> dict | None:
    """The newest sample; of those made at the same moment the one of the guide's `current` hashes."""
    try:
        found = [wiki.read_json(p / FILE) for p in folder(project).iterdir() if p.is_dir()]
    except OSError:
        return None
    found = [s for s in found if isinstance(s.get("pages"), list) and isinstance(s.get("hashes"), dict)]
    return max(found, key=lambda s: (s.get("made_at") or "", s["hashes"] == current)) if found else None


def sample_status(project: Project, guide: dict | None, outline: dict | None = None) -> dict | None:
    """The newest sample, `stale` when a facet of the guide changed since it was made, `outline_changed` when the
    outline did; None when there is no guide or no sample."""
    if guide is None:
        return None
    now = wiki_guide.hashes(guide)
    found = latest(project, now)
    if found is None:
        return None
    return {**found, "stale": found["hashes"] != now,
            "outline_changed": outline is not None and found.get("outline_version") != outline.get("version")}


def quick_change(guide: dict, change: str) -> dict:
    """The guide after one quick change of the sample screen; the same guide when the knob is at its end."""
    if change not in QUICK:
        raise SampleError("바꿀 수 있는 것: 더 짧게, 더 길게, 더 쉽게, 더 전문적으로, 존댓말, 평서형, 개조식, 근거 더 엄격히.",
                          "bad_change")
    new = {**guide, "character": dict(guide["character"])}
    char = new["character"]
    if change in ("shorter", "longer"):
        step = LENGTHS.index(char["length"]) + (-1 if change == "shorter" else 1)
        char["length"] = LENGTHS[min(len(LENGTHS) - 1, max(0, step))]
    elif change in ("easier", "expert"):
        now = LADDER.index(new["audience"]) if new["audience"] in LADDER else None
        if now is None:
            new["audience"] = LADDER[0] if change == "easier" else LADDER[-1]
        else:
            new["audience"] = LADDER[min(len(LADDER) - 1, max(0, now + (-1 if change == "easier" else 1)))]
    elif change == "stricter":
        char["evidence"] = "strict"
        char["quote_chars"] = min(300, char["quote_chars"] + QUOTE_STEP)
    else:
        char["tone"] = change
    return new


# --- the retrofit ----------------------------------------------------------------------------------

def card_file(project: Project):
    return project.local / CARD_FILE


def retrofit(project: Project, guide: dict | None, problems: list | None = None) -> dict:
    """{card, pages}: the card "가이드 만들기" shows on a wiki that has pages of kind term, rule or topic and no guide, until
    the person sets it aside."""
    found = sum(page.kind in ("term", "rule", "topic") for page in wiki.pages(project))
    dismissed = bool(wiki.read_json(card_file(project)).get("card_dismissed"))
    return {"card": bool(found) and guide is None and not problems and not dismissed, "pages": found}


def dismiss_card(project: Project) -> None:
    project.local.mkdir(exist_ok=True)
    ignore = project.local / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    wiki.write_json(card_file(project), {"version": 1, "card_dismissed": True})


def adopt_notes(project: Project, data: dict, guide: dict, outline: dict | None = None) -> dict:
    """{copied, skipped}: for every part a guided build of this guide reads, whose notes an unguided build cached and
    whose guided notes are not there, copy the file to the guided key. No model. `data` is `gather(project, True)`;
    `skipped` counts the parts that had no unguided notes to take. The copy is a file copy: bytes as they were."""
    if outline is None:
        try:
            outline = wiki_guide.load_outline(project, guide)
        except wiki_guide.GuideError:
            outline = None
    chosen = set(wiki_build.selection(project, data))
    depth = guide["character"]["depth"]
    view = wiki_build.scan(data, guide, outline, wiki_build.lens_flags(data, guide, outline),
                           "deep" if depth == "auto" else depth, wiki_guide.hashes(guide)["read"])
    copied = skipped = 0
    for where, document in view["documents"].items():
        if where[0] not in chosen:
            continue
        for part in document["parts"]:
            old = wiki_build.cache_path(project, "notes", wiki.sha(wiki_build.PROMPT_VERSION + part["text"]))
            new = wiki_build.cache_path(project, "notes", part["key"])
            if new.is_file():
                continue
            if wiki_build.read_notes(str(old.parent), old.stem) is None:
                skipped += 1
                continue
            wiki_build.ensured(new)
            shutil.copyfile(old, new)
            copied += 1
    return {"copied": copied, "skipped": skipped}
