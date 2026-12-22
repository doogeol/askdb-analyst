"""딥리서치 in the browser (research.js, research.css), read as text. The behaviour is checked in a browser;
these keep the wiring, the words and the page's rules from being lost."""
import re

from test_static import BANNED, PAGES, SCRIPTS, static_files


def text(name: str) -> str:
    return static_files()[name]


def test_the_files_are_served_and_linked():
    assert "research.js" in SCRIPTS and "research.css" in PAGES
    page = text("index.html")
    assert 'href="/static/research.css"' in page
    assert page.index('href="/static/chat.css"') < page.index('href="/static/research.css"')


def test_no_markup_no_inline_style_no_storage():
    js, css = text("research.js"), text("research.css")
    for banned in BANNED:
        assert banned not in js and banned not in css, banned
    assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty", js)
    assert "localStorage" not in js and "window.open" not in js and 'target: "_blank"' not in js
    assert not re.search(r"document\.createElement\(", js)  # elements only through h()
    for address in re.findall(r"(?:from|import\() *[\"']([^\"']+)[\"']", js):
        assert re.fullmatch(r"\./\w+\.js", address), address
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)  # tokens only
    assert "회사" not in js and "회사" not in css


def test_the_words():
    js = text("research.js")
    for words in ("딥리서치", "조사할 질문을 적어 주세요 (넓고 어려운 질문에 긴 보고서로 답합니다)", "계획", "조사", "점검", "작성",
                  "확인", "완료", "중지", "이어서 하기", "계획 수정", "이 부분만 다시 조사", "건너뛰기", "시작", "답하고 계획 세우기",
                  "범위·기간·기준을 정해 주세요", "하위 질문 추가", "저장", "삭제", "이 조사와 근거 목록을 지웁니다. 되돌릴 수 없습니다.",
                  "다른 곳(명령줄)에서 진행 중입니다", "마지막 활동: ", "초 전", "모델 호출 ", "저장 용량 ", "근거 목록 (",
                  "점검에서 추가", "목차", "출처", "위키로 보내기", "후속 질문", "보고서에 이어서 물어보세요",
                  "보고서 내려받기 (.md)", "딥리서치 설정", "계획 확인 후 시작", "동시에 조사할 수", "모델 호출 한도", "점검 횟수",
                  "실시간 웹 쪽수 한도", "실시간 웹 요청 한도"):
        assert words in js, words
    for label in ("내 자료", "위키", "실시간 웹", "데이터베이스"):
        assert f'"{label}"' in js, label
    for word in ("대기", "조사 중", "완료", "실패", "중지"):
        assert f'"{word}"' in js, word
    assert re.search(r'\["id", "제목", "위치", "종류", "수집 시각", "질문"\]', js)
    assert 'doc: "자료", wiki: "위키", web: "웹", sql: "SQL"' in js


def test_every_address_is_one_of_the_routes():
    js = text("research.js")
    # the two bases: the project's research routes and one investigation
    assert "const base = (project = app.state.id) => `${app.base(project)}/research`;" in js
    assert "const rurl = (rid, project) => `${base(project)}/${encodeURIComponent(rid)}`;" in js
    absolute = set(re.findall(r"[\"'`](/api/[^\"'`]*)[\"'`]", js))
    assert absolute == {"/api/research/settings", "/api/autopilot"}  # 알아서 다하기 (web_autopilot.py)
    # what follows a base: fixed words, or the path given to `act`
    after_base = set(re.findall(r"\$\{base\(\w*\)\}([^`]*)`", js))
    assert after_base <= {"", "/mode", "?chat=${encodeURIComponent(cid)}", "/${encodeURIComponent(rid)}"}, after_base
    after_rid = set(re.findall(r"\$\{rurl\(rid, project\)\}([^`]*)`", js))
    assert after_rid <= {"/ledger", "/wiki", "/report.md", "${path}"}, after_rid
    acts = re.findall(r"\bact\([^,]+, [^,]+, (\"[^\"]*\"|`[^`]*`)", js)
    allowed = {'"/clarify"', '"/plan"', '"/approve"', '"/stop"', '"/continue"', '""',
               "`/questions/${encodeURIComponent(q.id)}/redo`", '"/write-now"'}
    assert acts and set(acts) <= allowed, set(acts) - allowed
    assert {'"/clarify"', '"/plan"', '"/approve"', '"/stop"', '"/continue"'} <= set(acts)
    assert '"/plan", "PUT"' in js and '"", "DELETE"' in js and '/mode`, "PUT"' in js
    assert '"/api/research/settings", "PUT"' in js
    assert "fetch(" not in js.replace("downloadFrom(", "")  # every request goes through app.api (or ui.downloadFrom)


