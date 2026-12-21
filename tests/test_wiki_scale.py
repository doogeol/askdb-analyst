"""Large input, the local steps (design wiki guide §5.5, slice 2): gather holds little per part, makes the very parts
and citations it made before, plan reads a long list of notes once and then from one file, the batches of a big input
are made in a short time. A modest synthetic size (the big measurement is a script outside the repository, see
docs/wiki-build-limits.md). No model."""
import json
import random
import time
import tracemalloc

import duckdb
import pytest

from askdb import wiki, wiki_batches, wiki_build, wiki_guide
from askdb.config import Project

LINE = "용어 항목{n}-{i}: 환불 기간은 주문 후 7일 안에 환불한다 {d} {k} {i} 가나다라마바사아자차카타파하"


# --- the parts a document is made of: the same as before the change --------------------------------------------

def old_parts(chunks, size):
    """`make_parts` as it was (lines kept as (number, text) tuples)."""
    pieces = []
    for start, content in chunks:
        piece, length = [], 0
        for offset, line in enumerate(content.split("\n")):
            line = wiki_build.CONTROL.sub("", line)[:size]
            if piece and length + len(line) + 1 > size:
                pieces.append((piece, length))
                piece, length = [], 0
            piece.append((start + offset, line))
            length += len(line) + 1
        pieces.append((piece, length))
    parts, lines, length = [], [], 0
    for piece, more in pieces + [([], size + 1)]:
        if lines and length + more > size + 1:
            text = "\n".join(line for _, line in lines)
            if text.strip():
                parts.append({"start": lines[0][0], "end": lines[-1][0], "lines": lines, "text": text,
                              "key": wiki.sha(wiki_build.PROMPT_VERSION + text)})
            lines, length = [], 0
        lines = lines + piece
        length += more
    return parts


def old_cite(quote, part):
    wanted = "".join(quote.split())
    flat, at = [], []
    for number, line in part["lines"]:
        squeezed = "".join(line.split())
        flat.append(squeezed)
        at += [number] * len(squeezed)
    found = "".join(flat).find(wanted) if len(wanted) >= 4 else -1
    if found < 0:
        return part["start"], part["end"], ""
    return at[found], at[found + len(wanted) - 1], " ".join(quote.split())


def random_chunks(rng):
    words = ["환불", "교환 절차", "a", "bb", "배송", " ", "\t", "\x07", "\x0b", "가" * 30, "x" * 300, "　"]
    out, start = [], rng.randint(1, 5)
    for _ in range(rng.randint(1, 7)):
        lines = ["".join(rng.choice(words) for _ in range(rng.randint(0, 12))) for _ in range(rng.randint(1, 9))]
        out.append((start, "\n".join(lines)))
        start += len(lines) + rng.choice((0, 0, 0, 3, -1))  # now and then a gap, or an overlap
    return out


@pytest.mark.parametrize("size", [40, 120, 1000, 4000])
def test_the_parts_and_the_citations_are_what_they_were(size):
    rng = random.Random(size)
    for _ in range(300):
        chunks = random_chunks(rng)
        before, now = old_parts(chunks, size), wiki_build.make_parts(chunks, size)
        assert [{k: v for k, v in p.items() if k != "lines"} for p in before] == [
            {k: v for k, v in p.items() if k != "numbers"} for p in now]
        assert all("lines" not in p for p in now)
        for old, new in zip(before, now):
            assert list(wiki_build.numbers_of(new)) == [number for number, _ in old["lines"]]
            for quote in ("환불", "환불 기간", "교환  절차 a", "가" * 10, "x" * 40, "없는 말입니다 하나", " a b b b "):
                assert wiki_build.cite(quote, new) == old_cite(quote, old), (chunks, quote)
        again = wiki_build.make_parts(chunks, size, 2)  # the first two parts and the one that tells there are more
        assert again == now[:3]
    assert wiki_build.cite("가나다라마바", {"start": 1, "end": 2, "text": "가나다\n라마바", "lines": [(1, "가나다"), (2, "라마바")]}) == (1, 2, "가나다라마바")


# --- a synthetic warehouse ----------------------------------------------------------------------------------

def synthetic(base, docs=600, per=5, lines=12, shuffled=False, part_chars=1000):
    project = Project(base / "ws" / "shop")
    project.init()
    config = project.load()
    config["wiki"] = {"part_chars": part_chars}
    project.save(config)
    con = duckdb.connect(str(project.warehouse))
    con.execute("CREATE SCHEMA docs; CREATE SCHEMA agents")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, lines BIGINT, "
                "sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, start_line BIGINT, "
                "end_line BIGINT, content VARCHAR)")
    con.execute("CREATE TABLE agents.tables (table_name VARCHAR, description VARCHAR, grain VARCHAR, refresh VARCHAR, "
                "row_count BIGINT, source VARCHAR, origin VARCHAR, status VARCHAR)")
    rows = []
    for d in range(docs):
        path = f"f{d % 7}/d{d:05}.md"
        for k in range(per):
            content = "\n".join(LINE.format(n=(d * per + k) % 300, i=i, d=d, k=k) for i in range(lines))
            rows.append((d * per + k, "shop", path, k * lines + 1, k * lines + lines, content))
    if shuffled:
        random.Random(1).shuffle(rows)
    con.executemany("INSERT INTO docs.chunks VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.executemany("INSERT INTO docs.files VALUES ('shop', ?, '.md', ?, ?, ?, false)",
                    [(f"f{d % 7}/d{d:05}.md", per * lines * 70, per * lines, wiki.sha(f"doc{d}")) for d in range(docs)])
    con.close()
    return project


