"""The planner of 자동 시각화 (askdb/visual_plan.py, docs/design-auto-visuals.md): the contract, every detector of
B.3-B.5 at its threshold for each level, scoring and limits, dedupe, idempotence, no invented data, the dataviz rules,
hostile labels, the fence fallback, exports and pins. The lead's corpus (tests/autoviz_corpus.py) is run at the end."""
from __future__ import annotations

import copy
import gc
import importlib
import json
import random
import re
import time
from pathlib import Path

import pytest

from askdb import chart, dash_fs, dash_objects, diagram_svg, md, slides, visual_plan as vp, visuals
from askdb.config import Project

STATIC = Path(vp.__file__).parent / "static"
SETTINGS = {"visual_types": vp.default_types(), "visual_max": 4}
LEVELS = ["less", "auto", "always"]


def R(columns, rows, truncated=False):
    return {"columns": columns, "rows": rows, "truncated": truncated}


def make(text="", result=None, level="auto", question="", chart_=None, settings=None, **kw):
    return vp.plan(text, result, chart_, question, level, settings if settings is not None else SETTINGS, **kw)


def types(plan):
    return [f["type"] for f in plan["figures"]]


def months(n):
    return [f"{m}월" for m in range(1, n + 1)]


def line_result(n):
    return R(["월", "매출"], [[m, 100 + i * 10] for i, m in enumerate(months(n))])


# --- the contract ----------------------------------------------------------------------------------------------

KINDS = {"chart": {"line", "area", "bar", "stacked", "scatter", "donut", "histogram"}, "kpi": {"kpi"},
         "table": {"table", "matrix"}, "diagram": {"flow", "tree", "sequence", "er", "timeline", "state", "wave"}}


def check_plan(plan):
    assert set(plan) == {"v", "level", "figures", "decisions", "ms", "forced"} and plan["v"] == 1
    assert plan["level"] in visuals.LEVELS and isinstance(plan["forced"], bool) and plan["ms"] >= 0
    assert len(plan["decisions"]) <= 12
    for d in plan["decisions"]:
        assert set(d) == {"what", "made", "why"} and isinstance(d["what"], str) and isinstance(d["why"], str)
        assert d["made"] is None or d["made"] in vp.MADE.values()
    assert len(plan["figures"]) <= 8 and len({f["id"] for f in plan["figures"]}) == len(plan["figures"])
    for f in plan["figures"]:
        assert re.fullmatch(r"vp-[0-9a-f]{8}", f["id"]) and 0 <= f["score"] <= 1
        assert f["kind"] in KINDS and f["type"] in KINDS[f["kind"]] and f["category"] in vp.CATEGORIES
        assert f["category"] != "wave" and f["caption"] and "\n" not in f["caption"]
        assert set(f["source"]) == {"from", "n", "label"} and f["source"]["from"] in ("sql", "md_table", "list", "text", "fence")
        if f["kind"] == "chart":
            s = f["spec"]
            assert s["type"] in chart.KINDS and len(s["x"]) and 1 <= len(s["series"]) <= 8
            assert all(len(x["values"]) == len(s["x"]) for x in s["series"])
        elif f["kind"] == "kpi":
            assert 2 <= len(f["tiles"]) <= 6 and all(set(t) == {"label", "value"} for t in f["tiles"])
        elif f["kind"] == "table":
            t = f["table"]
            assert len(t["rows"]) <= 30 and not set(t["bars"]) & set(t["spark"])
            assert all(0 <= i < len(t["columns"]) for i in t["bars"] + t["spark"])
        else:
            assert f["lang"] in vp.DRAWN and diagram_svg.scene_of(f["lang"], f["text"])
    assert len(json.dumps(plan, ensure_ascii=False).encode("utf-8")) <= vp.MAX_PLAN_BYTES


def test_the_contract_of_a_plan_with_every_kind_of_figure():
    wide = R(["이름", "1월", "2월", "3월", "4월", "합계"], [[f"p{i}", i, i + 1, i + 3, i + 2, i * 4] for i in range(5)])
    text = "절차:\n1. 접수\n2. 확인\n3. 처리\n4. 종료\n"
    plan = make(text, wide, "always")
    check_plan(plan)
    assert {"bar", "table", "flow"} <= set(types(plan))
    for result in (R(["a", "b", "c"], [[1, 2, 3]]), line_result(5), R(["x"], [[i] for i in range(30)])):
        check_plan(make("", result, "always"))


def test_a_plan_with_nothing_is_valid_and_says_why():
    plan = make("서울이 가장 큽니다.")
    check_plan(plan)
    assert plan["figures"] == [] and plan["decisions"][0]["made"] is None and plan["decisions"][0]["why"].startswith("건너뜀")
    check_plan(make("", None))


def test_the_time_words_are_the_pages(tmp_path):
    js = (STATIC / "visuals.js").read_text(encoding="utf-8")
    for name, rx in (("TIME_NAME", vp.TIME_NAME), ("TIME_VALUE", vp.TIME_VALUE)):
        found = re.search(rf"const {name} = /(.*)/([a-z]*);", js)
        assert found and found[1] == rx.pattern and found[2] == "i" and rx.flags & re.IGNORECASE
    for name, expect in [("월", True), ("date", True), ("order_date", True), ("매출", False), ("금액", False), ("시간", True)]:
        assert bool(vp.TIME_NAME.search(name)) is expect, name
    for value, expect in [("2024-01", True), ("2024-01-05 10:30", True), ("3월", True), ("2024년 5월", True), ("Q2", True),
                          ("2024Q3", True), ("120", False), ("서울", False)]:
        assert bool(vp.TIME_VALUE.match(value)) is expect, value
    for value in ("3주차", "202401", "2024-W05", "2분기"):
        assert vp.is_time_value(value), value


# --- column typing and the SQL shapes (B.2, B.3) -----------------------------------------------------------------

def test_columns_are_typed():
    cols = vp.analyze(["월", "지역", "매출", "비율(%)", "user_id", "주민등록번호", "요일", "메모"],
                      [["1월", "서울", "1,200", "12%", 1, "x", "월", "a"], ["2월", "부산", "900", "8%", 2, "y", "화", "b"]])
    kinds = {c.name: c.kind for c in cols}
    assert kinds == {"월": "time", "지역": "category", "매출": "number", "비율(%)": "number", "user_id": "id",
                     "주민등록번호": "secret", "요일": "ordinal", "메모": "category"}
    assert [c.unit for c in cols if c.name == "비율(%)"] == ["%"]
    assert vp.analyze(["응답시간"], [[120], [340]])[0].kind == "number"          # a time-like name, not a time
    assert vp.analyze(["1월", "2월"], [[1, 2], [3, 4]])[0].kind == "number"      # a period as a header is a measure
    assert vp.analyze(["x"], [["3.5억"], ["1억"]])[0].kind in ("category", "wide")  # 억 is refused, never guessed


def S(plan, i=0):
    return plan["figures"][i]


def test_s1_one_row_several_numbers_are_tiles():
    plan = make("", R(["건수", "금액", "평균"], [[10, 2000, 200.5]]))
    assert types(plan) == ["kpi"] and [t["label"] for t in S(plan)["tiles"]] == ["건수", "금액", "평균"]
    assert [t["value"] for t in S(plan)["tiles"]] == ["10", "2,000", "200.5"]
    one = make("", R(["건수"], [[10]]))
    assert one["figures"] == [] and one["decisions"][0]["why"] == "건너뜀: 1행"
    assert make("", R(["a", "b"], [[1, 2]]), "less")["figures"] == []      # no tiles under 적게


def test_s2_a_relation_listing_is_an_er_diagram():
    plan = make("", R(["left_table", "left_column", "right_table", "right_column"],
                      [["orders", "user_id", "users", "id"], ["items", "order_id", "orders", "id"]]))
    f = S(plan)
    assert f["type"] == "er" and f["lang"] == "mermaid" and "orders ||--o{ users" in f["text"] and f["score"] >= .8
    assert types(make("", R(["from_table", "from_column", "to_table", "to_column"], [["a", "x", "b", "y"]]))) == ["er"]
    many = R(["left_table", "left_column", "right_table", "right_column"], [[f"t{i}", "a", f"t{i + 1}", "b"] for i in range(20)])
    assert S(make("", many))["text"].count("||--o{") <= 11


@pytest.mark.parametrize("level, rows, made", [("less", 2, False), ("less", 3, False), ("less", 4, True), ("auto", 2, True), ("auto", 3, True),
                                              ("always", 2, True), ("always", 1, False)])
def test_s3_a_time_and_a_value_is_a_line_from_the_threshold(level, rows, made):
    plan = make("", line_result(rows), level)
    if rows == 2:
        assert types(plan) == (["bar"] if made else [])     # two time values: before/after, a bar
    else:
        assert (types(plan) == ["line"]) is made, plan["decisions"]


def test_s3_details():
    f = S(make("", R(["날짜", "매출", "누적 매출"], [["2024-03", 3, 6], ["2024-01", 1, 1], ["2024-02", 2, 3]]), "always"))
    assert f["spec"]["x"] == ["2024-01", "2024-02", "2024-03"] and f["spec"]["series"][1]["values"] == [1, 3, 6]  # time order
    assert f["type"] in ("line", "area")
    gap = S(make("", R(["월", "매출"], [["1월", 1], ["2월", None], ["3월", 3]])))
    assert gap["spec"]["series"][0]["values"] == [1, None, 3]               # no invented point
    rows = [[f"2024-{m:02d}-{d:02d}", m * d] for m in range(1, 13) for d in range(1, 29)]
    big = S(make("", R(["날짜", "값"], rows)))
    assert big["type"] == "line" and len(big["spec"]["x"]) == 336 and "앞" not in big["caption"]
    assert make("", R(["날짜", "값"], rows * 2))["figures"] == []                    # the same date twice: not guessed at


