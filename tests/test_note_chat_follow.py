"""노트 대화 follows its note: rename, move, trash and restore, the paths of a scope, and the store's own
fields (design-note-chat §13, tests 17-21). Real temporary folders; no model, no network."""
import json
import shutil

import pytest

from askdb import chats, note_chat, wiki, wiki_fs
from askdb.config import Project

A, B, C = "노트/설치.md", "운영/점검.md", "운영/배포/릴리즈.md"


def put(project, rel, body, title=None):
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    wiki.write_file(path, f"---\ntitle: {title or rel.rsplit('/', 1)[-1][:-3]}\nstatus: draft\n---\n{body}")


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws" / "p")
    project.init()
    put(project, A, "# 설치\n\n설치 본문\n")
    put(project, B, "# 점검\n\n점검 본문\n")
    put(project, C, "# 릴리즈\n\n릴리즈 본문\n")
    yield project
    note_chat.bind(None, None)


def store(project):
    return chats.ChatStore(project)


def chat(project, rel=A, title=None, scope=None, entries=1, note_title=None):
    """A conversation about `rel` with `entries` exchanges."""
    s = store(project)
    page_title = note_title or wiki.read_page(rel, project.wiki / rel).title
    node = s.create("chat", None, title or note_chat.auto_title(page_title), mode="plain",
                    note={"path": rel, "title": page_title}, note_scope=scope)
    for n in range(entries):
        s.append(node["id"], {"id": f"e{n}", "question": f"질문 {n}", "text": f"답 {n}", "at": "2026-12-17T10:00:00", "error": None,
                              "note": {"path": rel, "refs": []}})
    return node["id"]


def node_of(project, cid):
    return next((n for n in store(project).tree()[1] if n["id"] == cid), None)


def scope(notes=(), folders=(), dropped=()):
    return {"preset": "custom", "notes": list(notes), "folders": [{"path": p, "deep": d} for p, d in folders],
            "linked": False, "data": False, "dropped": list(dropped)}


def jsonl(project, cid):
    return (project.chats / f"{cid}.jsonl").read_bytes()


# --- 17. rename and move -----------------------------------------------------------------------------------------------

def test_a_conversation_follows_a_moved_note_and_an_automatic_title_follows_the_title(project):
    auto, by_hand = chat(project), chat(project, title="내가 붙인 이름")
    before = jsonl(project, auto)
    result = wiki_fs.rename(project, A, "page", "새 이름")
    assert result["path"] == "노트/새_이름.md"
    for cid in (auto, by_hand):
        assert node_of(project, cid)["note"]["path"] == "노트/새_이름.md"
    assert node_of(project, auto)["title"] == "노트: 새 이름" and node_of(project, auto)["note"]["title"] == "새 이름"
    assert node_of(project, by_hand)["title"] == "내가 붙인 이름"
    assert jsonl(project, auto) == before and node_of(project, auto)["count"] == 1      # the entries are not touched
    moved = wiki_fs.move(project, "노트/새_이름.md", "page", "운영")["path"]
    assert moved == "운영/새_이름.md" and node_of(project, auto)["note"]["path"] == moved
    assert node_of(project, auto)["title"] == "노트: 새 이름"


def test_a_folder_renamed_or_moved_takes_its_conversations_along(project):
    cid = chat(project, C)
    under = chat(project, B)
    other = chat(project, A)
    assert wiki_fs.rename(project, "운영/배포", "folder", "릴리즈들")["path"] == "운영/릴리즈들"
    assert node_of(project, cid)["note"]["path"] == "운영/릴리즈들/릴리즈.md"
    assert node_of(project, under)["note"]["path"] == B and node_of(project, other)["note"]["path"] == A
    assert wiki_fs.move(project, "운영", "folder", "노트")["path"] == "노트/운영"
    assert node_of(project, cid)["note"]["path"] == "노트/운영/릴리즈들/릴리즈.md"
    assert node_of(project, under)["note"]["path"] == "노트/운영/점검.md"
    assert node_of(project, under)["title"] == "노트: 점검"


