"""A diagram asked for in a conversation is drawn, not typed out in characters."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import agent, diagram, wiki_ai
from test_web import new_chat, pass_test, question, synced  # noqa: F401 (synced: a fixture)

STATIC = Path(diagram.__file__).parent / "static"


@pytest.mark.parametrize("question", ["환불 절차 순서도 그려줘", "flow 로 설명해줘", "시퀀스 다이어그램", "Flowchart please"])
def test_a_question_for_a_diagram_carries_the_rule(question):
    notes, _, _ = diagram.extra_hook(None, None, None, {"question": question})
    assert notes == [diagram.RULE]


@pytest.mark.parametrize("question", ["월별 매출 알려줘", "", "환불은 며칠 안에 해야 해?"])
def test_an_ordinary_question_is_sent_as_before(question):
    assert diagram.extra_hook(None, None, None, {"question": question})[0] == []


def test_the_rule_forbids_typed_drawings_and_gives_the_syntax_with_two_examples():
    rule = diagram.RULE
    assert "글자 그림은 절대 그리지 않는다" in rule and "+---+" in rule and "─" in rule
    assert rule.count("```diagram\n") == 2 and "sequenceDiagram" in rule  # a sequence still goes to mermaid
    for word in ("제목:", "[묶음 이름]", "id: 상자 이름 | 짧은 메모", "a -> b: 화살표 글", "#파랑"):
        assert word in rule, word


def test_an_answer_draws_its_mermaid_and_diagram_blocks():
    text = (STATIC / "ask.js").read_text(encoding="utf-8")
    assert "return pins.mark(diagramNode(app, code, false, lang, { failed: (why) => diagramFailed(entry, code, lang, why, n) })," in text
    assert '{ kind: "diagram", text: code });' in text  # each drawing keeps its own dashboard pin (dashobj.js)
    assert "diagram: (code, lang) => diagramNode(app, code, !!extra.live, lang)," in (STATIC / "wiki.js").read_text(encoding="utf-8")
    assert '(block.lang === "mermaid" || block.lang === "diagram" || block.lang === "wave") && ctx.diagram' in (STATIC / "markdown.js").read_text(encoding="utf-8")


@pytest.mark.parametrize("line", ["A{{육각}} --> B", "A>깃발] --> B", "A & B --> C", "C --> D & E", "A --x B", "A --o B",
                                  "A <--> B", "A --x|실패| B"])
def test_forms_a_model_writes_are_drawn(line):
    assert "<svg" in diagram.render("flowchart TD\n  " + line, "light").svg


def test_names_joined_by_an_ampersand_each_get_the_arrow():
    _, edges, _ = diagram.read_flow([(2, "A & B --> C & D")])
    assert [(e.a, e.b) for e in edges] == [("A", "C"), ("A", "D"), ("B", "C"), ("B", "D")]



# --- askdb's own box diagram (static/boxdiagram.js), run in a bare JavaScript engine -----------------------

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")


def js(tmp_path, body: str, **given):
    """Runs `body` with `given` as constants and boxdiagram.js imported; `out(value)` gives the value back."""
    module = STATIC / "boxdiagram.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as B from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n"
        + "const tryParse = (s) => { try { return B.parseSpec(s); } catch (e) { return { error: e.message, line: e.line }; } };\n"
        + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def examples():
    return [diagram.EXAMPLE_STRUCTURE, diagram.EXAMPLE_FLOW]


@needs_js
def test_the_examples_of_the_rule_are_drawn(tmp_path):
    bodies = [e.split("```diagram\n")[1].split("```")[0] for e in examples()]
    [first, second] = js(tmp_path, "for (const s of S) { const p = B.parseSpec(s); out([p, B.layersOf(p)]); }", S=bodies)
    spec, layers = first
    assert spec["title"] == "주문 시스템 구조" and [g["name"] for g in spec["groups"]] == ["화면", "서버", "저장소"]
    assert [layer["ids"] for layer in layers] == [["web", "admin"], ["api", "pay"], ["db"]]
    assert spec["nodes"][0]["note"] == "고객 주문" and spec["groups"][0]["colour"] is None   # no rainbow
    assert [n["id"] for n in spec["nodes"] if n["colour"]] == ["api"] and spec["nodes"][2]["colour"] == "accent"
    assert {"from": "api", "to": "db", "both": False, "label": "저장", "style": "solid"} in spec["edges"]
    assert {n["role"] for n in spec["nodes"]} == {"process"}   # no role word: every box a process
    spec, layers = second   # no groups: layered by the arrows
    assert [layer["ids"] for layer in layers] == [["req"], ["check"], ["ok", "review"]]
    assert [(n["id"], n["colour"]) for n in spec["nodes"] if n["colour"]] == [("ok", "accent")]   # one focal box


@needs_js
def test_the_spec_reads_what_a_model_writes(tmp_path):
    [spec, layers] = js(tmp_path, "const p = B.parseSpec(S); out(p); out(B.layersOf(p));", S="\n".join([
        "%% 설명", "title: 흐름", "a -> b -> c: 끝", "c -> a", "x <-> y", "b: 둘째 단계 #노랑", "c: C# 서버 #red", "d", "end"]))
    assert [(e["from"], e["to"], e["label"], e["both"]) for e in spec["edges"]] == [
        ("a", "b", "", False), ("b", "c", "끝", False), ("c", "a", "", False), ("x", "y", "", True)]
    b, c = spec["nodes"][1], spec["nodes"][2]
    assert (b["label"], b["colour"]) == ("둘째 단계 #노랑", None)   # a colour not in the palette stays text
    assert (c["label"], c["colour"]) == ("C# 서버", "red")
    assert [layer["ids"] for layer in layers] == [["a", "x", "d"], ["b", "y"], ["c"]]  # the arrow back is not followed


HOSTILE = {
    "huge": "a: " + "가" * 20001,
    "lines": "a\n" * 401,
    "nodes": "\n".join(f"n{i}" for i in range(61)),
    "edges": "\n".join(f"a -> b{i % 50}" for i in range(121)),
    "groups": "\n".join(f"[g{i}]\nn{i}" for i in range(13)),
    "garbage": "a: 상자\n<script>alert(1)</script>",
    "empty": "%% 아무것도\n\n",
    "group role": "[화면] @데이터",   # a role word belongs to a box, never to a group
    "bad arrow": "a => b",
}


@needs_js
def test_hostile_specs_are_refused_with_a_reason(tmp_path):
    found = js(tmp_path, "for (const k of Object.keys(H)) out([k, tryParse(H[k])]);", H=HOSTILE)
    for name, reply in found:
        assert reply.get("error"), name
    reasons = dict(found)
    assert "20,000자" in reasons["huge"]["error"] and "400줄" in reasons["lines"]["error"]
    assert "60개" in reasons["nodes"]["error"] and "120개" in reasons["edges"]["error"] and "12개" in reasons["groups"]["error"]
    assert reasons["garbage"]["line"] == 2


@needs_js
def test_labels_are_kept_as_text_and_bounded(tmp_path):
    long = "x" * 500
    [spec] = js(tmp_path, "out(B.parseSpec(S));", S=f"제목: {long}\n[<b>{long}</b>]\na: <img src=x onerror=alert(1)> | {long}\n"
                                                    "b: [[중첩]] {{x}} ((y))\na -> b: <script>\n")
    a = spec["nodes"][0]
    assert a["label"] == "<img src=x onerror=alert(1)>" and len(a["note"]) == 200 and a["note"].endswith("…")
    assert len(spec["title"]) == 120 and spec["edges"][0]["label"] == "<script>" and spec["nodes"][1]["label"] == "[[중첩]] {{x}} ((y))"
    assert len(spec["edges"]) == 1


@needs_js
def test_a_long_chain_stops_at_the_limit_quickly(tmp_path):
    [reply] = js(tmp_path, "const t = Date.now(); const r = tryParse(S); out([r.error || '', Date.now() - t]);",
                 S="a" + " -> a" * 3000)
    assert "120개" in reply[0] and reply[1] < 2000


@needs_js
def test_a_mermaid_drawing_in_a_diagram_fence_is_drawn_as_mermaid(tmp_path):
    assert js(tmp_path, "out([B.isMermaid(A), B.isMermaid(C), B.isMermaid(D)]);",
              A="flowchart TD\n  A --> B", C="%% x\nsequenceDiagram\n  A->>B: hi", D="[flowchart]\na") == [[True, True, False]]


ART = {
    "boxes": "구조입니다.\n\n```\n┌──────┐\n│ 웹   │\n└──┬───┘\n   ▼\n┌──────┐\n│ API  │\n└──────┘\n```",
    "plain boxes": "┌────┐\n│ A  │\n└────┘",
    "tree": "```\nsrc\n├── app.py\n├── web\n│   └── ui.js\n└── db.py\n```",
    "ascii": "```\n+-------+      +------+\n| 웹    | ---> | API  |\n+-------+      +------+\n```",
    "arrows": "```text\n[웹 화면]\n    |\n    v\n[주문 API] -> [DB]\n[관리자] --> [주문 API]\n```",
}
NOT_ART = {
    "table": "| 이름 | 값 |\n|---|---|\n| a | 1 |\n| b | 2 |",
    "prose": "요청 → 검토 → 승인 순서입니다. 반려되면 → 처음으로 돌아갑니다.",
    "mermaid": "```mermaid\nflowchart TD\n  A --> B\n  B --> C\n```",
    "diagram": "```diagram\n[화면]\nweb: 웹\nweb -> api\napi -> db\n```",
    "code": "```python\nx = a -> b\nfor i in y:\n    print(i)\n```",
    "rule": "위\n\n---\n\n아래",
}


@needs_js
def test_typed_drawings_are_found_and_others_are_not(tmp_path):
    [found] = js(tmp_path, "out([Object.keys(A).filter((k) => !B.textArt(A[k])), Object.keys(N).filter((k) => B.textArt(N[k]))]);",
                 A=ART, N=NOT_ART)
    assert found == [[], []]


@needs_js
def test_the_words_that_ask_for_a_diagram_are_the_same_on_both_sides(tmp_path):
    [source] = js(tmp_path, "out([B.ASKED.source, B.ASKED.flags]);")
    assert source == [diagram.ASKED.pattern, "i"]
    assert diagram.ASKED.search("구조를 다이어그램으로 설명해줘")


def test_the_redraw_offer_is_a_press_of_the_persons_own():
    text = (STATIC / "ask.js").read_text(encoding="utf-8")
    assert 'import { ASKED, textArt } from "./boxdiagram.js";' in text and "redrawOffer(entry)," in text
    assert '"다이어그램으로 다시 그리기", () => submit(REDRAW)' in text
    redraw = re.search(r'export const REDRAW = "([^"]+)";', text)[1]
    assert diagram.ASKED.search(redraw)  # the question asked again carries the rule
    assert "글자로 그린 그림을 다이어그램" in redraw  # and the fake model below knows it


def test_the_box_diagram_is_drawn_with_elements_and_classes_only():
    view, spec = (STATIC / "wikidiagram.js").read_text(encoding="utf-8"), (STATIC / "boxdiagram.js").read_text(encoding="utf-8")
    assert not re.search(r"^import ", spec, re.M) and "document" not in spec  # a bare engine runs it
    for text in (view, spec):
        assert not re.search(r"innerHTML|https?://(?!www\.w3\.org/2000/svg)", text)
    assert not re.search(r"\.style\b|setProperty", spec)
    for found in re.finditer(r"\.style\b[^\n]{0,24}", view):   # the room for detours: a custom property, nothing else
        assert found.group(0).startswith('.style.setProperty("--'), found.group(0)
    assert 'tabindex: "0", role: "group", "aria-label": said' in view and '"aria-hidden": "true"' in view
    assert "그림 대신 코드를 보여 드립니다" in view   # an unreadable spec shows its source, never nothing
    css = (STATIC / "wiki.css").read_text(encoding="utf-8")
    block = css[css.index("/* the box diagram"):css.index("@media print{.bx-view")]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|url\(", block)  # theme tokens only: light and dark alike
    assert "user-select:text" in block and ":focus-visible" in block and "@media (max-width:600px)" in block


def test_the_wiki_editor_offers_the_box_diagram():
    edit, menu = (STATIC / "wikiedit.js").read_text(encoding="utf-8"), (STATIC / "wikimenu.js").read_text(encoding="utf-8")
    assert 'add("boxes")' in edit and '`${pre}\\`\\`\\`${kind === "boxes" ? "diagram" : "mermaid"}\\n`' in edit
    assert 'cmd.diagram("boxes")' in menu


def test_the_wiki_ai_is_told_to_draw_and_its_drawing_is_kept():
    assert "{diagram}" in wiki_ai.EDIT and "{diagram}" in wiki_ai.NEW
    told = wiki_ai.NEW.format(diagram=diagram.WIKI_RULE, rules="")
    assert "선 문자" in told and "```diagram" in told
    body = diagram.EXAMPLE_STRUCTURE
    assert wiki_ai.clean_body(body, "", "구조도")[0].strip() == body


# --- a model that types its drawing (tests/fakes/fake_opencode.py, mode text-art) ------------------------

def test_a_typed_drawing_is_found_and_the_redraw_comes_back_drawn(synced, fake_cli, monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "run_loop", None)
    pass_test(synced)
    fake_cli.mode("text-art")
    cid = new_chat(synced)
    first = question(synced, "구조를 다이어그램으로 설명해줘", cid)
    assert first["error"] is None and "┌──" in first["text"]
    asked = [c["prompt"] for c in fake_cli.calls() if c.get("prompt") and "구조를 다이어그램으로" in c["prompt"]]
    assert asked and "[다이어그램]" in asked[-1] and "```diagram" in asked[-1]   # the rule went with the question
    redraw = re.search(r'export const REDRAW = "([^"]+)";', (STATIC / "ask.js").read_text(encoding="utf-8"))[1]
    second = question(synced, redraw, cid)
    assert second["error"] is None and "```diagram" in second["text"]
    if ENGINE:
        assert js(tmp_path, "out([B.textArt(F), B.textArt(S)]);", F=first["text"], S=second["text"]) == [[True, False]]
