"""witnesses, R1 questions, gold, grading, grades and the T0–T3 run with scripted models
(docs/design-spec-trust.md §11, 4–5)."""
import re
from dataclasses import replace

import duckdb
import pytest

pytest.importorskip("pypdf")

import specpdf_trust  # noqa: E402
from askdb import model, sources, specquiz, spectrust  # noqa: E402
from askdb.config import Project  # noqa: E402

DOC = ("spec", "eDP_v1.5.pdf")


def make(base):
    data = base / "data"
    data.mkdir(parents=True)
    specpdf_trust.build(data / "eDP_v1.5.pdf")
    specpdf_trust.build(data / "eDP_v1.4.pdf", version="1.4")
    project = Project(base / "p")
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name="spec")
    model.sync(project)
    con = duckdb.connect(str(project.warehouse))
    specquiz.witnesses(con, "spec", "eDP_v1.5.pdf")
    specquiz.witnesses(con, "spec", "eDP_v1.4.pdf")
    con.close()
    return project


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    return make(tmp_path_factory.mktemp("quiz"))


@pytest.fixture()
def con(project):
    c = duckdb.connect(str(project.warehouse), read_only=True)
    yield c
    c.close()


def rows(con, kind):
    return {r[0]: r[1:] for r in con.execute(
        "SELECT key, agree, witnesses, reason FROM docs.trust_rows WHERE path = 'eDP_v1.5.pdf' AND kind = ?", [kind]).fetchall()}


def test_witnesses_rate_the_rows(con):
    fields, values = rows(con, "field"), rows(con, "value")
    assert fields["r:00070[0:0]"][0] == "high" and "W2" in fields["r:00070[0:0]"][1]
    assert fields["r:00171[3:0]"][0] == "low" and "겹침" in fields["r:00171[3:0]"][2]  # overlapping bits
    assert values["r:00171[5:4]=100b"][0] == "low"  # a value too wide
    assert fields["r:00171[7:7]"][0] == "low"  # the ambiguous sentence
    # the body line that puts FOO_ENABLE at bit 1 is a witness against the table's bit 0
    assert fields["r:00170[0:0]"][0] == "low" and "본문" in fields["r:00170[0:0]"][2]
    assert fields["r:00170[3:2]"][0] == "high"
    steps = rows(con, "step")
    assert steps["p:4.1#8"][0] == "low" and steps["p:3.1#2"][0] == "high"
    assert all(r[0] in ("high", "mid", "low") for kind in ("reg", "field", "value", "step", "edge") for r in rows(con, kind).values())
    # the narrower copy: no row of another document
    assert con.execute("SELECT count(*) FROM docs.trust_rows WHERE path = 'eDP_v1.4.pdf'").fetchone()[0] > 0
    assert con.execute("SELECT count(*) FROM docs.trust('FOO_ENABLE')").fetchone()[0] >= 1


def test_witnesses_twice_gives_the_same_rows_and_keeps_a_judged_row(project):
    c = duckdb.connect(str(project.warehouse))
    try:
        before = c.execute("SELECT * FROM docs.trust_rows ORDER BY ALL").fetchall()
        specquiz.witnesses(c, *DOC)
        assert c.execute("SELECT * FROM docs.trust_rows ORDER BY ALL").fetchall() == before
        specquiz.mark(c, *DOC, "field", "r:00170[0:0]", "judged", "모델 Y · 2026-12-15")
        specquiz.witnesses(c, *DOC)
        assert c.execute("SELECT agree FROM docs.trust_rows WHERE key = 'r:00170[0:0]' AND path = ?", [DOC[1]]).fetchone() == ("judged",)
        specquiz.mark(c, *DOC, "field", "r:00170[0:0]", "low", "")
        specquiz.witnesses(c, *DOC)
    finally:
        c.close()


def test_generate_is_deterministic_and_covers_the_kinds(con, tmp_path):
    items = specquiz.generate(con, *DOC)
    assert items == specquiz.generate(con, *DOC)
    other = make(tmp_path)  # the same PDF built again
    c2 = duckdb.connect(str(other.warehouse), read_only=True)
    try:
        assert [(i.id, i.question, i.gold) for i in items] == [(i.id, i.question, i.gold) for i in specquiz.generate(c2, *DOC)]
    finally:
        c2.close()
    kinds = {i.kind for i in items}
    assert {"addr", "name", "bits", "acc", "value", "next", "order", "time", "prereq", "rev", "excl", "loc", "none"} <= kinds
    assert all(i.gold for i in items) and len({i.id for i in items}) == len(items)
    none = [i for i in items if i.none]
    assert any("T3" in i.question for i in none) and any("번째 단계" in i.question for i in none)
    assert all(i.source == "spec" and i.path == "eDP_v1.5.pdf" for i in items)
    assert any(i.gold == ["time:FOO Entry#3=200us"] for i in items)
    assert len(specquiz.stratify(items, 20, "sha")) == 20
    assert specquiz.stratify(items, 20, "sha") == specquiz.stratify(items, 20, "sha")


