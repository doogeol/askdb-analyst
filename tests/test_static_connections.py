"""Several AI connections at once, read as text (cards, picker, running line, attribution). The behaviour itself is
checked in the browser; these keep the wiring, the words and the strict rules from being lost."""
import re

from test_static import static_files


def text(name: str) -> str:
    return static_files()[name]


def test_the_new_files_are_whitelisted_linked_and_plain():
    page = text("index.html")
    assert 'href="/static/connections.css"' in page
    js, css = text("connections.js"), text("connections.css")
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", ".style", "cssText", "localStorage"):
        assert banned not in js, banned
    assert not re.search(r"\bstyle\s*[:=]", js)
    assert "회사" not in js and "회사" not in css


def test_the_cards_say_level_reason_and_fix_in_words():
    js = text("connections.js")
    for words in ("용도별 연결", "자동 전환", "기본 연결 따름", "확인하기", "기본으로 지정", "모델 목록", "동시에", "자세히", "순서",
                  "선택 사항입니다. 확인하지 않아도 질문할 수 있습니다."):
        assert words in js, words
    assert "card.level_chip" in js and "card.reason" in js and "card.fix" in js  # the word is always text
    assert 'data-level' in js and "TONE" in js
    for path in ("/api/connections", "/check", "/models", '"PATCH"', '"PUT"', "default: true", "auto_switch", "purposes", "order:"):
        assert path in js, path
    for kind in ("chat", "wiki", "image", "summary", "judge"):
        assert f'"{kind}"' in js
    # off by default, and only to connections already turned on and agreed to
    assert "이미 켜 두고 전송에 동의한 다른 연결" in js


def test_the_chat_section_has_the_number_and_the_env_sentence():
    js, settings = text("connections.js"), text("settings.js")
    assert "동시에 실행할 수" in js and "max_runs" in js and "max_runs_env" in js and "ASKDB_MAX_ASKS" in js
    assert 'min: "1"' in js and "max_runs_most" in js
    assert '["chat", "대화"' in settings and "chatCard(app, secs.chat.card)" in settings


def test_settings_keeps_the_detail_panels_reachable():
    settings = text("settings.js")
    assert 'from "./connections.js"' in settings and "connectionsCard(app, cardsBox, { detail: showDetail," in settings
    assert "slots.more" in settings and "slots.detail" in settings and "paintDetail()" in settings  # the old panels still draw
    assert "connCards.load()" in settings


def test_the_picker_groups_by_connection_only_with_several_on():
    models = text("models.js")
    assert "const multi = () => connections.multi()" in models
    assert "if (multi()) { renderGrouped(); return; }" in models  # one connection: the old list
    assert 'role: "group"' in models and '"aria-labelledby": gid' in models and "levelChip(card)" in models
    assert "지금 쓸 수 없음" in models and "disabled: true" in models and '"aria-disabled": disabled ? "true" : null' in models
    assert "connection: id, model, effort: null" in models and "`${name} · " in models  # 연결 · 모델
    assert "const single = !multi() &&" in models and "const unsupported = !!catalog && !catalog.supported && !multi()" in models
    assert "!multi() && (app.state.status?.ai?.backend" in models  # one connection: hidden exactly as before


def test_the_choice_of_a_connection_is_stored_like_the_model():
    ask = text("ask.js")
    assert "connection: from?.connection ?? null" in ask and '"connection" in tab' in ask
    assert "tab.connection = change.connection" in ask
    assert "{ connection: tab.connection, model: tab.model, effort: tab.effort }" in ask
    assert "이 질문만 다른 연결로…" in ask and "if (once) Object.assign(body, once)" in ask
    assert "submit(undefined, once)" in ask
    # for one question only: nothing is stored in the node or the tab
    shared = ask[ask.index("async function saveTabChoice"):ask.index("async function chooseModel")]
    assert "once" not in shared and '"PATCH", change' in shared
    for js in (ask, text("research.js")):
        assert "await saveTabChoice(project, cid, tab);" in js
        assert "if (once) Object.assign(body, once)" in js


def test_the_running_line_and_the_refusal():
    ask, js, app = text("ask.js"), text("connections.js"), text("app.js")
    assert "대기 ${num(item.position)}번째" in js and "시작 중" in js and "item.position" in js
    assert "connections.queueText(item)" in ask and "steps-conn" in ask
    assert 'composerError.code === "connection_unavailable"' in ask and "connections.refusalNotice" in ask
    for words in ("확인하기", "설정 열기", "다른 연결로 보내기"):
        assert words in js, words
    assert "refusal: reply.refusal" in app  # the 409 body reaches the screen
    assert "요청 한도에 걸려" in js


def test_the_answer_says_which_connection_answered():
    js, ask, basis = text("connections.js"), text("ask.js"), text("basis.js")
    assert "답한 연결: " in js and "자동 전환: " in js and "switched_from" in js
    assert "connections.answeredBy(entry)" in ask and "connections.switchedFrom(entry)" in ask
    assert "answeredBy(entry)" in basis and "switchedFrom(entry)" in basis
    assert "entry.backend" in ask  # an old entry shows what it showed before
