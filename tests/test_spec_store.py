"""A spec PDF in the warehouse (docs/design-spec-docs.md §10.1: A3–A7, A9–A13 storage side), and
local HTML pages read like collected ones."""
import duckdb
import pytest

pytest.importorskip("pypdf")

import specpdf  # noqa: E402
from askdb import agent, cite, extract, ingest, model, scoped, sources, specparse, specstore  # noqa: E402
from askdb.config import Project  # noqa: E402


def make_project(root, data, name="spec"):
    project = Project(root)
    project.root.mkdir(parents=True)
    project.config_path.write_text("name: p\nsources: []\n", encoding="utf-8")
    project.load_overrides()
    sources.add(project, str(data), name=name)
    return project


def rows(project, sql, *args):
    con = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        return con.execute(sql, list(args)).fetchall()
    finally:
        con.close()


@pytest.fixture(scope="module")
def spec(tmp_path_factory):
    base = tmp_path_factory.mktemp("store")
    data, notes = base / "data", base / "notes"
    data.mkdir()
    notes.mkdir()
    specpdf.build(data / "eDP_v1.5.pdf")
    (notes / "memo.md").write_text("# memo\nlink training is in the spec\n", encoding="utf-8")
    project = make_project(base / "p", data)
    sources.add(project, str(notes), name="notes")
    model.sync(project)
    return project


def test_a3_the_procedure_is_one_chunk(spec):
    found = rows(spec, "SELECT c.content, m.part, m.parts FROM docs.chunks c JOIN docs.chunk_meta m USING (chunk_id) "
                       "WHERE m.kind = 'steps'")
    assert len(found) == 1
    content = found[0][0]
    positions = [content.index(f"{n}. ") for n in range(1, 13)]
    assert positions == sorted(positions)


def test_every_chunk_names_its_section_and_page_and_the_lines_are_the_stored_ones(spec):
    from askdb import files

    heads = rows(spec, "SELECT m.head FROM docs.chunk_meta m JOIN docs.chunks c USING (chunk_id) WHERE m.kind = 'steps'")
    assert heads[0][0].startswith("[eDP_v1.5 > 3 Link Layer > 3.5 > 3.5.1 > 3.5.1.2 Link Training Sequence | ")
    # the file viewer rebuilds the document from the chunks: line numbers must not move
    total = rows(spec, "SELECT lines FROM docs.files WHERE path = 'eDP_v1.5.pdf'")[0][0]
    text = files.read(spec, "spec", "eDP_v1.5.pdf", 1, total)["text"].split("\n")
    start = rows(spec, "SELECT line_from FROM docs.sections WHERE number = '3.5.1.2'")[0][0]
    assert text[start - 1] == "3.5.1.2 Link Training Sequence"


def test_a4_rows_and_table_chunks(spec):
    assert rows(spec, "SELECT count(*) FROM docs.spec_rows r JOIN docs.spec_tables t USING (source, path, table_id) "
                      "WHERE t.label = '4-1'") == [(60,)]
    heads = rows(spec, "SELECT m.head FROM docs.chunk_meta m WHERE m.kind = 'table' AND m.head LIKE '%Table 4-1%'")
    assert len(heads) >= 2 and all("| Address | Name | Description |" in h for h, in heads)


@pytest.mark.parametrize("query", ["DPCD 0x600", "00600h", "600h"])
def test_a5_hex_finds_the_row(spec, query):
    first = rows(spec, "SELECT content FROM docs.search(?) LIMIT 1", query)[0][0]
    assert "00600h SET_POWER" in first


def test_a5_register_and_tokens(spec):
    found = rows(spec, "SELECT section, name, addr_lo, addr_hi, page FROM docs.register('00705h')")
    assert [f[:4] for f in found] == [("4.1", "SINK_RESERVED", 0x700, 0x70F)]
    assert rows(spec, "SELECT name FROM docs.register('set_power')") == [("SET_POWER",)]
    tokens = dict(rows(spec, "SELECT w, docs.tokenize(w) FROM (VALUES ('each'), ('0x600'), ('00600h'), ('SET_POWER')) t(w)"))
    assert not any(t.startswith("hx") for t in tokens["each"])
    assert "hx600" in tokens["0x600"] and "hx600" in tokens["00600h"] and "setpower" in tokens["SET_POWER"]


def test_a6_cross_references_and_the_section_macro(spec):
    assert rows(spec, "SELECT count(*) FROM docs.xrefs WHERE target_kind = 'section' AND target = '3.5.1.2'") == [(1,)]
    got = rows(spec, "SELECT section, start_line FROM docs.section('eDP', '§3.5.1.2')")
    assert got and {g[0] for g in got} == {"3.5.1.2"}
    assert [g[1] for g in got] == sorted(g[1] for g in got)
    assert sum(len(c) for c, in rows(spec, "SELECT content FROM docs.section('eDP', '3')")) < 12_000 + 6_000