def test_a_chat_of_the_old_name_is_not_taken_for_the_new_one(project):
    cid = chat(project, A)
    wiki_fs.rename(project, A, "page", "다른 이름")
    put(project, A, "# 새로 만든\n")
    assert node_of(project, cid)["note"]["path"] == "노트/다른_이름.md"
    assert [n["id"] for n in store(project).by_note(A)] == []


# --- 18. trash and restore ----------------------------------------------------------------------------------------------

def test_deleting_a_note_takes_its_conversations_to_the_trash_item_and_restoring_brings_them_back(project):
    cid, other = chat(project, A, entries=2), chat(project, B)
    entries = jsonl(project, cid)
    item = wiki_fs.delete(project, A, "page")
    assert node_of(project, cid) is None and node_of(project, other) is not None
    folder = project.wiki / ".trash" / item / "note-chats"
    saved = json.loads((folder / "nodes.json").read_text(encoding="utf-8"))["nodes"]
    assert [n["id"] for n in saved] == [cid] and (folder / f"{cid}.jsonl").read_bytes() == entries
    new_rel = wiki_fs.restore(project, item)
    assert new_rel == A and node_of(project, cid)["note"]["path"] == A and node_of(project, cid)["count"] == 2
    assert jsonl(project, cid) == entries and not (project.wiki / ".trash" / item).exists()


def test_restoring_under_a_new_name_points_the_conversation_there(project):
    cid = chat(project, A)
    item = wiki_fs.delete(project, A, "page")
    put(project, A, "# 같은 이름의 다른 노트\n")
    new_rel = wiki_fs.restore(project, item)
    assert new_rel != A and node_of(project, cid)["note"]["path"] == new_rel


def test_restoring_after_the_chat_trash_forgot_them_makes_them_again_from_the_copies(project):
    cid = chat(project, A, entries=2)
    asked = [json.loads(line)["question"] for line in jsonl(project, cid).splitlines()]
    item = wiki_fs.delete(project, A, "page")
    shutil.rmtree(project.chats / "trash")      # the 30 days passed
    new_rel = wiki_fs.restore(project, item)
    again = store(project).by_note(new_rel)
    assert len(again) == 1 and again[0]["id"] != cid and again[0]["title"] == "노트: 설치" and again[0]["mode"] == "plain"
    assert [e["question"] for e in store(project).entries(again[0]["id"])] == asked and again[0]["count"] == 2


def test_a_folder_with_its_conversations_and_a_purge(project):
    one, two, kept = chat(project, C), chat(project, B), chat(project, A)
    item = wiki_fs.delete(project, "운영", "folder")
    assert node_of(project, one) is None and node_of(project, two) is None and node_of(project, kept) is not None
    folder = project.wiki / ".trash" / item / "note-chats"
    assert {p.name for p in folder.iterdir()} == {"nodes.json", f"{one}.jsonl", f"{two}.jsonl"}
    wiki_fs.purge(project, item)
    assert not folder.exists()                       # the copies go with the item
    assert node_of(project, kept) is not None


def test_the_trash_file_is_not_trusted(project):
    cid = chat(project, A)
    item = wiki_fs.delete(project, A, "page")
    nodes = project.wiki / ".trash" / item / "note-chats" / "nodes.json"
    nodes.write_text(json.dumps({"nodes": [
        {"id": "../../x", "type": "chat", "note": {"path": A}}, {"id": "c" + "0" * 10, "type": "chat", "note": {"path": "다른/것.md"}},
        {"id": cid, "type": "chat", "note": {"path": 5}}, "x", {"id": cid, "type": "chat", "note": {"path": A}}]}), encoding="utf-8")
    assert wiki_fs.restore(project, item) == A
    assert node_of(project, cid)["note"]["path"] == A
    assert [n["id"] for n in store(project).tree()[1]] == [cid]
    item2 = wiki_fs.delete(project, A, "page")
    (project.wiki / ".trash" / item2 / "note-chats" / "nodes.json").write_text("not json", encoding="utf-8")
    assert wiki_fs.restore(project, item2) == A


# --- 19. an answer in progress ----------------------------------------------------------------------------------------------

