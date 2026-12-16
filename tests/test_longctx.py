"""0.9 longctx: no length cap of askdb's own on answers and conversations; the model's real limits are met
by summarising older exchanges and by continuing a reply that stopped at the output limit."""
import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from askdb import agent, backends, chats, longctx, web
from askdb.config import Project
from conftest import Streams
from test_web import CHATS, answered, ask, new_chat, post, show, synced  # noqa: F401 - `synced` is a fixture

ROOT = Path(__file__).parent.parent / "askdb"


def pairs(n: int, size: int = 10) -> list[dict]:
    return [message for i in range(n) for message in
            ({"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}" + "x" * size})]


# --- settings ---------------------------------------------------------------------------------

def test_no_cap_is_the_default_and_caps_are_only_what_the_person_typed():
    assert longctx.load(None) == {"mode": "none", "answer_chars": 0, "history_turns": 0}
    assert longctx.caps(longctx.load(None)) == (None, None)
    typed = longctx.update(None, {"mode": "custom", "answer_chars": 500, "history_turns": 3})
    assert longctx.caps(typed) == (500, 3)
    assert longctx.caps({**typed, "mode": "none"}) == (None, None)  # 제한 없음 keeps the numbers but uses none
    assert longctx.shown(typed) == {"mode": "custom", "answer_chars": 500, "history_turns": 3}
    for bad in ({"mode": "x"}, {"answer_chars": -1}, {"history_turns": True}, {"answer_chars": "5"}):
        with pytest.raises(ValueError):
            longctx.check(bad)
    assert longctx.load({"mode": "x"}) == longctx.load(None)  # a damaged value is no cap
    assert longctx.load({"mode": "none", "windows": {"x": 5}}) == longctx.load(None)  # a 0.9 draft's field is dropped


def test_the_setting_is_saved_and_shown_through_the_settings_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path))
    assert backends.load_settings()[0]["length"] == longctx.load(None)
    backends.update_settings({"length": {"mode": "custom", "answer_chars": 1000}})
    saved = backends.load_settings()[0]["length"]
    assert saved["mode"] == "custom" and saved["answer_chars"] == 1000
    with pytest.raises(ValueError):
        backends.update_settings({"length": {"history_turns": -2}})


# --- estimates and errors ---------------------------------------------------------------------

def test_the_estimate_is_cheap_and_counts_korean_heavier_than_ascii():
    assert longctx.estimate_tokens("a" * 4000) == 1601  # about 2.5 characters a token
    assert longctx.estimate_tokens("가" * 1000) == 1001  # a Hangul syllable: one token (an upper bound)
    use = longctx.usage(pairs(3), 200_000, "질문")
    assert use["turns"] == 3 and use["window"] == 200_000 and use["chars"] > 30


@pytest.mark.parametrize("said", [
    "API 오류 (HTTP 400): prompt is too long: 250000 tokens > 200000 maximum",
    "This model's maximum context length is 128000 tokens. However, your messages resulted in 130000 tokens.",
    "Error code: 400 - {'error': {'code': 'context_length_exceeded'}}",
    "Input is too long for requested model.",
    "OpenCode가 오류를 알렸습니다: input length and max_tokens exceed context limit",
    "대화가 길어 Claude Code에 전달할 수 없습니다. '새 대화'를 누르고 다시 질문하세요.",
])
def test_context_overflow_errors_are_recognised(said):
    assert longctx.is_overflow(said)


@pytest.mark.parametrize("said", ["요청 한도 초과, 잠시 후 다시 시도하세요", "rate limit reached (429)", "", None,
                                  "사용 한도에 도달했거나 서비스가 붐빕니다."])
def test_other_errors_are_not_taken_for_an_overflow(said):
    assert not longctx.is_overflow(said)


# --- continuation -----------------------------------------------------------------------------

def test_stitching_drops_what_a_continuation_repeats():
    assert (longctx.stitch("첫 문단은 여기까지 쓰고 다음 문단으로", "여기까지 쓰고 다음 문단으로 넘어가 이어서")
            == "첫 문단은 여기까지 쓰고 다음 문단으로 넘어가 이어서")
    assert longctx.stitch("abc", "def") == "abcdef"  # a short accidental overlap is not removed
    started_over = "처음부터 다시 쓴 답입니다. " * 10
    assert longctx.stitch(started_over[:100], started_over) == started_over
    assert longctx.stitch("", "x") == "x" and longctx.stitch("x", "") == "x"


