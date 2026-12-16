"""The model picker, the reasoning level and the stop controls, read as text (design-model-picker §2, §3).
The behaviour itself is checked in the browser; these keep its wiring from being lost."""
import re

from test_static import static_files


def text(name: str) -> str:
    return static_files()[name]


def test_the_bar_sits_under_the_composer_box_before_the_hint():
    ask, models = text("ask.js"), text("models.js")
    assert re.search(r"h\(\"div\", \{ class: \"composer\" \}, why, chips, tray, shots, form, models\.bar, hint, note\)", ask)
    assert "composer-bar" in models and 'button("model"' in models and 'button("effort"' in models
    assert 'aria-haspopup": "listbox"' in models and 'role: "option"' in models and '"aria-selected"' in models
    assert "/api/models" in models and "?refresh=1" in models and "목록 새로 고침" in models


def test_the_picker_says_why_it_cannot_help():
    models = text("models.js")
    for words in ("프로젝트 기본값", "연결 확인 중…", "확인됨", "확인 실패", "글로 답하는 방식", "단계는 OpenCode 설정이 알려 준 것입니다",
                  "이 모델은 추론 강도 단계를 알려 주지 않습니다.", "OpenCode가 단계 목록을 알려 주지 않아 고를 수 없습니다.",
                  "기본 모델을 알 수 없어 추론 강도를 고를 수 없습니다. 모델을 고르세요.", "기본 모델", "기본 ·"):
        assert words in models, words
    assert '"aria-disabled", "true"' in models  # not the native `disabled`: the button can be clicked
    assert "SEARCH_FROM = 8" in models and "models.length <= SEARCH_FROM" in models
    assert "claude_api" in models  # nothing is shown for the API connection


def test_the_labels_of_the_levels():
    models = text("models.js")
    labels = dict(re.findall(r"(\w+): \"([^\"]+)\"", re.search(r"EFFORTS = \{(.*?)\}", models, re.S).group(1)))
    assert labels == {"minimal": "최소", "low": "낮음", "medium": "보통", "high": "높음", "xhigh": "매우 높음", "max": "최대"}
    assert "EFFORTS[id] ?? id" in models  # any other level shows as itself
    assert "title: id" in models  # the raw id in the tooltip


def test_the_choice_is_stored_like_the_scope():
    ask = text("ask.js")
    assert re.search(r"api\(url\(cid\), \"PATCH\", change\)", ask)  # model / effort of a real conversation
    assert "tab.model = change.model" in ask and "tab.effort = change.effort" in ask  # not yet made: kept in the tab
    assert re.search(r"/chats/\$\{cid\}`, \"PATCH\", change\)", ask)  # stored before the question goes
    assert ask.index("PATCH\", change)", ask.index("chosen before the conversation existed (or")) < ask.index("/ask`, \"POST\", body")
    assert "effort: entry.effort" not in ask and "entry.effort" in ask and "추론 ${models.effortLabel(entry.effort)}" in ask


def test_a_model_whose_check_failed_offers_another():
    models = text("models.js")
    assert "이 모델은 연결 확인에 실패했습니다" in models and "이 모델로 연결 테스트" in models
    assert "found.failed || retesting" in models  # no notice (no gate) for a model never checked
    assert '"/api/settings/test", "POST", { model }' in models and 'app.api("/api/settings/test")' in models
    assert "await load()" in models  # the tag goes when the proof is there


def test_escape_stops_but_only_when_nothing_else_owns_the_key():
    ask = text("ask.js")
    body = ask[ask.index("function escape(e)"):ask.index("export async function stopChat")]
    for guard in ("e.isComposing", "keyCode === 229", "dialog[open]", 'getElementById("menu").hidden', "models.isOpen()",
                  "selectionStart !== input.selectionEnd", "e.defaultPrevented", 'app.state.view !== "ask"'):
        assert guard in body, guard
    assert "stopChat(cid)" in body and 'document.addEventListener("keydown", escape)' in ask
    assert "Esc 로 중지" in ask
    # the picker closes itself on Esc and keeps the key from reaching the document
    models = text("models.js")
    assert 'e.key === "Escape"' in models and "e.stopPropagation()" in models and "e.isComposing" in models


def test_stop_in_the_tab_strip_and_for_all():
    tabs = text("tabs.js")
    assert 'class: "tb-stop", role: "button", "aria-label": "중지"' in tabs
    assert 'closest(".tb-stop")) stopChat(' in tabs  # without opening the tab
    assert "모두 중지" in tabs and "stopAll()" in tabs and "running.length || 0) < 2" in tabs
    ask = text("ask.js")
    assert "/chats/cancel-all`, \"POST\"" in ask and "done.cancelled" in ask and "개를 중지했습니다" in ask
    assert "/cancel`, \"POST\"" in ask


def test_a_stopped_answer_keeps_what_it_did():
    ask = text("ask.js")
    body = ask[ask.index("function stoppedBlock"):ask.index("function errorBlock")]
    for words in ("답변을 중지했습니다.", "대기 중에 중지했습니다.", "중지 전에 실행한 조회", "entry.seconds", "다시 질문"):
        assert words in body or words in ask, words
    assert "다시 질문" in ask[ask.index("function errorBlock"):ask.index("function errorBlock") + 400]


def test_the_stylesheet_is_listed_and_quiet():
    index, css = text("index.html"), text("models.css")
    assert "/static/models.css" in index
    assert "style=" not in text("models.js")
    for selector in (".mp-btn", ".mp-pop", ".mp-opt", ".tb-stop", ".stopped-queries", ".steps-esc"):
        assert selector in css, selector
    assert "text-overflow:ellipsis" in css  # long model ids are cut, the title has the whole id
