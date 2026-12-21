"""Large input (design wiki guide §5.5, slice 2): a build too big for one run is split into batches, run one after
another in one run, each leaving a usable wiki; what was not read is listed per document; the cache's size and its
clean-up. No real model: `backends.complete` is scripted (the model of test_wiki_guided_build)."""
import asyncio

import pytest

from askdb import wiki, wiki_batches, wiki_build, wiki_guide
from test_wiki import API, CHOICE, client, files, post, text, until
from test_wiki_guided_build import (GModel, DOCS, build, held, long_doc, make_project, nested_project, page,  # noqa: F401
                                    put_guide, put_outline, quick, scripted, setup)

NESTED = {
    "규정/a.md": "용어 환불 기간: 주문 후 7일 안에 환불한다.\n용어 교환 절차: 수령 후 14일 안에 교환을 신청한다.\n",
    "규정/b.md": "용어 환불 기간: 결제 수단에 따라 3일이 더 걸린다.\n용어 교환 절차: 교환 배송비는 고객이 낸다.\n",
    "faq/c.md": "용어 배송 기간: 평일 기준 2일 안에 도착한다.\n",
    "faq/d.md": "용어 배송 기간: 도서 산간은 하루가 더 걸린다.\n",
    "faq/e.md": "용어 포인트 적립: 구매 금액의 1퍼센트를 적립한다.\n",
}


@pytest.fixture
def big(tmp_path, monkeypatch):
    """Five documents in two folders; a build of them is 'large' above six calls."""
    monkeypatch.setattr(wiki_build, "AUTO_CALLS", 6)
    return nested_project(tmp_path, NESTED)


def make_guide(project, items=None, **char):
    return setup(project, items=items, depth="normal", read_scope="all", **char)


def estimated(project, guide, outline):
    return wiki_build.estimate(project, wiki_build.gather(project, every=True), guide, outline)


def run_batches(project, ids, **given):
    return build(project, batches=ids, **given)


def docs_of(project, guide, outline, ceiling=None):
    data = wiki_build.gather(project, every=True)
    found = wiki_batches.layout(project, data, guide, outline, wiki_build.estimate(project, data, guide, outline), ceiling)
    return found


# --- the layout ------------------------------------------------------------------------------------------------

def test_a_build_that_fits_one_run_has_no_batches(tmp_path, scripted):
    project = nested_project(tmp_path, NESTED)
    guide, outline = make_guide(project)
    found = estimated(project, guide, outline)
    assert "batches" not in found and found["calls_high"] <= wiki_build.AUTO_CALLS
    data = wiki_build.gather(project, every=True)
    assert wiki_batches.plan_batches(project, data, guide, outline, found) == []


def test_a_large_one_is_split_by_source_and_folder_with_every_document_once(big, scripted):
    guide, outline = make_guide(big)
    found = estimated(big, guide, outline)
    batches = found["batches"]
    assert [b["id"] for b in batches] == [f"b{n:02}" for n in range(1, len(batches) + 1)] and len(batches) >= 2
    for batch in batches:
        assert batch["kind"] == "source" and batch["label"].startswith("shop/") and "items" not in batch
        assert batch["calls_low"] <= batch["calls_high"] <= wiki_build.AUTO_CALLS and not batch["big"]
        assert batch["minutes_high"] == round(batch["calls_high"] * found["seconds_per_call"] / 60, 1)
        assert batch["sources"] and {"source", "folder", "documents"} == set(batch["sources"][0])
    assert sum(b["documents"] for b in batches) == 5 and sum(b["parts"] for b in batches) == 5
    inner = docs_of(big, guide, outline)  # the same documents once each, in path order inside a batch
    every = [where for batch in inner for where in batch["docs"]]
    assert sorted(every) == sorted(set(every)) == sorted(wiki_build.gather(big)["documents"])
    assert docs_of(big, guide, outline) == inner and estimated(big, guide, outline)["batches"] == batches  # stable


def test_a_folder_too_big_for_a_batch_is_cut_into_runs_of_documents(big, scripted):
    guide, outline = make_guide(big)
    labels = [b["label"] for b in estimated(big, guide, outline)["batches"]]
    assert "shop/규정" in labels and any(label.startswith("shop/faq 문서 1~") for label in labels)  # faq holds 3 documents


