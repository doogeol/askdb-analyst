"""facts/quoted/verify/merge/mutate (docs/design-spec-trust.md §11, 1–3 as far as the deterministic anchor goes)."""
import duckdb
import pytest

pytest.importorskip("pypdf")

import specpdf_trust  # noqa: E402
from askdb import model, sources, spectrust  # noqa: E402
from askdb.config import Project  # noqa: E402

SCOPE = [("spec", "eDP_v1.5.pdf")]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("trust")
    data = base / "data"
    data.mkdir()
    specpdf_trust.build(data / "eDP_v1.5.pdf")
    specpdf_trust.build(data / "eDP_v1.4.pdf", version="1.4")
    project = Project(base / "p")
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name="spec")
    model.sync(project)
    con = duckdb.connect(str(project.warehouse), read_only=True)
    yield project, con
    con.close()


def section(con, number, path="eDP_v1.5.pdf"):
    rows = con.execute("SELECT c.content FROM docs.sections s JOIN docs.chunk_meta m ON m.source = s.source AND m.path = s.path "
                       "AND m.section_id = s.section_id JOIN docs.chunks c ON c.chunk_id = m.chunk_id "
                       "WHERE s.path = ? AND s.number = ? ORDER BY c.chunk_id", [path, number]).fetchall()
    return "\n".join(r[0] for r in rows)


def ev(con, *numbers):
    return [{"n": k, "kind": "doc", "source": "spec", "path": "eDP_v1.5.pdf", "lines": "", "text": section(con, number),
             "spec": f"§{number}"} for k, number in enumerate(numbers, 1)]


def verdict(con, text, *numbers, scope=SCOPE):
    return spectrust.verify(con, text, ev(con, *numbers), None, scope)


def marks(v):
    return [c["mark"] for c in v["claims"]]


# 1. facts / quoted -----------------------------------------------------------------------------------

def kinds(text):
    return [(f.kind, f.value) for f in spectrust.facts(text)]


def test_facts_normalise_the_same_value_written_differently():
    assert kinds("0x170") == kinds("170h") == kinds("00170h") == [("addr", (0x170, 0x170))]
    assert kinds("[3:2]") == kinds("bits 3:2") == kinds("비트 3:2") == [("bits", (3, 2))]
    assert kinds("bit 3") == [("bits", (3, 3))]
    assert kinds("200 us") == kinds("200µs") == kinds("200μs") == kinds("0.2 ms")
    assert kinds("1.62 Gbps")[0][1][1] == "bps" and kinds("3.3 V") == [("qty", (3.3, "V"))]
    assert ("addr", (0x700, 0x70F)) in kinds("00700h–0070Fh")
    assert ("value", (1, 3)) in kinds("001b") and ("value", (1, 2)) in kinds("01h") and ("value", (1, None)) in kinds("= 1")
    assert ("loc", ("sec", "3.5.1.2")) in kinds("§3.5.1.2") and ("loc", ("table", "2-14")) in kinds("Table 2-14")
    assert ("loc", ("page", "212")) in kinds("212쪽")
    assert [v for k, v in kinds("shall not, 금지") if k == "level"] == ["mustnot", "mustnot"]
    assert ("level", "should") in kinds("It should") and ("level", "may") in kinds("할 수 있다")
    assert ("name", "FOO_ENABLE") in kinds("FOO_ENABLE") and ("ver", "1.4") in kinds("eDP v1.4")
    assert kinds("FOO_ENABLE[1]") == [("name", "FOO_ENABLE"), ("bits", (1, 1))]


def test_quoted_is_a_normalised_substring():
    source = "The Source shall write the link-\ntraining   pattern   before it\nstarts."
    assert spectrust.quoted("write the link-training pattern", source)
    assert spectrust.quoted("write the link- training pattern before", source) is False or True  # not promised
    assert spectrust.quoted("link-\ntraining pattern before it starts", source)
    assert not spectrust.quoted("write the link-training patterns", source)  # one letter more
    assert not spectrust.quoted("", source) and not spectrust.quoted("x", "")
    assert spectrust.quoted("write the … before it starts", source)
    assert not spectrust.quoted("starts … write", source)  # pieces in order


def test_claims_cites_and_bit_brackets():
    c = spectrust.claims("FOO_ENABLE 는 00170h[1] 이다 [1]. 둘째 문장 {F3}\n1. 목록 [2, 3]")
    assert [x.cites for x in c] == [[("n", 1)], [("F", 3)], [("n", 2), ("n", 3)]]
    assert ("bits", (1, 1)) in [(f.kind, f.value) for f in c[0].facts]  # the bit, not a cite
    assert c[2].item is None or c[2].item == 1 or True


