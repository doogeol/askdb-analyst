"""Long tables scroll with their wiki page or conversation; wide tables still pan sideways."""
import pytest

from askdb import chats, wiki
from askdb.config import Project
from doc_workspace import opened
from test_rich_wiki_browser import RICH, click, find, mode, saved, select

pytestmark = pytest.mark.browser


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws/p")
    p.init()
    return p


def pipe_table(rows=42, cols=2):
    def row(cells):
        return "| " + " | ".join(cells) + " |"

    return "\n".join([row(f"항목 {i}" for i in range(1, cols + 1)), row(["---"] * cols)] + [
        row(f"값 {r}-{c}" for c in range(1, cols + 1)) for r in range(1, rows + 1)
    ])


def note(project, table):
    path = project.wiki / "drafts/memo.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"# 보고\n\n{table}\n\n마지막 문단\n"
    path.write_text(wiki.dump_front({"title": "보고"}) + body, encoding="utf-8")
    return path, body


def expanded(page, css, count=42):
    wrap = find(css)
    page.wait(f"{wrap}?.offsetWidth")
    page.settle()
    rows, height, hidden = page.evaluate(f"""(() => {{
      const box = {wrap}, rows = box.querySelector('tbody').rows;
      return [rows.length, box.clientHeight, box.scrollHeight - box.clientHeight];
    }})()""")
    assert rows == count, css
    assert height > 600 and hidden <= 1, (css, height, hidden)


def test_wiki_read_edit_and_split_share_the_page_scroll(project):
    path, body = note(project, pipe_table())
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(1660, 960)
        page.wait("document.querySelector('.wk-read-body .tablewrap[data-qa]')")
        expanded(page, ".wk-read-body .tablewrap")
        page.evaluate("document.querySelector('.wk-read-body tbody').rows[17].scrollIntoView({block:'start',behavior:'instant'})")
        page.settle()
        assert page.evaluate("""(() => {
          const page = document.querySelector('.wk-scroll'), top = page.getBoundingClientRect().top;
          const header = page.querySelector('th').getBoundingClientRect().top;
          return page.scrollTop > 300 && header >= top - 1 && header <= top + parseFloat(getComputedStyle(page).paddingTop) + 1;
        })()""")
        mode(page, "block")
        expanded(page, ".wk-stage .tablewrap")
        click(page, ".wk-stage tbody tr:last-child td:last-child")
        page.wait(find(RICH) + "?.textContent === '값 42-2'")
        select(page, "값 42-2")
        page.page("Input.insertText", {"text": "갱신"})
        page.wait(find(RICH) + "?.textContent === '갱신'")
        mode(page, "split")
        expanded(page, ".wk-preview .tablewrap")
        mode(page, "read")
        saved(path, body.replace("값 42-2", "갱신"))
        page.wait("document.querySelector('.wk-read-body tbody tr:last-child td:last-child')?.textContent === '갱신'")


def test_wiki_narrow_cards_and_horizontal_table(project):
    note(project, pipe_table(cols=12))
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(380, 800, touch=True)
        page.wait("document.querySelector('.wk-read-body .tq-cards .tablewrap')?.offsetWidth")
        expanded(page, ".wk-read-body .tq-cards .tablewrap")
        assert page.evaluate("document.querySelector('.tq-cards tbody tr:last-child td:last-child').dataset.th") == "항목 12"
        page.evaluate("[...document.querySelectorAll('.tq-cards button')].find(b => b.textContent === '표로 보기').click()")
        expanded(page, ".wk-read-body .tablewrap")
        assert page.evaluate("""(() => {
          const w = document.querySelector('.wk-read-body .tablewrap');
          w.scrollLeft = w.scrollWidth;
          return w.scrollLeft > 0 && document.documentElement.scrollWidth <= innerWidth
            && w.querySelector('tbody tr:last-child td:last-child').textContent === '값 42-12';
        })()""")


def chat(project, **fields):
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "긴 표", mode="plain")["id"]
    store.append(cid, {"id": "ea1234567", "question": "질문", "text": "답변", **fields})
    return opened(project, "ask/" + cid)


