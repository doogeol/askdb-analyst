"""노트 대화 through the web server (design-note-chat §13, tests 10-16): the routes, the block a question carries,
the scope a conversation keeps. The API connection is a fake that records every request."""
import asyncio
import contextlib
import json
import re
import shutil
import time
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import pytest
from starlette.testclient import TestClient

from askdb import agent, note_chat, sources, web, wiki
from askdb.config import Project
from askdb.model import build_warehouse
from conftest import Streams

SHOP = Path(__file__).parent.parent / "examples" / "shop"
PORT, TOKEN = 8765, "test-token"
BASE = f"http://127.0.0.1:{PORT}"
CHATS, NOTES = "/api/projects/{}/chats", "/api/projects/{}/note-chats"
NOTE = "노트/설치 안내.md"
OPEN = "# 설치 안내\n\n설치 전에 점검합니다.\n\n## 설치\n\n먼저 설치합니다.\n\n## 점검\n\n나중에 점검합니다.\n"


def put(project, rel, body, title=None):
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    wiki.write_file(path, f"---\ntitle: {title or Path(rel).stem}\nstatus: draft\n---\n{body}")


def make_wiki(project):
    put(project, NOTE, OPEN)
    put(project, "운영/점검.md", "# 점검 절차\n\n매일 아침 서버를 점검합니다.\n")
    put(project, "운영/배포/릴리즈.md", "# 릴리즈\n\n금요일에는 배포하지 않습니다.\n")
    put(project, "노트/메모.md", "# 메모\n\n점검과 배포 이야기는 여기 없습니다. 점심 메뉴만 있습니다.\n")


@pytest.fixture
def empty(tmp_path):
    """A project with a wiki and no warehouse."""
    ws = tmp_path / "ws"
    project = Project(ws / "empty")
    project.init()
    make_wiki(project)
    return ws


@pytest.fixture
def shop(tmp_path):
    """A project with data, a synced warehouse and the same wiki."""
    shutil.copytree(SHOP / "data", tmp_path / "data")
    ws = tmp_path / "ws"
    project = Project(ws / "shop")
    project.init()
    sources.add(project, str(tmp_path / "data"), "shop")
    make_wiki(project)
    build_warehouse(project, pull=False, strict=False, progress=lambda *a: None)
    return ws


@contextlib.contextmanager
def client(workspace):
    with TestClient(web.create_app(workspace, PORT, TOKEN), base_url=BASE, follow_redirects=False) as c:
        c.cookies.set(f"askdb_{PORT}", TOKEN)
        yield c


def post(c, path, data=None, method="POST"):
    return c.request(method, path, json=data if data is not None else {}, headers={"Origin": BASE})


def answered(c, base, cid):
    for _ in range(600):
        found = c.get(f"{base}/{cid}").json()
        if found["running"] is None:
            return found
        time.sleep(0.05)
    raise AssertionError("no answer")


@pytest.fixture
def model(monkeypatch):
    """The API connection: a request without tools gets `.say["text"]`, one with tools a `report` call."""
    seen, say = [], {"text": "답입니다. 설치는 [§2] 에 있습니다.", "delay": 0}

    class Messages(Streams):
        async def create(self, **kwargs):
            seen.append({**kwargs, "messages": json.loads(json.dumps(kwargs["messages"], default=str))})
            if say["delay"]:
                await asyncio.sleep(say["delay"])
            usage = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
            if "tools" not in kwargs:
                return NS(content=[NS(type="text", text=say["text"])], stop_reason="end_turn", usage=usage)
            return NS(content=[NS(type="tool_use", id="r", name="report", input={"answer": "자료 답"})],
                      stop_reason="tool_use", usage=usage)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    return NS(seen=seen, say=say)


def made(c, project, path=NOTE, **extra):
    reply = post(c, NOTES.format(project), {"path": path, **extra})
    assert reply.status_code == 201, reply.text
    return reply.json()["node"]["id"]


def ask(c, project, cid, question, note=None, **extra):
    body = {"question": question, **({"note": note} if note is not None else {}), **extra}
    return post(c, f"{CHATS.format(project)}/{cid}/ask", body)


