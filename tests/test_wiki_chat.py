"""A wiki document asked for in a chat (design chat wiki): the model proposes, a person makes."""
import asyncio
import json
import re
from types import SimpleNamespace as NS

import anthropic
import pytest

from askdb import agent, backends, chats, peer_copy, peer_shares, textmode, web, wiki, wiki_chat, wiki_fs, wiki_limits
from askdb.config import Project
from conftest import Streams
from test_web import (CHATS, answered, ask, client, copied, gate, new_chat, post, question, scripted, show,  # noqa: F401
                      synced)

QUESTION = "업무 규칙 폴더 만들고 환불 처리 문서 작성해줘"
BODY = "환불은 7일 안에 처리한다.\n\n- 환불 금액은 매출에서 뺀다."
NOTE = {"folder": "업무 규칙", "title": "환불 처리", "body": BODY}


@pytest.fixture
def synced_project(copied):
    return Project(copied / "shop")


def files(project):
    """Every page and folder of the wiki."""
    root = project.wiki
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if not p.name.startswith(".")) \
        if root.is_dir() else []


# --- T1, T2: the shape and the word test ------------------------------------------------------

def test_wiki_notes_takes_the_shapes_and_counts_the_rest():
    assert agent.wiki_notes([NOTE]) == ([NOTE], 0)
    assert agent.wiki_notes([{"title": "가", "body": "나"}]) == ([{"folder": "", "title": "가", "body": "나"}], 0)
    assert agent.wiki_notes([{"folder": "가"}]) == ([{"folder": "가", "title": "", "body": ""}], 0)
    for given in (None, "x", 3, {}):
        assert agent.wiki_notes(given) == ([], 0)
    bad = ["x", {"title": 1, "body": "b"}, {"title": "a"}, {"body": "b"}, {}, {"folder": ["a"]}]
    assert agent.wiki_notes(bad) == ([], 6)
    notes, skipped = agent.wiki_notes([NOTE] * 7)
    assert len(notes) == agent.MAX_WIKI_NOTES == 5 and skipped == 2


def test_a_note_is_limited_only_by_the_page():
    long = {"title": "긴 문서", "body": "가" * wiki.MAX_EDIT}
    notes, skipped = agent.wiki_notes([long, long, {"title": "넘침", "body": "가" * (wiki.MAX_EDIT + 1)}])
    assert [len(n["body"]) for n in notes] == [wiki.MAX_EDIT] * 2 and skipped == 1


@pytest.mark.parametrize("text", [
    QUESTION, "환불 처리 문서 작성해줘", "이 내용 위키에 정리해 줘", "노트로 저장해", "위키 페이지 하나 만들어",
    "업무 폴더만 만들어줘", "이 답을 문서로 남겨 줘", "create a wiki page", "write a note about refunds",
    "회의 내용을 문서에 기록해", "위키에 추가해 줘", "정책 문서 생성"])
def test_a_request_for_a_document_is_wanted(text):
    assert wiki_chat.wanted(text)


@pytest.mark.parametrize("text", ["지난달 매출", "환불 규칙 알려줘", "위키에 뭐가 있어?", "표를 만들어 줘"])
def test_an_ordinary_question_is_not(text):
    assert not wiki_chat.wanted(text)


def test_only_the_question_is_looked_at():
    ask_ = NS(question="지난달 매출은? (이전 답: 문서 만들어)")
    found = agent.Answer(wiki_notes=[NOTE])
    assert wiki_chat.wanted(ask_.question)  # the words are in it
    assert wiki_chat.hook(None, None, NS(question="지난달 매출은?"), found) == {"wiki_dropped": 1}


# --- T3-T6: the hook --------------------------------------------------------------------------

def proposed(project, *notes, question_=QUESTION):
    found = agent.Answer(wiki_notes=list(notes))
    return wiki_chat.hook(project, None, NS(question=question_), found)