def test_one_document_over_the_ceiling_is_a_batch_of_its_own_and_flagged(big, scripted, monkeypatch):
    monkeypatch.setattr(wiki_build, "AUTO_CALLS", 4)  # even one part is 1 + 4 pages over it
    guide, outline = make_guide(big)
    batches = estimated(big, guide, outline)["batches"]
    assert len(batches) == 5 and all(b["big"] and b["documents"] == 1 for b in batches)
    assert sorted(b["label"] for b in batches) == sorted(f"shop/{path}" for path in NESTED)


def test_with_an_outline_the_items_are_grouped_by_kind_and_title_and_take_their_documents(big, scripted):
    items = [{"kind": "rule", "title": "환불 기간", "form": "rule", "hints": ["shop/faq/e.md"]},
             {"kind": "term", "title": "배송 기간", "form": "definition"},
             {"kind": "term", "title": "교환 절차", "form": "definition"}]
    guide, outline = make_guide(big, items)
    by_id = {i["title"]: i["id"] for i in outline["items"]}
    batches = estimated(big, guide, outline)["batches"]
    outlined = [b for b in batches if b["kind"] == "outline"]
    assert outlined and all(b["calls_high"] <= wiki_build.AUTO_CALLS or b["big"] for b in batches)
    order = [i for b in outlined for i in b["items"]]
    assert order == [by_id["교환 절차"], by_id["배송 기간"], by_id["환불 기간"]]  # terms first, by title; then rules
    assert [b["label"] for b in outlined] == ["용어 1", "용어 2", "규칙 1"]
    assert all(b["big"] == (b["calls_high"] > wiki_build.AUTO_CALLS) for b in batches)
    taken = {where for b in docs_of(big, guide, outline) if b["kind"] == "outline" for where in b["docs"]}
    assert ("shop", "규정/a.md") in taken and ("shop", "faq/e.md") in taken  # by title in the text, by hint
    every = [where for b in docs_of(big, guide, outline) for where in b["docs"]]
    assert sorted(every) == sorted(set(every)) and len(every) == 5  # what no item reached follows by source


# --- the build ------------------------------------------------------------------------------------------------

def test_ticked_batches_run_in_one_run_and_the_others_are_not_read(big, scripted):
    guide, outline = make_guide(big)
    batches = estimated(big, guide, outline)["batches"]
    ticked = [batches[0]["id"], batches[-1]["id"]]
    inner = docs_of(big, guide, outline)  # with their documents
    events = []
    saved = wiki_guide.load(big)
    result = asyncio.run(wiki_build.build(big, CHOICE, {"minutes": 60, "max_calls": None, "guide_version": saved["version"],
                                                        "outline_version": None, "batches": ticked}, events.append))
    assert [(b["id"], b["state"]) for b in result["batches"]] == [
        (b["id"], "done" if b["id"] in ticked else "skipped") for b in batches]
    assert all(set(b) == {"id", "label", "state", "calls", "pages"} for b in result["batches"])
    skipped = next(b for b in batches if b["id"] not in ticked)
    assert next(b for b in result["batches"] if b["id"] == skipped["id"])["calls"] == 0
    sent = scripted.sent()
    assert len(sent) == len(set(sent)) == sum(b["parts"] for b in batches if b["id"] in ticked)
    held = {f"shop/{where[1]}" for b in inner if b["id"] in ticked for where in b["docs"]}
    assert set(sent) == held and result["stopped"] == "done"  # the unticked batch's documents were not read
    assert result["calls"] == sum(b["calls"] for b in result["batches"]) == len(scripted.prompts)
    shown = [e for e in events if "batch" in e]
    assert shown and {(e["batch"], e["batches"]) for e in shown} == {(1, 2), (2, 2)}
    assert {e["label"] for e in shown} == {b["label"] for b in batches if b["id"] in ticked}
    assert {"stage", "done", "total", "item"} <= set(shown[0])
    assert result["not_done"] and all(r["reason"] in ("lens", "cap", "failed", "unread") for r in result["not_done"])
    assert sum(r["parts"] for r in result["not_done"] if r["reason"] == "unread") == skipped["parts"]


