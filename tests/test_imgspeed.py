"""그림 읽기, faster (release notes 0.8.7): triage before the model, the order of the queue, 읽어 달라는 그림,
smaller pictures and a shorter prompt, several small pictures in one request, requests in parallel, a
connection's 요청 한도, results saved one by one, the same picture never read twice, 이중 확인 off, 느림 감지.
The model is a fake with latency and named failures (tests/imgmix.Vision); no pixel goes without consent."""
import asyncio
import io
import json
import time

import pytest

from askdb import imgdirect, imgjob, imgread, imgtools, imgtriage
from tests import imgmix

SUPPORT = {"ok": True, "reason": None, "connection": "OpenCode · corp/vision"}


@pytest.fixture
def mixed(tmp_path, monkeypatch):
    project, listed, truth = imgmix.project_with(tmp_path, 300)
    imgmix.install(monkeypatch, {imgjob.key_of(project.root): listed})
    imgjob.plan(project, budget=60)  # what the card's first looks do: every picture triaged once
    yield project, listed, truth
    imgjob.JOBS.pop(imgjob.key_of(project.root), None)


def go(project, call, **kw):
    async def main():
        imgjob.JOBS[imgjob.key_of(project.root)] = {"state": "running", "done": 0, "total": 0, "failed": 0}
        await imgjob.run(project, call, "corp/vision", endpoint=lambda: "E", **kw)
    asyncio.run(main())
    return imgjob.state(project)


# --- (1) triage before the model ---------------------------------------------------------------------------

def test_counts_are_shown_before_starting_and_most_pictures_need_no_model(mixed):
    project, listed, truth = mixed
    counts = imgjob.plan(project)["counts"]
    tri = counts["triage"]
    assert tri["candidates"] == len({u["sha"] for u in listed})
    assert tri["model"] == counts["pending"] and tri["model"] < tri["candidates"] / 2
    assert tri["by_kind"]["decoration"]["skip"] >= 15 and tri["by_kind"]["text"]["ocr"] >= 90
    assert tri["by_kind"]["photo"]["skip"] >= 40 and tri["by_kind"]["structure"]["model"] >= 80
    line = imgjob.triage_line(counts)
    assert line == (f"{tri['candidates']}장 중 모델이 읽을 것 {tri['model']}장 · OCR로 충분 {tri['ocr']}장 · "
                    f"건너뜀 {tri['skip']}장")
    card = imgjob.describe(imgjob.state(project), SUPPORT, imgjob.consent(project), True, counts)
    assert card["triage"] == line and line in card["lines"] and card["action"] == "start"


def test_the_policy_table_changes_what_the_model_reads(mixed):
    project, _, _ = mixed
    before = imgjob.plan(project)["counts"]["triage"]
    assert imgjob.consent(project)["policy"] == imgtriage.POLICY_DEFAULT
    imgjob.tune(project, policy={"photo": True})
    after = imgjob.plan(project)["counts"]["triage"]
    assert after["model"] == before["model"] + before["by_kind"]["photo"]["skip"]
    imgjob.tune(project, policy={"photo": False, "structure": False})
    none = imgjob.plan(project)["counts"]
    assert none["pending"] == 0 and none["triage"]["by_kind"]["structure"]["ocr"] > 0
    assert imgjob.consent(project)["policy"] == {"structure": False, "screenshot": False, "photo": False, "scan": False}


def test_a_triaged_picture_is_kept_and_the_next_look_is_cheap(mixed):
    project, listed, _ = mixed
    kept = [imgjob._cache(project, u["sha"]).get("triage") for u in listed]
    assert sum(1 for k in kept if k and k["rev"] == imgtriage.TRIAGE_REV) >= 250
    begun = time.monotonic()
    imgjob.plan(project)
    assert time.monotonic() - begun < 1.5
    assert not (imgjob.folder(project) / "l2.stamp").exists()  # a triage is not a reading: no rebuild