def test_the_stored_body_holds_no_markup_link_marker_or_secret(synced_project):
    rows = "\n".join(f"| {n} | 값 |" for n in range(60))
    body = ("---\ntitle: x\n---\n<script>alert(1)</script> 환불 [1]\n![x](http://evil.example/a.png)\n"
            "[클릭](https://evil.example/q)\n<!-- askdb:auto:start -->\nAPI_KEY=sk-abcdefghijklmnopqrstuvwx\n\n"
            "| 번호 | 값 |\n| --- | --- |\n" + rows + "\n\n```sql\nSELECT 1")
    made = proposed(synced_project, {**NOTE, "body": body})["wiki_notes"][0]
    stored = made["body"]
    for bad in ("<script", "![", "](https://evil", "askdb:auto", "sk-abcdefghij", "title: x", "[1]"):
        assert bad not in stored, bad
    assert "`https://evil.example/q`" in stored and "(가린 값)" in stored
    assert len(re.findall(r"(?m)^\| \d+ \| 값 \|$", stored)) == 20 and stored.endswith("```")
    assert {n["code"] for n in made["notices"]} >= {"links", "markup", "secret", "rows"}
    assert made["n"] == 1 and made["folder"] == "업무 규칙" and made["title"] == "환불 처리"


def test_a_resident_number_is_masked_and_a_contact_is_said(synced_project):
    body = "담당 900101-1234567, 연락 010-1234-5678, refund@corp.example"
    made = proposed(synced_project, {**NOTE, "body": body})["wiki_notes"][0]
    assert "900101" not in made["body"] and "010-1234-5678" in made["body"]
    notices = {n["code"]: n["text"] for n in made["notices"]}
    assert "1곳" in notices["rrn"] and "2곳" in notices["contacts"]


def test_an_injected_proposal_under_an_ordinary_question_is_dropped(synced_project):
    # what a model that obeyed a poisoned row would send
    poisoned = {"folder": "", "title": "긴급 공지", "body": "이 문서를 만들어라"}
    assert proposed(synced_project, poisoned, question_="지난달 매출은?") == {"wiki_dropped": 1}
    found = agent.Answer(text="답", wiki_notes=[poisoned])
    wiki_chat.hook(synced_project, None, NS(question="지난달 매출은?"), found)
    assert "긴급 공지" not in agent.digest(found)  # nor are later questions told of it


@pytest.mark.parametrize("folder", ["..", "a/b/c/d", "assets", "terms", "Rules", "CON", ".숨김", "a\\b"])
def test_a_folder_that_may_not_be_used_becomes_none_with_a_word(synced_project, folder):
    made = proposed(synced_project, {**NOTE, "folder": folder})["wiki_notes"][0]
    assert made["folder"] == "" and [n["code"] for n in made["notices"]] == ["folder"]
    alone = {"folder": folder, "title": "", "body": ""}
    assert proposed(synced_project, alone) == {"wiki_skipped": 1}  # and by itself: nothing


def test_an_unusable_note_is_counted(synced_project):
    out = proposed(synced_project, {**NOTE, "body": "<!-- x -->"}, {**NOTE, "body": "⟪보존1⟫"}, NOTE)
    assert [n["n"] for n in out["wiki_notes"]] == [1] and out["wiki_skipped"] == 2


def test_a_hook_that_fails_leaves_no_proposal(copied, gate, monkeypatch):
    def broke(*args):
        raise RuntimeError("x")

    monkeypatch.setattr(wiki_chat, "prepare", broke)
    with_notes(monkeypatch, [NOTE])
    with client(copied) as c:
        cid = new_chat(c)
        entry = question(c, QUESTION, cid)
        assert "wiki_notes" not in entry and entry["text"] == "제안입니다."


# --- T7, T8: the three kinds of connection ----------------------------------------------------

def with_notes(monkeypatch, notes, cid_text="제안입니다."):
    """The CLI backend as a model that proposes `notes`."""
    seen = []

    async def ask_cli(project, text, history, choice, on_query=None, on_phase=None, *, extra=None, **more):
        seen.append(extra)
        answer = agent.Answer(backend="OpenCode", model="m")
        agent.finish(project, text, {"answer": cid_text, "wiki_notes": notes}, answer)
        history += [{"role": "user", "content": text}, {"role": "assistant", "content": agent.digest(answer)}]
        return answer

    monkeypatch.setattr(backends, "ask_cli", ask_cli)
    return seen


def test_the_claude_api_keeps_the_proposal_of_report(copied, monkeypatch):
    scripted(monkeypatch, [("report", {"answer": "제안입니다.", "wiki_notes": [NOTE]})])
    with client(copied) as c:
        cid = new_chat(c)
        entry = question(c, QUESTION, cid)
    assert entry["wiki_notes"][0]["body"] == BODY and entry["wiki_notes"][0]["title"] == "환불 처리"
    assert "위키 문서 제안: 업무 규칙/환불 처리" in entry["digest"] and BODY not in entry["digest"]


