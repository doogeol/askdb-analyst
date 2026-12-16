"""askdb/koguard.py: the Korean output guard (detector, deterministic repair, rewrite check,
reasoning split, stream buffer, thresholds, escalation and settings). Corpora: koguard_corpus.py."""
from __future__ import annotations

import time
from collections import Counter

import pytest

import koguard_corpus as corpus
from askdb import koguard as kg
from askdb.koguard import Context, Report, Run

HIGH = Context(sensitivity="high")


@pytest.fixture(autouse=True)
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CONFIG_DIR", str(tmp_path))
    return tmp_path


def numbers(text):
    return Counter(kg._NUMBER.findall(text))


def citations(text):
    return Counter(kg._CITE.findall(text))


def code(text):
    return kg._code_blocks(text)


def clean_everywhere(text, context=None):
    report = kg.detect(text, context)
    outcome = kg.process(text, context)
    return not report.runs and not report.garbage and outcome.text == text and not outcome.left.runs \
        and not outcome.left.garbage and not outcome.fixes


# --- detector ------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,kind", corpus.DETECTOR, ids=[f"{k}-{i}" for i, (_, k) in enumerate(corpus.DETECTOR)])
def test_detector_finds_each_kind(text, kind):
    report = kg.detect(text)
    if kind == "garbage":
        assert report.garbage, repr(text)
    else:
        assert any(run.script == kind for run in report.runs), (repr(text), report.runs)


def test_runs_name_the_script_and_place():
    text = "결과는 とても 좋고 分析 끝"
    runs = kg.detect(text).runs
    assert [(r.script, r.text) for r in runs] == [("kana", "とても"), ("han", "分析")]
    assert all(text[r.start:r.end] == r.text for r in runs)


def test_mixed_script_run_is_split_per_script():
    runs = kg.detect("이 기능은 便利です 입니다").runs
    assert [(r.script, r.text) for r in runs] == [("han", "便利"), ("kana", "です")]


@pytest.mark.parametrize("text", corpus.DETECTOR_SJIS_KOREAN)
def test_korean_read_as_shift_jis_is_not_taken_for_clean_text(text):
    report = kg.detect("결과 " + text)
    assert report.runs or report.garbage
    assert kg.process("결과 " + text, HIGH).needs_rewrite


def test_mojibake_decodes_back_exactly():
    phrases = []
    for phrase in corpus.MOJIBAKE_ROUND_TRIP:
        try:
            phrases.append((phrase, phrase.encode("utf-8").decode("cp1252")))
        except UnicodeDecodeError:
            continue
    assert len(phrases) >= 3
    for phrase, broken in phrases:
        assert kg.detect(f"결과: {broken} 확인").garbage
        outcome = kg.process(f"결과: {broken} 확인")
        assert outcome.text == f"결과: {phrase} 확인"
        assert outcome.fixes["garbage"] >= 1 and not outcome.left.garbage


def test_lossy_mojibake_is_still_reported():
    broken = "매출 증가".encode("utf-8").decode("cp1252", errors="replace")
    assert "\ufffd" in broken
    outcome = kg.process(f"결과: {broken} 확인")
    assert "\ufffd" not in outcome.text
    assert outcome.fixes["garbage"] >= 1
    assert outcome.left.garbage  # what could not be read back stays marked


def test_controls_and_invisible_marks_are_removed():
    text = "매출\u200b이 \u202e증가\ufeff했습니다\ufffd. 끝\ud800"
    outcome = kg.process(text)
    assert outcome.text == "매출이 증가했습니다. 끝"
    assert outcome.fixes["garbage"] == 5


def test_repeats_collapse():
    assert kg.process("좋아요 " * 8 + "끝").text == "좋아요 끝"
    assert kg.process("같은 줄입니다\n같은 줄입니다\n같은 줄입니다\n끝").text == "같은 줄입니다\n끝"
    assert kg.process("하" * 15).text == "하하하"


