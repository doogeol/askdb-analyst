"""Numbered evidence (design 0.7b §4): the prompt, the setting, binding, markers, and where the
numbers must not appear. The 0.7.0 bytes are those of test_scope.py (imported, never copied)."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from askdb import agent, backends, chats, cite, slides
from test_scope import CHOICE, HISTORY, QUESTION, TEXT, TOOL, project, sent  # noqa: F401
from conftest import Streams

SENTENCE = ("조각을 근거로 쓴 문장 끝에는 그 조각의 n 을 [1] 처럼 붙이고, "
            "최종 SQL 결과가 근거인 문장 끝에는 [2] 을 붙이세요.")
LINE = '{"source": "shop", "path": "notes.md", "lines": "1-3", "content": "# 환불 정책\\n\\n환불 금액은 매출에서 뺍니다."}'


def cited(golden: str) -> str:
    """The golden with the two replacements of §4.1."""
    out = golden.replace(LINE, LINE.replace('{"source"', '{"n": 1, "source"', 1))
    return out.replace(agent.SNIPPET_HEAD, agent.SNIPPET_HEAD + " " + SENTENCE, 1)


MODES = [("ok", TOOL), ("text-only", TEXT)]


@pytest.mark.parametrize("mode, golden", MODES)
def test_cite_off_is_the_0_7_0_prompt(fake_cli, project, mode, golden):
    assert sent(fake_cli, project, mode, cite=False) == golden


@pytest.mark.parametrize("mode, golden", MODES)
def test_cite_on_changes_exactly_two_places(fake_cli, project, mode, golden):
    got = sent(fake_cli, project, mode, cite=True)
    assert got == cited(golden) != golden
    assert got.count(SENTENCE) == 1 and '{"n": 1, "source": "shop"' in got
    assert agent.SNIPPET_HEAD + " 조각을 근거로" in got  # the sentence follows the head after one space


def test_the_sentence_counts_the_snippets_plus_one():
    found = [{"n": i, "source": "s", "path": f"p{i}", "lines": "1-1", "content": "x"} for i in (1, 2, 3)]
    block = agent.snippet_block(found, True, 4)
    assert block.splitlines()[0].endswith("최종 SQL 결과가 근거인 문장 끝에는 [4] 을 붙이세요.")
    assert [json.loads(line)["n"] for line in block.splitlines()[1:]] == [1, 2, 3]
    assert '"n"' not in agent.snippet_block(found, False)
    assert agent.snippet_block([], True, 1) == ""


def test_a_question_without_snippets_is_the_same_with_cite(fake_cli, project):
    # Nothing in the documents matches this one.
    fake_cli.mode("ok")
    backends.forget()
    assert asyncio.run(backends.prove(CHOICE))["ok"]

    def prompt(**kwargs):
        before = len(fake_cli.runs())
        asyncio.run(backends.ask_cli(project, "zzqqxx", list(HISTORY), CHOICE, **kwargs))
        return fake_cli.runs()[before]["prompt"]

    assert agent.find_snippets(project, "zzqqxx") == []
    assert prompt(cite=True) == prompt(cite=False) == prompt()


def test_search_docs_is_the_unnumbered_form(project):
    context, sources = agent.search_docs(project, QUESTION)
    found = agent.find_snippets(project, QUESTION)
    assert [s["n"] for s in found] == [1] and context == agent.snippet_block(found)
    assert sources == [{"source": "shop", "path": "notes.md", "lines": "1-3"}]
    assert '"n"' not in context and agent.CITE_DEFAULT is True


def test_citing_reads_the_environment_then_the_setting(monkeypatch):
    monkeypatch.delenv("ASKDB_CITE", raising=False)
    assert agent.citing({}) is True and agent.citing({"cite": True}) is True
    assert agent.citing({"cite": False}) is False
    for value in ("0", "off", "OFF", "Off"):
        monkeypatch.setenv("ASKDB_CITE", value)
        assert agent.citing({"cite": True}) is False
    for value in ("1", "on", ""):
        monkeypatch.setenv("ASKDB_CITE", value)
        assert agent.citing({"cite": True}) is True and agent.citing({"cite": False}) is False


def test_ask_cli_does_not_read_the_setting(fake_cli, project, monkeypatch):
    backends.update_settings({"cite": True})
    monkeypatch.delenv("ASKDB_CITE", raising=False)
    assert sent(fake_cli, project, "ok") == TOOL  # no `cite=`: 0.7.0 bytes whatever the file says


def test_the_answer_carries_the_evidence(fake_cli, project):
    fake_cli.mode("ok")
    backends.forget()
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    on = asyncio.run(backends.ask_cli(project, QUESTION, [], CHOICE, cite=True))
    assert on.cite is True and on.evidence == [
        {"n": 1, "source": "shop", "path": "notes.md", "lines": "1-3",
         "content": "# 환불 정책\n\n환불 금액은 매출에서 뺍니다.", "found": "words",
         "scores": {"words": on.evidence[0]["scores"]["words"]}}]
    assert on.retrieval["keyword_runs"] == 1 and on.retrieval["line"].startswith("이 답에서 의미 검색")
    off = asyncio.run(backends.ask_cli(project, QUESTION, [], CHOICE))
    assert off.cite is False and off.evidence == [] and off.sources == on.sources


def api_answer(project, text, **kwargs):
    class Messages(Streams):
        async def create(self, **sending):
            report = NS(type="tool_use", id="t", name="report", input={"answer": text})
            return NS(content=[report], stop_reason="tool_use", usage=NS(
                input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))

    class Session:
        async def list_tools(self):
            return NS(tools=[])

    history = []
    found = asyncio.run(agent.ask_once(project, QUESTION, NS(beta=NS(messages=Messages())), Session(), history,
                                       **kwargs))
    return found, history


def test_the_api_loop_takes_cite_and_the_digest_has_no_marker(project):
    found, history = api_answer(project, "환불은 매출에서 뺍니다 [1].", cite=True)
    assert found.cite and [e["n"] for e in found.evidence] == [1]
    assert history[1]["content"] == "환불은 매출에서 뺍니다."
    found, history = api_answer(project, "환불은 매출에서 뺍니다 [1].")
    assert not found.cite and found.evidence == [] and history[1]["content"] == "환불은 매출에서 뺍니다 [1]."


def test_digest_text_strips_only_when_the_answer_had_evidence():
    assert agent.digest_text("값 [2].") == "값 [2]."
    assert agent.digest_text("값 [2].", True) == "값."
    shown = agent.Answer(text="값 [1]. `a[1]`", evidence=[{"n": 1}])
    assert agent.digest(shown) == "값. `a[1]`"
    assert agent.digest(agent.Answer(text="값 [1].")) == "값 [1]."


# --- the setting ------------------------------------------------------------------------------

def test_the_setting_round_trips():
    assert backends.defaults()["cite"] is True
    assert backends.load_settings()[0]["cite"] is True  # no file: on
    backends.update_settings({"cite": False})
    assert backends.load_settings()[0]["cite"] is False
    backends.update_settings({"backend": None})  # other changes keep it
    assert backends.load_settings()[0]["cite"] is False
    backends.update_settings({"cite": True})
    assert backends.load_settings() == (backends.defaults(), None)
    with pytest.raises(ValueError):
        backends.update_settings({"cite": "no"})
    with pytest.raises(ValueError):
        backends.validate({**backends.defaults(), "cite": 1})
    assert backends.load_settings()[0]["cite"] is True


def test_a_0_7_0_settings_file_reads_as_on():
    path = backends.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "backend": None, "opencode": {"model": "m-1"},
                                "claude_api": {"model": None}, "proofs": []}), encoding="utf-8")
    settings, error = backends.load_settings()
    assert error is None and settings["cite"] is True and settings["opencode"]["model"] == "m-1"
    path.write_text(json.dumps({**settings, "cite": "x"}), encoding="utf-8")
    assert backends.load_settings() == ({**settings, "cite": True}, None)
    backends.update_settings({"cite": False})
    assert asyncio.run(backends.overview())["settings"]["cite"] is False


# --- markers ----------------------------------------------------------------------------------

VECTORS = [
    ("문장 [1].", [1], "문장."),
    ("a[1]", [], "a[1]"),
    ("f(x)[2]", [], "f(x)[2]"),
    ("x_[3]", [], "x_[3]"),
    ("[1](http://x)", [], "[1](http://x)"),
    ("`x[1]` 끝", [], "`x[1]` 끝"),
    ("``a [1] ` b`` [2]", [2], "``a [1] ` b``"),
    ("문장 [1, 3] 다음 [2]", [1, 3, 2], "문장 다음"),
    ("[1 ,2,3,4,5]", [1, 2, 3, 4, 5], ""),
    ("[1,2,3,4,5,6]", [], "[1,2,3,4,5,6]"),
    ("[100]", [], "[100]"),
    ("[7]", [7], ""),
    ("```sql\nSELECT a[1]\n-- [2]\n```\n끝 [3]", [3], "```sql\nSELECT a[1]\n-- [2]\n```\n끝"),
    ("~~~\n[4]\n~~~", [], "~~~\n[4]\n~~~"),
    ("근거`ref`[5] 와 [6]", [5, 6], "근거`ref` 와"),
    ("한 줄\r\n둘째 [2]\r\n", [2], "한 줄\n둘째\n"),
    ("", [], ""),
]


@pytest.mark.parametrize("text, found, stripped", VECTORS)
def test_markers_and_strip(text, found, stripped):
    assert cite.markers(text) == found
    assert cite.strip(text) == stripped


def test_markers_are_linear_on_hostile_text():
    text = "`" * 20000 + "[1]" * 20000 + "` ``" * 20000
    assert cite.markers(text) is not None and cite.strip(text) is not None


# --- binding ----------------------------------------------------------------------------------

def snippets(*items):
    return [{"n": i, "source": s, "path": p, "lines": lines, "content": c}
            for i, (s, p, lines, c) in enumerate(items, 1)]


def test_bind_numbers_the_snippets_and_the_sql(project):
    answer = agent.Answer(text="뺍니다 [1].", sql="SELECT 1", cite=True,
                          evidence=snippets(("shop", "notes.md", "1-3", "가" * 2000)))
    items = cite.bind(project, answer)
    assert items == [{"n": 1, "kind": "doc", "source": "shop", "path": "notes.md", "lines": "1-3", "text": "가" * 1200},
                     {"n": 2, "kind": "sql"}]
    assert [i["n"] for i in cite.bind(project, agent.Answer(text="x", cite=True, evidence=answer.evidence))] == [1]
    assert cite.bind(project, agent.Answer(text="x", sql="SELECT 1")) == []  # no snippets: no sql item


def test_bind_maps_a_reference_that_overlaps_a_snippet(project):
    answer = agent.Answer(text="`shop/notes.md:2-3` 와 `shop/notes.md` 와 `shop/notes.md:1`", cite=True,
                          evidence=snippets(("shop", "notes.md", "1-3", "x")))
    assert [i["kind"] for i in cite.bind(project, answer)] == ["doc"]


def test_bind_adds_a_reference_read_from_the_warehouse(project):
    answer = agent.Answer(text="봅니다 `shop/notes.md:3` , `shop/notes.md:3`, `shop/gone.md:1`, "
                               "`other/notes.md`, `shop/data` 그리고\n```\n`shop/notes.md:1-2`\n```",
                          sql="SELECT 1", cite=True,
                          evidence=snippets(("shop", "orders.csv", "1-2", "x")))
    items = cite.bind(project, answer)
    assert [(i["n"], i["kind"]) for i in items] == [(1, "doc"), (2, "sql"), (3, "ref")]
    assert items[2] == {"n": 3, "kind": "ref", "source": "shop", "path": "notes.md", "lines": "3-3",
                        "text": "환불 금액은 매출에서 뺍니다."}


def test_bind_reads_the_first_lines_of_a_file_without_lines(project):
    [item] = cite.bind(project, agent.Answer(text="`shop/notes.md`"))
    assert (item["n"], item["kind"], item["lines"]) == (1, "ref", "1-3")
    assert item["text"].startswith("# 환불 정책")
    assert cite.bind(project, agent.Answer(text="`shop/notes.md:99`")) == []  # past the end


def test_bind_takes_at_most_ten_references(project):
    text = " ".join(f"`shop/notes.md:{n}`" for n in range(1, 30))
    assert len(cite.bind(project, agent.Answer(text=text))) <= cite.MAX_REFS


def test_the_hook_returns_nothing_when_cite_is_off_and_there_is_no_ref(project):
    plain = agent.Answer(text="숫자만")
    assert cite.hook(project, None, None, plain) == {}
    assert cite.hook(project, None, None, agent.Answer(text="x", sql="SELECT 1")) == {}
    ref = cite.hook(project, None, None, agent.Answer(text="`shop/notes.md:1`"))
    assert ref["cite"] is False and [i["kind"] for i in ref["evidence"]] == ["ref"]
    on = cite.hook(project, None, None, agent.Answer(text="x", cite=True, sql="SELECT 1",
                                                     evidence=snippets(("shop", "notes.md", "1-3", "t"))))
    assert on["cite"] is True and [i["kind"] for i in on["evidence"]] == ["doc", "sql"]
    assert cite.hook(project, None, None, agent.Answer(text="x", cite=True)) == {"evidence": [], "cite": True}


# --- where the numbers must not go ------------------------------------------------------------

def test_export_and_deck(tmp_path):
    from askdb.config import Project
    project = Project(tmp_path / "p")
    project.init()
    store = chats.ChatStore(project)
    chat = store.create("chat", None, "근거")["id"]
    text = "## 요약\n- 환불은 뺍니다 [1].\n- 합계는 큽니다 [2].\n\n```show\nhttp://wiki/x\n```\n`a[1]` 끝"
    evidence = [{"n": 1, "kind": "doc", "source": "shop", "path": "notes.md", "lines": "1-3", "text": "t"},
                {"n": 2, "kind": "sql"}]
    item = {"id": "e1", "question": "환불?", "at": "2026-12-12T10:00:00", "text": text, "assumptions": [],
            "clarification": None, "sql": "SELECT 1", "result": None, "chart": None, "queries": [],
            "error": None, "backend": "OpenCode", "model": "m", "seconds": 1.0, "digest": text,
            "evidence": evidence}
    store.append(chat, item)
    store.append(chat, {**item, "id": "e2", "evidence": []})
    out = store.export_markdown(chat)
    assert out.count("**근거**") == 1 and "- [1] `shop/notes.md:1-3`" in out and "- [2] 조회 결과" in out
    deck = slides.deck(item, "p")
    notes = [s.pop("notes", "") for s in deck["slides"]]   # the speaker notes list the evidence, [n] and all
    assert "[1] shop/notes.md:1-3" in notes[0] and "[2] 조회 결과" in notes[0]
    shown = json.dumps(deck, ensure_ascii=False)
    assert "[1]" not in shown.replace("a[1]", "") and "[2]" not in shown   # the appendix names them [S1], [S2]
    assert "[S1]" in shown
    assert "환불은 뺍니다." in shown and "wiki/x" not in shown and "show" not in shown.replace("shows", "")
