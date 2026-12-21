"""The note sidebar (design note chat), read as text: files, copy, the strict-CSP rules, the host hooks and the
wiring in the wiki and question screens. The behaviour itself is in tests/browser/test_notechat_browser.py."""
import re

import pytest

from test_static import call_text, static_files

NEW = ("notechat.js", "noteref.js", "notescope.js")
PRESETS = ["이 노트만", "이 폴더", "이 폴더와 하위", "프로젝트 전체", "직접 선택…"]
BRANDS = ("Claude", "클로드", "Anthropic", "앤트로픽", "OpenAI", "GPT", "Gemini", "Codex", "ChatGPT", "Copilot")


def text(name: str) -> str:
    return static_files()[name]


def test_the_new_files_are_listed_and_the_page_links_the_style_sheet():
    files = static_files()
    assert all(name in files for name in (*NEW, "notechat.css"))
    page = files["index.html"]
    assert '<link rel="stylesheet" href="/static/notechat.css">' in page
    assert page.index("wikiedit.css") < page.index("notechat.css")


@pytest.mark.parametrize("name", ["notechat.js", "noteref.js", "notescope.js"])
def test_no_markup_windows_inline_style_or_storage(name):
    source = text(name)
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "window.open", "localStorage", "sessionStorage",
                   "eval(", "new Function", "srcdoc", ".cssText", 'setAttribute("style"'):
        assert banned not in source, banned
    assert not re.search(r"\bstyle\s*=", source) and not re.search(r"\bstyle:", source) and not re.search(r"[\"']style[\"']", source)
    # sizes only through custom properties
    for use in re.findall(r"\.style\.(\w+)", source):
        assert use == "setProperty", use


def test_the_preferences_go_through_the_app():
    source = text("notechat.js")
    assert 'app.setPref("noteChat"' in source and 'app.pref("noteChat")' in source


@pytest.mark.parametrize("name", [*NEW, "notechat.css"])
def test_copy_has_no_company_word_and_no_brand(name):
    source = text(name)
    assert "회사" not in source
    for brand in BRANDS:
        assert brand not in source, (name, brand)


def test_every_button_has_a_key_and_a_korean_label():
    for name in NEW:
        source = text(name)
        for found in re.finditer(r'h\("button", \{([^{}]*?(?:\{[^{}]*\}[^{}]*?)*)\}', source):
            attrs = found.group(1)
            if 'class: "nc-tab"' in attrs or "role: \"tab\"" in attrs:
                assert "data-key" in attrs
                continue
            assert "data-key" in attrs, (name, attrs[:80])
        for found in re.finditer(r'\bbtn\(("[^"]*"|[^,]+),', source):
            label = found.group(1)
            if label.startswith('"'):
                assert re.search(r"[가-힣]", label), (name, label)
    # every btn() / iconButton() call of these files names a data-key somewhere in the call
    for name in ("notechat.js", "notescope.js"):
        source = text(name)
        for found in re.finditer(r"\bbtn\(", source):
            call = call_text(source, found.end() - 1)
            assert "data-key" in call, (name, call[:80])


def test_the_preset_labels_are_exactly_the_five():
    source = text("notescope.js")
    block = source[source.index("export const PRESETS"):source.index("export const MAX_NOTES")]
    assert re.findall(r'\["(?:note|folder|tree|wiki|custom)", "([^"]+)"\]', block) == PRESETS


def test_the_picker_is_the_scope_dialog_with_a_tree():
    source = text("notescope.js")
    assert 'cls: "scope-dlg"' in source and "openDialog(" in source and "scopeList(" in source and "attach(" in source
    assert 'from "./treefold.js"' in source and "searchBox" in source and "switchControl" in source
    assert "<dialog" not in source and 'createElement("dialog")' not in source
    for words in ("하위 폴더 포함", "프로젝트 전체", "이 노트에서", "연결된 노트", "등록한 자료도 찾아보기", "이름으로 찾기", "적용", "취소"):
        assert words in source, words
    assert 'key: "scope-wiki"' in source
    # the row classes of the existing dialog
    assert "check scope-d" in source and "scope-list" in source and "scope-head" in source and "scope-count" in source


def test_the_summary_line_says_what_is_cut_or_gone():
    source = text("notescope.js")
    for words in ("노트 ", "폴더 ", "약 ", "쪽", "보내는 자료 보기", "일부만 보냄", "삭제된 항목", "빠짐", "검색 색인 없음", "+ 연결된 노트", "+ 데이터"):
        assert words in source, words
    assert "저장 안 된 글 포함" in text("notechat.js")


