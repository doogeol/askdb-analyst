"""Deep-research Markdown figures remain readable offline in either report format."""
import io
import xml.etree.ElementTree as ET
import zipfile

import pytest

from askdb import report_layout, visual_plan


def report(kind="bar"):
    series = [{"name": "완료", "values": [0, 9, 13]}]
    if kind == "stacked":
        series.append({"name": "검토", "values": [4, 1, 8]})
    spec = {"type": kind, "title": "자료 <수> & 추이", "series": series,
            "x": ["1", "2", "3"] if kind == "scatter" else ["=1+2", "https://example.org", "문서"]}
    figures = [{"kind": "kpi", "tiles": [{"label": "미확인 <건>", "value": 0}, {"label": "진행률", "value": "80%"}]},
               {"kind": "chart", "spec": spec}]
    return "# 결과\n\n## 근거\n\n" + visual_plan.export_markdown({"visual_plan": {"figures": figures}})


def word(text):
    data = report_layout.export(text, fmt="docx")
    return zipfile.ZipFile(io.BytesIO(data))


def test_html_keeps_kpi_and_chart_as_offline_figures():
    page = report_layout.export(report(), fmt="html").decode()
    assert page.count('class="fx-kpi"') == 2
    assert "미확인 &lt;건&gt;" in page and "<strong>0</strong>" in page and "80%" in page
    assert 'class="fx-chart"' in page and "<svg" in page and "표로 보기" in page
    assert "자료 &lt;수&gt; &amp; 추이" in page and "<pre>" not in page


@pytest.mark.parametrize(("kind", "graphic"), [
    ("bar", "barChart"), ("stacked", "barChart"), ("area", "areaChart"),
    ("line", "lineChart"), ("scatter", "scatterChart"), ("donut", "doughnutChart"),
])
def test_docx_chart_and_metrics(kind, graphic):
    with word(report(kind)) as doc:
        parts = {name: ET.fromstring(doc.read(name)) for name in doc.namelist()
                 if name.endswith((".xml", ".rels"))}
        body = parts["word/document.xml"]
        text = "".join(body.itertext())
        assert "미확인 <건>" in text and "80%" in text and '"values"' not in text
        assert "자료 <수> & 추이" in text and body.find(".//{*}tbl") is not None
        chart = body.find(".//{*}chart")
        assert chart is not None
        rels = parts["word/_rels/document.xml.rels"]
        rel = next(r for r in rels if r.get("Type").endswith("/chart"))
        assert rel.get("Id") in chart.attrib.values()
        graph = parts["word/" + rel.get("Target")]
        assert graph.find(".//{*}" + graphic) is not None
        assert "13" in [v.text for v in graph.findall(".//{*}v")]
        assert all("TargetMode" not in node.attrib for name, data in parts.items()
                   if name.endswith(".rels") for node in data)
        sheet = next(name for name in doc.namelist() if name.endswith(".xlsx"))
        with zipfile.ZipFile(io.BytesIO(doc.read(sheet))) as book:
            xml = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
            assert xml.find(".//{*}f") is None and xml.find(".//{*}hyperlink") is None
            assert "13" in [v.text for v in xml.findall(".//{*}v")]


def test_docx_no_office_writer_keeps_actual_data_as_table(monkeypatch):
    from askdb import report_visuals

    def unavailable(*args, **kwargs):
        raise ImportError("chart writer not available")

    monkeypatch.setattr(report_visuals, "office_chart", unavailable)
    with word(report("stacked")) as doc:
        body = ET.fromstring(doc.read("word/document.xml"))
        assert body.find(".//{*}chart") is None
        rows = ["".join(row.itertext()) for row in body.findall(".//{*}tr")]
        assert any("완료" in row and "검토" in row for row in rows)
        assert "문서138" in rows
        assert '"values"' not in "".join(body.itertext())


def test_other_code_and_invalid_figures_stay_escaped():
    mark = chr(96) * 3
    text = "\n\n".join(f"{mark}{lang}\n{source}\n{mark}" for lang, source in [
        ("json", '{"label":"간격", "value":10}'), ("kpi", '{"label":"<script>","value":{}}'),
        ("chart", '{"series": {}}')])
    page = report_layout.export(text, fmt="html").decode()
    assert "<script>" not in page and page.count("<pre>") == 3
    with word(text) as doc:
        body = ET.fromstring(doc.read("word/document.xml"))
        assert "간격" in "".join(body.itertext()) and body.find(".//{*}tbl") is None


def test_multiple_charts_have_distinct_embedded_data_and_trailing_kpi():
    figures = [{"kind": "kpi", "tiles": [{"label": "지연 시간", "value": 0.123456789}]}]
    text = "\n\n".join([report("line"), report("scatter"),
                         visual_plan.export_markdown({"visual_plan": {"figures": figures}})])
    with word(text) as doc:
        body = ET.fromstring(doc.read("word/document.xml"))
        assert "0.123456789" in "".join(body.itertext())
        assert len(body.findall(".//{*}chart")) == 2
        assert len(body.findall(".//{*}tbl")) == 3
        assert len(set(e.get("id") for e in body.findall(".//{*}docPr"))) == 2
        for i in (1, 2):
            chart = ET.fromstring(doc.read(f"word/charts/chart{i}.xml"))
            rels = ET.fromstring(doc.read(f"word/charts/_rels/chart{i}.xml.rels"))
            assert rels[0].get("Id") in chart.find(".//{*}externalData").attrib.values()
            target = rels[0].get("Target")
            assert target == f"../embeddings/data{i}.xlsx" and "word/" + target[3:] in doc.namelist()
    page = report_layout.export(text, fmt="html").decode()
    assert 'class="fc-dot fc-s1"' in page and "0.123456789" in page
    assert page.count('class="fx-chart"') == 2


def test_research_report_figures_including_earlier_diagram_export_to_html_and_word():
    from askdb import research_report, research_visuals

    mark = chr(96) * 3
    question = "기능 검증 단계를 정리해 줘"
    summary = "준비 후 검증을 진행했습니다."
    bodies = [("검증", f"{mark}mermaid\nflowchart TD\n a[준비] --> b[검증]\n{mark}")]
    questions = [{"id": "q1", "text": "준비"}, {"id": "q2", "text": "검증"}]
    findings = {"q1": {"findings": [{"sources": ["S1"]}]}, "q2": {"findings": [{"sources": ["S1", "S2"]}]}}
    sources = [{"id": "S1", "kind": "doc"}, {"id": "S2", "kind": "wiki"}]
    figures = research_visuals.section(question, summary, bodies, questions, findings, sources)
    bodies.append(("조사 결과 시각화", figures))
    text = research_report.assemble("검증", question, summary, "결과", bodies, [], "방법", [], "출처", "2026")
    page = report_layout.export(text, fmt="html").decode()
    assert page.count('class="fx-chart"') == 8
    assert page.count('class="fx-kpi"') >= 1 and "<table>" in page
    assert page.count('<figure class="dg-fig') == 8 and 'class="dg-fail"' not in page
    with word(text) as doc:
        body = ET.fromstring(doc.read("word/document.xml"))
        assert len(body.findall(".//{*}chart")) == 8
        assert len(body.findall(".//{*}tbl")) >= 2
        assert len(body.findall(".//{*}pic")) == 8
        assert len({node.get("id") for node in body.findall(".//{*}docPr")}) == 16
        for n in range(1, 9):
            assert doc.read(f"word/media/diagram-{n}.png").startswith(b"\x89PNG")
            assert ET.fromstring(doc.read(f"word/media/diagram-{n}.svg")).tag.endswith("svg")