def test_after_each_batch_the_pages_and_the_index_are_written(big, scripted):
    guide, outline = make_guide(big)
    batches = docs_of(big, guide, outline)
    firsts, reads = {}, []
    real = scripted.read

    def watch(prompt):  # the files at the first read of each batch: what the batches before it left is already there
        where = tuple(prompt.split("[자료 ", 1)[1].split(" ", 1)[0].split("/", 1))
        reads.append(where)
        for number, batch in enumerate(batches):
            if where in batch["docs"] and number not in firsts:
                firsts[number] = sorted(files(big))
        return real(prompt)

    scripted.read = watch
    result = run_batches(big, [b["id"] for b in batches])
    assert result["stopped"] == "done" and all(b["state"] == "done" for b in result["batches"])
    assert len(firsts) == len(batches) >= 2
    for number in range(1, len(batches)):
        assert "index.md" in firsts[number] and "sources/shop.md" in firsts[number]
        assert len(firsts[number]) >= len(firsts[number - 1])
    assert {len(batch["docs"]) for batch in batches} and all(b["pages"]["new"] + b["pages"]["updated"] >= 1 for b in result["batches"])
    assert "index.md" in files(big) and len(set(reads)) == len(reads) == 5


def test_a_stop_leaves_the_first_batches_done_and_a_wiki_to_use_then_a_build_continues(big, scripted, tmp_path, monkeypatch):
    guide, outline = make_guide(big)
    batches = estimated(big, guide, outline)["batches"]
    ids = [b["id"] for b in batches]
    other = nested_project(tmp_path / "other", NESTED)
    make_guide(other)
    one = build(other, batches=[ids[0]])["calls"]  # what the first batch costs
    scripted.prompts.clear()
    first = run_batches(big, ids, max_calls=one + 1)
    assert first["stopped"] == "calls" and first["calls"] == one + 1
    states = [b["state"] for b in first["batches"]]
    done = states.count("done")
    assert states == ["done"] * done + ["stopped"] * (len(states) - done) and 1 <= done < len(states)
    assert all(b["calls"] == 0 for b in first["batches"][done + 1:]) and sum(b["calls"] for b in first["batches"]) == one + 1
    assert "index.md" in files(big) and any(p.startswith("terms/") for p in files(big))  # a wiki to use
    left = estimated(big, guide, outline)
    assert left["parts_uncached"] == first["parts"]["left"] + first["parts"]["failed"] > 0
    again = run_batches(big, ids)
    assert again["stopped"] == "done" and all(b["state"] == "done" for b in again["batches"])
    read = scripted.sent()
    assert len(read) == len(set(read)) == 5 - 0 and again["parts"]["done"] == left["parts_uncached"]
    # the same input and guide give the same files, in one run or in two
    one_run = nested_project(tmp_path / "one", NESTED)
    make_guide(one_run)
    assert build(one_run)["stopped"] == "done"
    mine, theirs = ({rel: raw for rel, (raw, _) in files(p).items() if not rel.startswith(".guide")} for p in (big, one_run))
    assert mine == theirs


def test_the_estimate_after_a_stopped_build_counts_exactly_the_parts_still_to_read(big, scripted):
    guide, outline = make_guide(big)
    ids = [b["id"] for b in estimated(big, guide, outline)["batches"]]
    first = run_batches(big, ids, max_calls=3)
    assert first["stopped"] == "calls"
    after = estimated(big, guide, outline)
    cached = len(wiki_build.cached_keys(big))
    assert after["parts_uncached"] == after["parts_selected"] - cached == first["parts"]["left"] + first["parts"]["failed"]
    assert sum(b["parts_uncached"] for b in after["batches"]) == after["parts_uncached"]
    again = run_batches(big, [b["id"] for b in after["batches"]])
    assert again["parts"]["done"] == after["parts_uncached"]
    assert len(scripted.sent()) == len(set(scripted.sent())) == 5  # every part was read once over the two builds


def test_the_batch_ids_do_not_move_when_notes_are_cached(big, scripted):
    guide, outline = make_guide(big)
    before = estimated(big, guide, outline)["batches"]
    run_batches(big, [before[0]["id"]])
    after = estimated(big, guide, outline)["batches"]
    assert [(b["id"], b["label"], b["parts"]) for b in after] == [(b["id"], b["label"], b["parts"]) for b in before]
    assert after[0]["parts_uncached"] == 0 and after[0]["calls_low"] == 0