def test_overlapping_repeats_do_not_scramble_the_text():
    text = "웃음 " + "ㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋ " * 6 + "끝"
    out = kg.process(text).text
    assert out.startswith("웃음 ") and out.endswith(" 끝")
    assert out.count(" ") == 2


def test_long_run_without_space_is_garbage_but_a_url_is_not():
    assert kg.detect("가" * 130).garbage
    url = "https://example.com/" + "a" * 150
    assert not kg.detect(f"주소는 {url} 입니다").garbage


def test_repeated_code_lines_are_not_reported():
    text = "예시입니다.\n\n```python\nx = 0\nx = 0\nx = 0\n```\n\n```\nok ok ok ok ok ok ok\n```"
    assert clean_everywhere(text)


# --- allow rules ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "```python\nresult = analyze('分析')  # とても\n```\n위 코드를 실행합니다.",
    "`分析()` 함수를 호출합니다.",
    "```sql\nSELECT 名前, 金額 FROM 注文 WHERE 状態 = 'OK';\n```",
    "```mermaid\ngraph TD\n  A[分析] --> B[報告]\n```",
    "```chart\n{\"title\": \"月次売上\", \"y\": [1, 2]}\n```",
    "> 原文: 分析結果は良好だった。\n\n요약하면 결과가 좋았습니다.",
    "원문 제목은 「データ分析」입니다.",
    "그는 “分析”이라는 단어를 썼습니다.",
    "자세한 내용은 https://example.com/分析/report 를 보세요.",
    "파일은 /data/分析/sales.csv 에 있습니다.",
    "파일 C:\\報告\\q3.xlsx 를 열었습니다.",
    "orders.数量 컬럼의 합계는 120입니다.",
    "user_名前 필드는 비어 있습니다.",
    "<!-- 分析 메모 -->\n결과는 좋습니다.",
])
def test_protected_spans_are_never_flagged_or_changed(text):
    assert clean_everywhere(text), (kg.detect(text), kg.process(text).text)


def test_ascii_identifiers_and_paths_are_protected():
    text = "sales.amount 와 customer_id, reports/q3.xlsx 를 썼습니다."
    spans = kg.protected_spans(text)
    covered = {text[a:b] for a, b in spans}
    assert {"sales.amount", "customer_id"} <= covered
    assert any("reports/q3.xlsx" in part for part in covered)


def test_the_questions_own_script_is_allowed():
    assert not kg.detect("分析 요청을 받았습니다", Context(question="分析해 줘")).runs
    assert not kg.detect("Привет 라는 인사", Context(question="Привет 은 무슨 뜻이야?")).runs
    assert kg.detect("Привет 라는 인사", Context(question="인사말 알려 줘")).runs


def test_a_term_the_evidence_holds_is_allowed():
    context = Context(evidence=("東京電力の年次報告書",))
    assert not kg.detect("東京電力의 보고서에 따르면", context).runs
    assert kg.process("東京電力의 보고서에 따르면", context).text == "東京電力의 보고서에 따르면"
    assert kg.detect("東京電力의 보고서에 따르면").runs


def test_gloss_setting():
    assert kg.process("분석(分析) 결과입니다", Context(gloss=True)).text == "분석(分析) 결과입니다"
    assert not kg.detect("분석(分析) 결과입니다", Context(gloss=True)).runs
    outcome = kg.process("분석(分析) 결과입니다", Context(gloss=False))
    assert outcome.text == "분석 결과입니다" and outcome.fixes["han"] == 1
    # a parenthesis that does not read as the word before it is not a gloss
    assert kg.detect("결과(分析) 입니다", Context(gloss=True)).runs


def test_language_any_allows_everything():
    context = Context(language="any")
    text = "데이터를 分析합니다. とても 좋습니다. Привет"
    assert not kg.detect(text, context).runs
    outcome = kg.process(text, context)
    assert outcome.text == text and not outcome.needs_rewrite


def test_language_follow_with_a_japanese_question():
    context = Context(language="follow", question="売上の要約をお願いします")
    text = "売上は前年比で12%増加しました。"
    assert not kg.detect(text, context).runs
    assert kg.process(text, context).text == text
    # a Korean question under 'follow' is guarded as usual
    assert kg.detect(text, Context(language="follow", question="매출 요약해 줘")).runs


