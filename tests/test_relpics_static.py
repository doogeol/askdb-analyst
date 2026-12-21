"""Static checks of 관련 그림 · 표 under an answer (relpics.js, relpicskeys.js, relpics.css), and the pure parts (the keys
of the large view, the copied text) run in a JavaScript engine where there is one."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import BANNED, call_text, static_files

JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
MODULES = ("relpics.js", "relpicskeys.js")


def test_no_markup_no_inline_style_no_window_no_storage():
    read = static_files()
    for name in MODULES:
        text = read[name]
        for banned in BANNED:
            assert banned not in text, (name, banned)
        assert not re.search(r"\bstyle\s*[:=]|\.style\b|[\"']style[\"']|cssText|setProperty\(", text), name
        assert "window.open" not in text and "localStorage" not in text, name
        assert "회사" not in text, name
        for address in re.findall(r"(?:from|import\() *[\"']([^\"']+)[\"']", text):
            assert re.fullmatch(r"\./\w+\.js", address), (name, address)
    assert not re.search(r"^\s*import\b|\bdocument\.", read["relpicskeys.js"], re.M)  # runs without a page
    css = read["relpics.css"]
    assert "@import" not in css and "url(" not in css and "회사" not in css
    assert "prefers-reduced-motion" in css and ":focus-visible" in css
    assert "auto-fill" in css  # the grid follows the width of the answer column
    for width in ("480px", "767px", "400px"):
        assert width in css, width


def test_the_words_are_there():
    text = static_files()["relpics.js"] + static_files()["relpicskeys.js"]
    for words in ("관련 그림 · 표", "근거와 같은 쪽", "설명과 일치", "모델이 언급", "민감 자료", "더 보기", "표 열기",
                  "작은 그림 없음", "원본을 보관하지 않아 작은 그림만 있습니다.", "원본 보기", "원본 문서 열기", "경로 복사",
                  "이 그림 읽기", "대시보드에 고정", "위키에 넣기", "모두 대시보드에 고정", "모두 위키에 넣기", "[그림: "):
        assert words in text, words
    assert re.search(r"관련 그림 \$\{[^}]+\}개를 찾았습니다", text)
    assert re.search(r"더 보기 \(\$\{[^}]+\}\)", text)


def test_the_original_is_fetched_only_from_the_large_view():
    text = static_files()["relpics.js"]
    assert text.count("/original") == 1
    viewer = text[text.index("export function openViewer("):text.index("// --- a 대시보드 card")]
    assert "/original" in viewer
    loader = viewer[viewer.index("function loadOriginal("):]
    assert "/original" in loader[:loader.index("\n  }\n")]
    assert 'btn("원본 보기", (e) => loadOriginal(e.currentTarget)' in viewer and "one.original &&" in viewer


def test_thumbnails_load_near_the_screen_and_for_paper():
    text = static_files()["relpics.js"]
    assert "new IntersectionObserver(" in text and "rootMargin" in text
    assert 'addEventListener("beforeprint"' in text
    # no jump: the frame has a shape, the picture its size; no inline style anywhere
    assert "aspect-ratio" in static_files()["relpics.css"] and "width: String(w), height: String(high)" in text
    # pictures in the text: a tree walk of text nodes, never inside code
    assert "document.createTreeWalker(" in text and 'closest("code, pre")' in text


def test_picture_reading_goes_through_the_consent():
    text = static_files()["relpics.js"]
    assert 'import { consentDialog } from "./imgread.js";' in text
    part = text[text.index("async function readPicture("):text.index("function openDocument(")]
    assert "status.support?.ok" in part and "status.support?.reason" in part
    assert part.index("consentDialog(") < part.index('"PUT"') < part.index("/again") < part.index("/reading/now")
    assert "shas: [item.sha]" in part
    assert "agree: true, connection: status.support.connection" in part


def test_the_hooks_are_one_line_each():
    read = static_files()
    ask, cards, page = read["ask.js"], read["dashcards.js"], read["index.html"]
    assert 'import * as relpics from "./relpics.js"; // relpics' in ask
    assert "relpics.inline(md, app, cid, entry, entryUrl); // relpics" in ask
    assert "relpics.strip(app, cid, entry, entryUrl), // relpics" in ask
    assert "copyText(keywords.strip(relpics.plainText(entry))" in ask
    assert 'import * as relpics from "./relpics.js";' in cards
    assert 'register("pictures"' in cards and "body: (card, { app }) => relpics.boardBody(app, card)," in cards
    assert page.index('href="/static/board.css"') < page.index('href="/static/relpics.css"')
    for name in ("strip", "inline", "openViewer", "boardBody"):
        assert re.search(rf"export function {name}\(", read["relpics.js"]), name
    assert "export { plainText, viewerKey };" in read["relpics.js"]


def test_every_button_has_a_stable_key():
    text = static_files()["relpics.js"]
    calls = [m.start(1) for m in re.finditer(r"\bbtn(\()", text)] + [m.start(1) for m in re.finditer(r'\bh(\()\s*"(?:button|select)"', text)]
    assert len(calls) > 10
    for start in calls:
        assert '"data-key"' in call_text(text, start), call_text(text, start)[:120]


def run(script: str, tmp_path: Path):
    keys = web.STATIC / "relpicskeys.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(f"import {{ viewerKey, plainText }} from {json.dumps(keys.as_uri() if 'node' in ENGINE[0] else str(keys))};\n"
                     "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + script, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_viewer_keys(tmp_path):
    got = run("""