def test_finish_between_two_batches_stops_cleanly_at_the_boundary(big, scripted):
    guide, outline = make_guide(big)
    batches = estimated(big, guide, outline)["batches"]
    stop = asyncio.Event()
    total, reads = batches[0]["parts_uncached"], []
    real = scripted.read

    def watch(prompt):
        reads.append(prompt)
        if len(reads) == total:  # the last part of the first batch: the person ends the reading
            stop.set()
        return real(prompt)

    scripted.read = watch
    result = run_batches(big, [b["id"] for b in batches], finish=stop)
    states = [b["state"] for b in result["batches"]]
    assert result["stopped"] == "finish" and states[0] == "done" and set(states[1:]) == {"stopped"}
    assert len(reads) == total and all(b["calls"] == 0 for b in result["batches"][1:])
    assert result["batches"][0]["pages"]["new"] >= 1 and "index.md" in files(big)
    assert result["parts"]["left"] == sum(b["parts_uncached"] for b in batches[1:])


def test_finish_inside_a_batch_ends_its_reading_and_writes_what_it_has(big, scripted):
    guide, outline = make_guide(big)
    batches = estimated(big, guide, outline)["batches"]
    second = next(b for b in batches if b["parts_uncached"] >= 2)
    stop = asyncio.Event()
    reads = []
    real = scripted.read

    def watch(prompt):
        reads.append(prompt)
        stop.set()  # at the first read
        return real(prompt)

    scripted.read = watch
    result = run_batches(big, [second["id"]], finish=stop)
    assert result["stopped"] == "finish" and result["batches"][[b["id"] for b in batches].index(second["id"])]["state"] == "stopped"
    assert len(reads) == 1 and result["parts"]["left"] == second["parts_uncached"] - 1
    assert result["batches"][0]["state"] in ("skipped", "stopped")
    stopped = next(b for b in result["batches"] if b["id"] == second["id"])
    assert stopped["pages"].get("new", 0) >= 1 and "index.md" in files(big)  # the one part read already makes pages


def test_a_batch_that_is_not_in_the_plan_or_none_at_all_is_refused(big, scripted):
    guide, outline = make_guide(big)
    ids = [b["id"] for b in estimated(big, guide, outline)["batches"]]
    for wrong in (["b99"], [], ids + ["b99"], "b01", [1]):
        with pytest.raises(wiki.WikiError):
            run_batches(big, wrong)
    assert scripted.prompts == []


def test_batches_are_ignored_when_the_input_is_not_large(tmp_path, scripted):
    project = nested_project(tmp_path, NESTED)
    make_guide(project)
    result = build(project, batches=["b01"])
    assert "batches" not in result and result["stopped"] == "done"


def test_an_unguided_build_has_no_batches_key(tmp_path, scripted):
    project = make_project(tmp_path, DOCS, shop=False)
    result = asyncio.run(wiki_build.build(project, CHOICE, {"minutes": 60, "max_calls": None, "batches": ["b01"]}))
    assert "batches" not in result


def test_one_budget_for_all_ticked_batches(big, scripted):
    guide, outline = make_guide(big)
    batches = estimated(big, guide, outline)["batches"]
    result = run_batches(big, [b["id"] for b in batches])
    from math import ceil
    assert result["calls"] <= ceil(sum(b["calls_high"] for b in batches) * wiki_build.BUDGET_MARGIN)
    stopped = run_batches(big, [b["id"] for b in batches], max_calls=0)  # nothing to do: all cached
    assert stopped["calls"] == 0


def test_a_closed_outline_writes_only_its_items_batch_by_batch(big, scripted):
    items = [{"kind": "rule", "title": "환불 기간", "form": "rule"}, {"kind": "term", "title": "배송 기간", "form": "definition"}]
    guide, outline = make_guide(big, items, )
    guide = put_guide(big, guide)
    outline = put_outline(big, guide, items, "closed")
    found = estimated(big, guide, outline)
    for batch in found["batches"]:  # a closed outline: items are the pages, nothing else
        assert batch["calls_high"] == batch["parts_uncached"] + 4 * len(batch.get("items", ()))
    result = run_batches(big, [b["id"] for b in found["batches"]])
    assert result["stopped"] == "done" and all(b["state"] == "done" for b in result["batches"])
    made = sorted(p for p in files(big) if p.startswith(("terms/", "rules/", "topics/")))
    assert made == ["rules/환불_기간.md", "terms/배송_기간.md"] and result["guide"]["off_outline"] >= 1


