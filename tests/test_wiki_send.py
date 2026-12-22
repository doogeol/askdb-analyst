"""위키에 보내기 makes the note at once (wiki_send.py): a confirmed page on the disk the moment the button is pressed,
for an answer and for a deep research report, journal first, found again after a crash, never a draft or a
proposal, never twice by accident, cut only with a notice, masked as exports are."""
from __future__ import annotations

import json
import re

import pytest

from askdb import aijobs, chats, research, wiki, wiki_fs, wiki_limits, wiki_send
from tests import faithful_fixture as fx
from tests.test_wiki_assets import BASE, client, project  # noqa: F401

POST = {"Origin": BASE}
CHATS = "/api/projects/shop/chats"
RESEARCH = "/api/projects/shop/research"

REPORT = """# 환불 정책과 매출의 관계

> 딥리서치 보고서 · 2026-12-16 20:05 · 질문: 환불 정책이 매출에 준 영향은?

## 한눈에 보기

환불 기간을 늘린 뒤 재구매가 늘었습니다 [S1].

## 주요 발견

| # | 발견 | 신뢰도 | 이유 | 근거 |
|---|---|---|---|---|
| 1 | 재구매 증가 | 높음 | 두 출처 | [S1], [S2] |

## 매출 흐름

```chart
{"type": "bar", "x": ["1월", "2월"], "series": [{"name": "매출", "values": [100, 140]}]}
```

```mermaid
graph TD; A-->B
```

담당자 연락처 kim@example.com, 주민번호 900101-1234567.

## 출처 목록

| id | 제목 |
|---|---|
| S1 | 환불 규정 |
"""


def seed_research(project, report: str = REPORT) -> tuple[str, str, str]:
    """(chat id, entry id, research id) of a finished deep research whose report is in its chat."""
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "딥리서치")["id"]
    made = research.new_store(project, cid, "환불 정책이 매출에 준 영향은?")
    (made.dir / "report.md").write_text(report, encoding="utf-8")
    ledger = made.ledger()
    ledger.add({"kind": "web", "title": "환불 규정 [개정]", "url": "https://example.com/refund", "locator": "웹 페이지",
                "snippet": "환불 기간은 30일로 늘었다"}, "q1")
    ledger.add({"kind": "doc", "title": "매출 보고서", "path": "docs/sales.md", "locator": "docs/sales.md",
                "snippet": "재구매율 12% 증가, 문의 kim@example.com"}, "q2")
    state = made.state()
    state.update(status="done", phase="done", entry="r1")
    made.save_state(state)
    store.append(cid, {"id": "r1", "question": "환불 정책이 매출에 준 영향은?", "text": report, "research": made.id,
                       "result": {"columns": ["월", "매출"], "rows": [["1월", 100], ["2월", 140]]},
                       "chart": {"type": "bar", "x": ["1월", "2월"], "series": [{"name": "매출", "values": [100, 140]}]}})
    return cid, "r1", made.id


def page_of(project, path: str) -> wiki.Page:
    return wiki.find(project, path)


def assert_final(project, path: str) -> None:
    """A confirmed page like any other: never a draft, a proposal or an AI note waiting for review."""
    page = page_of(project, path)
    assert page.status == "reviewed" and page.meta["status"] == "reviewed"
    assert "ai_created" not in page.meta and "auto_sha" not in page.meta
    assert (project.wiki / path).is_file()


# --- an answer -----------------------------------------------------------------------------------------------------

def test_an_answer_is_a_confirmed_note_at_once_with_its_blocks_and_pictures(project):
    cid = fx.make(project)
    with client(project) as c:
        made = c.post(f"{CHATS}/{cid}/entries/e1/wiki-note", json={}, headers=POST)
        assert made.status_code == 200, made.text
        got = made.json()
        entry = next(e for e in c.get(f"{CHATS}/{cid}").json()["entries"] if e["id"] == "e1")
        listed = c.get("/api/projects/shop/wiki").json()
    assert got["already"] is False and got["kind"] == "answer" and got["folder"] == "노트/대화" and got["cut"] is None
    assert_final(project, got["path"])
    assert any(p["path"] == got["path"] for p in listed["pages"])  # the sidebar's list has it now
    assert entry["wiki_sent"]["path"] == got["path"] and not entry.get("wiki_notes")
    page = page_of(project, got["path"])
    assert page.meta["from_chat"] == cid and page.meta["from_entry"] == "e1" and page.meta["from_kind"] == "answer"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", page.meta["created"])
    text = page.raw.decode("utf-8")
    assert "> 대화에서 만든 노트 · 대화 ‘모든 블록 <시험>’" in text
    assert wiki.detail(project, got["path"])["from_chat"] == cid  # the page head's way back to the chat
    name = re.search(r"!\[질문과 함께 보낸 사진\]\(\.\./\.\./assets/([0-9a-f]{20}\.png)\)", text)[1]
    assert (project.wiki / "assets" / name).read_bytes() == fx.png()  # the picture is kept as an asset
    assert "```chart" in text and "| 지역 | 매출 |" in text
    assert not aijobs.journal_all(project)  # the page is on the disk: nothing left to finish