def sent_text(model):
    """The user message of the last request."""
    return model.seen[-1]["messages"][-1]["content"]


def nonce_of(text):
    return re.search(r"\[노트 자료 ([0-9a-f]{8})\]", text)[1]


def block_of(text):
    """The note block inside a user message (other rules of the answer may stand before it)."""
    return text[text.index("[노트 자료 "):text.rindex("\n\n질문: ")]


# --- 10. creating, listing --------------------------------------------------------------------------------------------

def test_a_note_conversation_is_made_listed_and_limited(empty, monkeypatch):
    with client(empty) as c:
        reply = post(c, NOTES.format("empty"), {"path": NOTE})
        assert reply.status_code == 201
        node = reply.json()["node"]
        assert (node["mode"], node["title"], node["note"]) == ("plain", "노트: 설치 안내", {"path": NOTE, "title": "설치 안내"})
        assert node["titled"] is True and reply.json()["scope"]["label"] == "노트 1"
        assert "note_scope" not in node            # no scope chosen: it is the note alone
        listed = c.get(CHATS.format("empty")).json()["nodes"]
        assert [n["note"]["path"] for n in listed if n.get("note")] == [NOTE]
        shown = c.get(NOTES.format("empty"), params={"path": NOTE}).json()
        assert [x["id"] for x in shown["chats"]] == [node["id"]] and shown["chats"][0]["running"] is False
        assert shown["chats"][0]["scope"]["pages"] == 1
        assert shown["limits"] == {"note": 60000, "other": 8000, "whole": 12, "found": 12, "selection": 8000,
                                   "per_note": 20, "scope_notes": 200, "scope_folders": 50}
        missing = post(c, NOTES.format("empty"), {"path": "노트/없음.md"})
        assert (missing.status_code, missing.json()["code"]) == (404, "not_found")
        assert c.get(NOTES.format("empty"), params={"path": "노트/없음.md"}).status_code == 404
        assert post(c, NOTES.format("empty"), {"path": 3}).status_code == 400
        monkeypatch.setattr(note_chat, "MAX_PER_NOTE", 2)
        made(c, "empty")
        full = post(c, NOTES.format("empty"), {"path": NOTE})
        assert (full.status_code, full.json()["code"]) == (409, "limit")
        assert len(c.get(NOTES.format("empty"), params={"path": NOTE}).json()["chats"]) == 2


def test_an_automatic_title_follows_the_title_of_the_note_when_listed(empty):
    with client(empty) as c:
        cid = made(c, "empty")
        put(Project(empty / "empty"), NOTE, OPEN, title="새 이름")
        shown = c.get(NOTES.format("empty"), params={"path": NOTE}).json()["chats"]
        assert shown[0]["title"] == "노트: 새 이름"
        post(c, f"{CHATS.format('empty')}/{cid}", {"title": "내가 붙인 이름"}, method="PATCH")
        put(Project(empty / "empty"), NOTE, OPEN, title="또 바뀜")
        assert c.get(NOTES.format("empty"), params={"path": NOTE}).json()["chats"][0]["title"] == "내가 붙인 이름"


# --- 11. asking about the open note -------------------------------------------------------------------------------------

