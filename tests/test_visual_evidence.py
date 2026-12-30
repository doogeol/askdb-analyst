"""Explicit visuals use the measurements available even when the reply omits the user's table."""
import json

import pytest

from askdb import visual_plan as vp

CHARTS = ["bar", "line", "area", "stacked", "scatter", "donut", "histogram", "kpi"]
TABLE = """|버전|읽기(ms)|쓰기(ms)|
|---|---|---|
|v1|10|20|
|v2|13|24|
|v3|9|14|"""
SPEC = {"type": "bar", "x": ["가", "나"], "series": [{"name": "성공(건)", "values": [21, 30]},
                                                        {"name": "실패(건)", "values": [2, 5]}]}


def make(kinds, question="", text="", result=None, chart=None):
    plan = vp.plan(text, result, chart, question, "less", {"visual_max": 1}, required=kinds)
    return plan, {r["type"]: r["status"] for r in plan["requests"]}


def test_user_table_supplies_missing_types_and_is_not_an_already_visible_answer():
    question = "첨부한 수치를 비교해 줘.\n\n" + TABLE
    plan, status = make(["table", "chart", *CHARTS], question, "v3가 가장 빨랐습니다.")
    assert set(status.values()) == {"added"}
    assert len(plan["figures"]) == 9
    assert all("질문" in f["source"]["label"] for f in plan["figures"])
    fig = {f["type"]: f for f in plan["figures"]}
    assert fig["scatter"]["spec"]["xv"] == [10, 13, 9]
    assert fig["stacked"]["spec"]["series"][1]["values"] == [20, 24, 14]
    assert "읽기(ms)" in vp.export_markdown({"visual_plan": plan})
    assert not vp.plan("v3가 가장 빨랐습니다.", None, None, question, "auto", {})["figures"]


@pytest.mark.parametrize("input_type", ["question", "text"])
def test_list_measurements_have_source_and_unit(input_type):
    plan, status = make(["table", "line", "histogram", "kpi"], **{input_type: "- 장치 A: 11 ms [S2]\n- 장치 B: 13 ms [S3]"})
    assert set(status.values()) == {"added"}
    fig = plan["figures"][1]
    assert ("질문" in fig["source"]["label"]) == (input_type == "question")
    assert fig["spec"]["series"][0]["values"] == [11, 13]
    assert "ms" in fig["spec"]["series"][0]["name"]


def test_question_only_fills_missing_types_after_sql_and_reply():
    answer = "|항목|개수|\n|---|---|\n|모터|4건 [S1]|\n|센서|9건 [S2] [S4]|"
    plan, status = make(["bar", "scatter", "table"], TABLE, answer)
    assert status == {"bar": "added", "scatter": "added", "table": "included"}
    bar, scatter = plan["figures"]
    assert bar["spec"]["series"][0]["values"] == [4, 9]
    assert "질문" in scatter["source"]["label"]
    result = {"columns": ["구분", "개수"], "rows": [["가", 1], ["나", 2]]}
    plan, _ = make(["line", "scatter"], TABLE, answer, result)
    assert plan["figures"][0]["source"]["from"] == "sql"
    assert plan["figures"][1]["spec"]["xv"] == [10, 13, 9]


def test_later_columns_can_supply_valid_pairs_and_nonnegative_stacks():
    result = {"columns": ["버전", "온도(℃)", "누락(ms)", "읽기(ms)", "쓰기(ms)"],
              "rows": [["v1", -3, 1, 12, 9], ["v2", -3, None, 14, 10], ["v3", -3, None, 14, 11]]}
    plan, status = make(["area", "stacked", "histogram"], result=result)
    assert set(status.values()) == {"added"}
    area, stacked, hist = [f["spec"] for f in plan["figures"]]
    assert area["series"][0]["values"] == [12, 14, 14]
    assert [s["name"] for s in stacked["series"]] == ["읽기(ms)", "쓰기(ms)"]
    assert hist["xname"] == "읽기(ms)"
    result["rows"][1][1] = result["rows"][2][1] = None
    plan, _ = make(["scatter"], result=result)
    assert plan["figures"][0]["spec"]["xv"] == [12, 14, 14]


@pytest.mark.parametrize("source", ["direct", "fence"])
def test_valid_answer_chart_has_reusable_measurements(source):
    text = "```chart\n" + json.dumps(SPEC) + "\n```" if source == "fence" else ""
    plan, status = make(["bar", "line", "stacked", "table"], text=text, chart=SPEC if not text else None)
    assert status == {"bar": "included", "line": "added", "stacked": "added", "table": "added"}
    for fig in plan["figures"]:
        if fig["kind"] == "chart":
            assert fig["spec"]["series"] == SPEC["series"]


@pytest.mark.parametrize("bad", [
    {**SPEC, "series": [{"name": "계", "values": [1]}]},
    {**SPEC, "series": [{"name": "계", "values": [1, True]}]},
    {**SPEC, "series": [{"name": "계", "values": [1, float("inf")]}]},
    {**SPEC, "series": [{"name": "api_key", "values": [1, 2]}]},
    {**SPEC, "folded": 4},
    {"type": "line", "x": "가", "y": ["계"]},
])
def test_invalid_or_aggregated_specs_do_not_become_measurements(bad):
    plan, status = make(["line", "histogram", "scatter"], chart=bad)
    assert set(status.values()) == {"missing"}
    assert not plan["figures"]