def test_a_report_in_parts_is_merged_without_the_field_it_stopped_in():
    first = {"answer": "앞부분 " * 20, "sql": "SELECT"}  # cut inside sql: that one is not taken
    second = {"sql": "SELECT 1", "answer": "앞부분 앞부분 앞부분 앞부분 뒷부분"}
    merged = longctx.merge_report([first], second)
    assert merged["sql"] == "SELECT 1" and merged["answer"] == "앞부분 " * 20 + "뒷부분"
    whole = longctx.merge_report([{"sql": "SELECT 2", "chart": {"type": "bar"}, "answer": "가" * 50}], {"answer": "나"})
    assert whole == {"sql": "SELECT 2", "chart": {"type": "bar"}, "answer": "가" * 50 + "나"}


def fake_session():
    async def list_tools():
        return NS(tools=[])

    return NS(list_tools=list_tools)


def run_with(monkeypatch, tmp_path, replies):
    project = Project(tmp_path / "p")
    project.init()
    monkeypatch.setattr(agent, "prepare", lambda *a: ("", [], []))
    seen, script = [], list(replies)

    async def create(**kwargs):
        seen.append([dict(m) if isinstance(m, dict) else m for m in kwargs["messages"]])
        return script.pop(0)

    history: list = []
    answer = asyncio.run(agent.run_loop(project, "길게 설명해 줘", NS(beta=NS(messages=Streams(create))),
                                        fake_session(), history))
    return answer, seen, script


