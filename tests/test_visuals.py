"""Answers with pictures by default (askdb/visuals.py, static/visuals.js): the setting and its three levels, the
conversation's own choice, the note that goes with a question (pinned word for word; agent.SYSTEM and agent.FORMAT
never change), the repairs of what a model writes wrong, the chart made from a result table without the model, and
the note of a drawing that could not be drawn.

ASKDB_UPDATE_GOLDEN=1 rewrites tests/golden/notes/*.txt (read them before committing)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from askdb import agent, backends, chart, chats, diagram_svg, koguard, visuals, web
from askdb.config import Project
from test_chat_diagram import ENGINE, needs_js
from test_show import CHOICE, MODES, asked, client, fresh, scope_project  # noqa: F401 (scope_project is a fixture)

GOLDEN = Path(__file__).parent / "golden" / "notes"
STATIC = Path(web.STATIC)
NOTES = {"visual-rule": visuals.VISUAL_RULE, "visual-rule-plain": visuals.VISUAL_RULE_PLAIN,
         "visual-fast": visuals.VISUAL_FAST, "visual-auto": visuals.VISUAL_AUTO}


# --- the notes, word for word ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(NOTES))
def test_the_notes_are_pinned(name):
    path = GOLDEN / f"{name}.txt"
    if os.environ.get("ASKDB_UPDATE_GOLDEN") == "1":
        GOLDEN.mkdir(parents=True, exist_ok=True)
        path.write_text(NOTES[name], encoding="utf-8", newline="\n")
    assert path.is_file(), f"missing {path}: run with ASKDB_UPDATE_GOLDEN=1"
    assert NOTES[name] == path.read_text(encoding="utf-8"), f"{name} changed: read it, then ASKDB_UPDATE_GOLDEN=1"


def test_the_notes_are_short_and_say_what_is_needed():
    rule = visuals.VISUAL_RULE
    assert len(rule) <= 900 and len(visuals.VISUAL_RULE_PLAIN) <= 500
    assert len(visuals.VISUAL_FAST) <= 250 and len(visuals.VISUAL_AUTO) <= 250
    for word in ("bar", "line", "area", "stacked", "scatter", "donut", "축은 하나", "6개까지", "sequenceDiagram",
                 "stateDiagram-v2", "```diagram", "한 줄 이유", "수치 하나면", "꾸미기용", "report.chart", "report.sql"):
        assert word in rule, word
    assert all("회사" not in text for text in NOTES.values())
    assert "report" not in visuals.VISUAL_RULE_PLAIN  # 일반 대화 has no report tool: Markdown tables
    assert "하나만" in visuals.VISUAL_FAST          # 빠른 답: at most one picture


def test_the_examples_in_the_note_are_drawn_and_the_chart_example_fits():
    fences = list(visuals.FENCE.finditer(visuals.VISUAL_RULE))
    assert [f["lang"] for f in fences] == ["diagram", "mermaid"]
    for found in fences:
        assert "<svg" in diagram_svg.render(found["lang"], found["body"].rstrip("\n")).svg
    example = json.loads(re.search(r'"chart": (\{.*\})', visuals.VISUAL_RULE)[1])
    result = {"columns": ["월", "매출"], "rows": [["1월", 10], ["2월", 12]], "truncated": False}
    assert chart.chart_spec(result, example)["type"] == "line"


def test_system_and_format_do_not_carry_the_note():
    for text in (agent.SYSTEM, agent.FORMAT):
        assert "[시각화" not in text
    assert "visuals" not in Path(agent.__file__).read_text(encoding="utf-8")


# --- the level: saved, the conversation's own, and the mode of the question ------------------------------------

def test_the_level_is_always_unless_saved_or_chosen_for_the_conversation():
    assert visuals.level_of(None, None) == "always" == visuals.DEFAULT
    assert visuals.level_of({}, {"visuals": "auto"}) == "auto"
    assert visuals.level_of({"visuals": "off"}, {"visuals": "auto"}) == "off"
    assert visuals.level_of({"visuals": "nonsense"}, {"visuals": "auto"}) == "auto"


def test_each_level_and_mode_has_its_note():
    assert visuals.note_for("off") is None
    assert visuals.note_for("auto").startswith("[시각화: 자동]") and visuals.note_for("auto", "plain").startswith("[시각화: 자동]")
    assert visuals.note_for("less").startswith("[시각화: 적게]")
    assert visuals.note_for("always").startswith(visuals.VISUAL_RULE)       # the old body, then the common tail
    assert visuals.note_for("always", "plain").startswith(visuals.VISUAL_RULE_PLAIN)
    assert visuals.note_for("always", "fast") == visuals.VISUAL_FAST
    # the fields of the branches plain-chat (mode, search) and fast-answers (answer_mode)
    assert visuals.mode_of({"mode": "plain"}, {}) == "plain"
    assert visuals.mode_of({"mode": "plain", "search": True}, {}) == "data"
    assert visuals.mode_of({"answer_mode": "fast"}, {}) == "fast" == visuals.mode_of({}, {"answer_mode": "fast"})
    assert visuals.mode_of({}, {}) == "data"


@pytest.mark.parametrize("saved, node, note, level", [
    (None, {}, visuals.note_for("always"), "always"),
    ("auto", {}, visuals.note_for("auto"), "auto"),
    ("less", {}, visuals.note_for("less"), "less"),
    ("off", {}, None, "off"),
    ("off", {"visuals": "always"}, visuals.note_for("always"), "always"),
    ("always", {"visuals": "off"}, None, "off"),
    ("always", {"mode": "plain"}, visuals.note_for("always", "plain"), "always"),
    ("always", {"answer_mode": "fast"}, visuals.VISUAL_FAST, "always"),
])
def test_the_hook_sends_the_note_only_when_the_setting_says_so(saved, node, note, level):
    if saved:
        backends.update_settings({"visuals": saved})
    notes, only, fields = visuals.extra_hook(None, None, node, {"question": "지난달 지역별 매출은?"})
    assert notes == ([note] if note else []) and only is None and fields == {"visuals": level}


def test_the_hooks_are_registered_and_the_status_says_the_saved_level():
    source = Path(web.__file__).read_text(encoding="utf-8")
    assert "keyword_note.extra_hook, visuals.extra_hook]" in source
    assert "answer_hooks: list = [visuals.answer_hook, cite.hook" in source
    assert '"visuals": await blocking(visuals.saved_level)' in source


def test_the_setting_is_saved_checked_and_read_back():
    assert backends.load_settings()[0]["visuals"] == "always"
    backends.update_settings({"visuals": "auto"})
    assert backends.load_settings()[0]["visuals"] == "auto" and visuals.saved_level() == "auto"
    with pytest.raises(ValueError, match="시각화"):
        backends.update_settings({"visuals": "sometimes"})
    path = backends.settings_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "visuals": 3}), encoding="utf-8")
    assert backends.load_settings() == ({**backends.load_settings()[0], "visuals": "always"}, None)  # a bad value: 항상


def test_a_conversation_remembers_its_own_level(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, None)["id"]
    assert store.update(cid, visuals="auto")["visuals"] == "auto"
    assert chats.ChatStore(project)._node(cid)["visuals"] == "auto"   # kept on disk
    assert store.update(cid, visuals="off")["visuals"] == "off"
    assert "visuals" not in store.update(cid, visuals=None)
    with pytest.raises(chats.ChatError):
        store.update(cid, visuals="sometimes")
    folder = store.create("folder", None, None)["id"]
    with pytest.raises(chats.ChatError):
        store.update(folder, visuals="auto")


# --- through the server: the note is the only addition to the 0.7.0 bytes ---------------------------------------

@pytest.mark.parametrize("mode, golden", MODES)
def test_with_always_the_note_is_the_only_addition(fake_cli, scope_project, tmp_path, monkeypatch, mode, golden):
    monkeypatch.setenv("ASKDB_CITE", "0")
    monkeypatch.setenv("ASKDB_SCHEMA_NOTE", "0")  # the data's map (0.8.5) has its own test in test_show
    koguard.save_settings({"language": "any"})  # and the language rule (제한 없음)
    backends.update_settings({"followups": False, "answer_mode": "normal"})  # the default level: 항상; 자동 would pick 가벼운
    fake_cli.mode(mode)
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    with client(tmp_path / "ws") as c:
        entry, prompt = asked(c, fake_cli, {"question": "환불 금액은?"})
    assert entry["error"] is None and entry["visuals"] == "always"
    note = visuals.note_for("always")   # the old body and the common tail (askdb/visual_hints.py)
    assert prompt.count(note) == 1
    assert prompt.replace(note + "\n\n", "", 1) == fresh(golden)


def test_the_conversation_level_goes_through_patch_and_off_sends_nothing(fake_cli, scope_project, tmp_path, monkeypatch):
    monkeypatch.setenv("ASKDB_CITE", "0")
    backends.update_settings({"followups": False})
    fake_cli.mode("ok")
    assert asyncio.run(backends.prove(CHOICE))["ok"]
    with client(tmp_path / "ws") as c:
        headers = {"Origin": str(c.base_url)}
        cid = c.post("/api/projects/shop/chats", json={"type": "chat", "parent": None}, headers=headers).json()["node"]["id"]
        made = c.patch(f"/api/projects/shop/chats/{cid}", json={"visuals": "off"}, headers=headers)
        assert made.status_code == 200 and made.json()["node"]["visuals"] == "off"
        assert c.patch(f"/api/projects/shop/chats/{cid}", json={"visuals": "x"}, headers=headers).status_code == 400
        assert c.get("/api/status").json()["visuals"] == "always"
        before = len(fake_cli.runs())
        assert c.post(f"/api/projects/shop/chats/{cid}/ask", json={"question": "환불 금액은?"}, headers=headers).status_code == 202
        for _ in range(600):
            shown = c.get(f"/api/projects/shop/chats/{cid}").json()
            if shown["running"] is None:
                break
            time.sleep(0.1)
        assert shown["entries"][-1]["visuals"] == "off"
        assert "[시각화" not in fake_cli.runs()[before]["prompt"]


# --- repairs ---------------------------------------------------------------------------------------------------------

NUMBERS = [(1234, 1234), (2.5, 2.5), (None, None), ("1,234", 1234), ("12.5%", 12.5), ("₩3,000", 3000), ("42건", 42),
           (" 7 ", 7), ("-0.5", -0.5), ("-", None), ("", None), ("N/A", None), ("12 ms", 12), ("$1,000.25", 1000.25),
           ("3.5억", "error"), ("10k", "error"), ("abc", "error"), ("1,23", "error"), ("1e5", "error"), (True, "error"),
           ("12,345,678", 12345678), (".5", 0.5)]


def py_number(value):
    try:
        return visuals.to_number(value)
    except ValueError:
        return "error"


@pytest.mark.parametrize("value, number", NUMBERS)
def test_numbers_written_as_text_are_read_as_numbers(value, number):
    assert py_number(value) == number


@pytest.mark.parametrize("kind, closest", [("bar", "bar"), ("Pie", "donut"), ("doughnut", "donut"), ("stacked_bar", "stacked"),
                                           ("line chart", "line"), ("Column", "bar"), ("timeseries", "line"),
                                           ("Scatter Plot", "scatter"), ("영역", "area"), ("radar", "bar"), (None, "bar")])
def test_an_unknown_chart_kind_becomes_the_closest(kind, closest):
    assert visuals.closest_kind(kind) == closest


def test_a_chart_with_numbers_as_text_and_one_y_name_is_drawn():
    result = {"columns": ["지역", "매출", "비율"], "rows": [["서울", "1,200", "40%"], ["부산", "900", "30%"], ["대구", None, "-"]],
              "truncated": False}
    spec = chart.chart_spec(result, {"type": "Pie", "title": "구성", "x": "지역", "y": "비율"})
    assert spec["type"] == "donut" and spec["series"][0]["values"] == [40, 30, 0]
    spec = chart.chart_spec(result, {"type": "column", "title": "", "x": "지역", "y": ["매출"]})
    assert spec["type"] == "bar" and spec["series"][0]["values"] == [1200, 900, None]
    with pytest.raises(ValueError, match="숫자여야"):
        chart.chart_spec({**result, "rows": [["서울", "많음", "1"]]}, {"type": "bar", "title": "", "x": "지역", "y": ["매출"]})


FENCED = [
    ("```sequence\nA->>B: 요청\n```", "```mermaid\nsequenceDiagram\nA->>B: 요청\n```"),
    ("```mermaid\nparticipant A\nA->>B: 요청\n```", "```mermaid\nsequenceDiagram\nparticipant A\nA->>B: 요청\n```"),
    ("```mermaid\n[*] --> 대기\n대기 --> 완료\n```", "```mermaid\nstateDiagram-v2\n[*] --> 대기\n대기 --> 완료\n```"),
    ("```flowchart\nA --> B\n```", "```mermaid\nflowchart TD\nA --> B\n```"),
    ("```flow\nflowchart LR\nA --> B\n```", "```mermaid\nflowchart LR\nA --> B\n```"),
    ("```mermaid\nA --> B\n```", "```mermaid\nflowchart TD\nA --> B\n```"),
]


@pytest.mark.parametrize("given, mended", FENCED)
def test_a_fence_with_another_word_or_no_first_line_is_mended(given, mended):
    text, fixed = visuals.repair_fences(f"설명\n{given}\n끝")
    assert text == f"설명\n{mended}\n끝" and fixed == 1
    body = visuals.FENCE.search(text)["body"]
    assert "<svg" in diagram_svg.render("mermaid", body.rstrip("\n")).svg


def test_what_is_right_is_left_alone():
    for text in ("```mermaid\nsequenceDiagram\nA->>B: x\n```", "```diagram\na -> b\n```", "```python\nx -> y\n```", "글만"):
        assert visuals.repair_fences(text) == (text, 0)


def test_the_answer_hook_mends_and_counts_what_cannot_be_drawn():
    found = NS(text="흐름\n```sequence\nA->>B: 요청\n```\n그리고\n```mermaid\nsequenceDiagram\nA->>B: x\nend\n```")
    got = visuals.answer_hook(None, None, None, found)
    assert found.text.startswith("흐름\n```mermaid\nsequenceDiagram\n")
    assert got["visual_check"]["fixed"] == 1
    assert [(f["n"], f["lang"]) for f in got["visual_check"]["failed"]] == [(1, "mermaid")]
    assert "end" in got["visual_check"]["failed"][0]["why"]
    assert visuals.answer_hook(None, None, None, NS(text="그림 없음")) == {}
    assert visuals.answer_hook(None, None, None, NS(text="```diagram\na -> b\n```")) == {}


def test_a_huge_fence_is_refused_not_drawn():
    big = "```mermaid\nsequenceDiagram\n" + "A->>B: x\n" * 3000 + "```"
    failed = visuals.check_fences(big)
    assert len(failed) == 1


# --- the browser's side (static/visuals.js), run in a bare JavaScript engine --------------------------------------

def js(tmp_path, body: str, **given):
    module = STATIC / "visuals.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as V from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


@needs_js
def test_the_two_sides_read_numbers_alike(tmp_path):
    values = [value for value, _ in NUMBERS]
    [got] = js(tmp_path, "out(values.map((v) => { try { return V.toNumber(v); } catch { return 'error'; } }));", values=values)
    assert got == [py_number(value) for value in values]


def table(columns, rows):
    return {"columns": columns, "rows": rows, "truncated": False}


MONTHS = table(["월", "매출"], [[f"2025-{m:02d}", m * 100] for m in range(1, 13)])
AUTO = {
    "time": (MONTHS, {"type": "line", "series": ["매출"], "reason": "차트: 월별 추이"}),
    "category, two measures": (table(["지역", "매출", "비용"], [["서울", 100, 80], ["부산", 90, 70], ["대구", 50, 40]]),
                               {"type": "bar", "series": ["매출", "비용"], "reason": "차트: 지역별 비교"}),
    "far apart: one axis": (table(["지역", "매출", "비율"], [["서울", 100000, 0.4], ["부산", 90000, 0.3]]),
                            {"type": "bar", "series": ["매출"]}),
    "id column left out": (table(["제품", "product_id", "판매량"], [["A", 1, 5], ["B", 2, 7]]),
                           {"type": "bar", "series": ["판매량"]}),
    "year as numbers": (table(["연도", "건수"], [[2023, 5], [2024, 9], [2025, 12]]), {"type": "line", "series": ["건수"]}),
    "numbers as text": (table(["지역", "매출"], [["서울", "1,200"], ["부산", "900"]]), {"type": "bar", "series": ["매출"]}),
    "one row": (table(["지역", "매출"], [["서울", 1]]), None),
    "61 rows": (table(["n", "v"], [[f"r{i}", i] for i in range(61)]), None),
    "two label columns": (table(["지역", "구", "매출"], [["서울", "강남", 1], ["부산", "해운대", 2]]), None),
    "four measures": (table(["지역", "a", "b", "c", "d"], [["서울", 1, 2, 3, 4], ["부산", 1, 2, 3, 4]]), None),
    "repeated labels": (table(["월", "지역", "매출"], [["1월", "서울", 1], ["1월", "부산", 2]]), None),
    "no numbers": (table(["이름", "설명"], [["a", "b"], ["c", "d"]]), None),
    "one column": (table(["매출"], [[1], [2]]), None),
}


@needs_js
def test_the_chart_of_a_result_table_is_offered_only_when_the_shape_suits(tmp_path):
    names = sorted(AUTO)
    [got] = js(tmp_path, "out(tables.map((t) => V.autoChart(t)));", tables=[AUTO[n][0] for n in names])
    for name, spec in zip(names, got):
        want = AUTO[name][1]
        if want is None:
            assert spec is None, name
            continue
        assert spec is not None, name
        assert spec["type"] == want["type"] and [s["name"] for s in spec["series"]] == want["series"], name
        assert len(spec["x"]) == len(AUTO[name][0]["rows"]) and spec["reason"].startswith("차트: "), name
        if "reason" in want:
            assert spec["reason"] == want["reason"], name
    by = dict(zip(names, got))
    assert by["numbers as text"]["series"][0]["values"] == [1200, 900]
    assert by["year as numbers"]["x"] == ["2023", "2024", "2025"]


@needs_js
def test_the_limits_and_words_of_the_page(tmp_path):
    [limits] = js(tmp_path, "out([V.AUTO_MAX_ROWS, V.AUTO_FOLD_ROWS, V.LEVELS, V.WORDS, V.DEFAULT, V.levelOr('x'), V.levelOr('off')]);")
    assert limits == [60, 30, list(visuals.LEVELS), visuals.WORDS, visuals.DEFAULT, "always", "off"]


@needs_js
def test_required_visual_choices_keep_the_level_unless_it_would_turn_them_off(tmp_path):
    labels, clean, active, enabled, clear, less, off, follow, saved_off = js(tmp_path, """
        out(V.REQUIRED_LABELS);
        out([null, {}, "table", ["flow", "table", "flow", "unknown", "__proto__"]].map(V.requiredTypes));
        out(V.requiredPatch(Object.keys(V.REQUIRED_LABELS), "less"));
        out(V.requiredPatch(["sequence", "state"], "off"));
        out(V.requiredPatch([], "off"));
        out(V.levelPatch("less", "off"));
        out(V.levelPatch("off", "always"));
        out(V.levelPatch(null, "auto"));
        out(V.levelPatch(null, "off"));
    """)
    keys = ["chart", "table", "flow", "tree", "sequence", "state", "er", "mindmap", "timeline", "wave",
            "bar", "line", "area", "stacked", "scatter", "donut", "histogram", "kpi"]
    assert tuple(keys) == visuals.REQUIRED_TYPES
    assert list(labels) == keys and len(set(labels.values())) == len(keys)
    assert clean == [[], [], [], ["table", "flow"]]
    assert active == {"visual_required": keys}
    assert enabled == {"visual_required": ["sequence", "state"], "visuals": "auto"}
    assert clear == {"visual_required": []}
    assert less == {"visuals": "less"}
    assert off == {"visuals": "off", "visual_required": []}
    assert follow == {"visuals": None}
    assert saved_off == {"visuals": None, "visual_required": []}


@needs_js
def test_only_server_confirmed_sql_visuals_leave_the_evidence_panel(tmp_path):
    [shown] = js(tmp_path, """
        const table = {type:"table", status:"included", source:"sql"};
        const chart = {...table, type:"chart"};
        const missing = {...table, status:"missing"};
        const plans = [null, {}, {v:1, requests:"sql"}, {v:1, requests:[null, missing, {...chart, source:"md_table"}]},
                       {v:2, requests:[table]}, {v:1, requests:[missing, table]},
                       {v:1, requests:[table]}, {v:1, requests:[chart]}, {v:1, requests:[chart, table]}];
        out(plans.map(p => ["table", "chart"].map(type => V.inlineSQL(p, type))));
    """)
    assert shown == [[False, False]] * 6 + [[True, False], [False, True], [True, True]]
    [concrete] = js(tmp_path, """
        out(V.CHART_CHOICES.map(type => {
          const requests = [{type:"chart", status:"missing"}, {type, status:"included", source:"sql"}];
          return ["chart", "table"].map(kind => V.inlineSQL({v:1, requests}, kind));
        }));
    """)
    assert concrete == [[True, False]] * 8


@needs_js
def test_a_drawing_that_cannot_be_drawn_is_read_as_lines(tmp_path):
    source = "sequenceDiagram\n  participant H as 호스트\n  autonumber\n  H->>+D: 명령\n  D-->>-H: 응답\n  loop 매번\n  end"
    [lines, ask] = js(tmp_path, "out(V.asText(s)); out(V.redrawQuestion('3번째 줄: 짝이 없는 end 입니다.'));", s=source)
    assert lines == ["H as 호스트", "H → D: 명령", "D → H: 응답", "loop 매번"]
    assert "그림만 다시" in ask and "3번째 줄" in ask and "회사" not in ask


# --- the page ------------------------------------------------------------------------------------------------------

def test_the_page_has_the_setting_the_chip_the_chart_and_the_note():
    read = {name: (STATIC / name).read_text(encoding="utf-8") for name in
            ("ask.js", "settings.js", "basis.js", "wikidiagram.js", "visuals.js", "chat.css")}
    ask, settings = read["ask.js"], read["settings.js"]
    assert 'import * as visuals from "./visuals.js";' in ask
    assert "modelBar.row.prepend(clip, photo, extButton.node, kindButton, scopeButton, pickButton, modeButton, visualButton);" in ask
    assert 'visuals.levelPatch(value, saved)' in ask and 'visuals.requiredPatch(selected(), level())' in ask
    assert 'patch.visuals = tab.visuals' in ask and 'patch.visual_required = tab.visual_required' in ask
    assert 'app.api(`${app.base(project)}/chats/${cid}`, "PATCH", patch)' in ask
    assert 'await saveVisuals(project, cid, tab)' in ask
    assert ask.index("await saveTabChoice(project, cid, tab)") < ask.index('/ask`, "POST", body')
    assert 'name: "visual_required"' in ask and 'type: "checkbox"' in ask
    for key in ("visuals-required", "visuals-all", "visuals-clear", "visuals-apply"):
        assert f'"{key}"' in ask
    assert 'visualButton.hidden = !paintVisuals();' in ask
    assert 'visuals.inlineSQL(entry.visual_plan, "table")' in ask and 'visuals.inlineSQL(entry.visual_plan, "chart")' in ask
    assert "다이어그램을 그리지 못했습니다 (형식 오류)" in ask and '"다시 그리기"' in ask
    assert "vplan.figuresNode(entry, vctx)" in ask and "autoChartNode(entry, result)" in ask and "visuals.AUTO_FOLD_ROWS" in ask
    assert '["talk", "시각화",' in settings and '"시각화 모드"' in settings and "visuals: draft.visuals" in settings
    assert "시각화 안내: " in read["basis.js"]
    assert "{ failed } = {}" in read["wikidiagram.js"] and "figure.failed(reply.error)" in read["wikidiagram.js"]
    for name in ("visuals.js",):
        assert "회사" not in read[name]
    for class_name in ("vis-pick", "vis-auto", "vis-why", "vis-fail", "vis-fail-head", "vis-fail-lines"):
        assert f".{class_name}" in read["chat.css"], class_name
