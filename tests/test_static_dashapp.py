"""The dashboard's web app cards as shipped (P4): the one running frame stays ask.js's, messages are heard only from the
card's own current frame, nothing runs before an agreement or in edit mode, and the words the design asks for."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "askdb" / "static"
FILES = ("dashapp.js", "dashappmsg.js")
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)


def call_text(source: str, start: int) -> str:
    """The source from the `(` at `start` to its matching `)`."""
    depth = 0
    for at in range(start, len(source)):
        depth += {"(": 1, ")": -1}.get(source[at], 0)
        if not depth:
            return source[start:at + 1]
    return source[start:]


def text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_no_unsafe_markup_no_inline_style_no_storage():
    for name in FILES:
        source = text(name)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc|\.cssText", source), name
        assert not re.search(r"""setAttribute\(\s*["']style|\bstyle\s*:|\.style\.""", source), name
        assert "localStorage" not in source and "sessionStorage" not in source and "window.open" not in source, name
        assert "allow-scripts" not in source and "allow-same-origin" not in source, name
        assert "회사" not in source, name
    css = text("dashapp.css")
    assert "style=" not in css and "url(" not in css and "@import" not in css


def test_the_message_module_is_pure():
    source = text("dashappmsg.js")
    assert "import " not in source and "document" not in source and "window" not in source


def test_frames_of_the_card_are_the_shared_run_frame_or_dead():
    source = text("dashapp.js")
    assert 'import { runFrame, APP_DATA_WARN } from "./ask.js"' in source
    assert "runFrame(ctl.a, `?v=${encodeURIComponent(card.current)}" in source and "&data=1" in source
    assert "title: `웹 앱: ${card.title}`" in source
    frames = [call_text(source, found.start(1)) for found in re.finditer(r'\bh(\()"iframe"', source)]
    assert frames and all('sandbox: ""' in f and 'referrerpolicy: "no-referrer"' in f for f in frames)
    assert source.count('"iframe"') == len(frames)
    assert "crypto.getRandomValues" in source and "accept(frames, e)" in source
    ask = text("ask.js")
    assert "export function runFrame(src, query" in ask and "runFrame(src, `?fit=${id}${data ? \"&data=1\" : \"\"}`" in ask
    assert ask.index("export function runFrame") < ask.index('addEventListener("message"')


def test_the_frame_reports_its_size_for_fit_to_content():
    source = text("dashapp.js")
    assert 'import { fitId, fitReader } from "./appfit.js"' in source
    assert "&fit=${fit}`" in source and "fitId()" in source and "fit: fitReader(fit)" in source
    assert "export const fitHeight = (cardId)" in source and "fitHeights.set(entry.card.card.id, reading.height)" in source
    # a report is believed only from a registered frame's own window, from an opaque origin, before the other messages are looked at
    assert source.index('e.origin === "null"') < source.index("accept(frames, e)") and "e.source !== frame.contentWindow" in source
    assert "appcards.fitHeight(card.id)" in text("board.js")


def test_nothing_runs_before_an_agreement_or_while_editing():
    source = text("dashapp.js")
    assert "이 앱은 대화에서 만들어진 코드입니다. 이 PC에서 격리된 상태로 실행합니다." in source
    assert "네트워크·저장소·페이지 이동은 막혀 있습니다." in source
    assert "편집 중에는 앱을 실행하지 않습니다." in source
    assert "연결한 카드의 표를 앱에 넣기" in source and "표를 넣고 실행" in source and "danger: true" in source
    assert "`${ctl.a}/consent`, \"POST\", { v: ctl.card.current" in source and "`${ctl.a}/consent`, \"DELETE\"" in source
    assert "agreed(ctl) && !held.has(card.id)" in source  # an automatic start needs this PC's agreement to this version
    assert "IntersectionObserver" in source and "visibilitychange" in source
    assert "화면 밖이라 멈췄습니다. 다시 보이면 처음부터 다시 시작합니다(앱 안의 상태는 사라집니다)." in source
    assert "앱이 응답하지 않습니다" in source and "SILENT = 6000" in source and "LINES = 30" in source


def test_the_words_of_the_card_and_its_menu():
    source = text("dashapp.js")
    for words in ("웹 앱 · 꺼짐", "웹 앱 · 격리 실행 중", "멈춤", "▶ 실행", "코드 보기", "큰 창으로", "버전 기록", "데이터 연결…",
                  "이름·설명 고치기", "복제", "AI에게 고치게 하기", "실행 허락 취소", "HTML로 내려받기", "지금 버전",
                  "이 버전으로 되돌리기", "이 버전으로 저장", "저장해도 실행하려면 다시 동의가 필요합니다.", "HTML 붙여넣기",
                  "파일 불러오기", "미리보기 (스크립트 꺼짐)", "앱은 512KB까지입니다.", "앱 화면은 PDF 내보내기에서 들어갑니다", "코드 고치기"):
        assert words in source, words
    for op in ("app.new", "app.version", "app.restore", "app.info", "app.data", "app.copy"):
        assert f'op: "{op}"' in source, op
    assert '"application/octet-stream"' in source and "/dash/app-assets" in source
    assert "/ai/${encodeURIComponent(proposal)}/accept`, \"POST\", { sha: env.page.sha }" in source


def test_the_page_and_the_chat_are_wired():
    board, ask, page, css = text("board.js"), text("ask.js"), text("index.html"), text("dashapp.css")
    assert 'import * as appcards from "./dashapp.js";' in board and board.index("./dashcards.js") < board.index("./dashapp.js")
    assert "export const pinApp" in board and "commit: change, reload: load" in board
    assert 'label: "웹 앱", icon: "window", onSelect: add("app")' in board and "곧 지원" not in board
    assert "spec.menu(card, env())" in board
    assert '{ kind: "html", n: index }, ".preview-bar"' in ask  # the one pin of every object (dash_objects makes the app card)
    assert page.index('href="/static/board.css"') < page.index('href="/static/dashapp.css"')
    assert "@media print" in css and ".dap-stage>iframe" in css and "width:100%;height:100%" in css


PROBE = """
import { accept, unifiedDiff, warningLines, byWord, utf8Bytes, frameId } from %(module)s;
const win = {}, other = {};
const frame = { contentWindow: win };
let current = "f1";
const frames = new Map([[frame, { card: "C", fid: "f1", active: () => current }]]);
const ok = { askdbApp: 1, kind: "error", text: "x".repeat(400) };
const out = {
  good: accept(frames, { source: win, origin: "null", data: ok }),
  tick: accept(frames, { source: win, origin: "null", data: { askdbApp: 1, kind: "tick", text: "" } }),
  wrongSource: accept(frames, { source: other, origin: "null", data: ok }),
  noSource: accept(frames, { source: null, origin: "null", data: ok }),
  wrongOrigin: accept(frames, { source: win, origin: "http://localhost:8000", data: ok }),
  badKind: accept(frames, { source: win, origin: "null", data: { askdbApp: 1, kind: "html", text: "a" } }),
  badText: accept(frames, { source: win, origin: "null", data: { askdbApp: 1, kind: "error", text: 5 } }),
  badMark: accept(frames, { source: win, origin: "null", data: { askdbApp: 2, kind: "error", text: "a" } }),
  notObject: accept(frames, { source: win, origin: "null", data: "error" }),
  array: accept(frames, { source: win, origin: "null", data: [1] }),
};
current = "f2";
out.stale = accept(frames, { source: win, origin: "null", data: ok });
out.diff = unifiedDiff("a\\nb\\nc\\n", "a\\nB\\nc\\n");
out.same = unifiedDiff("a\\n", "a\\n");
out.warn = warningLines({ warnings: [{ code: "x", text: "외부 주소", count: 2 }, { code: "y", text: "폼", count: 1 }, null] });
out.by = [byWord("chat"), byWord("person"), byWord("ai"), byWord("copy"), byWord("?")];
out.bytes = utf8Bytes("a가😀");
out.fid = frameId([0, 255, 16]);
(globalThis.print || console.log)(JSON.stringify(out));
"""


@pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")
def test_messages_are_accepted_only_from_the_current_frame(tmp_path):
    module = STATIC / "dashappmsg.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE % {"module": json.dumps(module.as_uri() if "node" in ENGINE[0] else str(module))}, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    got = json.loads(done.stdout)
    assert got["good"] == {"card": "C", "kind": "error", "text": "x" * 300}
    assert got["tick"]["kind"] == "tick"
    for name in ("wrongSource", "noSource", "wrongOrigin", "badKind", "badText", "badMark", "notObject", "array", "stale"):
        assert got[name] is None, name
    assert got["diff"] == "--- a/app.html\n+++ b/app.html\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"
    assert got["same"] == ""
    assert got["warn"] == ["외부 주소 (2곳)", "폼"]
    assert got["by"] == ["대화", "직접", "AI", "복제", "알 수 없음"]
    assert got["bytes"] == 1 + 3 + 4 and got["fid"] == "00ff10"
