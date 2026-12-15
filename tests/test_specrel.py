"""Registers, fields, procedures and their relations from a synthetic spec
(docs/design-spec-relations.md §9.1, R1–R9; R10–R16 belong to pieces 2–4)."""
import duckdb
import pytest

pytest.importorskip("pypdf")

import specpdf_rel  # noqa: E402
from askdb import model, scoped, sources, specrel  # noqa: E402
from askdb.config import Project  # noqa: E402


def make(base, name="spec", **options):
    data = base / "data"
    data.mkdir(parents=True, exist_ok=True)
    specpdf_rel.build(data / "eDP_rel.pdf", **options)
    project = Project(base / "p")
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name=name)
    model.sync(project)
    return project


def q(project, sql, *args):
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        cursor = con.execute(sql, list(args))
        columns = [d[0] for d in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    finally:
        con.close()


@pytest.fixture(scope="module")
def spec(tmp_path_factory):
    return make(tmp_path_factory.mktemp("rel"))


def field(project, name):
    return q(project, "SELECT * FROM docs.fields WHERE name = ?", name)[0]


def test_r1_registers_and_fields(spec):
    regs = {r["reg_key"]: r for r in q(spec, "SELECT * FROM docs.regs")}
    assert regs["r:00070"]["name"] == "FOO_CAPABILITY" and regs["r:00070"]["access"] == "RO"
    assert (regs["r:00700"]["addr_hi"], regs["r:00700"]["size_bytes"]) == (0x70F, 16)  # the range row
    foo = field(spec, "FOO_ENABLE")
    assert (foo["field_key"], foo["bit_hi"], foo["bit_lo"], foo["access"]) == ("r:00170[0:0]", 0, 0, "RW")
    mode = field(spec, "FOO_MODE")
    assert (mode["bit_hi"], mode["bit_lo"]) == (3, 2)
    values = q(spec, "SELECT value, meaning, reserved FROM docs.field_values WHERE field_key = ? ORDER BY line",
               mode["field_key"])
    assert [(v["value"], v["reserved"]) for v in values] == [(0, False), (1, False), (None, True)]
    assert q(spec, "SELECT reserved FROM docs.fields WHERE field_key = 'r:00070[7:1]'") == [{"reserved": True}]
    # the other form: a Bits column, other header words (Offset, Field, Access)
    assert (field(spec, "FOO_ACTIVE")["access"], field(spec, "FOO_ERROR")["access"]) == ("RO", "W1C")
    assert field(spec, "FOO_ERROR")["field_key"] == "r:02070[1:1]"
    assert field(spec, "BAR_ENABLE")["rev_min"] == "1.4"


def test_r2_the_procedure(spec):
    steps = q(spec, "SELECT * FROM docs.proc('FOO Entry')")
    assert [s["step_no"] for s in steps] == list(range(1, 9))
    s = {x["step_no"]: x for x in steps}
    assert (s[1]["action"], s[1]["target"], s[1]["actor"]) == ("read", "00070h[0]", "source")
    assert (s[2]["action"], s[2]["target"], s[2]["value"], s[2]["cond"]) == ("write", "00170h[0]", 1, "If FOO_CAP = 1")
    assert (s[3]["action"], s[3]["timeout_us"]) == ("wait", 200)
    assert (s[4]["action"], s[4]["target"], s[4]["value"], s[4]["timeout_us"]) == ("poll", "02070h[0]", 1, 10_000)
    assert s[4]["on_fail"] == "the Source clears FOO_ENABLE"
    assert (s[5]["target"], s[5]["value"]) == ("00170h[3:2]", 1)
    assert (s[6]["timeout_text"], s[6]["timeout_us"]) == ("T3", None)


def test_r3_edges_and_quotes(spec):
    edges = q(spec, "SELECT * FROM docs.edges WHERE origin <> 'steps'")
    got = {(e["kind"], e["from_key"], e["to_key"]) for e in edges}
    assert got == {("gated_by", "r:00170[0:0]", "r:00070[0:0]"),
                   ("requires_rev", "r:00170[1:1]", "r:00071[7:0]"),
                   ("mutually_exclusive", "r:00170[1:1]", "r:00170[0:0]"),
                   ("status_of", "r:02070[0:0]", "r:00170[0:0]"),
                   ("follows", "p:4.1", "p:3.1")}
    assert next(e for e in edges if e["kind"] == "requires_rev")["rev_min"] == "1.4"
    assert len(q(spec, "SELECT * FROM docs.edges WHERE origin = 'steps' AND from_key LIKE 'p:4.1#%'")) == 7
    # every quote is a line of its section as stored
    rows = q(spec, "SELECT e.quote, s.line_from, s.line_to FROM docs.edges e JOIN docs.sections s USING (source, path, section_id)")
    text = q(spec, "SELECT string_agg(content, chr(10) ORDER BY start_line) AS t FROM docs.chunks WHERE source = 'spec'")[0]["t"]
    lines = text.split("\n")
    for row in rows:
        assert any(row["quote"] in lines[n - 1] for n in range(row["line_from"], row["line_to"] + 1)), row


def test_r4_no_edge_when_unsure(spec):
    issues = q(spec, "SELECT kind, subject FROM docs.rel_issues")
    assert {"kind": "ambiguous", "subject": "BAZ_ENABLE"} in issues
    assert {"kind": "unresolved", "subject": "GHOST_ENABLE"} in issues
    assert sum(i["kind"] in ("ambiguous", "unresolved") for i in issues) == 2
    baz = field(spec, "BAZ_ENABLE")["field_key"]
    assert q(spec, "SELECT count(*) AS n FROM docs.edges WHERE from_key = ? OR to_key = ?", baz, baz) == [{"n": 0}]


def test_r5_cross_checks(spec):
    kinds = {i["kind"]: i["subject"] for i in q(spec, "SELECT kind, subject FROM docs.rel_issues")}
    assert kinds["overlap"] == "r:00171[3:0] r:00171[2:1]"
    assert kinds["ro_write"] == "r:02070[0:0]"
    assert kinds["value_width"] == "r:00171[5:4]"


def test_r6_closure(spec):
    deps = {d["name"]: d for d in q(spec, "SELECT * FROM docs.deps('BAR_ENABLE')")}
    assert deps["EDP_DPCD_REV"]["kind"] == "requires_rev" and deps["FOO_ENABLE"]["kind"] == "mutually_exclusive"
    assert deps["FOO_CAP"]["depth"] == 2
    affects = {a["name"] for a in q(spec, "SELECT * FROM docs.affects('FOO_CAP')")}
    assert {"FOO_ENABLE", "BAR_ENABLE"} <= affects


def test_r6_a_cycle_ends_with_each_key_once(tmp_path):
    project = make(tmp_path, cycle=True)
    assert len(q(project, "SELECT * FROM docs.edges WHERE kind = 'gated_by'")) == 2
    found = q(project, "SELECT * FROM docs.deps('FOO_ENABLE')")
    keys = [f["key"] for f in found]
    assert len(keys) == len(set(keys)) and not any(f["truncated"] for f in found)
    assert {f["name"] for f in found} == {"FOO_CAP", "BAR_ENABLE", "EDP_DPCD_REV"}
    # FOO_ENABLE -> FOO_CAP -> BAR_ENABLE -> (not with) FOO_ENABLE: the walk is a cycle, gated_by alone is not
    assert not q(project, "SELECT kind FROM docs.rel_issues WHERE kind = 'cycle'")


def test_r7_procedure_chain(spec):
    chain = q(spec, "SELECT * FROM docs.proc_chain('FOO Entry')")
    procs = [c["name"] for c in chain if c["role"] == "proc"]
    assert procs == ["Link Training Sequence", "FOO Entry"]
    assert "FOO_CAP" in {c["name"] for c in chain if c["role"] == "pre"}


def test_r8_decisions(tmp_path):
    project = make(tmp_path)
    gate = q(project, "SELECT edge_key FROM docs.edges WHERE kind = 'gated_by'")[0]["edge_key"]
    status = q(project, "SELECT edge_key FROM docs.edges WHERE kind = 'status_of'")[0]["edge_key"]
    specrel.decide(project, gate, "confirmed")
    specrel.decide(project, status, "rejected")
    specrel.decide(project, "r:00170[3:2]", "edited", {"name": "FOO_MODE_SELECT"})
    model.sync(project)
    assert q(project, "SELECT status, confidence FROM docs.edges WHERE edge_key = ?", gate) == [
        {"status": "confirmed", "confidence": 1.0}]
    assert q(project, "SELECT * FROM docs.edges WHERE edge_key = ?", status) == []
    assert not any(r["kind"] == "status_of" for r in q(project, "SELECT * FROM docs.field('FOO_ENABLE')"))
    edited = q(project, "SELECT name, origin, status FROM docs.fields WHERE field_key = 'r:00170[3:2]'")
    assert edited == [{"name": "FOO_MODE_SELECT", "origin": "person", "status": "confirmed"}]
    # the section's text changes: the confirmation is stale
    specpdf_rel.build(tmp_path / "data" / "eDP_rel.pdf", tweak=True)
    model.sync(project)
    assert q(project, "SELECT status FROM docs.edges WHERE edge_key = ?", gate) == [{"status": "stale"}]


def test_r9_extraction_once_and_scoped(tmp_path, monkeypatch):
    calls = []
    real = specrel.extract
    monkeypatch.setattr(specrel, "extract", lambda parsed, lines: calls.append(1) or real(parsed, lines))
    project = make(tmp_path)
    assert calls == [1]
    project.warehouse.unlink()
    model.sync(project)
    assert calls == [1] and q(project, "SELECT count(*) AS n FROM docs.regs")[0]["n"] > 0
    other = tmp_path / "notes"
    other.mkdir()
    (other / "a.md").write_text("notes\n", encoding="utf-8")
    sources.add(project, str(other), name="notes")
    model.sync(project)
    copy = scoped.narrowed(project, ["notes"])
    con = duckdb.connect(str(copy.warehouse), read_only=True)
    try:
        for table in specrel.TABLES:
            assert con.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
    finally:
        con.close()


def test_r5_a_gated_by_cycle_is_an_issue():
    def edge(a, b):
        return specrel.Edge(specrel.key_of("gated_by", a, b), "gated_by", "field", a, "field", b, None, None,
                            None, 1, 1, "")

    rel = specrel.Rel(edges=[edge("x", "y"), edge("y", "x")])
    assert [i.kind for i in specrel.crosscheck(rel)] == ["cycle", "cycle"]
