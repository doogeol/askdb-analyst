"""The borders change only local display dimensions, leaving the wiki and chat cells intact."""
import pytest

from askdb.config import Project
from doc_workspace import opened
from test_long_tables_browser import chat, data, note, pipe_table
from test_rich_wiki_browser import RICH, click, find, mode, saved, select

pytestmark = pytest.mark.browser


@pytest.fixture
def project(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    return project


def ready(page, host):
    page.wait(find(host) + "?.dataset.displayKey")
    page.wait(find(host + " .tq-col-edge") + " && " + find(host + " .tq-row-edge"), seconds=3)
    page.settle()


def size(page, host):
    return page.evaluate(f"""(() => {{
      const table = {find(host)}.querySelector('table');
      return [table.rows[0].cells[0].offsetWidth, table.rows[0].cells[1].offsetWidth, table.rows[1].offsetHeight];
    }})()""")


def position(page, css, side=None):
    return page.evaluate(f"""(() => {{
      const node = {find(css)};
      node.scrollIntoView({{block:'nearest',inline:'nearest',behavior:'instant'}});
      const r = node.getBoundingClientRect();
      return [{("r.right - 2" if side == "right" else "r.left + r.width/2")},
              {("r.bottom - 2" if side == "bottom" else "r.top + r.height/2")}];
    }})()""")


def drag(page, css, dx, dy, side=None, *, cancel=False, touch=False):
    x, y = position(page, css, side)
    if touch:
        for action, points in [("touchStart", [{"x": x, "y": y}]), ("touchMove", [{"x": x + dx, "y": y + dy}]),
                               ("touchEnd", [])]:
            page.page("Input.dispatchTouchEvent", {"type": action, "touchPoints": points})
    else:
        for action, a, b in [("mousePressed", x, y), ("mouseMoved", x + dx, y + dy), ("mouseReleased", x + dx, y + dy)]:
            if cancel and action == "mouseReleased":
                page.key("Escape", vk=27)
            page.page("Input.dispatchMouseEvent", {"type": action, "x": a, "y": b, "button": "left", "clickCount": 1})
    page.settle()


def test_wiki_border_resize_follows_read_edit_and_resets_without_saving(project):
    path, _ = note(project, pipe_table(rows=4))
    original = path.read_bytes()
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(1660, 960)
        host = ".wk-read-body .tablecard"
        ready(page, host)
        width, other, height = size(page, host)
        drag(page, host + " .tq-col-edge", -65, 0)
        drag(page, host + " tbody .tq-row-edge", 0, 43)
        assert size(page, host) == pytest.approx([width - 65, other, height + 43], abs=2)
        page.evaluate("location.reload()")
        ready(page, host)
        assert size(page, host) == pytest.approx([width - 65, other, height + 43], abs=2)
        mode(page, "block")
        host = ".wk-stage .tablecard"
        ready(page, host)
        assert size(page, host)[::2] == pytest.approx([width - 65, height + 43], abs=2)
        drag(page, host + " tbody td", 44, 0, "right")
        assert size(page, host)[0] == pytest.approx(width - 21, abs=2)
        assert not page.evaluate(find(RICH))
        page.evaluate(find(host) + ".dispatchEvent(new CustomEvent('displayreset'))")
        mode(page, "read")
        ready(page, ".wk-read-body .tablecard")
        assert size(page, ".wk-read-body .tablecard") == [width, other, height]
        assert path.read_bytes() == original


def test_wiki_resize_keeps_cell_edit_separate(project):
    path, body = note(project, pipe_table(rows=4))
    with opened(project, "wiki/drafts/memo.md") as page:
        mode(page, "block")
        host = ".wk-stage .tablecard"
        ready(page, host)
        start = size(page, host)
        drag(page, host + " tbody td:last-child", 0, 36, "bottom")
        assert size(page, host)[2] == start[2] + 36
        click(page, host + " tbody td")
        page.wait(find(RICH) + "?.textContent === '값 1-1'")
        select(page, "값 1-1")
        page.page("Input.insertText", {"text": "새 값"})
        mode(page, "read")
        saved(path, body.replace("값 1-1", "새 값"))


def test_chat_edges_cancel_keyboard_and_independent_double_click(project):
    table = pipe_table(rows=4)
    with chat(project, question="질문\n\n" + table, text="답변\n\n" + table) as page:
        q, a = ".thread .q-table", ".thread .answer .md .tablecard"
        ready(page, q)
        ready(page, a)
        start, answer = size(page, q), size(page, a)
        drag(page, q + " .tq-col-edge", -49, 0, cancel=True)
        assert size(page, q) == start
        page.evaluate(find(q + " .tq-col-edge") + ".focus()")
        page.key("ArrowLeft", vk=37)
        assert size(page, q)[0] < start[0]
        assert size(page, a) == answer
        page.key("Delete", vk=46)
        assert size(page, q) == start
        drag(page, q + " tbody .tq-row-edge", 0, 41)
        assert size(page, q)[2] == start[2] + 41
        x, y = position(page, q + " tbody .tq-row-edge")
        for n in (1, 2):
            for action in ("mousePressed", "mouseReleased"):
                page.page("Input.dispatchMouseEvent", {"type": action, "x": x, "y": y, "button": "left", "clickCount": n})
        page.settle()
        assert size(page, q) == start


def test_visual_table_touch_drag(project):
    plan = {"v": 1, "figures": [{"id": "vp-1234abcd", "kind": "table", "type": "table",
                                 "source": {"from": "sql", "n": 0}, "table": data(5)}]}
    with chat(project, visual_plan=plan) as page:
        page.size(380, 1050, touch=True)
        host = ".thread .answer .vp-tablewrap"
        ready(page, host)
        start = size(page, host)
        drag(page, host + " .tq-col-edge", 57, 0, touch=True)
        assert size(page, host)[0] == pytest.approx(start[0] + 57, abs=2)


def test_card_mode_hides_handles(project):
    with chat(project, text="답변\n\n" + pipe_table(rows=4, cols=12)) as page:
        page.size(380, 800, touch=True)
        cards = ".thread .answer .tq-cards"
        ready(page, cards)
        assert page.evaluate(find(cards + " .tq-col-edge") + ".getClientRects().length") == 0
        assert page.evaluate(find(cards + " .tq-row-edge") + ".getClientRects().length") == 0


def test_resizing_does_not_activate_sort_or_change_spanned_cells(project):
    with chat(project, result=data(8)) as page:
        click(page, ".thread .answer-refs button")
        host = ".thread .basis-outputs .tablecard"
        ready(page, host)
        table = find(host + " table")
        # The same native table API is used when an imported row spans columns.
        page.evaluate(f"""(() => {{
          const t = {table}, r = t.rows[3];
          r.cells[0].colSpan = 2;
          r.deleteCell(1);
          window.sortClicks = 0;
          t.rows[0].cells[0].addEventListener('click', () => window.sortClicks++);
        }})()""")
        original = page.evaluate(table + ".textContent")
        before = size(page, host)
        drag(page, host + " .tq-col-edge", -40, 0)
        assert size(page, host)[0] == pytest.approx(before[0] - 40, abs=1)
        assert page.evaluate("window.sortClicks") == 0
        assert page.evaluate(table + ".rows[3].cells[0].colSpan") == 2
        assert page.evaluate(table + ".textContent") == original
        click(page, host + " thead th")
        assert page.evaluate("window.sortClicks") == 1


@pytest.mark.parametrize("place", ["chat", "wiki"])
def test_last_row_and_column_are_clear_of_outer_grips_and_pin(project, place):
    text = pipe_table(rows=4, cols=2)
    note(project, text)
    ctx = opened(project, "wiki/drafts/memo.md") if place == "wiki" else chat(project, text=text)
    with ctx as page:
        page.size(1570, 950)
        host = ".wk-read-body .tablecard" if place == "wiki" else ".thread .answer .md .tablecard"
        ready(page, host)
        x, y = position(page, host + " tbody td")
        page.page("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        page.wait("document.querySelector('.os-handle[data-axis=e]')?.offsetWidth")
        page.settle()
        for selector, delta in [(" tbody tr:last-child .tq-row-edge", (0, 48)),
                                (" thead th:last-child .tq-col-edge", (-57, 0))]:
            edge = host + selector
            x, y = position(page, edge)
            assert page.evaluate(f"document.elementFromPoint({x}, {y}) === {find(edge)}"), (
                selector, page.evaluate(f"document.elementFromPoint({x},{y})?.className"))
            rect = find(edge) + (".closest('tr').offsetHeight" if delta[1] else ".closest('th').offsetWidth")
            before = page.evaluate(rect)
            drag(page, edge, *delta)
            assert page.evaluate(rect) == pytest.approx(before + sum(delta), abs=2)
            assert not page.evaluate(find(host + " .tablewrap") + ".matches('.os-height,.os-width')")


def test_recent_column_survives_reload_after_many_row_changes(project):
    note(project, pipe_table(rows=18))
    with opened(project, "wiki/drafts/memo.md") as page:
        host = ".wk-read-body .tablecard"
        ready(page, host)
        page.evaluate(f"""(() => {{
          const body = {find(host)};
          for (const row of [...body.querySelectorAll('tbody .tq-row-edge')].slice(0, 16))
            row.dispatchEvent(new KeyboardEvent('keydown', {{key: 'ArrowDown', bubbles: true}}));
        }})()""")
        drag(page, host + " .tq-col-edge", -60, 0)
        width = size(page, host)[0]
        page.evaluate("location.reload()")
        ready(page, host)
        assert size(page, host)[0] == pytest.approx(width, abs=2)
