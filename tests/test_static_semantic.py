"""AI 검색 색인 (의미 검색) in the page, read as text: the 설정 card, the 자료 line and the status-bar pill, the 근거 chips.
The words are the design's; the old confusing ones (다시 시작, 다시 만들기, ...) must not come back."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from askdb import web
from test_static import static_files

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
CHANGED = ("searchsettings.js", "semanticstatus.js", "cite.js")


def text(name: str) -> str:
    return static_files()[name]


def strings(source: str) -> list[str]:
    """The string literals of a script (quotes and template literals)."""
    return re.findall(r'"((?:[^"\\\n]|\\.)*)"|`([^`]*)`', source)


def test_the_card_has_every_action_with_its_sentence():
    card = text("searchsettings.js")
    for label in ("AI 검색 색인(의미 검색)", "업데이트", "새로 만들기", "일시정지", "재개", "중지", "점검", "의미 검색 시험", "검색해 보기",
                  "자동 업데이트", "동기화 직후", "유휴일 때만", "끔", "모델 라이선스 (MIT) 보기", "모델 없음"):
        assert label in card, label
    for sentence in ("바뀐 자료만 처리합니다. 빠르고 안전합니다.",
                     "색인을 처음부터 다시 만듭니다. 모델을 바꿨을 때, 검색이 이상할 때, 색인이 깨졌을 때 쓰세요.",
                     "잠시 멈췄다가 이어서 합니다.",
                     "이번 작업을 끝냅니다. 만든 부분은 남고, 새로 만들기였다면 지금 색인을 그대로 씁니다.",
                     "색인이 문서와 맞는지 확인합니다 (빠진 조각, 남은 벡터, 벡터 길이, 모델).",
                     "동기화가 끝나거나 위키처럼 색인되는 글이 바뀌면 바뀐 조각을 모아 뒤에서 천천히 색인합니다. 질문에 답하는 동안과 배터리 사용 중에는 쉽니다.",
                     "단어가 달라도 뜻이 같은 문장을 찾는지 직접 확인합니다.",
                     "조각 수에 따라 몇 분에서 수십 분", "새로 만들기가 실패하거나 중지되면 아무것도 바뀌지 않습니다.",
                     "새 색인이 다 만들어질 때까지 지금 색인을 그대로 씁니다.", "다 만들어질 때까지 키워드(단어)로만 찾습니다."):
        assert sentence in card, sentence
    # The sentence stands beside the button (a row of its own), never only in a tooltip.
    assert 'h("div", { class: "sem-act" }, button, h("p", { class: "help" }, sentence))' in card
    # The status the server gives, in its own words: used or not, the line, the counts, the usage, the warning, the note.
    for field in ("now.use?.line", "now.line", "updated_at", "마지막 업데이트", "아직 없음", "조각 ${", "색인됨", "오래된", "실패",
                  "now.usage?.line", "now.warning", "now.note", "now.percent", "버전 ${", "차원", "앱에 포함, 오프라인"):
        assert field in card, field
    assert 'confirmDialog({ title: "색인 새로 만들기"' in card  # 새로 만들기 asks first, also from the fix of 점검
    assert 'checked.fix === "rebuild" ? rebuild()' in card and "fix_words" in card


def test_a_poll_changes_numbers_only_and_keeps_the_open_parts():
    card = text("searchsettings.js")
    assert "POLL_MS = 2000" in card and 'ACTIVE.has(now?.phase) && app.state.view === "settings"' in card
    assert "nowShape === shape" in card and "node.textContent = TEXTS[key]()" in card
    # Made once, outside paint(): the licence, the search box and the results survive a poll.
    head = card[:card.index("function paint()")]
    for made in ('const details = h("details"', 'const query = h("input"', "const compareOut", "const verifyOut", "const testOut"):
        assert made in head, made


@pytest.mark.parametrize("name", CHANGED)
def test_the_old_confusing_words_are_gone(name):
    source = text(name)
    for old in ("다시 시작", "다시 만들기", "멈추기", "만드는 중", "의미 검색 자료", "의미 검색 준비"):
        assert old not in source, (name, old)


@pytest.mark.parametrize("name", CHANGED)
def test_no_word_for_the_employer_in_the_new_text(name):
    for parts in strings(text(name)):
        assert "회사" not in "".join(parts), name


def test_the_status_line_and_the_pill_are_wired():
    status, app, sources, settings = text("semanticstatus.js"), text("app.js"), text("sources.js"), text("settings.js")
    assert 'from "./semanticstatus.js"' in app and "semantic.indicator(app)" in app
    assert 'from "./semanticstatus.js"' in sources and "semanticLine(app)" in sources
    assert 'app.openSemanticSettings = () => open("search")' in settings
    assert "/semantic`" in status and "/semantic/update`" in status
    assert "AI 검색 색인: ${status.line} · ${useWords(status)}" in status and "의미 검색 사용 중" in status
    assert "AI 검색 색인 중 ${status.percent || 0}%" in status and 'status?.phase === "running"' in status
    assert 'icon("spark"' in status and 'icon("sync"' not in status and "sem-pill" in status  # not the sync indicator
    assert 'document.visibilityState === "visible"' in status and "TICK_MS = 5000, IDLE_MS = 30000" in status
    # A toast only on the way into a failure, once.
    assert 'before !== undefined && before !== "failed" && status.phase === "failed"' in status
    css = text("models.css")
    assert ".sem-pill" in css and ".by-found" in css and ".cite-how" in css


def test_the_evidence_says_how_each_piece_was_found():
    cite, ask = text("cite.js"), text("ask.js")
    for word in ('["키워드"', '["의미"', '["둘 다"'):
        assert word in cite, word
    assert "item?.found" in cite and 'item?.by === "meaning"' in cite  # an answer of 0.8.4 still shows 의미
    assert "scores.words" in cite and "scores.meaning" in cite
    assert "r.line" in cite and "r.why_text" in cite and "의미 검색은 아직 일부만 반영됨" in cite and "r.partial" in cite
    assert cite.count("retrievalNote(entry), note)") == 2 and "foundChip(item)" in cite
    assert "뜻으로 찾음" not in cite and "MEANING_TITLE" in cite and "citeView.foundChip(s)" in ask


def test_every_address_the_page_calls_is_a_route():
    routes = (Path(web.__file__).parent / "web_vectors.py").read_text(encoding="utf-8")
    card, status = text("searchsettings.js"), text("semanticstatus.js")
    for suffix in ("/update", "/rebuild", "/pause", "/resume", "/stop", "/verify", "/selftest", "/benchmark", "/compare"):
        assert f'base + "{suffix}"' in routes, suffix
        assert f'"{suffix}"' in card or f"/semantic{suffix}" in status, suffix
    assert "/api/settings/semantic/licence" in routes and "/api/settings/semantic/licence" in card



def test_the_card_shows_the_compute_device_and_its_settings():
    card = text("searchsettings.js")
    for label in ('"계산 장치"', '"자동"', '"CPU만"', '"GPU 우선"', '"스레드 수"', '"장치 시험"',
                  '"장치", "초당 조각 수", "일치도", "최대 메모리", "결과"', '"색인 메모리 한도"',
                  "set-semantic-memory", "memory_mb: value", 'memory: () => now.device?.memory_line'):
        assert label in card, label
    for sentence in ("자동은 그래픽 장치가 있고 결과가 CPU와 같을 때만 그래픽 장치를 씁니다. 바꾸면 다음 색인 작업부터 적용됩니다.",
                     "CPU로 계산할 때 쓰는 스레드 수입니다. 자동은 코어 수에 맞춰 화면이 느려지지 않게 하나를 남깁니다.",
                     "CPU와 그래픽 장치로 시험 조각 200개를 계산해 속도와 결과 일치도를 비교합니다 (문서 내용은 쓰지 않습니다).",
                     "자세한 내용은 설명서 ${docs || \"docs/gpu-embeddings.md\"} 를 보세요."):
        assert sentence.replace('\\"', '"') in card, sentence
    for key in ("set-semantic-device-${value}", '"set-semantic-threads"', '"set-semantic-bench"'):
        assert key in card, key
    for field in ("now.device?.line", "now.device?.available_line", "now.device?.rate_line", "now.device?.parity_line",
                  "now.device?.query_line", "d.switched_line", "d.index?.ok === false", "d.cpu_only && d.note", "threads_setting"):
        assert field in card, field
    # PUT {device} / {threads}, POST /benchmark; the toasts say what changed.
    assert '{ device: value }, `계산 장치: ${word}`' in card and "{ threads: value }" in card and "Number(threads.value)" in card
    assert '"/benchmark", "POST", { device: "auto", chunks: 200 }' in card and "busy(benchButton, runBench)" in card
    assert 'errorCallout(error, "장치를 시험하지 못했습니다.")' in card
    # In place on a poll, and a new structure when the device, the provider, a switch or the index changes.
    for key in ("device:", "available:", "rate:", "parity:", "query:"):
        assert key in card[card.index("const TEXTS"):card.index("const text =")], key
    for part in ("now.device.setting", "now.device.provider", "now.device.switched", "now.device.cpu_only", "now.device.index?.ok"):
        assert part in card[card.index("const nowShape"):card.index("if (nowShape === shape")], part
    # Made once, outside paint(): the result, the test button and the select survive a poll.
    head = card[:card.index("function paint()")]
    for made in ('const benchOut = h("div", { class: "sem-out", "aria-live": "polite" })', "const benchButton = btn(",
                 'const threads = h("select"'):
        assert made in head, made
    # Shown only by a server that reports a device, only when the model is there and 의미 검색 is on.
    assert "if (!d) return null;" in card and "on && deviceSection()" in card
    assert ".sem-bench" in text("models.css")


def test_the_card_builds_no_markup_from_strings_and_offers_no_install():
    card = text("searchsettings.js")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", ".style.", "setAttribute(\"style\""):
        assert bad not in card, bad
    for parts in strings(card):
        words = "".join(parts)
        assert "설치하세요" not in words and "다운로드" not in words, words

@pytest.mark.parametrize("name", [*CHANGED, "ask.js", "app.js", "sources.js", "settings.js"])
def test_the_scripts_parse(name, tmp_path):
    if not JSC.exists():
        pytest.skip("no JavaScript engine here")
    script = tmp_path / "check.js"
    script.write_text(f"checkModuleSyntax({json.dumps(text(name))}); print('ok');", encoding="utf-8")
    out = subprocess.run([str(JSC), str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.stdout.strip() == "ok", out.stdout + out.stderr