def parts_of(data):
    return {where: [(p["start"], p["end"], p["key"], p["text"]) for p in doc["parts"]] for where, doc in data["documents"].items()}


def test_gather_holds_the_text_and_not_the_lines(tmp_path):
    project = synthetic(tmp_path, docs=400, per=5)
    tracemalloc.start()
    data = wiki_build.gather(project, every=True)
    held, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    parts = [p for doc in data["documents"].values() for p in doc["every"]]
    assert len(parts) == 2000 and all("lines" not in p and "part" not in p for p in parts)
    assert {"start", "end", "text", "key", "source", "path", "sha"} == set(parts[0])
    assert held / len(parts) < 3500 and peak / len(parts) < 4500  # about 2.3 KB a part (the old way: about 8 KB)
    assert all(doc["parts"] == doc["every"][:wiki_build.MAX_PARTS] for doc in data["documents"].values())
    assert all(doc["parts"][0] is doc["every"][0] for doc in data["documents"].values())  # one list of parts, no copy
    lean = wiki_build.gather(project)
    assert "every" not in next(iter(lean["documents"].values())) and parts_of(lean) == parts_of(data)


def test_a_warehouse_in_any_order_gives_the_same_parts(tmp_path):
    ordered = wiki_build.gather(synthetic(tmp_path / "a", docs=60, per=4), every=True)
    mixed = wiki_build.gather(synthetic(tmp_path / "b", docs=60, per=4, shuffled=True), every=True)
    assert parts_of(ordered) == parts_of(mixed) and list(ordered["documents"]) == list(mixed["documents"])
    assert all(len(doc["parts"]) == 4 for doc in ordered["documents"].values())


def test_gather_cuts_a_long_document_at_the_part_limit_and_tells_where(tmp_path):
    project = synthetic(tmp_path, docs=3, per=30)
    lean, full = wiki_build.gather(project), wiki_build.gather(project, every=True)
    for where, doc in lean["documents"].items():
        assert len(doc["parts"]) == wiki_build.MAX_PARTS and doc["cut"] == full["documents"][where]["every"][wiki_build.MAX_PARTS - 1]["end"]
        assert len(full["documents"][where]["every"]) == 30 and full["documents"][where]["cut"] == doc["cut"]


# --- plan, notes, the index of notes ------------------------------------------------------------------------

def write_notes(project, data, every=1):
    folder = project.artifacts / "wiki" / "notes"
    folder.mkdir(parents=True, exist_ok=True)
    count = 0
    for doc in data["documents"].values():
        for part in doc["parts"]:
            count += 1
            if count % every == 0:
                line = part["text"].split("\n")[0]
                name = line.split(" ", 1)[1].split("-", 1)[0]
                note = {"summary": "요약", "items": [{"kind": "term", "name": name, "text": "설명", "quote": line.split(": ", 1)[1]}]}
                (folder / f"{part['key']}.json").write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")


def test_plan_is_the_same_with_the_index_of_notes_and_without(tmp_path, monkeypatch):
    project = synthetic(tmp_path, docs=300, per=5)
    data = wiki_build.gather(project)
    write_notes(project, data, every=2)
    monkeypatch.setattr(wiki_build, "INDEX_FROM", 10**9)  # files only
    plain = wiki_build.plan(project, data)
    assert not wiki_build.index_path(project).exists() and plain["cached"] == 750 and plain["calls"] > 750
    monkeypatch.setattr(wiki_build, "INDEX_FROM", 100)
    first = wiki_build.plan(project, data)  # reads the files and keeps their answers
    assert first == plain and wiki_build.index_path(project).is_file()
    stored = json.loads(wiki_build.index_path(project).read_text(encoding="utf-8"))["notes"]
    assert len(stored) == 750 and all(set(map(len, items)) == {3} for items in stored.values())
    monkeypatch.setattr(wiki_build, "read_notes", lambda *args: (_ for _ in ()).throw(AssertionError("a file was read")))
    assert wiki_build.plan(project, data) == plain  # from the one file