def test_what_is_left_after_a_stop_may_fit_one_run_and_is_then_not_split(big, scripted, monkeypatch):
    guide, outline = make_guide(big)
    ids = [b["id"] for b in estimated(big, guide, outline)["batches"]]
    run_batches(big, ids[:-1])
    monkeypatch.setattr(wiki_build, "AUTO_CALLS", 10)  # the two parts left are 2 + 4 x 2 calls at most
    left = estimated(big, guide, outline)
    assert "batches" not in left and left["parts_uncached"] >= 1
    result = run_batches(big, ids)  # the names of a layout that is no more: the rest is built in one run
    assert "batches" not in result and result["stopped"] == "done" and result["parts"]["done"] == left["parts_uncached"]


# --- what was not read ----------------------------------------------------------------------------------------

def test_the_source_page_says_per_document_what_was_not_read_and_why(tmp_path, scripted, monkeypatch):
    monkeypatch.setattr(wiki_build.subwork, "workers", lambda **kwargs: 1)  # fail and retry the same part first
    docs = {"long.md": long_doc(set(range(1, 31)), 30), "c.md": "weather sunshine only.\n",
            "a.md": "용어 환불 기간: 주문 후 7일 안에 환불한다.\n" + "가" * 4100 + "\n용어 교환 절차: 수령 후 환불한다.\n"}
    project = make_project(tmp_path, docs, shop=False)
    setup(project, items=None, depth="light")
    scripted.fail = [True, True, False]  # the first part cannot be read (two tries)
    result = build(project, max_calls=8)
    shown = text(project, "sources/shop.md")
    rows = {(r["path"], r["reason"]): r["parts"] for r in result["not_done"]}
    assert rows[("c.md", "lens")] == 1 and "가이드와 관련이 없어 읽지 않음 1부분" in shown
    assert rows[("long.md", "cap")] == 20 and "문서당 한도를 넘어 읽지 않음 20부분" in shown
    failed = sum(n for (path, reason), n in rows.items() if reason == "failed")
    waiting = sum(n for (path, reason), n in rows.items() if reason == "unread")
    assert failed >= 1 and f"읽지 못함 {failed}부분" in shown
    assert waiting >= 1 and f"아직 읽지 않음 {waiting}부분" in shown
    data = wiki_build.gather(project, every=True)
    guide = wiki_guide.load(project)
    found = wiki_build.estimate(project, data, guide, None)
    lens = sum(n for (path, reason), n in rows.items() if reason == "lens")
    assert found["skipped_by_lens"] == lens >= 1 and found["cut_by_cap"] == 20  # the numbers of the page
    assert found["parts_uncached"] == result["parts"]["left"] + failed  # a failed part is still to read


def test_an_unguided_overview_is_what_it_was(tmp_path, scripted):
    project = make_project(tmp_path, DOCS, shop=False)
    asyncio.run(wiki_build.build(project, CHOICE, {"minutes": 60, "max_calls": 2}))
    shown = text(project, "sources/shop.md")
    assert "읽지 못함" not in shown and "문서당 한도" not in shown and "아직 읽지 않음 " not in shown.replace("- 아직 읽지 않음", "")


# --- the cache ------------------------------------------------------------------------------------------------