def test_the_sidebar_has_the_keys_the_buttons_and_the_empty_state():
    source = text("notechat.js")
    for code in ('"KeyC"', '"KeyE"', '"KeyI"'):
        assert code in source
    assert "e.altKey" in source and "e.shiftKey" in source and "isComposing" in source and "229" in source
    for words in ("이 노트에 대해 물어보세요.", "이 노트의 글만 보냅니다. 범위는 아래에서 바꿀 수 있습니다.", "범위 설정", "보낸 자료", "보내는 자료",
                  "노트에 추가", "새 노트로 저장", "이 답으로 노트 고치기 제안", "이 부분에 대해 질문", "새 대화", "대화 목록", "대화 넓게 보기",
                  "요약", "핵심 용어", "빠진 내용은?", "이 노트를 핵심만 요약해줘.", "이 노트의 핵심 용어를 뽑아 한 줄씩 설명해줘.",
                  "이 노트에서 빠졌거나 보완하면 좋을 내용을 알려줘.", "이 부분 설명", "이 부분 요약", "범위 변경", "노트가 바뀌어 그 위치를 찾지 못했습니다.",
                  "설정 열기", "대화 화면에서 열기", "대기 중"):
        assert words in source, words
    assert 'role: "separator"' in source and 'role: "tablist"' in source and 'role: "tab"' in source and "aria-orientation" in source
    assert 'role: "group", "aria-label": "보낼 자료"' in source


def test_the_sidebar_never_writes_a_note_itself():
    source = text("notechat.js")
    assert "host.apply(" in source and "host.askAI(" in source and "wikiai.carryOver(" in source
    assert "/wiki/pages" not in source and "/wiki/drafts" not in source
    assert '/note-chats`, "POST", { path: mine.path, scope: scopeNow() }' in source


def test_the_request_sends_the_note_text_selection_and_stays_under_the_caps():
    source = text("notechat.js")
    assert "body.text = text" in source and "edit.ed.value()" in source and "body.selection = " in source
    assert "MAX_TEXT = 400000" not in source and "저장된 글로 질문합니다." not in source
    assert all(word in source for word in ("전체 교정", "교정 초안 검토", "이어서 하기", "자 중", "예상 호출"))
    assert "MAX_QUESTION = 4000" in source
    for path in ("/note-chats", "/note-chats/preview", "/cancel", "/entries/"):
        assert path in source, path
    assert "note-chats/${encodeURIComponent(cid)}/scope" in text("notescope.js") and "note-chats/scope/summary" in text("notescope.js")


def test_wiki_js_mounts_the_sidebar_once_and_leaves_room_for_it():
    wiki = text("wiki.js")
    assert wiki.count("notechat.mount(") == 1 and 'import * as notechat from "./notechat.js";' in wiki
    assert "notechat.taken()" in wiki and "const chatHost = {" in wiki
    for hook in ("visible:", "page:", "edit:", "unsaved:", "scroll:", "open:", "apply:", "askAI:", "relayout:", "listing:"):
        assert hook in wiki, hook
    assert "applyJob(result, path, { close() {} })" in wiki
    assert "docked = false;" in wiki and 'notechat.toggle("info")' in wiki and "notechat.reset()" in wiki and "notechat.pageChanged()" in wiki
    assert "notechat.openWiki()" in wiki and "위키에 질문" in wiki
    assert wiki.count("notechat.opener()") == 2
    assert "노트 대화 열기 / 입력으로 가기" in wiki and "대화 넓게 보기" in wiki


def test_ask_js_draws_citations_and_offers_the_wiki_scope():
    ask = text("ask.js")
    assert "export function entryView(...args) { return any().entryView(...args); }" in ask
    assert "const entryView = (cid, entry, turn) => entryNode(cid, entry, turn, null);" in ask
    assert "export const MODES = [" in ask
    assert "noteref.decorate(md, entry" in ask and 'import * as noteref from "./noteref.js";' in ask
    assert "위키 범위" in ask and "notescope.open(" in ask and 'import * as notescope from "./notescope.js";' in ask
    assert ask.index("tab.noteScope") < ask.index("tab.scope) {")  # kept in the tab until the conversation exists


def test_a_note_conversation_wears_the_note_icon_in_the_tree_and_the_tabs():
    assert 'node.note ? "doc" : "chat"' in text("explorer.js") and "노트 대화" in text("explorer.js")
    tabs = text("tabs.js")
    assert 'noted ? "doc" : "chat"' in tabs and 'isNote(cid) ? "doc" : "chat"' in tabs and "노트 대화" in tabs


def test_wikiai_can_carry_a_conversation_into_the_assist_dialog():
    assert "export const carryOver = (project, given) =>" in text("wikiai.js")


def test_the_style_sheet_stays_inside_its_own_names_and_hides_on_paper():
    css = text("notechat.css")
    assert "url(" not in css and "@import" not in css
    assert "@media print{.nc,.nc-scrim{display:none!important}}" in css
    assert ".nc-hit{" in css and "prefers-reduced-motion" in css and "forced-colors" in css
    assert ".nc-panel>.wk-info{display:block;position:static" in css
    for selector in re.findall(r"(?:^|\})\s*([^{}@]+)\{", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        for one in selector.split(","):
            one = one.strip()
            if not one or one in ("from", "to", "from,to") or one.endswith("%"):
                continue
            assert re.match(r"(\.nc\b|\.nc-|\.wk-main\[data-nc|:root(\[[a-z-]+(=[a-z]+)?\])+ (\.nc|\.wk-main\[data-nc)|\.ns-|#dlg\.scope-dlg|\.composer-wikiscope|:root\[data-resizing\] (\.nc|\.wk-main)|\.wk-main\[data-nc)", one), one
