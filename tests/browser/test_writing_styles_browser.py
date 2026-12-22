"""Every template is reachable, a chat default survives a fresh page, and a note keeps its own selection."""
import json
from urllib.parse import quote

import pytest

from askdb import chats, writing_styles, wiki_fs
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def click(page, key):
    selector = f"document.querySelector('[data-key={key}]')"
    page.wait(selector + "?.offsetWidth")
    page.evaluate(selector + ".click()")


def test_every_template_and_remembered_choice(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "양식", mode="plain")["id"]
    for n, model in enumerate(writing_styles.BUILTIN.values()):
        text = "\n\n".join("## " + word + "\n\n내용" for word in model["sections"]) or "일반 글"
        entry = {"id": f"e{n}", "text": text, "question": model["name"], **writing_styles.annotated(model, text)}
        store.append(cid, entry)
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelectorAll('.entry .writing-used').length === 15")
        click(page, "writing-open")
        page.wait("document.querySelector('#dlg select[name=writing]')")
        assert page.evaluate("document.querySelector('#dlg select[name=writing]').length") == 16
        for model in writing_styles.BUILTIN.values():
            page.evaluate(f"""(() => {{
              const el = document.querySelector('#dlg select[name=writing]');
              el.value = {json.dumps(model["id"])};
              el.dispatchEvent(new Event('change'));
            }})()""")
            preview = page.evaluate("Array.from(document.querySelectorAll('#dlg .writing-outline li strong'), n => n.textContent)")
            assert len(preview) == len(model["sections"])
            assert all(label.endswith(s) for label, s in zip(preview, model["sections"]))
            assert page.evaluate("document.querySelector('#dlg .writing-outline-head span').textContent") == "." + model["export"]
        page.evaluate("document.querySelector('#dlg select[name=writing]').value='paper'")
        page.evaluate("document.querySelector('#dlg select[name=writing]').dispatchEvent(new Event('change'))")
        click(page, "writing-apply")
        page.wait("document.querySelector('[data-key=writing-open]').textContent === '논문'")
        page.size(390, 810, touch=True)
        page.dark(True)
        page.evaluate("location.reload()")
        page.wait("document.querySelector('[data-key=writing-open]')?.textContent === '논문'")
        page.settle()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert writing_styles.resolve(project, cid)["id"] == "paper"