def reply(stop, *blocks):
    return NS(content=list(blocks), stop_reason=stop,
              usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def test_a_report_cut_at_the_output_limit_is_continued_and_stitched(monkeypatch, tmp_path):
    first = "가나다라 " * 5000
    cut = reply("max_tokens", NS(type="tool_use", id="t1", name="report", input={"answer": first}))
    rest = reply("tool_use", NS(type="tool_use", id="t2", name="report",
                                input={"answer": first[-100:] + "마지막 문단."}))
    answer, seen, left = run_with(monkeypatch, tmp_path, [cut, rest])
    assert not left and answer.continued == 1
    assert answer.text == first + "마지막 문단."
    told = seen[1][-1]["content"][0]
    assert told["is_error"] and "남은 부분만" in told["content"] and first[-50:] in told["content"]


def test_plain_text_cut_at_the_output_limit_is_continued_a_bounded_number_of_times(monkeypatch, tmp_path):
    parts = [reply("max_tokens", NS(type="text", text=f"부분{n} " * 100)) for n in range(longctx.MAX_CONTINUATIONS + 1)]
    answer, seen, left = run_with(monkeypatch, tmp_path, parts)
    assert not left and answer.continued == longctx.MAX_CONTINUATIONS
    assert answer.text.startswith("부분0 ") and "부분3 " in answer.text and "출력 길이 제한으로 잘렸습니다" in answer.text
    assert seen[1][-1] == {"role": "user", "content": longctx.CONTINUE_TEXT}
    done = [reply("max_tokens", NS(type="text", text="앞 " * 50)), reply("end_turn", NS(type="text", text="끝."))]
    answer, _, _ = run_with(monkeypatch, tmp_path, done)
    assert answer.text == "앞 " * 50 + "끝." and answer.continued == 1


# --- compaction -------------------------------------------------------------------------------

def test_200_exchanges_go_untrimmed_when_no_window_is_known():
    history, sent = pairs(200, 5000), []

    async def ask_once(told):
        sent.append(list(told))
        return "answer", None

    async def summarise(_):
        raise AssertionError("nothing is summarised")

    found, error, used, before, made = asyncio.run(longctx.fitted(ask_once, history, summarise, None, "?"))
    assert (found, error, made) == ("answer", None, None) and sent == [history] and before == 400


def test_an_overflow_summarises_the_older_exchanges_once_and_then_succeeds():
    history, sent, prompts = pairs(10), [], []

    async def ask_once(told):
        sent.append(list(told))
        if len(sent) == 1:
            return None, "API 오류 (HTTP 400): prompt is too long: 250000 tokens > 200000 maximum"
        return "answer", None

    async def summarise(prompt):
        prompts.append(prompt)
        return "요약된 앞부분"

    found, error, used, before, made = asyncio.run(longctx.fitted(ask_once, history, summarise, None, "?"))
    assert (found, error) == ("answer", None) and len(prompts) == 1 and len(sent) == 2
    assert made["turns"] == 6 and made["pairs"] == 6 and made["summary"] == "요약된 앞부분"
    assert used[0]["content"] == longctx.SUMMARY_ASKED.format(n=6)
    assert used[1]["content"].endswith("요약된 앞부분") and used[2:] == history[12:] and before == len(used)
    assert "q0" in prompts[0] and "q5" in prompts[0] and "q6" not in prompts[0]
    assert prompts[0].rstrip().endswith("report 도구의 answer 에 넣어 한 번만 호출하세요. run_sql 은 쓰지 않습니다.")


def test_an_overflow_raised_by_a_cli_and_a_second_overflow_are_said_plainly():
    calls = []

    async def ask_once(told):
        calls.append(len(told))
        raise backends.BackendError("OpenCode가 오류를 알렸습니다: context_length_exceeded")

    async def summarise(_):
        return "요약"

    found, error, *_ = asyncio.run(longctx.fitted(ask_once, pairs(3), summarise, None))
    assert found is None and error == longctx.TOO_BIG and len(calls) == 2
    found, error, _, _, made = asyncio.run(longctx.fitted(ask_once, [], summarise, None))
    assert error == longctx.TOO_BIG and made is None and len(calls) == 3  # nothing earlier to summarise

    async def other(_):
        raise backends.BackendError("로그인이 만료됐습니다")

    with pytest.raises(backends.BackendError):
        asyncio.run(longctx.fitted(other, pairs(3), summarise, None))


def test_a_known_window_summarises_before_asking():
    history, sent = pairs(20, 20_000), []

    async def ask_once(told):
        sent.append(told)
        return "answer", None

    async def summarise(_):
        return "짧은 요약"

    found, _, used, _, made = asyncio.run(longctx.fitted(ask_once, history, summarise, 50_000, "?"))
    assert found == "answer" and made["turns"] == 16 and len(sent) == 1 and len(used) == 2 + 8


# --- no silent truncation ---------------------------------------------------------------------

def test_the_old_length_caps_are_gone_or_raised():
    assert agent.DIGEST_TEXT is None
    assert agent.digest(agent.Answer(text="가" * 300_000)) == "가" * 300_000
    assert not hasattr(chats, "MAX_TEXT") and not hasattr(chats, "HISTORY_EXCHANGES")
    assert not hasattr(chats, "HISTORY_CHARS")
    assert chats.MAX_ENTRIES >= 20_000 and chats.MAX_LINE >= 50 * 1024 * 1024 and chats.EXPORT_ROWS is None
    assert backends.MAX_TEXT_REPLY >= 50_000_000 and web.MAX_QUESTION >= 1_000_000 and web.MAX_ROWS >= 5000
    sources = {name: (ROOT / name).read_text(encoding="utf-8") for name in ("agent.py", "chats.py", "web.py",
                                                                         "chat_share.py")}
    assert "HISTORY_CHARS" not in sources["chats.py"] and "MAX_TEXT]" not in sources["chats.py"]
    assert "<= 4000" not in sources["web.py"] and "1~4000자" not in sources["web.py"]
    assert not re.search(r"text\"?\]?\)?\[:100_000\]", sources["chat_share.py"])


# --- through the web: a long answer, compaction, the person's caps -----------------------------

LONG = "## 아주 긴 답\n\n" + "\n\n".join(f"{n}번째 문단: " + "설명이 이어집니다. " * 40 for n in range(1200))


class Fake:
    def __init__(self, text=LONG, overflow_once=False):
        self.text, self.overflow_once, self.histories, self.extras = text, overflow_once, [], []

    async def ask_cli(self, project, question, history, choice, on_query=None, on_phase=None, **more):
        self.histories.append(list(history))
        self.extras.append(more.get("extra"))
        if self.overflow_once and len(history) > 2 and not longctx.summarised_already(history):
            raise backends.BackendError("OpenCode가 오류를 알렸습니다: maximum context length is 1000000 tokens")
        answer = agent.Answer(text=self.text if question != "짧게" else "짧은 답 " * 100, backend="OpenCode", model="m")
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": agent.digest(answer)}]
        return answer


@pytest.fixture
def fake(monkeypatch):
    def use(**options):
        found = Fake(**options)
        monkeypatch.setattr(backends, "ask_cli", found.ask_cli)
        return found

    monkeypatch.setattr(backends, "current", lambda: (
        {}, backends.Choice("opencode", "corp/llm-a", "settings"), {"ready": True, "reason": None}))
    return use


def settle(c, cid, text):
    reply = ask(c, cid, text)
    assert reply.status_code == 202, reply.text
    return answered(c, cid)


def test_a_500k_answer_is_stored_and_shown_whole(synced, fake):  # noqa: F811
    assert len(LONG) > 500_000
    found = fake()
    cid = new_chat(synced)
    shown = settle(synced, cid, "전부 설명해 줘")
    assert shown["entries"][-1]["text"] == LONG and shown["entries"][-1]["error"] is None
    assert shown["context"]["chars"] >= len(LONG)  # the next question sends it whole
    assert shown["context"]["basis"] == "estimate" and shown["context"]["tokens"] > 300_000
    settle(synced, cid, "이어서")
    assert found.histories[-1][1]["content"] == LONG
    exported = synced.get(f"{CHATS}/{cid}/export.md")
    assert exported.status_code == 200 and LONG.split("\n\n")[-1] in exported.text


def test_the_footer_is_of_the_same_moment_as_the_entries(synced, fake, monkeypatch):  # noqa: F811
    """The footer is measured in a worker thread; an answer recorded meanwhile must not leave a reply that
    shows the answer with the footer of before it (CI on Windows: chars 0 next to a 542,499-char answer)."""
    found = fake(text="가나다" * 1000)
    slow = found.ask_cli

    async def ask_cli(*args, **kwargs):
        await asyncio.sleep(0.4)  # the page looks while it answers
        return await slow(*args, **kwargs)

    monkeypatch.setattr(backends, "ask_cli", ask_cli)
    original, held = web.context_of, []

    def late(store, cid, settings, choice):
        seen = original(store, cid, settings, choice)
        if not held and not store.entries(cid):  # measured before the answer: it lands before this returns
            held.append(True)
            for _ in range(200):
                if store.entries(cid):
                    break
                time.sleep(0.02)
        return seen

    monkeypatch.setattr(web, "context_of", late)
    cid = new_chat(synced)
    shown = settle(synced, cid, "짧은 질문")
    assert held and shown["entries"][-1]["text"] == "가나다" * 1000
    assert shown["context"]["chars"] >= 3000 and shown["context"]["turns"] == 1


def test_an_overflow_through_the_web_is_summarised_once_and_marked(synced, fake, monkeypatch):  # noqa: F811
    found = fake(text="답입니다", overflow_once=True)
    prompts = []

    async def summarise(choice, prompt):
        prompts.append(prompt)
        return "앞부분 요약"

    monkeypatch.setattr(longctx, "summarise_with", summarise)
    cid = new_chat(synced)
    for n in range(2):
        settle(synced, cid, f"질문{n}")
    shown = settle(synced, cid, "질문2")
    entry = shown["entries"][-1]
    assert entry["error"] is None and len(prompts) == 1
    first = shown["entries"][0]["id"]
    # Two earlier exchanges only: both are summarised (fewer than KEEP_RECENT are not kept word for word)
    assert entry["compacted"] == {"turns": 2, "summary": "앞부분 요약", "upto": shown["entries"][1]["id"]}
    assert first and [e["question"] for e in shown["entries"]] == ["질문0", "질문1", "질문2"]  # originals kept
    assert found.histories[-1][:1] == [{"role": "user", "content": longctx.SUMMARY_ASKED.format(n=2)}]
    settle(synced, cid, "질문3")  # the summary is reused: no second summary
    assert len(prompts) == 1 and found.histories[-1][0]["content"] == longctx.SUMMARY_ASKED.format(n=2)
    assert [m["content"] for m in found.histories[-1][2::2]] == ["질문2"]


def test_the_persons_caps_are_honoured(synced, fake, monkeypatch):  # noqa: F811
    found = fake()
    limits = longctx.update(None, {"mode": "custom", "answer_chars": 1000, "history_turns": 1})
    monkeypatch.setattr(backends, "load_settings", lambda: ({**backends.defaults(), "length": limits}, None))
    cid = new_chat(synced)
    settle(synced, cid, "하나")
    shown = settle(synced, cid, "둘")
    entry = shown["entries"][-1]
    assert entry["text"].startswith(LONG[:1000]) and "설정한 길이 제한 1,000자에서 줄였습니다" in entry["text"]
    assert entry["length_cut"] == 1000 and len(entry["text"]) < 1200
    assert "1,000자 이내" in found.extras[-1].notes[-1]
    settle(synced, cid, "셋")
    assert [m["content"] for m in found.histories[-1][::2]] == ["둘"]  # one earlier exchange


def test_a_long_question_is_taken(synced, fake):  # noqa: F811
    fake()
    cid = new_chat(synced)
    assert ask(synced, cid, "가" * 50_000).status_code == 202
    answered(synced, cid)
    assert ask(synced, cid, "가" * (web.MAX_QUESTION + 1)).status_code == 400
    assert show(synced, cid)["entries"][0]["question"] == "가" * 50_000


def test_an_overflow_through_the_web_is_learned_per_connection_and_model(synced, fake, monkeypatch):  # noqa: F811
    from askdb import ctxwindow

    fake(text="답", overflow_once=True)

    async def summarise(choice, prompt):
        return "요약"

    monkeypatch.setattr(longctx, "summarise_with", summarise)
    cid = new_chat(synced)
    for n in range(3):
        settle(synced, cid, f"q{n}")
    found = ctxwindow.resolve({}, ctxwindow.read_state(), "opencode", "corp/llm-a")
    assert (found["tokens"], found["source"]) == (1_000_000, "learned")
    shown = show(synced, cid)["context"]
    assert shown["window"] == 1_000_000 and shown["source_label"] == "학습한 값" and shown["step"] == "ok"


def test_summarise_now_and_continue_in_a_new_conversation(synced, fake, monkeypatch):  # noqa: F811
    fake(text="답입니다")
    prompts = []

    async def summarise(choice, prompt):
        prompts.append(prompt)
        return f"요약 {len(prompts)}"

    monkeypatch.setattr(longctx, "summarise_with", summarise)
    cid = new_chat(synced, title="매출 분석")
    for n in range(6):
        settle(synced, cid, f"질문{n}")
    reply = post(synced, f"{CHATS}/{cid}/compact", {})
    assert reply.status_code == 200, reply.text
    entry = reply.json()["entry"]
    assert entry["kind"] == "summary" and entry["compacted"]["turns"] == 2 and entry["text"] == "요약 1"
    assert entry["question"] == "앞부분 2개 대화를 요약해 이어갑니다"
    entries = show(synced, cid)["entries"]
    assert len(entries) == 7 and entry["compacted"]["upto"] == entries[1]["id"]  # originals kept
    settle(synced, cid, "다음")
    reply = post(synced, f"{CHATS}/{cid}/continue", {})
    assert reply.status_code == 201, reply.text
    new = reply.json()["node"]
    assert new["title"] == "매출 분석 (이어서)"
    first = show(synced, new["id"])["entries"][0]
    assert first["kind"] == "summary" and first["continued_from"] == cid and first["text"] == "요약 2"
    assert "질문0" not in prompts[1] and "요약 1" in prompts[1] and "다음" in prompts[1]  # the summary went on
    assert len(show(synced, cid)["entries"]) == 8  # the old conversation is left as it was