def test_s3_units_and_sizes_never_share_an_axis():
    result = R(["월", "매출", "비율(%)", "건수"], [[m, 1_000_000 + i, 10 + i, 30000 + i] for i, m in enumerate(months(6))])
    plan = make("", result, "always")
    for f in plan["figures"]:
        names = [s["name"] for s in f["spec"]["series"]]
        assert not ({"매출", "비율(%)"} <= set(names)) and not ({"비율(%)", "건수"} <= set(names))
    assert len(plan["figures"]) >= 2        # the next measure gets its own chart when the figure count allows


def test_s4_before_and_after_two_rows_is_a_bar():
    plan = make("", R(["기간", "매출", "비용"], [["작년", 100, 50], ["올해", 150, 60]]))
    f = S(plan)
    assert f["type"] == "bar" and [s["name"] for s in f["spec"]["series"]] == ["매출", "비용"] and f["spec"]["x"] == ["작년", "올해"]
    assert types(make("", R(["지역", "매출"], [["서울", 1], ["부산", 2]]))) == []    # two categories: no chart under 자동


def test_s5_parts_of_a_whole_are_a_donut():
    plan = make("", R(["구분", "비율"], [["A", 50], ["B", 30], ["C", 20]]))
    assert types(plan) == ["donut"] and S(plan)["spec"]["series"][0]["values"] == [50, 30, 20]
    assert types(make("", R(["구분", "건수"], [["A", 50], ["B", 30], ["C", 25]]))) == ["bar"]      # not a whole
    assert types(make("", R(["구분", "점유율"], [["A", 5], ["B", 3], ["C", 1]]))) == ["donut"]      # a name that says so
    nine = R(["구분", "비율"], [[f"c{i}", 10] for i in range(9)] + [["d", 10]])
    assert types(make("", nine)) == ["bar"]                                                        # more than 8 rows
    negative = R(["구분", "비율"], [["A", 150], ["B", -30], ["C", -20]])
    assert "donut" not in types(make("", negative))
    seven = R(["구분", "비율"], [[f"c{i}", 100 / 7] for i in range(7)])
    assert S(make("", seven))["spec"]["x"][-1] == "기타" and S(make("", seven))["spec"]["x"].__len__() == 6


def test_s6_categories_are_sorted_bars_and_the_top_20_say_so():
    f = S(make("", R(["지역", "매출"], [["서울", 100], ["부산", 300], ["대구", 200], ["광주", 50]])))
    assert f["type"] == "bar" and f["spec"]["x"] == ["부산", "대구", "서울", "광주"]               # nominal: sorted desc
    ordinal = S(make("", R(["요일", "방문"], [["월", 1], ["화", 5], ["수", 3], ["목", 2]])))
    assert ordinal["spec"]["x"] == ["월", "화", "수", "목"]                                          # ordinal: source order
    many = R(["항목", "값"], [[f"i{n:02d}", n + 1] for n in range(40)])
    f = S(make("", many))
    assert len(f["spec"]["x"]) == 20 and "외 20개" in f["caption"] and "기타" not in f["spec"]["x"]
    assert make("", R(["항목", "값"], [["a", 1], ["a", 2], ["b", 3]]))["figures"] == []              # labels repeat
    stack = S(make("", R(["지역", "A", "B", "합계"], [["서울", 1, 2, 3], ["부산", 2, 2, 4], ["대구", 5, 1, 6]]), "always"))
    assert stack["type"] == "stacked" and [s["name"] for s in stack["spec"]["series"]] == ["A", "B"]


def test_s7_long_form_is_a_pivot_with_nulls_not_zeros():
    rows = [[f"{m}월", r, m * 10 + i] for m in range(1, 5) for i, r in enumerate(["서울", "부산", "대구"])]
    rows.pop(3)
    f = S(make("", R(["월", "지역", "매출"], rows)))
    assert f["type"] == "line" and len(f["spec"]["series"]) == 3
    assert None in [v for s in f["spec"]["series"] for v in s["values"]]                            # a missing cell is null
    stacked = S(make("", R(["지역", "상품", "매출"], [[r, p, i * 3 + j] for i, r in enumerate("가나다") for j, p in enumerate("XYZ")])))
    assert stacked["type"] == "stacked" and len(stacked["spec"]["series"]) == 3
    ten = [[f"{m}월", f"c{c}", c + m] for m in range(1, 5) for c in range(10)]
    p = S(make("", R(["월", "구분", "값"], ten)))
    assert len(p["spec"]["series"]) == 8 and "외 2개 계열 제외" in p["caption"]                      # at most 8 series


def test_s8_two_numbers_are_a_scatter_and_s9_one_number_a_histogram():
    pts = R(["키", "몸무게"], [[150 + i, 50 + i * 0.7 + (i % 3)] for i in range(12)])
    f = S(make("", pts))
    assert f["type"] == "scatter" and len(f["spec"]["xv"]) == 12 and f["spec"]["xname"] == "키"
    assert make("", R(["키", "몸무게"], pts["rows"][:7]))["figures"] == []
    values = [[(i * 7) % 23 + 1] for i in range(40)]
    h = S(make("", R(["금액"], values)))
    assert h["type"] == "histogram" and sum(h["spec"]["series"][0]["values"]) == 40 and len(h["spec"]["x"]) <= 12
    assert re.fullmatch(r"[\d.]+–[\d.]+", h["spec"]["x"][0])
    assert make("", R(["금액"], values[:9]))["figures"] == []
    assert make("", R(["금액"], [[5]] * 20))["figures"] == []                                       # all equal: nothing to see


def test_s10_a_wide_table_gets_bars_and_period_columns_sparklines():
    wide = R(["이름", "1월", "2월", "3월", "4월", "합계"], [[f"p{i}", i, i + 1, i + 3, i + 2, i * 4] for i in range(5)])
    t = next(f for f in make("", wide)["figures"] if f["type"] == "table")
    assert t["table"]["spark"] == [1, 2, 3, 4] and 5 not in t["table"]["spark"] and not set(t["table"]["bars"]) & set(t["table"]["spark"])
    cols = ["이름", "a", "b", "c", "d", "e"]
    plain = R(cols, [[f"p{i}", i, 10 - i, i * 2, 3, i * i] for i in range(6)])
    t = next(f for f in make("", plain)["figures"] if f["type"] == "table")
    assert t["table"]["spark"] == [] and 0 < len(t["table"]["bars"]) <= 4 and t["table"]["rows"][0][0] == "p0"
    assert all(f["type"] != "table" for f in make("", plain, "less")["figures"])                     # no bars under 적게
    neg = R(cols, [[f"p{i}", -i, i, i * 2, 3, i] for i in range(6)])
    t = next(f for f in make("", neg)["figures"] if f["type"] == "table")
    assert 1 not in t["table"]["bars"]                                                                # a negative column has no bar
    assert len(next(f for f in make("", R(cols, [[f"p{i}", i, 1, 2, 3, i] for i in range(50)]), "always")["figures"]
                   if f["type"] == "table")["table"]["rows"]) == 30


def test_a_sensitive_column_is_never_a_label_measure_or_tile():
    plan = make("", R(["이름", "주민등록번호"], [["a", "900101-1234567"], ["b", "910101-2234567"]]))
    assert plan["figures"] == [] and "민감한 열" in plan["decisions"][0]["why"]
    mixed = R(["월", "매출", "비밀번호"], [[m, i, "1111"] for i, m in enumerate(months(5))])
    assert "비밀번호" not in json.dumps(make("", mixed, "always"), ensure_ascii=False)
    wide = R(["이름", "a", "b", "c", "d", "비밀번호"], [[f"p{i}", i, i, i, i, "x"] for i in range(5)])
    assert all("비밀번호" not in f["table"]["columns"] for f in make("", wide, "always")["figures"] if f["kind"] == "table")


# --- Markdown tables and lists (B.4) --------------------------------------------------------------------------

MDTABLE = "| 월 | 매출 |\n|---|---|\n| 1월 | 10 |\n| 2월 | 20 |\n| 3월 | 15 |\n| 4월 | 30 |\n"


def test_a_markdown_table_goes_through_the_same_shapes():
    plan = make("월별 매출입니다.\n\n" + MDTABLE)
    f = S(plan)
    assert f["type"] == "line" and f["source"] == {"from": "md_table", "n": 0, "label": "답의 표 1"} and f["spec"]["series"][0]["values"] == [10, 20, 15, 30]
    two = make(MDTABLE + "\n그리고\n\n" + MDTABLE.replace("매출", "비용"))
    assert sorted(f["source"]["n"] for f in two["figures"] if f["source"]["from"] == "md_table") == [0, 1]


def test_a_table_equal_to_the_result_is_skipped_and_a_text_only_table_never_a_matrix():
    result = R(["월", "매출"], [["1월", 10], ["2월", 20], ["3월", 15], ["4월", 30]])
    plan = make(MDTABLE, result)
    assert [f["source"]["from"] for f in plan["figures"]] == ["sql"]
    assert any(d["what"] == "답의 표 1" and d["why"] == "건너뜀: SQL 결과와 같은 표" for d in plan["decisions"])
    text = "| 이름 | 역할 | 비고 |\n|---|---|---|\n| a | x | y |\n| b | z | w |\n"
    plan = make(text, None, "always")
    assert plan["figures"] == [] and any("이미 표로 보임" in d["why"] for d in plan["decisions"])


LIST = "지역별 건수:\n- 서울: 120건\n- 부산: 80건\n- 대구: 60건\n- 광주: 40건\n"


@pytest.mark.parametrize("level, items, made", [("less", 3, False), ("less", 4, True), ("auto", 2, False), ("auto", 3, True),
                                               ("always", 3, True), ("forced", 2, True), ("forced", 1, False)])
def test_label_number_lists_from_the_threshold(level, items, made):
    body = "\n".join(f"- {name}: {n}건" for name, n in list(zip(["서울", "부산", "대구", "광주"], [120, 80, 60, 40]))[:items])
    plan = make("건수는 다음과 같습니다.\n" + body, None, "auto" if level == "forced" else level,
                "지역별 건수 차트로 비교" if level == "less" else "", forced=level == "forced")
    got = [f for f in plan["figures"] if f["source"]["from"] == "list"]
    assert bool(got) is made, plan["decisions"]
    if got:
        assert got[0]["spec"]["x"][0] == "서울" and got[0]["spec"]["series"][0]["values"][0] == 120