def test_wiki_chosen_default_and_copy(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    path = wiki_fs.new_note(project, "", "메모")
    with opened(project, "wiki/" + quote(path)) as page:
        click(page, "wk-writing-open")
        page.wait("document.querySelector('#dlg select[name=writing]')")
        page.evaluate("document.querySelector('#dlg details').open = true")
        page.evaluate("document.querySelector('#dlg input[name=name]').value = '나의 순서'")
        page.evaluate("document.querySelector('#dlg textarea').value = '질문\\n검토\\n결과'")
        click(page, "writing-save")
        page.wait("document.querySelector('#dlg select[name=writing]').value.startsWith('custom-')")
        click(page, "writing-apply")
        page.wait("document.querySelector('[data-key=wk-writing-open]').textContent === '나의 순서'")
        assert writing_styles.resolve(project, path=path)["name"] == "나의 순서"


def test_export_preview_uses_the_selected_options_and_forgets_unsaved_changes(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "내려받기", mode="plain")["id"]
    text = ("# 운영 보고\n\n## 핵심 요약\n\n첫 응답 시간은 18분에서 11분으로 줄었습니다. "
            "주말 문의는 집계하지 않았습니다.\n\n## 결정\n\n전면 도입은 보류합니다.")
    store.append(cid, {"id": "e1", "text": text, "question": "운영 보고",
                       **writing_styles.annotated(writing_styles.BUILTIN["slides"], text)})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelector('.writing-used button')?.offsetWidth")
        page.evaluate("document.querySelector('.writing-used button').click()")
        frame = "document.querySelector('#dlg .deck-review')"
        stage = "document.querySelector('#dlg .deck-review .deck-stage')"
        page.wait(stage + "?.textContent.includes('11분')")
        assert page.evaluate(frame + ".querySelector('.deck-count').textContent") == "2 / 3"
        assert "주말 문의" in page.evaluate(frame + ".querySelector('details').textContent")
        page.evaluate("document.querySelector('#dlg input[value=dark]').click()")
        page.evaluate("document.querySelector('#dlg input[value=brief]').click()")
        page.wait(stage + "?.classList.contains('lk-dark')")
        for key in ("cover", "notes"):
            click(page, "deck-" + key)
        page.wait(frame + "?.querySelector('.deck-count')?.textContent === '1 / 2'")
        assert page.evaluate(frame + ".querySelector('details') === null")
        page.evaluate(frame + """.querySelector('[aria-label="다음 장"]').click()""")
        page.wait(stage + "?.textContent.includes('보류')")
        page.size(320, 460, touch=True)
        click(page, "deck-large")
        page.settle()
        assert page.evaluate(frame + ".querySelector('[data-key=deck-large]').getAttribute('aria-pressed')") == "true"
        assert page.evaluate("parseFloat(getComputedStyle(document.querySelector('#dlg .slide-title')).fontSize)") >= 20
        assert page.evaluate("document.querySelector('#dlg .dlg-body').scrollWidth <= document.querySelector('#dlg .dlg-body').clientWidth")
        page.evaluate("document.querySelector('#dlg').close()")
        page.wait("!document.querySelector('#dlg').open")
        page.evaluate("document.querySelector('.writing-used button').click()")
        page.wait(stage + "?.classList.contains('lk-light')")
        assert page.evaluate(frame + ".querySelector('.deck-count').textContent") == "2 / 3"


def test_preview_keeps_task_columns_fixed_and_conditions_visible(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "주간 과제", mode="plain")["id"]
    text = ("## 실행 항목\n\n승인이 난 경우에만 진행합니다.\n\n"
            "- 지원팀은 내일까지 결과를 공유합니다.\n"
            "- 현장운영팀은 2027년 1월 12일까지 첫 현장 조사 결과 143건을 분석합니다.\n"
            "- 기획팀은 다음 주까지 개선안을 작성합니다.\n"
            "- 물류팀은 모레까지 안내를 검토합니다.")
    store.append(cid, {"id": "e1", "text": text, "question": "주간 과제",
                       **writing_styles.annotated(writing_styles.BUILTIN["slides"], text)})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelector('.writing-used button')?.offsetWidth")
        page.evaluate("document.querySelector('.writing-used button').click()")
        table = "document.querySelector('#dlg .deck-review table')"
        for team in ("지원팀", "기획팀"):
            page.wait(table + f"?.textContent.includes('{team}')")
            widths = page.evaluate("Array.from(" + table + ".querySelectorAll('th'),"
                                   " c => Math.round(100 * c.offsetWidth / c.closest('table').offsetWidth))")
            assert widths == [22, 32, 46]
            assert "승인이 난 경우에만" in page.evaluate("document.querySelector('#dlg .deck-stage').textContent")
            if team == "지원팀":
                page.evaluate("""document.querySelector('#dlg [aria-label="다음 장"]').click()""")


def test_embedded_slides_respect_the_sql_switch_in_both_previews(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "슬라이드", mode="plain")["id"]
    text = "```slides\n# 안내\n시범\n---\n## 결과\n본문에 남길 안내입니다.\n```"
    store.append(cid, {"id": "e1", "text": text, "question": "시범 자료", "sql": "SELECT 711 AS marker_711"})
    with opened(project, "ask/" + cid) as page:
        trigger = """document.querySelector('.entry .deck-bar button[aria-label*="PPTX"]')"""
        page.wait(trigger + "?.offsetWidth")
        page.evaluate("""localStorage.setItem('askdb.ui', JSON.stringify({advanced: false})); location.reload()""")
        page.wait("performance.getEntriesByType('resource').some(r => r.name.includes('/deck?block=0&sql=0'))")
        page.wait(trigger + "?.offsetWidth")
        page.evaluate(trigger + ".click()")
        page.wait("document.querySelector('#dlg .deck-review .deck-stage')?.textContent.includes('본문에 남길 안내')")
        page.evaluate("""(() => {
          const select = document.querySelector('#dlg .deck-review select');
          select.selectedIndex = 0;
          select.dispatchEvent(new Event('change'));
        })()""")
        notes = page.evaluate("document.querySelector('#dlg .deck-review .deck-note-text').textContent")
        assert "시범 자료" in notes and "marker_711" not in notes


def test_open_export_drops_sql_if_another_window_turns_advanced_off(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "운영", mode="plain")["id"]
    text = "# 월별 문의\n\n## 결과\n평일 문의 420건을 비교했습니다."
    store.append(cid, {"id": "e1", "text": text, "question": "문의 분석", "sql": "SELECT 712 AS marker_712",
                       **writing_styles.annotated(writing_styles.BUILTIN["slides"], text)})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelector('.writing-used button')?.offsetWidth")
        page.evaluate("document.querySelector('.writing-used button').click()")
        note = "document.querySelector('#dlg .deck-review .deck-note-text')"
        page.wait(note)
        page.evaluate("""document.querySelector('#dlg [aria-label="이전 장"]').click()""")
        assert "marker_712" in page.evaluate(note + ".textContent")
        status = "document.querySelector('#dlg .deck-note-status').textContent"
        assert "조회 SQL이 포함됩니다" in page.evaluate(status)
        page.evaluate("""(() => {
          const key = "askdb.ui";
          const next = { ...JSON.parse(localStorage.getItem(key) || "{}"), advanced: false };
          localStorage.setItem(key, JSON.stringify(next));
          dispatchEvent(new StorageEvent("storage", {key, newValue: JSON.stringify(next)}));
        })()""")
        page.wait(note + "?.textContent.includes('문의 분석') && !" + note + ".textContent.includes('marker_712')")
        assert page.evaluate("document.querySelector('#dlg .deck-review .deck-count').textContent") == "1 / 2"
        assert "조회 SQL이 포함됩니다" not in page.evaluate(status)


def test_settings_search_finds_the_sql_and_answer_controls_by_name(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "settings") as page:
        search = "document.querySelector('[data-key=settings-search]')"
        page.wait(search + "?.offsetWidth")
        for label, key in [("고급 기능 표시", "advanced"), ("sql", "advanced"),
                           ("코드 문법 색", "syntax"), ("표 셀에도 자동 표시", "kw-cells"),
                           ("근거 번호 표시", "cite"), ("후속 질문 제안", "followups")]:
            page.evaluate(f"""(() => {{
              const input = {search};
              input.value = {json.dumps(label)};
              input.dispatchEvent(new Event("input"));
            }})()""")
            page.wait(f"document.querySelector('[data-key={key}]')?.offsetWidth")
        assert page.evaluate("document.querySelector('[data-key=advanced]').offsetWidth") == 0
