"""Tall mind maps use the reader's vertical scroll. The separate editor keeps its own canvas."""
import pytest

from askdb import chats, wiki
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def open_at(project, destination):
    rows = ["배치: 오른쪽", "- 장치 연결 단계"]
    for i in range(4):
        rows.append(f"  - {i + 1}단계 연결 확인")
        rows.extend(f"    - 세부 확인 항목 {i + 1}.{j + 1}" for j in range(15))
    text = "# 점검\n\n```mindmap\n" + "\n".join(rows) + "\n```\n\n마지막 문단\n"
    if destination == "wiki":
        path = project.wiki / "drafts/map.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(wiki.dump_front({"title": "점검"}) + text, encoding="utf-8")
        return opened(project, "wiki/drafts/map.md")
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "점검")["id"]
    store.append(cid, {"id": "e123", "text": text, "question": "연결 절차"})
    return opened(project, "ask/" + cid)


@pytest.mark.parametrize("destination", ["wiki", "chat"])
def test_tall_map_expands_in_document_and_fits_on_request(tmp_path, destination):
    project = Project(tmp_path / "ws/p")
    project.init()
    with open_at(project, destination) as page:
        page.wait("document.querySelector('.mm-fig .mm-stage .mm-node')?.getBoundingClientRect().width")
        page.evaluate("""window.mapStage = document.querySelector('.mm-fig .mm-stage');
          window.mapFits = () => {
            const r = mapStage.getBoundingClientRect();
            return mapStage.scrollHeight <= mapStage.clientHeight + 1 &&
              Array.from(mapStage.querySelectorAll('.mm-node')).every(n => {
                const nr = n.getBoundingClientRect();
                return nr.top >= r.top - 1 && nr.bottom <= r.bottom + 1;
              });
          };""")

        def button(key):
            page.evaluate(f"document.querySelector('.mm-fig [data-key=mm-{key}]').click()")
            page.settle()

        page.settle()
        assert page.evaluate("mapStage.clientHeight > 1500 && mapFits()")
        page.evaluate("""mapStage.querySelector('.mm-node[aria-level="2"] .mm-knob')
          .dispatchEvent(new MouseEvent('click', {bubbles:true}))""")
        assert page.evaluate("mapStage.querySelectorAll('.mm-node').length === 41 && mapFits()")
        button("collapse")
        assert page.evaluate("mapStage.clientHeight < 420 && mapFits()")
        button("expand")
        assert page.evaluate("mapStage.querySelectorAll('.mm-node').length === 65 && mapFits()")
        height = page.evaluate("mapStage.clientHeight")
        button("in")
        assert page.evaluate("mapStage.clientHeight") > height and page.evaluate("mapFits()")
        button("fit")
        assert page.evaluate("mapStage.clientHeight < innerHeight && mapStage.scrollWidth <= mapStage.clientWidth + 1 && mapFits()")
        button("original")
        assert page.evaluate("mapStage.clientHeight") == height

        page.size(390, 800, touch=True)
        page.settle()
        assert page.evaluate("mapFits() && mapStage.scrollWidth > mapStage.clientWidth && document.documentElement.scrollWidth <= innerWidth")
        assert page.evaluate("""(() => {
          const first = mapStage.querySelector('.mm-node[aria-level="3"]').getBoundingClientRect();
          const r = mapStage.getBoundingClientRect();
          return first.left >= r.left - 1 && first.right <= r.right + 1;
        })()""")
        assert page.evaluate("""(() => {
          const wheel = new WheelEvent('wheel', {deltaY:100, bubbles:true, cancelable:true});
          return mapStage.querySelector('svg').dispatchEvent(wheel);
        })()""")
        page.evaluate("mapStage.querySelector('.is-root').focus()")
        page.key("ArrowRight", "ArrowRight", 39)
        page.key("ArrowRight", "ArrowRight", 39)
        page.settle()
        assert page.evaluate("""(() => {
          const a = document.activeElement, r = a.getBoundingClientRect(), s = mapStage.getBoundingClientRect();
          return a.getAttribute('aria-level') === '3' && r.left >= s.left - 1 && r.right <= s.right + 1 &&
            r.top >= 0 && r.bottom <= innerHeight;
        })()""")
        button("fit")
        assert page.evaluate("mapFits() && mapStage.scrollWidth <= mapStage.clientWidth + 1")
        button("large")
        page.wait("document.querySelector('#dlg.mm-dialog .mm-stage')?.clientHeight")
        assert page.evaluate("document.querySelector('#dlg.mm-dialog .mm-stage').clientHeight <= innerHeight")
        page.evaluate("document.querySelector('#dlg.mm-dialog [data-key=mm-close]').click()")
