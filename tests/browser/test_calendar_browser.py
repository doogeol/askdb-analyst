"""Use the actual project UI and API to move a note between the two views."""
import pytest

from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_postit_roundtrip(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "calendar") as page:
        def click(selector):
            target = f"document.querySelector('{selector}')"
            page.wait(target + "?.offsetWidth")
            page.evaluate(target + ".click()")

        page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")
        click("[data-key=cal-year]")
        page.wait("document.querySelectorAll('.cal-month').length === 12")
        click("[data-key=cal-month]")
        page.wait("document.querySelector('.cal-cell')")
        click("[data-key=cal-sticky]")
        page.evaluate("document.querySelector('#dlg [name=title]').value = '메모 확인'")
        click("#dlg [data-paper=mint]")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.cal-item[data-paper=mint] strong')?.textContent === '메모 확인'")
        click("#tabs [data-view=stickies]")
        page.wait("document.querySelector('.sn-card[data-paper=mint]')")
        click(".sn-actions button")
        page.wait("document.querySelector('.sn-card[data-done]')")
        click(".sn-top button")
        page.wait("document.querySelector('.cal-item[data-done]')")
        click(".cal-item")
        page.evaluate("document.querySelector('#dlg [name=start]').value = ''")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.cal-empty') && !document.querySelector('.cal-item')")
        page.size(390, 820, touch=True)
        click("#tabs [data-view=stickies]")
        page.wait("document.querySelector('.sn-card .sn-top span')?.innerText === '날짜 없음'")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.evaluate("document.querySelectorAll('.sn-card').length") == 1


def test_korean_holidays_are_date_labels_not_project_records(tmp_path):
    from askdb import planner

    project = Project(tmp_path / "ws/p")
    project.init()
    planner.change(project, {"title": "교대 근무", "kind": "plan", "start": "2026-12-25", "end": "2026-12-25",
                             "time": "09:30", "status": "todo", "memo": ""})
    with opened(project, "calendar") as page:
        def click(key):
            page.evaluate(f"document.querySelector('[data-key={key}]').click()")

        def choose(day):
            page.evaluate(f"""(() => {{
                const field = document.querySelector('.cal-tools [type=date]');
                field.value = '{day}';
                field.dispatchEvent(new Event('change'));
            }})()""")
            page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")

        page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")
        choose("2026-12-25")
        cell = "document.querySelector('[data-key=cal-date-2026-12-25]')"
        assert page.evaluate(cell + ".querySelector('.cal-holiday')?.textContent") == "성탄절"
        assert "성탄절" in page.evaluate(cell + ".getAttribute('aria-label')")
        assert page.evaluate(cell + ".querySelectorAll('.cal-badge').length") == 1
        assert page.evaluate("document.querySelectorAll('.cal-agenda .cal-item').length") == 1
        assert "교대 근무" in page.evaluate("document.querySelector('.cal-agenda').innerText")
        assert page.evaluate("document.querySelector('.cal-caption span').textContent") == "1건"
        click("cal-week")
        page.wait("document.querySelector('.cal-grid[data-week] .cal-holiday')")
        click("cal-day")
        page.wait("document.querySelector('.cal-body[data-unit=day] .cal-item')")
        assert "성탄절" in page.evaluate("document.querySelector('.cal-agenda').innerText")
        choose("2026-12-24")
        assert not page.evaluate("document.querySelector('.cal-agenda .cal-holiday-note')")
        choose("2027-02-09")
        assert "대체공휴일(설날)" in page.evaluate("document.querySelector('.cal-agenda').innerText")
        assert page.evaluate("document.querySelector('.cal-caption span').textContent") == "0건"
        click("cal-year")
        page.wait("document.querySelector('.cal-month')")
        assert "신정" in page.evaluate("document.querySelector('[data-key=cal-month-1]').getAttribute('aria-label')")
        click("cal-month")
        page.size(390, 844, touch=True)
        page.settle()
        assert page.evaluate("document.querySelector('[data-key=cal-date-2027-02-07] .cal-holiday').innerText") == "설날"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth && [...document.querySelectorAll('.cal-cell')].every(c => c.scrollWidth <= c.clientWidth + 1)")