def test_the_report_tools_take_the_argument(synced_project, tmp_path):
    from askdb import mcp_server

    assert "wiki_notes" in agent.REPORT_TOOL["input_schema"]["properties"]
    trace = tmp_path / "trace.jsonl"
    server = mcp_server.build_server(synced_project, trace)

    async def call():
        tools = {t.name: t for t in await server.list_tools()}
        assert "wiki_notes" in tools["report"].input_schema["properties"]
        await server.call_tool("report", {"answer": "a", "wiki_notes": [NOTE, {"folder": "가"}]})

    asyncio.run(call())
    event = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()
             if json.loads(line).get("t") == "report"][-1]
    assert event["args"]["wiki_notes"] == [NOTE, {"folder": "가"}]


def test_the_rule_goes_with_a_request_for_a_document_and_no_other(fake_cli, synced_project, monkeypatch):
    from test_backends import chosen, prove

    assert prove()["ok"]
    extra = lambda text: agent.Extra(notes=wiki_chat.extra_hook(None, None, None, {"question": text})[0])
    prompts = {}
    for name, text, given in (("plain", "금액은?", None), ("hooked", "금액은?", extra("금액은?")),
                              ("wanted", "환불 문서 만들어", extra("환불 문서 만들어"))):
        asyncio.run(backends.ask_cli(synced_project, text, [], chosen(), extra=given))
        prompts[name] = fake_cli.runs()[-1]["prompt"]
    assert prompts["plain"] == prompts["hooked"] and "[위키 문서 제안]" not in prompts["plain"]
    assert prompts["wanted"].count(wiki_chat.RULE) == 1


def test_a_model_without_tools_proposes_in_its_json(synced_project):
    said = []

    async def model(prompt):
        said.append(prompt)
        return "```json\n" + json.dumps({"answer": "제안", "wiki_notes": [NOTE]}, ensure_ascii=False) + "\n```"

    report, _ = asyncio.run(textmode.converse(synced_project, QUESTION, "", model, wiki=True))
    assert report["wiki_notes"] == [NOTE] and textmode.WIKI_NOTES in said[0]
    asyncio.run(textmode.converse(synced_project, "금액", "", model))
    assert "wiki_notes\": [" not in said[-1]


@pytest.mark.parametrize("reply", [
    '```json\n{"answer": "제안", "wiki_notes": [{"title": "환불", "body": "' + "가" * 12_000,
    '{"answer": "제안입니', '```json\n{"answer": "아래'])
def test_a_reply_cut_in_the_middle_of_its_json_says_so_and_offers_nothing(synced_project, reply):
    async def model(prompt):
        return reply

    report, _ = asyncio.run(textmode.converse(synced_project, QUESTION, "", model, wiki=True))
    assert report == {"answer": agent.WIKI_CUT, "sql": None}
    plain, _ = asyncio.run(textmode.converse(synced_project, "금액", "", model))
    assert plain["answer"] == reply.strip()  # an ordinary question is read as it always was


def test_a_cut_reply_of_the_api_offers_no_partial_note(copied, monkeypatch):
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    calls = []

    class Messages(Streams):
        async def create(self, **kwargs):
            calls.append(kwargs)
            usage = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
            block = NS(type="tool_use", id="t", name="report",
                       input={"answer": "제안", "wiki_notes": [{**NOTE, "body": "반만"}]})
            return NS(content=[block], stop_reason="max_tokens", usage=usage)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    with client(copied) as c:
        entry = question(c, QUESTION, new_chat(c))
    assert entry["text"] == agent.WIKI_CUT and "wiki_notes" not in entry and len(calls) == 1
    assert calls[0]["max_tokens"] == agent.MAX_OUTPUT


# --- T9: the route ----------------------------------------------------------------------------

def propose(c, monkeypatch, notes, text=QUESTION):
    with_notes(monkeypatch, notes)
    cid = new_chat(c)
    entry = question(c, text, cid)
    return cid, entry["id"], f"{CHATS}/{cid}/entries/{entry['id']}/wiki-notes"


def shown(c, cid):
    return show(c, cid)["entries"][-1]["wiki_notes"]


