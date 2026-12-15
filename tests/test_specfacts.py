"""The answer frame, gates, retrieval checks, the one rewrite (docs/design-spec-trust.md §2, §3.4, §4)."""
import pytest

import specfix
from askdb import specfacts


@pytest.fixture(scope="module")
def con():
    return specfix.spec()


def test_field_question_becomes_fact_rows_without_a_model(con):
    frame = specfacts.build(con, "FOO_MODE 의 비트와 값은?")
    assert frame.intents == ["value"] and frame.resolved == ["FOO_MODE"] and not frame.unresolved
    row = frame.rows[0]
    assert "00170h[3:2] FOO_MODE RW reset 00b" in row.text and "01b=low power" in row.text
    assert row.section == "3" and row.page == 10 and row.n == 1
    assert frame.label.endswith("v1.5 기준")  # one edition, said


def test_unresolved_name_is_asked_with_candidates_before_any_model(con):
    frame = specfacts.build(con, "FOO_ENABEL 은 몇 비트?")
    assert frame.unresolved[0]["candidates"][0].startswith("FOO_ENABLE(00170h[0])")
    gate = specfacts.gate(frame)
    assert gate.kind == "ask" and "FOO_ENABEL" in gate.text and "중 하나입니까?" in gate.text
    other = specfacts.gate(specfacts.build(con, "ZQ_NOTHING 은?"))
    assert other.kind == "ask" and "이 문서에 없는 이름" in other.text


def test_no_ground_means_none_with_nearest_sections(con):
    frame = specfacts.build(con, "ZQ_NOTHING 은?")
    gate = specfacts.gate(frame, top_score=0.1, floor=0.4, nearest=["§2", "§3", "§4", "§5"])
    assert gate.kind == "none" and gate.text == "이 문서들에서 근거를 찾지 못했습니다" and len(gate.candidates) == 3
    assert specfacts.gate(specfacts.build(con, "FOO_MODE 값"), 0.1, 0.4).kind == "ok"


def test_dependency_rows_one_edge_one_row(con):
    frame = specfacts.build(con, "FOO_ENABLE 을 쓰기 전에 필요한 조건은?")
    deps = [r for r in frame.rows if r.kind == "dep"]
    assert len(deps) == 1 and "gated_by FOO_CAP" in deps[0].text and "조건: FOO_CAP = 1" in deps[0].text


def test_steps_one_row_each_and_value_with_condition(con):
    frame = specfacts.build(con, "FOO Entry 절차 순서는?")
    steps = [r for r in frame.rows if r.kind == "step"]
    assert [r.key.split("#")[1] for r in steps] == ["1", "2", "3"]
    assert steps[1].value == "FOO_ENABLE=1 (FOO_CAP = 1 일 때, 단계 2)"
    filled, missing = specfacts.fill("대기는 {F3} 입니다 [1] {F9}", frame)
    assert "200 us" in filled and missing == ["{F9}"]


def test_symbolic_time_is_a_fixed_sentence_naming_the_figure(con):
    con.execute("UPDATE docs.proc_steps SET timeout_text = 'T3', timeout_us = NULL WHERE step_no = 3")
    try:
        rows = specfacts.build(con, "FOO Entry 절차 순서").rows
        fixed = [r for r in rows if r.kind == "fixed"]
        assert fixed and "그림 3-5(14쪽)에만 있음 — 스펙 글에는 수치 없음" in fixed[0].text
    finally:
        con.execute("UPDATE docs.proc_steps SET timeout_text = '200 us', timeout_us = 200 WHERE step_no = 3")


def test_conflicting_editions_show_both_values(con):
    frame = specfacts.build(con, "eDP FOO_ERROR 권한")
    assert any(r.kind == "conflict" and "v1.4b: RO · v1.5: RW" in r.text for r in frame.rows)
    assert any("정오표" in r.text for r in frame.rows)


def test_terms_come_from_the_glossary(con):
    frame = specfacts.build(con, "PSR 은 무엇의 약어?")
    assert frame.rows[0].kind == "term" and "Panel Self Refresh" in frame.rows[0].text


def test_text_is_capped_and_says_so(con):
    frame = specfacts.build(con, "FOO_MODE")
    frame.rows += [specfacts.Row(50 + i, "field", "x" * 300) for i in range(30)]
    text = frame.text()
    assert len(text) < specfacts.LIMIT + 200 and "잘렸습니다" in text and frame.truncated > 0


def test_missed_sections_are_marked_not_lost(con):
    frame = specfacts.build(con, "FOO_MODE")
    assert specfacts.missed(frame, ["2"]) == 1 and frame.rows[0].added
    frame2 = specfacts.build(con, "FOO_MODE")
    assert specfacts.missed(frame2, ["3"]) == 0


def test_shaky_search_takes_the_union_and_floor_is_calibrated(con):
    frame = specfacts.build(con, "FOO_MODE")
    hits = {"FOO_MODE": ["a", "b"], "FOO_MODE 의 값은?": ["c", "d"]}
    out = specfacts.shake("FOO_MODE 의 값은?", frame, lambda q: hits.get(q, ["a", "b"]))
    assert out["shaky"] and out["sections"] == ["a", "b", "c", "d"]
    steady = specfacts.shake("FOO_MODE", frame, lambda q: ["a", "b"])
    assert not steady["shaky"]
    assert 0.3 < specfacts.floor_of([0.8, 0.7, 0.9, 0.6], [0.1, 0.2, 0.15]) < 0.6


def test_one_rewrite_and_a_call_cap(con):
    frame = specfacts.build(con, "FOO_MODE")
    calls = []
    model = lambda role, prompt: calls.append(prompt) or "FOO_MODE 는 00170h[3:2] 입니다."
    bad = [{"text": "FOO_MODE 는 00170h[1]", "reason": "창고와 다름: 표는 [3:2]"}]
    still = lambda text: [] if "[3:2]" in text else bad
    out = specfacts.rewrite(model, "원래 답", bad, frame, still)
    assert out["rewritten"] and out["folded"] == [] and len(calls) == 1 and "[3:2]" in calls[0]
    budget = specfacts.Budget()
    assert all(budget.use() for _ in range(6)) and not budget.use()
    spent = specfacts.Budget(cap=0)
    assert specfacts.rewrite(model, "a", bad, frame, still, spent)["rewritten"] is False and len(calls) == 1
    boom = specfacts.rewrite(lambda r, p: 1 / 0, "a", bad, frame, still)
    assert boom["folded"] == bad  # a failing model keeps the answer and folds the sentence


def test_hook_adds_rule_and_rows_and_fails_quietly(tmp_path):
    import duckdb

    class P:
        warehouse = tmp_path / "w.duckdb"

    con = duckdb.connect(str(P.warehouse))
    specfix.spec(con)
    con.close()
    notes, only, fields = specfacts.extra_hook(P, None, {}, {"question": "FOO_MODE 비트?"})
    assert only is None and notes[0] == specfacts.TRUST_RULE and "F1 " in notes[1] and "spec_frame" in fields
    P.warehouse = tmp_path / "missing.duckdb"
    assert specfacts.extra_hook(P, None, {}, {"question": "FOO_MODE"}) == ([], None, {})
