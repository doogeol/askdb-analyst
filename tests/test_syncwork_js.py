"""static/syncworkmodel.js (the banner states, the pending list, the retry of a held read), run in a bare JavaScript engine,
and what the screens say in text (docs/design-work-during-sync.md)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")


def js(tmp_path, body: str, **given):
    module = STATIC / "syncworkmodel.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as M from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def read(name):
    return (STATIC / name).read_text(encoding="utf-8")


@needs_js
def test_banner_states(tmp_path):
    idle, syncing, swapping, swapped, shown, nothing = js(tmp_path, """
const w = { syncing: false, swapping: false, synced_at: "2026-12-17T09:12:03", swapped_at: null };
out(M.bannerState(w, null));
out(M.bannerState({ ...w, syncing: true }, null, (t) => t.slice(11, 16)));
out(M.bannerState({ ...w, syncing: true, swapping: true }, null));
out(M.bannerState({ ...w, syncing: true, swapped_at: "2026-12-17T09:40:00" }, null));
out(M.bannerState({ ...w, swapped_at: "2026-12-17T09:40:00" }, "2026-12-17T09:40:00"));
out(M.bannerState(null, null));
""")
    assert idle == {"state": "idle", "text": "", "reload": False}
    assert syncing == {"state": "syncing", "text": "동기화 중 · 이전 데이터로 보여 줍니다 (마지막 동기화 09:12)", "reload": False}
    assert swapping == {"state": "swapping", "text": "새 데이터로 바꾸는 중 · 잠시만 기다리세요", "reload": False}
    assert swapped == {"state": "swapped", "text": "새 데이터 적용됨", "reload": True}  # the button says 다시 불러오기
    assert shown["state"] == "idle"  # the page took its data after the swap
    assert nothing["state"] == "idle"


@needs_js
def test_pending_words_status_line_and_rows(tmp_path):
    line0, line_sync, line_idle, rows, chips = js(tmp_path, """
const item = (id, error) => ({ id, kind: "remove_source", label: id + " 제거", source: id, at: "2026-12-17T09:20:11", error: error || null });
out(M.statusLine({ syncing: true, pending: [] }));
out(M.statusLine({ syncing: true, pending: [item("a"), item("b")] }));
out(M.statusLine({ syncing: false, pending: [item("a")] }));
out(M.pendingRows({ pending: [item("a"), item("b", "파일이 열려 있습니다")] }));
out([M.sourceChip({ pending: "sync" }), M.sourceChip({ pending: "remove" }), M.sourceChip({ pending: null }), M.pendingWords(3)]);
""")
    assert line0 is None  # hidden at 0
    assert line_sync == "동기화 중 · 동기화 후 적용 2건"
    assert line_idle == "동기화 후 적용 1건"
    assert rows[0]["actions"] == ["cancel"] and rows[0]["problem"] == ""
    assert rows[1]["actions"] == ["retry", "cancel"] and rows[1]["problem"] == "적용하지 못했습니다: 파일이 열려 있습니다"
    assert chips[0] == {"word": "동기화 대기", "tone": "warn", "cancel": False}
    assert chips[1] == {"word": "동기화 끝난 뒤 삭제", "tone": "warn", "cancel": True}
    assert chips[2] is None and chips[3] == "동기화 후 적용 3건"


@needs_js
def test_removal_choices_and_lookup(tmp_path):
    choices, found, none = js(tmp_path, """
out(M.REMOVE_CHOICES.map((c) => [c.label, c.primary, c.query]));
out(M.removalOf({ pending: [{ id: "x", kind: "delete_file", source: "s" }, { id: "y", kind: "remove_source", source: "s" }] }, "s").id);
out(M.removalOf({ pending: [] }, "s"));
""")
    assert choices == [["동기화 끝난 뒤 삭제", True, ""], ["동기화를 멈추고 지우기", False, "?stop=1"], ["취소", False, None]]
    assert found == "y" and none is None


@needs_js
def test_a_swapping_503_is_asked_again_once_after_retry_after_at_most_five_seconds(tmp_path):
    out = js(tmp_path, """