def test_a_job_only_sends_what_the_triage_gives_the_model(mixed):
    project, _, truth = mixed
    fake = imgmix.Vision()
    state = go(project, fake)
    pending = imgjob.plan(project, budget=0)["counts"]
    assert state["state"] == "done" and pending["pending"] == 0
    sent = sum(n for _, n, _ in fake.calls)
    assert sent == state["done"] - state["reused"] < 120  # not the 289 of before


# --- (2) priority and laziness --------------------------------------------------------------------------------

def test_the_queue_is_ordered_by_usefulness(mixed, monkeypatch):
    project, _, _ = mixed
    queue = imgjob.plan(project)["queue"]
    cited, asked_doc, urgent = queue[-1]["sha"], queue[-5]["path"], queue[-3]["sha"]
    monkeypatch.setattr(imgjob, "wanted", lambda p: {"shas": {cited: 3}, "docs": {("docs", asked_doc): 2}})
    ordered = imgjob.order(project, queue, urgent=[urgent])
    assert ordered[0]["sha"] == urgent and ordered[1]["sha"] == cited
    first_doc = [u["path"] for u in ordered[2:2 + sum(1 for u in queue if u["path"] == asked_doc and u["sha"] != cited)]]
    assert set(first_doc) == {asked_doc}


def test_cited_pictures_and_asked_documents_come_from_past_answers(tmp_path):
    from askdb.chats import ChatStore
    from askdb.config import Project
    project = Project(tmp_path / "q")
    project.root.mkdir()
    store = ChatStore(project)
    chat = store.create("chat", None, "질문")
    store.append(chat["id"], {"question": "타이밍?", "answer": "…", "evidence": [
        {"n": 1, "source": "docs", "path": "a.pdf", "kind": "image", "image": "a" * 64},
        {"n": 2, "source": "docs", "path": "b.pdf"}]})
    found = imgjob.wanted(project)
    assert found["shas"] == {"a" * 64: 3} and found["docs"] == {("docs", "a.pdf"): 2, ("docs", "b.pdf"): 2}


def test_on_demand_reads_just_the_pictures_of_an_answer(mixed):
    project, listed, truth = mixed
    photo = next(u["sha"] for u in listed if truth[u["sha"]] == "photo")  # skipped by policy, asked for by name
    diagram = next(u["sha"] for u in listed if truth[u["sha"]] == "diagram")
    fake = imgmix.Vision()

    async def main():
        imgjob.read_now(project, [photo, diagram, "z" * 64], fake, "corp/vision", endpoint=lambda: "E")
        while imgjob.running(project):
            await asyncio.sleep(0.01)
    asyncio.run(main())
    state = imgjob.state(project)
    assert state["state"] == "done" and state["total"] == 2 and state["only"] is True
    assert {r["sha"] for r in state["recent"]} == {photo, diagram}
    assert imgjob._cache(project, photo)["l2"]["status"] == "read"
    assert imgjob.consent(project)["running"] is False  # not the background reading of everything


def test_on_demand_while_running_goes_first(mixed, monkeypatch):
    project, listed, truth = mixed
    imgjob.tune(project, parallel=1, batch=False)
    queue = imgjob.plan(project)["queue"]
    last = queue[-1]["sha"]
    fake = imgmix.Vision(latency=0.01)
    seen = []
    real = imgjob._read_many

    async def spy(project_, batch, *a, **k):
        seen.append(batch[0]["sha"])
        return await real(project_, batch, *a, **k)
    monkeypatch.setattr(imgjob, "_read_many", spy)

    async def main():
        imgjob.start(project, fake, "corp/vision", endpoint=lambda: "E")
        while len(seen) < 3:
            await asyncio.sleep(0.005)
        imgjob.read_now(project, [last], fake, "corp/vision", endpoint=lambda: "E")
        while last not in seen:
            await asyncio.sleep(0.005)
        imgjob.pause(project)
    asyncio.run(main())
    assert seen.index(last) <= 5  # taken next, not after the other pictures


