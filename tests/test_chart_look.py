"""Charts in the one look (look.json): the spec layer's kinds, the pages that inline chart.js, chart.js and
chart.css themselves, the chart rule for the model, and the native kinds of the .pptx."""
import io
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE

from askdb import agent, boardfiles, chart, look, slides, web
from askdb.chart import chart_spec

STATIC = Path(chart.__file__).parent / "static"
RESULT = {"columns": ["지역", "매출", "비용", "이익", "월"],
          "rows": [["서울", 120, 80, 40, 1], ["부산", 90, 70, 20, 2], ["대구", 60, 50, 10, 3],
                   ["인천", 30, 20, 10, 4], ["광주", 20, 15, 5, 5], ["대전", 10, 8, 2, 6],
                   ["울산", 5, 4, 1, 7], ["세종", 2, 1, 1, 8]],
          "truncated": False}


def spec(kind, y=("매출",), x="지역", result=RESULT, **more):
    return chart_spec(result, {"type": kind, "title": "제목", "x": x, "y": list(y), **more})


# --- the spec layer -----------------------------------------------------------------------------------

def test_old_specs_are_unchanged():
    for kind in ("bar", "line"):
        got = spec(kind)
        assert got == {"type": kind, "title": "제목", "x": [r[0] for r in RESULT["rows"]],
                       "series": [{"name": "매출", "values": [r[1] for r in RESULT["rows"]]}]}
    assert spec("radar")["type"] == "bar" and spec(None)["type"] == "bar"  # an unknown kind draws bars
    assert spec("pie")["type"] == "donut"  # a near one draws its closest kind (visuals.closest_kind)
    assert chart_spec(RESULT, None) is None
    assert chart_spec({**RESULT, "rows": []}, {"type": "bar", "x": "지역", "y": ["매출"]}) is None


def test_every_kind_of_the_look_is_accepted():
    assert chart.KINDS == ("bar", "line", "area", "stacked", "scatter", "donut") == tuple(look.get("chart", "kinds"))
    area = spec("area", ("매출", "비용"))
    assert area["type"] == "area" and area["xname"] == "지역" and len(area["series"]) == 2
    stacked = spec("stacked", ("매출", "비용", "이익"))
    assert stacked["type"] == "stacked" and [s["name"] for s in stacked["series"]] == ["매출", "비용", "이익"]
    assert spec("stacked")["type"] == "bar"  # one series is not a stack


def test_scatter_needs_a_numeric_x():
    got = spec("scatter", ("이익",), x="매출")
    assert got["type"] == "scatter" and got["xv"] == [r[1] for r in RESULT["rows"]] and got["xname"] == "매출"
    assert got["x"] == [str(r[1]) for r in RESULT["rows"]]
    with pytest.raises(ValueError, match="산점도의 x 컬럼은 숫자"):
        spec("scatter", ("이익",), x="지역")


def test_donut_has_one_series_no_negative_and_folds_the_tail():
    got = spec("donut")
    assert got["folded"] == 3 and len(got["x"]) == look.get("chart", "donutMax") == 6
    assert got["x"] == ["서울", "부산", "대구", "인천", "광주", "기타"]
    assert got["series"][0]["values"] == [120, 90, 60, 30, 20, 10 + 5 + 2]
    few = chart_spec({**RESULT, "rows": RESULT["rows"][:3]}, {"type": "donut", "title": "", "x": "지역", "y": ["매출"]})
    assert few["x"] == ["서울", "부산", "대구"] and "folded" not in few
    with pytest.raises(ValueError, match="도넛 차트는 계열이 하나"):
        spec("donut", ("매출", "비용"))
    negative = {**RESULT, "rows": [["a", -1, 0, 0, 0], ["b", 2, 0, 0, 0]]}
    with pytest.raises(ValueError, match="0 이상"):
        spec("donut", result=negative)
    # the largest stay, in their order; equal values keep the earlier one (as drawChart.fold)
    assert chart.fold(list("abcdefgh"), [1, 9, 1, 9, 1, 1, 1, 1], 3) == (["b", "d", "기타"], [9, 9, 6], 6)


def test_errors_stay_in_korean():
    with pytest.raises(ValueError, match="차트 계열은 1~8개"):
        chart_spec({"columns": ["k", *map(str, range(9))], "rows": [["a", *range(9)]], "truncated": False},
                   {"type": "line", "title": "", "x": "k", "y": [str(i) for i in range(9)]})
    with pytest.raises(ValueError, match="차트 y 컬럼은 숫자"):
        spec("bar", ("지역",), x="매출")
    with pytest.raises(ValueError, match="차트 컬럼이 결과에 없습니다"):
        spec("bar", ("없음",))


def test_the_model_may_ask_for_every_kind():
    kinds = agent.REPORT_TOOL["input_schema"]["properties"]["chart"]["properties"]["type"]["enum"]
    assert kinds == list(chart.KINDS)


# --- the chart rule ------------------------------------------------------------------------------------