def test_lists_with_mixed_units_or_repeated_names_are_left_alone():
    assert make("- 서울: 120건\n- 부산: 80%\n- 대구: 60원\n")["figures"] == []
    assert make("- 서울: 120건\n- 서울: 80건\n- 대구: 60건\n")["figures"] == []
    year = make("- 2022: 10\n- 2023: 20\n- 2024: 30\n- 2025: 35\n")
    assert types(year) == ["line"]                                   # year labels are a time


def test_a_comparison_of_options_is_a_matrix_only_when_the_level_allows():
    text = "### 옵션 A\n- 비용: 낮음\n- 속도: 빠름\n\n### 옵션 B\n- 비용: 높음\n- 속도: 느림\n"
    plan = make(text, None, "always")
    f = S(plan)
    assert f["type"] == "matrix" and f["kind"] == "table" and f["table"]["columns"] == ["항목", "옵션 A", "옵션 B"] and not f["table"]["bars"]
    assert f["table"]["rows"] == [["비용", "낮음", "높음"], ["속도", "빠름", "느림"]]
    assert make(text, None, "less")["figures"] == []


# --- prose detectors (B.5), each at its threshold for each level -------------------------------------------------

def steps(n, mark="num"):
    items = ["접수한다", "확인한다", "승인한다", "지급한다", "정산한다", "종료한다"][:n]
    out = []
    for i, t in enumerate(items, 1):
        out.append({"num": f"{i}. {t}", "paren": f"({i}) {t}", "circle": f"{'①②③④⑤⑥'[i - 1]} {t}",
                    "word": f"{['첫째', '둘째', '셋째', '넷째', '다섯째', '여섯째'][i - 1]}, {t}", "step": f"Step {i}: {t}",
                    "dan": f"{i}단계: {t}"}[mark])
    return "처리 절차입니다.\n" + "\n".join(out) + "\n"


def cue(n):
    return " ".join(["먼저 서버를 켠다.", "그다음 로그인한다.", "이어서 조회한다.", "마지막으로 저장한다."][:n - 1] +
                    (["마지막으로 저장한다."] if n == 4 and False else []))


def chain(n):
    return "흐름: " + " → ".join(["접수", "검토", "승인", "지급", "정산"][:n])


def timeline(n):
    return "일정:\n" + "\n".join(f"- 2024-0{i}-10: {t}" for i, t in enumerate(["기획", "개발", "시험", "출시"][:n], 1))


def seq(n):
    lines = ["클라이언트가 서버에 요청을 보낸다.", "서버가 DB에 쿼리를 전송한다.", "DB가 서버에 결과를 반환한다.", "서버가 클라이언트에 응답한다."]
    return "\n".join(lines[:n])


def states(n):
    lines = ["대기에서 실행으로 전이된다.", "실행에서 완료로 전이된다.", "실행에서 오류로 전이된다.", "오류에서 대기로 전이된다."]
    return "상태 전이는 다음과 같다.\n" + "\n".join(lines[:n])


def tree(n):
    rows = ["- 본부", "  - 개발팀", "    - 백엔드", "    - 프론트", "  - 영업팀", "    - 국내", "    - 해외"]
    return "조직 구성입니다.\n\n" + "\n".join(rows[:n]) + "\n"


# (builder, figure type, {level: minimum}); under 적게 only procedure and sequence are read, and a prose figure needs the
# question to ask for it (the source weight 0.85 keeps it under 0.75 otherwise)
THRESHOLDS = [
    (lambda n: steps(n), "flow", {"less": 4, "auto": 3, "always": 3, "forced": 2}, "절차를 흐름도로"),
    (chain, "flow", {"auto": 3, "always": 3, "forced": 2}, ""),
    (timeline, "timeline", {"auto": 3, "always": 3, "forced": 2}, ""),
    (seq, "sequence", {"less": 3, "auto": 2, "always": 2, "forced": 1}, "시퀀스 다이어그램으로"),
    (states, "state", {"auto": 2, "always": 2, "forced": 1}, ""),
]


@pytest.mark.parametrize("builder, kind, minimum, asking", THRESHOLDS, ids=["procedure", "chain", "timeline", "sequence", "state"])
@pytest.mark.parametrize("level", ["less", "auto", "always", "forced"])
def test_each_prose_detector_at_its_threshold(builder, kind, minimum, asking, level):
    forced = level == "forced"
    if level not in minimum:
        assert [f for f in make(builder(4), None, "auto" if forced else level, asking, forced=forced)["figures"]] == []
        return
    need = minimum[level]
    low = make(builder(need - 1), None, "auto" if forced else level, asking, forced=forced) if need > 1 else {"figures": []}
    high = make(builder(need), None, "auto" if forced else level, asking, forced=forced)
    assert kind not in types(low), (level, low["decisions"])
    assert kind in types(high), (level, high["decisions"])
    check_plan(high)


@pytest.mark.parametrize("mark", ["num", "paren", "circle", "word", "step", "dan"])
def test_each_marker_family_of_a_procedure(mark):
    plan = make(steps(4, mark))
    f = S(plan)
    assert types(plan) == ["flow"] and f["text"].count("#강조") == 1 and f["lang"] == "diagram" and "s1 -> s2" in f["text"]
    assert "절차 4단계" == f["caption"]


def test_a_procedure_is_also_read_from_the_cue_words():
    f = S(make("먼저 서버를 켠다. 그다음 로그인한다. 마지막으로 보고서를 저장한다."))
    assert f["type"] == "flow" and "서버를 켠다" in f["text"] and "보고서를 저장한다" in f["text"]


def test_a_step_with_a_branch_gets_a_decision_box_and_one_emphasis():
    f = S(make("1. 입력을 읽는다\n2. 값이 비어 있으면 오류를 표시하고, 아니면 저장한다\n3. 결과를 보여 준다\n"))
    assert f["text"].count("@판단") == 1 and f["text"].count("#강조") == 1 and "@판단 #강조" in f["text"]
    assert "-> s2n: 아니면" in f["text"] or "아니면" in f["text"]


def test_a_long_procedure_keeps_the_first_boxes_and_says_how_many_were_left():
    text = "\n".join(f"{i}. 항목 {i}을 한다" for i in range(1, 13))
    f = S(make(text))
    assert "외 4단계" in f["text"] and f["caption"].startswith("절차 12단계") and "앞 8단계만 그림" in f["caption"]
    assert f["text"].count(": ") == 9                                                         # 8 steps and the last box
    f = S(make(text + "\n13. 항목 13을 한다\n14. 항목 14을 한다", None, "always"))
    assert "외 3단계" in f["text"] and "앞 11단계만 그림" in f["caption"]


def test_an_arrow_chain_merges_equal_labels_and_the_greater_than_form_needs_spaces_and_three():
    f = S(make("접수 → 검토 → 승인\n접수 → 반려\n"))
    assert f["text"].count("n1:") == 1 and "n1 -> n2" in f["text"] and "n1 -> n4" in f["text"]
    assert types(make("접수 > 검토 > 승인")) == ["flow"]
    assert make("접수 > 검토")["figures"] == [] and make("a->b")["figures"] == []
    assert make("크기 5>3 이다")["figures"] == []


def test_cause_and_effect_when_chained():
    text = "비로 인해 도로가 침수된다. 도로 침수 때문에 교통이 마비된다."
    assert types(make(text, None, "auto")) == ["flow"] and types(make(text, None, "always")) == ["flow"]   # three boxes in a chain
    assert make("비로 인해 도로가 침수된다. 노래 때문에 소음이 커진다.", None, "always")["figures"] == []


def test_sequence_forms_and_reply_arrows():
    f = S(make(seq(4)))
    assert f["lang"] == "mermaid" and f["text"].startswith("sequenceDiagram") and "-->>" in f["text"] and "participant p1 as 클라이언트" in f["text"]
    g = S(make("A->>B: 요청\nB-->>A: 응답\n"))
    assert "p1->>p2: 요청" in g["text"] and "p2-->>p1: 응답" in g["text"]
    h = S(make("A → B: 보냄\nB → C: 전달\n"))
    assert h["type"] == "sequence"
    seven = "\n".join(f"a{i}가 b{i}에 요청을 보낸다." for i in range(4))
    assert make(seven)["figures"] == []                                                       # more than 6 actors


def test_state_timeline_er_and_tree_forms():
    assert "[*]" not in S(make(states(3)))["text"]
    started = S(make(states(3) + "\n초기 상태는 대기이다."))
    assert "[*] --> s1" in started["text"]
    t = S(make("- 2024-01-10: 기획\n- 2024-03-05: 개발\n- 2024-06-30: 출시\n"))
    assert t["text"].splitlines()[1].strip().startswith("2024-01-10")
    shuffled = S(make("- 2024-06-30: 출시\n- 2024-01-10: 기획\n- 2024-03-05: 개발\n"))
    assert shuffled["text"].splitlines()[1].strip().startswith("2024-01-10")                  # sorted when every date parses
    mixed = S(make("- 3월: 기획\n- 2024-01-05: 개발\n- Q3: 출시\n"))
    assert mixed["text"].splitlines()[1].strip().startswith("3월")                            # not one scale: text order
    er = S(make("orders.user_id → users.id 로 연결되고 items.order_id = orders.id 로 연결된다."))
    assert er["type"] == "er" and "orders ||--o{ users" in er["text"]
    assert S(make("users 1:N orders 이고, orders N:M tags 이다."))["type"] == "er"
    assert types(make("orders.user_id → users.id 하나뿐")) == []
    tr = S(make(tree(7)))
    assert tr["type"] == "tree" and tr["category"] == "diagram" and "n1 -> n2" in tr["text"] and "#강조" not in tr["text"]
    mind = S(make(tree(7), None, "auto", "마인드맵으로 보여줘"))
    assert mind["category"] == "mindmap"
    assert mind["lang"] == "mindmap" and mind["text"].startswith("제목: ") and "- 본부" in mind["text"]   # the mind map's own renderer
    from askdb import mindmap_svg
    assert mindmap_svg.scene_of_source(mind["text"]).kind == "mindmap"


