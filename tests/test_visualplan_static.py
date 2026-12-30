"""The browser's side of the automatic visual planner (static/visualplan.js, design-auto-visuals §G): the files parse,
the pure helpers (cleaning an untrusted plan, bar lengths, sparklines, the words) run in a bare JavaScript engine,
nothing is written as markup, and the edits of ask.js, basis.js, settings.js, visuals.js and index.html are in place."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
read = lambda name: (STATIC / name).read_text(encoding="utf-8")  # noqa: E731
ID = "vp-0a1b2c3d"
HOSTILE = ["<img src=x onerror=alert(1)>", '"]; A-->B', "<script>alert(1)</script>"]


def run(tmp_path, body: str, module: str = "visualplan.js", **given):
    path = STATIC / module
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as P from {json.dumps(path.as_uri() if ENGINE[0] != JSC else str(path))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


# --- every edited or new script parses (a SyntaxError is raised while the module graph is linked) -----------------------

@needs_js
@pytest.mark.parametrize("name", ["visualplan.js", "ask.js", "basis.js", "settings.js", "visuals.js", "dashobj.js"])
def test_the_scripts_parse(tmp_path, name):
    path = STATIC / name
    probe = tmp_path / "parse.mjs"
    target = path.as_uri() if ENGINE[0] != JSC else str(path)
    probe.write_text(
        f"try {{ await import({json.dumps(target)}); }} catch (e) {{ (globalThis.print || console.log)(e.name + ': ' + e.message); }}\n",
        encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    # a missing `document` (no page here) is fine: it is thrown by running the code, after every file parsed
    assert "SyntaxError" not in done.stdout, done.stdout


@needs_js
def test_the_parse_check_sees_a_broken_script(tmp_path):
    bad = tmp_path / "bad.mjs"
    bad.write_text("export const x = ;\n", encoding="utf-8")
    probe = tmp_path / "parse.mjs"
    probe.write_text(f"try {{ await import({json.dumps(bad.as_uri() if ENGINE[0] != JSC else str(bad))}); }} catch (e) {{ (globalThis.print || console.log)(e.name); }}\n",
                     encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert "SyntaxError" in done.stdout


# --- no markup, no inline style -------------------------------------------------------------------------------------

def test_visualplan_writes_no_markup_and_no_style():
    text, css = read("visualplan.js"), read("visualplan.css")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", ".style.", 'setAttribute("style"', "cssText", "document.write",
                   "eval(", "new Function", "srcdoc", "localStorage", "window.open"):
        assert banned not in text, banned
    assert not re.search(r"\.style\b|\bstyle:", text)
    assert not re.search(r"\bon[a-z]+\s*=\s*[\"']", text)  # no inline handler attribute
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)
    assert "회사" not in text and "회사" not in css
    assert 'href="/static/visualplan.css"' in read("index.html")
    assert "style=" not in read("index.html")


def test_the_figures_are_built_from_text_nodes_and_checked_numbers():
    text = read("visualplan.js")
    assert "createElementNS" in text and "Number.isFinite" in text
    assert "textContent" in text  # the status line is text
    assert ".vp-bar-fill{fill:var(--lk-s1)}" in read("visualplan.css")  # colour by class, one chart slot


# --- the plan is untrusted ------------------------------------------------------------------------------------------

def chart(id=ID, **spec):
    base = {"type": "line", "title": "T", "x": ["1월", "2월"], "series": [{"name": "매출", "values": [1, 2]}], "xname": "월"}
    return {"id": id, "kind": "chart", "type": "line", "category": "chart", "caption": "월별 매출 추이",
            "source": {"from": "sql", "n": 0, "label": "SQL 결과"}, "score": 0.85, "spec": {**base, **spec}}


def plan(*figures, **more):
    return {"v": 1, "level": "auto", "figures": list(figures), "decisions": [], "ms": 4.2, "forced": False, **more}


@needs_js
def test_an_untrusted_plan_is_cleaned(tmp_path):
    figures = [
        chart(),
        chart("vp-ZZZZZZZZ"),                                  # id not hex
        chart("vp-0a1b2c3"),                                   # 7 digits
        {**chart("vp-1a1a1a1a"), "kind": "script"},            # unknown kind
        {**chart("vp-2b2b2b2b"), "type": "pie"},               # unknown type for the kind
        chart("vp-3c3c3c3c", type="radar"),                    # unknown chart type
        chart("vp-4d4d4d4d", x=[f"x{i}" for i in range(900)], series=[{"name": f"s{i}", "values": list(range(900))} for i in range(20)]),
        chart("vp-5e5e5e5e", series=[{"name": "a", "values": [1, "2", None, 3]}]),
        {"id": "vp-6f6f6f6f", "kind": "kpi", "type": "kpi", "caption": "핵심 수치", "tiles": [{"label": "a", "value": "1"}]},   # 1 tile
        {"id": "vp-7a7a7a7a", "kind": "kpi", "type": "kpi", "caption": "핵심 수치",
         "tiles": [{"label": HOSTILE[0], "value": f"{i}"} for i in range(20)]},
        {"id": "vp-8b8b8b8b", "kind": "table", "type": "table", "caption": "표", "table": {
            "columns": [f"c{i}" for i in range(60)], "rows": [[i] * 60 for i in range(80)], "bars": [0, 1, 99, -1, "x", 1], "spark": [1, 2, 3, 4, 5]}},
        {"id": "vp-9c9c9c9c", "kind": "diagram", "type": "flow", "caption": "절차", "lang": "html", "text": "a -> b"},
        {"id": "vp-aaaaaaaa", "kind": "diagram", "type": "flow", "caption": "절차", "lang": "diagram", "text": "a -> b"},
        "not an object", None, 7,
    ]
    first = js_out(tmp_path, figures[:8])   # only the first 8 stored figures are read
    [rest, nonplan, v2] = js_out(tmp_path, [None] * 8 + figures[8:])
    assert [f["id"] for f in rest["figures"]] == []                       # past the eighth: not read at all
    [late, _, _] = js_out(tmp_path, figures[8:])
    clean, nonplan, v2 = {"figures": first[0]["figures"] + late["figures"]}, first[1], first[2]
    ids = [f["id"] for f in clean["figures"]]
    assert ids == [ID, "vp-4d4d4d4d", "vp-5e5e5e5e", "vp-7a7a7a7a", "vp-8b8b8b8b", "vp-aaaaaaaa"]
    by = {f["id"]: f for f in clean["figures"]}
    assert [f["n"] for f in first[0]["figures"]] == [0, 6, 7]            # the stored place, for the pin and the server
    assert [f["n"] for f in late["figures"]] == [1, 2, 4]               # (here counted in the shorter list)
    big = by["vp-4d4d4d4d"]["spec"]
    assert len(big["x"]) == 500 and len(big["series"]) == 8 and all(len(s["values"]) == 500 for s in big["series"])
    assert by["vp-5e5e5e5e"]["spec"]["series"][0]["values"] == [1, None, None, 3]   # a string is not a number here
    tiles = by["vp-7a7a7a7a"]["tiles"]
    assert len(tiles) == 6 and tiles[0]["label"] == HOSTILE[0]                       # text, as it came
    table = by["vp-8b8b8b8b"]["table"]
    assert len(table["columns"]) == 40 and len(table["rows"]) == 30 and all(len(r) == 40 for r in table["rows"])
    assert table["bars"] == [0, 1] and table["spark"] == [2, 3, 4, 5]                   # unique, in range, never both
    assert nonplan is None and v2 is None
    assert all(f["spec"]["title"] == "" for f in clean["figures"] if f["kind"] == "chart")  # the caption is the figure's own


def js_out(tmp_path, figures):
    clean = lambda value: run(tmp_path, "out(P.cleanPlan(plan));", plan=value)[0]  # noqa: E731
    return [clean(plan(*figures)), clean("nope"), clean({"v": 2, "figures": []})]


@needs_js
def test_figures_past_the_eighth_are_not_read(tmp_path):
    figs = [chart(f"vp-{i:08x}") for i in range(12)]
    [clean] = run(tmp_path, "out(P.cleanPlan(plan));", plan=plan(*figs))
    assert len(clean["figures"]) == 8


@needs_js
def test_hostile_labels_stay_text(tmp_path):
    figs = [chart(f"vp-{i:08x}", x=[label, "b"], xname=label, series=[{"name": label, "values": [1, 2]}]) for i, label in enumerate(HOSTILE)]
    figs.append({"id": "vp-0000000f", "kind": "diagram", "type": "flow", "caption": HOSTILE[1], "lang": "diagram",
                 "text": f"a[{HOSTILE[0]}] -> b", "source": {"from": "text", "n": 0, "label": HOSTILE[0]}})
    [clean] = run(tmp_path, "out(P.cleanPlan(plan)); ", plan=plan(*figs, decisions=[{"what": HOSTILE[0], "made": None, "why": HOSTILE[1]}]))
    assert [f["spec"]["x"][0] for f in clean["figures"][:3]] == HOSTILE
    assert clean["figures"][3]["caption"] == HOSTILE[1] and HOSTILE[0] in clean["figures"][3]["text"]
    [line] = run(tmp_path, "out(P.decisionLine(d));", d=clean["decisions"][0])
    assert line == f"{HOSTILE[0]} → 만들지 않음 · {HOSTILE[1]}"      # plain string: the page puts it in a text node


@needs_js
def test_the_footer_says_where_a_figure_came_from(tmp_path):
    fig = {"source": {"from": "sql", "n": 0, "label": "SQL 결과"}}
    fence = {"source": {"from": "fence", "n": 0, "label": "모델 그림 1"}}
    got = run(tmp_path, "out([P.footText(a, {forced: false}), P.footText(a, {forced: true}), P.footText(b, {forced: false}), "
                        "P.footText({source: {from: 'md_table', n: 1, label: ''}}, null)]);", a=fig, b=fence)[0]
    assert got == ["출처: SQL 결과 · 자동", "출처: SQL 결과 · 직접 만듦", "출처: 모델 그림 1 · 다시 그림", "출처: 답 · 자동"]


@needs_js
def test_the_basis_lines(tmp_path):
    decisions = [{"what": "SQL 결과", "made": "선 그래프", "why": "12행, 시간+값 → 선 그래프"},
                 {"what": "답의 글", "made": None, "why": "건너뜀: 순서 2단계뿐"}]
    p = plan(chart(), decisions=decisions)
    got = run(tmp_path, "const c = P.cleanPlan(p); out(c.decisions.map(P.decisionLine)); out(P.summaryLine(c)); "
                        "out(P.summaryLine({...c, forced: true, level: 'less', ms: 12}));", p=p)
    assert got[0] == ["SQL 결과 → 선 그래프 · 12행, 시간+값 → 선 그래프", "답의 글 → 만들지 않음 · 건너뜀: 순서 2단계뿐"]
    assert got[1] == "시각화 모드: 자동 · 그림 1개 · 4.2ms"
    assert got[2] == "시각화 모드: 적게 · 그림 1개 · 12ms · 직접 만듦"
    assert "왜 이 그림이 만들어졌나" in read("visualplan.js")


@needs_js
def test_the_words_after_a_request(tmp_path):
    made = {"visual_plan": plan(chart(), chart("vp-1a1a1a1a")), "added": 2}
    none = {"visual_plan": plan(decisions=[{"what": "답의 표 1", "made": None, "why": "건너뜀: 숫자 열이 없음"}]), "added": 0}
    got = run(tmp_path, "out([P.resultText(a, null), P.resultText(b, null), P.resultText(b, 'chart'), P.resultText(b, 'diagram'), "
                        "P.resultText({visual_plan: {added: 1}}, null), P.resultText(a, 'flow'), P.resultText(null, 'chart')]);", a=made, b=none)[0]
    assert got == ["그림 2개를 만들었습니다.",
                   "그릴 만한 내용을 찾지 못했습니다. 근거에서 이유를 볼 수 있습니다.",
                   "이 표로는 그래프를 만들 수 없습니다: 숫자 열이 없음",
                   "이 표로는 다이어그램을 만들 수 없습니다: 숫자 열이 없음",
                   "그림을 만들지 못했습니다. 다시 시도해 주세요.",
                   "그림 1개를 추가했습니다.",
                   "그림을 만들지 못했습니다. 다시 시도해 주세요."]


# --- data bars and sparklines ---------------------------------------------------------------------------------------

@needs_js
def test_bar_lengths_are_shares_of_the_largest_value(tmp_path):
    got = run(tmp_path, "out([P.barPercents(a), P.barPercents(b), P.barPercents(c), P.barPercents(d), P.barPercents(e)]);",
              a=[10, 5, 0, None], b=["1,200", "600", "12%", "-"], c=[5, -1, 3], d=[0, 0], e=["a", "b"])[0]
    assert got[0] == [100, 50, 0, None]
    assert got[1] == [100, 50, 1, None]           # "12%" is 12 of 1,200: 1 percent of the bar
    assert got[2] is None                         # a negative: no bars in this column
    assert got[3] == [0, 0]
    assert got[4] is None                         # no number at all


@needs_js
def test_a_sparkline_is_scaled_per_row_and_named_for_a_reader(tmp_path):
    [a, flat, short, many, hostile] = run(tmp_path, "out(cases.map((c) => P.sparkGeometry(c)));", cases=[
        [10, 20, 30, 40], [5, 5, 5, 5], [1, 2, 3], list(range(30)), ["1", "x", "3", "4", "5"]])[0]
    assert a["points"] == "2,16 24.7,11.3 47.3,6.7 70,2" and a["last"] == [70, 2]
    assert a["label"] == "추이: 10 → 20 → 30 → 40"
    assert all(p.endswith(",9") for p in flat["points"].split())   # no range: the middle
    assert short is None                                          # under 4 points: none
    assert many["label"].count("→") == 11                         # at most 12 values in the label
    assert hostile["points"].count(" ") == 3 and hostile["label"] == "추이: 1 → 3 → 4 → 5"  # "x" is skipped, not drawn
    for geo in (a, flat, many, hostile):
        assert all(re.fullmatch(r"-?\d+(\.\d+)?,-?\d+(\.\d+)?", p) for p in geo["points"].split())   # numbers only


# --- settings -------------------------------------------------------------------------------------------------------

@needs_js
def test_the_saved_switches_and_count(tmp_path):
    got = run(tmp_path, "out([P.typesOr(undefined), P.typesOr({chart: false, wave: 'x', bogus: false}), P.maxOr(undefined), P.maxOr(8), "
                        "P.maxOr(9), P.maxOr(0), P.maxOr(2.5), P.maxOr('3'), P.TYPE_KEYS, P.TYPE_ROWS.map((r) => r[1])]);")[0]
    keys = ["chart", "table", "flow", "diagram", "mindmap", "timeline", "wave"]
    assert got[0] == dict.fromkeys(keys, True)
    assert got[1] == {**dict.fromkeys(keys, True), "chart": False}
    assert got[2:8] == [4, 8, 4, 4, 4, 4]
    assert got[8] == keys
    assert got[9] == ["그래프", "표(데이터 막대)", "흐름도", "다이어그램", "마인드맵", "타임라인", "파형"]
    [help] = run(tmp_path, "out(P.TYPE_ROWS.filter((r) => r[2]));")
    assert help == [["mindmap", "마인드맵", "마인드맵 그림으로 그립니다"], ["wave", "파형", "0과 1의 신호 표를 파형으로 그립니다"]]


@needs_js
def test_the_levels_and_their_words(tmp_path):
    module = STATIC / "visuals.js"
    path = json.dumps(module.as_uri() if ENGINE[0] != JSC else str(module))
    [got] = run(tmp_path, f"const V = await import({path});\nout([V.LEVELS, V.WORDS, P.LEVEL_HELP]);")
    levels, words, helps = got
    assert levels == ["off", "less", "auto", "always"]
    assert words == {"off": "끄기", "less": "적게", "auto": "자동", "always": "많이"}
    assert helps["auto"].startswith("답의 수치·절차·일정") and helps["off"].endswith("직접 만들 수 있습니다.")
    assert set(helps) == set(levels)


# --- the edits in the other files -----------------------------------------------------------------------------------

def test_ask_js_has_the_call_sites():
    ask = read("ask.js")
    assert 'import * as vplan from "./visualplan.js";' in ask
    assert "vplan.figuresNode(entry, vctx)" in ask                       # figures where autoChartNode was; the old one is its `legacy`
    assert "() => (result && !single ? autoChartNode(entry, result) : null)" in ask
    assert "vplan.footButton(entry, vctx)" in ask
    assert 'vplan.quickActions(entry, { from: "sql", n: 0 }, vctx)' in ask
    assert 'vplan.quickActions(entry, { from: "md_table", n }, visualCtx(cid, entry, pins))' in ask
    assert '{ kind: "figure", n }' in ask and "`${entryUrl}/visuals`" in ask
    assert '["auto", "always", "less", "off"].map((value)' in ask
    for sub in ("내용에 맞는 그림을 앱이 고릅니다", "가능한 그림을 넉넉히", "가장 중요한 그림 하나", "그림을 만들지 않습니다"):
        assert sub in ask, sub
    assert "표·차트·다이어그램을 늘 함께" not in ask


def test_basis_settings_and_pins_know_the_plan():
    basis, settings, objects = read("basis.js"), read("settings.js"), read("dashobj.js")
    assert "visualPlanLines(entry)" in basis and "hasPlan(entry)" in basis
    assert 'WORDS as VISUAL_WORDS } from "./visuals.js"' in basis
    for text in ('"시각화 모드"', '["auto", WORDS.auto], ["always", WORDS.always], ["less", WORDS.less], ["off", WORDS.off]',
                 "visual_types: draft.visual_types, visual_max: draft.visual_max", "visual_types: savedTypes(), visual_max: savedMax()",
                 "settingsRows(draft"):
        assert text in settings, text
    assert "draft.visual_max !== savedMax()" in settings and "JSON.stringify(draft.visual_types)" in settings
    assert 'case "figure"' in objects or '"figure"' in objects and "figure: " in objects
    assert re.search(r'case "image": case "figure": return `\$\{obj\.kind\}:\$\{obj\.n\}`', objects)


def test_the_stylesheet_has_the_classes_the_script_writes():
    css, js = read("visualplan.css"), read("visualplan.js")
    classes = set(re.findall(r'class: "([a-z][a-z0-9 -]*)"', js)) | set(re.findall(r'"vp-[a-z-]+"', js))
    for name in ("vp", "vp-fig", "vp-foot", "vp-acts", "vp-kpi", "vp-tile", "vp-bar-fill", "vp-spark-line", "vp-quick", "vp-more",
                 "vp-status", "vp-why", "vp-types", "vp-late"):
        assert f".{name}" in css, name
    assert "@media (max-width:480px)" in css and ".vp-late .vp-bar{display:none}" in css
    assert classes  # the script does write classes


# The answer in ui.js, including the controls and captions, without a browser.
ANSWER_DOM = """
globalThis.document = { createElement(tag) { return { tag, attrs: {}, children: [],
  setAttribute(k, v) { this.attrs[k] = String(v); }, addEventListener() {}, querySelectorAll() { return []; },
  append(...c) { this.children.push(...c); }, replaceChildren(...c) { this.children = c; } }; } };