def test_question_language():
    assert kg.question_language("매출 요약해 줘") == "ko"
    assert kg.question_language("売上の要約をお願いします") == "ja"
    assert kg.question_language("销售总结") == "zh"
    assert kg.question_language("Summarize the sales") == "en"
    assert kg.question_language("") == "ko"


# --- curated hanja -------------------------------------------------------------------------------

@pytest.mark.parametrize("before,after", [
    ("데이터를 分析합니다", "데이터를 분석합니다"),
    ("理由는 다음과 같습니다", "이유는 다음과 같습니다"),
    ("效率的인 방법입니다", "효율적인 방법입니다"),
    ("比率이 높습니다", "비율이 높습니다"),
    ("確率이 낮습니다", "확률이 낮습니다"),
    ("매출이 增加했습니다", "매출이 증가했습니다"),
    ("매출 增长률", "매출 증가률"),
    ("총 3个 지역", "총 3개 지역"),
    ("결과，매출이 늘었습니다。", "결과, 매출이 늘었습니다."),
    ("我们는 검토했습니다", "우리는 검토했습니다"),
    ("매출 증가的 원인", "매출 증가의 원인"),
])
def test_hanja_round_trip(before, after):
    assert kg.process(before).text == after


def test_readings_and_initial_sound_rule():
    table = kg.readings()
    assert table["分"][0] == "분" and table["析"][0] == "석"
    assert kg.read_han("理由", True) == "이유" and kg.read_han("理由", False) == "리유"
    assert kg.read_han("效率", True) == "효율" and kg.read_han("法律", True) == "법률"
    assert kg.read_han("羅列", True) == "나열"


def test_unknown_ideograph_is_left_alone():
    rare = "龘"
    assert rare not in kg.readings()
    assert kg.read_han(rare + "析", True) is None
    outcome = kg.process(f"데이터를 {rare}析합니다")
    assert outcome.text == f"데이터를 {rare}析합니다"
    assert [r.text for r in outcome.left.runs] == [rare + "析"]


def test_runs_longer_than_four_are_left_for_the_rewrite():
    text = "데이터를 分析中心部分析합니다"
    outcome = kg.process(text)
    assert outcome.text == text
    assert outcome.needs_rewrite  # normal: a run of 4 or more is worth the rewrite


def test_han_next_to_no_hangul_is_not_read():
    outcome = kg.process("因此 예산을 늘립니다")
    assert outcome.text == "因此 예산을 늘립니다"
    assert [r.text for r in outcome.left.runs] == ["因此"]


def test_fullwidth_signs_next_to_code_leave_the_code_alone():
    outcome = kg.process("결과，`f(a , b)` 와 `x  =  1` 입니다。")
    assert outcome.text == "결과, `f(a , b)` 와 `x  =  1` 입니다."
    assert kg.process("값（단위：원）은 다음과 같다。").text == "값(단위: 원)은 다음과 같다."


def test_fullwidth_signs_in_a_line_without_hangul_are_kept():
    assert kg.process("Price，100。").text == "Price，100。"


# --- reasoning -----------------------------------------------------------------------------------

@pytest.mark.parametrize("sent,answer", [
    ("<think>Let me think about it.</think>매출은 120억 원입니다.", "매출은 120억 원입니다."),
    ("</think>\n매출은 120억 원입니다.", "매출은 120억 원입니다."),
    ("Thinking Process:\nThe user asks about sales.\n\nFinal Answer\n매출은 120억 원입니다.", "매출은 120억 원입니다."),
    ("Thinking Process:\nThe user asks about sales.\n\n매출은 120억 원입니다.", "매출은 120억 원입니다."),
    ("**Final Answer**\n\n매출은 120억 원입니다.", "매출은 120억 원입니다."),
    ("Final Answer: 매출은 120억 원입니다.", "매출은 120억 원입니다."),
])
def test_split_reasoning(sent, answer):
    assert kg.split_reasoning(sent)[0] == answer
    outcome = kg.process(sent)
    assert outcome.text == answer and outcome.fixes["reasoning"] == 1