def test_a_table_of_zeros_and_ones_is_a_waveform_drawn_by_wave_svg():
    rows = "| 신호 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |\n|---|---|---|---|---|---|---|---|---|\n" \
           "| clk | 0 | 1 | 0 | 1 | 0 | 1 | 0 | 1 |\n| en | 0 | 0 | 1 | 1 | 1 | 1 | 0 | 0 |\n"
    plan = make("신호 값입니다.\n\n" + rows, None, "auto", "신호 타이밍을 보여줘")
    wave = next(f for f in plan["figures"] if f["category"] == "wave")
    assert wave["kind"] == "diagram" and wave["lang"] == "wave" and "clk: 01010101" in wave["text"] and "en: 00111100" in wave["text"]
    from askdb import wave_svg
    assert wave_svg.scene(wave["text"]).kind == "wave"
    off = make("신호 값입니다.\n\n" + rows, None, "auto", "신호 타이밍을 보여줘",
               settings={"visual_types": {**vp.default_types(), "wave": False}, "visual_max": 4})
    assert all(f["category"] != "wave" for f in off["figures"])
    plain = make("값입니다.\n\n| 이름 | 값 |\n|---|---|\n| a | 0 |\n| b | 1 |\n", None, "auto", "표")
    assert all(f["category"] != "wave" for f in plain["figures"])


def test_a_planner_figure_goes_through_the_layout_gate(monkeypatch):
    seen = []
    real = diagram_svg.checked_scene
    monkeypatch.setattr(diagram_svg, "checked_scene", lambda *a, **k: (seen.append(a[0]), real(*a, **k))[1])
    make(tree(7))
    assert "diagram" in seen
    monkeypatch.setattr(diagram_svg, "checked_scene", lambda *a, **k: (real(*a, **k)[0], {"state": "unfixed"}))
    assert [f for f in make(tree(7))["figures"] if f["kind"] == "diagram"] == []   # one the gate could not clean is not shown


@pytest.mark.parametrize("level, nodes, levels, made", [("less", 6, 3, False), ("auto", 3, 2, False),
                                                       ("auto", 4, 2, True), ("always", 3, 2, True), ("forced", 3, 1, True)])
def test_tree_thresholds(level, nodes, levels, made):
    flat_rows = ["- 본부", "  - 개발팀", "  - 영업팀", "    - 국내", "    - 해외", "      - 서울", "      - 부산"]
    rows = flat_rows[:nodes]
    forced = level == "forced"
    text = "구성 체계:\n\n" + "\n".join(["- a", "- b", "- c"]) if forced else "다음과 같습니다.\n\n" + "\n".join(rows)
    plan = make(text, None, "auto" if forced else level, "구조도로", forced=forced)
    assert ("tree" in types(plan)) is made, (level, plan["decisions"])


def test_a_tree_past_the_box_cap_folds_the_rest_into_one_counted_box():
    rows = ["- 루트"] + [f"  - 항목{i}" for i in range(14)]
    f = S(make("조직 구조:\n\n" + "\n".join(rows), None, "always"))
    assert f["text"].count(": ") <= 13 and re.search(r"외 \d+개", f["text"]) and f["text"].count("외 ") == 1


# --- scoring, levels, limits, switches ---------------------------------------------------------------------------

def test_n_per_level_and_visual_max():
    result = R(["월", "매출", "비율(%)", "건수", "이익률(%)"], [[m, 1000 + i, 10 + i, 5 * 10 ** 6 + i, 5 + i] for i, m in enumerate(months(6))])
    text = steps(4) + "\n" + chain(4) + "\n" + timeline(4)
    for level, top, n in [("less", 4, 1), ("auto", 4, 4), ("auto", 1, 1), ("auto", 8, 8), ("always", 4, 6), ("always", 8, 8), ("always", 2, 4)]:
        plan = make(text, result, level, settings={"visual_types": vp.default_types(), "visual_max": top})
        assert len(plan["figures"]) <= n, (level, top, types(plan))
    assert len(make(text, result, "auto", settings={"visual_max": 1})["figures"]) == 1
    big = make(text, result, "off", forced=True)
    assert big["level"] == "off" and big["forced"] is True and 1 < len(big["figures"]) <= 8


def test_figures_are_ranked_by_score_then_source_and_off_makes_nothing_by_itself():
    plan = make(steps(4) + chain(4), line_result(5), "always")
    scores = [f["score"] for f in plan["figures"]]
    assert scores == sorted(scores, reverse=True) and plan["figures"][0]["source"]["from"] == "sql"
    assert vp.params("off", False, None, None, None)["name"] == "auto"      # the hook never plans for 끄기 (see the hook test)


def test_the_type_switches_filter_by_category_and_a_forced_want_ignores_them():
    off = {**vp.default_types(), "chart": False}
    s = {"visual_types": off, "visual_max": 4}
    plan = make(steps(4), line_result(5), settings=s)
    assert types(plan) == ["flow"] and any("설정에서 이 종류를 껐음" in d["why"] for d in plan["decisions"])
    forced = make(steps(4), line_result(5), "auto", settings=s, forced=True, want="chart", target={"from": "sql", "n": 0})
    assert types(forced) == ["line"]
    assert make(steps(4), line_result(5), "auto", settings=s, forced=True)["figures"][0]["type"] != "line"      # whole answer: still filtered
    mind = make(tree(7), None, "auto", "마인드맵", settings={"visual_types": {**vp.default_types(), "mindmap": False}})
    assert mind["figures"] == []
    wave = make(steps(4), None, settings={"visual_types": {**vp.default_types(), "wave": False}})
    assert types(wave) == ["flow"]


def test_want_picks_the_kind_and_a_target_one_source_only():
    text = MDTABLE + "\n" + steps(4)
    plan = make(text, line_result(4), "auto", forced=True, target={"from": "md_table", "n": 0}, want="chart")
    assert len(plan["figures"]) == 1 and plan["figures"][0]["source"] == {"from": "md_table", "n": 0, "label": "답의 표 1"}
    assert plan["forced"] is True
    flow = make(text, line_result(4), "auto", forced=True, target={"from": "text", "n": 0}, want="flow")
    assert types(flow) == ["flow"]
    miss = make(MDTABLE, None, "auto", forced=True, target={"from": "md_table", "n": 0}, want="flow")
    assert miss["figures"] == [] and miss["decisions"]
    with pytest.raises(LookupError):
        make(MDTABLE, None, "auto", forced=True, target={"from": "md_table", "n": 3})
    with pytest.raises(LookupError):
        make("글", None, "auto", forced=True, target={"from": "sql", "n": 0})
    d = make("", R(["이름", "역할"], [["a", "x"], ["b", "y"]]), forced=True, target={"from": "sql", "n": 0}, want="chart")
    assert d["figures"] == [] and d["decisions"][0]["why"] == "건너뜀: 숫자 열이 없음"


def test_scoring_adds_the_question_and_penalises_clipped_and_flat_charts():
    base = make("", R(["지역", "매출"], [["a", 1], ["b", 2], ["c", 3], ["d", 4]]))
    asked = make("", R(["지역", "매출"], [["a", 1], ["b", 2], ["c", 3], ["d", 4]]), question="지역별 차트로 비교해 줘")
    assert asked["figures"][0]["score"] > base["figures"][0]["score"]
    flat = make("", R(["지역", "매출"], [["a", 5], ["b", 5], ["c", 5], ["d", 5]]))
    assert flat["figures"][0]["score"] < base["figures"][0]["score"]
    lopsided = make("", R(["지역", "매출"], [["a", 1000], ["b", 1], ["c", 1], ["d", 1]]))
    assert lopsided["figures"][0]["score"] < base["figures"][0]["score"]
    clipped = make("", R(["항목", "값"], [[f"i{n:02d}", n + 1] for n in range(40)]))
    assert clipped["figures"][0]["score"] < base["figures"][0]["score"]
    sql = make("", R(["월", "매출"], [[m, i + 1] for i, m in enumerate(months(4))]))["figures"][0]["score"]
    md_ = make(MDTABLE)["figures"][0]["score"]
    assert md_ < sql                                                                            # the source weight


def test_limits_long_text_many_rows_and_the_size_of_a_plan(monkeypatch):
    plan = make("문장입니다. " * 20000)
    assert any("앞 60,000자만 봄" in d["why"] for d in plan["decisions"])
    tail = make("가" * 70000 + "\n" + steps(4))
    assert tail["figures"] == []                                                                # past 60,000: not read
    rows = [[f"2024-{(i // 28) % 12 + 1:02d}-{i % 28 + 1:02d}-{i}", i] for i in range(700)]
    big = make("", R(["날짜", "값"], [[f"{2000 + i // 12}-{i % 12 + 1:02d}", i] for i in range(700)], truncated=True))
    f = S(big)
    assert len(f["spec"]["x"]) == 500 and "앞 500행 기준" in f["caption"]
    wide = R([f"c{i}" for i in range(60)], [[1] * 60] * 3)
    check_plan(make("", wide, "always"))
    # a plan past 60 KB drops its lowest figures first
    monkeypatch.setattr(vp, "MAX_PLAN_BYTES", 700)
    plan = make(steps(4) + chain(4), line_result(5), "always")
    assert len(json.dumps(plan, ensure_ascii=False).encode()) <= 700 or plan["figures"] == []
    assert any("저장 크기 제한" in d["why"] for d in plan["decisions"])


def test_the_time_budget_skips_the_rest_with_one_decision(monkeypatch):
    ticks = iter(range(0, 10_000, 1))
    monkeypatch.setattr(vp, "_now", lambda: next(ticks))
    plan = make(steps(4) + chain(4))
    assert [d["why"] for d in plan["decisions"]].count("건너뜀: 시간 초과") == 1


