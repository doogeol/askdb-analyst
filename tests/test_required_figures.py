"""Explicit choices travel with an answer. A placeholder is never counted as a drawing."""
from types import SimpleNamespace

import pytest

from askdb import backends, diagram_svg, visual_plan as vp

ALL = ["chart", "table", "flow", "tree", "sequence", "state", "er", "mindmap", "timeline", "wave"]
DATA = """| 항목 | 시간(ms) |
|---|---|
| 부팅 | 30 |
| 절전 | 15 |
| 복귀 | 18 |"""
ANSWER = """## 처리 절차

1. 부팅
2. 장치 연결
3. 동기화

## 모듈 구성

- 펌웨어
  - 스케줄러
  - 장치 드라이버

## 통신

앱 → 장치: 연결 요청
장치 → 앱: 연결 응답

## 상태 전이

대기에서 실행으로 전이된다.
실행에서 완료로 전이된다.

## 데이터

orders.user_id → users.id 로 연결되고 items.order_id = orders.id 로 연결된다.

## 일정

- 2026-01-10: 기획
- 2026-03-05: 개발

| 신호 | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| clk | 0 | 1 | 0 | 1 | 0 | 1 |
| en | 0 | 0 | 1 | 1 | 1 | 1 |

""" + DATA
LIMITS = {"visual_types": dict.fromkeys(vp.CATEGORIES, False), "visual_max": 1}


def make(text, choices, result=None, chart=None):
    return vp.plan(text, result, chart, "설명해 주세요", "less", LIMITS, required=choices)


def statuses(plan):
    return {req["type"]: req["status"] for req in plan["requests"]}


def test_every_type_even_with_global_cap_one():
    plan = make(ANSWER, ALL)
    assert list(statuses(plan)) == ALL
    assert statuses(plan) == {**dict.fromkeys(ALL, "added"), "table": "included"}
    assert len({f["id"] for f in plan["figures"]}) == 9
    assert [f["lang"] for f in plan["figures"] if f["type"] == "tree"] == ["diagram", "mindmap"]
    for fig in plan["figures"]:
        if fig["kind"] == "diagram":
            assert diagram_svg.checked_scene(fig["lang"], fig["text"])[1].get("state") != "unfixed"
    assert "2026-01-10" in next(f["text"] for f in plan["figures"] if f["type"] == "timeline")
    spec = next(f["spec"] for f in plan["figures"] if f["kind"] == "chart")
    assert dict(zip(spec["x"], spec["series"][0]["values"])) == {"부팅": 30, "절전": 15, "복귀": 18}


def test_nested_outline_draws_both_and_compares_with_a_table():
    plan = make("- 장치\n  - 센서\n  - MCU", ["mindmap", "tree", "table"])
    assert statuses(plan) == dict.fromkeys(["tree", "table", "mindmap"], "added")
    assert len(plan["figures"]) == 3
    assert "센서" in vp.export_markdown({"visual_plan": plan})


@pytest.mark.parametrize("lang,source,kind", [
    ("mermaid", "sequenceDiagram\n  A->>B: reset", "sequence"),
    ("mermaid", "flowchart TD\n  A --> B", "flow"),
    ("mindmap", "- 장치\n  - 센서\n  - MCU", "mindmap"),
    ("wave", "clk: 01010101\nen: 00110011", "wave"),
])
def test_inline_diagram_is_counted_once(lang, source, kind):
    plan = make(f"```{lang}\n{source}\n```", [kind])
    assert not plan["figures"]
    assert statuses(plan) == {kind: "included"}


def test_no_invented_samples_or_silent_success():
    plan = make("자료에 측정값이 없습니다.\n\n```chart\nbroken\n```", ["chart", "wave", "state", "sequence"])
    assert statuses(plan) == dict.fromkeys(["chart", "wave", "state", "sequence"], "missing")
    assert all(req["reason"] for req in plan["requests"])
    assert not plan["figures"]