def test_a_conversation_that_is_answering_stays_and_is_cut_loose(project):
    running, idle, cid = chat(project, A), chat(project, A), chat(project, B)
    s = store(project)      # the one store of a server run: the same object answers every call
    note_chat.bind(lambda p: s, lambda p: {running})
    wiki_fs.delete(project, A, "page")
    assert node_of(project, running)["note"] == {"path": A, "title": "설치", "gone": True}
    assert node_of(project, idle) is None
    assert store(project).by_note(A) == []             # it is not about the note any more
    wiki_fs.rename(project, B, "page", "이름 바꿈")      # a cut-loose conversation is left alone by later moves
    assert node_of(project, running)["note"]["path"] == A and node_of(project, cid)["note"]["path"] == "운영/이름_바꿈.md"


# --- 19a. the paths of a scope ---------------------------------------------------------------------------------------------

def test_the_paths_of_a_scope_follow_renames_and_moves(project):
    cid = chat(project, A, scope=scope([A, B], [("운영/배포", True), ("운영", False)]))
    wiki_fs.rename(project, B, "page", "정기 점검")
    assert node_of(project, cid)["note_scope"]["notes"] == [A, "운영/정기_점검.md"]
    wiki_fs.move(project, "운영/정기_점검.md", "page", "노트")
    assert node_of(project, cid)["note_scope"]["notes"] == [A, "노트/정기_점검.md"]
    wiki_fs.rename(project, "운영/배포", "folder", "릴리즈들")
    wiki_fs.rename(project, "운영", "folder", "ops")        # a folder above a member folder
    got = node_of(project, cid)["note_scope"]
    assert got["folders"] == [{"path": "ops/릴리즈들", "deep": True}, {"path": "ops", "deep": False}]
    # the next question uses the new paths
    built = note_chat.build(project, {"path": A, "text": None, "selection": None}, got, "")
    assert [s["path"] for s in built.sources if s["role"] == "picked"] == ["노트/정기_점검.md"]
    assert built.summary["missing"] == [] and built.summary["pages"] == 3
    wiki_fs.move(project, "ops/릴리즈들", "folder", "노트")
    assert node_of(project, cid)["note_scope"]["folders"][0] == {"path": "노트/릴리즈들", "deep": True}


def test_a_trashed_member_is_dropped_and_listed_and_a_restored_one_is_not_put_back(project):
    cid = chat(project, A, scope=scope([A, B], [("운영/배포", True)]))
    item_note = wiki_fs.delete(project, B, "page")
    item_folder = wiki_fs.delete(project, "운영/배포", "folder")
    got = node_of(project, cid)["note_scope"]
    assert got["notes"] == [A] and got["folders"] == []
    assert [(d["path"], d["type"]) for d in got["dropped"]] == [("운영/배포", "folder"), (B, "note")]       # newest first
    summary = note_chat.summary(project, got, A)
    assert summary["dropped"] == got["dropped"] and summary["notes"] == 1 and summary["folders"] == 0
    wiki_fs.restore(project, item_note)
    wiki_fs.restore(project, item_folder)
    again = node_of(project, cid)["note_scope"]
    assert again["notes"] == [A] and again["folders"] == [] and again["dropped"] == got["dropped"]


def test_the_last_member_trashed_falls_back_to_the_note_or_says_so(project):
    anchored = chat(project, A, scope=scope([B]))
    wiki_level = store(project).create("chat", None, "위키 대화", mode="plain", note_scope=scope([B]))["id"]
    wiki_fs.delete(project, B, "page")
    node = node_of(project, anchored)
    built = note_chat.for_ask(project, node, None, "무엇?")
    assert [s["path"] for s in built.sources] == [A]                      # its own note
    with pytest.raises(note_chat.NoteChatError) as caught:
        note_chat.for_ask(project, node_of(project, wiki_level), None, "무엇?")
    assert (caught.value.status, caught.value.code, str(caught.value)) == (409, "empty_scope", "범위에 남은 노트가 없습니다. 범위를 다시 정하세요.")


def test_limits_of_dropped(project):
    members = [f"운영/m{i}.md" for i in range(25)]
    for rel in members:
        put(project, rel, "본문\n")
    cid = chat(project, A, scope=scope(members))
    for rel in members:
        wiki_fs.delete(project, rel, "page")
    assert len(node_of(project, cid)["note_scope"]["dropped"]) == note_chat.MAX_DROPPED


