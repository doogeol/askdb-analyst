"""The 자동 정리 front end, read as text: its routes, its words, the 30 s undo and the places that use it.
The behaviour itself is checked in the browser; these keep its wiring from being lost."""
import re

from test_static import PAGES, SCRIPTS, static_files


def text(name: str) -> str:
    return static_files()[name]


def test_the_files_are_whitelisted_and_loaded():
    assert "autoorg.js" in SCRIPTS and "autoorg.css" in PAGES
    assert '/static/autoorg.css' in text("index.html")
    assert "/* 자동 정리 (autoorg)" in text("autoorg.css")


def test_the_contract_routes_are_called():
    js = text("autoorg.js")
    for route in ("/autoorg", "/run", "/proposal", "/proposal/apply", "/proposal/dismiss", "/undo", "/log", "/marks", "/lock",
                  "/folder", "/cancel", "/settings"):
        assert route in js, route
    assert '"PATCH"' in js and '"POST"' in js


def test_the_words_are_there():
    js = text("autoorg.js")
    for words in ("전부 적용", "선택 적용", "이 제안 무시", "되돌리기", "정리 중", "미분류", "정리하기", "이 폴더 다시 정리", "자리 고정",
                  "정리 제외", "AI가 관리하도록 맡기기", "직접 관리로 바꾸기", "정리 기록", "이 정리 되돌리기", "새 폴더", "구조 정리",
                  "AI가 폴더 구조부터 만들기", "선택한 항목", "정리 안 된 항목", "전체 다시 정리", "규칙만 쓰기 (AI 없이)",
                  "자동 구조 관리", "제목도 정리", "여기로 온 이유",
                  "AI가 만든 폴더 · 이름 바꾸기/옮기기를 하면 직접 관리로 바뀝니다", "나중에 되돌릴 수 있습니다",
                  "정리를 위해 제목과 짧은 발췌(최대 200자)가 AI 연결로 전송됩니다", "첫 답변 후", "노트 저장 후", "동기화 후", "정기 정리",
                  "직접 실행", "구조 만들기", "규칙만"):
        assert words in js, words
    assert "회사" not in js and "회사" not in text("autoorg.css")
    # a tree without a folder backend (대시보드 for now) has no row in 설정 › 정리
    assert "filter(([, info]) => info.available !== false)" in js and "대시보드 폴더가 생기면" not in js


def test_the_undo_toast_lasts_30_seconds_and_has_a_button():
    js = text("autoorg.js")
    assert "UNDO_MS = 30000" in js
    assert re.search(r"toast\([^;]*ms: UNDO_MS, action: \{ label: \"되돌리기\"", js)
    # the same words stay in the sidebar, where the keyboard reaches the button and a screen reader hears it
    assert 'role: "status", "aria-live": "polite"' in js and "ao-undo" in js
    assert "action && btn(action.label" in text("ui.js") and "tabindex" not in re.search(r"export function toast.*?\n}\n", text("ui.js"), re.S).group(0)


def test_the_progress_polls_fast_only_while_it_runs():
    js = text("autoorg.js")
    assert "FAST_MS = 1000" in js and "SLOW_MS = 20000" in js
    assert 'btn("중지"' in js and "/cancel" in js


def test_no_style_attributes_and_no_markup_from_the_server():
    js = text("autoorg.js")
    assert "style" not in js.replace("styles", "")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "localStorage", "window.open"):
        assert banned not in js, banned


def test_the_trees_and_the_settings_use_it():
    for name in ("explorer.js", "wikitree.js", "sources.js"):
        js = text(name)
        assert 'from "./autoorg.js"' in js, name
        assert "ao.attach(" in js and "ao.menu(" in js and "ao.decorate(" in js and "ao.folderItems(" in js, name
    assert 'from "./autoorg.js"' in text("settings.js")
    settings = text("settings.js")
    assert '["organize", "정리"' in settings and "organize.load()" in settings and "openOrganizeSettings" in settings
    assert 'ao.attach(app, "chats"' in text("explorer.js") and 'ao.attach(app, "wiki"' in text("wikitree.js")
    assert 'ao.attach(app, "sources"' in text("sources.js")
    assert "AI로 정리하기" in text("explorer.js") and "AI로 정리하기" in text("wikitree.js")  # the manual action stays
