"""The 중계 서버 screens (docs/agent-contract.md, Phase 4), read as text. The behaviour is checked in the browser."""
import re

from askdb import web
from test_static import BANNED, static_files

FILES = ("hub.js", "hub.css")
# Every route the screens use, as it stands in the code, and the contract row that allows it.
CALLS = (('api("/api/hub/mode")', "`GET /api/hub/mode`"), ('"/api/hub/mode", "POST"', "`POST /api/hub/mode`"),
         ('"/api/hub/unlock", "POST"', "`POST /api/hub/unlock`"), ('"/api/hub/lock", "POST"', "`POST /api/hub/lock`"),
         ('"/api/hub/password", "POST"', "`POST /api/hub/password`"), ('call("/api/hub")', "`GET /api/hub`"),
         ('"/api/hub/start", "POST"', "`POST /api/hub/start`"), ('"/api/hub/stop", "POST"', "`POST /api/hub/stop`"),
         ('call("/api/hub/invites")', "`GET /api/hub/invites`"), ('"/api/hub/invites", "POST"', "`POST /api/hub/invites`"),
         ("`/api/hub/invites/${encodeURIComponent(i.id)}`, \"DELETE\"", "`DELETE /api/hub/invites/{id}`"),
         ('call("/api/hub/members")', "`GET /api/hub/members`"),
         ("`/api/hub/members/${encodeURIComponent(id)}/${verb}`", "`POST /api/hub/members/{id}/{approve|reject|block|unblock|remove}`"),
         ('call("/api/hub/usage")', "`GET /api/hub/usage`"), ('"/api/hub/cleanup", "POST"', "`POST /api/hub/cleanup`"),
         ('call("/api/hub/log")', "`GET /api/hub/log`"), ("`/api/hub/log?after=${encodeURIComponent(next)}`", "`?after=`"),
         ('downloadFrom("/api/hub/backup"', "`GET /api/hub/backup`"), ('"/api/hub/restore", "POST", form', "`POST /api/hub/restore`"),
         ('"/api/hub/settings", "PUT"', "`PUT /api/hub/settings`"), ('"/api/hub/data", "DELETE"', "`DELETE /api/hub/data`"))


def read(name: str) -> str:
    return static_files()[name]


def test_the_new_files_cannot_inject_markup_or_style():
    for name in FILES:
        text = read(name)
        for banned in BANNED:
            assert banned not in text, (name, banned)
        assert "회사" not in text and "사내" not in text, name
        assert "localStorage" not in text and "window.open" not in text, name
    script, css = read("hub.js"), read("hub.css")
    assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty|https?://|document\.createElement|console\.", script)
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)


def test_the_menu_row_stands_after_the_agent_and_is_hidden_until_the_mode_is_on():
    page, app = read("index.html"), read("app.js")
    menu = re.search(r'<nav id="tabs".*?</nav>', page, re.S).group(0)
    assert re.findall(r'<a data-view="(\w+)"', menu) == ["ask", "dash", "wiki", "calendar", "stickies", "sources", "agent", "hub", "stats", "settings"]
    assert re.search(r'<a data-view="hub"[^>]*\shidden>', menu)
    assert 'id="i-hub"' in page and 'id="v-hub"' in page and 'data-sec="hub"' in page and 'href="/static/hub.css"' in page
    assert 'if (view === "hub") link.hidden = !state.hub;' in app
    assert 'view === "hub" && !state.hub' in app  # the address of a mode that is off leads to 설정


def test_the_screens_call_only_the_contract():
    script = read("hub.js")
    contract = (web.STATIC.parent.parent / "docs" / "agent-contract.md").read_text(encoding="utf-8")
    for call, row in CALLS:
        assert call in script, call
        assert row in contract, row
    named = set(re.findall(r"[\"'`](/api/[^\"'`$?]*)", script))
    assert named <= {"/api/hub", "/api/hub/mode", "/api/hub/unlock", "/api/hub/lock", "/api/hub/password", "/api/hub/start",
                     "/api/hub/stop", "/api/hub/invites", "/api/hub/invites/", "/api/hub/members", "/api/hub/members/",
                     "/api/hub/usage", "/api/hub/cleanup", "/api/hub/log", "/api/hub/backup", "/api/hub/restore",
                     "/api/hub/settings", "/api/hub/data"}, named


def test_the_default_password_is_written_nowhere_in_the_page():
    for path in web.STATIC.iterdir():
        if path.is_file():
            assert "2541" not in path.read_text(encoding="utf-8"), path.name


def test_password_fields_are_typed_named_and_emptied():
    script = read("hub.js")
    # one maker of password fields, and it sets both
    assert script.count('type: "password"') == 1 and 'h("input", { type: "password", class: "input", id, "data-key": id, autocomplete })' in script
    used = re.findall(r'passwordInput\("[\w-]+", "([\w-]+)"\)', script)
    assert set(used) == {"current-password", "new-password"} and len(used) == script.count("passwordInput(")
    assert 'input.value = ""; return value;' in script
    # every password goes out through take(), in a body; none is put in an address or kept
    assert "password: take(input)" in script and 'form.append("password", take(password))' in script
    assert "take(current), first = take(made), second = take(again)" in script
    assert set(re.findall(r"password\.value(?: = \"\")?", script)) == {"password.value", 'password.value = ""'}
    assert not re.search(r"[?&]\w*=\$\{[^}]*password", script)


def test_a_refused_hub_password_does_not_end_the_session_of_the_app():
    app, script = read("app.js"), read("hub.js")
    assert 'response.status === 401 && reply.code !== "hub_locked" && reply.code !== "bad_password"' in app
    assert "wait: reply.wait" in app and "body instanceof FormData" in app
    assert 'error.code === "hub_locked"' in script and "lockScreen" in script
    assert "IDLE_MS = 30 * 60 * 1000" in script and "setInterval" not in script  # nothing is polled


def test_the_screens_say_what_the_brief_says():
    script, settings = read("hub.js"), read("settings.js")
    for words in ("중계 서버 모드", "중계 서버 비밀번호", "같은 네트워크의 다른 PC", "암호화", "누가 누구와 얼마나",
                  "로그인 항목이나 서비스를 등록하지 않습니다", "끄면 중계 서버가 멈추고 메뉴가 사라집니다. 자료는 남습니다.",
                  "뒤에 다시 시도하세요", "기본 비밀번호를 쓰고 있습니다. 바꿔 주세요", "비밀번호 변경", "잠금 해제", "잠그기",
                  "askdb는 방화벽을 바꾸지 않습니다. 필요하면 직접 실행하세요.", "받을 사람에게만 보내세요", "가입 대기", "확인 숫자",
                  "승인", "거절", "차단 풀기", "내보내기", "보관함 사용량", "지금 정리", "기록", "백업 받기", "복원",
                  "항상 승인 필요", "8자 이상을 권합니다", "중계 서버 자료 삭제"):
        assert words in script, words
    assert "중계 서버 모드" in settings and "hubCard(app, secs.hub.card)" in settings