const pins = [];
const ctx = { chart: () => document.createElement("svg"), diagram: () => document.createElement("svg"),
  pin: (node, n) => { pins.push(n); return node; } };
const nodes = el => el.children ? [el, ...el.children.flatMap(nodes)] : [el];
const show = (entry, render = ctx) => {
  pins.length = 0;
  const all = nodes(P.figuresNode(entry, render));
  out({pins, tags: all.map(e => e.tag).filter(Boolean), text: all.filter(e => typeof e === "string").join(" ")});
};
"""


@needs_js
def test_required_figures_all_ten_open_with_original_pin_indices(tmp_path):
    kinds = ["chart", "table", "flow", "tree", "sequence", "state", "er", "mindmap", "timeline", "wave"]
    figures = [chart(), {"id": "vp-00000001", "kind": "table", "type": "table", "table": {"columns": ["이름"], "rows": [["가"]]}}]
    for n, kind in enumerate(kinds[2:], 2):
        figures.append({"id": f"vp-{n:08x}", "kind": "diagram", "type": "tree" if kind == "mindmap" else kind,
                        "lang": kind if kind in {"mindmap", "wave"} else "diagram", "text": "A -> B"})
    requests = [{"type": kind, "status": "added"} for kind in kinds]
    chosen = {"id": "req", "visual_required": kinds, "visual_plan": plan(*figures, requests=requests)}
    automatic = {"id": "auto", "visual_plan": plan(*figures)}
    req, auto = run(tmp_path, ANSWER_DOM + "show(chosen); show(automatic);", chosen=chosen, automatic=automatic)
    assert req["pins"] == list(range(10)) and "details" not in req["tags"]
    assert "시각화" in req["text"] and "자동 생성" in req["text"] and "신호 파형" in req["text"]
    assert auto["pins"] == list(range(4)) and "details" in auto["tags"] and "그림 4개 더 보기" in auto["text"]


@needs_js
def test_eighteen_requests_keep_distinct_chart_types_and_share_the_auto_chart(tmp_path):
    specific = ["bar", "line", "area", "stacked", "scatter", "donut", "histogram", "kpi"]
    diagrams = ["flow", "tree", "sequence", "state", "er", "mindmap", "timeline", "wave"]
    keys = ["chart", "table", *diagrams, *specific]
    figures = [{"id": "vp-00000000", "kind": "table", "type": "table", "table": {"columns": ["이름"], "rows": [["가"]]}}]
    for n, kind in enumerate(diagrams, 1):
        figures.append({"id": f"vp-{n:08x}", "kind": "diagram", "type": "tree" if kind == "mindmap" else kind,
                        "lang": kind if kind in {"mindmap", "wave"} else "diagram", "text": "A -> B"})
    for n, kind in enumerate(specific[:-1], 9):
        figures.append({**chart(f"vp-{n:08x}", type="bar" if kind == "histogram" else kind), "type": kind})
    figures.append({"id": "vp-12121212", "kind": "kpi", "type": "kpi", "tiles": [{"label": "응답 시간", "value": "12 ms"}]})
    chosen = {"id": "all", "visual_required": keys, "visual_plan": plan(*figures)}
    full, inferred, hist, failed, included = run(tmp_path, ANSWER_DOM + """
        show(chosen);
        out(P.cleanPlan(chosen.visual_plan, chosen.visual_required).requests.map(r => r.status));
        show(histogram);
        show(histogram, {...ctx, chart() {throw new Error("failed");}});
        out(P.cleanPlan(source, ["chart", "line"]).requests.map(r => r.status));
        """, chosen=chosen,
        histogram={"id": "hist", "visual_required": ["chart", "bar", "histogram"], "visual_plan": plan(figures[-2])},
        source=plan(requests=[{"type": "line", "status": "included", "source": "sql"}]))
    assert full["pins"] == list(range(17)) and "details" not in full["tags"]
    assert "필수 시각화 18종 반영" in full["text"] and "핵심 수치" in full["text"]
    assert inferred == ["added"] * 18
    assert hist["pins"] == [0] and "3종 중 2종 반영" in hist["text"] and "히스토그램" in hist["text"]
    assert "필수 시각화 3종 미반영" in failed["text"]
    assert included == ["included", "included"]


@needs_js
def test_required_included_and_missing_are_visible_without_extra_figures(tmp_path):
    requests = [{"type": "table", "status": "included"}, {"type": "wave", "status": "missing", "reason": HOSTILE[0]}]
    answer = {"id": "part", "visual_required": ["wave", "table"], "visual_plan": plan(requests=requests)}
    entry, included = run(tmp_path, ANSWER_DOM + "show(answer); show(model);", answer=answer,
                          model={"id": "ok", "visual_plan": plan(requests=requests[:1])})
    assert "본문 포함" in entry["text"] and "표" in entry["text"]
    assert "신호 파형" in entry["text"] and HOSTILE[0] in entry["text"]
    assert not set(entry["tags"]) & {"details", "figure", "img"}
    assert "본문 포함" in included["text"] and "표시하지 못한 항목" not in included["text"]


@needs_js
def test_untrusted_request_status_and_unknown_type_do_not_unlock_ten(tmp_path):
    invalid = [{"type": "__proto__", "status": "added"}, {"type": "chart", "status": "fake"}, None]
    figures = [chart(f"vp-{i:08x}") for i in range(12)]
    both = invalid + [{"type": "table", "status": "missing", "reason": "x" * 600}, {"type": "table", "status": "added"}]
    bad, rows = run(tmp_path, "out(P.cleanPlan(a).figures.length); out(P.cleanPlan(b).requests);",
                    a=plan(*figures, requests=invalid), b=plan(requests=both))
    assert bad == 8
    assert rows == [{"type": "table", "status": "missing", "reason": "x" * 200}]


@needs_js
def test_required_fallback_partial_reply_and_render_failure(tmp_path):
    selected = {"id": "few", "visual_required": ["chart", "sequence"], "visual_plan": plan(chart())}
    old, missing, partial, failed = run(tmp_path, ANSWER_DOM + """
        show({id: "old"});
        show({id: "lost", visual_required: ["flow", "tree"]});
        show(selected);
        show(selected, {...ctx, chart() { throw new Error("render failed"); }});
        """, selected=selected)
    assert old["text"] == "" and old["tags"] == ["div", "p", "div"]
    assert "흐름도 · 구조도" in missing["text"] and missing["text"].count("결과가 기록되지 않았습니다") == 1
    assert partial["pins"] == [0] and "2종 중 1종 반영" in partial["text"]
    assert "차트" in partial["text"] and "시퀀스" in partial["text"]
    assert "자동 생성" not in failed["text"] and "표시하지 못했습니다" in failed["text"]


@needs_js
def test_all_required_already_in_answer_are_counted_in_basis_and_redraw(tmp_path):
    response = {"visual_plan": plan(requests=[{"type": "table", "status": "included"}, {"type": "er", "status": "included"}])}
    basis, status = run(tmp_path, "out(P.summaryLine(P.cleanPlan(response.visual_plan))); out(P.resultText(response));",
                        response=response)
    assert "필수 시각화 2종 반영" in status
    assert status in basis and "그림 0개" not in basis
