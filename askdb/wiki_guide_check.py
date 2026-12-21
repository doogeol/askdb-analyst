"""Guide conformance. Scanning never changes pages. Only explicit actions may propose or apply a rewrite."""
from __future__ import annotations

import asyncio
import datetime as dt
import re

from . import document_language, osdep, statlog, wiki, wiki_build, wiki_confirm, wiki_guide, wiki_history, wiki_outline
from .ingest import redact

LIMIT = 100
BUDGET = 20
STALE = "그 사이 문서나 가이드가 바뀌었습니다. 다시 점검하세요."


def settings(project):
    guide = wiki_guide.load(project)
    if not guide:
        raise wiki.Conflict("먼저 위키 가이드를 저장하세요.")
    return guide, wiki_guide.load_outline(project, guide) or {"items": [], "exempt": [], "mode": "open", "version": 0}


def match(page, outline):
    key = wiki.title_key(page.title)
    for item in outline["items"]:
        if item["id"] == page.meta.get("outline_item") or item["page"] == page.rel:
            return item
    return next((item for item in outline["items"] if item["kind"] == page.kind
                 and key in {wiki.title_key(n) for n in [item["title"], *item["aliases"]]}), None)


def body_of(page):
    return page.block if page.block is not None else page.before


def key_of(page, guide, item):
    return wiki.sha("\0".join((wiki.sha(page.raw), page.rel, wiki_guide.page_hash(guide, item),
                               wiki_guide.hashes(guide)["check"], wiki_guide.rubric(guide, item))))


def cache(project, key):
    folder = wiki_outline.guide_folder(project) / "check"
    path = folder / f"{key}.json"
    if any(osdep.unsafe_destination(p) for p in (project.artifacts, folder.parent.parent, folder.parent, folder, path)):
        raise wiki.WikiError("점검 기록을 저장할 위치를 확인하세요.")
    return path


def row(project, page, guide, outline):
    item = match(page, outline)
    exempt = page.rel in outline["exempt"]
    meta = dict(page.meta)
    if item:
        meta["outline_item"] = item["id"]
    else:
        meta.pop("outline_item", None)
    flags = wiki_guide.inspect(meta, body_of(page), guide, outline, page.rel) if not (exempt or page.big) else []
    key = key_of(page, guide, item)
    check = wiki.read_json(cache(project, key)) if not exempt else {}
    if check.get("guide") not in ("pass", "flagged"):
        check = {}
    built = (page.owned and meta.get("guide_hash") == wiki_guide.page_hash(guide, item)
             and meta.get("guide_check") in ("pass", "flagged"))
    if not exempt:
        codes = check.get("flags") if check else meta.get("guide_flags") if built else None
        if isinstance(codes, list):
            flags.extend(k for k in codes if isinstance(k, str) and k in wiki_guide.FLAG_WORDS and k.startswith("R") and k != "R7")
        if isinstance(page.meta.get("guide_flags"), list) and "R7" in page.meta["guide_flags"] and not page.big:
            flags.append("R7")
    sentences = check.get("sentences") if isinstance(check.get("sentences"), dict) else {}
    return {"path": page.rel, "title": redact(page.title)[0], "sha": wiki.sha(page.raw),
            "status": page.status, "flags": flags, "exempt": exempt, "big": page.big, "item": item and item["id"],
            "built": meta.get("guide_check") if built else None, "grounded": check.get("grounded"),
            "model": "flagged" if check.get("grounded") is False else check.get("guide"),
            "sentences": {k: redact(str(sentences[k]))[0][:200] for k in flags if k in sentences},
            "replace": page.owned and page.status == "draft" and wiki.untouched_outside(page)}


def report(project, selected=None):
    guide, outline = settings(project)
    rows = [row(project, wiki.whole(p), guide, outline) for p in wiki.pages(project)
            if p.kind != "index" and p.status != "rejected" and (selected is None or p.rel in selected)]
    if selected is not None and len(rows) != len(set(selected)):
        raise wiki.WikiError("점검할 문서를 찾을 수 없습니다.")
    missing = [r for r in rows if not (r["model"] or r["big"] or r["exempt"])]
    counts = {"pages": len(rows), "flagged": sum(bool(r["flags"]) or r["model"] == "flagged" for r in rows),
              "unchecked": len(missing), "cached": sum(bool(r["model"]) for r in rows),
              "exempt": sum(r["exempt"] for r in rows)}
    return {"guide_version": guide["version"], "outline_version": outline["version"], "rows": rows,
            "counts": counts, "words": wiki_guide.FLAG_WORDS, "budget": min(BUDGET, len(missing)), "limit": LIMIT}


def one(project, path, sha, versions):
    guide, outline = settings(project)
    page = wiki.find(project, path)
    if sha != wiki.sha(page.raw) or any(versions.get(k, n) != n for k, n in (
            ("guide_version", guide["version"]), ("outline_version", outline["version"]))):
        raise wiki.Conflict(STALE)
    if page.kind == "index" or page.status == "rejected":
        raise wiki.WikiError("목차와 버린 문서는 점검 대상이 아닙니다.")
    return guide, outline, page, match(page, outline)


def change(project, path, sha, data):
    with wiki.lock(project):
        guide, outline, page, item = one(project, path, sha, data)
        if data["action"] == "remove_outline":
            if not item:
                raise wiki.Conflict("개요에 없는 문서입니다.")
            outline["items"].remove(item)
        elif data["action"] == "exempt":
            outline["exempt"].append(page.rel)
        else:
            outline["exempt"] = [p for p in outline["exempt"] if p != page.rel]
        saved, _ = wiki_guide.save_outline(project, outline, outline["version"], guide)
        return {"outline_version": saved["version"]}