def test_a7_a_hit_on_step_nine_brings_all_twelve_steps(spec):
    found = agent.find_snippets(spec, "adjusts pre-emphasis level requested until symbol lock achieved")
    first = found[0]
    assert first["section"] == "3.5.1.2 Link Training Sequence" and first["kind"] in ("steps", "text")
    context = "\n".join(item["content"] for item in found)
    for n, step in enumerate(specpdf.STEPS, 1):
        assert f"{n}. {step.partition(' the ')[0]}" in context
    assert sum(len(item["content"]) for item in found) <= 16_000
    assert first["content"].startswith("[eDP_v1.5 > 3 Link Layer")


def test_a9_the_evidence_shows_section_and_page(spec):
    found = agent.find_snippets(spec, "adjusts pre-emphasis level requested until symbol lock achieved")

    class Answer:
        evidence, sql, cite, text = found, None, True, ""

    item = cite.bind(spec, Answer)[0]
    page = rows(spec, "SELECT page_from FROM docs.sections WHERE number = '3.5.1.2'")[0][0]
    assert item["spec"] == f"§3.5.1.2 · {page}쪽"
    plain = agent.find_snippets(spec, "memo link training is in the spec")
    memo = next(item for item in plain if item["source"] == "notes")
    assert set(memo) == {"n", "source", "path", "lines", "content", "found", "scores"}  # and how it was found


