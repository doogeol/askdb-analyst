"""The conversation store (design §6.1, §6.3, export and search of §6.2)."""
import json
import os
import re
import stat
import time
import unicodedata
from itertools import count

import pytest

from askdb import chats
from askdb.chats import ID, ChatError, ChatStore
from askdb.config import Project


@pytest.fixture(autouse=True)
def ticking_clock(monkeypatch):
    """Each call is a later moment, so that "newest first" does not depend on speed."""
    ticks = count()
    monkeypatch.setattr(chats, "_now", lambda: f"2026-12-11T10:00:{next(ticks) / 1000:06.3f}")


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "p")
    p.init()
    return p


@pytest.fixture
def store(project):
    return ChatStore(project)


def entry(question="질문", text="답", **fields):
    return {"id": "e1", "question": question, "at": "2026-12-11T10:00:00", "text": text,
            "assumptions": [], "clarification": None, "sql": None, "result": None, "chart": None,
            "queries": [], "error": None, "backend": "OpenCode", "model": "corp/llm", "seconds": 1.5,
            "digest": text, **fields}


def refused(status, code, call, *args, **kwargs):
    with pytest.raises(ChatError) as caught:
        call(*args, **kwargs)
    assert (caught.value.status, caught.value.code) == (status, code), caught.value.message
    assert str(caught.value) == caught.value.message
    return caught.value.message


def titles(store):
    return [node["title"] for node in store.tree()[1]]


def test_a_new_project_ignores_chats_and_an_unused_store_writes_nothing(project):
    assert project.chats == project.root / "chats"
    assert "chats/\n" in (project.root / ".gitignore").read_text(encoding="utf-8")
    assert ChatStore(project).tree() == (0, [])
    assert not project.chats.exists()


def test_create_rename_move_and_pin(project, store):
    folder = store.create("folder", None, "분기 보고")
    chat = store.create("chat", None)
    assert ID.fullmatch(folder["id"]) and folder["id"][0] == "f"
    assert ID.fullmatch(chat["id"]) and chat["id"][0] == "c"
    assert (chat["title"], chat["titled"], chat["pinned"], chat["count"]) == ("새 대화", False, False, 0)
    assert "pinned" not in folder
    assert (project.chats / ".gitignore").read_text(encoding="utf-8") == "*\n"
    rev = store.tree()[0]
    renamed = store.update(chat["id"], title="  월별\t매출\x00\x7f ")
    assert (renamed["title"], renamed["titled"]) == ("월별 매출", True)
    moved = store.update(chat["id"], parent=folder["id"], pinned=True)
    assert (moved["parent"], moved["pinned"], moved["title"]) == (folder["id"], True, "월별 매출")
    assert moved["updated_at"] == chat["updated_at"]  # only a new entry moves it up
    assert store.tree()[0] == rev + 2
    assert store.update(chat["id"], pinned=True) == moved and store.tree()[0] == rev + 2
    assert store.update(chat["id"], parent=None)["parent"] is None
    assert ChatStore(project).tree() == store.tree()


def test_titles_are_nfc_and_1_to_80_characters(store):
    chat = store.create("chat", None, unicodedata.normalize("NFD", "한글"))
    assert chat["title"] == "한글" and chat["titled"]
    assert store.update(chat["id"], title="가" * 80)["title"] == "가" * 80
    for bad in ("", "   ", "\x01\x02", "가" * 81, 3, None):
        refused(400, "bad_request", store.update, chat["id"], title=bad)
    refused(400, "bad_request", store.create, "folder", None, "")
    refused(400, "bad_request", store.create, "note", None)
    refused(400, "bad_request", store.update, chat["id"], pinned="yes")
    refused(400, "bad_request", store.update, store.create("folder", None)["id"], pinned=True)


def test_ids_that_are_not_ids(store):
    chat = store.create("chat", None)
    folder = store.create("folder", None)
    for bad in ("", "../index", "c" * 11 + "/", "cZZZZZZZZZZ", "c0000000000", None, 5, chat["id"] + "\n"):
        refused(404, "not_found", store.update, bad, title="x")
        refused(404, "not_found", store.delete, bad, ())
        refused(404, "not_found", store.entries, bad)
        refused(404, "not_found", store.append, bad, entry())
        refused(404, "not_found", store.history, bad)
        refused(404, "not_found", store.export_markdown, bad)
    refused(404, "not_found", store.entries, folder["id"])  # a folder has no entries
    refused(404, "not_found", store.create, "chat", "f0000000000")
    refused(404, "not_found", store.update, chat["id"], parent=["f"])
    refused(400, "bad_request", store.create, "chat", chat["id"])