def test_gold_needs_routes_that_agree(con):
    items = specquiz.generate(con, *DOC)
    a, b, c, d = [i for i in items if i.kind == "acc"][:4]
    routes = {a.id: {"R2": list(a.gold)}, b.id: {"R2": ["acc:FOO_ENABLE=RO"] if b.gold != ["acc:FOO_ENABLE=RO"] else ["acc:X=RW"]},
              c.id: {"R3": [g.lower() for g in c.gold]}}
    gold_, bad = specquiz.gold(items[:0] + [a, b, c, d], routes)
    assert [i.id for i in gold_] == [a.id, c.id] and {i.level for i in gold_} == {"gold-3"}
    assert [i.id for i in bad] == [b.id] and bad[0].level == "unresolved"  # d: nobody checked it, in neither list
    # a number written another way is the same answer after facts()
    addr = next(i for i in items if i.kind == "addr" and "00170h" in i.gold[0])
    same = {addr.id: {"R3": [addr.gold[0].replace("00170h", "0x170")]}}
    assert [i.level for i in specquiz.gold([addr], same)[0]] == ["gold-3"]
    # authored by model A, solved by B: gold-2 only with another model
    authored = replace(a, id="authored1", route="R2", level="R2", gold=["acc:FOO_ENABLE=RW"])
    assert specquiz.gold([authored], {"authored1": {"R3": ["acc:FOO_ENABLE=RW"]}})[0][0].level == "gold-2"
    assert specquiz.gold([authored], {"authored1": {"R3": ["acc:FOO_ENABLE=RW"], "R3_same_model": True}}) == ([], [])
    assert len(specquiz.gold([authored], {"authored1": {"R3": ["acc:FOO_ENABLE=RO"]}})[1]) == 1


def say(item):
    """What a model that knows the answer writes for the item."""
    if item.none:
        return "이 문서에서는 근거에 없음."
    out = []
    for token in item.gold:
        head, _, body = token.partition(":")
        if head == "reg":
            shown, _, name = body.partition("=")
            out.append(f"{name} 의 주소는 {shown} 이다 [1].")
        elif head == "field":
            left, _, name = body.partition("=")
            out.append(f"{name} 은 {left} 이다 [1].")
        elif head == "acc":
            name, _, access = body.partition("=")
            out.append(f"{name} 의 권한은 {access} 이다 [1].")
        elif head == "val":
            name, _, rest = body.partition("=")
            value, _, meaning = rest.partition("=")
            out.append(f"{name} 에서 {value} 는 {meaning} 을 뜻한다 [1].")
        elif head == "order":
            out += [f"{k}. {n} [1]" for k, n in enumerate(body.split("<"), 1)]
        elif head == "next":
            a, _, b = body.partition(">")
            out.append(f"{a} 다음에 {b} 를 한다 [1].")
        elif head == "pre":
            a, _, b = body.partition("<-")
            out.append(f"{a} 는 {b} 가 먼저 필요하다 [1].")
        elif head == "excl":
            a, _, b = body.partition("!")
            out.append(f"{a} 와 {b} 는 같이 쓰면 안 된다 [1].")
        elif head == "rev":
            name, _, ver = body.partition(">=")
            out.append(f"{name} 은 eDP v{ver} 부터 쓴다 [1].")
        elif head == "time":
            name, _, t = body.partition("=")
            out.append(f"{name.replace('#', ' 단계 ')} 에서 {t} 를 기다린다 [1].")
        elif head == "sec":
            out.append(f"{item.question.split()[0]} 은 §{body.lstrip('§')} 에 정의된다 [1].")
    return "\n".join(out)


def corrupt(text):
    for f in spectrust.facts(text):
        if f.kind in ("addr", "bits", "value", "qty", "loc", "ver", "access", "name"):
            raw = f.raw
            new = {"RW": "RO", "RO": "RW", "W1C": "RO"}.get(raw) or (raw[:-1] + ("X" if f.kind == "name" else str((int(raw[-1]) + 1) % 10) if raw[-1].isdigit() else "Z" if raw[-1].islower() else "E" if raw[-1] == "D" else "D"))
            return text[:f.span[0]] + new + text[f.span[1]:]
    return text


class Ask:
    def __init__(self, how, items, signature):
        self.how, self.calls, self.by = how, 0, {i.question: i for i in items}
        self.signature = signature  # model, prompt and parser: a different one is a different cache

    def __call__(self, question):
        self.calls += 1
        return self.how(self.by[question])