def test_a10_no_structure_or_out_of_time_chunks_as_before(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    specpdf.build(data / "prose.pdf", structure=False)
    specpdf.build(data / "slow.pdf")
    project = make_project(tmp_path / "p", data)
    calls = {"n": 0}

    def late():
        def check(*_):
            calls["n"] += 1
            if calls["n"] > 3:
                raise extract.Unreadable("시간 초과(60초)")
        return check

    monkeypatch.setattr(specstore, "deadline", late)
    model.sync(project)
    monkeypatch.undo()
    got = rows(project, "SELECT path, start_line, end_line, content FROM docs.chunks WHERE source = 'spec' ORDER BY chunk_id")
    loader = ingest.Loader(None, tmp_path)
    expected = []
    for name in ("prose.pdf", "slow.pdf"):
        body, _ = extract.text_of(data / name)
        _, chunks = loader._document("spec", name, ".pdf", 0, "", body)
        expected += [(name, a, b, c) for _, _, _, a, b, c in chunks]
    assert sorted(got) == sorted(expected)
    assert rows(project, "SELECT count(*) FROM docs.chunk_meta") == [(0,)]
    assert any("구조 분석 시간 초과" in r for r, in rows(project, "SELECT reason FROM agents.skipped"))


def test_a11_only_changed_pdfs_are_parsed(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    specpdf.build(data / "a.pdf")
    specpdf.build(data / "b.pdf", outline=False)
    project = make_project(tmp_path / "p", data)
    calls = []
    real = specparse.parse_pdf
    monkeypatch.setattr(specparse, "parse_pdf", lambda path, check: calls.append(path.name) or real(path, check))
    model.sync(project)
    assert sorted(calls) == ["a.pdf", "b.pdf"]
    before = rows(project, "SELECT count(*) FROM docs.sections")
    calls.clear()
    model.sync(project)
    assert calls == [] and rows(project, "SELECT count(*) FROM docs.sections") == before
    # without the reuse of the last build the parse cache still answers
    (project.local / "file-stamps.json").unlink(missing_ok=True)
    project.warehouse.unlink()
    model.sync(project)
    assert calls == [] and rows(project, "SELECT count(*) FROM docs.sections") == before
    specpdf.build(data / "b.pdf", outline=False, filler=90)
    model.sync(project)
    assert calls == ["b.pdf"]
    calls.clear()
    monkeypatch.setattr(specparse, "PARSER", specparse.PARSER + 1)
    project.warehouse.unlink()
    model.sync(project)
    assert sorted(calls) == ["a.pdf", "b.pdf"]


def test_a12_a_narrowed_copy_holds_no_other_source(spec):
    copy = scoped.narrowed(spec, ["notes"])
    con = duckdb.connect(str(copy.warehouse), read_only=True)
    try:
        for table in specstore.TABLES:
            assert con.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
        assert con.execute("SELECT count(*) FROM docs.chunks WHERE source = 'spec'").fetchone() == (0,)
    finally:
        con.close()
    kept = scoped.narrowed(spec, ["spec"])
    con = duckdb.connect(str(kept.warehouse), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM docs.spec_rows").fetchone()[0] == rows(
            spec, "SELECT count(*) FROM docs.spec_rows")[0][0]
    finally:
        con.close()


def test_a13_secrets_in_cells_are_redacted(spec):
    cells = rows(spec, "SELECT cells FROM docs.spec_rows WHERE list_contains(cells, 'VENDOR_FIELD_30')")
    assert cells and "[REDACTED]" in cells[0][0][2]
    for table, column in [("docs.spec_rows", "cells::VARCHAR"), ("docs.chunks", "content"), ("docs.chunk_meta", "head")]:
        assert rows(spec, f"SELECT count(*) FROM {table} WHERE contains({column}, 'hunter2')") == [(0,)]


def test_an_encrypted_pdf_is_skipped_as_before(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    specpdf.build(data / "locked.pdf", encrypt="secret")
    (data / "a.md").write_text("hello\n", encoding="utf-8")
    project = make_project(tmp_path / "p", data)
    model.sync(project)
    assert rows(project, "SELECT reason FROM agents.skipped WHERE path = 'locked.pdf'") == [(extract.LOCKED_PDF,)]
    assert rows(project, "SELECT count(*) FROM docs.sections") == [(0,)]


def test_local_html_is_read_like_a_collected_page(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "page.html").write_text(
        "<!doctype html><html><head><title>Guide</title><style>.x{color:red}</style>"
        "<script>function secretSauce(){}</script></head><body><nav>Home | About</nav>"
        "<h1>Install</h1><p>Run the installer.</p>"
        "<table><tr><th>Key</th><th>Value</th></tr><tr><td>port</td><td>8080</td></tr>"
        "<tr><td>host</td><td>local</td></tr></table></body></html>", encoding="utf-8")
    (data / "view.html").write_text("<div>{{ user.name }}</div>\n<p>{% if x %}y{% endif %}</p>\n", encoding="utf-8")
    (data / "page.jsp").write_text("<html><body><%= request.getParameter(\"a\") %></body></html>\n", encoding="utf-8")
    project = make_project(tmp_path / "p", data)
    model.sync(project)
    page = "\n".join(c for c, in rows(project, "SELECT content FROM docs.chunks WHERE path = 'page.html'"))
    assert "Run the installer." in page and "# Guide" in page and "port | 8080" in page
    for markup in ("<p>", "secretSauce", "color:red", "Home | About"):
        assert markup not in page
    assert rows(project, "SELECT count(*) FROM agents.tables WHERE origin = 'page.html#t1'") == [(1,)]
    template = "\n".join(c for c, in rows(project, "SELECT content FROM docs.chunks WHERE path = 'view.html'"))
    assert "{{ user.name }}" in template and "<div>" in template
    assert "<%=" in rows(project, "SELECT content FROM docs.chunks WHERE path = 'page.jsp'")[0][0]


def test_the_sync_fills_the_trust_side_and_the_answer_hooks_use_it(spec):
    """0.8.2 wiring: after the load the witnesses, editions and relations exist; a register question carries
    the fact rows (specfacts.extra_hook), an unknown name is asked back without the model, and an answer
    on spec text gets entry["trust"] from the deterministic checks."""
    from askdb import specfacts, web

    assert rows(spec, "SELECT count(*) FROM docs.trust_rows")[0][0] > 0
    assert rows(spec, "SELECT count(*) FROM docs.spec_docs")[0][0] == 1
    assert rows(spec, "SELECT count(*) FROM docs.regs WHERE name = 'LINK_BW_SET'")[0][0] == 1
    notes, only, fields = specfacts.extra_hook(spec, None, {}, {"question": "LINK_BW_SET 의 주소와 비트는?"})
    assert only is None and notes and fields["spec_frame"]["rows"]
    assert "spec_gate" not in fields and specfacts.gated(fields) is None
    _, _, typo = specfacts.extra_hook(spec, None, {}, {"question": "LINK_BW_SETT 의 값은?"})
    if typo.get("spec_gate"):  # a name that resolves to nothing: asked back, no model
        assert specfacts.gated(typo)["clarification"]
    found = agent.find_snippets(spec, "LINK_BW_SET main link bandwidth setting")
    answer = agent.Answer(text="LINK_BW_SET 의 주소는 00100h 이다 [1].", evidence=found, cite=True)

    class Ask:
        entry = fields

    added = web.trust_hook(spec, None, Ask, answer)
    assert added["trust"]["claims"] and "사람 확인 없음" in added["trust"]["label"]