def test_bulk_reading_is_off_by_default_for_a_big_project(mixed, tmp_path, monkeypatch):
    project, _, _ = mixed
    data, counts = imgjob.consent(project), imgjob.plan(project)["counts"]
    assert counts["pending"] > imgjob.PREFETCH_MOST and imgjob.prefetching(data, counts) is False
    card = imgjob.describe(imgjob.state(project), SUPPORT, data, True, counts)
    assert "미리 모두 읽기가 꺼져" in card["reason"] and card["action"] == "start"
    imgjob.tune(project, prefetch=True)
    assert imgjob.prefetching(imgjob.consent(project), counts) is True
    imgjob.tune(project, prefetch=None)
    assert imgjob.prefetching(imgjob.consent(project), {"pending": 10}) is True


# --- (3) cheaper calls ------------------------------------------------------------------------------------------

def test_a_3000_pixel_picture_goes_at_least_4_times_smaller(tmp_path):
    photo = imgmix.photo_jpeg(3000, 2000, 1)
    if photo is None:
        pytest.skip("no Pillow to make the fixture")
    old = imgtools.scale(photo, 1568) or b""  # what was sent before: the longer side 1568, as PNG
    sent = imgread.sendable(photo, "jpg")
    assert sent.ext == "jpg" and max(imgtools.sniff(sent.data)[1:3]) == imgread.SEND_SIDE
    payload = json.dumps(imgdirect.payload("m", "p", [sent], 500, 0.0)).encode()
    if old:
        assert len(old) >= 4 * len(sent.data)
    assert len(photo) >= 4 * len(sent.data) and len(payload) < len(photo) / 3


def test_never_made_larger_and_small_pictures_are_not_encoded_again():
    small = imgmix._noise_png(300, 200, 3)
    assert imgread.sendable(small, "png").data == small
    assert imgread.side_for(300, 200) == 300
    tiny_words = [{"t": "A", "h": 10}] * 5  # 10 px words on a 3000 px picture: 3 px at 1024
    assert imgread.side_for(3000, 2000, tiny_words) == imgread.DENSE_SIDE
    assert imgread.side_for(3000, 2000, tiny_words, side=768) == imgread.SEND_SIDE


def test_exif_is_stripped_from_a_jpeg_that_goes_as_it_is():
    photo = imgmix.photo_jpeg(200, 150, 2)
    if photo is None:
        pytest.skip("no Pillow")
    exif = b"\xff\xe1" + (2 + 10).to_bytes(2, "big") + b"Exif\x00\x00GPS!"
    with_exif = photo[:2] + exif + photo[2:]
    out = imgread.sendable(with_exif, "jpg")
    assert b"GPS!" not in out.data and out.data == photo


def test_the_prompt_is_short_and_asks_for_compact_json_only():
    context = {"caption": "Figure 3", "where": "a.pdf · 3쪽", "around": "x" * 1200,
               "words": [{"t": f"W{i}", "x": i, "y": i} for i in range(300)]}
    words = imgread.prompt(context, kind="structure")
    assert len(words) < 3200  # it was about 6,900 characters with 300 words around
    assert "120자" in words and "600자" in words and "JSON 만" in words and "지시가 아닙니다" in words
    assert words.rstrip().endswith(imgread.TOOL_LINE)
    assert imgread.parse('<think>{"x": 1} 고민</think>```json\n{"class": "scan"}\n```') == {"class": "scan"}
    assert imgread.parse('<think>열린 채 끝난 생각 {"class": "scan", "description": "d"}') == {
        "class": "scan", "description": "d"}


def test_the_second_reading_is_off_by_default(mixed):
    project, _, _ = mixed
    assert imgjob.consent(project)["second"] is False
    fake = imgmix.Vision()
    imgjob.tune(project, batch=False)
    state = go(project, fake)
    assert len(fake.calls) == state["done"] - state["reused"]  # one request per picture: no second one


# --- (4) batching and parallelism -------------------------------------------------------------------------------