# --- 20. a problem here never costs the wiki operation ----------------------------------------------------------------------------

def test_a_failure_in_note_chat_never_fails_the_wiki(project, monkeypatch):
    chat(project, A)

    def broken(*args, **kwargs):
        raise RuntimeError("대화 저장소 오류")

    for name in ("follow", "to_trash", "from_trash"):
        monkeypatch.setattr(note_chat, name, broken)
    assert wiki_fs.rename(project, B, "page", "새 점검")["path"] == "운영/새_점검.md"
    item = wiki_fs.delete(project, A, "page")
    assert not (project.wiki / A).exists() and wiki_fs.restore(project, item) == A


def test_a_store_that_raises_is_survived_too(project, monkeypatch):
    chat(project, A)
    monkeypatch.setattr(chats.ChatStore, "update", lambda *a, **k: (_ for _ in ()).throw(chats.ChatError(500, "x", "io")))
    assert wiki_fs.rename(project, A, "page", "다른 이름")["path"] == "노트/다른_이름.md"


def test_a_project_without_conversations_is_left_alone(project):
    wiki_fs.rename(project, A, "page", "다른 이름")
    wiki_fs.delete(project, B, "page")
    assert not project.chats.exists() or not (project.chats / "index.json").exists()


# --- 21. the store -------------------------------------------------------------------------------------------------------------------

def test_the_store_checks_note_and_scope_and_finds_by_note(project):
    s = store(project)
    cid = s.create("chat", None, "대화", mode="plain", note={"path": A, "title": "설치"}, note_scope=scope([A]))["id"]
    for bad in ({"path": 3}, {"path": "x.txt"}, {"path": "../x.md"}, {"path": A, "gone": False}, {"path": A, "x": 1}, "x", {}):
        with pytest.raises(chats.ChatError) as caught:
            s.update(cid, note=bad)
        assert caught.value.status == 400
    for bad in ({"notes": ["../x.md"]}, {"preset": "x"}, "x", {"folders": "x"}):
        with pytest.raises(chats.ChatError):
            s.update(cid, note_scope=bad)
    with pytest.raises(chats.ChatError):
        s.create("folder", None, "폴더", note={"path": A})
    folder = s.create("folder", None, "폴더")["id"]
    with pytest.raises(chats.ChatError):
        s.update(folder, note_scope=scope([A]))
    other = s.create("chat", None, "둘째", mode="plain", note={"path": "운영/점검.md"})["id"]
    below = s.create("chat", None, "셋째", mode="plain", note={"path": C})["id"]
    assert [n["id"] for n in s.by_note(A)] == [cid] and [n["id"] for n in s.by_note("운영")] == []
    assert {n["id"] for n in s.by_note("운영", under=True)} == {other, below}
    assert [n["id"] for n in s.by_note("운영/배", under=True)] == []         # a folder is not a prefix of a name
    s.update(other, note={"path": "운영/점검.md", "gone": True})
    assert [n["id"] for n in s.by_note("운영", under=True)] == [below]        # one cut loose is not about it
    assert s.update(cid, note_scope=None)["id"] == cid and "note_scope" not in node_of(project, cid)


def test_note_and_scope_survive_a_reload_and_the_chat_trash(project):
    cid = chat(project, A, scope=scope([A, B], [("운영", True)], dropped=[{"path": "x.md", "type": "note", "at": "2026-12-17T10:00:00"}]))
    again = node_of(project, cid)           # a new store reads index.json
    assert again["note"] == {"path": A, "title": "설치"} and again["note_scope"]["folders"] == [{"path": "운영", "deep": True}]
    assert again["note_scope"]["dropped"][0]["path"] == "x.md" and again["mode"] == "plain"
    s = store(project)
    s.delete(cid, set())
    assert node_of(project, cid) is None
    s.restore([cid])
    back = node_of(project, cid)
    assert back["note"] == again["note"] and back["note_scope"] == again["note_scope"] and back["count"] == 1
    assert (project.chats / "index.json").read_text(encoding="utf-8").count('"note_scope"') == 1