def prepare(project, path, sha, versions):
    guide, outline, page, item = one(project, path, sha, versions)
    if page.big or page.rel in outline["exempt"]:
        raise wiki.WikiError("큰 문서나 점검에서 제외한 문서는 AI로 점검할 수 없습니다.")
    run = wiki_build.Run(guide, outline)
    form = item["form"] if item else wiki_build.default_form(guide, page.kind)
    spec = {"facet": item or {"form": form}, "title": wiki.clean(page.title), "form": form}
    block = redact(body_of(page), keep_lines=True)[0]
    body, _, evidence = block.partition("\n## 근거\n")
    # A manually written page has no evidence list. It can only be rephrased from its own text.
    notes = evidence.split("\n## 관련\n")[0].strip()
    numbered = re.findall(r"(?m)^(\d{1,5})\. ", notes)
    if numbered and [int(x) for x in numbered] == list(range(1, len(numbered) + 1)):
        count = len(numbered)
    else:
        notes, count = "1. " + body, 1
    return run, spec, item, page, body, notes, count


async def check_model(project, plan, budget, call, say):
    needed = [r for r in plan["rows"] if not (r["model"] or r["exempt"] or r["big"])][:budget]
    checked = calls = 0
    for i, entry in enumerate(needed):
        say("model", {"section": [i + 1, len(needed)]})
        run, spec, item, page, body, notes, _ = await asyncio.to_thread(prepare, project, entry["path"], entry["sha"], plan)
        key = key_of(page, run.guide, item)
        prompt = wiki_build.verify_prompt(run, spec, notes[:3500], body[:5500])
        reply = await call(prompt)
        calls += 1
        verdict = wiki_guide.parse_verdict(reply)
        if verdict["guide"] == "none":
            continue
        verdict["sentences"] = {k: redact(v)[0] for k, v in verdict["sentences"].items()}
        await asyncio.to_thread(wiki.write_json, cache(project, key), verdict)
        checked += 1
    return {"kind": "check", "calls": calls, "checked": checked, "unreadable": calls - checked}


async def rewrite(project, path, sha, data, call):
    run, spec, item, page, body, notes, count = await asyncio.to_thread(prepare, project, path, sha, data)
    if len(notes) > wiki_build.notes_room(run, spec):
        raise wiki.WikiError("근거가 길어 한 번에 다시 쓸 수 없습니다. 문서를 나누거나 위키 만들기를 이용하세요.")
    prompt = wiki_build.compose_prompt(run, spec, notes)
    reply = await call(prompt)
    draft = wiki_build.accepted_guided(reply, count, run, spec["form"])
    if not draft:
        raise wiki.WikiError("새 초안의 형식이나 근거 번호가 맞지 않습니다. 기존 문서는 그대로 두었습니다.")
    draft = document_language.Guard(evidence=(body, notes)).marked(draft)
    verdict = wiki_guide.parse_verdict(await call(wiki_build.verify_prompt(run, spec, notes, draft)))
    if not verdict["grounded"] or verdict["guide"] != "pass":
        raise wiki.WikiError("새 초안이 근거·가이드 점검을 통과하지 못했습니다. 기존 문서는 그대로 두었습니다.")
    meta = {"guide": run.guide["id"], "guide_version": run.guide["version"],
            "guide_hash": wiki_guide.page_hash(run.guide, item), "guide_check": "pass", "guide_flags": [],
            "form": spec["form"]}
    if item:
        meta["outline_item"] = item["id"]
    original = "\n## 근거\n" in body_of(page) and notes != "1. " + body
    block = wiki_build.page_block({**spec, "related": []}, draft,
                                  body_of(page).partition("\n## 근거\n")[2] if original else "1. 이 문서의 이전 본문")(lambda _: None)
    if wiki_guide.inspect(meta, block, run.guide, run.outline, path):
        raise wiki.WikiError("가이드의 형식이나 용어에 맞지 않아 기존 문서를 그대로 두었습니다.")
    return {"key": wiki.sha(sha + block), "meta": meta, "body": "composed", "block": block,
            "sources": page.sources, "reason": "guide"}


def apply(project, path, sha, versions, proposal):
    with wiki.lock(project):
        _, _, page, _ = one(project, path, sha, versions)
        pending = wiki.load_pending(project)
        if wiki.is_stale(page, pending):
            raise wiki.Conflict("먼저 새 초안을 확인하세요.")
        replace = page.owned and page.status == "draft" and wiki.untouched_outside(page)
        if replace:
            block = proposal["block"]
            meta = {**page.meta, **proposal["meta"], "updated": dt.date.today().isoformat(),
                    "built_from": proposal["key"], "auto_sha": wiki.block_sha(block), "body": "composed"}
            written = wiki_confirm.stamped(wiki.rewrite(page, meta, block), page)
            wiki.check_size(written)
            wiki_history.keep(project, page, "ai")
            wiki.write_file(page.path, written)
            statlog.emit(project, "wiki.save", a="job", name=path, w="ai")
        else:
            pending[page.rel] = proposal
            wiki.write_json(wiki.pending_path(project), pending)
        wiki.write_index(project)
        return {"kind": "conform", "path": path, "proposed": not replace, "calls": 2}