def test_speed_of_the_biggest_inputs():
    text = "\n".join(f"- 항목{i}: {i}" for i in range(300)) + "\n" + steps(6) * 40 + ("문장 → 문장 → 문장\n" * 300)
    rows = R(["날짜", "a", "b", "c", "d", "e"], [[f"2000-01-{i}", i, i, i, i, i] for i in range(500)])
    make(text, rows)                       # the first call loads what it reads
    t = time.perf_counter()
    plan = make(text, rows, "always")
    assert (time.perf_counter() - t) * 1000 < 250 and plan["ms"] < 250


# --- dedupe ----------------------------------------------------------------------------------------------------------

def test_a_model_chart_suppresses_the_sql_chart_but_not_the_table():
    wide = R(["이름", "a", "b", "c", "d", "e"], [[f"p{i}", i, 10 - i, i * 2, 3, i * i] for i in range(6)])
    plan = make("", wide, "always", chart_={"type": "bar", "x": "이름", "y": ["a"]})
    assert "bar" not in types(plan) and "table" in types(plan)
    assert any(d["why"] == "건너뜀: 모델이 차트를 그림" for d in plan["decisions"])
    forced = make("", wide, "always", chart_={"type": "bar", "x": "이름", "y": ["a"]}, forced=True, want="chart", target={"from": "sql", "n": 0})
    assert "bar" in types(forced)
    assert "bar" in types(make("", wide, "always", chart_={"type": "bar", "x": "없는열", "y": ["a"]}))            # a chart that does not fit
    fenced = "```chart\n{}\n```\n"
    assert "line" not in types(make(fenced, line_result(5)))


def test_a_valid_model_fence_suppresses_the_same_category_only():
    flow = "```diagram\na: 접수\nb: 확인\na -> b\n```\n"
    plan = make(flow + steps(4) + states(3))
    assert "flow" not in types(plan) and "state" in types(plan)
    seq_fence = "```mermaid\nsequenceDiagram\n  A->>B: 요청\n```\n"
    assert "sequence" not in types(make(seq_fence + seq(4)))
    assert "tree" not in types(make(flow + tree(7)))
    assert "sequence" in types(make(flow + seq(4)))


def test_the_same_data_twice_is_one_figure():
    result = R(["월", "매출"], [[m, i + 1] for i, m in enumerate(months(4))])
    dup = "| 월 | 매출 |\n|---|---|\n| 1월 | 1 |\n| 2월 | 2 |\n| 3월 | 3 |\n| 4월 | 4 |\n"
    plan = make(dup, result)
    assert [f["source"]["from"] for f in plan["figures"]] == ["sql"]


# --- idempotence -----------------------------------------------------------------------------------------------------

def strip_ms(plan):
    return {k: v for k, v in plan.items() if k != "ms"}


def test_the_same_arguments_give_the_same_plan_and_the_ids_ignore_key_order():
    args = (steps(4) + MDTABLE, line_result(6), None, "월별 흐름도", "always")
    a, b = vp.plan(*args, SETTINGS), vp.plan(*copy.deepcopy(args), SETTINGS)
    assert strip_ms(a) == strip_ms(b) and json.dumps(strip_ms(a)) == json.dumps(strip_ms(b))
    keys = list(SETTINGS)
    random.Random(1).shuffle(keys)
    shuffled = {k: SETTINGS[k] for k in keys}
    shuffled["visual_types"] = dict(reversed(list(SETTINGS["visual_types"].items())))
    c = vp.plan(*args, shuffled)
    assert [f["id"] for f in a["figures"]] == [f["id"] for f in c["figures"]]
    cols = {"월": 0, "매출": 1}
    flipped = vp.plan(args[0], {"truncated": False, "rows": args[1]["rows"], "columns": args[1]["columns"]}, None, args[3], "always", SETTINGS)
    assert [f["id"] for f in flipped["figures"]] == [f["id"] for f in a["figures"]]


def test_a_forced_run_merges_a_target_in_front_and_replaces_for_the_whole_answer():
    entry = {"text": steps(4) + "\n" + MDTABLE, "result": line_result(5), "chart": None, "question": "q", "visuals": "auto"}
    first, added = vp.forced(entry, SETTINGS)
    assert added == len(first["figures"]) and first["forced"] is True
    entry["visual_plan"] = first
    merged, added = vp.forced(entry, SETTINGS, {"from": "md_table", "n": 0}, "chart")
    assert added == 0 and merged["figures"][0]["source"]["from"] == "md_table"       # the table's chart was there: moved to the front
    assert len(merged["decisions"]) == len({json.dumps(d, sort_keys=True) for d in merged["decisions"]})
    ids = [f["id"] for f in merged["figures"]]
    assert len(ids) == len(set(ids)) and len(ids) <= 8 and set(f["id"] for f in first["figures"]) <= set(ids)
    again, added = vp.forced({**entry, "visual_plan": merged}, SETTINGS, {"from": "md_table", "n": 0}, "chart")
    assert added == 0 and [f["id"] for f in again["figures"]] == [f["id"] for f in merged["figures"]]
    bare, added = vp.forced({**entry, "visual_plan": None}, SETTINGS, {"from": "md_table", "n": 0}, "chart")
    assert added == 1 and [f["source"]["from"] for f in bare["figures"]] == ["md_table"]
    whole, _ = vp.forced({**entry, "visual_plan": merged}, SETTINGS)
    assert [f["id"] for f in whole["figures"]] == [f["id"] for f in first["figures"]]


# --- no invented data ----------------------------------------------------------------------------------------------

def numbers_in(value):
    return str(value)


def test_every_number_of_a_figure_is_in_its_source_and_every_label_is_in_the_text():
    text = steps(5) + "\n" + chain(4) + "\n" + timeline(4) + "\n" + seq(4) + "\n" + states(3) + "\n" + tree(7) + "\n" + LIST
    result = R(["월", "지역", "매출", "비용"], [[m, r, 100 + i * 7 + j, 50 + i] for i, m in enumerate(months(5)) for j, r in enumerate(["서울", "부산"])])
    plan = make(text + "\n" + MDTABLE, result, "always")
    check_plan(plan)
    cells = {x for row in result["rows"] for x in row if isinstance(x, (int, float))}
    plain = md.plain(text + MDTABLE)
    for f in plan["figures"]:
        if f["kind"] == "chart" and f["source"]["from"] == "sql":
            for s in f["spec"]["series"]:
                assert all(v is None or v in cells for v in s["values"])
        if f["kind"] == "chart" and f["source"]["from"] in ("md_table", "list"):
            nums = {int(x) for x in re.findall(r"\d+", text + MDTABLE)}
            assert all(v is None or v in nums for s in f["spec"]["series"] for v in s["values"])
        if f["kind"] == "diagram":
            for line in f["text"].splitlines():
                m = re.match(r"\s*(?:\w+: |participant \w+ as |state \"|[\d-]+ : )(.*)", line)
                if m and f["lang"] == "diagram":
                    label = re.sub(r" [#@]\S+$", "", m[1]).replace("…", "")
                    if not label.startswith("외 "):
                        assert label in plain, (f["type"], label)


def test_a_histogram_counts_sum_to_the_rows_and_a_donut_folds_only_with_the_existing_other():
    for n in (10, 33, 97, 250):
        rows = [[((i * 37) % 101) / 4] for i in range(n)]
        h = S(make("", R(["값"], rows)))
        assert h["type"] == "histogram" and sum(h["spec"]["series"][0]["values"]) == n
    pie = S(make("", R(["구분", "비율"], [[f"c{i}", 10] for i in range(8)] + [["x", 20]]), "always"))
    assert pie["type"] in ("bar", "donut")


# --- dataviz rules -----------------------------------------------------------------------------------------------------

def test_dataviz_rules_hold_for_many_shapes():
    shapes = [
        R(["월", "매출", "원가", "비율(%)"], [[m, 1000 * (i + 1), 900 * (i + 1), 10 + i] for i, m in enumerate(months(8))]),
        R(["지역", "매출", "점유율"], [[f"r{i}", 100 - i * 3, 10 + i] for i in range(15)]),
        R(["월", "구분", "값"], [[m, f"s{k}", (k + 1) * 3 + i] for i, m in enumerate(months(6)) for k in range(12)]),
        R(["구분", "비율"], [["A", 70], ["B", 20], ["C", 10]]),
        R(["월", "a", "b"], [[m, 1, 10 ** 5 * (i + 1)] for i, m in enumerate(months(5))]),
    ]
    for result in shapes:
        for level in ("auto", "always"):
            plan = make("", result, level)
            check_plan(plan)
            for f in plan["figures"]:
                if f["kind"] != "chart":
                    continue
                s = f["spec"]
                assert len(s["series"]) <= 8
                tops = [max((abs(v) for v in x["values"] if v is not None), default=0) for x in s["series"]]
                tops = [t for t in tops if t > 0]
                if tops and f["type"] != "scatter":
                    assert max(tops) / min(tops) <= vp.SPREAD
                if f["type"] == "bar" and f["source"]["from"] == "sql" and len(s["series"]) == 1 and result["columns"][0] == "지역":
                    values = s["series"][0]["values"]
                    assert values == sorted(values, reverse=True)
                if f["type"] == "donut":
                    assert len(s["x"]) <= chart.DONUT_MAX and all(v >= 0 for v in s["series"][0]["values"])
                if f["type"] == "line" and result["columns"][0] == "월":
                    assert s["x"] == sorted(s["x"], key=lambda t: int(t[:-1]))
    # time is never sorted by value, names never go on a line
    f = S(make("", R(["월", "매출"], [["3월", 1], ["1월", 9], ["2월", 5]])))
    assert f["spec"]["x"] == ["1월", "2월", "3월"] and f["spec"]["series"][0]["values"] == [9, 5, 1]
    assert "line" not in types(make("", R(["지역", "매출"], [["서울", 1], ["부산", 9], ["대구", 5], ["광주", 2]])))


# --- diagrams: hostile labels, every text drawn --------------------------------------------------------------------