@pytest.mark.parametrize("question", ["월별 매출 추이를 그래프로", "지역별 비교 차트", "구성비를 도넛으로", "plot sales by month",
                                      "매출과 이익의 산점도", "비용 분포"])
def test_the_rule_goes_with_a_chart_question(question):
    assert chart.chart_hook(None, None, {}, {"question": question}) == ([chart.CHART_RULE], None, {})


@pytest.mark.parametrize("question", ["지난달 매출 합계는?", "고객 목록을 보여줘", "", None])
def test_the_rule_stays_away_otherwise(question):
    assert chart.chart_hook(None, None, {}, {"question": question}) == ([], None, {})


def test_the_rule_is_short_plain_and_registered():
    lines = chart.CHART_RULE.splitlines()
    assert len(lines) <= 6 and "회사" not in chart.CHART_RULE
    for word in ("막대", "선", "영역", "누적 막대", "산점도", "도넛", "8개", "축은 하나"):
        assert word in chart.CHART_RULE, word
    source = Path(web.__file__).read_text(encoding="utf-8")
    assert "diagram.extra_hook, chart.chart_hook" in source


# --- pages of their own ---------------------------------------------------------------------------------

def series_hex():
    return {c.lower() for mode in look.MODES for c in look.series(mode)}


def test_the_report_page_takes_the_look(tmp_path):
    from askdb.agent import Answer

    project = SimpleNamespace(artifacts=tmp_path / "artifacts")  # all write_report needs of a project
    answer = Answer(text="답", sql="SELECT 1", result=RESULT, chart=spec("donut"))
    page = chart.write_report(project, "질문", answer).read_text(encoding="utf-8")
    assert look.page_css("auto") in page and (STATIC / "chart.css").read_text(encoding="utf-8") in page
    assert "root.askdbLook" in page and "function drawChart" in page and "{table: false}" in page
    # no colour of a series outside the look's own block, and none of the old private names
    rest = page.replace(look.page_css("auto"), "").replace((STATIC / "look.js").read_text(encoding="utf-8"), "").lower()
    assert not [c for c in series_hex() if c in rest]
    assert not re.search(r"--(s[1-8]|grid|axis|bg|ink2?)\s*:", page)
    assert page.count("</script>") == 1
    assert "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'" in page


def test_the_dashboard_page_takes_the_look():
    cards = [{"title": "카드", "state": "ok", "view": "chart", "synced_at": "2026-12-01T10:00", "ran_at": "2026-12-01T10:00",
              "chart": spec("stacked", ("매출", "비용")), "result": RESULT}]
    page = boardfiles.to_html(cards, "대시보드")  # the chart is drawn here as SVG in the one look (faithful)
    assert look.page_css() in page and ".fc-s1{--fc:var(--lk-s1)}" in page and 'class="fx-chart-svg"' in page
    assert "__LOOKCSS__" not in page and "__CHARTCSS__" not in page and "__CODECSS__" not in page
    rest = page.replace(look.page_css(), "").lower()
    assert not [c for c in series_hex() if c in rest]
    assert "<script" not in page and "drawChart" not in page


# --- chart.js and chart.css ------------------------------------------------------------------------------

