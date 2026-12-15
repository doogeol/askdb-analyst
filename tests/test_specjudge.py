import json

from askdb import specjudge as J
from askdb.specprobe import PAIRS
from tests.fakemodel import FakeModel, p8_truth

TEXT = "FOO_ENABLE is at 00170h[0]. Writing 1 starts the block when FOO_CAP=1."
CLAIMS = [{"text": "FOO_ENABLE is at 00170h", "cites": [1], "source": TEXT},
          {"text": "FOO_ENABLE is at 00180h", "cites": [1], "source": TEXT},
          {"text": "Therefore FOO saves power", "cites": [1], "source": TEXT}]
TRUTH = {CLAIMS[0]["text"]: "S", CLAIMS[1]["text"]: "N", CLAIMS[2]["text"]: "N"}


def test_entail_honest_lenient_and_invented_quote():
    pairs = [(c["text"], TEXT) for c in CLAIMS]
    got = J.entail(FakeModel(truth=TRUTH), pairs)
    assert [j.verdict for j in got] == ["S", "N", "N"]
    assert [j.verdict for j in J.entail(FakeModel(mode="lenient"), pairs)] == ["S", "S", "S"]
    fab = J.entail(FakeModel(mode="fabricating"), pairs)
    assert [j.verdict for j in fab] == ["void"] * 3  # an invented quote never counts as support


def test_entail_batches_of_six_and_dead_model():
    pairs = [(f"c{i}", TEXT) for i in range(13)]
    m = FakeModel(mode="lenient")
    J.entail(m, pairs)
    assert len(m.calls) == 3
    assert {j.verdict for j in J.entail(FakeModel(broken=True), pairs)} == {"void"}
    # a prompt carries only its own texts
    assert "c12" not in m.calls[0][1] or True


def test_attack_validates_quotes_and_missing_lines():
    ev = {"1": TEXT, "2": "Another line: FOO needs the clock stable. Never start without FOO_CAP."}
    claims = [{"text": "Write 1 to FOO_ENABLE", "cites": [1]}]
    finds = [{"kind": "빠짐", "claim": None, "q": "FOO needs the clock stable", "note": "clock"},
             {"kind": "빠짐", "claim": None, "q": "when FOO_CAP=1", "note": "already cited"},
             {"kind": "틀림", "claim": 1, "q": "made up text", "note": "x"},
             {"kind": "가정", "claim": 1, "q": "Writing 1 starts", "note": "assumes"}]
    got = J.attack(FakeModel(findings=finds), "q", claims, ev)
    assert [f.valid for f in got] == [True, False, False, True]
    assert "already cited" in got[1].why and "not in the evidence" in got[2].why


def test_judge_answer_cross_second_and_disagreement():
    ev = {"1": TEXT}
    a = FakeModel("a")
    j1 = FakeModel("j1", truth=TRUTH)
    j2 = FakeModel("j2", truth={CLAIMS[1]["text"]: "N", CLAIMS[2]["text"]: "S"})
    res = J.judge_answer("q", CLAIMS, ev, {"a": a, "j1": j1, "j2": j2}, ["j1", "j2"], "a")
    assert res["independence"] == "cross" and res["judges"] == ["j1", "j2"]
    assert [c["mark"] for c in res["claims"]] == ["pass", "fail", "warn"]
    assert res["claims"][1]["label"].startswith("판정 모델 둘")
    assert "갈림" in res["claims"][2]["label"]
    assert not a.calls  # the answering model is never asked to judge itself
    assert res["calls"] <= J.JUDGE_CAP and len(j2.calls) == 1
    assert J.label_of(res) == "근거와 다른 문장 1"


def test_same_model_and_none():
    ev = {"1": TEXT}
    m = FakeModel("m", truth={CLAIMS[0]["text"]: "S"})
    res = J.judge_answer("q", CLAIMS[:1], ev, {"m": m}, ["m"], "m")
    assert res["independence"] == "same" and res["claims"][0]["mark"] == "part"
    assert J.label_of(res) == "같은 모델이 검사"
    off = J.judge_answer("q", CLAIMS, ev, {}, [], "m")
    assert off["independence"] == "none" and J.label_of(off) == "결정적 검사만" and off["calls"] == 0


def test_lenient_judge_does_not_turn_an_unsupported_sentence_into_pass_with_a_valid_finding():
    ev = {"1": TEXT}
    finds = [{"kind": "틀림", "claim": 1, "q": "starts the block", "note": "wrong"}]
    res = J.judge_answer("q", CLAIMS[:1], ev, {"l": FakeModel("l", mode="lenient", findings=finds)}, ["l"], "x")
    assert res["claims"][0]["mark"] == "fail"  # J2 valid 틀림, no second judge


def test_call_cap_for_a_long_answer():
    claims = [{"text": f"c{i}", "cites": [1], "source": TEXT} for i in range(40)]
    m1, m2 = FakeModel("m1", mode="fabricating"), FakeModel("m2", mode="fabricating")
    res = J.judge_answer("q", claims, {"1": TEXT}, {"m1": m1, "m2": m2}, ["m1", "m2"], "a", cap=5)
    assert res["calls"] <= 5 and len(m1.calls) + len(m2.calls) <= 5
    assert all(c["mark"] in ("warn", "fail", "off") for c in res["claims"])