def test_a_question_about_the_note_is_plain_and_carries_the_block(empty, model):
    with client(empty) as c:
        cid = made(c, "empty")
        reply = ask(c, "empty", cid, "설치는 어떻게 하나요?", {"path": NOTE})
        assert reply.status_code == 202, reply.text
        shown = answered(c, CHATS.format("empty"), cid)
        entry = shown["entries"][-1]
        request = model.seen[-1]
        assert "tools" not in request and request["system"] == agent.PLAIN_SYSTEM
        text = sent_text(model)
        assert "[노트 자료 " in text and text.endswith("\n\n질문: 설치는 어떻게 하나요?")
        assert "설치 전에 점검합니다." in text and "저장 안 된 글 포함" not in text
        note = entry["note"]
        assert entry["mode"] == "plain" and entry["error"] is None and note["unsaved"] is False and note["path"] == NOTE
        assert [r["heading"] for r in note["refs"]] == ["설치 안내", "설치", "점검"] and note["refs"][1]["k"] == 2
        assert note["sources"][0]["role"] == "note" and note["scope"]["label"] == "노트 1" and note["lookup"] is None
        assert entry["note_cited"] == [2]
        assert OPEN not in json.dumps(note, ensure_ascii=False) and all(len(r["quote"]) <= 120 for r in note["refs"])  # no note text kept
        # the unsaved words of the editor go instead of the file's
        model.say["text"] = "고친 글을 봤습니다 [§1] [§9]."
        reply = ask(c, "empty", cid, "고친 글은?", {"path": NOTE, "text": "# 설치 안내\n\n에디터에서 고치는 중입니다.\n"})
        assert reply.status_code == 202
        entry = answered(c, CHATS.format("empty"), cid)["entries"][-1]
        text = sent_text(model)
        assert entry["note"]["unsaved"] is True and "저장 안 된 글 포함" in text and "에디터에서 고치는 중입니다." in text
        assert "설치 전에 점검합니다." not in text.split("질문:")[0].split("저장 안 된 글 포함")[1]
        assert entry["note_cited"] == [1]      # [§9] is no ref of this question


# --- 12. the preview is what is sent ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("unsaved", [False, True])
def test_the_preview_is_what_the_question_sends(empty, model, unsaved):
    note = {"path": NOTE, "selection": {"text": "먼저 설치합니다.", "from": 5, "to": 5}}
    if unsaved:
        note["text"] = OPEN.replace("먼저 설치합니다.", "먼저 고쳐서 설치합니다.")
    with client(empty) as c:
        cid = made(c, "empty")
        shown = post(c, NOTES.format("empty") + "/preview", {"cid": cid, "question": "무엇을 하죠?", "note": note})
        assert shown.status_code == 200, shown.text
        preview = shown.json()
        assert ask(c, "empty", cid, "무엇을 하죠?", note).status_code == 202
        entry = answered(c, CHATS.format("empty"), cid)["entries"][-1]["note"]
        sent = block_of(sent_text(model))
        assert sent.replace(nonce_of(sent), "N") == preview["block"].replace(nonce_of(preview["block"]), "N")
        assert preview["chars"] == len(preview["block"]) and preview["unsaved"] is unsaved
        for key in ("sources", "refs", "notices", "selection", "scope"):
            assert preview[key] == entry[key]
        assert preview["selection"]["lines"] == "5-5" and preview["summary"]["pages"] == 1
        assert ("저장 안 된 글 포함" in preview["block"]) is unsaved


def test_a_preview_of_a_conversation_that_is_not_made_yet(empty):
    with client(empty) as c:
        reply = post(c, NOTES.format("empty") + "/preview", {"cid": None, "question": "", "note": {"path": NOTE},
                                                             "scope": note_chat.preset("tree", NOTE)})
        assert reply.status_code == 200 and reply.json()["scope"]["folders"] == 1
        assert [s["path"] for s in reply.json()["sources"] if s["role"] == "search"] == ["노트/메모.md"]
        assert reply.json()["notices"] == ["질문을 보내면 폴더에서 맞는 부분을 찾아 보냅니다."]
        assert post(c, NOTES.format("empty") + "/preview", {"cid": None, "question": "x"}).status_code == 400
        assert post(c, NOTES.format("empty") + "/preview", {"cid": "x"}).status_code == 404
        assert c.get(CHATS.format("empty")).json()["nodes"] == []     # nothing was made


# --- 13. the scope -------------------------------------------------------------------------------------------------------------