def test_a_second_press_opens_the_note_and_again_makes_a_numbered_one(project):
    cid = fx.make(project)
    with client(project) as c:
        first = c.post(f"{CHATS}/{cid}/entries/e2/wiki-note", json={}, headers=POST).json()
        second = c.post(f"{CHATS}/{cid}/entries/e2/wiki-note", json={}, headers=POST).json()
        again = c.post(f"{CHATS}/{cid}/entries/e2/wiki-note", json={"again": True}, headers=POST).json()
    assert second["already"] is True and second["path"] == first["path"]
    assert again["already"] is False and again["path"] != first["path"] and again["title"] == f"{first['title']} (2)"
    assert len([p for p in wiki.pages(project) if p.meta.get("from_entry") == "e2"]) == 2


def test_open_only_follows_a_moved_answer_and_never_saves_or_opens_a_replacement(project):
    cid = fx.make(project)
    url = f"{CHATS}/{cid}/entries/e2/wiki-note"
    with client(project) as c:
        def lookup():
            result = c.post(url, json={"lookup_only": True}, headers=POST)
            assert result.status_code == 200, result.text
            return result.json()["found"]

        assert lookup() is None
        first = c.post(url, json={}, headers=POST).json()
        archive = wiki_fs.new_folder(project, "", "보관")
        moved = wiki_fs.move(project, first["path"], "page", archive)["path"]
        renamed = wiki_fs.rename(project, moved, "page", "다른 제목")["path"]
        assert wiki_fs.new_note(project, first["folder"], first["title"]) == first["path"]
        assert lookup() == {"path": renamed, "title": "다른 제목"}
        normal = c.post(url, json={}, headers=POST).json()
        assert normal["already"] and normal["path"] == renamed
        assert len([p for p in wiki.pages(project) if p.meta.get("from_entry") == "e2"]) == 1
        copy = wiki_fs.duplicate(project, renamed)
        assert "send_id" not in wiki.find(project, copy).meta
        trash = wiki_fs.delete(project, renamed, "page")
        assert lookup() is None
        assert [p.rel for p in wiki.pages(project) if p.meta.get("from_entry") == "e2"] == [copy]
        assert wiki_fs.restore(project, trash) == renamed
        assert lookup()["path"] == renamed


def test_legacy_saved_note_is_checked_by_chat_and_entry_after_a_move(project):
    original = wiki_fs.new_page(project, "자료", "원본", "이전 버전", {"from_chat": "chat", "from_entry": "old"})
    archive = wiki_fs.new_folder(project, "", "보관")
    moved = wiki_fs.move(project, original, "page", archive)["path"]
    assert wiki_fs.new_note(project, "자료", "원본") == original
    entry = {"id": "old", "wiki_sent": {"path": original}}
    assert wiki_send.existing(project, "chat", entry)["path"] == moved
    assert wiki_send.existing(project, "other", entry) is None
    assert wiki_send.existing(project, "chat", {**entry, "id": "other"}) is None


def test_moved_explicit_second_save_is_the_one_that_opens(project):
    cid = fx.make(project)
    url = f"{CHATS}/{cid}/entries/e2/wiki-note"
    with client(project) as c:
        first = c.post(url, json={}, headers=POST).json()
        second = c.post(url, json={"again": True}, headers=POST).json()
        assert first["path"] != second["path"]
        archive = wiki_fs.new_folder(project, "", "후속")
        moved = wiki_fs.move(project, second["path"], "page", archive)["path"]
        assert c.post(url, json={"lookup_only": True}, headers=POST).json()["found"]["path"] == moved
        assert c.post(url, json={}, headers=POST).json()["path"] == moved
        assert len([p for p in wiki.pages(project) if p.meta.get("from_entry") == "e2"]) == 2


def test_a_note_not_remembered_on_the_entry_is_found_by_its_front_matter(project):
    cid = fx.make(project)
    store = chats.ChatStore(project)
    entry = next(e for e in store.entries(cid) if e["id"] == "e3")
    made = wiki_send.save(project, store, cid, entry, project_id="shop")
    assert "wiki_sent" not in entry  # as after a crash before the entry was told
    assert wiki_send.save(project, store, cid, entry, project_id="shop")["already"] is True
    assert made["already"] is False


def test_titles_that_are_taken_get_a_number(project):
    cid = fx.make(project)
    wiki_fs.new_page(project, "", "총 매출은", "직접 쓴 글")
    with client(project) as c:
        got = c.post(f"{CHATS}/{cid}/entries/e4/wiki-note", json={}, headers=POST).json()
    assert got["title"] == "총 매출은 (2)"
    assert_final(project, got["path"])