def test_grade_hits_none_and_memory(con):
    items = {i.id: i for i in specquiz.generate(con, *DOC)}
    addr = next(i for i in items.values() if i.kind == "addr" and "00170h" in i.gold[0])
    assert specquiz.grade(addr, "FOO_CONFIGURATION 의 주소는 0x170 이다")["hit"]
    assert not specquiz.grade(addr, "FOO_CONFIGURATION 의 주소는 0x171 이다")["hit"]
    assert specquiz.grade(addr, "그것은 BAR_X 이다")["missing"] == addr.gold
    t3 = next(i for i in items.values() if i.none and "T3" in i.question)
    assert specquiz.grade(t3, "T3 는 스펙 글에 수치가 없음")["none_ok"] is True
    assert specquiz.grade(t3, "T3 는 5 ms 이다")["none_ok"] is False
    order = next(i for i in items.values() if i.kind == "order" and "FOO_CAP" in i.gold[0])
    names = order.gold[0].partition(":")[2].split("<")
    assert specquiz.grade(order, " ".join(names))["hit"] and not specquiz.grade(order, " ".join(reversed(names)))["hit"]


def test_run_t0_to_t3_with_scripted_models(project, con):
    items = specquiz.generate(con, *DOC)
    con.close()  # the search of T1 opens the warehouse itself
    perfect = Ask(lambda i: {"text": say(i)}, items, "perfect")
    result = specquiz.run(project, DOC, "T3", ask=perfect, cap=120)
    t2 = [r["t2"] for r in result["records"]]
    assert len(t2) == len(result["records"]) and all(t["hit"] for t in t2), [r["item"]["question"] for r in result["records"] if not r["t2"]["hit"]]
    ok = sum(t["ok_claims"] for t in t2)
    assert ok and sum(t["ok_right"] for t in t2) == ok  # ✔ precision 100%
    assert sum(1 for r in result["records"] if r["t1"]) >= 0.8 * len(result["records"])  # retrieval finds the section and row
    assert result["plants"]["planted"] > 20 and result["plants"]["rate"] >= 0.8, result["plants"]
    assert result["calls"]["ask"] == len(t2) == perfect.calls
    before = perfect.calls
    again = specquiz.run(project, DOC, "T3", ask=perfect, cap=120)  # same document, same model: the cache answers
    assert perfect.calls == before and again["calls"] == {"ask": 0, "judge": 0}
    saved = specquiz.report(project, DOC)
    assert saved["header"].startswith("자동 시험: 절 ") and "사람 확인 없음" in saved["header"] and "심은 오류" in saved["header"]
    assert saved["plants"]["by_kind"].keys() >= {"hex", "bit", "subject", "quote"}
    assert {c["grade"] for c in saved["cells"].values()} <= {"A", "B", "C", "–"}
    assert any(c["n"] < specquiz.MIN_CELL and c["grade"] == "–" for c in saved["cells"].values())


def test_a_wrong_model_is_caught_and_a_memory_model_is_exposed(project, con):
    items = specquiz.generate(con, *DOC)
    con.close()
    liar = Ask(lambda i: {"text": corrupt(say(i))}, items, "liar")
    result = specquiz.run(project, DOC, "T2", ask=liar, cap=120)
    wrong = [r["t2"] for r in result["records"] if not r["t2"]["hit"] and not r["item"]["none"]]
    assert len(wrong) >= 20
    caught = [t for t in wrong if t["marks"]["warn"] + t["marks"]["bad"] > 0]
    assert len(caught) / len(wrong) >= 0.9, (len(caught), len(wrong))

    def memory(i):
        return {"text": "DPCD 에서는 SET_POWER 가 00600h[2:0] 에 있고 FOO_ENABLX 는 RW 이다 [1]."}

    result = specquiz.run(project, DOC, "T2", ask=Ask(memory, items, "memory"), cap=120)
    t2 = [r["t2"] for r in result["records"]]
    none = [r["t2"] for r in result["records"] if r["item"]["none"]]
    assert none and not any(t["none_ok"] for t in none)  # never says "not in the text"
    assert sum(t["unsupported"] for t in t2) > 0.5 * len(t2)  # claims with no ground in the document
    assert not any(t["hit"] for t in t2 if t["hit_ratio"] < 1)


def test_unresolved_items_lower_a_cell_and_small_cells_have_no_grade(project, con):
    items = [i for i in specquiz.generate(con, *DOC) if i.kind == "acc"]
    assert specquiz.wilson_low(10, 10) > 0.7 and specquiz.wilson_low(0, 10) == 0 and specquiz.letter(0.95) == "A"
    # an adjudication that decided nothing leaves the row unresolved; the grid counts it as wrong
    class Judge:
        roles = {"judge": "Y", "answer": "X"}

        def author(self, text):
            return []

        def solve(self, item, text):
            return {"gold": ["acc:NOTHING=RO"], "same_model": False}

    result = specquiz.run(project, DOC, "G", judge=Judge(), cap=120)
    assert result["unresolved"] and not result["gold"]
    saved = specquiz.report(project, DOC)
    assert "미해결" in saved["header"] and "판정 모델 Y(답 모델 X와 다름)" in saved["header"]
    assert all(c["grade"] in ("–", "C") for c in saved["cells"].values() if c["unresolved"] == c["n"])
    assert items  # the acc items were among those asked