HOSTILE = ["a | b", "x -> y", "#빨강", "@판단", '"]; A-->B', "<script>alert(1)</script>", "%% x", "emoji 😀 입니다", "‏오른쪽에서 왼쪽",
           "[그룹]", "제목: 가짜", "a: b: c", "<img src=x onerror=1> 열기", "가" * 300, "x; y {z} `q`"]


@pytest.mark.parametrize("label", HOSTILE)
def test_hostile_labels_still_draw_and_never_become_syntax(label):
    flow = S(make(f"1. 시작한다\n2. {label}\n3. 끝낸다\n"))
    assert flow["type"] == "flow" and diagram_svg.scene_of("diagram", flow["text"])
    assert flow["text"].count("#강조") == 1                                  # a label never adds a second emphasis or a role
    assert flow["text"].count("@판단") <= 1 or "@판단" in label                # nor a role of its own
    pic = diagram_svg.render("diagram", flow["text"])
    assert "<script" not in pic.svg and "<img" not in pic.svg and "onerror=1 " not in pic.svg
    messages = make(f"{label[:30]} -> 서버: 요청\n서버 -> {label[:30]}: 응답\n", None, "always")
    for f in messages["figures"]:
        assert diagram_svg.scene_of(f["lang"], f["text"])
    state = make(f"{label[:20]}에서 실행으로 전이된다.\n실행에서 완료로 전이된다.\n", None, "always")
    for f in state["figures"]:
        assert diagram_svg.scene_of(f["lang"], f["text"])


def test_labels_are_clipped_and_every_diagram_text_passes_scene_of():
    long = "가" * 40
    f = S(make(f"1. {long}\n2. {long}\n3. {long}\n"))
    assert max(len(re.sub(r" #강조$", "", line.split(": ", 1)[1])) for line in f["text"].splitlines() if line.startswith("s") and ": " in line) <= 21
    assert all(x["text"] and diagram_svg.scene_of(x["lang"], x["text"]) for x in make(steps(5) + chain(4) + seq(4) + states(3) + timeline(4) + tree(7), None, "always")["figures"])
    assert vp.clip("서버를 시작하고, 그다음 로그인한다") == "서버를 시작"
    assert vp.clip("**굵게** 쓴 [1] 글") == "굵게 쓴 글"
    assert len(vp.clip("가" * 100)) <= 21 and len(vp.clip("x" * 100)) <= 41


def test_a_broken_fence_is_redrawn_from_its_lines():
    broken = "```diagram\nflowchart weird {\n접수 --> 검토\n검토 --> 승인\n```\n"
    plan = make("그림입니다.\n" + broken)
    f = S(plan)
    assert f["source"] == {"from": "fence", "n": 0, "label": "모델 그림 1"} and f["caption"] == "모델이 쓴 그림을 다시 그림"
    assert any(d["what"] == "모델 그림 1" and d["made"] for d in plan["decisions"])
    assert diagram_svg.scene_of(f["lang"], f["text"])
    seq_broken = "```mermaid\nsequenceDiagram\n  호스트->>장치: 명령\n  장치-->>호스트: 응답\n  이상한 줄 ???\n```\n"
    s = S(make(seq_broken))
    assert s["type"] == "sequence" and "명령" in s["text"]
    hopeless = make("```diagram\n???\n```\n")
    assert hopeless["figures"] == [] and any(d["what"] == "모델 그림 1" for d in hopeless["decisions"])
    mended = make("```sequence\nA->>B: 요청\n```\n")                 # visuals.repair_fences mends it: no fallback needed
    assert all(f["source"]["from"] != "fence" for f in mended["figures"])


# --- the hook -----------------------------------------------------------------------------------------------------------

class Found:
    def __init__(self, text="", result=None, chart_=None):
        self.text, self.result, self.chart = text, result, chart_


class Ask:
    def __init__(self, question="", entry=None):
        self.question, self.entry = question, entry or {}


def test_the_hook_stores_a_plan_for_each_level_except_off_and_never_writes_the_text(monkeypatch):
    from askdb import backends

    monkeypatch.setattr(backends, "load_settings", lambda: ({"visuals": "auto", **SETTINGS}, None))
    found = Found(steps(4), line_result(5))
    text_before = found.text
    got = vp.hook(None, None, Ask("q", {"visuals": "always"}), found)
    assert got["visual_plan"]["level"] == "always" and found.text == text_before
    assert vp.hook(None, None, Ask("q", {"visuals": "off"}), found) == {}
    assert vp.hook(None, None, Ask("q"), found)["visual_plan"]["level"] == "auto"
    assert vp.hook(None, None, Ask("q", {"visuals": "less"}), found)["visual_plan"]["level"] == "less"
    garbage = vp.hook(None, None, Ask("q"), Found(None, "garbage"))
    assert garbage == {} or garbage["visual_plan"]["figures"] == []              # an answer is never lost to a bad input


# --- settings ---------------------------------------------------------------------------------------------------------------

def test_check_types_and_check_max():
    assert vp.check_types(None) == vp.default_types() and vp.check_types({}) == vp.default_types()
    assert vp.check_types({"chart": False})["chart"] is False and vp.check_types({"chart": False})["flow"] is True
    for bad in ("x", [], {"chart": 1}, {"nope": True}, {"chart": None}):
        with pytest.raises(ValueError, match="시각화 종류는 켬/끔만 정할 수 있습니다."):
            vp.check_types(bad)
    assert vp.check_max(4) == 4 and vp.check_max(1) == 1 and vp.check_max(8) == 8
    for bad in (0, 9, True, "4", 4.0, None, -1):
        with pytest.raises(ValueError, match="그림 수는 1~8입니다."):
            vp.check_max(bad)


# --- exports and pins ----------------------------------------------------------------------------------------------------------

def stored_entry(**fields):
    text = fields.pop("text", steps(4) + "\n" + MDTABLE)
    result = fields.pop("result", line_result(5))
    base = {"id": "e1", "question": "월별 매출", "at": "2026-12-17T10:00:00", "text": text, "result": result, "chart": None,
            "sql": "SELECT 1", "visuals": "always", "assumptions": [], "error": None}
    base["visual_plan"] = make(text, result, "always")
    return {**base, **fields}


def test_export_markdown_round_trips_through_the_markdown_reader():
    entry = stored_entry()
    out = vp.export_markdown(entry)
    blocks = md.blocks(out)
    langs = [b["lang"] for b in blocks if b["type"] == "code"]
    assert "chart" in langs and "diagram" in langs
    assert any(b["type"] == "paragraph" and b["text"].startswith("**") for b in blocks)
    chart_block = next(b for b in blocks if b["type"] == "code" and b["lang"] == "chart")
    assert json.loads(chart_block["text"])["type"] in chart.KINDS
    assert vp.export_markdown({"visual_plan": None}) == "" and vp.export_markdown({}) == ""
    kpi = stored_entry(result=R(["a", "b"], [[1, 2]]))
    kpi["visual_plan"] = make("", kpi["result"])
    assert out and vp.export_markdown(kpi).count("```kpi") == 2
    wide = R(["이름", "a", "b", "c", "d", "e"], [[f"p{i}", i, 10 - i, i * 2, 3, i * i] for i in range(6)])
    e = stored_entry(result=wide)
    e["visual_plan"] = make("", wide, "always")
    table = vp.export_markdown(e)
    assert "| 이름 |" in table and "|---|" in table and md.blocks(table)


def test_export_masks_every_cell_and_leaves_out_sql_figures_of_a_sensitive_result():
    secret = R(["월", "매출", "비밀번호"], [[m, i, "1111-2222-3333-4444"] for i, m in enumerate(months(5))])
    e = stored_entry(result=secret)
    e["visual_plan"] = make("", {**secret, "columns": ["월", "매출"], "rows": [r[:2] for r in secret["rows"]]}, "always")
    assert vp.export_markdown(e).strip() == vp.SECRET_NOTE
    plain = stored_entry()
    out = vp.export_markdown(plain, mask=lambda s: s.replace("접수", "■■"))
    assert "접수" not in out and "■■" in out
    assert vp.SECRET_NOTE not in out


def test_the_chat_markdown_copy_carries_the_figures(tmp_path):
    from askdb import chats

    entry = stored_entry()
    text = chats.markdown_of("제목", [entry])
    assert "```chart" in text and "```diagram" in text and "**" in text
    assert "```chart" not in chats.markdown_of("제목", [{**entry, "visual_plan": None}])


def test_the_auto_deck_has_the_chart_and_diagram_slides():
    entry = stored_entry()
    deck = slides.from_entry(entry, "shop")
    kinds = [b["type"] for s in deck["slides"] for b in s["blocks"]]
    assert "chart" in kinds and "diagram" in kinds
    plain = slides.from_entry({**entry, "visual_plan": None}, "shop")
    assert [b["type"] for s in plain["slides"] for b in s["blocks"]].count("diagram") == 0
    assert vp.slide_blocks({"visual_plan": None}) == []
    secret = stored_entry(text="", result=R(["월", "매출", "비밀번호"], [[m, i, "x"] for i, m in enumerate(months(5))]))
    assert vp.slide_blocks(secret) == []