def test_reasoning_inside_code_is_kept():
    text = "예시:\n\n```\nThinking Process:\nstep one\n```\n\n끝입니다."
    assert kg.process(text).text == text


def test_unclosed_think_after_an_answer_is_cut():
    answer, reasoning = kg.split_reasoning("매출은 120억 원입니다.\n<think>more thoughts")
    assert answer == "매출은 120억 원입니다.\n" or answer.strip() == "매출은 120억 원입니다."
    assert "more thoughts" in reasoning


# --- repair verification -------------------------------------------------------------------------

BEFORE = ("Q3 매출은 1,200억 원입니다 [1]. 이 결과는 지역별 판매 기록과 고객 기록을 함께 살펴본 것입니다. 便利です 그리고 `SELECT name FROM t` 를 실행했습니다. "
          "자료: https://a.example/r\n\n| 지역 | 매출 |\n|---|---|\n| 서울 | 500 |\n")
GOOD = ("Q3 매출은 1,200억 원입니다 [1]. 이 결과는 지역별 판매 기록과 고객 기록을 함께 살펴본 것입니다. 편리합니다 그리고 `SELECT name FROM t` 를 실행했습니다. "
        "자료: https://a.example/r\n\n| 지역 | 매출 |\n|---|---|\n| 서울 | 500 |\n")


def reply(text, fence="F7"):
    return f"다시 쓴 답변입니다.\n<<<{fence}\n{text}\n{fence}>>>"


def test_rewrite_prompt_and_unwrap():
    prompt = kg.rewrite_prompt(BEFORE, "F7")
    assert "<<<F7\n" + BEFORE in prompt and "F7>>>" in prompt
    assert kg.unwrap(reply(GOOD), "F7") == GOOD.strip("\n")
    assert kg.unwrap("<think>hmm</think>" + reply(GOOD), "F7") == GOOD.strip("\n")


def test_a_faithful_rewrite_is_accepted():
    outcome = kg.process(BEFORE, HIGH)
    assert outcome.needs_rewrite
    assert kg.verify(outcome.text, GOOD) is None
    accepted = kg.accept_rewrite(outcome, reply(GOOD), "F7", HIGH)
    assert accepted is not outcome
    assert accepted.text == GOOD.strip("\n")
    assert accepted.rewritten == Counter({"han": 1, "kana": 1})
    assert not accepted.needs_rewrite and not accepted.left.runs
    assert accepted.original == BEFORE
    assert "한자 1곳 재작성" in kg.notice(accepted) and "일본어 1곳 재작성" in kg.notice(accepted)


@pytest.mark.parametrize("why,after", [
    ("numbers", GOOD.replace("1,200", "1,300")),
    ("code", GOOD.replace("SELECT name", "SELECT nam")),
    ("citations", GOOD.replace("[1]", "(1)")),
    ("table", GOOD.replace("| 지역 | 매출 |\n|---|---|\n| 서울 | 500 |", "| 지역 매출 |\n|---|\n| 서울 500 |")),
    ("urls", GOOD.replace("https://a.example/r", "https://b.example/r")),
    ("length", GOOD + "\n\n덧붙이는 설명입니다. " * 12),
    ("length", "Q3 매출 1,200억 [1] `SELECT name FROM t` https://a.example/r\n\n| 지역 | 매출 |\n|---|---|\n| 서울 | 500 |"),
    ("still_stray", GOOD.replace("편리합니다", "とても 편리합니다")),
    ("empty", "   \n"),
])
def test_each_violation_is_refused_and_the_deterministic_result_kept(why, after):
    outcome = kg.process(BEFORE, HIGH)
    assert kg.verify(outcome.text, after, HIGH) == why
    kept = kg.accept_rewrite(outcome, reply(after), "F7", HIGH)
    assert kept is outcome and kept.text == outcome.text and kept.needs_rewrite