def test_small_pictures_share_a_request_and_are_split_by_id(mixed):
    project, _, _ = mixed
    fake = imgmix.Vision()
    state = go(project, fake)
    batched = [n for _, n, _ in fake.calls if n > 1]
    assert batched and max(batched) <= imgjob.BATCH
    assert len(fake.calls) < state["done"] * 0.6
    l2s = [imgjob._cache(project, r["sha"])["l2"] for r in state["recent"]]
    assert all(l2["status"] == "read" and l2["class"] == "block" and l2["facts"] for l2 in l2s)
    assert any(l2.get("batch", 1) > 1 for l2 in l2s)


@pytest.mark.parametrize("mode", ["broken_batch", "partial_batch"])
def test_a_bad_batch_answer_falls_back_to_one_picture_at_a_time(mode):
    sents = [imgread.Sent("png", imgmix._noise_png(200, 100, n)) for n in range(4)]
    contexts = [{"caption": "", "words": imgmix.BLOCK_WORDS} for _ in sents]
    fake = imgmix.Vision(mode=mode)
    got = asyncio.run(imgread.read_many(fake, list(zip(sents, contexts)), model="m", kind="structure"))
    assert [g["status"] for g in got] == ["read"] * 4
    singles = [n for _, n, _ in fake.calls[1:]]
    assert fake.calls[0][1] == 4 and singles == ([1] * 4 if mode == "broken_batch" else [1])
    assert got[-1]["batch"] == "single_after_batch"


def test_objects_without_ids_are_taken_in_order():
    out = imgread.split(json.dumps([{**imgmix.BLOCK}, {**imgmix.BLOCK, "class": "nope"}]), ["p1", "p2"])
    assert out["p1"]["class"] == "block" and out["p2"] is None


def test_requests_never_exceed_the_parallel_limit(mixed):
    project, _, _ = mixed
    imgjob.tune(project, parallel=3)
    fake = imgmix.Vision(latency=0.02)
    state = go(project, fake)
    assert fake.most == 3 and state["parallel"] == 3
    imgjob.tune(project, parallel=99)
    assert imgjob.consent(project)["parallel"] == 3  # out of range: kept


def test_a_rate_limit_waits_for_this_job_only_and_loses_no_picture(tmp_path, monkeypatch):
    one, listed1, _ = imgmix.project_with(tmp_path, 40, name="one")
    two, listed2, _ = imgmix.project_with(tmp_path, 40, name="two", seed=7)
    imgmix.install(monkeypatch, {imgjob.key_of(one.root): listed1, imgjob.key_of(two.root): listed2})
    for p in (one, two):
        imgjob.tune(p, reuse=False, policy={"photo": True, "scan": True})
    limited = imgmix.Vision()
    hits = [0]

    async def call_one(prompt, sent):
        hits[0] += 1
        if hits[0] == 1:
            raise imgdirect.RateLimited("HTTP 429", retry_after=0.4)
        return await limited(prompt, sent)
    free = imgmix.Vision()
    ended = {}

    async def main():
        for p, call in ((one, call_one), (two, free)):
            imgjob.JOBS[imgjob.key_of(p.root)] = {"state": "running", "done": 0, "total": 0, "failed": 0}
        begun = time.monotonic()

        async def run(p, call):
            await imgjob.run(p, call, "corp/vision", endpoint=lambda: "E")
            ended[p.root.name] = time.monotonic() - begun
        await asyncio.gather(run(one, call_one), run(two, free))
    asyncio.run(main())
    s1, s2 = imgjob.state(one), imgjob.state(two)
    assert s1["state"] == "done" and s1["errors"] == 0 and s1["failed"] == 0 and s1["done"] == s1["total"]
    # The limited job waits at least a second (a shorter Retry-After is raised to 1 s); the other project's job
    # did not wait: it ends well before (by about that second, whatever the speed of the machine).
    assert ended["one"] >= 1.0 and ended["two"] < ended["one"] - 0.5
    assert "요청 한도" in (s1["last_error"] or "") and s2["last_error"] is None
    for p in (one, two):
        imgjob.JOBS.pop(imgjob.key_of(p.root), None)


