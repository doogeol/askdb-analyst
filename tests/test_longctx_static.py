"""No length limits, the page's side: the progress words, the question box, the summary marker, the facts of a
long answer, the usage line, 설정 › 대화 › 길이 제한, and long answers and tables drawn in pieces."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from askdb import web

STATIC = Path(web.STATIC)
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_progress_shows_compacting_and_continuing():
    ask = read("ask.js")
    phases = ask[ask.index("const PHASES = "):ask.index("];", ask.index("const PHASES = "))]
    assert '["compacting", "앞부분 대화를 요약하는 중"]' in phases and '["continuing", "이어서 쓰는 중…"]' in phases
    # an active step always shows (the filter drops only finished ones)
    assert "if (!active && (!spent.has(name)" in ask


def test_question_box_takes_what_the_server_takes():
    ask = read("ask.js")
    assert 'maxlength: "1000000", "aria-label": "질문"' in ask and 'maxlength: "4000"' not in ask


def test_compaction_marker_and_answer_facts():
    ask = read("ask.js")
    assert "`앞부분 ${num(done.turns)}개 대화를 요약해 이어갑니다`" in ask
    assert "원래 대화 보기" in ask and "요약 보기" in ask and 'class: "turn-compacted"' in ask
    marker = ask[ask.index("function compactedNote("):ask.index("function summaryContext(")]
    assert "scrollIntoView" in marker and ".focus(" in marker and "renderText(done.summary" in marker
    assert "답이 길어 ${num(entry.continued)}번 이어서 썼습니다" in ask
    assert "설정한 길이 제한 ${num(entry.length_cut)}자 적용" in ask
    css = read("chat.css")
    assert ".turn-compacted" in css and ".composer>.composer-usage{grid-row:11}" in css


def test_context_gauge_follows_the_chat():
    ask = read("ask.js")
    gauge = ask[ask.index("// --- the context gauge"):ask.index("function disarmEsc() {")]
    for words in ("토큰(${measured ? \"측정\" : \"추정\"})", "/ 한도 ", "한도 알 수 없음", "곧 앞부분을 요약합니다",
                  "이 대화는 길어서 답이 느려질 수 있습니다", "새 대화로 이어가기", "요약하기", "요약하는 중…", "자세히",
                  "지시문", "도구 (추정)", "이전 대화", "첨부", "답 자리", "context.method", "context.source_label"):
        assert words in gauge, words
    assert '"/continue"' in gauge and '"/compact"' in gauge and '`${url(cid)}${path}`, "POST", {}' in gauge and 'shorten("continue")' in gauge and 'shorten("compact")' in gauge
    assert "app.openChat(done.node.id)" in gauge and "app.loadChat()" in gauge
    assert "`cu-${name}`" in gauge and '["ok", "warn", "high"]' in gauge and 'setAttribute("aria-label"' in gauge
    assert "paintUsage(reason === \"gone\" ? null : chat?.context)" in ask
    css = read("chat.css")
    for name in ("cu-ok", "cu-warn", "cu-high"):
        assert f"progress.{name}::-webkit-progress-value" in css and f"progress.{name}::-moz-progress-bar" in css
    assert "var(--good)" in css and "var(--crit)" in css


def test_summary_entries_are_quiet_turns():
    ask = read("ask.js")
    assert 'if (entry.kind === "summary") return summaryEntry(entry);' in ask
    body = ask[ask.index("function summaryEntry("):ask.index("function entryNode(")]
    assert "원래 대화 열기" in body and "app.openChat(from)" in body and "continued_from" in body


def test_windows_of_models_are_shown_and_can_be_typed():
    ui, models, settings = read("ui.js"), read("models.js"), read("settings.js")
    assert 'UNKNOWN_WINDOW = "알 수 없음 — 직접 입력할 수 있습니다"' in ui and "추정 · 내장 힌트" in ui and "사용자 확인" in ui
    assert "windowChip(m.window)" in models
    box = settings[settings.index("function windowsBox("):settings.index("// --- an app connection")]
    assert "모델 한도 직접 입력" in box and "UNKNOWN_WINDOW" in box and "`${backend.id}|${model}`" in box
    assert "context_windows: windows" in settings and "|| windowsDirty()" in settings and "!!windowProblem()" in settings
    assert "window:" not in settings[settings.index("const LENGTH_MAX"):settings.index("const LENGTH_NAMES")]


def test_settings_has_the_length_limit():
    settings = read("settings.js")
    assert '["conversation", "긴 대화",' in settings
    for words in ("길이 제한", "제한 없음", "직접 입력", "답 글자 수 (0은 제한 없음)", "이전 대화 수 (0은 제한 없음)",
                  "원래 대화는 그대로 남습니다"):
        assert words in settings, words
    assert "length: lengthBody(draft.length)" in settings and settings.count("...savedBody()") == 2  # both ways of saving
    assert "|| lengthDirty()" in settings
    assert "회사" not in settings[settings.index("function paintConversation("):settings.index("// --- the direct connection")]


def test_long_text_is_read_in_pieces_and_drawn_in_steps():
    md = read("markdown.js")
    assert "if (value.length > LIMIT) return asIs(value);" not in md
    assert "export function chunkLines(" in md and "export function renderInto(" in md
    assert 'throw new RangeError("table too large")' not in md
    ask = read("ask.js")
    assert "renderInto(box, entry.text, context(cid, entry, pins))" in ask
    ui = read("ui.js")
    assert "ROW_STEP = 500" in ui and "paint(true)" in ui


def run_markdown(tmp_path, body: str):
    if not JSC.exists():
        pytest.skip("no JavaScriptCore on this system")
    script = tmp_path / "t.mjs"
    script.write_text(f"const md = await import({json.dumps(str(STATIC / 'markdown.js'))});\n{body}", encoding="utf-8")
    out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=120, check=True).stdout
    return json.loads(out)


def test_a_long_answer_keeps_its_formatting(tmp_path):
    found = run_markdown(tmp_path, r"""
