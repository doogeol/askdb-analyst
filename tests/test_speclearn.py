"""Learner mode (docs/design-spec-trust.md §6): everything written by a model must pass the verifier."""
import json

import pytest

import specfix
from askdb import speclearn


@pytest.fixture(scope="module")
def con():
    return specfix.spec()


def honest(text, source):
    return "S", source[:20]


def test_terms_from_glossary_and_first_use(con):
    rows = {t: (e, d) for t, e, d in con.execute("SELECT term, expansion, definition FROM docs.spec_terms").fetchall()}
    assert rows["PSR"][0] == "Panel Self Refresh" and rows["TCON"][0] == "Timing Controller"
    found = {t["term"] for t in speclearn.terms_in(con, "PSR 와 Timing Controller")}
    assert found == {"PSR", "TCON"}
    assert con.execute("SELECT page FROM docs.spec_term('psr')").fetchone()[0] == 3


def test_plain_wording_needs_the_verifier_and_a_real_quotation(con):
    item = speclearn.terms_in(con, "PSR")[0]
    good = lambda role, prompt: json.dumps({"text": "화면을 스스로 그리는 기능", "quote": "Panel Self Refresh"})
    out = speclearn.explain_term(good, item, honest)
    assert out["plain"] and out["definition"]
    invented = lambda role, prompt: json.dumps({"text": "x", "quote": "Perpetual Sync Reset"})
    assert speclearn.explain_term(invented, item, honest)["plain"] is None
    lenient = lambda text, source: ("S", "something not in the source")
    assert speclearn.explain_term(good, item, lenient)["plain"] is None  # a made-up deciding quote is void
    assert speclearn.explain_term(good, item, None)["plain"] is None
    no_def = speclearn.explain_term(good, {"term": "ZZ", "definition": None}, honest)
    assert no_def["note"] == "이 문서에 정의 없음" and no_def["plain"] is None


def test_chips_come_from_the_words_of_the_line():
    assert speclearn.chip("The Source shall write X") == "필수"
    assert speclearn.chip("The Source shall not write X") == "금지"
    assert speclearn.chip("It should be 1") == "권장" and speclearn.chip("The panel may report") == "선택"
    assert speclearn.chip("The register holds a count") == "설명"
    assert speclearn.chip("Note: shall", "") == "참고(비규범)" and speclearn.chip("x", "Informative text") == "참고(비규범)"
    assert speclearn.chip("필드는 0 이어야 한다 해서는 안 된다") == "금지"


def test_prerequisites_most_basic_first_and_capped(con):
    items = speclearn.prerequisites(con, "FOO_ENABLE")
    assert items[0]["name"] == "FOO_CAP" and items[0]["page"] == 10 and items[0]["quote"]
    assert len(items) <= speclearn.MAX_FIRST
    assert speclearn.prerequisites(con, "NOT_A_NAME") == []


def test_guided_path_cards_and_the_reason_only_from_citable_text(con):
    cards = speclearn.cards(con, "FOO Entry")
    assert [c["step_no"] for c in cards] == [1, 2, 3] and cards[1]["what"].startswith("FOO_ENABLE")
    assert cards[1]["sources"] and not cards[2]["sources"]
    seen = []

    def model(role, prompt):
        seen.append(prompt)
        return json.dumps({"text": "FOO_CAP 이 1일 때만 쓸 수 있어서", "quote": cards[1]["sources"][0]})

    with_why = speclearn.write_why(model, cards[1], honest)
    assert with_why["why_checked"] and with_why["why"].startswith("FOO_CAP")
    nothing = speclearn.write_why(model, cards[2], honest)
    assert nothing["why"] == "스펙은 이유를 적지 않았습니다" and len(seen) == 1  # no source: no model call
    rejected = speclearn.write_why(model, cards[1], lambda t, s: ("U", ""))
    assert rejected["why"] == speclearn.NO_WHY
    assert speclearn.flow(cards).startswith("flowchart TD") and "S1 --> S2" in speclearn.flow(cards)


def test_confusable_pairs_and_the_difference_line(con):
    pairs = speclearn.confusables(con, ["FOO_ENABLE"])
    assert any(p["b"] == "FOO_ENABLED" or p["why"] for p in pairs) or pairs == []
    assert all(p["a"] == "FOO_ENABLE" for p in pairs)
    errors = speclearn.confusables(con, ["FOO_ERROR"])
    assert any("판마다" in p["why"] and p["versions"] == "v1.4b: RO · v1.5: RW" for p in errors)
    pair = {"a": "FOO_ENABLE", "b": "FOO_MODE"}
    rows = speclearn.pair_rows(con, pair)
    assert len(rows) >= 2
    model = lambda role, prompt: json.dumps({"text": "하나는 켜고 끄는 비트, 하나는 모드", "quote": rows[0]["quote"]})
    assert speclearn.difference(model, pair, rows, honest)
    assert speclearn.difference(model, pair, rows[:1], honest) == ""


def test_learner_mode_settings():
    on, off = speclearn.settings(True), speclearn.settings(False)
    assert on["answer_anyway"] is False and on["grounded_only"] and on["closing"].startswith("이 답은 기계가")
    assert off["answer_anyway"] is True and off["closing"] == ""