def test_cycles_and_depth(store):
    chain = [store.create("folder", None, "1")["id"]]
    for level in range(2, 7):
        chain.append(store.create("folder", chain[-1], str(level))["id"])
    refused(409, "too_deep", store.create, "folder", chain[-1])
    store.create("chat", chain[-1])  # a conversation may sit in the deepest folder
    refused(409, "cycle", store.update, chain[0], parent=chain[0])
    refused(409, "cycle", store.update, chain[0], parent=chain[3])
    other = store.create("folder", None, "other")["id"]
    refused(409, "too_deep", store.update, chain[0], parent=other)  # six levels below one
    store.update(chain[1], parent=other)  # five levels below one fits
    refused(409, "too_deep", store.update, other, parent=chain[0])  # the whole subtree counts
    spare = store.create("folder", None, "spare")["id"]
    assert store.update(spare, parent=chain[0])["parent"] == chain[0]


def test_limits(store, monkeypatch):
    monkeypatch.setattr(chats, "MAX_CHATS", 2)
    monkeypatch.setattr(chats, "MAX_FOLDERS", 1)
    monkeypatch.setattr(chats, "MAX_ENTRIES", 2)
    chat = store.create("chat", None)
    store.create("chat", None)
    store.create("folder", None)
    refused(409, "limit", store.create, "chat", None)
    refused(409, "limit", store.create, "folder", None)
    store.append(chat["id"], entry())
    store.append(chat["id"], entry())
    assert refused(409, "too_long", store.append, chat["id"], entry()) == (
        "대화가 너무 길어졌습니다. 새 대화를 시작하세요.")
    assert len(store.entries(chat["id"])) == 2


def test_default_limits_are_those_of_the_design():
    # 0.9 longctx: a conversation is no longer cut at 500 exchanges; 20 000 is a safety ceiling only.
    assert (chats.MAX_CHATS, chats.MAX_FOLDERS, chats.MAX_DEPTH, chats.MAX_ENTRIES) == (500, 200, 6, 20_000)


def test_order_of_nodes(store):
    first = store.create("chat", None, "first")
    store.create("folder", None, "나")
    second = store.create("chat", None, "second")
    store.create("folder", None, "가")
    assert titles(store) == ["가", "나", "second", "first"]
    store.append(first["id"], entry())
    assert titles(store) == ["가", "나", "first", "second"]
    store.update(second["id"], title="renamed")
    assert titles(store) == ["가", "나", "first", "renamed"]
    store.tree()[1][0]["title"] = "changed by a caller"
    assert titles(store)[0] == "가"


def test_append_titles_the_conversation_and_survives_a_restart(project, store):
    chat = store.create("chat", None)
    question = "지난달 지역별 매출을 표로 보여주고 그 이유도 자세하게 설명해 줄 수 있어? 부탁해\n둘째 줄"
    node = store.append(chat["id"], entry(question, "줄 하나 줄 둘\n셋"))
    assert node["title"] == question.splitlines()[0][:40].strip()
    assert (node["count"], node["titled"]) == (1, False)
    assert node["updated_at"] > chat["updated_at"]
    assert store.append(chat["id"], entry("다른 질문"))["title"] == node["title"]
    again = ChatStore(project)
    assert again.tree() == store.tree()
    assert [e["question"] for e in again.entries(chat["id"])] == [question, "다른 질문"]
    assert again.entries(chat["id"])[0]["text"] == "줄 하나 줄 둘\n셋"
    assert b"\r" not in (project.chats / f"{chat['id']}.jsonl").read_bytes()

    manual = store.create("chat", None, "내 제목")
    assert store.append(manual["id"], entry())["title"] == "내 제목"