def test_weekends_are_days_off_across_calendar_views(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "calendar") as page:
        def click(key):
            page.evaluate(f"document.querySelector('[data-key={key}]').click()")
            page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")

        page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")
        page.evaluate("""(() => {
            const field = document.querySelector('.cal-tools [type=date]');
            field.value = '2026-12-26';
            field.dispatchEvent(new Event('change'));
        })()""")
        page.wait("document.querySelector('.cal-status')?.innerText.includes('기간 내')")
        for view in ("month", "week"):
            click("cal-" + view)
            for day in (26, 27):
                cell = f"document.querySelector('[data-key=cal-date-2026-12-{day}]')"
                assert "휴일" in page.evaluate(cell + ".getAttribute('aria-label')")
                assert page.evaluate(cell + ".hasAttribute('data-holiday')")
                assert not page.evaluate(cell + ".querySelector('.cal-holiday')")
            assert not page.evaluate("document.querySelector('[data-key=cal-date-2026-12-24][data-holiday]')")
            assert page.evaluate("""(() => {
                const colors = [...document.querySelectorAll('.cal-dow')].map(c => getComputedStyle(c).color);
                return colors[5] === colors[6] && colors[5] !== colors[4];
            })()""")
            assert "주말 휴일" in page.evaluate("document.querySelector('.cal-holiday-note').innerText")
            assert page.evaluate("document.querySelector('.cal-caption span').textContent") == "0건"
        click("cal-date-2026-12-27")
        click("cal-day")
        assert "주말 휴일" in page.evaluate("document.querySelector('.cal-holiday-note').innerText")
        click("cal-year")
        december = "document.querySelector('[data-key=cal-month-12]')"
        assert page.evaluate(f"[...{december}.querySelectorAll('.cal-mini [data-holiday]')].map(d=>d.textContent)") == [
            "5", "6", "12", "13", "19", "20", "25", "26", "27"]
        assert page.evaluate(december + ".querySelector('.cal-year-holidays').textContent") == "25일 성탄절"
        assert page.evaluate(f"""(() => {{
            const header = {december}.querySelector('.cal-mini').children;
            const color = i => getComputedStyle(header[i]).color;
            return color(4) !== color(5) && color(5) === color(6);
        }})()""")


def test_wiki_schedule_shows_holidays_alongside_the_original_item(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    note = project.wiki / "노트" / "안내.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("# 안내\n\n```kanban\n## 할 일\n- 인수인계 2026-12-25\n```\n", encoding="utf-8")
    with opened(project, "wiki") as page:
        page.wait("document.querySelector('[data-key=wk-schedule]')")
        page.evaluate("document.querySelector('[data-key=wk-schedule]').click()")
        page.wait("document.querySelector('[data-key=ss-from]')")
        page.evaluate("""(() => {
            const field = document.querySelector('[data-key=ss-from]');
            field.value = '2026-12-25';
            field.dispatchEvent(new Event('change'));
        })()""")
        for mode in ("month", "week"):
            page.evaluate(f"document.querySelector('[data-key=ss-view-{mode}]').click()")
            page.wait("document.querySelector('.ss-cell .sc-link')")
            cell = "document.querySelector('.ss-cell .sc-link').closest('.ss-cell')"
            assert page.evaluate(cell + ".querySelector('.ss-holiday')?.textContent") == "성탄절"
            assert page.evaluate(cell + ".querySelector('.sc-link').textContent") == "인수인계"
            for day in (26, 27):
                weekend = f"""document.querySelector('.ss-cell time[datetime="2026-12-{day}"]').closest('.ss-cell')"""
                assert "휴일" in page.evaluate(weekend + ".dataset.holiday || ''")
                assert not page.evaluate(weekend + ".querySelector('.ss-holiday')")
