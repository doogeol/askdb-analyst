"""Settings (`visuals` with four values, `visual_types`, `visual_max`) and the store's `amend` (design F)."""
from __future__ import annotations

import json

import pytest

from askdb import backends, chats, visual_plan
from askdb.config import Project


def test_the_defaults_and_the_four_levels():
    assert backends.defaults()["visuals"] == "always"
    assert backends.defaults()["visual_types"] == visual_plan.default_types() and backends.defaults()["visual_max"] == 4
    for level in ("off", "less", "auto", "always"):
        backends.update_settings({"visuals": level})
        assert backends.load_settings()[0]["visuals"] == level
    with pytest.raises(ValueError, match="시각화"):
        backends.update_settings({"visuals": "sometimes"})


def test_visual_types_and_max_are_checked_merged_and_old_files_get_the_defaults():
    backends.update_settings({"visual_types": {"chart": False}, "visual_max": 6})
    settings = backends.load_settings()[0]
    assert settings["visual_types"]["chart"] is False and settings["visual_types"]["flow"] is True and settings["visual_max"] == 6
    backends.update_settings({"visual_max": 2})
    assert backends.load_settings()[0]["visual_types"]["chart"] is False                     # a change of one key keeps the other
    for bad, message in (({"visual_types": {"nope": True}}, "켬/끔"), ({"visual_types": {"chart": 1}}, "켬/끔"),
                         ({"visual_max": 0}, "1~8"), ({"visual_max": 9}, "1~8"), ({"visual_max": True}, "1~8")):
        with pytest.raises(ValueError, match=message):
            backends.update_settings(bad)
    path = backends.settings_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("visual_types"), data.pop("visual_max")
    path.write_text(json.dumps(data), encoding="utf-8")
    old = backends.load_settings()[0]
    assert old["visual_types"] == visual_plan.default_types() and old["visual_max"] == 4        # a file from before this branch
    path.write_text(json.dumps({**data, "visual_types": {"chart": "x"}, "visual_max": 99}), encoding="utf-8")
    broken = backends.load_settings()[0]
    assert broken["visual_types"] == visual_plan.default_types() and broken["visual_max"] == 4   # a bad value: the default
    assert visual_plan.saved() == {"visual_types": visual_plan.default_types(), "visual_max": 4}


def test_the_overview_carries_the_new_settings():
    import asyncio

    shown = asyncio.run(backends.overview())["settings"]
    assert shown["visual_types"] == visual_plan.default_types() and shown["visual_max"] == 4 and shown["visuals"] == "always"


# --- ChatStore.amend ---------------------------------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    project = Project(tmp_path / "p")
    project.init()
    return chats.ChatStore(project)


def entry(eid, text="답", **fields):
    return {"id": eid, "question": "질문 " + eid, "at": "2026-12-11T10:00:00", "text": text, "error": None, **fields}


def test_amend_replaces_one_line_keeps_the_others_byte_for_byte_and_leaves_the_node(store):
    cid = store.create("chat", None, None)["id"]
    for eid in ("e1", "e2", "e3"):
        store.append(cid, entry(eid, text="한글   text"))
    path = store._path(cid)
    before = path.read_bytes().split(b"\n")
    node = store._node(cid)
    got = store.amend(cid, "e2", {"visual_plan": {"v": 1, "figures": []}})
    after = path.read_bytes().split(b"\n")
    assert got["visual_plan"] == {"v": 1, "figures": []} and got["question"] == "질문 e2"
    assert after[0] == before[0] and after[2] == before[2] and after[1] != before[1] and len(after) == len(before)
    assert [e["id"] for e in store.entries(cid)] == ["e1", "e2", "e3"]
    assert store.entries(cid)[1]["visual_plan"] == {"v": 1, "figures": []}
    assert store._node(cid) == node and chats.ChatStore(Project(store.dir.parent.parent / "p"))._node(cid) == node
    store.amend(cid, "e2", {"visual_plan": None})
    assert store.entries(cid)[1]["visual_plan"] is None
    assert list(store.dir.glob(".*.tmp")) == []


def test_amend_unknown_entry_or_conversation_is_404(store):
    cid = store.create("chat", None, None)["id"]
    store.append(cid, entry("e1"))
    for args in ((cid, "nope"), ("nochat000000", "e1")):
        with pytest.raises(chats.ChatError) as caught:
            store.amend(*args, {"x": 1})
        assert caught.value.status == 404
    folder = store.create("folder", None, None)["id"]
    with pytest.raises(chats.ChatError):
        store.amend(folder, "e1", {"x": 1})


def test_amend_survives_a_cut_last_line(store):
    cid = store.create("chat", None, None)["id"]
    store.append(cid, entry("e1"))
    store.append(cid, entry("e2"))
    path = store._path(cid)
    path.write_bytes(path.read_bytes() + b'{"id": "e3", "question": "cut')          # a crash in the middle of a line
    store.amend(cid, "e1", {"visual_plan": {"v": 1}})
    assert path.read_bytes().endswith(b'{"id": "e3", "question": "cut')
    assert [e["id"] for e in store.entries(cid)] == ["e1", "e2"] and store.entries(cid)[0]["visual_plan"] == {"v": 1}
    store.append(cid, entry("e4"))                                                    # the next append ends the open line first
    assert [e["id"] for e in store.entries(cid)] == ["e1", "e2", "e4"]