def test_the_index_follows_the_notes_that_come_and_go(tmp_path, monkeypatch):
    project = synthetic(tmp_path, docs=100, per=5)
    monkeypatch.setattr(wiki_build, "INDEX_FROM", 50)
    data = wiki_build.gather(project)
    write_notes(project, data, every=2)
    wiki_build.plan(project, data)
    folder = project.artifacts / "wiki" / "notes"
    gone = sorted(folder.iterdir())[:10]
    for path in gone:
        path.unlink()
    write_notes(project, data, every=1)  # the rest are new
    for path in gone[:3]:
        path.unlink()
    after = wiki_build.plan(project, data)
    assert after["cached"] == 500 - 3
    stored = json.loads(wiki_build.index_path(project).read_text(encoding="utf-8"))["notes"]
    assert set(stored) == {p.stem for p in folder.iterdir()}  # no entry of a note that is gone
    assert wiki_build.cache_stats(project)["notes"] == 497 and wiki_build.cache_stats(project)["index_bytes"] > 0


def test_a_broken_notes_file_is_not_a_note_and_not_in_the_index(tmp_path, monkeypatch):
    project = synthetic(tmp_path, docs=40, per=5)
    monkeypatch.setattr(wiki_build, "INDEX_FROM", 20)
    data = wiki_build.gather(project)
    write_notes(project, data)
    broken = next(iter((project.artifacts / "wiki" / "notes").iterdir()))
    broken.write_text("{not json", encoding="utf-8")
    found = wiki_build.plan(project, data)
    assert found["cached"] == 199 and found["calls"] >= 1
    assert broken.stem not in json.loads(wiki_build.index_path(project).read_text(encoding="utf-8"))["notes"]


def test_plan_of_many_notes_is_quick_and_light(tmp_path, monkeypatch):
    project = synthetic(tmp_path, docs=1200, per=5)  # 6,000 parts
    data = wiki_build.gather(project)
    write_notes(project, data)
    wiki_build.plan(project, data)  # makes the index (6,000 notes are over INDEX_FROM)
    assert wiki_build.index_path(project).is_file()
    tracemalloc.start()
    began = time.monotonic()
    found = wiki_build.plan(project, data)
    seconds, (_, peak) = time.monotonic() - began, tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert found["cached"] == 6000 and found["documents"] == 1200 and seconds < 5 and peak < 200_000_000


# --- the batches of a big input -----------------------------------------------------------------------------

def guided(project, **char):
    guide = wiki_guide.default("rules")
    guide.update(subject="온라인 주문의 환불과 교환을 처리하는 기준")
    guide["character"].update(depth="light", read_scope="all", **char)
    return wiki_guide.save(project, guide, 0)[0]


def test_the_batches_of_a_few_thousand_documents_are_made_quickly_and_hold_every_document_once(tmp_path):
    project = synthetic(tmp_path, docs=3000, per=2)
    guide = guided(project)
    data = wiki_build.gather(project, every=True)
    began = time.monotonic()
    est = wiki_build.estimate(project, data, guide, None)
    seconds = time.monotonic() - began
    assert seconds < 20 and est["calls_high"] > wiki_build.AUTO_CALLS and est["batches"]
    batches = wiki_batches.layout(project, data, guide, None, est)
    every = [where for batch in batches for where in batch["docs"]]
    assert len(every) == len(set(every)) == 3000
    assert all(b["calls_high"] <= wiki_build.AUTO_CALLS for b in est["batches"] if not b["big"])
    assert [b["id"] for b in est["batches"]] == [f"b{n:02}" for n in range(1, len(est["batches"]) + 1)]
    assert sum(b["parts"] for b in est["batches"]) == est["parts_selected"] == 6000
    assert wiki_batches.plan_batches(project, data, guide, None, est) == est["batches"]
    assert est["batches"][0]["label"].startswith("shop/f")  # by folder; the folders of seven are cut into runs of documents
    assert len({b["label"] for b in est["batches"]}) == len(est["batches"])
    # the guide screen lists them: a few hundred small entries, not the documents
    assert len(json.dumps(est["batches"], ensure_ascii=False)) < 100_000
    assert wiki_batches.MATCH_BUDGET >= 1


def test_outline_batches_do_not_search_every_part_for_every_name_in_a_big_input(tmp_path, monkeypatch):
    project = synthetic(tmp_path, docs=300, per=2)
    guide = guided(project)
    items = [{"kind": "term", "title": f"항목{n}", "form": "definition", "hints": [f"shop/f{n % 7}/d{n:05}.md"]} for n in range(30)]
    outline = wiki_guide.save_outline(project, {"items": items}, 0, guide)[0]
    data = wiki_build.gather(project, every=True)
    est = wiki_build.estimate(project, data, guide, outline)
    monkeypatch.setattr(wiki_batches, "MATCH_BUDGET", 10)  # far too little: the names are not searched for
    batches = wiki_batches.layout(project, data, guide, outline, est)
    named = [b for b in batches if b["kind"] == "outline"]
    assert named and sum(len(b["docs"]) for b in named) == 30  # only the hinted documents
    assert sum(len(b["docs"]) for b in batches) == 300