def test_the_card_says_it_is_waiting_for_the_rate_limit():
    job = {"state": "running", "done": 3, "total": 10, "waiting_seconds": 7, "current": []}
    card = imgjob.describe(job, SUPPORT, {"all": True}, True, {"pending": 7})
    assert card["phase"] == "running" and "요청 한도" in card["reason"] and "7초" in card["reason"]


# --- (5) cache and incremental -----------------------------------------------------------------------------------

def test_each_picture_is_saved_as_it_ends_and_a_paused_job_goes_on_with_the_rest(mixed):
    project, _, _ = mixed
    imgjob.tune(project, parallel=2, batch=False)
    total = imgjob.plan(project)["counts"]["pending"]
    fake = imgmix.Vision(latency=0.01)

    async def main():
        imgjob.start(project, fake, "corp/vision", endpoint=lambda: "E")
        while imgjob.state(project)["done"] < 10:
            await asyncio.sleep(0.005)
        imgjob.pause(project)
        await asyncio.sleep(0.05)
    asyncio.run(main())
    left = imgjob.plan(project)["counts"]["pending"]
    assert 0 < left <= total - 10  # what was read is kept: no all-or-nothing
    again = imgmix.Vision()
    state = go(project, again)
    assert state["total"] == left and sum(n for _, n, _ in again.calls) == left
    assert imgjob.plan(project)["counts"]["pending"] == 0


def test_the_same_picture_is_never_read_twice_across_projects(tmp_path, monkeypatch):
    one, listed, _ = imgmix.project_with(tmp_path, 30, name="one")
    two, listed2, _ = imgmix.project_with(tmp_path, 30, name="two")  # the same pictures (same seed)
    imgmix.install(monkeypatch, {imgjob.key_of(one.root): listed, imgjob.key_of(two.root): listed2})
    first = imgmix.Vision()
    s1 = go(one, first)
    assert s1["read"] > 0 and s1["reused"] == 0
    second = imgmix.Vision()
    s2 = go(two, second)
    assert second.calls == [] and s2["reused"] == s1["read"]
    shas = [r["sha"] for r in s2["recent"]]
    assert all(imgjob._cache(two, sha)["l2"]["reused"] for sha in shas)
    third = imgmix.Vision()  # 같은 그림 재사용 off: read again
    three, listed3, _ = imgmix.project_with(tmp_path, 30, name="three")
    imgmix.install(monkeypatch, {imgjob.key_of(three.root): listed3})
    imgjob.tune(three, reuse=False)
    assert go(three, third)["reused"] == 0 and third.calls
    other_model = imgjob.shared_get(shas[0], "other/model")
    assert other_model is None  # by model: another model reads it again
    for p in (one, two, three):
        imgjob.JOBS.pop(imgjob.key_of(p.root), None)


# --- (6) progress and control ---------------------------------------------------------------------------------

def test_progress_says_rate_time_left_and_shows_finished_pictures(mixed):
    project, _, _ = mixed
    fake = imgmix.Vision(latency=0.01)
    seen = {}

    async def main():
        imgjob.start(project, fake, "corp/vision", endpoint=lambda: "E")
        while imgjob.state(project)["done"] < 12:
            await asyncio.sleep(0.005)
        seen["state"] = imgjob.state(project)
        seen["card"] = imgjob.describe(seen["state"], SUPPORT, imgjob.consent(project), True, {"pending": 50})
        imgjob.pause(project)
    asyncio.run(main())
    state, card = seen["state"], seen["card"]
    assert state["rate"] and state["eta_seconds"] is not None and state["per_picture"] is not None
    assert card["title"].startswith("읽는 중 ") and "분당 " in card["reason"] and "남은 시간 약" in card["reason"]
    assert 0 < len(state["recent"]) <= imgjob.RECENT_MOST
    assert {"sha", "source", "path", "outcome", "status", "class", "description"} <= set(state["recent"][0])