const s = { index: 1, count: 3, zoom: 1, x: 0, y: 0 };
out(viewerKey(s, "ArrowRight"));
out(viewerKey({ ...s, index: 2 }, "ArrowRight"));
out(viewerKey({ ...s, index: 0 }, "ArrowLeft"));
out(viewerKey(s, "+"));
out(viewerKey({ ...s, zoom: 2 }, "ArrowRight"));
out(viewerKey({ ...s, zoom: 2, x: 40 }, "ArrowLeft"));
out(viewerKey({ ...s, zoom: 2 }, "ArrowDown"));
out(viewerKey({ ...s, zoom: 1.25, x: 30, y: 10 }, "-"));
out(viewerKey(s, "-"));
out(viewerKey({ ...s, zoom: 6 }, "="));
out(viewerKey({ ...s, zoom: 5 }, "+"));
out(viewerKey({ ...s, zoom: 3, x: 5, y: 5 }, "0"));
out(viewerKey({ ...s, zoom: 3 }, "Home"));
out(viewerKey(s, "End"));
out(viewerKey(s, "Escape"));
out(viewerKey(s, "q"));
out(viewerKey(s, "ArrowUp"));
""", tmp_path)
    st = lambda **kw: {"index": 1, "count": 3, "zoom": 1, "x": 0, "y": 0, **kw}
    assert got[0] == {"state": st(index=2), "action": "render"}
    assert got[1] == {"state": st(index=2), "action": "none"}  # no wrap at the end
    assert got[2] == {"state": st(index=0), "action": "none"}  # nor at the start
    assert got[3] == {"state": st(zoom=1.25), "action": "render"}
    assert got[4] == {"state": st(zoom=2, x=40), "action": "render"}  # zoomed: arrows pan
    assert got[5] == {"state": st(zoom=2, x=0), "action": "render"}
    assert got[6] == {"state": st(zoom=2, y=40), "action": "render"}
    assert got[7] == {"state": st(), "action": "render"}  # back to 1: pan reset
    assert got[8]["action"] == "none" and got[8]["state"]["zoom"] == 1
    assert got[9] == {"state": st(zoom=6), "action": "none"}  # at most 6
    assert got[10] == {"state": st(zoom=6), "action": "render"}
    assert got[11] == {"state": st(), "action": "render"}
    assert got[12] == {"state": st(index=0), "action": "render"}  # another picture starts at zoom 1
    assert got[13] == {"state": st(index=2), "action": "render"}
    assert got[14]["action"] == "close"
    assert got[15]["action"] == "none" and got[16]["action"] == "none"


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_plain_text(tmp_path):
    got = run("""
const entry = { text: "앞 {{img:0a1b2c3d4e}} 가운데 {{img:ffffffffff}} 끝 {{ img : #0A1B2C3D4E }} {{img:t0a1b2c3d4e}}",
  related: [{ id: "0a1b2c3d4e", kind: "image", caption: "블록도", alt: "문서 a.pdf의 그림" },
            { id: "t0a1b2c3d4e", kind: "table", caption: "표" },
            { id: "1111111111", kind: "image", caption: "", alt: "대체 글", doc: { name: "b.pdf" } }] };
out(plainText(entry));
out(plainText({ text: "그대로 {{img:1111111111}}", related: entry.related }));
out(plainText({ text: "없음 {{img:abc}}" }));
out(plainText({}));
""", tmp_path)
    assert got[0] == "앞 [그림: 블록도] 가운데  끝 [그림: 블록도] "  # a table id is not a picture: taken out
    assert got[1] == "그대로 [그림: 대체 글]"
    assert got[2] == "없음 "
    assert got[3] == ""