def test_the_scope_is_put_kept_and_counted(empty):
    with client(empty) as c:
        cid = made(c, "empty")
        base = f"{NOTES.format('empty')}/{cid}/scope"
        full = {"preset": "custom", "notes": [NOTE, "노트/메모.md"], "folders": [{"path": "운영", "deep": True}],
                "linked": False, "data": False}
        reply = post(c, base, {"scope": full}, method="PUT")
        assert reply.status_code == 200, reply.text
        assert reply.json()["scope"]["label"] == "노트 2 · 폴더 1" and reply.json()["node"]["note_scope"]["notes"] == [NOTE, "노트/메모.md"]
        for name in ("note", "folder", "tree", "wiki"):
            node = post(c, base, {"preset": name}, method="PUT").json()["node"]
            assert node["note_scope"]["preset"] == name and node["note_scope"]["notes"] == [NOTE]
        assert post(c, base, {"preset": "custom"}, method="PUT").status_code == 400
        assert post(c, base, {"scope": {"notes": ["../x.md"]}}, method="PUT").status_code == 400
        assert post(c, base, {}, method="PUT").status_code == 400
        post(c, base, {"scope": full}, method="PUT")
        counted = post(c, NOTES.format("empty") + "/scope/summary", {"scope": {**full, "notes": [NOTE]}, "path": NOTE})
        assert counted.status_code == 200 and counted.json()["notes"] == 1 and counted.json()["pages"] == 3
        assert post(c, NOTES.format("empty") + "/scope/summary", {"scope": "x"}).status_code == 400
        assert post(c, NOTES.format("empty") + "/scope/summary", {"scope": full, "path": "없음.md"}).status_code == 404
        assert c.get(CHATS.format("empty")).json()["nodes"][0]["note_scope"]["notes"] == [NOTE, "노트/메모.md"]  # not changed by counting
    with client(empty) as c:   # a new app on the same folder
        node = c.get(CHATS.format("empty")).json()["nodes"][0]
        assert node["note_scope"]["folders"] == [{"path": "운영", "deep": True}] and node["note_scope"]["notes"] == [NOTE, "노트/메모.md"]


def test_the_scope_of_a_data_chat_or_a_running_answer_is_refused(empty, model):
    with client(empty) as c:
        data = post(c, CHATS.format("empty"), {"type": "chat", "parent": None, "mode": "data"}).json()["node"]["id"]
        reply = post(c, f"{NOTES.format('empty')}/{data}/scope", {"preset": "wiki"}, method="PUT")
        assert (reply.status_code, reply.json()["code"]) == (409, "not_plain")
        cid = made(c, "empty")
        model.say["delay"] = 1.0
        assert ask(c, "empty", cid, "느린 질문", {"path": NOTE}).status_code == 202
        busy = post(c, f"{NOTES.format('empty')}/{cid}/scope", {"preset": "wiki"}, method="PUT")
        assert (busy.status_code, busy.json()["code"]) == (409, "busy")
        model.say["delay"] = 0
        answered(c, CHATS.format("empty"), cid)
        assert post(c, f"{NOTES.format('empty')}/c{'0' * 10}/scope", {"preset": "wiki"}, method="PUT").status_code == 404


def test_a_folder_scope_is_a_plain_request_with_passages_of_that_folder_only(shop, model):
    with client(shop) as c:
        cid = made(c, "shop")
        post(c, f"{NOTES.format('shop')}/{cid}/scope",
             {"scope": {"notes": [NOTE], "folders": [{"path": "운영", "deep": True}]}}, method="PUT")
        assert ask(c, "shop", cid, "서버 점검과 배포는 어떻게 하나요?", {"path": NOTE}).status_code == 202
        entry = answered(c, CHATS.format("shop"), cid)["entries"][-1]
        assert "tools" not in model.seen[-1] and entry["mode"] == "plain" and "lookup" not in entry
        text = sent_text(model)
        assert "매일 아침 서버를 점검합니다." in text and "금요일에는 배포하지 않습니다." in text
        assert "점심 메뉴만 있습니다" not in text                     # 노트/메모.md is not in the scope
        found = [s for s in entry["note"]["sources"] if s["role"] == "search"]
        assert {s["path"] for s in found} == {"운영/점검.md", "운영/배포/릴리즈.md"}
        assert any("맞는 부분" in n for n in entry["note"]["notices"])