out([M.retryDecision(503, "swapping", "5", 0), M.retryDecision(503, "swapping", "2", 0), M.retryDecision(503, "swapping", "30", 0),
  M.retryDecision(503, "swapping", null, 0), M.retryDecision(503, "swapping", "5", 1), M.retryDecision(503, "restarting", "5", 0),
  M.retryDecision(409, "swapping", "5", 0)]);
""")[0]
    assert out == [5000, 2000, 5000, 1000, None, None, None]


@needs_js
def test_the_applies_toast_comes_once_in_a_while(tmp_path):
    out = js(tmp_path, """
out([M.appliesToast({ applies: "next_sync" }, 0, 1000), M.appliesToast({ applies: "next_sync" }, 1000, 2000),
  M.appliesToast({ applies: "next_sync" }, 1000, 9000), M.appliesToast({ ok: true }, 0, 1000), M.appliesToast(null, 0, 1000)]);
""")[0]
    assert out == [True, False, True, False, False]


def test_sync_does_not_ask_for_manual_definition_review():
    text = read("sources.js")
    assert 'go("review")' not in text and "기준 확인하기" not in text
    assert "표의 연결 관계와 계산식을 자동으로 확인" in text
    assert "동기화 상세보기" in text


def test_remove_is_not_disabled_while_syncing():
    text = read("sources.js")
    line = next(l for l in text.splitlines() if 'label: "제거"' in l)
    assert "disabled" not in line and "syncing()" not in line
    assert "?stop=1" in read("syncworkmodel.js")
    for word in ("동기화 끝난 뒤 삭제", "동기화를 멈추고 지우기", "동기화 대기"):
        assert word in read("syncworkmodel.js")


def test_adding_a_source_is_never_held_back_by_a_sync():
    text = read("sources.js")
    add = [l for l in text.splitlines() if 'btn("자료 추가"' in l]
    assert add and all("syncing()" not in l for l in add)


def test_the_api_retries_a_swap_hold_and_says_when_a_write_waits():
    text = read("app.js")
    assert "retryDecision(" in text and 'Retry-After' in text
    assert "appliesToast(" in text and "SYNC_WORDS.applied" in text
    assert "저장했습니다 · 다음 동기화에 반영됩니다" in read("syncworkmodel.js")


def test_the_panel_the_status_bar_and_the_views_use_the_one_banner():
    assert "동기화 중에도 질문, 대시보드, 자료 추가를 계속할 수 있습니다." in read("syncworkmodel.js")
    assert "SYNC_WORDS.panel" in read("jobs.js") and "syncwork.pendingList()" in read("jobs.js")
    assert "pendingLine(" in read("app.js") and 'id="sb-after"' in read("index.html")
    for view in ("board.js", "sql.js", "ask.js"):
        assert "syncwork.banner(" in read(view)
    assert "동기화 끝나면 새 자료 자동 동기화" in read("syncworkmodel.js")


def test_no_forbidden_dom_writes_in_the_new_modules():
    for name in ("syncwork.js", "syncworkmodel.js"):
        text = read(name)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|\.style\.|eval\(|new Function", text), name
    assert "회사" not in read("syncwork.js") + read("syncworkmodel.js")


def test_a_result_read_before_the_swap_keeps_its_banner_and_the_views_hear_of_the_swap():
    """Found in the browser pass: the SQL page took the new table list and dropped the banner while its result was
    still from the data of before; and a swap followed at once by a follow-up sync never reached the dashboard."""
    sql = read("sql.js")
    assert 'if (!result || result.error) syncwork.seen("sql");' in sql
    assert 'syncwork.banner("sql", () => execute())' in sql
    app = read("app.js")
    assert "const swapKey = () =>" in app
    assert 'if (state.view === "dash" || state.view === "sql") modules[state.view].paint();' in app