def test_a_chosen_folder_is_used_and_remembered_and_a_missing_one_falls_back(project):
    cid = fx.make(project)
    wiki_fs.make_folders(project, "영업")
    with client(project) as c:
        chosen = c.post(f"{CHATS}/{cid}/entries/e2/wiki-note", json={"folder": "영업"}, headers=POST).json()
        settings = c.get("/api/projects/shop/wiki/send-settings").json()
        gone = c.post(f"{CHATS}/{cid}/entries/e3/wiki-note", json={"folder": "없는/폴더"}, headers=POST).json()
        bad = c.post(f"{CHATS}/{cid}/entries/e3/wiki-note", json={"folder": 5}, headers=POST)
    assert chosen["folder"] == "영업" and settings["folders"]["answer"] == "영업"
    assert gone["folder"] == "노트/대화"  # the folder is not there: the default, made, never a lost note
    assert bad.status_code == 400


def test_a_text_over_the_note_limit_is_cut_with_a_notice(project, monkeypatch):
    monkeypatch.setattr(wiki_limits, "most_chars", lambda: 12_000)
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "긴 답")["id"]
    store.append(cid, {"id": "e1", "question": "긴 답", "text": "\n".join(f"{n}번째 줄입니다." for n in range(4000))})
    with client(project) as c:
        got = c.post(f"{CHATS}/{cid}/entries/e1/wiki-note", json={}, headers=POST).json()
    assert got["cut"] and got["cut"]["left"] > 0
    text = page_of(project, got["path"]).raw.decode("utf-8")
    assert "노트 크기 한도" in text and f"{got['cut']['left']:,}자" in text  # said in the note, never silent
    assert "3999번째 줄" not in text and len(text) < 12_000


def test_secrets_are_masked_as_in_exports(project):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "비밀")["id"]
    store.append(cid, {"id": "e1", "question": "password = hunter2hunter2", "text": "주민번호 900101-1234567 입니다."})
    got = wiki_send.save(project, store, cid, store.entries(cid)[0], project_id="shop")
    text = page_of(project, got["path"]).raw.decode("utf-8")
    assert "hunter2hunter2" not in text and "1234567" not in text


# --- journal first, and a crash between journal and page ------------------------------------------------------------

def test_the_journal_is_written_before_the_page(project, monkeypatch):
    cid = fx.make(project)
    store = chats.ChatStore(project)
    seen = []
    real = aijobs.write_note

    def spy(where, record):
        seen.append(([r["id"] for r in aijobs.journal_all(where)], record["id"],
                     [p.rel for p in wiki.pages(where) if p.meta.get("from_entry") == "e2"]))
        return real(where, record)
    monkeypatch.setattr(aijobs, "write_note", spy)
    wiki_send.save(project, store, cid, store.entries(cid)[1], project_id="shop")
    journal, record, pages = seen[0]
    assert record in journal and pages == []  # the record was on the disk before the page was


def test_a_crash_between_journal_and_page_is_finished_on_the_next_start(project, monkeypatch):
    cid = fx.make(project)
    store = chats.ChatStore(project)

    def crash(where, record):
        raise SystemExit("전원이 나갔다")
    monkeypatch.setattr(aijobs, "write_note", crash)
    with pytest.raises(SystemExit):
        wiki_send.save(project, store, cid, store.entries(cid)[1], project_id="shop")
    monkeypatch.undo()
    assert len(aijobs.journal_all(project)) == 1 and not [p for p in wiki.pages(project) if p.meta.get("from_chat")]

    class Hub:
        ai_jobs: dict = {}
    hub = Hub()
    hub.ai_jobs = {}
    assert aijobs.restore(None, project, hub) == 1
    found = [p for p in wiki.pages(project) if p.meta.get("from_entry") == "e2"]
    assert len(found) == 1 and found[0].status == "reviewed" and found[0].meta["from_kind"] == "answer"
    assert found[0].rel.startswith("노트/대화/")
    # the entry finds it: a press now opens it instead of making a second one
    assert wiki_send.save(project, store, cid, store.entries(cid)[1], project_id="shop")["already"] is True


# --- a deep research report --------------------------------------------------------------------------------------