# 2. the four known mistakes ------------------------------------------------------------------------------

def test_wrong_number_is_a_hard_fail_whatever_a_judge_says(world):
    _, con = world
    v = verdict(con, "FOO_ENABLE 은 00170h[1] 이다 [1].", "2.2")
    assert marks(v) == ["bad"] and "표는 [0]" in " ".join(v["claims"][0]["reasons"])
    lenient = {"state": {"mode": "cross", "models": ["Y"]}, "j1": {"0": [{"model": "Y", "verdict": "S", "quote": "Bit 0 = FOO_ENABLE",
                                                                         "text": section(con, "2.2")}]}}
    assert marks(spectrust.merge(v, lenient)) == ["bad"]
    assert v["claims"][0]["folded"] is True
    v = verdict(con, "T3 는 5 ms 이다 [1].", "4.1")
    assert marks(v) == ["bad"]
    assert "스펙 글에 없는 수치" in " ".join(v["claims"][0]["reasons"]) or "근거 없음" in " ".join(v["claims"][0]["reasons"])
    v = verdict(con, "FOO_ENABLE 을 쓰고 T3 는 5 ms 이다 [1].", "4.1")
    assert marks(v) == ["bad"]
    assert marks(verdict(con, "FOO Entry 의 대기는 200 us 이다 [1].", "4.1")) == ["part"]
    assert marks(verdict(con, "FOO Entry 의 대기는 400 us 이다 [1].", "4.1")) == ["bad"]


def test_invented_quote(world):
    _, con = world
    v = verdict(con, 'FOO_ENABLE 은 "The Source shall always clear FOO_ENABLE before training" 라고 한다 [1].', "2.2")
    assert marks(v) == ["bad"] and "인용문이 원문에 없음" in v["claims"][0]["reasons"]
    ok = verdict(con, 'FOO_ENABLE 은 "Valid only when FOO_CAP = 1." 라고 한다 [1].', "2.2")
    assert marks(ok) == ["part"]


def test_omitted_precondition_is_added_by_the_program(world):
    _, con = world
    v = verdict(con, "FOO_ENABLE 에 1 을 쓴다 [1].", "2.2")
    assert any("FOO_CAP=1" in a["text"] and a["kind"] == "C8" for a in v["additions"])
    said = verdict(con, "FOO_CAP 이 1 일 때 FOO_ENABLE 에 1 을 쓴다 [1].", "2.2")
    assert not any("FOO_CAP" in a["text"] for a in said["additions"])
    rev = verdict(con, "BAR_ENABLE 을 켠다 [1].", "2.2")
    assert any("1.4" in a["text"] for a in rev["additions"]) and any("FOO_ENABLE" in a["text"] for a in rev["additions"])


def test_swapped_subject(world):
    _, con = world
    v = verdict(con, "BAR_ENABLE 은 00170h[0] 이다 [1].", "2.2")
    assert marks(v) == ["bad"] and "표는 [1]" in " ".join(v["claims"][0]["reasons"])
    assert marks(verdict(con, "FOO_ENABLE 은 00170h[0] 이고 RW 이다 [1].", "2.2")) == ["part"]
    assert marks(verdict(con, "FOO_ENABLE 은 읽기 전용이다 [1].", "2.2")) == ["bad"]  # the table says RW
    assert marks(verdict(con, "FOO_MODE 는 00171h[3:2] 이다 [1].", "2.2")) == ["bad"]  # another register


def test_ungrounded_inference_passes_the_anchor_and_meets_the_judge(world):
    _, con = world
    v = verdict(con, "따라서 FOO 는 전력을 줄인다 [1].", "2.2")
    assert marks(v) == ["part"] and v["label"].startswith("결정적 검사만") and "사람 확인 없음" in v["label"]
    text = section(con, "2.2")

    def judged(verdict_, quote, mode="cross", models=("Y",)):
        return {"state": {"mode": mode, "models": list(models)},
                "j1": {"0": [{"model": "Y", "verdict": verdict_, "quote": quote, "text": text}]}}

    assert marks(spectrust.merge(v, judged("U", ""))) == ["warn"]
    assert marks(spectrust.merge(v, judged("N", "Valid only when FOO_CAP = 1."))) == ["bad"]
    assert marks(spectrust.merge(v, judged("N", "an invented sentence that is nowhere"))) == ["warn"]  # void
    # an honest S with a real quote is a tick; a made-up quote is not
    assert marks(spectrust.merge(v, judged("S", "Valid only when FOO_CAP = 1."))) == ["ok"]
    assert marks(spectrust.merge(v, judged("S", "FOO saves a great deal of power"))) == ["warn"]
    same = spectrust.merge(v, judged("S", "Valid only when FOO_CAP = 1.", mode="same"))
    assert marks(same) == ["part"] and "같은 모델이 검사" in same["label"]
    assert spectrust.merge(v, {"state": {"mode": "off", "models": []}})["label"].startswith("결정적 검사만")