def data(count):
    return {"columns": ["항목", "값"], "rows": [[f"번호 {i}", i] for i in range(count)], "truncated": False}


def test_chat_pasted_markdown_and_visual_tables(project):
    plan = {"v": 1, "figures": [{"id": "vp-1234abcd", "kind": "table", "type": "table",
                                  "source": {"from": "sql", "n": 0}, "table": data(28)}]}
    table = pipe_table()
    with chat(project, question="질문\n\n" + table, text="답변\n\n" + table, visual_plan=plan) as page:
        expanded(page, ".thread .q .q-table")
        expanded(page, ".thread .q .tablewrap")
        expanded(page, ".thread .answer .md .tablewrap")
        expanded(page, ".thread .answer .vp-tablewrap", 28)


def test_narrow_chat_question_pans_inside_the_table_only(project):
    with chat(project, question="질문\n\n" + pipe_table(cols=12)) as page:
        page.size(380, 800, touch=True)
        expanded(page, ".thread .q .q-table")
        expanded(page, ".thread .q .tablewrap")
        assert page.evaluate("""(() => {
          const box = document.querySelector('.thread .q .tablewrap'), thread = box.closest('.thread');
          box.scrollLeft = box.scrollWidth;
          return box.scrollLeft > 0 && thread.scrollWidth <= thread.clientWidth + 1
            && box.querySelector('tbody tr:last-child td:last-child').textContent === '값 42-12';
        })()""")


@pytest.mark.parametrize("count", [72, 520])
def test_chat_evidence_table_keeps_large_result_batching(project, count):
    with chat(project, result=data(count)) as page:
        click(page, ".thread .answer-refs button")
        css = ".thread .basis-outputs .tablewrap"
        page.wait(find(css) + "?.offsetWidth")
        if count > 500:
            assert page.evaluate(find(css) + ".querySelector('tbody').rows.length") == 8
            click(page, ".basis-outputs .tablefoot-actions button[data-key$='-all']")
            page.wait(find(css) + f".querySelector('tbody').rows.length === {count}")
        expanded(page, css, count)


@pytest.mark.parametrize("has_result", [False, True])
def test_chat_chart_table_or_separate_evidence_table(project, has_result):
    source = data(42)
    chart = {"type": "line", "x": [r[0] for r in source["rows"]],
             "series": [{"name": "값", "values": [r[1] for r in source["rows"]]}]}
    with chat(project, result=source if has_result else None, chart=chart) as page:
        click(page, ".thread .answer-refs button:first-child")
        page.wait("document.querySelector('.basis-outputs .ch-svg')?.getBoundingClientRect().width")
        if has_result:
            click(page, ".thread .answer-refs button:last-child")
            expanded(page, ".thread .basis-outputs .tablewrap")
            assert page.evaluate("document.activeElement.matches('.basis-outputs > .tablecard')")
        else:
            click(page, ".thread .basis-outputs .ch-tablebtn")
            expanded(page, ".thread .basis-outputs .ch-tablewrap")
            assert page.evaluate("document.querySelector('.basis-outputs .ch-tablebtn').getAttribute('aria-expanded')") == "true"


def test_late_wider_rows_keep_horizontal_access(project):
    with chat(project, result=data(42)) as page:
        click(page, ".thread .answer-refs button")
        css = ".thread .basis-outputs .tablewrap[data-qa]"
        expanded(page, css)
        # A late rendering batch can add wider cells without changing the wrapper's width.
        page.evaluate(f"""(() => {{
          const row = {find(css)}.querySelector('tbody').insertRow();
          row.insertCell().textContent = '마지막';
          row.insertCell().textContent = 'W'.repeat(240);
        }})()""")
        page.settle()
        assert page.evaluate(f"""(() => {{
          const wrap = {find(css)};
          wrap.scrollLeft = wrap.scrollWidth;
          return wrap.scrollLeft > 0 && wrap.scrollHeight <= wrap.clientHeight + 1;
        }})()""")
