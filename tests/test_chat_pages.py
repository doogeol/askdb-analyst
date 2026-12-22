"""Recent history, paging and content matches use the same JSON Lines as full exports."""
import threading
from pathlib import Path

import pytest

from askdb import chats
from askdb.config import Project


@pytest.fixture
def store(tmp_path):
    project = Project(tmp_path / 'p')
    project.init()
    return chats.ChatStore(project)


def saved(store, count):
    cid = store.create("chat", None, "보고서")["id"]
    for i in range(count):
        store.append(cid, dict(id=f"e{i}", question=f"질문 {i}", text=f"회의 {i}", digest=f"답 {i}"))
    return cid


def test_title_and_body_have_separate_limits_and_pages(store):
    cid = saved(store, 53)
    for i in range(53):
        store.create("chat", None, f"회의-{i}")
    hits = store.search("회의")
    assert sum(hit["entry"] is None for hit in hits) == 50
    assert sum(hit["entry"] is not None for hit in hits) == 50
    second = store.search_page("회의", 50)
    assert second["more"] is False
    assert [hit["entry"] for hit in second["hits"] if hit["chat"] == cid] == ["e2", "e1", "e0"]


def test_content_index_reuses_only_unchanged_chats(store, monkeypatch):
    old = saved(store, 2)
    cid = saved(store, 1)
    assert not store.search("빈문답")
    opened = []
    real = Path.open

    def track(path, *args, **kwargs):
        if path.suffix == ".jsonl":
            opened.append(path.stem)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    assert len(store.search("회의")) == 3 and opened == []
    store.update_entry(cid, "e0", {"text": "정정"})
    opened.clear()
    assert store.search("정정")[0]["chat"] == cid and old not in opened
    assert [hit["chat"] for hit in store.search("회의")] == [old, old]
    store.append(cid, {"id": "e1", "text": "최신"})
    assert store.search("최신")[0]["chat"] == cid
    store.delete(cid, set())
    assert not store.search("정정")


def test_reverse_pages_ignore_damage_and_preserve_absolute_turn_numbers(store, monkeypatch):
    cid = saved(store, 102)
    store.update_entry(cid, "e25", {"text": "중간" * 90000 + "\u2028좋음"})
    with store._path(cid).open("ab") as f:
        f.write(b'\n{broken\n{"cut":')
    monkeypatch.setattr(store, "_read", lambda *a: pytest.fail("must not read the full chat"))
    newest = store.page(cid)
    assert len(newest["entries"]) == 50 and newest["start"] == 52
    older = store.page(cid, newest["older"])
    assert older["newer"] == 0 and older["start"] == 2
    first = store.page(cid, older["older"])
    assert first["older"] is None and first["start"] == 0
    assert [e["id"] for e in first["entries"] + older["entries"] + newest["entries"]] == [f"e{i}" for i in range(102)]
    assert store.page(cid, focus="e25")["entries"][23]["text"].endswith("\u2028좋음")
    assert store.page(cid, focus="not-found") == newest
    assert store.history(cid, 2)[0]["content"] == "질문 100"
    assert store.exchange_ids(cid, 3) == ["e99", "e100", "e101"]


def test_limited_history_skips_errors_and_honours_summary(store):
    cid = saved(store, 10)
    store.append(cid, {"id": "e10", "text": "x", "digest": "답", "compacted": dict(upto="e7", summary="s", turns=8)})
    store.append(cid, {"id": "e11", "error": "failure"})
    assert store.exchange_ids(cid, 8) == ["e8", "e9", "e10"]
    assert store.exchange_ids(cid, 1) == ["e10"]


def test_index_budget_and_abort_never_truncate_results(store, monkeypatch):
    cid = saved(store, 4)
    stop = threading.Event()
    stop.set()
    assert store.search_page("회의", stop=stop)["hits"] == []
    assert not store._search_cache
    monkeypatch.setattr(chats, "SEARCH_CACHE_BYTES", 256)
    assert len(store.search("회의")) == 4
    assert not store._search_cache and store._search_bytes == 0
    monkeypatch.setattr(chats, "SEARCH_CACHE_BYTES", 8192)
    store.update_entry(cid, "e0", {"text": "Straße"})
    assert store.search("STRASSE")[0]["match"] == "Straße"
    assert store.search("STRASSE")[0]["entry"] == "e0"
    assert 0 < store._search_bytes < 8192


def test_an_interrupted_index_write_does_not_hide_an_older_page(store):
    cid = saved(store, 51)
    store._nodes[cid]["count"] = 50
    newest = store.page(cid)
    assert newest["older"] == 50
    assert store.page(cid, newest["older"])["entries"][0]["id"] == "e0"
    assert store.page(cid, focus="e0")["entries"][0]["id"] == "e0"
    assert store.page(cid, 999) == newest