@pytest.mark.parametrize("question", [
    "```python\n" + TABLE + "\n```",
    TABLE.replace("버전", "api_key"),
    "- password: 123\n- token: 456",
    "- 분석 1건\n- 그래프 2개",
    "매출 2024, 2025년 비교. 수치 두 개를 만들어줘.",
])
def test_no_invented_or_sensitive_figures_from_question(question):
    plan, status = make(["bar", "scatter", "table", "state"], question)
    assert set(status.values()) == {"missing"}
    assert not plan["figures"]


@pytest.mark.parametrize("values", [("12ms [S1]", "2s [S2]"), ("12ms [S1]", "23"), ("12 [S1] 4", "8")])
def test_citations_never_join_digits_or_erase_unit_conflicts(values):
    table = "|항목|값|\n|---|---|\n|가|%s|\n|나|%s|" % values
    plan, status = make(["chart", "bar", "line"], table)
    assert set(status.values()) == {"missing"}
    assert not plan["figures"]


def test_question_supplies_named_transitions_without_claiming_a_message_exchange():
    question = "|현재 상태|이벤트|다음 상태|\n|---|---|---|\n|대기|시작|실행|\n|실행|종료|대기|"
    plan, status = make(["state", "sequence"], question)
    assert status == {"state": "added", "sequence": "missing"}
    assert "시작" in plan["figures"][0]["text"]


def test_secret_sql_never_exposes_its_chart():
    result = {"columns": ["password", "계"], "rows": [["가", 1], ["나", 2]]}
    plan, status = make(["bar", "line"], result=result, chart=SPEC)
    assert set(status.values()) == {"missing"}
    assert not plan["figures"]


def test_valid_chart_and_kpi_fences_are_visible_and_counted_once():
    kpi = {"label": "지연(ms)", "value": 0}
    text = f"```chart\n{json.dumps(SPEC)}\n```\n\n```kpi\n{json.dumps(kpi)}\n```"
    plan, status = make(["chart", "bar", "kpi", "line"], text=text)
    assert status == {"chart": "included", "bar": "included", "kpi": "included", "line": "added"}
    assert [f["type"] for f in plan["figures"]] == ["line"]


@pytest.mark.parametrize("kind, data", [
    ("kpi", {"label": "온도", "value": ""}),
    ("kpi", {"label": None, "value": 5}),
    ("kpi", {"label": "온도", "value": True}),
    ("bar", {**SPEC, "series": [{"values": [1]}]}),
    ("stacked", {**SPEC, "type": "stacked", "series": [{"values": [1, 2]}]}),
    ("scatter", {**SPEC, "type": "scatter", "x": ["1_000", 2]}),
    ("scatter", {**SPEC, "type": "scatter", "xv": [1, None]}),
    ("donut", {**SPEC, "type": "donut", "series": [{"values": [-1, 2]}]}),
    ("donut", {**SPEC, "type": "donut", "series": [{"values": [None, 0]}]}),
])
def test_malformed_fences_do_not_prevent_recovery_from_the_question(kind, data):
    lang = "kpi" if kind == "kpi" else "chart"
    plan, status = make([kind], TABLE, f"```{lang}\n{json.dumps(data)}\n```")
    assert status == {kind: "added"}
    assert "질문" in plan["figures"][0]["source"]["label"]


def test_scatter_numeric_labels_are_reusable_and_missing_values_stay_missing():
    from askdb.visual_required import parse_fence

    raw = {"kind": "scatter", "x": ["1.5", "-2", "3e+1"], "series": [{"values": [4, None, 9]}]}
    result = parse_fence("chart", json.dumps(raw))
    assert result["type"] == "scatter" and result["xv"] == [1.5, -2, 30]
    assert result["series"][0]["values"] == [4, None, 9]


@pytest.mark.parametrize("head, cells", [
    ("값", ["12ms", "23"]),
    ("값(ms)", ["12ms", "23s"]),
    ("값(ms)", ["1s", "2s"]),
])
def test_automatic_chart_choice_does_not_bypass_unit_validation(head, cells):
    text = f"|항목|{head}|\n|---|---|\n|가|{cells[0]}|\n|나|{cells[1]}|"
    plan, status = make(["chart", "bar"], text=text)
    assert set(status.values()) == {"missing"}
    assert not plan["figures"]


def test_redraw_and_hook_recover_even_if_a_detector_fails(monkeypatch):
    from types import SimpleNamespace

    from askdb import backends

    def broken(*args, **kwargs):
        raise ValueError("unreadable source")

    monkeypatch.setattr(vp, "plan", broken)
    monkeypatch.setattr(backends, "load_settings", lambda: ({}, None))
    entry = {"text": "결과입니다.", "question": "결과는?", "visual_required": ["bar", "state"]}
    ask = SimpleNamespace(entry=entry, question=entry["question"])
    initial = vp.hook(None, None, ask, SimpleNamespace(text=entry["text"]))["visual_plan"]
    again, added = vp.forced(entry, {})
    assert initial["figures"] == again["figures"]
    assert [f["type"] for f in again["figures"]] == ["bar", "state"]
    assert added == 2 and again["forced"] and not initial["forced"]
    with pytest.raises(ValueError, match="unreadable"):
        vp.forced(entry, {}, target={"from": "text"}, want="chart")