def test_long_text_is_kept_whole_and_only_the_safety_ceiling_cuts_with_a_note(store, monkeypatch):
    chat = store.create("chat", None)
    long = entry(text="가" * 500_000)
    store.append(chat["id"], long)
    assert store.entries(chat["id"])[0]["text"] == "가" * 500_000  # 0.9: no 100 000 cut
    monkeypatch.setattr(chats, "MAX_LINE", 300_000)
    huge = entry(text="나" * 200_000)  # 600 000 bytes
    store.append(chat["id"], huge)
    saved = store.entries(chat["id"])[1]
    assert saved["text"].startswith("나" * 1000) and "저장할 때 여기서 잘랐습니다. 원래 200,000자였습니다." in saved["text"]
    assert saved["digest"].startswith("나" * 1000)  # the digest (here the same words) is cut with them
    assert len(huge["text"]) == 200_000
    monkeypatch.setattr(chats, "MAX_LINE", 2 * 1024 * 1024)
    big = entry(result={"columns": ["v"], "rows": [["x" * 5000]] * 500, "truncated": False})
    store.append(chat["id"], big)
    saved = store.entries(chat["id"])[2]["result"]
    assert (len(saved["rows"]), saved["truncated"]) == (100, True)
    assert len(big["result"]["rows"]) == 500 and not big["result"]["truncated"]


def test_a_damaged_last_line_is_skipped_and_does_not_spoil_the_next(project, store):
    chat = store.create("chat", None)
    store.append(chat["id"], entry("하나"))
    path = project.chats / f"{chat['id']}.jsonl"
    with path.open("ab") as file:
        file.write('{"id":"x","question":"끊'.encode()[:-1])  # cut inside a character
    assert [e["question"] for e in store.entries(chat["id"])] == ["하나"]
    store.append(chat["id"], entry("둘"))
    assert [e["question"] for e in ChatStore(project).entries(chat["id"])] == ["하나", "둘"]


@pytest.mark.parametrize("damage", [
    b"{not json", b"", b"[]", b'{"version":1,"rev":1,"nodes":[{"id":"../x"}]}',
    b'{"version":1,"rev":1,"nodes":[{"id":"f0000000000","type":"folder","title":"a",'
    b'"parent":"f0000000000","created_at":"","updated_at":""}]}'])
def test_a_damaged_index_is_rebuilt_and_kept(project, store, damage):
    folder = store.create("folder", None, "폴더")
    chat = store.create("chat", folder["id"], "손으로 붙인 제목")
    store.append(chat["id"], entry("첫 질문", at="2026-12-01T09:00:00"))
    store.append(chat["id"], entry("둘째 질문", at="2026-12-02T09:00:00"))
    index = project.chats / "index.json"
    index.write_bytes(damage)
    again = ChatStore(project)
    rev, nodes = again.tree()
    assert rev > 0 and len(nodes) == 1
    assert nodes[0] == {"id": chat["id"], "type": "chat", "title": "첫 질문", "parent": None,
                        "created_at": "2026-12-01T09:00:00", "updated_at": "2026-12-02T09:00:00",
                        "pinned": False, "titled": False, "count": 2, "seen": 2, "last": None,
                        "scope": [], "mode": "data", "search": False, "switches": []}
    assert (project.chats / "index.json.bad").read_bytes() == damage
    assert ChatStore(project).tree() == (rev, nodes)


def test_a_missing_index_is_rebuilt(project, store):
    chat = store.create("chat", None)
    store.append(chat["id"], entry("남은 질문"))
    (project.chats / "index.json").unlink()
    assert titles(ChatStore(project)) == ["남은 질문"]
    assert not (project.chats / "index.json.bad").exists()


def test_a_failed_save_changes_nothing(store, monkeypatch):
    chat = store.create("chat", None, "그대로")
    before = store.tree()

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(chats.osdep, "replace", full)
    refused(500, "io", store.update, chat["id"], title="새 이름")
    refused(500, "io", store.create, "chat", None)
    refused(500, "io", store.delete, chat["id"], ())
    assert store.tree() == before
    assert list(store.dir.glob("*.tmp")) == []


def test_delete_moves_to_the_trash(project, store):
    folder = store.create("folder", None, "f")
    inner = store.create("folder", folder["id"], "g")
    chat = store.create("chat", inner["id"])
    empty = store.create("chat", folder["id"])
    kept = store.create("chat", None, "kept")
    store.append(chat["id"], entry())
    before = store.tree()
    refused(409, "busy", store.delete, folder["id"], {chat["id"]})
    refused(409, "busy", store.delete, chat["id"], [chat["id"]])
    assert store.tree() == before
    removed = store.delete(folder["id"], {kept["id"]})
    assert sorted(removed) == sorted([folder["id"], inner["id"], chat["id"], empty["id"]])
    assert titles(store) == ["kept"] and titles(ChatStore(project)) == ["kept"]
    assert not (project.chats / f"{chat['id']}.jsonl").exists()
    assert (project.chats / "trash" / f"{chat['id']}.jsonl").is_file()
    lines = (project.chats / "trash" / "index.jsonl").read_text(encoding="utf-8").splitlines()
    assert sorted(json.loads(line)["id"] for line in lines) == sorted(removed)
    refused(404, "not_found", store.entries, chat["id"])