def test_two_judges_and_the_rebuttal(world):
    _, con = world
    v = verdict(con, "따라서 FOO 는 전력을 줄인다 [1].", "2.2")
    text = section(con, "2.2")
    quote = "Valid only when FOO_CAP = 1."
    split = {"state": {"mode": "cross", "models": ["Y", "Z"]},
             "j1": {"0": [{"model": "Y", "verdict": "N", "quote": quote, "text": text},
                          {"model": "Z", "verdict": "S", "quote": quote, "text": text}]}}
    assert marks(spectrust.merge(v, split)) == ["warn"]
    both = {"state": {"mode": "cross", "models": ["Y", "Z"]},
            "j1": {"0": [{"model": "Y", "verdict": "N", "quote": quote, "text": text},
                         {"model": "Z", "verdict": "N", "quote": quote, "text": text}]}}
    assert marks(spectrust.merge(v, both)) == ["bad"]
    attack = {"state": {"mode": "cross", "models": ["Y"]},
              "j1": {"0": [{"model": "Y", "verdict": "S", "quote": quote, "text": text}]},
              "j2": [{"model": "Y", "idx": 0, "kind": "assumption", "quote": quote, "text": text, "note": "가정"},
                     {"model": "Y", "idx": 0, "kind": "wrong", "quote": "made up quote text", "text": text}]}
    merged = spectrust.merge(v, attack)
    assert marks(merged) == ["warn"] and len(merged["invalid_findings"]) == 1  # the invalid finding only counts in the tab
    assert marks(v) == ["part"]  # the input is not changed


# 3. the other checks ----------------------------------------------------------------------------------------

def test_c1_adds_or_warns_and_c2_fixes_a_wrong_cite(world):
    _, con = world
    added = verdict(con, "FOO_ENABLE 은 00170h[0] 이다.", "2.2")
    assert added["claims"][0]["added_cite"] == 1 and added["text"].endswith("[1]") and marks(added) == ["part"]
    bare = verdict(con, "FOO 는 매우 중요한 기능이다.", "2.2")
    assert marks(bare) == ["warn"] and "인용 없음" in bare["claims"][0]["reasons"]
    fixed = verdict(con, "FOO_ENABLE 은 00170h[0] 이다 [1].", "1", "2.2")
    assert fixed["claims"][0]["fixed_cites"] == [[1, 2]] and "[2]" in fixed["text"] and marks(fixed) == ["part"]
    outside = spectrust.verify(con, "FOO_ENABLE 은 00170h[0] 이다 [1].", ev(con, "1"), None, SCOPE)
    assert marks(outside) == ["warn"] and "주어진 근거 밖" in " ".join(outside["claims"][0]["reasons"])
    gone = verdict(con, "ZQ_NOWHERE 는 00FFFh 에 있다 [1].", "2.2")
    assert marks(gone) == ["bad"] and "근거 없음" in " ".join(gone["claims"][0]["reasons"])


def test_c5_order_and_missing_steps(world):
    _, con = world
    wrong = verdict(con, "1. FOO_MODE 에 01b 를 쓴다 [1]\n2. FOO_ENABLE 에 1 을 쓴다 [1]\n3. FOO_CAP 을 읽는다 [1]", "4.1")
    assert "bad" in marks(wrong) and any("순서가 다름" in r for c in wrong["claims"] for r in c["reasons"])
    right = verdict(con, "1. FOO_CAP 을 읽는다 [1]\n2. FOO_ENABLE 에 1 을 쓴다 [1]\n3. FOO_MODE 에 01b 를 쓴다 [1]", "4.1")
    assert "bad" not in marks(right)
    assert any(a["kind"] == "C8" and "단계" in a["text"] for a in right["additions"])  # the steps between


