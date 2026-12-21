"""The wiki front end has no size cap on a note (wiki_limits): only the safety ceiling and a limit the person sets
in 설정 › 위키. A long note stays usable: it is read and drawn in parts, its outline is drawn a few hundred rows at a
time, and the work done on typing waits longer for a longer text. Display only: the text is never cut."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from askdb import web, wiki_limits

STATIC = web.STATIC
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
WIKI_JS = ("wiki.js", "wikiview.js", "wikimd.js", "wikiedit.js", "wikitable.js", "wikifind.js", "wikiblocks.js", "wikitext.js")


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_the_old_note_caps_are_gone():
    for name in WIKI_JS:
        text = read(name)
        assert "60,000" not in text and "200000" not in text and "200,000" not in text, name
        assert "MAX_CHARS" not in text and "WARN_CHARS" not in text and "TOO_LONG" not in text, name
        assert not re.search(r"\bisBig\b", text), name
    wiki = read("wiki.js")
    # the numbers 60000 left in wiki.js are a retry delay (ms) and the browser's keepalive request size, not a cap
    assert re.findall(r"\b60000\b", wiki) == ["60000", "60000"]
    assert "const OFFLINE_RETRY = [3000, 6000, 12000, 30000, 60000];" in wiki and "const KEEPALIVE_MAX = 60000;" in wiki
    # a page of any size may be edited
    assert 'const canEdit = (found) => found.kind !== "index" && found.status !== "rejected";' in wiki
    # the table grid reads a paste of up to 60000 characters as cells; a longer paste goes in as text, never cut
    assert "const MAX_PASTE = 60000;" in read("wikitable.js")


def test_a_personal_limit_shows_in_the_count_and_refuses_with_words_pointing_to_settings():
    wiki = read("wiki.js")
    assert "data?.limits?.edit" in wiki
    assert "`${num(value.length)} / ${num(limit)}자`" in wiki
    refusal = wiki[wiki.index("function refusal(text)"):]
    refusal = refusal[:refusal.index("\n}\n")]
    assert "sizeLimit()" in refusal and "overLimit(text.length, limit)" in refusal and "ceiling()" in refusal
    assert "설정 › 위키에서 제한을 바꾸거나 노트를 나누세요." in wiki
    assert wiki_limits.CEILING == 100_000_000 and "const CEILING = 100_000_000;" in wiki
    # the server's 413 words are shown as they are; only the short state word is its own
    refused = wiki[wiki.index("function notSaved(edit, error, text)"):]
    refused = refused[:refused.index("\n}\n")]
    assert 'big = error.code === "too_large"' in refused and "const why = gone ? GONE : error.message;" in refused
    assert 'short: big ? "크기 제한을 넘었습니다" : why' in refused
    # a changed limit is used at once, and a text refused for its size is tried again
    assert "app.wikiLimitChanged = (limit) =>" in wiki and "app.wikiLimitChanged?.(now.limit);" in read("wikisettings.js")


def test_settings_have_the_note_size_card():
    settings, card = read("settings.js"), read("wikisettings.js")
    assert '["wiki", "위키", ' in settings and 'import { wikiCard } from "./wikisettings.js";' in settings
    assert "wikiSize = wikiCard(app, secs.wiki.card);" in settings and "wikiSize.load();" in settings
    for words in ("노트 크기 제한", "제한 없음", "직접 입력", "글자 수", "저장", "안전을 위해 노트 하나는 ${megabytes(now.ceiling)}까지 저장합니다."):
        assert words in card, words
    assert 'const SETTINGS = "/api/settings/wiki";' in card and 'app.api(SETTINGS, "PUT", { limit })' in card
    assert f"export const MIN_LIMIT = {wiki_limits.MIN_LIMIT};" in card
    assert 'min: String(MIN_LIMIT)' in card and 'type: "radio"' in card
    assert "회사" not in card


def test_long_notes_are_drawn_in_parts_with_more():
    view, wiki = read("wikiview.js"), read("wiki.js")
    assert "export function partsOf(text)" in view and "export function grow(root, parts, draw" in view
    assert "더 보기 (남은 글 ${num(left)}자)" in view and "requestIdleCallback" in view
    assert "function renderParts(parts, text, refs, extra, rel, ctxOf)" in wiki
    assert "pageText(shown, found.title, found.sources || [], true)" in wiki   # 읽기 grows
    assert "renderEditing(edit, value, true)" in wiki                            # the preview grows
    # the block view needs every block: a text past what markdown.js reads at once opens as source
    assert "const tooBigToDraw = (text, path = page?.path) => noBlocks(path) || text.length > WHOLE" in wiki   # and an `.mdx` note has no blocks
    assert 'if (view === "block" && tooBigToDraw(text ?? body)) view = "edit";' in wiki
    # tables of later parts get their window links, counted as tablesOf counts them
    assert "onGrown(root, () => tableLinks(root, options))" in wiki
    assert "for (const one of partsOf(source))" in read("wikitext.js")


def test_the_outline_is_drawn_a_few_hundred_rows_at_a_time():
    view = read("wikiview.js")
    assert "const OUTLINE_SHOWN = 300;" in view and "items.slice(0, outlineShown)" in view
    assert "더 보기 (제목 ${num(left)}개 더)" in view
    assert "Math.min(...items.map(" not in view   # a long list would overflow the stack


def test_typing_work_waits_longer_for_longer_text():
    wiki, view, edit = read("wiki.js"), read("wikiview.js"), read("wikiedit.js")
    assert "const countDelay = (n) =>" in wiki and "edit.timers.count = setTimeout(" in wiki
    assert "Math.max(400, 2 * countDelay(value.length))" in wiki
    assert "Math.min(3000, Math.max(400, Math.round(text.length / 10_000)))" in view
    assert "length: () => head.length + (box.textLength ?? box.value.length) + tail.length" in edit
    # keepalive and the draft never stringify or send a long text twice
    assert "const keepable = (record, text) => text.length <= KEEPALIVE_MAX &&" in wiki
    assert "new Blob([JSON.stringify(request)])" not in wiki
    assert "edit.drafted === text" in wiki


def run_js(script: str) -> list:
    if not JSC.exists():
        pytest.skip("no JavaScript engine here; the source checks still ran")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run.js"
        path.write_text(script, encoding="utf-8")
        out = subprocess.run([str(JSC), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=120, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


def parts_source() -> str:
    view = read("wikiview.js")
    start, end = view.index("export const WHOLE"), view.index("const growers = new WeakMap();")
    return view[start:end].replace("export ", "")


def test_parts_keep_every_character_and_line_and_never_cut_a_fence():
    script = parts_source() + r"""