def test_sql_chart_is_a_renderable_spec_and_sensitive_result_is_not_promoted():
    result = {"columns": ["단계", "시간"], "rows": [["준비", 1], ["연결", 4]]}
    spec = {"type": "bar", "x": ["준비", "연결"], "series": [{"name": "시간", "values": [1, 4]}]}
    plan = make("", ["chart", "table"], result, spec)
    assert statuses(plan) == {"chart": "included", "table": "included"}
    assert all(req.get("source") == "sql" for req in plan["requests"])
    result["columns"][0] = "password"
    plan = make("", ["chart", "table"], result, spec)
    assert not any(req.get("source") == "sql" for req in plan["requests"])
    assert "준비" not in str(plan)


def test_hook_off_and_redraw_keep_requirements(monkeypatch):
    monkeypatch.setattr(backends, "load_settings", lambda: (LIMITS, None))
    entry = {"visuals": "off", "visual_required": ["flow", "table"], "text": "1. 열기\n2. 연결\n3. 종료"}
    plan = vp.hook(None, None, SimpleNamespace(entry=entry, question=""), SimpleNamespace(text=entry["text"]))["visual_plan"]
    assert statuses(plan) == {"flow": "added", "table": "added"}
    entry["visual_plan"] = plan
    fresh, _ = vp.forced(entry, LIMITS)
    assert statuses(fresh) == statuses(plan)
    assert fresh["figures"] == plan["figures"]
    assert "requests" not in make(ANSWER, [])


def test_plain_refusal_is_not_a_picture_and_one_of_each_is_not_truncated():
    declined = make("자료가 없습니다.", ALL)
    assert statuses(declined) == dict.fromkeys(ALL, "missing")
    from askdb import visuals
    plan = make("\n\n".join(visuals._REQUIRED_FORMATS.values()), ALL[1:])
    assert statuses(plan) == dict.fromkeys(ALL[1:], "included")
    assert not plan["figures"]


def test_messages_and_state_transitions_in_markdown():
    text = """| 송신 | 수신 | 메시지 |
| --- | --- | --- |
| 앱 | 장치 | 연결 요청 |
| 장치 | 앱 | 확인 응답 |

| 현재 상태 | 이벤트 | 다음 상태 |
| --- | --- | --- |
| 대기 | 시작 버튼 | 실행 |
| 실행 | 완료 알림 | 대기 |"""
    plan = make(text, ["state", "sequence", "table"])
    assert statuses(plan) == {"state": "added", "sequence": "added", "table": "included"}
    state, sequence = plan["figures"]
    assert "시작 버튼" in state["text"] and "연결 요청" in sequence["text"]
    assert state["source"]["from"] == "md_table" and state["source"]["n"] == 1


def test_size_limit_marks_removed_requests(monkeypatch):
    monkeypatch.setattr(vp, "MAX_PLAN_BYTES", 1200)
    plan = make(ANSWER, ALL)
    assert len(plan["figures"]) == list(statuses(plan).values()).count("added")
    assert "missing" in statuses(plan).values()


def test_time_with_unit_is_measure_and_not_date_even_if_small():
    cols = vp.analyze(["소요 시간(ms)", "월"], [[2, "1월"], [6, "2월"]])
    assert [c.kind for c in cols] == ["number", "time"]



@pytest.mark.parametrize("sql", [False, True])
def test_wave_and_chart_can_share_a_time_series(sql):
    data = {"columns": ["시간", "clk", "en"], "rows": [[i + 1, i % 2, int(i >= 3)] for i in range(8)]}
    text = "| 시간 | clk | en |\n|---|---|---|\n" + "\n".join("| %s | %s | %s |" % tuple(row) for row in data["rows"])
    plan = make("" if sql else text, ["chart", "wave"], data if sql else None)
    assert statuses(plan) == {"chart": "added", "wave": "added"}
    wave = plan["figures"][1]
    assert "clk: 01010101" in wave["text"] and "en: 00011111" in wave["text"]
    assert wave["source"]["from"] == ("sql" if sql else "md_table")



MORE = ["bar", "line", "area", "stacked", "scatter", "donut", "histogram", "kpi"]