const section = (n) => `## 제목 ${n}\n\n` + "본문 **굵게** 문장입니다. ".repeat(40) + "\n\n```html\n<p>x</p>\n```\n";
const text = Array.from({ length: 400 }, (_, n) => section(n)).join("\n");
const blocks = md.parse(text);
const big = "| a | b |\n| --- | --- |\n" + "| 1 | 2 |\n".repeat(10001);
const mixed = md.parse("# 위\n\n" + big + "\n# 아래\n\n**굵게**");
const lines = text.split("\n");
const pieces = md.chunkLines(lines);
print(JSON.stringify({
  length: text.length,
  types: [...new Set(blocks.map((b) => b.type))].sort(),
  pre: blocks.filter((b) => b.pre).length,
  headings: blocks.filter((b) => b.type === "heading").length,
  lastIndex: blocks.filter((b) => b.type === "code").pop().index,
  lastLine: blocks[blocks.length - 1].line,
  lastSource: lines[blocks[blocks.length - 1].line - 1],
  pieces: pieces.length,
  joined: pieces.every(([a, b], i) => i === 0 ? a === 0 : a === pieces[i - 1][1]) && pieces[pieces.length - 1][1] === lines.length,
  mixed: mixed.map((b) => b.type + (b.pre ? ":pre" : "")),
}));
""")
    assert found["length"] > 200000 and found["pieces"] >= 2 and found["joined"]
    assert found["types"] == ["code", "heading", "paragraph"] and found["pre"] == 0 and found["headings"] == 400
    assert found["lastIndex"] == 399  # html fences keep the server's numbers across pieces
    assert found["lastSource"] == "```html"  # line numbers count from the top of the whole text
    assert found["mixed"] == ["heading", "paragraph:pre", "heading", "paragraph"]  # only the huge table is kept as typed


def test_korean_counts(tmp_path):
    if not JSC.exists():
        pytest.skip("no JavaScriptCore on this system")
    script = tmp_path / "k.mjs"
    script.write_text(f"""
const ui = await import({json.dumps(str(STATIC / 'ui.js'))});
print(JSON.stringify([12345, 980, 1000000, 1048576, 3400000, 200000, 250000000].map(ui.koreanCount)
  .concat([ui.windowTokens({{ tokens: 1000000 }}), ui.windowSource({{ source: "hint", confidence: "추정" }}),
    ui.windowSource({{ source: "reported", label: "연결이 알려준 값" }})])));
""", encoding="utf-8")
    out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True).stdout
    assert json.loads(out) == ["1.2만", "980", "100만", "104.9만", "340만", "20만", "2.5억", "100만 토큰", "추정 · 내장 힌트",
                               "연결이 알려준 값"]