def test_the_trash_is_emptied_after_30_days(project, store, monkeypatch):
    old, new = store.create("chat", None), store.create("chat", None)
    for node in (old, new):
        store.append(node["id"], entry())
    trash = project.chats / "trash"
    # A conversation last used long ago is not thereby old in the trash.
    os.utime(project.chats / f"{new['id']}.jsonl", (1, 1))
    ago = chats.dt.datetime.now() - chats.dt.timedelta(days=31)
    monkeypatch.setattr(chats, "_now", lambda: ago.isoformat())
    store.delete(old["id"], ())
    monkeypatch.setattr(chats, "_now", lambda: chats.dt.datetime.now().isoformat())
    store.delete(new["id"], ())
    past = time.time() - 31 * 86400
    os.utime(trash / f"{old['id']}.jsonl", (past, past))
    ChatStore(project)
    assert [path.name for path in trash.glob("c*.jsonl")] == [f"{new['id']}.jsonl"]
    lines = (trash / "index.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["id"] for line in lines] == [new["id"]]


def test_history_sends_every_exchange_with_a_digest_untrimmed(store):
    chat = store.create("chat", None)["id"]
    assert store.history(chat) == []
    for n in range(200):  # 0.9 longctx: no 8-exchange, no 24 000-character cap
        store.append(chat, entry(f"q{n}", digest=f"d{n}" + "x" * 30_000, id=f"e{n}"))
        store.append(chat, entry(f"failed{n}", digest=None, error="x", id=f"f{n}"))
    told = store.history(chat)
    assert [m["content"] for m in told[::2]] == [f"q{n}" for n in range(200)]
    assert all(len(m["content"]) == len(f"d{n}") + 30_000 for n, m in enumerate(told[1::2]))
    assert [m["role"] for m in told] == ["user", "assistant"] * 200
    assert store.exchange_ids(chat) == [f"e{n}" for n in range(200)]


def test_history_honours_the_persons_own_cap_on_earlier_exchanges(store):
    chat = store.create("chat", None)["id"]
    for n in range(11):
        store.append(chat, entry(f"q{n}", digest=f"d{n}", id=f"e{n}"))
    told = store.history(chat, turns=3)
    assert [m["content"] for m in told[::2]] == ["q8", "q9", "q10"]


def test_a_summary_stands_for_the_exchanges_before_it_and_the_originals_stay(store):
    chat = store.create("chat", None)["id"]
    for n in range(6):
        store.append(chat, entry(f"q{n}", digest=f"d{n}", id=f"e{n}"))
    store.append(chat, entry("q6", digest="d6", id="e6",
                             compacted={"turns": 4, "summary": "앞 넷의 요약", "upto": "e3"}))
    told = store.history(chat)
    assert told[0]["content"].startswith("(앞부분 대화 4개를 요약한 것입니다")
    assert told[1]["content"].endswith("앞 넷의 요약")
    assert [m["content"] for m in told[2::2]] == ["q4", "q5", "q6"]
    assert store.exchange_ids(chat) == ["e3", "e4", "e5", "e6"]
    assert [e["question"] for e in store.entries(chat)] == [f"q{n}" for n in range(7)]  # nothing deleted
    assert [m["content"] for m in store.history(chat, turns=2)[::2]] == ["q5", "q6"]  # a cap: no summary


def test_a_digest_cut_at_2000_before_0_9_is_told_whole(store):
    chat = store.create("chat", None)["id"]
    words = "가나다 " * 1000
    store.append(chat, entry("q", text=words, digest=words[:2000] + "\nSQL:\nSELECT 1", id="e1"))
    assert store.history(chat)[1]["content"] == words + "\nSQL:\nSELECT 1"


def test_search_matches_korean_in_any_form_and_any_case(store):
    chat = store.create("chat", None, unicodedata.normalize("NFD", "매출 보고"))
    other = store.create("chat", None, "Straße")
    store.append(other["id"], entry(unicodedata.normalize("NFD", "서울 매출은?"), "REVENUE 입니다", id="e7"))
    hits = store.search(unicodedata.normalize("NFD", "매출"))
    assert [(h["chat"], h["entry"]) for h in hits] == [(chat["id"], None), (other["id"], "e7")]
    assert hits[0] == {"chat": chat["id"], "title": "매출 보고", "entry": None, "at": chat["updated_at"],
                       "before": "", "match": "매출", "after": " 보고"}
    assert (hits[1]["before"], hits[1]["match"], hits[1]["after"]) == ("서울 ", "매출", "은?")
    assert hits[1]["at"] == "2026-12-11T10:00:00"
    assert [(h["match"], h["entry"]) for h in store.search("revenue")] == [("REVENUE", "e7")]
    folded = store.search("SSE")[0]  # "Straße" folds to "strasse"
    assert (folded["before"], folded["match"], folded["after"]) == ("Stra", "ße", "")
    assert store.search("없는 말") == []


def test_search_snippets_bounds_and_query_length(store):
    chat = store.create("chat", None, "제목")["id"]
    store.append(chat, entry("q", "가" * 100 + "\n찾기\n" + "나" * 100))
    hit = store.search("  찾기 ")[0]
    assert hit["before"] == "가" * 39 + " " and hit["after"] == " " + "나" * 39
    assert hit["match"] == "찾기"
    for bad in ("", "   ", "x" * 101, None):
        refused(400, "bad_request", store.search, bad)


def test_search_gives_50_body_hits_in_addition_to_titles(store):
    for n in range(30):
        chat = store.create("chat", None, f"공통 {n}")
        store.append(chat["id"], entry("공통 질문"))
        store.append(chat["id"], entry("공통 질문 둘"))
    hits = store.search("공통")
    assert len(hits) == 30 + 50
    assert all(h["entry"] is None for h in hits[:30]) and all(h["entry"] for h in hits[30:])


def test_export_markdown(store):
    chat = store.create("chat", None, "보고")["id"]
    rows = [[f"지역{n}", n] for n in range(60)]
    rows[0] = ["a|b\nc", None]
    store.append(chat, entry("지역별 매출", "## 요약\n좋음", assumptions=["환불 제외"], sql="SELECT 1\n",
                             result={"columns": ["지역", "매출"], "rows": rows, "truncated": False}))
    store.append(chat, entry("둘째", "", error="중지했습니다.", seconds=None, model=None,
                             clarification="어느 해?"))
    text = store.export_markdown(chat)
    assert text.startswith("# 보고\n\n## 질문\n\n지역별 매출\n\n### 답\n\n## 요약\n좋음\n\n**가정**\n\n- 환불 제외\n\n")
    assert "| 지역 | 매출 |\n| --- | --- |\n| a\\|b c |  |\n| 지역1 | 1 |\n" in text
    assert "| 지역59 | 59 |\n\n```sql\nSELECT 1\n```\n\n" in text  # 0.9: every stored row (was 50)
    assert "| 지역50 | 50 |" in text
    assert "2026-12-11T10:00:00 · OpenCode · corp/llm · 1.5초\n\n## 질문\n\n둘째" in text
    assert text.endswith("### 답\n\n> 확인 요청: 어느 해?\n\n> 오류: 중지했습니다.\n\n"
                         "2026-12-11T10:00:00 · OpenCode\n")


def test_export_lists_the_files_an_answer_was_given(store):
    chat = store.create("chat", None, "코드")["id"]
    store.append(chat, entry("어디?", "여기", sources=[{"source": "app", "path": "src/a_b.vue", "lines": "12-40"}]))
    store.append(chat, entry("없음", "답", sources=[]))
    text = store.export_markdown(chat)
    assert "여기\n\n**참고한 파일**\n\n- `src/a_b.vue` (app, 12-40줄)\n\n" in text
    assert text.count("참고한 파일") == 1


def test_estimates(project, store):
    key = "opencode|corp/llm-a"
    assert store.estimate(key) is None
    store.record_time(key, 12.34)
    assert store.estimate(key) == {"n": 1, "median": 12.3, "p80": 12.3, "last": 12.3}
    for seconds in (30, 10):
        store.record_time(key, seconds)
    assert store.estimate(key) == {"n": 3, "median": 12.3, "p80": 30, "last": 10}
    for seconds in range(1, 61):
        store.record_time(key, seconds)
    assert store.estimate(key) == {"n": 50, "median": 35.5, "p80": 50, "last": 60}
    store.record_time("other|default", 1)
    for bad in (-1, float("nan"), float("inf")):
        store.record_time("other|default", bad)
    assert ChatStore(project).estimate("other|default")["n"] == 1
    assert ChatStore(project).estimate(key)["n"] == 50
    assert store.tree()[0] == 0  # timing is not a change of the tree
    (project.chats / "timings.json").write_bytes(b"{broken")
    assert store.estimate(key) is None
    store.record_time(key, 5)
    assert store.estimate(key)["n"] == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_everything_written_is_private(project, store):
    chat = store.create("chat", None)["id"]
    gone = store.create("chat", None)["id"]
    store.append(chat, entry())
    store.append(gone, entry())
    store.record_time("k", 1)
    store.delete(gone, ())
    (project.chats / "index.json").write_bytes(b"x")
    ChatStore(project)
    found = {}
    for path in [project.chats, *project.chats.rglob("*")]:
        if path.name != "index.json.bad":  # keeps the mode of the file it was
            found[path.relative_to(project.root).as_posix()] = stat.S_IMODE(path.stat().st_mode)
    assert {"chats", "chats/trash", "chats/index.json", "chats/timings.json", "chats/.gitignore",
            f"chats/{chat}.jsonl", f"chats/trash/{gone}.jsonl", "chats/trash/index.jsonl"} <= set(found)
    assert found == {name: 0o700 if name in ("chats", "chats/trash") else 0o600 for name in found}


def test_the_first_question_names_an_untitled_conversation(store):
    cid = store.create("chat", None)["id"]
    assert store.name_from_question(cid, "지난달 매출\n둘째 줄")["title"] == "지난달 매출"
    named = store.create("chat", None, "내 이름")["id"]
    assert store.name_from_question(named, "다른 질문")["title"] == "내 이름"
    store.append(cid, entry("지난달 매출"))
    assert store.name_from_question(cid, "새 질문")["title"] == "지난달 매출"


PINNED_ENTRIES = [
    ("지역별 매출", "## 요약\n좋음 [1]", dict(
        assumptions=["환불 제외", "세금 제외"], sql="SELECT '```' AS a\n",
        result={"columns": ["지역", "매출"],
                "rows": [["a|b\nc", None], ["서울", 3]] + [[f"r{n}", n] for n in range(55)], "truncated": True},
        evidence=[{"n": 1, "kind": "sql"}, {"n": 2, "kind": "file", "source": "app", "path": "src/a`b.py", "lines": "3-9"},
                  "junk"],
        sources=[{"source": "app", "path": "src/a.py", "lines": "1-2"}])),
    ("둘째", "", dict(error="중지했습니다.", seconds=None, model=None, clarification="어느 해?\n정확히")),
    ("셋째", "끝", dict(backend=None, model=None, seconds=0, at=None)),
]
# What `export_markdown` gave before it was factored over a subset of entries (captured from the old code).
PINNED_MARKDOWN = "# 보고서\n\n## 질문\n\n지역별 매출\n\n### 답\n\n## 요약\n좋음 [1]\n\n**가정**\n\n- 환불 제외\n- 세금 제외\n\n| 지역 | 매출 |\n| --- | --- |\n| a\\|b c |  |\n| 서울 | 3 |\n| r0 | 0 |\n| r1 | 1 |\n| r2 | 2 |\n| r3 | 3 |\n| r4 | 4 |\n| r5 | 5 |\n| r6 | 6 |\n| r7 | 7 |\n| r8 | 8 |\n| r9 | 9 |\n| r10 | 10 |\n| r11 | 11 |\n| r12 | 12 |\n| r13 | 13 |\n| r14 | 14 |\n| r15 | 15 |\n| r16 | 16 |\n| r17 | 17 |\n| r18 | 18 |\n| r19 | 19 |\n| r20 | 20 |\n| r21 | 21 |\n| r22 | 22 |\n| r23 | 23 |\n| r24 | 24 |\n| r25 | 25 |\n| r26 | 26 |\n| r27 | 27 |\n| r28 | 28 |\n| r29 | 29 |\n| r30 | 30 |\n| r31 | 31 |\n| r32 | 32 |\n| r33 | 33 |\n| r34 | 34 |\n| r35 | 35 |\n| r36 | 36 |\n| r37 | 37 |\n| r38 | 38 |\n| r39 | 39 |\n| r40 | 40 |\n| r41 | 41 |\n| r42 | 42 |\n| r43 | 43 |\n| r44 | 44 |\n| r45 | 45 |\n| r46 | 46 |\n| r47 | 47 |\n| r48 | 48 |\n| r49 | 49 |\n| r50 | 50 |\n| r51 | 51 |\n| r52 | 52 |\n| r53 | 53 |\n| r54 | 54 |\n\n(저장된 57행까지입니다. 조회 결과는 더 있었습니다.)\n\n````sql\nSELECT '```' AS a\n````\n\n**근거**\n\n- [1] 조회 결과 (아래 SQL)\n- [2] `app/src/a'b.py:3-9`\n\n**참고한 파일**\n\n- `src/a.py` (app, 1-2줄)\n\n2026-12-11T10:00:00 · OpenCode · corp/llm · 1.5초\n\n## 질문\n\n둘째\n\n### 답\n\n> 확인 요청: 어느 해?\n> 정확히\n\n> 오류: 중지했습니다.\n\n2026-12-11T10:00:00 · OpenCode\n\n## 질문\n\n셋째\n\n### 답\n\n끝\n\n0초\n"


def test_export_markdown_is_byte_for_byte_what_it_was(store):
    chat = store.create("chat", None, "보고서")["id"]
    for question, text, fields in PINNED_ENTRIES:
        store.append(chat, entry(question, text, **fields))
    assert store.export_markdown(chat) == PINNED_MARKDOWN


# --- the model and level of one conversation (0.7 model picker) ---------------------------------

def test_a_conversation_may_choose_a_model_and_a_level(store, project):
    cid = store.create("chat", None)["id"]
    node = store.tree()[1][0]
    assert "model" not in node and "effort" not in node  # absent: the project's default
    rev = store.rev
    done = store.update(cid, model="corp/llm-a", effort="high")
    assert (done["model"], done["effort"]) == ("corp/llm-a", "high") and store.rev == rev + 1
    assert store.update(cid, model="corp/llm-a")["effort"] == "high"  # the same model keeps its level
    assert store.update(cid, effort="low")["model"] == "corp/llm-a"
    assert "effort" not in store.update(cid, model="corp/llm-b")  # another model, no level
    assert store.update(cid, model="corp/llm-c", effort="max")["effort"] == "max"  # unless given with it
    assert "effort" not in store.update(cid, effort=None) and store.update(cid, effort="")["model"] == "corp/llm-c"
    reread = ChatStore(project)
    assert reread.tree()[1][0]["model"] == "corp/llm-c" and "effort" not in reread.tree()[1][0]
    cleared = store.update(cid, model=None)
    assert "model" not in cleared and "effort" not in cleared
    rev = store.rev
    store.update(cid, model="")  # nothing to remove: no write
    assert store.rev == rev
    store.update(cid, effort="high")  # a level on the default model
    assert (store.update(cid, model="")["effort"]) == "high"  # still the default model: the level stays
    assert [n["title"] for n in store.tree()[1]] == ["새 대화"]


@pytest.mark.parametrize("fields", [{"model": "a b"}, {"model": "x" * 201}, {"model": 3}, {"model": ["a"]},
                                    {"effort": "a/b"}, {"effort": "x" * 41}, {"effort": True}, {"effort": 1}])
def test_a_bad_model_or_level_is_refused(store, fields):
    cid = store.create("chat", None)["id"]
    before = store.rev
    refused(400, "bad_request", store.update, cid, **fields)
    assert store.rev == before and "model" not in store.tree()[1][0]


def test_only_a_conversation_has_a_model(store):
    folder = store.create("folder", None)["id"]
    assert re.search("[가-힣]", refused(400, "bad_request", store.update, folder, model="corp/llm-a"))
    refused(400, "bad_request", store.update, folder, effort="high")
    refused(400, "bad_request", store.update, folder, model=None)


def test_an_index_from_before_has_neither(project):
    store = ChatStore(project)
    cid = store.create("chat", None)["id"]
    raw = json.loads(project.chats.joinpath("index.json").read_text(encoding="utf-8"))
    assert all("model" not in n for n in raw["nodes"])
    again = ChatStore(project).tree()[1][0]
    assert again["id"] == cid and "model" not in again and "effort" not in again
