"""일반 대화 (plain chat) in the browser, read as text (design-plain-chat): the mode switch, the notice and its
search switch, the @ picks of one message, the marker lines, the 근거 line and the default in the settings.
The behaviour itself is checked in the browser; these keep its wiring from being lost."""
import re

from test_static import static_files


def text(name: str) -> str:
    return static_files()[name]


def body_of(source: str, start: str, end: str) -> str:
    return source[source.index(start):source.index(end, source.index(start))]


def test_the_mode_switch_sits_in_the_control_row():
    ask = text("ask.js")
    assert '"자료 질문"' in ask and '"일반 대화"' in ask
    assert re.search(r"modelBar\.row\.prepend\(clip, photo, extButton\.node, kindButton, scopeButton, pickButton, modeButton, visualButton\)", ask)
    assert '"data-key": "mode"' in ask and '"aria-haspopup": "menu"' in ask
    assert "openMenu(kindButton" in ask and "radio: true" in body_of(ask, "function kindMenu", "async function chooseKind")
    # disabled (not hidden) while the conversation answers: the server refuses the switch then (409 busy)
    assert "답변 중에는 대화 방식을 바꿀 수 없습니다" in body_of(ask, "function paintKind", "function paintPlain")


def test_a_new_conversation_starts_in_the_listings_default_and_keeps_the_choice_in_its_tab():
    ask, app = text("ask.js"), text("app.js")
    assert "default_mode: data.default_mode" in app  # kept from GET {base}/chats
    assert "chats?.default_mode" in ask
    assert "app.tabs.cache(cid).kind = mode" in ask
    submit = body_of(ask, "async function submit(", "function escape(e)")
    assert re.search(r'\{ type: "chat", parent: state\.newParent \?\? null, mode: kind \}', submit)
    assert "delete tab.kind" in submit


def test_an_existing_conversation_patches_its_mode_and_search():
    ask = text("ask.js")
    assert re.search(r'api\(url\(cid\), "PATCH", \{ mode \}\)', ask)
    assert re.search(r'api\(url\(cid\), "PATCH", \{ search: on \}\)', ask)
    # chosen before the conversation existed: stored before the question goes
    submit = body_of(ask, "async function submit(", "function escape(e)")
    assert submit.index('"PATCH", { search })') < submit.index('/ask`, "POST", body')


def test_plain_mode_hides_the_scope_and_says_what_is_sent():
    ask = text("ask.js")
    for words in ("이 대화에는 등록한 자료가 사용되지 않습니다", "필요하면 자료도 찾아보기", "필요하면 등록한 모든 자료를 찾아봅니다",
                  "무엇이든 물어보세요", "질문과 대화 내용만 연결된 모델로 전송됩니다.", "@자료"):
        assert words in ask, words
    assert "scopeButton.hidden = !paintScope() || plain" in ask
    note = body_of(ask, "function paintNote", "function disarmEsc")
    assert "NOTE_PLAIN" in note and "NOTE_SHORT" in note and "conversationOnly()" in note
    assert "const conversationOnly = () => (plainNow() && !looksUp())" in ask
    added = body_of(ask, "// --- 일반 대화: the mode of a conversation", "async function scopeDialog")
    assert "회사" not in added and "회사" not in body_of(text("basis.js"), "PLAIN_NONE", "function tableRow")


def test_picks_go_with_one_message_only():
    ask = text("ask.js")
    dialog = body_of(ask, "async function picksDialog", "function takePick")
    assert "scopeList(categories, sourceNames, picksOf())" in dialog  # the same picker as the scope dialog
    assert "MAX_PICKS" in dialog and "MAX_PICKS = 20" in ask
    submit = body_of(ask, "async function submit(", "function escape(e)")
    assert 'kind === "plain" ? (tab.picks || []) : []' in submit  # never in 자료 질문 (the server refuses them)
    assert "body.picks = picks" in submit
    assert "delete tab.picks" in submit  # cleared after sending
    chips = body_of(ask, "function paintChips", "function paintComposer")
    assert "고른 자료 빼기" in chips and "takePick(id)" in chips


def test_the_thread_draws_the_mode_switches():
    ask = text("ask.js")
    for words in ("여기부터 일반 대화", "여기부터 자료 질문"):
        assert words in ask, words
    lines = body_of(ask, "const switchLine", "async function scopeDialog")
    assert 'role: "separator"' in lines and '"aria-label"' in lines
    assert "node()?.switches" in lines and "items.insertBefore(line, next)" in lines
    entries = body_of(ask, "function paintEntries", "function markCorrected")
    assert entries.count("paintSwitches(chat)") == 2
    assert ".mode-switch" in text("chat.css")


def test_plain_entries_say_so_in_their_meta_and_their_basis():
    ask, basis = text("ask.js"), text("basis.js")
    meta = body_of(ask, "function questionMeta", "function questionBlock")
    assert 'mode === "plain"' in meta and '"일반 대화"' in meta
    assert "mode: entry.mode, lookup: entry.lookup" in ask
    assert "일반 대화 — 자료 없이 답함" in basis and "일반 대화 — 자료를 찾아보고 답함" in basis
    assert re.search(r'export const has = \(entry, parts\) => !!\(entry\.assumptions\?\.length \|\| entry\.clarification \|\| entry\.mode_info\?\.helpers > 0 \|\| entry\.mode === "plain"', basis)


def test_the_head_shows_the_mode():
    ask = text("ask.js")
    head = body_of(ask, "function paintHead", "// --- the scope of a question")
    assert "mode-chip" in head and "kindOf()" in head and "KINDS[talk]" in head


def test_the_settings_choose_the_default_mode():
    settings = text("settings.js")
    assert '"대화"' in settings and '"기본 모드"' in settings
    assert "새 대화를 어떤 방식으로 시작할지 정합니다. 등록한 자료가 하나도 없으면 일반 대화로 시작합니다." in settings
    assert "chat_mode: savedChatMode()" in settings and "draft.chat_mode !== savedChatMode()" in settings
    # every PUT that sends followups sends chat_mode too
    puts = re.findall(r'api\("/api/settings", "PUT",(.*?)\);', settings, re.S)
    # both ways of saving send `savedBody()`, which holds chat_mode beside followups
    assert puts and all("savedBody()" in put for put in puts if "backend" in put)
    assert "chat_mode: draft.chat_mode" in body_of(settings, "const savedBody", "const lengthProblem")
    assert "회사" not in body_of(settings, "function paintAnswers", "// --- the direct connection")


def test_the_touched_files_build_no_markup_and_set_no_inline_style():
    for name in ("ask.js", "basis.js", "settings.js"):
        source = text(name)
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", 'setAttribute("style"', ".cssText"):
            assert banned not in source, (name, banned)
        assert not re.search(r"\bstyle:", source), name
    ask = text("ask.js")
    added = ask[ask.index("// --- 일반 대화: the mode of a conversation"):ask.index("async function scopeDialog")]
    assert ".style" not in added