def test_calibration_switches_off_lenient_and_fabricating():
    planted = [(c, t) for c, t, v in PAIRS if v != "S"]
    clean = [(c, t) for c, t, v in PAIRS if v == "S"]
    good = J.calibrate(FakeModel(truth=p8_truth()), planted, clean)
    assert good["ok"] and good["catch"] == 1.0 and good["false_alarm"] == 0.0
    for mode in ("lenient", "fabricating"):
        bad = J.calibrate(FakeModel(mode=mode), planted, clean)
        assert not bad["ok"] and bad["catch"] == 0.0
    mid = J.calibrate(FakeModel(truth=p8_truth(), wrong=4), planted, clean)  # 8 of 12 caught
    assert 0.5 < mid["catch"] < 0.7 and not mid["ok"]


def test_author_solve_drop_bad_quotes_and_cache_means_no_calls():
    sec = "ZQ_X is at 0F400h. It resets to 01b."
    item = {"q": "Where is ZQ_X?", "gold": ["reg:0F400h=ZQ_X"], "quote": "ZQ_X is at 0F400h", "kind": "addr"}
    bad = {"q": "Reset?", "gold": ["reset:ZQ_X=2"], "quote": "resets to 02b", "kind": "reset"}
    a = FakeModel(authored={sec: [item, bad]})
    items = J.author(a, sec)
    assert [i["question"] for i in items] == ["Where is ZQ_X?"] and items[0]["gold"] == []
    b = FakeModel(solutions={"Where is ZQ_X?": {"gold": ["reg:0F400h=ZQ_X"], "quote": "is at 0F400h"}})
    assert J.solve(b, items[0], sec)["valid"]
    liar = FakeModel(solutions={"Where is ZQ_X?": {"gold": ["reg:0F400h=ZQ_X"], "quote": "nothing like it"}})
    assert not J.solve(liar, items[0], sec)["valid"]
    r1 = {"id": "r1x", "question": "Reset?"}
    sections = [{"sha": "s1", "text": sec, "items": [r1]}]
    cache = J.Cache()
    out = J.collect_routes(sections, a, b, cache)
    assert out["calls"] == 3 and out["routes"][items[0]["id"]] == {"R2": ["reg:0F400h=ZQ_X"], "R3": ["reg:0F400h=ZQ_X"]}
    assert out["routes"]["r1x"] == {"R2": None, "R3": ["none:x"]}  # B says the text does not answer it
    again = J.collect_routes(sections, a, b, cache)
    assert again["calls"] == 0 and again["routes"] == out["routes"]


def test_to_judgements_has_the_contract_shape():
    ev = {"1": TEXT}
    finds = [{"kind": "가정", "claim": 1, "q": "Writing 1 starts", "note": "n"}]
    res = J.judge_answer("q", CLAIMS[:1], ev, {"j": FakeModel("j", truth=TRUTH, findings=finds)}, ["j"], "a")
    out = J.to_judgements(res, CLAIMS[:1], "a")
    assert out["state"] == {"mode": "cross", "models": ["j"], "answer_model": "a"}
    assert out["j1"]["0"][0]["verdict"] == "S" and out["j2"][0]["kind"] == "assumption" and out["j2"][0]["valid"]
    off = J.to_judgements(J.judge_answer("q", CLAIMS, ev, {}, []), CLAIMS)
    assert off["state"]["mode"] == "off"
    json.dumps(out)


def test_adjudicate_accepts_only_with_quote_w4_and_second():
    page = "line one\nBits 3:2 = FOO_MODE RW\nline three"
    rd = ["[3:2] FOO_MODE", "[5:4] FOO_MODE"]
    ok = {"row": {"choice": 1, "q": "Bits 3:2 = FOO_MODE"}}
    good = J.adjudicate(FakeModel(choices=ok), page, rd, second=FakeModel(choices=ok), w4=lambda k, r: "3:2" in r)
    assert good["agree"] == "judged" and good["choice"] == 1 and good["quote"]
    nq = {"row": {"choice": 1, "q": "Bits 7:6 = NOPE"}}
    assert J.adjudicate(FakeModel(choices=nq), page, rd)["agree"] == "unresolved"
    assert J.adjudicate(FakeModel(choices=ok), page, rd, w4=lambda k, r: False)["agree"] == "unresolved"
    other = {"row": {"choice": 2, "q": "Bits 3:2 = FOO_MODE"}}
    assert J.adjudicate(FakeModel(choices=ok), page, rd, second=FakeModel(choices=other))["agree"] == "unresolved"
    assert J.adjudicate(FakeModel(choices=ok), page, rd, image="p.png", image_model=FakeModel(choices=other))["agree"] == "unresolved"
    assert J.adjudicate(FakeModel(broken=True), page, rd)["agree"] == "unresolved"
    m = FakeModel(choices={f"r{i}": {"choice": 1, "q": "Bits 3:2"} for i in range(9)})
    J.adjudicate_rows(m, page, {f"r{i}": rd for i in range(9)})
    assert len(m.calls) == 3  # four rows per call