def pin_project(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    return project


def test_a_dashboard_pin_of_each_kind_of_figure_and_404_out_of_range(tmp_path):
    project = pin_project(tmp_path)
    wide = R(["이름", "a", "b", "c", "d", "e"], [[f"p{i}", i, 10 - i, i * 2, 3, i * i] for i in range(6)])
    entry = stored_entry(result=wide, text=steps(4) + "\n" + MDTABLE + "\n" + LIST)
    entry["visual_plan"] = make(entry["text"], wide, "always")
    figs = entry["visual_plan"]["figures"]
    seen = set()
    for n, f in enumerate(figs):
        keep = f["source"]["from"] == "sql"
        card = dash_objects.make(project, entry, "c1", {"kind": "figure", "n": n}, keep)
        seen.add((f["kind"], card["type"]))
        assert card["from"]["object"] == f"figure:{n}"
        if f["kind"] == "diagram":
            assert card["type"] == "diagram" and card["source"] == f["text"] and card["lang"] == f["lang"]
        elif f["kind"] == "chart":
            assert card["type"] == "snap" and card["view"] == "chart" and card["chart"]["type"] == f["spec"]["type"]
        else:
            assert card["type"] == "snap" and card["view"] == "table"
    assert {k for k, _ in seen} >= {"chart", "diagram", "table"}
    with pytest.raises(dash_fs.DashError if hasattr(dash_fs, "DashError") else Exception) as caught:
        dash_objects.make(project, entry, "c1", {"kind": "figure", "n": len(figs)}, False)
    assert getattr(caught.value, "status", 404) == 404
    with pytest.raises(Exception):
        dash_objects.make(project, entry, "c1", {"kind": "figure"}, False)


def test_a_sql_chart_pin_needs_keep_and_a_sensitive_result_refuses(tmp_path):
    project = pin_project(tmp_path)
    entry = stored_entry(text="", result=line_result(5))
    entry["visual_plan"] = make("", entry["result"], "always")
    n = next(i for i, f in enumerate(entry["visual_plan"]["figures"]) if f["kind"] == "chart")
    with pytest.raises(Exception) as caught:
        dash_objects.make(project, entry, "c1", {"kind": "figure", "n": n}, False)
    assert getattr(caught.value, "code", "") == "needs_keep" or "다시 그릴 수 없습니다" in str(caught.value)
    assert dash_objects.make(project, entry, "c1", {"kind": "figure", "n": n}, True)["type"] == "snap"


# --- the corpus of the lead (tests/autoviz_corpus.py) ------------------------------------------------------------------------------

def corpus():
    try:
        return importlib.import_module("autoviz_corpus").CASES
    except ModuleNotFoundError:
        return None


def case_args(case, form):
    text = (case.get("answers") or {}).get(form)
    return text


def test_the_corpus_expectations_and_the_owners_complaint_as_a_number():
    cases = corpus()
    if cases is None:
        pytest.skip("tests/autoviz_corpus.py is not there yet")
    made_none, total = [], 0
    for case in cases:
        result = case.get("result")
        for form in ("prose", "table", "broken"):
            text = case_args(case, form)
            if text is None:
                continue
            for level in LEVELS:
                plan = vp.plan(text, result, None, case["q"], level, SETTINGS)
                check_plan(plan)
                cats = {f["category"] for f in plan["figures"]}
                expected = set((case.get("expect") or {}).get(level, []))
                assert expected <= cats, (case["id"], form, level, expected, cats, plan["decisions"])
                assert not {f["type"] for f in plan["figures"]} & set(case.get("never") or []), (case["id"], form, level)
            expects_auto = bool((case.get("expect") or {}).get("auto"))
            if expects_auto:
                total += 1
                if not vp.plan(text, result, None, case["q"], "auto", SETTINGS)["figures"]:
                    made_none.append((case["id"], form))
    assert total == 0 or 1 - len(made_none) / total >= .9, made_none


# --- robustness: noise never raises, never draws what the reader refuses, never takes long ---------------------------------

PIECES = ["1. ", "2) ", "- ", "  - ", "① ", "첫째, ", "Step 3: ", "→ ", " -> ", "->>", "-->>", ": ", "：", "| a | b |\n|---|---|\n| 1 | 2 |\n",
          "```diagram\na -> b\n```\n", "```mermaid\nsequenceDiagram\nA->>B: x\n```\n", "```chart\n{}\n```\n", "```\n", "2024-01-05 ", "3월 ", "Q2 ",
          "서버가 클라이언트에 응답한다.", "대기에서 실행으로 전이된다.", "orders.id = items.order_id", "users 1:N orders", "원인", "때문에", "먼저 ",
          "그다음 ", "마지막으로 ", "### 옵션 A\n", "**굵게**", "[1]", "{{img:abc}}", "{{k:강조}}", "\n", "\n\n", "가나다", "abc", "1,200", "12%", "<b>",
          "#강조", "@판단", "😀", "‏", "|", "`", '"', ";", "%%"]


def test_noise_never_raises_and_every_figure_is_drawable():
    # Collect fixtures left by earlier tests before timing the planner. A full GC
    # in one of these small calls can otherwise measure the entire preceding suite.
    # Keep GC enabled, the production wall clock and the strict per-case limit.
    gc.collect()
    rng = random.Random(7)
    slow = []
    for case in range(300):
        text = "".join(rng.choice(PIECES) for _ in range(rng.randrange(0, 60)))
        result = None
        if rng.random() < .5:
            n = rng.randrange(0, 40)
            result = R(rng.sample(["월", "매출", "이름", "id", "a", "비율(%)", "날짜", "비밀번호", "구분"], rng.randrange(1, 6)),
                       [[rng.choice(["1월", "서울", 5, 2.5, None, "12%", "x", "2024-01"]) for _ in range(5)] for _ in range(n)])
            result["rows"] = [r[:len(result["columns"])] for r in result["rows"]]
        for level in ("less", "auto", "always"):
            plan = make(text, result, level, rng.choice(["", "차트로 그려 줘", "흐름도"]))
            check_plan(plan)
            if plan["ms"] > 250:
                slow.append((case, level, plan["ms"]))
    assert not slow, slow


def test_an_english_answer_gets_english_captions_and_korean_decisions():
    plan = make("Steps:\n1. Open\n2. Check\n3. Save\n", R(["month", "sales"], [["2024-01", 1], ["2024-02", 2], ["2024-03", 3]]))
    captions = [f["caption"] for f in plan["figures"]]
    assert captions == ["sales over month", "Process, 3 steps"]
    assert any(d["why"].endswith("선 그래프") for d in plan["decisions"]) and any("흐름도" in d["why"] for d in plan["decisions"])


# --- the lead's audit of the corpus ---------------------------------------------------------------------------------------

def test_before_and_after_labels_that_contain_the_word():
    plan = make("", R(["단계", "평균 처리시간(분)"], [["도입 전", 42.0], ["도입 후", 18.5]]))
    assert types(plan) == ["bar"] and S(plan)["spec"]["x"] == ["도입 전", "도입 후"]
    assert make("", R(["지역", "값"], [["서울", 1], ["대전", 2]]))["figures"] == []         # 전 inside a word is not 'before'


def test_ordinal_words_in_one_paragraph_are_a_procedure():
    f = S(make("첫째, 등록합니다. 둘째, 계정을 만듭니다. 셋째, 승인합니다. 넷째, 로그인합니다."))
    assert f["type"] == "flow" and f["text"].count("->") == 3


def test_a_sentence_before_a_nested_list_is_a_cue_and_not_a_root_box():
    text = "주문 시스템은 다음으로 구성됩니다.\n\n- 화면\n  - 고객 웹\n  - 관리자 화면\n- 서버\n  - 주문 API\n  - 결제 모듈\n- 저장소\n  - 주문 DB\n  - 로그 저장소"
    f = S(make(text, None, "auto", "주문 시스템 아키텍처를 설명해줘"))
    assert f["type"] == "tree" and "구성됩니다" not in f["text"] and f["score"] >= .5


def test_an_index_column_is_never_a_measure_and_a_step_table_is_a_flow():
    steps_table = "| 단계 | 할 일 |\n|---|---|\n| 1 | 요청서 제출 |\n| 2 | 주문 확인 |\n| 3 | 금액 환불 |\n| 4 | 문자 발송 |\n"
    plan = make(steps_table, None, "auto", "절차")
    assert types(plan) == ["flow"] and plan["figures"][0]["category"] == "flow" and "요청서 제출" in S(plan)["text"]
    assert vp.analyze(["순위", "제품", "판매량"], [[1, "a", 5], [2, "b", 4], [3, "c", 3]])[0].kind == "index"
    ranking = "| 순위 | 제품 | 판매량 |\n|---|---|---|\n| 1 | a | 50 |\n| 2 | b | 40 |\n| 3 | c | 30 |\n"
    result = R(["제품", "판매량"], [["a", 50], ["b", 40], ["c", 30]])
    assert [f["source"]["from"] for f in make(ranking, result)["figures"]] == ["sql"]          # the same data once, SQL preferred
    ordinal = "| 순서 | 내용 |\n|---|---|\n| 1단계 | 접수 |\n| 2단계 | 확인 |\n| 3단계 | 종료 |\n"
    assert types(make(ordinal)) == ["flow"]


def test_the_same_steps_drawn_twice_keep_the_fuller_figure():
    text = "```mermaid\nflowchart TD\n  A[요청서 제출] --> B[주문 확인\n  B --> C{7일 경과?}\n```\n\n1. 요청서 제출\n2. 주문 확인\n3. 7일 경과 확인\n4. 환불\n"
    plan = make(text)
    assert types(plan) == ["flow"] and plan["figures"][0]["source"]["from"] == "text" and len(vp._labels(plan["figures"][0])) == 4


def test_a_time_and_a_text_column_are_a_timeline_in_sql_and_markdown():
    result = R(["시기", "일정"], [["2027년 1월", "착수"], ["2027년 3월", "설계"], ["2027년 6월", "개발"], ["2027년 10월", "오픈"]])
    f = S(make("", result))
    assert f["type"] == "timeline" and f["category"] == "timeline" and f["text"].splitlines()[1].strip().startswith("2027년 1월")
    table = "| 날짜 | 일정 |\n|---|---|\n| 2027-03-01 | 설계 |\n| 2027-01-01 | 착수 |\n| 2027-06-01 | 개발 |\n"
    assert types(make(table)) == ["timeline"] and make(table, None, "auto", "", forced=False)["figures"][0]["source"]["from"] == "md_table"
    assert make("", R(["시기", "일정"], result["rows"][:2]))["figures"] == []


def test_a_chain_of_causes_and_a_comparison_asked_for_pass_auto():
    chain3 = "서버 과부하로 인해 응답 지연이 생겼습니다. 응답 지연 때문에 결제 시간 초과가 늘었습니다. 결제 시간 초과 때문에 결제 실패가 늘었습니다."
    assert types(make(chain3, None, "auto")) == ["flow"] and S(make(chain3))["score"] >= .55
    assert make("비로 인해 도로가 침수된다. 노래 때문에 소음이 커진다.", None, "auto")["figures"] == []        # not chained: nothing
    options = "### 온프레미스\n- 비용: 높음\n- 확장성: 낮음\n\n### 클라우드\n- 비용: 낮음\n- 확장성: 높음\n"
    assert types(make(options, None, "auto", "두 방식을 비교해줘")) == ["matrix"] and make(options, None, "auto", "")["figures"] == []


def test_a_resident_number_column_makes_no_figure_and_the_first_plan_is_warm():
    plan = make("", R(["이름", "주민번호"], [["a", "1"], ["b", "2"]]))
    assert plan["figures"] == []
    vp.warm()
    t = time.perf_counter()
    make("1. a\n2. b\n3. c", line_result(5))
    assert (time.perf_counter() - t) * 1000 < 50


# --- held-out forms (the lead's second audit) -------------------------------------------------------------------------------

@pytest.mark.parametrize("question, text, labels", [
    ("출장비 정산은 어떻게 해?", "영수증을 모아 경비 시스템에 올리고, 팀장 승인을 받은 뒤 재무팀이 지급합니다.", ["영수증을 모아", "팀장 승인을 받은", "재무팀이 지급합니다"]),
    ("배치 작업 흐름", "원천 DB에서 데이터를 추출하고, 변환 서버에서 정제한 다음, 웨어하우스에 적재합니다.", ["원천 DB에서 데이터를 추출", "변환 서버에서 정제한", "웨어하우스에 적재합니다"]),
])
def test_sequential_clauses_of_one_sentence_are_a_flow(question, text, labels):
    f = S(make(text, None, "auto", question))
    assert f["type"] == "flow" and f["text"].count("->") == 2
    for label in labels:
        assert label in f["text"] and label in text                          # substrings of the answer, nothing invented
    assert make("파일을 열고 저장하고 닫습니다.", None, "auto", "")["figures"] == []                  # no process word: left alone


def test_unnumbered_bullets_that_read_as_a_procedure_are_a_flow():
    text = "- 먼저 상황실에 알립니다\n- 원인을 찾습니다\n- 임시 조치를 합니다\n- 재발 방지 대책을 씁니다"
    f = S(make(text, None, "auto", "장애 대응 절차"))
    assert f["type"] == "flow" and f["source"]["from"] == "list" and f["text"].count("->") == 3
    assert make("- 사과\n- 배\n- 감\n", None, "auto", "과일 종류")["figures"] == []


def test_label_number_pairs_inside_one_sentence_are_a_chart_with_only_the_texts_numbers():
    f = S(make("**1월** 320명, **2월** 410명, **3월** 380명, **4월** 520명으로 늘었습니다.", None, "auto", "월별 신규 가입"))
    assert f["type"] == "line" and f["spec"]["x"] == ["1월", "2월", "3월", "4월"] and f["spec"]["series"][0]["values"] == [320, 410, 380, 520]
    bar = S(make("서울 120명, 부산 80명, 대구 60명이 왔습니다.", None, "auto"))
    assert bar["type"] == "bar" and bar["spec"]["series"][0]["values"] == [120, 80, 60]
    assert make("서울 120명, 부산 80건, 대구 60원이 왔습니다.")["figures"] == []                    # units differ
    assert make("이번 달 주문은 6,120건입니다.")["figures"] == []


def test_noun_ending_verbs_make_a_sequence_and_it_wins_over_the_numbered_flow():
    text = "1) 앱이 결제 서버로 결제 요청\n2) 결제 서버가 카드사에 승인 요청\n3) 카드사가 승인 결과 회신\n4) 결제 서버가 앱에 완료 통보"
    plan = make(text, None, "auto", "결제 API 흐름")
    assert types(plan) == ["sequence"] and S(plan)["text"].count("->>") == 4
    assert "p3-->>p2: 승인 결과 회신" in S(plan)["text"]


# --- the third held-out set ----------------------------------------------------------------------------------------------------

def test_dated_items_in_one_sentence_are_a_timeline():
    f = S(make("12월 1일 코드 동결, 12월 8일 시험 완료, 12월 15일 배포 예정입니다."))
    assert f["type"] == "timeline" and [l.split(" : ")[0].strip() for l in f["text"].splitlines()[1:]] == ["12월 1일", "12월 8일", "12월 15일"]
    assert make("12월 1일 코드 동결, 시험 완료 예정입니다.")["figures"] == []


def test_shares_with_fillers_and_parentheses_are_a_donut():
    f = S(make("인건비가 가장 크고(60%), 임차료 20%, 장비 12%, 기타 8%입니다."))
    assert f["type"] == "donut" and f["spec"]["x"] == ["인건비", "임차료", "장비", "기타"] and f["spec"]["series"][0]["values"] == [60, 20, 12, 8]
    assert make("올해 매출은 늘었고(10%), 비용은 줄었습니다.")["figures"] == []


@pytest.mark.parametrize("text, actors", [
    ("고객이 문의를 남기면 1차 상담원이 답하고, 해결이 안 되면 2차 기술팀으로 넘깁니다. 기술팀은 결과를 고객에게 회신합니다.", ["1차 상담원", "2차 기술팀", "기술팀", "고객"]),
    ("웹 서버가 WAS로 요청을 넘기고 WAS가 DB를 조회합니다.", ["웹 서버", "WAS", "DB"]),
])
def test_chained_clauses_with_actors_and_targets_are_a_sequence(text, actors):
    f = S(make(text))
    assert f["type"] == "sequence"
    for name in actors:
        assert f"as {name}" in f["text"]
    assert "결과를 고객" not in f["text"]


def test_clauses_over_up_to_three_sentences_count_when_the_question_says_process():
    text = "휴가는 그룹웨어에서 신청서를 쓰고 팀장 결재를 받으면 됩니다. 결재가 끝나면 인사팀에 자동으로 알려집니다."
    f = S(make(text, None, "auto", "휴가 신청 방법"))
    assert f["type"] == "flow" and f["text"].count("->") == 3 and "됩니다" not in f["text"].split("s1 ->")[0]
    assert "flow" not in types(make(text, None, "auto", ""))                    # no process word, no flow


def test_an_arrow_chain_in_a_sentence_about_states_is_a_state_diagram():
    f = S(make("티켓은 신규 → 할당 → 진행 중 → 해결 → 종료 순으로 상태가 바뀝니다."))
    assert f["type"] == "state" and f["text"].count("-->") == 4 and 'state "진행 중"' in f["text"]
    assert types(make("접수 → 검토 → 승인 → 지급")) == ["flow"]


def test_one_chart_per_source_under_auto_and_mixed_meanings_never_share_an_axis():
    result = R(["지점", "매출", "비용", "주문수", "고객수", "반품수", "평점"],
               [["서울", 900, 500, 1200, 1800, 40, 4.5], ["부산", 700, 400, 900, 1500, 30, 4.1], ["대구", 500, 300, 700, 1100, 25, 3.9],
                ["광주", 400, 250, 500, 800, 20, 4.0]])
    auto = [f for f in make("", result, "auto")["figures"] if f["kind"] == "chart"]
    assert len(auto) == 1
    for level in ("auto", "always"):
        for f in make("", result, level)["figures"]:
            if f["kind"] == "chart":
                names = {s["name"] for s in f["spec"]["series"]}
                assert not (names & {"매출", "비용"} and names & {"주문수", "고객수", "반품수"}), names
                assert not {"고객수", "반품수"} <= names                                    # 45x apart, units unknown: 10x limit
                assert "평점" not in names or len(names) == 1


def test_the_same_data_as_a_donut_and_a_bar_is_one_figure():
    result = R(["채널", "비중(%)"], [["온라인몰", 42.5], ["오프라인", 27.3], ["홈쇼핑", 15.2], ["제휴몰", 10.0], ["기타", 5.0]])
    plan = make("", result, "always")
    assert len([f for f in plan["figures"] if f["kind"] == "chart"]) == 1


def test_text_charts_at_the_forced_level_are_the_texts_own_words_and_numbers():
    text = "2026년 매출은 1월 1,210만 원에서 12월 2,150만 원으로 꾸준히 늘었습니다."
    assert make(text, None, "auto", forced=True)["figures"] == []
    assert make("서울 120명, 부산 80명이 왔습니다.", None, "auto", forced=True)["figures"] == []     # two inline pairs: below 3 even forced
    assert make("매출은 5, 비용은 3, 이익은 2입니다.", None, "always")["figures"] == []             # labels ending in a particle
    cases = corpus()
    if cases is None:
        pytest.skip("tests/autoviz_corpus.py is not there yet")
    ends = re.compile(r"(?:에서|으로|은|는|이|가|을|를|로|와|과|의|에)$")
    for case in cases:
        for form, body in (case.get("answers") or {}).items():
            if body is None:
                continue
            plan = vp.plan(body, case.get("result"), None, case["q"], "auto", SETTINGS, forced=True)
            plain = md.plain(body).replace("**", "")
            for f in plan["figures"]:
                if f["kind"] != "chart" or f["source"]["from"] not in ("list", "text"):
                    continue
                for label in f["spec"]["x"]:
                    assert label in plain and not (ends.search(label) and not vp.is_time_value(label)), (case["id"], form, label)
                for series in f["spec"]["series"]:
                    for value in series["values"]:
                        assert value is None or f"{value:,}" in plain or str(value) in plain, (case["id"], form, value)


def test_a_topic_phrase_is_not_a_state_and_the_changes_forms_count():
    text = "주문 상태는 접수에서 결제완료로 바뀝니다. 결제완료에서 배송중으로 바뀝니다. 배송중에서 배송완료로 바뀝니다. 결제완료에서 취소로 바뀔 수도 있습니다."
    f = S(make(text))
    assert f["type"] == "state" and f["text"].count("-->") == 4 and f["text"].count("state \"") == 5
    assert 'state "접수"' in f["text"] and "주문 상태는" not in f["text"] and 'state "취소"' in f["text"] and "수도" not in f["text"]