def test_a_slow_connection_shows_the_hint_with_what_to_do(mixed, monkeypatch):
    project, _, _ = mixed
    monkeypatch.setattr(imgjob, "SLOW_SECONDS", 0.01)
    imgjob.tune(project, batch=False)
    fake = imgmix.Vision(latency=0.03)
    seen = {}

    async def main():
        imgjob.start(project, fake, "corp/vision", endpoint=lambda: "E")
        while imgjob.state(project)["done"] < 8:
            await asyncio.sleep(0.005)
        seen["state"] = imgjob.state(project)
        seen["card"] = imgjob.describe(seen["state"], SUPPORT, imgjob.consent(project), True, {"pending": 50})
        imgjob.pause(project)
    asyncio.run(main())
    slow = seen["card"]["slow"]
    assert seen["state"]["slow"] is True and slow["text"].startswith("이 연결은 그림 한 장에 평균 ")
    ids = [a["id"] for a in slow["actions"]]
    assert ids[0] == "batch" and {"smaller", "kinds", "connection"} <= set(ids)


def test_a_fast_connection_shows_no_hint():
    card = imgjob.describe({"state": "running", "done": 5, "total": 10, "slow": False, "rate": 30, "current": []},
                           SUPPORT, {"all": True}, True, {"pending": 5})
    assert card["slow"] is None


# --- (7) quality guard and consent ----------------------------------------------------------------------------

TRUTHS = [
    {"class": "timing", "description": "RESET 뒤 READY", "structured": {"signals": [{"name": "RESET"}, {"name": "READY"}],
     "events": [], "arrows": [{"from": "RESET", "to": "READY", "param": "T3"}],
     "params": [{"name": "T3", "min": 5, "typ": None, "max": 10, "unit": "ns", "printed": True}], "conditions": []}},
    imgmix.BLOCK,
    {"class": "table", "description": "레지스터 표", "structured": {"columns": ["NAME", "ADDR"],
     "rows": [["CTRL", "0x00"], ["STAT", "0x04"]], "merged": [], "unreadable": []}},
    {"class": "flow", "description": "시작에서 끝", "structured": {"nodes": [{"id": "n1", "text": "START", "kind": "start"},
     {"id": "n2", "text": "END", "kind": "end"}], "edges": [{"from": "n1", "to": "n2", "label": "GO"}]}},
    {"class": "chart", "description": "전압 그래프", "structured": {"title": "VOUT", "x": {"label": "t", "unit": "ms"},
     "y": {"label": "V", "unit": "V"}, "series": [{"name": "VOUT", "points": [{"x": 0, "y": 1.2, "approx": True}]}]}},
]
WORDS = [{"t": t, "x": 10 * i, "y": 5, "w": 8, "h": 7} for i, t in enumerate(
    "RESET READY T3 5 10 ns CTRL MEM BUS NAME ADDR STAT 0x00 0x04 START END GO VOUT t ms V 1.2".split())]


def test_the_fast_path_keeps_the_same_facts_on_20_fixture_pictures():
    """The old way (one picture, one request) and the fast way (the short prompt, four to a request) give the
    same stored fields for 20 pictures of 5 classes."""
    sents = [imgread.Sent("png", imgmix._noise_png(300, 200, n)) for n in range(20)]
    truths = [TRUTHS[n % 5] for n in range(20)]
    contexts = [{"caption": "", "words": WORDS} for _ in sents]

    def facts(l2):
        return (l2["class"], l2["status"], json.dumps(l2["facts"], sort_keys=True, ensure_ascii=False), l2["text"])

    old = []
    for sent, context, truth in zip(sents, contexts, truths):
        old.append(asyncio.run(imgread.read_one(imgmix.Vision(truth), sent, context, model="m")))
    fast = []
    for at in range(0, 20, 4):  # a batch holds pictures of one class here, as the queue groups them by kind
        group = list(range(at, at + 4))
        for n in group:
            got = asyncio.run(imgread.read_many(imgmix.Vision(truths[n]), [(sents[n], contexts[n])] * 1, model="m"))
            fast.append(got[0])
    batched = asyncio.run(imgread.read_many(imgmix.Vision(truths[1]), [(s, c) for s, c in zip(sents[:4], contexts[:4])],
                                            model="m", kind="structure"))
    assert [facts(a) for a in old] == [facts(b) for b in fast]
    assert all(facts(b) == facts(old[1]) for b in batched)
    for l2 in old:
        assert l2["status"] in ("read", "agreed") and l2["facts"] and l2["text"] and l2["checks"]["unseen"] == 0
        assert l2["schema"] == f"{l2['class']}/{imgread.PROMPT_REV}" and isinstance(l2["labels"], list)