def test_same_table_can_fulfil_multiple_chart_requests_and_exceed_automatic_limit():
    result = {"columns": ["버전", "읽기(ms)", "쓰기(ms)"],
              "rows": [[f"v{i}", 11 + i, 4 + i] for i in range(10)]}
    plan = make("", ["chart", *MORE], result)
    assert statuses(plan) == dict.fromkeys(["chart", *MORE], "added")
    assert [f["type"] for f in plan["figures"]] == MORE
    spec = {fig["type"]: fig.get("spec") for fig in plan["figures"]}
    assert spec["scatter"]["xv"] == list(range(11, 21))
    assert spec["scatter"]["series"][0]["values"] == list(range(4, 14))
    assert sum(spec["histogram"]["series"][0]["values"]) == 10
    assert len(spec["stacked"]["series"]) == 2
    assert spec["line"]["x"] == spec["area"]["x"] == [f"v{i}" for i in range(10)]
    assert sum(spec["donut"]["series"][0]["values"]) == sum(range(11, 21))


def test_request_does_not_stack_incompatible_units_or_manufacture_shares():
    table = "| 항목 | 전류(mA) | 지연(ms) |\n|---|---|---|\n| 가 | -1 | 10 |\n| 나 | 3 | 17 |"
    plan = make(table, ["line", "stacked", "donut"])
    assert statuses(plan) == {"line": "added", "stacked": "missing", "donut": "missing"}
    assert statuses(make("| 종류 | 구성비(%) |\n|---|---|\n| 가 | 10 |\n| 나 | 20 |", ["donut"])) == {"donut": "missing"}


def test_explicit_bar_and_line_keep_markdown_order_and_sql_is_not_duplicated():
    plan = make(DATA, ["chart", "bar", "line"])
    assert [f["type"] for f in plan["figures"]] == ["bar", "line"]
    assert dict(zip(plan["figures"][1]["spec"]["x"], plan["figures"][1]["spec"]["series"][0]["values"])) == {
        "부팅": 30, "절전": 15, "복귀": 18}
    result = {"columns": ["구분", "전류(mA)"], "rows": [["준비", 1], ["연결", 4]]}
    spec = {"type": "line", "x": ["준비", "연결"], "series": [{"name": "전류(mA)", "values": [1, 4]}]}
    plan = make("", ["chart", "bar", "line"], result, spec)
    assert statuses(plan) == {"chart": "included", "bar": "added", "line": "included"}
    assert len(plan["figures"]) == 1


def test_eighteen_types_keep_all_matching_figures_when_requested():
    result = {"columns": ["버전", "준비(ms)", "연결(ms)"],
              "rows": [[f"v{i}", 20 + i, 9 + i] for i in range(10)]}
    plan = make(ANSWER, ALL + MORE, result)
    assert len(statuses(plan)) == 18 and "missing" not in statuses(plan).values()
    assert len(plan["figures"]) == len({fig["id"] for fig in plan["figures"]}) == 16


def test_state_column_alias():
    assert statuses(make("| 상태 | 다음 상태 |\n|---|---|\n| 준비 | 실행 |", ["state"])) == {"state": "added"}


@pytest.mark.parametrize("text", [
    "- 장치 A: 10개\n- 장치 B: 15개\n- 장치 C: 18개",
    "10월 20개, 11월 30개, 12월 40개",
])
def test_concrete_charts_share_the_auto_charts_verified_list(text):
    kinds = ["chart", "line", "bar", "kpi"]
    plan = make(text, kinds)
    assert statuses(plan) == dict.fromkeys(kinds, "added")
    assert [f["type"] for f in plan["figures"]] == ["line", "bar", "kpi"]
    assert all(f["source"]["from"] == "list" for f in plan["figures"])
    assert plan["figures"][0]["spec"]["series"] == plan["figures"][1]["spec"]["series"]


def test_never_turn_a_mixed_unit_column_into_a_chart():
    text = "| 항목 | 값 |\n|---|---|\n| 전류 | 15mA |\n| 지연 | 10ms |"
    plan = make(text, ["chart", "bar", "line"])
    assert not plan["figures"]
    assert set(statuses(plan).values()) == {"missing"}
