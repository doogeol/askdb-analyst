"""The structure of a synthetic spec PDF (docs/design-spec-docs.md §10.1, A1–A4, A8, A10 parser side)."""
import io

import pytest

pytest.importorskip("pypdf")

import pypdf  # noqa: E402

import specpdf  # noqa: E402
from askdb import extract, specparse  # noqa: E402


@pytest.fixture(scope="module")
def variants(tmp_path_factory):
    folder = tmp_path_factory.mktemp("specs")
    made = {}
    for name, options in {"outline": {}, "toc": {"outline": False}, "heuristic": {"outline": False, "toc": False},
                          "prose": {"structure": False}}.items():
        path = folder / f"{name}.pdf"
        truth = specpdf.build(path, **options)
        made[name] = (path, truth, specparse.parse_pdf(path, extract.deadline()))
    return made


@pytest.mark.parametrize("name", ["outline", "toc", "heuristic"])
def test_a1_sections_from_each_source(variants, name):
    _, truth, parsed = variants[name]
    assert parsed.origin == name
    got = [(s.number, s.title, s.page_from) for s in parsed.sections]
    assert got == [(s["number"], s["title"], s["page"]) for s in truth["sections"]]
    by_number = {s.number: s for s in parsed.sections}
    leaf = by_number["3.5.1.2"]
    assert next(s for s in parsed.sections if s.id == leaf.parent).number == "3.5.1"
    assert {s.origin for s in parsed.sections} == {name}
    assert parsed.lines[leaf.line_from - 1] == "3.5.1.2 Link Training Sequence"
    # the body line "3.3 V supply ..." is no heading: its numbering does not follow and it is not larger
    assert not any(s.title.startswith("V supply") for s in parsed.sections)
    # printed page labels: the front matter is i, ii
    assert parsed.pages[0][1] == "i" and dict((p, label) for p, label, _ in parsed.pages)[leaf.page_from] == \
        str(leaf.page_from - truth["front"])


def test_a2_headers_footers_and_watermark_are_gone(variants):
    _, _, parsed = variants["outline"]
    text = "\n".join(parsed.lines)
    for repeated in (specpdf.HEADER, specpdf.FOOTER, specpdf.WATERMARK, "Page 12"):
        assert repeated not in text
    assert specpdf.TRAP in text  # what looks like a heading but is not stays text


def test_a3_the_procedure_is_one_block_across_the_page_break(variants):
    _, _, parsed = variants["outline"]
    steps = [b for b in parsed.blocks if b.kind == "steps"]
    assert len(steps) == 1 and len(steps[0].marks) == 12
    block = parsed.lines[steps[0].line_from - 1:steps[0].line_to]
    assert block[0].startswith("The source and the sink perform the following steps")
    assert any(specparse.PAGE_MARK.match(line) for line in block), "the synthetic procedure crosses a page"
    numbers = [int(line.split(".")[0]) for line in block if line[:1].isdigit()]
    assert numbers == list(range(1, 13))
    assert block[-1].startswith("normal video stream")  # the continuation of step 12 is in it


def test_a4_the_register_table(variants):
    _, _, parsed = variants["outline"]
    table = next(t for t in parsed.tables if t.label == "4-1")
    assert table.columns == ["Address", "Name", "Description"]
    assert len(table.rows) == 60 and table.page_to > table.page_from
    assert all(r["cells"] != table.columns for r in table.rows)  # the repeated header row is no row
    assert table.confidence >= specparse.MIN_CONFIDENCE
    wrapped = next(r for r in table.rows if r["cells"][0] == "00101h")
    assert wrapped["cells"][2] == "Main link lane count Bits 4:0 hold the lane count."
    ranged = next(r for r in table.rows if r["cells"][1] == "SINK_RESERVED")
    assert specparse.row_keys(table.columns, ranged["cells"])[:3] == (0x700, 0x70F, "SINK_RESERVED")


def test_a4_a_table_below_the_confidence_floor_stays_text():
    def line(no, *spans):
        return specparse.Line(1, 700 - no, [[x, text, 10, False] for x, text in spans], no)

    ragged = [line(1, (72, "a"), (150, "b")), line(2, (72, "c"), (190, "d")), line(3, (72, "e"), (240, "f")),
              line(4, (72, "g"), (300, "h")), line(5, (72, "i"), (350, "j"))]
    assert specparse._table(ragged, None, lambda no: None) is None


def test_a8_figure_caption_labels_and_one_page(variants):
    path, _, parsed = variants["outline"]
    figure = parsed.figures[0]
    assert (figure.label, figure.caption) == ("5-1", "Panel Power Sequencing Timing")
    for word in ("HPD", "AUX_CH", "T3", "Panel VDD"):
        assert word in figure.labels
    one = pypdf.PdfReader(io.BytesIO(specparse.page_pdf(path, figure.page)))
    assert len(one.pages) == 1 and "Figure 5-1" in one.pages[0].extract_text()


def test_a10_prose_has_no_structure(variants):
    assert variants["prose"][2] is None


def test_acronyms(variants):
    assert ("AUX", "Auxiliary Channel") in variants["outline"][2].abbr


def test_the_parse_survives_its_json(variants):
    parsed = variants["outline"][2]
    assert specparse.Parsed.from_json(parsed.to_json()) == parsed


def test_hex_words():
    assert specparse.hex_value("00600h") == specparse.hex_value("0x600") == specparse.hex_value("600h") == 0x600
    assert specparse.hex_value("each") is None and specparse.hex_value("bach") is None
