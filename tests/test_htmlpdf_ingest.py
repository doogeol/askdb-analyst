"""The converted-HTML reader is part of a sync (0.8.2 wiring): a pdf2htmlEX page is stored by its sections,
and the same page beside its PDF is not indexed twice."""
from askdb.config import Project
from askdb.db import run_query
from askdb.model import build_warehouse
from tests import conv_html


def _project(tmp_path, files):
    folder = tmp_path / "docs"
    folder.mkdir()
    for name, data in files.items():
        (folder / name).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    (tmp_path / "project.yaml").write_text(
        "name: t\nsources:\n- {name: d, type: folder, path: " + str(folder) + "}\n", encoding="utf-8")
    project = Project(tmp_path)
    build_warehouse(project, pull=False, strict=False, progress=lambda *a: None)
    return project


def test_a_converted_page_is_read_by_its_sections(tmp_path):
    project = _project(tmp_path, {"spec.html": conv_html.pdf2htmlex()})
    rows = run_query(project.warehouse, "SELECT count(*) FROM docs.sections WHERE path = 'spec.html'", max_rows=5)["rows"]
    assert rows[0][0] > 0


def test_the_copy_beside_its_pdf_is_not_indexed_twice(tmp_path):
    project = _project(tmp_path, {"spec.html": conv_html.pdf2htmlex(), "spec.pdf": b"%PDF-1.4\n%%EOF\n"})
    rows = run_query(project.warehouse, "SELECT count(*) FROM docs.chunks WHERE path = 'spec.html'", max_rows=5)["rows"]
    assert rows == [[0]]
    reasons = run_query(project.warehouse, "SELECT reason FROM agents.skipped WHERE path = 'spec.html'", max_rows=50)["rows"]
    assert any("변환본" in r[0] for r in reasons)