def test_a_research_report_is_a_confirmed_note_with_its_sources(project):
    cid, eid, rid = seed_research(project)
    with client(project) as c:
        got = c.post(f"{RESEARCH}/{rid}/wiki", json={}, headers=POST)
        assert got.status_code == 200, got.text
        got = got.json()
        entry = c.get(f"{CHATS}/{cid}").json()["entries"][-1]
        twice = c.post(f"{CHATS}/{cid}/entries/{eid}/wiki-note", json={}, headers=POST).json()
    assert got["kind"] == "research" and got["folder"] == "노트/딥리서치" and got["title"] == "환불 정책과 매출의 관계"
    assert_final(project, got["path"])
    assert entry["wiki_sent"]["path"] == got["path"] and not entry.get("wiki_notes")
    assert twice["already"] is True and twice["path"] == got["path"]  # the entry's own button finds the same note
    page = page_of(project, got["path"])
    assert page.meta["from_research"] == rid and page.meta["from_kind"] == "research"
    text = page.raw.decode("utf-8")
    body = text.split("---\n", 2)[2]
    assert body.startswith("# 환불 정책과 매출의 관계\n\n> 대화에서 만든 노트")
    assert body.count("# 환불 정책과 매출의 관계") == 1  # the report's title is the note's, not twice
    assert body.index("## 한눈에 보기") < body.index("## 매출 흐름") < body.index("## 출처 목록") < body.index("## 출처\n")
    assert "- **S1** [환불 규정 (개정)](https://example.com/refund)" in text and "“환불 기간은 30일로 늘었다”" in text
    assert "- **S2** 매출 보고서 · docs/sales.md" in text
    assert "```mermaid" in text and text.count("```chart") == 2  # the report's own chart and the entry's
    assert "1234567" not in text and "(가린 값)" in text  # masked as answers and exports are
    assert "**질문:**" not in text  # the report's own first line says what was asked


def test_a_report_without_its_chat_entry_is_sent_from_the_research_folder(project):
    cid, eid, rid = seed_research(project)
    made = research.Store(project, rid)
    state = made.state()
    state["entry"] = None
    made.save_state(state)
    with client(project) as c:
        got = c.post(f"{RESEARCH}/{rid}/wiki", json={}, headers=POST).json()
        twice = c.post(f"{RESEARCH}/{rid}/wiki", json={}, headers=POST).json()
    assert_final(project, got["path"])
    assert twice["already"] is True and research.Store(project, rid).state()["wiki_sent"]["path"] == got["path"]
    archive = wiki_fs.new_folder(project, "", "보관")
    moved = wiki_fs.move(project, got["path"], "page", archive)["path"]
    with client(project) as c:
        result = c.post(f"{RESEARCH}/{rid}/wiki", json={"lookup_only": True}, headers=POST)
        assert result.json()["found"]["path"] == moved


def test_a_research_without_a_report_is_refused_and_nothing_is_written(project):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "진행 중")["id"]
    made = research.new_store(project, cid, "아직 조사 중")
    with client(project) as c:
        got = c.post(f"{RESEARCH}/{made.id}/wiki", json={}, headers=POST)
    assert got.status_code == 409 and got.json()["code"] == "not_ready"
    assert not [p for p in wiki.pages(project) if p.meta.get("from_chat")]


def test_no_send_path_leaves_a_draft_or_a_proposal(project):
    """Every way 위키에 보내기 writes (answer, report, report alone, again, recovery) gives a confirmed page."""
    cid = fx.make(project)
    rcid, reid, rid = seed_research(project)
    with client(project) as c:
        paths = [c.post(f"{CHATS}/{cid}/entries/{e}/wiki-note", json={}, headers=POST).json()["path"]
                 for e in ("e1", "e2", "e3", "e4")]
        paths.append(c.post(f"{CHATS}/{cid}/entries/e1/wiki-note", json={"again": True}, headers=POST).json()["path"])
        paths.append(c.post(f"{RESEARCH}/{rid}/wiki", json={}, headers=POST).json()["path"])
        entries = c.get(f"{CHATS}/{cid}").json()["entries"] + c.get(f"{CHATS}/{rcid}").json()["entries"]
    for path in paths:
        assert_final(project, path)
    assert not any(e.get("wiki_notes") for e in entries)  # no pending proposal under any answer
    sent = [p for p in wiki.pages(project) if p.meta.get("from_chat")]
    assert len(sent) == len(paths) and all(p.status == "reviewed" for p in sent)


def test_settings_round_trip_and_refuse_nonsense(project):
    with client(project) as c:
        url = "/api/projects/shop/wiki/send-settings"
        first = c.get(url).json()
        assert first == {"folders": {"answer": "노트/대화", "research": "노트/딥리서치"}, "auto_research": False,
                         "auto_folder": None}
        assert c.put(url, json={"auto_research": "네"}, headers=POST).status_code == 400
        put = c.put(url, json={"auto_research": True, "auto_folder": " 보고서 / 딥 ",
                               "folders": {"research": "연구"}}, headers=POST).json()
    assert put["auto_research"] is True and put["auto_folder"] == "보고서/딥" and put["folders"]["research"] == "연구"
    assert json.loads((project.local / wiki_send.SETTINGS).read_text(encoding="utf-8"))["version"] == 1