const para = (i) => `## 제목 ${i}\n\n문단 ${i} ` + "가나다라마바사 ".repeat(40) + "\n\n";
const fence = "```\n" + "코드 줄\n\n".repeat(30000) + "```\n\n";
let text = "";
for (let i = 0; i < 3000; i++) text += para(i) + (i === 1500 ? fence : "");
const parts = partsOf(text);
const joined = parts.map((p) => p.text).join("\n");
let linesOk = true;
for (const p of parts) {
  const before = text.slice(0, text.indexOf(p.text)).split("\n").length - 1;
  if (before !== p.line) linesOk = false;
}
const fenceOpen = (s) => (s.match(/^ {0,3}```/gm) || []).length % 2 === 0;
print(JSON.stringify([joined === text, linesOk, parts.length > 5, parts.every((p) => fenceOpen(p.text)),
  partsOf("짧은 글").length === 1]));
const outline = textOutline(text);
print(JSON.stringify([outline.length, outline[0], outline[2999].line === text.split("\n").findIndex((l) => l === "## 제목 2999") + 1]));
"""
    first, second = run_js(script)
    assert first == [True, True, True, True, True]
    assert second[0] == 3000 and second[1] == {"level": 2, "text": "제목 0", "line": 1} and second[2] is True


def test_parts_of_50_mb_take_well_under_a_second():
    script = parts_source() + r"""
const block = "# 제목\n\n" + ("한 줄의 글입니다. ".repeat(20) + "\n").repeat(20) + "\n";
let text = block.repeat(Math.ceil(50_000_000 / block.length));
const t0 = Date.now();
const parts = partsOf(text);
const t1 = Date.now();
const outline = textOutline(text);
const t2 = Date.now();
print(JSON.stringify([text.length >= 50_000_000, parts.map((p) => p.text).join("\n") === text, t1 - t0, t2 - t1,
  Math.max(...parts.map((p) => p.text.length)) < 200_000, outline.length]));
"""
    [(whole, same, split_ms, outline_ms, small, headings)] = run_js(script)
    assert whole and same and small and headings > 1000
    assert split_ms < 3000 and outline_ms < 5000, (split_ms, outline_ms)


def test_the_typing_diff_is_the_same_with_the_selection_hint():
    edit = read("wikiedit.js")
    start = edit.index("const isHigh")
    body = edit[start:edit.index("export function createCore")]
    script = body + r"""
const cases = [];
const big = "가".repeat(300000) + "끝";
const tries = [["abc", "abXc", 2, 1], [big, big.slice(0, 1000) + "새" + big.slice(1000), 1000, big.length - 1000],
  [big, big.slice(0, 5000) + big.slice(5001), 5001, big.length - 5001], ["aaaa", "aaaaa", 2, 2],
  [big, big.slice(0, 2000) + "x" + big.slice(2000), 9000, 7]];   // a wrong hint costs time only
for (const [a, b, near, kept] of tries) {
  const plain = diff(a, b), hinted = diff(a, b, near, kept);
  cases.push(plain.at === hinted.at && plain.del === hinted.del && plain.ins === hinted.ins);
}
print(JSON.stringify(cases));
"""
    [result] = run_js(script)
    assert result == [True] * 5
