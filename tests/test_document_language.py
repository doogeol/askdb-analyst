"""Every check uses a temporary workspace and scripted model. In particular, plain exports make no calls."""
import asyncio
import contextlib

import pytest

from askdb import agent, aijobs, chats, deepchat, document_language as dl, koguard, longnote, wiki_longgen, wiki_send
from test_longnote import content
from test_research import Fake, default_sub, new, project, run  # noqa: F401
from test_wiki_ai import given, model, note, propose, sent_scope  # noqa: F401

MIXED = "자료를 分析합니다. テスト입니다. 結果です。"
FIXED = "자료를 분석합니다. 테스트입니다. 결과입니다."
LITERAL = '“東京本社”와 "分析" 및 `分析` [資料](https://example.org/a)\n> テスト입니다.\n```sql\nselect 結果\n```'


def test_gloss_language_options_evidence_and_named_sources(project):
    guard = dl.Guard(evidence=("東京本社",))
    assert guard.marked(MIXED + "\n" + LITERAL + "\n東京本社는") == FIXED + "\n" + LITERAL + "\n東京本社는"
    assert guard.clean("분석(分析)") == "분석"
    koguard.save_settings({"gloss": True})
    assert dl.Guard().clean("분석(分析)") == "분석(分析)"
    koguard.set_chat_language(project.local, "c1", "any")
    assert dl.Guard(project=project, chat="c1").marked(MIXED) == MIXED
    assert dl.Guard("한자를 한글로 바꿔", project=project, chat="c1", correction=True).marked(MIXED) == FIXED


def test_local_save_keeps_exact_quotes_links_and_oversized_code():
    text = "가" * (dl.SIZE - 2) + "“資料는 結果”\n" + ("\n" + LITERAL) * 13000 + "\n" + MIXED
    checked = dl.Guard().marked(text)
    assert len(text) > 1_000_000
    assert checked == text.replace(MIXED, FIXED)


def test_repair_is_bounded_and_untrusted():
    guard = dl.Guard(evidence=["東京本社"])
    text = '표제\n東京本社의 かな 표현입니다 [S1]. "原語" 123\n'
    calls = []

    async def rewrite(prompt):
        assert guard.rule in prompt
        calls.append(prompt)
        return proposed

    for bad in ['[S1]', '"原語"', '123', '東京本社', '표제']:
        proposed = text.replace("かな", "한글").replace(bad, "" if bad != '표제' else '<script>')
        assert asyncio.run(guard.checked(text, rewrite)) == text
    proposed = text.replace("かな", "한글")
    assert asyncio.run(guard.checked(text, rewrite)) == proposed
    assert len(calls) == 6
    assert "2행" in guard.marked(text)
    assert not guard.notice(proposed)


def test_mixed_research_to_saved_note(project):
    def sub(prompt, live, n):
        reply = default_sub(prompt, live, n)
        reply.text = MIXED + reply.text.replace("매출 합계는", "매출 合計는")
        return reply

    store = new(project)
    fake = Fake(sub=sub, section=lambda *_: MIXED + " [S1].")
    state, _ = run(project, store, fake)
    assert state["status"] == "done"
    assert all(koguard.LANGUAGE_NOTE in (c["extra"].notes if c["tools"] else c["prompt"]) for c in fake.calls)
    assert FIXED in store.finding("q1")["text"]
    assert FIXED in (store.dir / "report.md").read_text(encoding="utf-8")
    assert not dl.SCRIPTS.search(store.report())
    assert all(FIXED in section.read_text(encoding="utf-8") for section in store.sections.glob("*.md") if section.name[0].isdigit())


@pytest.mark.parametrize("report", [True, False])
def test_wiki_send_is_local_and_preserves_chat(project, report):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "채팅")["id"]
    entry = {"id": "e1", "question": "분석 부탁해", "text": MIXED + "\n" + LITERAL}
    store.append(cid, entry)
    saved = wiki_send.save(project, store, cid, entry, report=entry["text"] if report else None)
    body = (project.wiki / saved["path"]).read_text(encoding="utf-8")
    assert FIXED in body and LITERAL in body
    assert store.entries(cid)[0]["text"] == entry["text"]


def test_journal_recovery_and_unresolved_line_warning(project):
    saved = aijobs.write_note(project, {"id": "a"*16, "title": "テスト", "text": MIXED + "\n문장에 かな 한 곳."})
    body = (project.wiki / saved["path"]).read_text(encoding="utf-8")
    assert saved["title"] == "테스트" and FIXED in body and "2행" in body