def test_data_in_the_scope_is_the_data_path(shop, model):
    with client(shop) as c:
        cid = made(c, "shop")
        scope = f"{NOTES.format('shop')}/{cid}/scope"
        post(c, scope, {"scope": {"notes": [NOTE], "data": True}}, method="PUT")
        assert ask(c, "shop", cid, "주문 수는?", {"path": NOTE}).status_code == 202
        entry = answered(c, CHATS.format("shop"), cid)["entries"][-1]
        assert entry["lookup"] == "all" and "tools" in model.seen[-1] and entry["text"] == "자료 답"
        assert "설치 전에 점검합니다." in json.dumps(model.seen[-1]["messages"], ensure_ascii=False)   # the note is still in front
        assert agent.PLAIN_LOOKUP_NOTE in json.dumps(model.seen[-1]["messages"], ensure_ascii=False)
        post(c, scope, {"scope": {"notes": [NOTE], "data": ["s:shop"]}}, method="PUT")
        assert ask(c, "shop", cid, "주문 수는?", {"path": NOTE}).status_code == 202
        entry = answered(c, CHATS.format("shop"), cid)["entries"][-1]
        assert (entry["lookup"], entry["scope"], entry["note"]["lookup"]) == ("picked", ["shop"], "picked")


def test_data_without_a_warehouse_is_refused(empty, model):
    with client(empty) as c:
        cid = made(c, "empty")
        post(c, f"{NOTES.format('empty')}/{cid}/scope", {"scope": {"notes": [NOTE], "data": True}}, method="PUT")
        reply = ask(c, "empty", cid, "주문 수는?", {"path": NOTE})
        assert (reply.status_code, reply.json()["code"], reply.json()["error"]) == (409, "no_warehouse", "먼저 동기화하세요.")
        assert not model.seen


# --- 13a, 13b ------------------------------------------------------------------------------------------------------------------

def test_a_scope_changed_in_the_middle_marks_each_exchange_with_its_own(shop, model):
    with client(shop) as c:
        cid = made(c, "shop")
        base = CHATS.format("shop")
        assert ask(c, "shop", cid, "첫 질문", {"path": NOTE}).status_code == 202
        first = answered(c, base, cid)["entries"][-1]
        post(c, f"{NOTES.format('shop')}/{cid}/scope", {"scope": {"notes": [NOTE, "노트/메모.md"]}}, method="PUT")
        assert ask(c, "shop", cid, "둘째 질문", {"path": NOTE}).status_code == 202
        entries = answered(c, base, cid)["entries"]
        assert entries[0] == first                                        # the first exchange is as it was
        assert entries[0]["note"]["scope"]["key"] != entries[1]["note"]["scope"]["key"]
        assert [s["path"] for s in entries[0]["note"]["sources"]] == [NOTE]
        assert [s["path"] for s in entries[1]["note"]["sources"]] == [NOTE, "노트/메모.md"]


def test_a_wiki_conversation_and_an_ordinary_one_with_a_scope_have_no_open_note(shop, model):
    with client(shop) as c:
        reply = post(c, NOTES.format("shop"), {"path": None})
        node = reply.json()["node"]
        assert reply.status_code == 201 and node["title"] == "위키 대화" and "note" not in node
        assert node["note_scope"]["preset"] == "wiki" and node["mode"] == "plain"
        listed = c.get(NOTES.format("shop")).json()["chats"]
        assert [x["id"] for x in listed] == [node["id"]]
        assert ask(c, "shop", node["id"], "점검은 언제 하나요?").status_code == 202
        entry = answered(c, CHATS.format("shop"), node["id"])["entries"][-1]
        assert "tools" not in model.seen[-1] and entry["note"]["path"] is None and entry["note"]["unsaved"] is False
        assert "매일 아침 서버를 점검합니다." in sent_text(model) and {r["path"] for r in entry["note"]["refs"]} >= {"운영/점검.md"}
        # an ordinary 일반 대화 given a scope
        plain = post(c, CHATS.format("shop"), {"type": "chat", "parent": None, "mode": "plain"}).json()["node"]["id"]
        assert ask(c, "shop", plain, "안녕?").status_code == 202
        answered(c, CHATS.format("shop"), plain)
        assert "[노트 자료" not in sent_text(model) and sent_text(model).endswith("질문: 안녕?")
        put_ = post(c, f"{NOTES.format('shop')}/{plain}/scope", {"scope": {"notes": ["노트/메모.md"]}}, method="PUT")
        assert put_.status_code == 200
        assert ask(c, "shop", plain, "무슨 메모가 있나요?").status_code == 202
        entry = answered(c, CHATS.format("shop"), plain)["entries"][-1]
        assert "점심 메뉴만 있습니다" in sent_text(model) and entry["note"]["path"] is None
        # the last member leaves a conversation about the wiki: it is told so
        node2 = post(c, NOTES.format("shop"), {"path": None, "scope": {"notes": ["노트/메모.md"]}}).json()["node"]["id"]
        c.app.state.hubs["shop"].store.update(node2, note_scope={"preset": "custom", "notes": [], "folders": [], "linked": False, "data": False})
        refused = ask(c, "shop", node2, "무엇이 있죠?")
        assert (refused.status_code, refused.json()["code"], refused.json()["error"]) == (409, "empty_scope", note_chat.EMPTY_SCOPE)