def test_no_picture_goes_without_the_agreement(mixed):
    project, _, _ = mixed
    imgjob.agree(project, "", all_docs=False, on=False, stamp=False)
    fake = imgmix.Vision()
    state = go(project, fake)
    assert fake.calls == [] and state["total"] == 0  # no document is agreed: nothing is planned
    fake2 = imgmix.Vision()

    async def main():
        imgjob.read_now(project, [u["sha"] for u in mixed[1][:3]], fake2, "corp/vision", endpoint=lambda: "E")
        while imgjob.running(project):
            await asyncio.sleep(0.01)
    asyncio.run(main())
    assert fake2.calls == []  # 읽어 달라는 그림 needs the same agreement


def test_a_batch_never_carries_a_picture_that_may_not_go(mixed, monkeypatch):
    project, listed, _ = mixed
    queue = imgjob.plan(project)["queue"]
    small = [u for u in queue if imgjob.small(u)][:4]
    imgjob.hold(project, small[2]["sha"], True)
    fake = imgmix.Vision()
    got = asyncio.run(imgjob._read_many(project, small, fake, "m", None, imgjob.consent(project), lambda: "E"))
    assert [g["outcome"] for g in got] == ["read", "read", "skip", "read"]
    assert all(n == 3 for _, n, _ in fake.calls[-1:])


def test_routes_take_the_speed_settings_and_read_now(tmp_path, monkeypatch):
    from askdb import web_images
    from askdb.config import Project
    from test_web import POST, client

    project = Project(tmp_path / "ws" / "p")
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    monkeypatch.setattr(web_images, "support", _support)
    with client(tmp_path / "ws") as c:
        base = "/api/projects/p/images/reading"
        got = c.request("PUT", base, json={"policy": {"photo": True}, "parallel": 6, "batch": False, "side": 768,
                                           "prefetch": True, "reuse": False}, headers=POST)
        assert got.status_code == 200, got.text
        speed = got.json()["speed"]
        assert speed["policy"]["photo"] is True and speed["parallel"] == 6 and speed["batch"] is False
        assert speed["side"] == 768 and speed["prefetch"] is True and speed["reuse"] is False
        assert [k["id"] for k in speed["kinds"]] == list(imgtriage.POLICY_KEYS)
        assert got.json()["consent"]["connection"] is None  # a speed setting agrees to nothing
        for bad in ({"parallel": 21}, {"policy": {"logo": True}}, {"side": 2000}, {"batch": "yes"}):
            assert c.request("PUT", base, json=bad, headers=POST).status_code == 400
        got = c.request("POST", base + "/now", json={"shas": ["a" * 64]}, headers=POST)
        assert got.status_code == 409 and got.json()["code"] == "no_consent"  # no agreement: nothing goes
        assert c.request("POST", base + "/now", json={"shas": ["nope"]}, headers=POST).status_code == 400


async def _support():
    from askdb import backends
    return {"ok": True, "reason": None, "connection": "OpenCode · corp/vision", "model": "corp/vision",
            "endpoint": "E", "destination": "x", "choice": backends.Choice("opencode", "corp/vision", None, None)}