def test_the_cache_is_counted_and_only_what_no_key_refers_to_is_cleaned(tmp_path, scripted):
    project = make_project(tmp_path, DOCS, shop=False)
    guide, outline = setup(project, depth="normal")
    build(project)
    stats = wiki_build.cache_stats(project)
    assert stats["notes"] == 2 and stats["pages"] >= 2 and stats["checks"] >= 2
    assert stats["files"] == stats["notes"] + stats["pages"] + stats["checks"] and stats["bytes"] > 0
    assert stats["per_1000_parts_bytes"] == round(
        sum(p.stat().st_size for kind in ("notes", "pages", "checks")
            for p in (project.artifacts / "wiki" / kind).iterdir()) / stats["notes"] * 1000)
    before = files(project)
    data = wiki_build.gather(project, every=True)
    assert wiki_build.clean_cache(project, data, guide, outline) == {"removed": 0, "bytes": 0}
    assert wiki_build.cache_stats(project) == stats and files(project) == before
    # another guide: the notes of the old read facet are no longer looked for
    other = put_guide(project, {**guide, "include": ["환불"]})
    assert wiki_guide.hashes(other)["read"] != wiki_guide.hashes(guide)["read"]
    build(project)
    grown = wiki_build.cache_stats(project)
    assert grown["notes"] == 4
    outline = wiki_guide.load_outline(project, other)
    dry = wiki_build.clean_cache(project, wiki_build.gather(project, every=True), other, outline, dry=True)
    assert dry["removed"] >= 2 and wiki_build.cache_stats(project) == grown
    # the unguided notes (keys without a guide) and those of the current guide stay
    before = files(project)
    done = wiki_build.clean_cache(project, wiki_build.gather(project, every=True), other, outline)
    assert done == dry and wiki_build.cache_stats(project)["notes"] == 2
    kept = {p.stem for p in (project.artifacts / "wiki" / "notes").iterdir()}
    parts = [p for d in wiki_build.gather(project, every=True)["documents"].values() for p in d["parts"]]
    read = wiki_guide.hashes(other)["read"]
    assert kept == {wiki.sha(wiki_build.PROMPT_VERSION + read + p["text"]) for p in parts}
    assert files(project) == before  # the wiki itself is never touched, not even its modification times
    with pytest.raises(ValueError):
        wiki_build.clean_cache(project, data, other, outline, mode="all")


def test_the_unguided_keys_stay_with_a_guide(tmp_path, scripted):
    project = make_project(tmp_path, DOCS, shop=False)
    asyncio.run(wiki_build.build(project, CHOICE, {"minutes": 60, "max_calls": None}))
    guide, outline = setup(project, depth="normal")
    data = wiki_build.gather(project, every=True)
    assert wiki_build.clean_cache(project, data, guide, outline)["removed"] == 0
    assert wiki_build.cache_stats(project)["notes"] == 2


def test_the_cache_routes_and_no_clean_while_a_build_runs(tmp_path, held, scripted):
    project = make_project(tmp_path, DOCS, shop=False)
    guide, outline = setup(project, depth="normal")
    with client(project.root.parent) as c:
        shown = c.get(API + "/cache").json()
        assert shown["files"] == 0 and shown["bytes"] == 0 and shown["per_1000_parts_bytes"] == 0
        held.model = False
        assert post(c, API + "/build", {"sources": ["shop"], "guide_version": guide["version"],
                                        "outline_version": outline["version"]}).status_code == 202
        until(lambda: held.calls == 1)
        refused = post(c, API + "/cache/clean")
        assert refused.status_code == 409 and refused.json()["code"] == "busy"
        held.model = True
        until(lambda: (d := c.get(API).json())["build"]["running"] is False and d)
        stats = c.get(API + "/cache").json()
        assert stats["notes"] == 2 and stats["files"] == stats["notes"] + stats["pages"] + stats["checks"]
        assert post(c, API + "/cache/clean", {"dry": True}).json() == {"removed": 0, "bytes": 0}
        assert post(c, API + "/cache/clean").json() == {"removed": 0, "bytes": 0}


def test_the_build_request_takes_batches_only_with_a_guide_and_names_to_tick(big, scripted):
    guide, outline = make_guide(big)
    ids = [b["id"] for b in estimated(big, guide, outline)["batches"]]
    with client(big.root.parent) as c:
        base = {"sources": ["shop"]}
        said = post(c, API + "/build", {**base, "batches": ids})
        assert said.status_code == 400 and "batches" in said.json()["error"]
        for wrong in ([], "b01", [1], ["x" * 20]):
            said = post(c, API + "/build", {**base, "guide_version": guide["version"], "outline_version": None, "batches": wrong})
            assert said.status_code == 400 and "batches" in said.json()["error"]
        ok = post(c, API + "/build", {**base, "guide_version": guide["version"], "batches": ids[:1]})
        assert ok.status_code == 202
        done = until(lambda: (d := c.get(API).json())["build"]["running"] is False and d)
        assert [b["state"] for b in done["build"]["result"]["batches"]].count("done") == 1