# --- 14, 15 ----------------------------------------------------------------------------------------------------------------------------

def test_asked_from_the_chat_screen_the_saved_text_goes(empty, model):
    with client(empty) as c:
        cid = made(c, "empty")
        assert ask(c, "empty", cid, "대화 화면에서 묻습니다").status_code == 202
        entry = answered(c, CHATS.format("empty"), cid)["entries"][-1]
        assert "설치 전에 점검합니다." in sent_text(model) and entry["note"]["path"] == NOTE and entry["note"]["unsaved"] is False
        # the note is gone from the disk: the question is answered without it, and the entry says so
        (Project(empty / "empty").wiki / NOTE).unlink()
        assert ask(c, "empty", cid, "없어졌나요?").status_code == 202
        entry = answered(c, CHATS.format("empty"), cid)["entries"][-1]
        assert entry["note"]["gone"] is True and GONE in entry["note"]["notices"] and "tools" not in model.seen[-1]
        assert "설치 전에" not in sent_text(model) and "[노트 자료" not in sent_text(model)
        # asked from the sidebar of a note that is not there: a refusal
        refused = ask(c, "empty", cid, "열린 노트?", {"path": NOTE})
        assert (refused.status_code, refused.json()["code"]) == (404, "not_found")


GONE = note_chat.GONE


def test_a_conversation_cut_loose_from_its_note_is_plain(empty, model):
    with client(empty) as c:
        cid = made(c, "empty")
        c.app.state.hubs["empty"].store.update(cid, note={"path": NOTE, "gone": True})
        assert ask(c, "empty", cid, "그냥 묻습니다").status_code == 202
        entry = answered(c, CHATS.format("empty"), cid)["entries"][-1]
        assert "note" not in entry and "[노트 자료" not in sent_text(model) and sent_text(model).endswith("질문: 그냥 묻습니다")


def test_refusals_of_ask_are_the_usual_ones(empty, model, monkeypatch):
    with client(empty) as c:
        cid = made(c, "empty")
        moved = ask(c, "empty", cid, "다른 노트?", {"path": "노트/다른.md"})
        assert (moved.status_code, moved.json()["code"], moved.json()["error"]) == (409, "note_moved", "노트가 옮겨졌습니다. 다시 여세요.")
        for bad in ({"path": 3}, {"unknown": 1}, "x", {"selection": {"text": "a", "from": 0, "to": 0}}):
            assert ask(c, "empty", cid, "?", bad).status_code == 400
        model.say["delay"] = 1.0
        assert ask(c, "empty", cid, "느린 질문", {"path": NOTE}).status_code == 202
        again = ask(c, "empty", cid, "또 질문", {"path": NOTE})
        assert (again.status_code, again.json()["code"]) == (409, "busy")
        model.say["delay"] = 0
        answered(c, CHATS.format("empty"), cid)
        monkeypatch.setattr(agent, "credentials_ready", lambda: False)
        not_ready = ask(c, "empty", cid, "준비 안 됨", {"path": NOTE})
        assert (not_ready.status_code, not_ready.json()["code"]) == (409, "ai_not_ready")


# --- 16. an ordinary chat is as it was -----------------------------------------------------------------------------------------------------