def test_a_quiet_subquestion_does_not_change_the_card_or_offer_recovery_actions():
    js = text("research.js")
    assert '"watch"' in js[js.index("const VOLATILE"):js.index("const latest")]
    assert "view.watch" not in js and "rs-watch" not in js and "_watch:" not in js
    assert "이 하위 질문 건너뛰기" not in js
    assert "조사하지 못했습니다" in js and "view.error" in js and "q.error" in js


def test_links_to_the_web_go_through_the_app():
    js = text("research.js")
    assert "app.openExternal(s.url)" in js and "/^https?:\\/\\//i.test(url)" in js
    assert 'h("a"' not in js


def test_citations_are_made_from_text_nodes():
    js = text("research.js")
    body = js[js.index("function citations("):js.index("async function followUp(")]
    assert "createTreeWalker" in body and "NodeFilter.SHOW_TEXT" in body and "replaceWith(" in body
    assert "/\\[(S\\d+)\\]/g" in body and 'closest("pre, code, button, a")' in body


def test_ask_js_hooks_are_few_and_marked():
    ask = text("ask.js")
    assert 'import * as research from "./research.js";' in ask
    assert re.findall(r"\bresearch\.(\w+)\(", ask) == ["create", "displayText"]  # one set of cards per question view (the instance is `deep`)
    calls = re.findall(r"\bdeep\.(\w+)\(", ask)
    assert sorted(calls) == ["decorate", "on", "paint", "start"], calls
    assert len(re.findall(r"\bresearch\.(?!js)", ask)) <= 8
    assert ask.count("// research.js:") == 6
    submit = ask[ask.index("async function submit(given, once = null) {"):]
    first = "\n".join(submit.split("\n")[1:4])  # the answer stays at its last line as the card is followed (scrollbottom)
    assert first.strip().startswith("if (given === undefined && !once && deep.on() && !plainNow())")
    assert "return deep.start();" in first
    assert "deep = research.create(app, { input, after: pendingBox," in ask and "scopeButton.after(deep.toggle);" in ask
    # A graph can register its restore callback on the decorated section before returning it.
    entry = ask.split("function entryNode(", 1)[1].split("\n}", 1)[0]
    hook = 'deep.decorate(cid, entry, h("section", { class: "entry",'
    assert entry.count(hook) == 1
    if "return " + hook not in entry:
        assert "const section = " + hook in entry
        assert entry.rstrip().endswith("return section;")


def test_the_switch_and_the_polling():
    js = text("research.js")
    assert '"aria-pressed"' in js and "app.tabs.cache(\"new\").research" in js
    assert "const POLL = 1500;" in js and "setTimeout(load, POLL)" in js and "clearTimeout(poller)" in js
    assert "app.loadChat()" in js and "app.chatCreated(cid)" in js and "app.mutateChats(" in js
    assert "MIN_ROWS = 4, MAX_ROWS = 18" in js


def test_the_stylesheet():
    css = text("research.css")
    for selector in (".rs-toggle[aria-pressed=true]", ".rs-card", ".rs-outline", ".rs-cite", ".rs-hit"):
        assert selector in css, selector
    # the 목차 scrolls with the report and never covers its text (bug 0.8.9: it was sticky at the top of the thread)
    assert ".rs-outline{position:static;" in css and "z-index" not in css[css.index(".rs-outline{"):css.index(".rs-outline summary")]
    assert "var(--" in css
