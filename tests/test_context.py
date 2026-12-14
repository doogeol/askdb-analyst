"""Every question brings the matching parts of the documents with it."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from askdb import agent, backends, sources, textmode
from askdb.config import Project
from askdb.model import sync
from askdb.review import review_data
from conftest import Streams

QUESTION = "환불 승인은 어디에서 처리해?"
VUE = ("<script>\nexport default {\n  methods: { approveRefund() {} }  // 환불 승인 처리\n}\n</script>\n"
       'const api_key = "abcdefgh12345678"\n')


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    base = tmp_path_factory.mktemp("context")
    data = base / "data"
    data.mkdir()
    (data / "Refund.vue").write_text(VUE, encoding="utf-8", newline="\n")
    (data / "long.md").write_text(("무관한 줄입니다.\n" * 45 + "x" * 40 + "\n") * 1 + "환불 승인 담당은 재무팀\n",
                                  encoding="utf-8", newline="\n")
    (data / "orders.csv").write_text("id,amount\n1,10\n", encoding="utf-8", newline="\n")
    (data / "photo.png").write_bytes(b"\x89PNG\0")
    (data / "blob.bin").write_bytes(b"\0\1")
    p = Project(base / "p")
    p.init()
    sources.add(p, str(data), "app")
    stats = sync(p)
    assert stats["skipped_by_reason"] == {"지원하지 않는 형식 또는 크기": 1, "비밀값 가림": 1}, stats
    return p


def test_search_gives_the_snippets_and_their_places(project):
    context, found = agent.search_docs(project, QUESTION)
    assert {"source": "app", "path": "Refund.vue", "lines": "1-6"} in found
    assert context.startswith(agent.SNIPPET_HEAD) and "approveRefund" in context
    assert "abcdefgh12345678" not in context and "[REDACTED]" in context
    given = [json.loads(line) for line in context.split("\n")[1:]]
    assert [{k: g[k] for k in ("source", "path", "lines")} for g in given] == found
    assert all(set(item) == {"source", "path", "lines"} for item in found)


def test_snippets_are_bounded(project, monkeypatch):
    rows = [["s", f"f{n}.py", 11, "\n".join(["환불" + "a" * 98] * 40)] for n in range(9)]
    monkeypatch.setattr(agent, "run_query", lambda *a, **k: {"rows": rows[:agent.SNIPPETS]})
    context, found = agent.search_docs(project, "환불")
    texts = [json.loads(line)["content"] for line in context.split("\n")[1:]]
    assert len(found) <= 5 and all(len(t) <= 1200 for t in texts) and sum(map(len, texts)) <= 6000
    assert found[0]["lines"] == "11-21"  # eleven whole lines of a hundred characters


def test_a_snippet_is_the_part_of_the_chunk_that_matches(project):
    content = "\n".join(["filler line"] * 200 + ["def approve_refund():", "    pass"])
    skipped, text = agent.window(content, {"approve", "refund"}, 100)
    assert "approve_refund" in text and len(text) <= 100
    assert content.split("\n")[skipped:][:text.count("\n") + 1] == text.split("\n")
    assert agent.window("y" * 5000, {"y"}, 1200) == (0, "y" * 1200)


@pytest.mark.parametrize("question", ["'; DROP TABLE docs.chunks; --", "a\0b", "", "?!", "환불" * 5000])
def test_odd_questions_do_not_break_the_search(project, question):
    context, found = agent.search_docs(project, question)
    assert bool(context) == bool(found)


def test_without_documents_the_question_goes_on(project, tmp_path):
    empty = Project(tmp_path / "none")
    empty.init()
    assert agent.search_docs(empty, QUESTION) == ("", [])
    import duckdb
    duckdb.connect(str(empty.warehouse)).close()  # a warehouse without a docs schema
    assert agent.search_docs(empty, QUESTION) == ("", [])


def test_the_prompts_say_the_documents_are_already_there():
    for prompt in (agent.SYSTEM, agent.SYSTEM_CLI, textmode.RULES):
        assert agent.DOCS_RULE in prompt
    assert "업로드가 필요하다고 사용자에게 말하지 마라" in agent.DOCS_RULE


@pytest.mark.parametrize("mode", ["ok", "text-only"])
def test_cli_questions_carry_the_snippets(fake_cli, project, mode):
    fake_cli.mode(mode)
    choice = backends.Choice("opencode", None, "saved")
    assert asyncio.run(backends.prove(choice))["ok"]
    fake_cli.log.unlink()
    history = []
    # The fake's own query is about the shop example, which this project does not have.
    report = {"answer": "처리 위치입니다."}

    async def scripted(self, prompt, *args, **kwargs):
        seen.append(prompt)
        return backends.Run(report=report, code=0)

    seen = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backends.CliSession, "run", scripted)
        answer = asyncio.run(backends.ask_cli(project, QUESTION, history, choice))
    prompt = seen[0]
    assert agent.SNIPPET_HEAD in prompt and "approveRefund" in prompt and f"질문: {QUESTION}" in prompt
    assert prompt.count(agent.SNIPPET_HEAD) == 1
    assert {"source": "app", "path": "Refund.vue", "lines": "1-6"} in answer.sources
    assert agent.SNIPPET_HEAD not in str(history) and "approveRefund" not in agent.digest(answer)
    # The next question keeps the earlier turn without its snippets.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backends.CliSession, "run", scripted)
        asyncio.run(backends.ask_cli(project, "123456", history, choice))
    assert f"이전 질문: {QUESTION}" in seen[-1] and "approveRefund" not in seen[-1]


def test_claude_api_questions_carry_the_snippets(project):
    seen = []

    class Messages(Streams):
        async def create(self, **kwargs):
            seen.append(kwargs["messages"][-1]["content"])
            report = NS(type="tool_use", id="t", name="report", input={"answer": "여기"})
            return NS(content=[report], stop_reason="tool_use", usage=NS(
                input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))

    class Session:
        async def list_tools(self):
            return NS(tools=[])

    history = []
    answer = asyncio.run(agent.ask_once(project, QUESTION, NS(beta=NS(messages=Messages())), Session(), history))
    assert seen[0].startswith(agent.SNIPPET_HEAD) and seen[0].endswith(f"\n\n질문: {QUESTION}")
    assert answer.sources and history[0] == {"role": "user", "content": QUESTION}
    assert "approveRefund" not in history[1]["content"]


def test_the_review_counts_what_was_left_out(project):
    skipped = review_data(project)["skipped"]
    assert skipped["by_reason"] == {"지원하지 않는 형식 또는 크기": 1, "비밀값 가림": 1}