def test_an_ordinary_chat_sends_what_it_always_sent(empty, model, monkeypatch):
    with client(empty) as c:
        node = post(c, CHATS.format("empty"), {"type": "chat", "parent": None}).json()["node"]["id"]
        assert ask(c, "empty", node, "안녕?").status_code == 202
        entry = answered(c, CHATS.format("empty"), node)["entries"][-1]
        with_feature = model.seen[-1]
        assert "tools" not in with_feature and "[노트 자료" not in json.dumps(with_feature["messages"], ensure_ascii=False)
        assert "note" not in entry and "note_cited" not in entry
        # the same question with the feature taken out of `ask` sends the same request, byte for byte
        real = note_chat.for_ask
        monkeypatch.setattr(note_chat, "for_ask", lambda *args, **kwargs: None)
        other = post(c, CHATS.format("empty"), {"type": "chat", "parent": None}).json()["node"]["id"]
        assert ask(c, "empty", other, "안녕?").status_code == 202
        answered(c, CHATS.format("empty"), other)
        assert model.seen[-1] == with_feature
        # a note field on a chat without a note or a scope changes nothing either
        monkeypatch.setattr(note_chat, "for_ask", real)
        third = post(c, CHATS.format("empty"), {"type": "chat", "parent": None}).json()["node"]["id"]
        assert ask(c, "empty", third, "안녕?", {"path": NOTE}).status_code == 202
        answered(c, CHATS.format("empty"), third)
        assert model.seen[-1] == with_feature


# --- 17, 18 through the routes of the wiki -----------------------------------------------------------------------------------------------

def test_the_wiki_screens_rename_delete_and_restore_take_the_conversation_along(empty, model):
    wiki_base = "/api/projects/empty/wiki"
    with client(empty) as c:
        cid = made(c, "empty")
        post(c, f"{NOTES.format('empty')}/{cid}/scope", {"scope": {"notes": [NOTE, "운영/점검.md"]}}, method="PUT")
        assert ask(c, "empty", cid, "질문", {"path": NOTE}).status_code == 202
        answered(c, CHATS.format("empty"), cid)

        def shown():
            return next(n for n in c.get(CHATS.format("empty")).json()["nodes"] if n["id"] == cid)

        def sha(rel):
            return wiki.sha((empty / "empty" / "wiki" / rel).read_bytes())

        done = post(c, wiki_base + "/tree/move", {"path": "운영/점검.md", "type": "page", "to": "노트", "sha": sha("운영/점검.md")})
        assert done.status_code == 200, done.text
        assert shown()["note_scope"]["notes"] == [NOTE, "노트/점검.md"]
        moved = post(c, wiki_base + "/tree/move", {"path": NOTE, "type": "page", "to": "운영", "sha": sha(NOTE)})
        assert moved.status_code == 200 and shown()["note"]["path"] == "운영/설치 안내.md"
        assert c.get(NOTES.format("empty"), params={"path": "운영/설치 안내.md"}).json()["chats"][0]["id"] == cid
        # the next question from the sidebar of the moved note uses the new path
        assert ask(c, "empty", cid, "옮긴 뒤", {"path": "운영/설치 안내.md"}).status_code == 202
        assert answered(c, CHATS.format("empty"), cid)["entries"][-1]["note"]["path"] == "운영/설치 안내.md"
        old = ask(c, "empty", cid, "옛 경로", {"path": NOTE})
        assert (old.status_code, old.json()["code"]) == (409, "note_moved")
        deleted = post(c, wiki_base + "/tree/delete", {"path": "운영/설치 안내.md", "type": "page", "sha": sha("운영/설치 안내.md")})
        assert deleted.status_code == 200, deleted.text
        assert all(n["id"] != cid for n in c.get(CHATS.format("empty")).json()["nodes"])
        item = deleted.json()["id"] if "id" in deleted.json() else deleted.json()["item"]
        restored = post(c, f"{wiki_base}/trash/{item}/restore")
        assert restored.status_code == 200, restored.text
        assert shown()["note"]["path"] == "운영/설치 안내.md" and shown()["count"] == 2