def test_chart_js_reads_only_the_look():
    js = (STATIC / "chart.js").read_text(encoding="utf-8")
    assert not re.search(r"var\(--(?!lk-)", js) and "--s1" not in js and "--grid" not in js
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", 'setAttribute("style"', "cssText", "eval(", "#"):
        if banned == "#":
            assert not re.search(r"#[0-9a-fA-F]{6}\b", js)  # no colour of its own
        else:
            assert banned not in js, banned
    assert not re.search(r"\.style\.(?!setProperty)", js) and not re.search(r"\bstyle\s*[:=]", js)
    assert "globalThis.askdbLook" in js and "function drawChart(root, tip, spec, opts)" in js
    for part in ('role: "img"', "tabindex: 0", '"aria-label"', 'make("title"', 'make("desc"', '"aria-live", "polite"',
                 '"Escape"', "ArrowRight: 1", "표로 보기", "aria-expanded", "patternTransform", '"ko"'):
        assert part in js, part


def test_chart_css_takes_every_colour_from_the_look():
    css = (STATIC / "chart.css").read_text(encoding="utf-8")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b(?![-\w])", css.replace("#tip", ""))
    assert all(f".ch-k{i}{{--ch-c:var(--lk-s{i})}}" in css for i in range(1, 9))
    assert "@media print" in css and "@media (forced-colors:active)" in css and "var(--lk-motion)" in css
    names = set(re.findall(r"var\((--[\w-]+)", css)) - {"--ch-c", "--ch-surface", "--ch-x", "--ch-y"}
    assert names and all(n.startswith("--lk-") for n in names), names
    known = set(look.variables("light")) | set(look.constants())
    assert names <= known, names - known


def test_hosts_read_the_look():
    app = (STATIC / "app.css").read_text(encoding="utf-8")
    chat = (STATIC / "chat.css").read_text(encoding="utf-8")
    assert not re.search(r"--s[1-8]\s*:|--(grid|axis)\s*:", app + chat)
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert index.index("/static/look.css") < index.index("/static/chart.css") < index.index("/static/app.css")
    assert index.index("/static/look.js") < index.index("/static/chart.js")
    assert '"deck-stage paper lk-light"' in (STATIC / "slides.js").read_text(encoding="utf-8")


JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = JSC if Path(JSC).is_file() else None


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_chart_js_helpers_agree_with_python(tmp_path):
    probe = tmp_path / "probe.js"
    probe.write_text(
        f"load({json.dumps(str(STATIC / 'look.js'))}); load({json.dumps(str(STATIC / 'chart.js'))});\n"
        "print(JSON.stringify([drawChart.tokens(), drawChart.ticks([3, -120, 77], true), drawChart.ticks([5, 5], false),"
        " drawChart.fold(['a','b','c','d','e','f','g','h'], [1, 9, 1, 9, 1, 1, 1, 1], 3),"
        " drawChart.stacks([[1, -2, null], [3, -1, 4]], 3), drawChart.wide('가나ab', 10)]));\n",
        encoding="utf-8")
    done = subprocess.run([ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    tokens, ticks, flat, folded, stacks, width = json.loads(done.stdout)
    assert tokens["barMax"] == look.get("chart", "barMax") and tokens["donutMax"] == look.get("chart", "donutMax")
    assert ticks == {"lo": -150, "hi": 100, "step": 50}
    assert flat["lo"] < 5 < flat["hi"]
    assert (folded["labels"], folded["values"]) == (["b", "d", "기타"], [9, 9, 6])
    assert chart.fold(list("abcdefgh"), [1, 9, 1, 9, 1, 1, 1, 1], 3)[:2] == (folded["labels"], folded["values"])
    assert stacks == {"cum": [[1, -2, 0], [4, -3, 4]], "top": [4, 0, 4], "bottom": [0, -3, 0]}
    assert abs(width - look.width("가나ab", 10)) < 1e-6


# --- the .pptx ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind,y,x,native,legend", [
    ("bar", ("매출",), "지역", XL_CHART_TYPE.COLUMN_CLUSTERED, False),
    ("bar", ("매출", "비용"), "지역", XL_CHART_TYPE.COLUMN_CLUSTERED, True),
    ("line", ("매출",), "지역", XL_CHART_TYPE.LINE_MARKERS, False),
    ("area", ("매출", "비용"), "지역", XL_CHART_TYPE.AREA_STACKED, True),
    ("area", ("매출",), "지역", XL_CHART_TYPE.AREA, False),
    ("stacked", ("매출", "비용", "이익"), "지역", XL_CHART_TYPE.COLUMN_STACKED, True),
    ("scatter", ("이익",), "매출", XL_CHART_TYPE.XY_SCATTER, False),
    ("donut", ("매출",), "지역", XL_CHART_TYPE.DOUGHNUT, True),
])
def test_pptx_native_kind(kind, y, x, native, legend):
    got = spec(kind, y, x)
    block = {"id": "e1", "question": "q", "text": "", "assumptions": [], "sql": "", "result": RESULT, "chart": got}
    data = slides.to_pptx(slides.from_block("## 차트\n{{chart}}", block), "p")
    [made] = [s.chart for slide in Presentation(io.BytesIO(data)).slides for s in slide.shapes if s.has_chart]
    # a donut names its slices on the ring (category and %), so it needs no legend: a legend from two series on
    assert made.chart_type == native and made.has_legend == (legend and kind != "donut")
    if kind == "donut":
        assert made.plots[0].data_labels.show_category_name
    first = made.plots[0].series[0]
    if kind == "donut":
        assert list(made.plots[0].categories) == got["x"] and len(got["x"]) == 6
        assert first.points[0].format.fill.fore_color.rgb == (0x25, 0x7D, 0xE0)
        assert first.points[5].format.fill.fore_color.rgb == tuple(bytes.fromhex(slides.CHART_OTHER))
    elif kind in ("line",):
        assert first.format.line.width.pt == look.get("chart", "line")
    elif kind == "scatter":
        assert list(first.values) == [r[3] for r in RESULT["rows"]]
    else:
        assert first.format.fill.fore_color.rgb == (0x25, 0x7D, 0xE0)


def test_pptx_takes_the_light_look():
    assert slides.SERIES == tuple(c.lstrip("#").upper() for c in look.series("light"))
    assert slides.CHART_GRID == look.colours("light")["grid"].lstrip("#").upper()
    assert slides.CHART_MUTED == look.colours("light")["muted"].lstrip("#").upper()


def test_a_folded_donut_can_be_pinned():
    from askdb import dashboard

    entry = {"sql": "SELECT 1", "result": RESULT, "chart": spec("donut")}
    got = dashboard.definition(entry, "chart")
    assert got["chart"] == {"type": "donut", "x": "지역", "y": ["매출"], "title": "제목"}