def test_helpers_and_long_generation_include_the_instruction():
    async def helper(*args):
        return MIXED

    result = asyncio.run(deepchat.gather(question="조사", mode="normal", split=["가", "나"], unit="u", cap=1,
                                         ask_model=None, investigate=helper, slot=lambda _: contextlib.nullcontext()))
    assert FIXED in result.notes[0]

    async def write(prompt):
        assert koguard.LANGUAGE_NOTE in prompt
        return (MIXED + "\n") * 500 + LITERAL

    text, turns = asyncio.run(wiki_longgen.generate(write, "긴 글\n끝"))
    assert not turns and text == (FIXED + "\n") * 500 + LITERAL


def test_handled_before_the_model_in_both_editors(project, model):
    ask = "한자 섞였으니 한글로 바꿔줘"
    original = "漢字와 " + MIXED + "\n"
    expected = "한자와 " + FIXED
    path = note(project, original)
    model.reply = lambda prompt: "요약: 확인\n===\n" + sent_scope(prompt)
    made = propose(project, given(project, path, ask=ask))
    assert expected in sent_scope(model.calls[0].prompt) and expected in made["text"]
    assert original in (project.wiki / path).read_text(encoding="utf-8")

    code = "```sql\n" + "select 結果와 漢字\n" * 800 + "```\n"
    source = original + code + original
    work = longnote.Work(path, source, ask, True)
    seen = []

    async def echo(prompt):
        assert koguard.LANGUAGE_NOTE in prompt
        seen.append(content(prompt))
        return agent.Answer(text=seen[-1]), None

    meta = work.estimate()
    asyncio.run(longnote.run(project, "c", "e", work, "fake", echo, lambda _: None, meta))
    assert "".join(seen) == source.replace(original.strip(), expected)
    assert meta["changed"] and "language_notice" not in meta


def test_only_unknown_unprotected_sections_are_sent_once_and_never_a_secret():
    guard = dl.Guard()
    prompts = []

    async def rewrite(prompt):
        prompts.append(prompt)
        return "표현을 한글로 바꿉니다 [S1]."

    original = "표현을 かな로 바꿉니다 [S1]."
    assert asyncio.run(guard.checked(original, rewrite)) == original.replace("かな", "한글")
    assert len(prompts) == 1
    hidden = "sk-abcdefghij0123456789abcdefghij"
    secret = hidden + "\n" + ("일반 문장입니다.\n" * 500) + original
    assert asyncio.run(guard.checked(secret, rewrite)) == secret
    assert len(prompts) == 1
    assert guard.marked("[[分析합니다]] " + MIXED) == "[[分析합니다]] " + FIXED
    assert guard.clean("a" * 100_000 + "\n" + MIXED).endswith(FIXED)


def test_protected_selection_inside_a_fence_and_split_boundary():
    text = "서론\n```sql\n" + "select 結果\n" * 1024 + "```\n" + MIXED
    start = text.index("結果")
    end = text.index("結果", start + 200)
    work = longnote.Work("노트/경계.md", text, "한자 교정", True, start, end)
    assert work.parts == [text[start:end]] and work.readonly == {0}
    for size in [1, 3, 11, 31, 1024, 3200]:
        parts = list(dl.segments(text, size))
        assert "".join(part for part, change in parts) == text
        assert all(0 < len(part) <= size for part, change in parts)


def test_unrepairable_long_generation_is_labeled_and_its_citations_stay():
    calls = []

    async def write(prompt):
        calls.append(prompt)
        return "[S7] かな 표현입니다." if len(calls) == 1 else "[S8] 한글 표현입니다."

    text, _ = asyncio.run(wiki_longgen.generate(write, "긴 글\n끝"))
    assert len(calls) == 2 and "1행" in text and "[S7]" in text and "[S8]" not in text


def test_research_guards_repaired_sections_and_reports_even_in_autopilot(project):
    def section(prompt, fake):
        return "한글로 표현합니다 [S1]." if "Rewrite the following" in prompt else "かな로 표현합니다 [S1]."

    store = new(project, autopilot=True)
    fake = Fake(section=section)
    state, _ = run(project, store, fake)
    assert state["status"] == "done"
    assert fake.count("research-section") == 4
    assert "한글로 표현합니다 [S1]." in store.report() and "かな" not in store.report()
    assert state["calls"] == len(fake.calls)