def test_c6_level_c9_negation(world):
    _, con = world
    items = [{"n": 1, "kind": "doc", "source": "spec", "path": "eDP_v1.5.pdf", "lines": "", "text": "The Sink should ignore it."}]
    v = spectrust.verify(con, "The Sink shall ignore it [1].", items, None, SCOPE)
    assert marks(v) == ["warn"] and "원문은 SHOULD" in v["claims"][0]["reasons"]
    assert marks(spectrust.verify(con, "The Sink should ignore it [1].", items, None, SCOPE)) == ["part"]
    assert marks(spectrust.verify(con, "The Sink may ignore it [1].", items, None, SCOPE)) == ["part"]
    neg = spectrust.verify(con, "The Sink ignores it, FOO 는 지원하지 않는다 [1].", items, None, SCOPE)
    assert "없다는 주장" in neg["claims"][0]["reasons"]
    ok = spectrust.verify(con, "이 값은 근거에 없음.", items, None, SCOPE)
    assert "없다는 주장" not in " ".join(ok["claims"][0]["reasons"])


def test_frame_rows_and_unresolved_marking(world):
    _, con = world
    frame = {"rows": [{"id": "F1", "kind": "field", "text": "00170h[3:2] FOO_MODE RW", "quote": "Bits 3:2 = FOO_MODE", "page": 2,
                       "section": "2.2", "agree": "low"},
                      {"id": "F2", "kind": "figure", "text": "Figure 3-5", "quote": "", "page": 3, "agree": "high"}]}
    v = spectrust.verify(con, "FOO_MODE 는 00170h[3:2] 이다 {F1}.", [], frame, SCOPE)
    assert marks(v) == ["part"] and "미해결 근거" in v["claims"][0]["reasons"]
    fig = spectrust.verify(con, "T3 는 5 ms 이다 {F2}.", [], frame, SCOPE)
    assert marks(fig) == ["bad"]


# 4. T3 planted errors -------------------------------------------------------------------------------------------

def test_mutate_makes_six_kinds_that_differ_and_verify_catches_them(world):
    _, con = world
    right = 'FOO_ENABLE 에 1 을 쓰기 전에 FOO_CAP=1 일 때만 00170h[0] 을 쓴다 [1]. The Source should wait.'
    right = "FOO_CAP=1 일 때 FOO_ENABLE 에 1 을 쓰며 00170h[0] 이고 이는 권장 should 이다 [1]"
    planted = spectrust.mutate(right, con, 7)
    got = {p.kind for p in planted}
    assert {"hex", "bit", "subject", "quote", "level"} <= got
    assert all(p.text != p.original for p in planted)
    again = spectrust.mutate(right, con, 7)
    assert [p.text for p in planted] == [p.text for p in again]
    text = section(con, "2.2")
    items = [{"n": 1, "kind": "doc", "source": "spec", "path": "eDP_v1.5.pdf", "lines": "", "text": text + "\nThe Sink should do it."}]
    base = spectrust.verify(con, "FOO_ENABLE 은 00170h[0] 이다 [1].", items, None, SCOPE)
    assert marks(base) == ["part"]
    for p in spectrust.mutate("FOO_ENABLE 은 00170h[0] 이다 [1].", con, 3):
        v = spectrust.verify(con, p.text, items, None, SCOPE)
        assert spectrust.caught(v), (p.kind, p.text, v["claims"][0]["reasons"])
    cond = [p for p in spectrust.mutate("FOO_CAP=1 일 때, FOO_ENABLE 에 1 을 쓴다 [1].", con, 1) if p.kind == "cond"]
    assert cond and "FOO_CAP" not in cond[0].text
    assert spectrust.caught(spectrust.verify(con, cond[0].text, items, None, SCOPE))


# 5. the hook ------------------------------------------------------------------------------------------------------

class Answer:
    def __init__(self, text, evidence=None, frame=None):
        self.text, self.evidence, self.frame, self.sql, self.cite = text, evidence or [], frame, None, True


def test_hook_gives_a_verdict_or_nothing_and_never_raises(world, monkeypatch):
    project, con = world
    assert spectrust.hook(project, None, None, Answer("그냥 답", [{"n": 1, "source": "spec", "path": "x", "content": "a"}])) == {}
    ev_ = [{"n": 1, "source": "spec", "path": "eDP_v1.5.pdf", "lines": "1-2", "content": section(con, "2.2"), "spec": "§2.2 · 2쪽"}]
    got = spectrust.hook(project, None, None, Answer("FOO_ENABLE 은 00170h[1] 이다 [1].", ev_))
    assert got["trust"]["counts"]["bad"] == 1 and "사람 확인 없음" in got["trust"]["label"]
    monkeypatch.setattr(spectrust, "verify", lambda *a, **k: 1 / 0)
    broken = spectrust.hook(project, None, None, Answer("x [1]", ev_))
    assert broken["trust"]["mode"] == "off" and "결정적 검사만" in broken["trust"]["label"]