def test_length_bounds_are_35_percent():
    base = "가" * 100
    assert kg.verify(base, "나" * 135) is None and kg.verify(base, "나" * 65) is None
    assert kg.verify(base, "나" * 136) == "length" and kg.verify(base, "나" * 64) == "length"


def test_notice_wording():
    outcome = kg.process("데이터를 分析하고 결과를 整理합니다. とても 좋습니다", HIGH)
    assert outcome.fixes["han"] == 2
    words = kg.notice(outcome)
    assert words.startswith("언어 점검: ")
    assert "한자 2곳 자동 수정" in words
    assert "수정하지 못한 부분 1곳(표시됨)" in words
    assert kg.notice(kg.process("평범한 문장입니다.")) == ""
    assert "생각 과정 숨김" in kg.notice(kg.process("<think>x</think>답입니다."))


def test_summary():
    assert kg.process("평범한 문장입니다.").summary() is None
    summary = kg.process("<think>secret plan</think>\n데이터를 分析합니다").summary()
    assert summary["fixed"] == {"reasoning": 1, "han": 1}
    assert summary["left"] == 0 and summary["left_scripts"] == []
    assert "original" in summary
    assert "<think>" not in summary["original"] and "</think>" not in summary["original"]
    assert "[생각 과정 생략]" in summary["original"]
    # unclosed tags are not shown either
    summary = kg.process("</think>\n데이터를 分析합니다").summary()
    assert "think>" not in summary["original"]
    # found but not changed: no 'original'
    unchanged = kg.process("因此 예산을 늘립니다").summary()
    assert unchanged["left"] == 1 and unchanged["left_scripts"] == ["han"] and "original" not in unchanged


# --- streaming -----------------------------------------------------------------------------------

def joined(parts):
    return "".join(text for text, _ in parts)


def test_stream_holds_a_sentence_until_its_end():
    guard = kg.StreamGuard(Context())
    assert guard.feed("매출이 늘었습니다. 데이터를 ", 0) == [("매출이 늘었습니다. 데이터를 ", "ok")]
    assert guard.feed("分", 10) == []
    assert guard.feed("析합니", 20) == []
    assert guard.feed("다. 다음", 30) == [("분석합니다.", "ok"), (" 다음", "ok")]
    assert guard.flush() == []


def test_stream_lets_a_held_sentence_go_after_hold_ms():
    guard = kg.StreamGuard(Context())
    assert guard.feed("매출은 分析", 0) == []
    assert guard.feed("중", 300) == []
    assert guard.feed("", 599) == []
    assert guard.feed("", 600) == [("매출은 분석중", "ok")]


def test_stream_passes_what_came_before_the_stray_sentence():
    guard = kg.StreamGuard(Context())
    out = guard.feed("첫 문장입니다. 둘째 文", 0)
    assert out == [("첫 문장입니다.", "ok")]


def test_stream_marks_what_cannot_be_repaired():
    guard = kg.StreamGuard(Context())
    out = guard.feed("결과는 便利です라고", 0) + guard.feed(" 했다.", 5) + guard.flush()
    assert ("便利", "stray") in out and ("です", "stray") in out
    assert joined(out) == "결과는 便利です라고 했다."


def test_stream_with_an_allowed_script_and_a_stray_one():
    guard = kg.StreamGuard(Context(question="分析해 줘"))
    out = guard.feed("分析 결과 とても 좋다.", 0) + guard.flush()
    assert out == [("分析 결과 ", "ok"), ("とても", "stray"), (" 좋다.", "ok")]


def test_stream_passes_code_fences_untouched():
    guard = kg.StreamGuard(Context())
    chunks = ["코드:\n```python\n", "x = 分析값()  # とても\n", "print(x)\n```\n", "끝 分析합니다."]
    out = []
    for i, chunk in enumerate(chunks):
        out += guard.feed(chunk, i)
    out += guard.flush()
    assert joined(out) == "코드:\n```python\nx = 分析값()  # とても\nprint(x)\n```\n끝 분석합니다."
    assert all(kind == "ok" for _, kind in out)


