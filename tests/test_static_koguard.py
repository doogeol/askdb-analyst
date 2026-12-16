"""언어 점검 in the page (koguard.js), read as text, and its stream buffer run in JavaScriptCore when there is one.
The server side is askdb/koguard.py: the values and script ranges here must stay those."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from askdb.koguard import HOLD_MS, LANGUAGES, SCRIPT_CLASSES, SENSITIVITIES
from test_static import JSC, SCRIPTS, static_files


def text(name: str) -> str:
    return static_files()[name]


def block(source: str, name: str) -> str:
    """The body of `export const NAME = { ... };` or `const NAME = { ... };`."""
    found = re.search(r"const " + name + r" = \{(.*?)\n?\};", source, re.S)
    assert found, name
    return found.group(1)


def test_it_is_served_and_draws_no_markup():
    kg = text("koguard.js")
    assert "koguard.js" in SCRIPTS
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "localStorage", "window.open", "회사"):
        assert banned not in kg, banned
    for name in ("noticeLine", "reasoningSection", "markStray", "settingsSection", "chatLanguagePicker", "modelHint"):
        assert re.search(r"export (?:async )?function " + name + r"\(", kg), name
    assert "export class StreamGuard" in kg and "feed(chunk, nowMs" in kg and "flush()" in kg
    assert 'from "./ui.js"' in kg and "createTextNode" in kg and "createTreeWalker" in kg


def test_the_choices_are_the_servers():
    kg = text("koguard.js")
    languages = dict(re.findall(r"(\w+): \"([^\"]+)\"", block(kg, "LANGUAGES")))
    sensitivities = dict(re.findall(r"(\w+): \"([^\"]+)\"", block(kg, "SENSITIVITIES")))
    assert tuple(languages) == LANGUAGES and tuple(sensitivities) == SENSITIVITIES
    assert languages == {"ko": "한국어 (기본)", "follow": "질문 언어 따라가기", "any": "제한 없음"}
    assert sensitivities["auto"] == "자동(Qwen 모델은 높음)"
    for words in ("한자 병기 허용", "분석(分析)처럼 괄호 안 한자를 남깁니다", "다시 쓰기 허용",
                  "남은 부분이 많으면 같은 연결로 한 번 더 요청합니다. 모델 호출이 한 번 늘어납니다.",
                  '"/api/koguard", "PUT"', "기본값 따름", "/koguard`"):
        assert words in kg, words


def test_the_script_ranges_mirror_the_server():
    kg = text("koguard.js")
    ranges = dict(re.findall(r"(\w+): \"([^\"]+)\"", block(kg, "SCRIPTS")))
    astral = lambda s: re.sub(r"\\u\{([0-9A-Fa-f]+)\}", lambda m: chr(int(m.group(1), 16)), s)
    assert {name: astral(chars) for name, chars in ranges.items()} == SCRIPT_CLASSES
    for char in "㐀一豈぀゠ｦЀ฀؀ऀ":
        assert char in kg, char


def test_the_model_hint_is_only_behind_a_seen_counter():
    kg = text("koguard.js")
    hint = "한글 외 문자가 자주 섞임"
    assert kg.count(hint) == 1 and "이 모델은 다른 문자를 자주 섞습니다. 다른 모델을 쓰거나 언어 점검의 다시 쓰기를 켜 두세요." in kg
    body = kg[kg.index("export function modelHint("):]
    assert "if (!seen?.often) return null;" in body and body.index("often") < body.index("HINT")
    assert "qwen" not in body.lower()
    models = text("models.js")
    assert 'from "./koguard.js"' in models and "modelHint(`${catalog.backend}|${m.id}`" in models


def test_the_original_is_one_press_away():
    kg = text("koguard.js")
    body = kg[kg.index("export function noticeLine("):kg.index("export function reasoningSection(")]
    for part in ('"원문 보기"', '"aria-expanded"', '"aria-controls"', 'h("pre"', 'translate: "no"', "return null"):
        assert part in body, part
    reasoning = kg[kg.index("export function reasoningSection("):kg.index("const SKIP")]
    assert 'h("details"' in reasoning and '"생각 과정"' in reasoning and "think" in reasoning


def test_stray_marks_skip_code_quotes_and_links():
    kg = text("koguard.js")
    skip = re.search(r'const SKIP = "([^"]+)"', kg).group(1)
    for tag in ("pre", "code", "blockquote", "a", "kbd", "samp", ".kg-stray"):
        assert tag in [s.strip() for s in skip.split(",")], tag
    assert 'class: "kg-stray", title: STRAY_TITLE' in kg and 'h("sup", { "aria-hidden": "true" }, "?")' in kg
    assert '"수정하지 못한 다른 문자"' in kg
    assert ".kg-stray{" in text("chat.css") and ".kg-notice" in text("cite.css")


def test_it_is_wired_into_the_answer_the_panel_settings_and_the_chat_menu():
    basis, ask, settings = text("basis.js"), text("ask.js"), text("settings.js")
    assert 'from "./koguard.js"' in basis and "koguard" in basis
    assert "entry.koguard?.notice" in basis and '"언어 점검", koguardNotice(entry)' in basis
    assert 'import * as koguard from "./koguard.js";' in ask
    assert "koguard.markStray(h(\"div\", { class: \"md\" }" in ask and "entry.koguard?.left > 0" in ask
    assert "koguard.reasoningSection(entry)" in ask and "koguard.chatLanguagePicker(app.state.id, cid, app)" in ask
    assert "secs.answers.el.append(koguardCard(app))" in settings


def test_the_stream_holds_for_600_ms():
    kg = text("koguard.js")
    assert HOLD_MS == 600 and "export const HOLD_MS = 600;" in kg
    assert "/[.!?。！？\\n]/gu" in kg and '"```"' in kg and '"~~~"' in kg
    assert "for the streaming answer path" in kg.lower() or "For the streaming answer path" in kg


def test_the_stream_guard_runs():
    kg = text("koguard.js")
    if not JSC.exists():
        pytest.skip("no JavaScript engine here; the source checks above still ran")
    head = kg[kg.index("const SCRIPTS = {"):kg.index("let app = null;")]
    stream = kg[kg.index("export const HOLD_MS"):kg.index("// --- 설정")].replace("export ", "")
    cases = [
        ["안녕하세요. 반갑습니다"],  # plain Korean passes at once
        ["매출은 ", "增加했다", ". 다음"],  # held until the sentence ends, then marked
        ["값은\u200b 3，5입니다。"],  # junk goes, full-width punctuation in a Hangul line becomes ASCII
        ["```\n中文\n```\n"],  # fenced code passes untouched
    ]
    lines = []
    for chunks in cases:
        lines.append(f"(() => {{ const g = new StreamGuard(); const out = [];"
                     f" for (const c of {json.dumps(chunks)}) out.push(g.feed(c, 0)); out.push(g.flush());"
                     f" print(JSON.stringify(out)); }})();\n")
    # the hold ends after 600 ms without a boundary
    lines.append("(() => { const g = new StreamGuard(); const a = g.feed('결과 增加', 0); const b = g.feed('', 599);"
                 " const c = g.feed('', 600); print(JSON.stringify([a, b, c, g.flush()])); })();\n")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "kg.js"
        path.write_text(head + stream + "\n" + "".join(lines), encoding="utf-8")
        out = subprocess.run([str(JSC), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    got = [json.loads(line) for line in out.splitlines()]
    joined = lambda feeds: "".join(part for feed in feeds for part, _ in feed)
    assert got[0] == [[["안녕하세요. 반갑습니다", "ok"]], []]
    assert got[1][0] == [["매출은 ", "ok"]] and got[1][1] == []
    assert ["增加", "stray"] in got[1][2] and joined(got[1]) == "매출은 增加했다. 다음"
    assert joined(got[2]) == "값은 3, 5입니다." and all(kind == "ok" for feed in got[2] for _, kind in feed)
    assert joined(got[3]) == "```\n中文\n```\n" and all(kind == "ok" for feed in got[3] for _, kind in feed)
    a, b, c, rest = got[4]
    assert a == [] and b == [] and c == [["결과 ", "ok"], ["增加", "stray"]] and rest == []