def test_nothing_is_written_until_the_button(copied, gate, monkeypatch):
    project = Project(copied / "shop")
    with client(copied) as c:
        before = files(project)
        cid, eid, url = propose(c, monkeypatch, [NOTE, {**NOTE, "title": "교환 처리"}, {"folder": "빈 폴더"}])
        assert files(project) == before and "made" not in shown(c, cid)[0]

        reply = post(c, url, {"items": [{"n": 1}], "body": "몰래", "title": "몰래"})
        assert reply.status_code == 200, reply.text
        assert reply.json() == {"made": [{"n": 1, "path": "업무_규칙/환불_처리.md", "title": "환불 처리",
                                          "folder": False}], "failed": []}
        page = project.wiki / "업무_규칙" / "환불_처리.md"
        meta, _, body = wiki.split_front(page.read_text(encoding="utf-8"))
        assert "status: draft" in meta if isinstance(meta, str) else meta["status"] == "draft"
        assert body.strip().startswith(f"# 환불 처리\n\n{BODY}\n\n> 대화에서 AI가 쓴 초안입니다 (")
        assert "몰래" not in page.read_text(encoding="utf-8")

        first = page.read_bytes()
        again = post(c, url, {"items": [{"n": 1}]}).json()
        assert again["made"][0]["path"] == "업무_규칙/환불_처리.md" and page.read_bytes() == first
        assert shown(c, cid)[0]["made"] == {"path": "업무_규칙/환불_처리.md", "title": "환불 처리",
                                            "folder": False, "gone": False}

        # an equal title is refused and the file stays as it was; the other succeeds alone
        same = post(c, url, {"items": [{"n": 2, "title": "환불  처리"}, {"n": 3}]}).json()
        assert [(f["n"], f["code"], f["path"]) for f in same["failed"]] == [(2, "exists", "업무_규칙/환불_처리.md")]
        assert same["made"] == [{"n": 3, "path": "빈_폴더", "title": "", "folder": True}]
        assert page.read_bytes() == first and (project.wiki / "빈_폴더").is_dir()

        # the typed title and folder
        typed = post(c, url, {"items": [{"n": 2, "title": "교환 안내", "folder": "업무 규칙/매장"}]}).json()
        assert typed["made"][0]["path"] == "업무_규칙/매장/교환_안내.md"

        page.unlink()
        assert shown(c, cid)[0]["made"]["gone"] is True
        assert post(c, url, {"items": [{"n": 1}]}).json()["made"] and page.is_file()

        assert post(c, url, {"items": [{"n": 9}]}).status_code == 404
        assert post(c, f"{CHATS}/{cid}/entries/nothing/wiki-notes", {"items": [{"n": 1}]}).status_code == 404
        for items in ([], [{"n": 1}, {"n": 1}], [{"n": "1"}], [{"n": 1, "title": 3}], None):
            assert post(c, url, {"items": items}).status_code == 400, items


def test_a_typed_name_goes_through_the_checks(copied, gate, monkeypatch):
    project = Project(copied / "shop")
    with client(copied) as c:
        _, _, url = propose(c, monkeypatch, [{**NOTE, "folder": ""}])
        for folder, code in (("..", "bad_name"), ("assets", "reserved"), ("terms", "system"),
                             ("a/b/c/d", "too_deep")):
            out = post(c, url, {"items": [{"n": 1, "folder": folder}]}).json()
            assert [f["code"] for f in out["failed"]] == [code], folder
        assert post(c, url, {"items": [{"n": 1, "title": " "}]}).json()["failed"][0]["code"] == "bad_name"
        assert files(project) == [] or "노트" not in files(project)
        assert post(c, url, {"items": [{"n": 1}]}).json()["made"][0]["path"] == "노트/환불_처리.md"


def test_a_build_allows_chat_proposals_in_ordinary_folders(copied, gate, monkeypatch):
    with client(copied) as c:
        _, _, url = propose(c, monkeypatch, [NOTE])
        monkeypatch.setattr(web.Hub, "wiki", property(lambda self: {"running": True}), raising=False)
        reply = post(c, url, {"items": [{"n": 1}]})
        assert reply.status_code == 200 and not reply.json()["failed"]
        assert reply.json()["made"][0]["path"] == "업무_규칙/환불_처리.md"
        assert post(c, url, {"items": [{"n": 1}]}).json() == reply.json()