def test_stream_fence_marker_cut_across_chunks():
    guard = kg.StreamGuard(Context())
    out = guard.feed("설명\n``", 0) + guard.feed("`python\nprint(分析값)\n", 1) + guard.feed("```\n끝 分析합니다.", 2)
    out += guard.flush()
    assert joined(out) == "설명\n```python\nprint(分析값)\n```\n끝 분석합니다."


def test_stream_of_clean_text_equals_the_processed_text():
    text = "\n\n".join(corpus.CLEAN_ANSWERS)
    for size in (1, 3, 17, 64):
        guard = kg.StreamGuard(Context())
        out = []
        for i in range(0, len(text), size):
            out += guard.feed(text[i:i + size], i)
        out += guard.flush()
        assert joined(out) == kg.process(text).text == text
        assert all(kind == "ok" for _, kind in out)


def test_stream_time_is_linear():
    sentence = "데이터를 分析한 결과 매출은 1,250억 원입니다. 고객 수는 늘었습니다. "

    def run(total):
        text = (sentence * (total // len(sentence) + 1))[:total]
        guard = kg.StreamGuard(Context())
        started, now, out = time.perf_counter(), 0.0, []
        for i in range(0, len(text), 7):
            out += guard.feed(text[i:i + 7], now)
            now += 5
        out += guard.flush()
        return time.perf_counter() - started, joined(out)

    small, _ = run(100_000)
    large, out = run(200_000)
    assert "分析" not in out and "분석" in out
    assert large < 3 * small + 0.1, (small, large)
    assert large < 10


# --- thresholds ----------------------------------------------------------------------------------

def report(runs, letters):
    return Report(runs=[Run("han", text, 0, len(text)) for text in runs], letters=letters)


def test_report_above():
    assert not Report().above("high")
    one_short = report(["分"], 1000)
    assert one_short.above("high") and not one_short.above("normal") and not one_short.above("low")
    assert report(["分", "析"], 1000).above("normal") and not report(["分", "析"], 1000).above("low")
    assert report(["分析中心"], 1000).above("normal")
    assert report(["分"], 50).above("normal")  # 2% of the letters
    assert report(["分"] * 5, 10_000).above("low")
    assert report(["分"], 20).above("low")  # 5%


def test_effective_sensitivity():
    assert kg.effective_sensitivity("auto", "qwen3.8-instruct") == "high"
    assert kg.effective_sensitivity("auto", "Qwen4-32B") == "high"
    assert kg.effective_sensitivity("auto", "llama-3.1") == "normal"
    assert kg.effective_sensitivity("auto", None) == "normal"
    assert kg.effective_sensitivity("low", "qwen3.8") == "low"
    assert kg.is_qwen("QWEN-coder") and not kg.is_qwen("")


# --- escalation ----------------------------------------------------------------------------------

def test_drift_window_and_often(config_dir):
    key = kg.model_key("ollama", "qwen3.8")
    assert kg.drift_of(key) == {"drifted": 0, "of": 0, "often": False}
    for drifted in [True, False, True]:
        kg.record_drift(key, drifted)
    assert kg.drift_of(key) == {"drifted": 2, "of": 3, "often": False}
    kg.record_drift(key, True)
    assert kg.drift_of(key)["often"]
    for _ in range(25):
        kg.record_drift(key, False)
    assert kg.drift_of(key) == {"drifted": 0, "of": 20, "often": False}
    assert key in kg.drift_of()
    assert (config_dir / "koguard.json").exists()


def test_wants_tail():
    assert kg.wants_tail("ko", "매출 요약해 줘", "qwen3.8", often=False)
    assert not kg.wants_tail("ko", "매출 요약해 줘", "llama-3.1", often=False)
    assert kg.wants_tail("ko", "매출 요약해 줘", "llama-3.1", often=True)
    assert not kg.wants_tail("any", "매출 요약해 줘", "qwen3.8", often=True)
    assert not kg.wants_tail("follow", "売上の要約をお願いします", "qwen3.8", often=True)
    assert kg.wants_tail("follow", "매출 요약해 줘", "qwen3.8", often=False)


def test_asked_and_note():
    assert kg.asked("질문", True) == "질문" + kg.TAIL
    assert kg.asked("질문", False) == "질문"
    assert kg.note("ko") == kg.LANGUAGE_NOTE and kg.note("follow") == kg.FOLLOW_NOTE and kg.note("any") == ""


# --- settings ------------------------------------------------------------------------------------

def test_settings_defaults_and_round_trip(config_dir):
    assert kg.load_settings() == {"language": "ko", "sensitivity": "auto", "gloss": False, "repair": True}
    saved = kg.save_settings({"language": "follow", "gloss": True})
    assert saved == {"language": "follow", "sensitivity": "auto", "gloss": True, "repair": True}
    assert kg.load_settings() == saved
    kg.record_drift("x|y", True)  # the drift counter shares the file and keeps the settings
    assert kg.load_settings() == saved


@pytest.mark.parametrize("bad", [
    {"language": "en"}, {"sensitivity": "max"}, {"gloss": "yes"}, {"repair": 1}, ["language"], None,
])
def test_check_settings_rejects_bad_values(bad):
    with pytest.raises(ValueError):
        kg.check_settings(bad)
    with pytest.raises(ValueError):
        kg.save_settings(bad)


def test_bad_or_broken_file_gives_defaults(config_dir):
    (config_dir / "koguard.json").write_text("{not json", encoding="utf-8")
    assert kg.load_settings() == kg.DEFAULTS
    (config_dir / "koguard.json").write_text('{"language": "klingon", "gloss": true}', encoding="utf-8")
    assert kg.load_settings() == kg.DEFAULTS


def test_check_settings_keeps_only_known_keys():
    assert kg.check_settings({"language": "any", "other": 1}) == {"language": "any"}


def test_per_chat_language(tmp_path):
    local = tmp_path / "proj"
    assert kg.chat_language(local, "c1") is None
    kg.set_chat_language(local, "c1", "any")
    kg.set_chat_language(local, "c2", "follow")
    assert kg.chat_language(local, "c1") == "any" and kg.chat_language(local, "c2") == "follow"
    kg.set_chat_language(local, "c1", None)
    assert kg.chat_language(local, "c1") is None and kg.chat_language(local, "c2") == "follow"
    with pytest.raises(ValueError):
        kg.set_chat_language(local, "c1", "en")


# --- the Qwen corpus -----------------------------------------------------------------------------

def test_qwen_corpus_size():
    assert len(corpus.QWEN) == 40


@pytest.mark.parametrize("index", range(len(corpus.QWEN)))
def test_qwen_drift_is_fixed_or_flagged(index):
    sent, answer = corpus.QWEN[index]
    assert kg.detect(sent).runs or kg.detect(sent).garbage or kg.split_reasoning(sent)[0] != sent \
        or kg._FULLWIDTH_RE.search(sent), "each sample drifts somehow"
    outcome = kg.process(sent, HIGH)
    left = kg.detect(outcome.text, HIGH)
    fixed = not left.runs and not left.garbage
    assert fixed or outcome.needs_rewrite, (outcome.text, left)
    assert fixed == (not outcome.needs_rewrite)
    for marker in ("<think>", "</think>", "Thinking Process", "Final Answer"):
        assert marker not in outcome.text
    assert numbers(outcome.text) == numbers(answer)
    assert code(outcome.text) == code(answer)
    assert citations(outcome.text) == citations(answer)
    assert kg._table_shape(outcome.text) == kg._table_shape(answer)
    if index in corpus.QWEN_EXPECTED:
        assert outcome.text == corpus.QWEN_EXPECTED[index]
        assert fixed


def test_qwen_corpus_is_mostly_fixed_without_the_rewrite():
    fixed = sum(1 for sent, _ in corpus.QWEN if not kg.process(sent, HIGH).needs_rewrite)
    assert fixed >= 28


# --- no false positives --------------------------------------------------------------------------

@pytest.mark.parametrize("index", range(len(corpus.CLEAN_ANSWERS)))
def test_clean_answers_are_byte_identical(index):
    text = corpus.CLEAN_ANSWERS[index]
    assert clean_everywhere(text), (kg.detect(text), kg.process(text).text)
    assert clean_everywhere(text, HIGH)


def test_normal_sentences_have_no_false_positives():
    failed = [s for s in corpus.NORMAL if not clean_everywhere(s, HIGH)]
    assert not failed
    assert clean_everywhere(" ".join(corpus.NORMAL), HIGH)
    assert clean_everywhere("\n".join(corpus.NORMAL), HIGH)


@pytest.mark.parametrize("text,evidence", corpus.JAPANESE_SOURCE)
def test_japanese_source_summaries(text, evidence):
    assert clean_everywhere(text, Context(evidence=evidence, sensitivity="high"))


def test_evidence_does_not_hide_a_word_it_lacks():
    text, evidence = corpus.JAPANESE_SOURCE[4]
    assert kg.detect(text + " 非常", Context(evidence=evidence)).runs


# --- performance ---------------------------------------------------------------------------------

def _megabyte(seed: int) -> str:
    para = ("## 3분기 매출 요약\n\n3분기 매출은 1,234억 원으로 전년 대비 12.5% 증가했습니다 [1]. 주요 원인은 데이터를 "
            "分析한 결과 신규 고객 유입이며, `orders.amount` 컬럼 기준입니다.\n\n```sql\nSELECT region, SUM(amount) "
            "FROM orders GROUP BY 1;\n```\n\n| 지역 | 매출 |\n|---|---|\n| 서울 | 500 |\n| 부산 | 300 |\n\n"
            "결과，효율이 높아졌습니다。 자세한 내용은 https://example.com/report 를 참고하세요. "
            "Python과 DuckDB로 집계했고 응답 시간은 120ms입니다.\n\n")
    text = f"{seed}번째 실행\n\n" + para * (1_000_000 // len(para.encode("utf-8")) + 1)
    return text.encode("utf-8")[:1_000_000].decode("utf-8", "ignore")


def _best_of_three(work):
    best = float("inf")
    for seed in range(3):
        text = _megabyte(seed)  # a new text each time: nothing is reused from a cache
        started = time.perf_counter()
        work(text)
        best = min(best, time.perf_counter() - started)
    return best


def test_process_a_megabyte_quickly():
    assert len(_megabyte(0).encode("utf-8")) >= 999_990
    outcome = kg.process(_megabyte(9))
    assert "分析" not in outcome.text and "，" not in outcome.text
    assert _best_of_three(kg.process) < 1.0  # linear; a Windows runner takes about 0.33 s


def test_detect_a_megabyte_quickly():
    assert _best_of_three(kg.detect) < 1.0  # linear; a Windows runner takes about 0.22 s


def test_lazy_spans_answer_like_the_full_spans():
    texts = [*corpus.CLEAN_ANSWERS, *(sent for sent, _ in corpus.QWEN), *(t for t, _ in corpus.JAPANESE_SOURCE),
             "```\n分析\n```\n<!-- a\nb -->\n`x` orders.数量 /a/b.csv \"인용 分析\" 끝\n> 分析"]
    for text in texts:
        lazy, full = kg._spans_for(text), kg._Spans(kg.protected_spans(text))
        for start in range(len(text)):
            for end in (start + 1, start + 3, start + 12):
                if end <= len(text):
                    assert lazy.covers(start, end) == full.covers(start, end), (text, start, end)


def test_one_long_line_is_not_quadratic():
    line = "매출은 늘었습니다，데이터를 分析했습니다。" * 30_000  # 660,000 chars, no line break
    started = time.perf_counter()
    outcome = kg.process(line)
    assert time.perf_counter() - started < 1.5
    assert "，" not in outcome.text and "分析" not in outcome.text
    started = time.perf_counter()
    kg.process("결과" + " " * 200_000 + "끝，")
    assert time.perf_counter() - started < 2.0  # linear; room for a slow CI runner
