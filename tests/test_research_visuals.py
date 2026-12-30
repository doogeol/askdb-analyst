import json

from askdb import diagram_svg, md, research_visuals as rv, visual_required, visuals


def test_every_kind_in_the_report_and_real_evidence():
    questions = [{"id": "q1", "text": "준비"}, {"id": "q2", "text": "기기별 시간"}]
    findings = {"q1": {"at": "2026-12-30T12:12:00", "findings": [{"sources": ["S1"]}, {"sources": ["S1", "S2"]}]},
                "q2": {"at": "2026-12-30T12:01:02", "findings": [{"sources": ["S2"]}], "result": {
                    "columns": ["장치", "지연(ms)"], "rows": [["A", 13], ["B", 57], ["C", 62]]}}}
    sources = [{"id": "S1", "kind": "doc"}, {"id": "S2", "kind": "sql"}]
    rendered = rv.section("응답 시간", "결과를 확인했습니다.", [("분석", "응답이 다릅니다.")],
                          questions, findings, sources)
    blocks = md.blocks(rendered)
    assert any(b["type"] == "table" for b in blocks)
    charts, diagrams, metrics = [], [], []
    for b in blocks:
        if b["type"] != "code":
            continue
        if b["lang"] in ("chart", "kpi"):
            parsed = visual_required.parse_fence(b["lang"], b["text"])
            assert parsed, b
            (charts if b["lang"] == "chart" else metrics).append(parsed)
        else:
            s, record = diagram_svg.checked_scene(b["lang"], b["text"])
            assert record.get("state") != "unfixed"
            diagrams.append(s.kind)
    assert len(set(diagrams)) == 8
    assert {s["type"] for s in charts} == {"bar", "line", "area", "scatter", "donut", "stacked"}
    assert len(charts) == 8 and metrics
    assert any(s["series"][0]["values"] == [13, 57, 62] for s in charts)
    assert "q2" in rendered and "시각화 분석 시간이 초과" not in rendered
    assert rendered.index("12시01분02초") < rendered.index("12시12분00초")
    assert "문서: 10" in rendered and "조회: 11" in rendered


def test_no_extra_model_no_secret_no_fake_signals_or_calendar_dates():
    result = {"columns": ["password", "cost"], "rows": [["hidden-X", 7328], ["hidden-Y", 6888]]}
    found = {"q1": {"result": result, "sql": "private query text", "chart": {
        "type": "bar", "x": ["hidden-X", "hidden-Y"], "series": [{"name": "cost", "values": [7328, 6888]}]}}}
    report = rv.section("조사", "", [], [{"id": "q1"}], found, [])
    for s in ("hidden-", "7328", "private query", "2024-01", "clk:", "건너뜀"):
        assert s not in report
    assert "포함 여부" in report and report.count("\x60\x60\x60chart\n") == 8
    assert any(b["type"] == "table" for b in md.blocks(report))


def test_rendered_source_figures_not_duplicated_and_model_samples_not_counted():
    bar = {"type": "bar", "x": ["A", "B"], "series": [{"name": "횟수", "values": [1, 2]}]}
    body = "\x60\x60\x60chart\n" + json.dumps(bar) + "\n\x60\x60\x60\n\n" + visuals._REQUIRED_FORMATS["sequence"]
    result = rv.section("분석", "", [("절", body)], [], {}, [], preferred=["wave", "flow"])
    assert "sequenceDiagram" not in result and result.count("\x60\x60\x60chart\n") == 7
    assert result.index("\x60\x60\x60wave") < result.index("flowchart")


def test_subquestion_measurements_survive_prose_condensation():
    table = "|모델|응답(ms)|\n|---|---|\n|A|33|\n|B|44|"
    reports = rv.section("응답", "결과", [("검토", "장치별 편차가 있습니다. [S1]")],
                         [{"id": "q1", "text": "응답 시간"}], {"q1": {"text": table}}, [])
    assert "q1 자료 표" in reports
    assert '"values": [33' in reports and "44" in reports
    assert "  - [S1]" not in reports