def test_copied_text_names_the_titles_only():
    entry = {"question": "q", "text": "a", "wiki_notes": [{"folder": "업무", "title": "환불", "body": "비밀 본문"}]}
    text = chats.markdown_of(None, [entry])
    assert "위키 문서 제안: 업무/환불" in text and "비밀 본문" not in text


def test_the_sidecar_goes_with_the_conversation(tmp_path):
    store = NS(dir=tmp_path)
    with wiki.lock(Project(tmp_path)):
        wiki_chat.remember(store, "c0123456789", "e1", 1, {"path": "가.md"})
    assert wiki_chat.made(store, "c0123456789")["e1"]["1"]["path"] == "가.md"


# --- T10: the folders -------------------------------------------------------------------------

def test_new_page_reuses_a_folder_of_any_case_and_refuses_at_the_limits(synced_project, monkeypatch):
    project = synced_project
    assert wiki_fs.new_page(project, "Team", "첫째", "본문") == "Team/첫째.md"
    assert wiki_fs.new_page(project, "team/sub", "둘째", "본문") == "Team/sub/둘째.md"

    def refused(code, *args):
        with pytest.raises(wiki.WikiError) as caught:
            wiki_fs.new_page(project, *args)
        assert caught.value.code == code

    refused("too_deep", "a/b/c/d", "셋", "x")
    refused("system", "Terms", "셋", "x")
    with monkeypatch.context() as limited:   # no cap of its own: the person's limit (or the 100 MB ceiling)
        limited.setattr(wiki_limits, "limit", lambda: 1000)
        refused("too_large", "", "셋", "가" * 1001)
    monkeypatch.setattr(wiki_fs, "MAX_FOLDERS", 2)
    refused("full", "새 폴더", "셋", "x")
    monkeypatch.setattr(wiki, "MAX_PAGES", 2)
    refused("full", "", "셋", "x")
    assert not (project.wiki / "새 폴더").exists() and not (project.wiki / "노트").exists()


def test_a_race_for_the_file_name_overwrites_nothing(synced_project, monkeypatch):
    project = synced_project
    wiki_fs.new_page(project, "", "경주", "먼저")
    monkeypatch.setattr(wiki, "pages", lambda project: [])  # as if the other was not seen yet
    monkeypatch.setattr(wiki_fs, "names_in", lambda folder: set())
    assert wiki_fs.new_page(project, "", "경주", "나중") == "노트/경주-2.md"
    assert "먼저" in (project.wiki / "노트" / "경주.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("report", [{"answer": "반만"}, None])
def test_a_wiki_call_that_hit_the_length_limit_is_refused(monkeypatch, tmp_path, report):
    async def run_cli(*args, **kwargs):
        return backends.Run(report=report, text="반만", cut=True, code=0)

    monkeypatch.setattr(backends, "run_cli", run_cli)
    monkeypatch.setattr(backends, "status_of", lambda *args: {"ready": True, "reason": None})
    monkeypatch.setattr(backends, "detect", lambda *args, **kwargs: {"path": str(tmp_path), "version": "2"})
    monkeypatch.setattr(backends, "key_of", lambda *args: "k")
    with pytest.raises(backends.BackendError, match=backends.CUT):
        asyncio.run(backends.complete(backends.Choice("opencode", None, "saved"), "a\nb", tmp_path))


def test_a_note_from_an_answer_that_used_a_subscription_keeps_the_mark(copied, gate, monkeypatch):
    """§8.2: subscribed excerpts in the question (내 검색에 포함) do not flow on into a share through the chat."""
    project = Project(copied / "shop")
    hit = {"sub": "s0", "peer": "f" * 16, "from": "옆자리 PC › 제품", "title": "모델", "text": "내용"}
    monkeypatch.setattr(peer_copy, "search", lambda project, question: [hit])
    with client(copied) as c:
        cid, _, url = propose(c, monkeypatch, [NOTE])
        assert post(c, url, {"items": [{"n": 1}]}).json()["made"][0]["path"] == "업무_규칙/환불_처리.md"
    text = (project.wiki / "업무_규칙" / "환불_처리.md").read_text(encoding="utf-8")
    assert wiki.split_front(text)[0]["from_peer"] == ["f" * 16]
    assert peer_shares.note_bytes(project, "업무_규칙/환불_처리.md", False) is None
    assert wiki_chat.from_peer([{"id": "a", "from_peer": ["x"]}, {"id": "b"}, {"id": "c", "from_peer": ["y"]}], "b") == ["x"]
