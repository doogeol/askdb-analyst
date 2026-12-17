"""알아서 다하기 (전체 위임) in the browser, read as text: the words in the right files and the page's rules kept.
The behaviour is checked in a browser."""
import re

from test_static import BANNED, static_files

TOUCHED = ("research.js", "ask.js", "wikiai.js", "research.css")
HELP = "전체 위임: 질문과 계획 확인 없이 끝까지 진행합니다. 가정은 보고서에 적힙니다"


def text(name: str) -> str:
    return static_files()[name]


def test_the_touched_files_keep_the_page_rules():
    for name in TOUCHED:
        source = text(name)
        for banned in BANNED:
            if banned == "allow-scripts" and name == "ask.js":
                continue
            assert banned not in source, (name, banned)
        assert "회사" not in source, name
    for name in ("research.js", "wikiai.js"):
        assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty|document\.createElement\(", text(name)), name
    css = text("research.css")
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)


def test_research_has_the_switch_the_setting_and_the_decisions():
    js = text("research.js")
    for words in (HELP, "알아서 다하기", "autoButton", "rs-auto", "자동으로 정한 것 (", "확인할 것",
                  "알아서 다하기 (전체 위임)", "autopilot: auto?.research === true", "view.decisions", "view.open_questions"):
        assert words in js, words
    assert '{ research: !was }' in js and '"PUT", { research: delegate.checked }' in js
    assert '"/api/autopilot"' in js


def test_the_chat_menu_marks_and_the_record():
    js = text("ask.js")
    for words in (HELP, "이번 질문만", "이 대화에서 계속", "알아서 진행 중", "단계 기록", "확인할 것", "· 알아서",
                  "/autopilot/chats", "body.autopilot = true", "entry.autopilot", "autopilotNote("):
        assert words in js, words
    menu = js[js.index("function modeMenu("):js.index("// 일반 대화: the notice line")]
    assert "plainNow()" in menu  # nothing of it in 일반 대화


def test_the_wiki_job_has_the_checkbox_and_the_made_note():
    js = text("wikiai.js")
    for words in ("알아서 다하기", "새 문서는 확인 없이 바로 만듭니다. 기존 문서 고치기는 제안으로 남아 검토를 기다립니다",
                  "새 문서를 만들었습니다", "열기", "단계 기록", "result.made", "autopilot: delegate",
                  '"/api/autopilot"', "pilot?.wiki"):
        assert words in js, words
    jobs = text("aijobs.js")  # the status-bar indicator of the AI jobs says a delegated job at work and a made note
    assert "알아서 진행 중" in jobs and "job.autopilot" in jobs and "result?.made" in jobs
