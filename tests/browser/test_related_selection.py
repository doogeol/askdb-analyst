"""Batch picture actions against a real local catalog and two saved replies sharing pictures."""
import pytest

from askdb import chats, model, relpics, sources, wiki_ocr
from askdb.config import Project
from doc_workspace import opened
from tests import relpics_fixture

pytestmark = pytest.mark.browser


def seed(tmp_path, monkeypatch):
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))
    monkeypatch.setenv("ASKDB_EMBED_MODEL", "off")
    project = Project(tmp_path / "ws/p")
    project.init()
    data = tmp_path / "docs"
    data.mkdir()
    document = data / "board-guide.docx"
    relpics_fixture._docx(document, [(name, name, relpics_fixture.drawing(str(i), hue=i))
                                     for i, name in enumerate(("전원 순서", "리셋 타이밍", "보드 사진"))])
    original = document.read_bytes()
    sources.add(project, str(data), "docs")
    model.sync(project)
    evidence = [{"n": 1, "source": "docs", "path": document.name, "lines": "10-12",
                 "content": "표 1 전원 레일 전압\nVDD_CORE"}]
    question = "전원 순서, 리셋 타이밍, 보드 사진과 전원 레일 전압은?"
    items = relpics.select(project, question, "전압을 확인합니다 [1].", evidence, cited={1}, meaning=False)["items"]
    pictures = [i for i in items if i["kind"] == "image"]
    table, = [i for i in items if i["kind"] == "table"]
    assert len(pictures) == 3
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "관련 그림 확인")["id"]
    relpics.store_thumbs(project, store, cid, items)
    for eid, mode, related in (("answer1", "strip", [*pictures, table]), ("answer2", "pictures", pictures[:2])):
        store.append(cid, {"id": eid, "question": question, "text": "전압을 확인합니다.", "related_mode": mode,
                           "related": related})
    return project, cid, pictures, table, document, original


@pytest.mark.parametrize("scope, action, title, eid", [
    ("output", "delete", "이 답변에서 삭제", "answer1"),
    ("source", "exclude", "동기화에서 제외", "answer2"),
])
def test_batch_picture_selection(tmp_path, monkeypatch, scope, action, title, eid):
    project, cid, pictures, table, document, original = seed(tmp_path, monkeypatch)
    first, second, kept = [item["id"] for item in pictures]
    shared = scope == "source"

    def check_store(hidden):
        a, b = chats.ChatStore(project).entries(cid)
        for entry, expected in ((a, hidden), (b, hidden if shared else set())):
            assert {x["id"]: x["scope"] for x in entry.get("related_hidden", [])} == {rid: scope for rid in expected}
        assert [x["id"] for x in a["related"]] == [rid for rid in (first, second, kept, table["id"]) if rid not in hidden]
        assert [x["id"] for x in b["related"]] == [rid for rid in (first, second) if not shared or rid not in hidden]

    def check_catalog(expected):
        with relpics._connect(project.warehouse) as con:
            present = {row[0] for row in con.execute("SELECT image_sha FROM docs.images").fetchall()}
        assert [item["id"] for item in pictures if item["sha"] in present] == expected

    with opened(project, f"ask/{cid}") as page:
        if shared:
            page.size(390, 844, touch=True)

        def node(key):
            return f"document.querySelector('[data-key={key}]')"

        def click(target):
            page.wait(f"{target}?.getClientRects().length && !{target}.disabled", 7)
            # Release the answer thread's follow-the-last-line behaviour before scrolling to an older reply.
            page.evaluate(f"{target}.dispatchEvent(new WheelEvent('wheel', {{bubbles: true, deltaY: -1}}))")
            page.evaluate(f"{target}.scrollIntoView({{block:'center'}})")
            page.settle()
            xy = page.evaluate(f"""(() => {{
                const r = {target}.getBoundingClientRect();
                return {{x: r.left + r.width / 2, y: r.top + r.height / 2}};
            }})()""")
            if shared:
                page.page("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [xy]})
                page.page("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                page.settle()
            else:
                for event in ("mousePressed", "mouseReleased"):
                    page.page("Input.dispatchMouseEvent", {**xy, "type": event, "button": "left", "clickCount": 1})

        def confirm():
            click("document.querySelector('#dlg[open] footer button[type=submit]')")
            page.wait("!document.querySelector('#dlg[open]')")

        def check_view():
            page.wait(f"{node(f'answer1-undo-{first}')} && {node(f'answer1-undo-{second}')}")
            assert page.evaluate(node(f"answer1-rp-{kept}") + " !== null")
            # The first reply can be outside the viewport and skipped by content-visibility.
            mini = "document.querySelector('.rp-mini')"
            assert page.evaluate(f"{mini}?.textContent.includes('VDD_CORE')")
            page.evaluate(f"{mini}.dispatchEvent(new WheelEvent('wheel', {{bubbles: true, deltaY: -1}}))")
            page.evaluate(f"{mini}.scrollIntoView({{block:'center'}})")
            page.wait(f"{mini}?.innerText.includes('VDD_CORE')")
            assert page.evaluate(f"!{node(f'answer1-rp-{first}')} && !{node(f'answer1-rp-{second}')}")
            assert page.evaluate(f"!!{node('answer2-rp-select')}") is not shared
            assert page.evaluate(f"!!{node(f'answer2-rp-{second}')}") is not shared
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")

        page.wait("document.querySelectorAll('.rp-grid .rp-thumb').length === 5")
        page.settle(10)
        select = node(eid + "-rp-select")

        def pick(rid):
            return node(eid + "-rp-pick-" + rid)

        click(select)
        button = node(eid + "-rp-" + action)
        pick_all = node(eid + "-rp-all")
        page.wait(button + ".disabled")
        click(pick(first))
        page.wait(pick(first) + ".checked")
        assert page.evaluate(pick_all + ".indeterminate")
        click(select)
        check_store(set())
        click(select)
        page.wait(pick(first) + "?.checked === false")
        assert not page.evaluate(f"!!{pick(table['id'])}")
        if shared:
            click(pick_all)
        else:
            for rid in (first, second):
                click(pick(rid))
        page.wait(f"{pick(first)}.checked && {pick(second)}.checked")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        click(button)
        page.wait("document.querySelector('#dlg[open] #dlg-title')")
        heading = page.evaluate("document.querySelector('#dlg-title').innerText")
        assert title in heading and "그림 2장" in heading
        click("document.querySelector('#dlg[open] footer button:not([type=submit])')")
        page.wait(f"!{button}.disabled && !document.querySelector('#dlg[open]')")
        check_store(set())
        assert page.evaluate(f"{pick(first)}.checked && {pick(second)}.checked")
        click(button)
        confirm()
        check_view()
        check_store({first, second})
        check_catalog([kept] if shared else [first, second, kept])
        if shared:
            model.sync(project, pull=False)
            check_catalog([kept])
        page.evaluate("document.documentElement.dataset.beforeReload = '1'")
        page.page("Page.reload", {"ignoreCache": True})
        page.wait("!document.documentElement.dataset.beforeReload && document.querySelector('.rp-undo')")
        check_view()
        for rid, hidden in ((first, {second}), (second, set())):
            undo = node(f"{eid}-undo-{rid}")
            details = undo + ".closest('.rp-undo')"
            if not page.evaluate(details + ".open"):
                click(details + ".querySelector('summary')")
            click(undo)
            confirm()
            page.wait(f"{node(f'answer1-rp-{rid}')} && {node(f'answer2-rp-{rid}')}")
            check_store(hidden)
        assert page.evaluate("document.querySelectorAll('.rp-grid .rp-thumb').length") == 5
        assert page.evaluate("!document.querySelector('.rp-undo')")

    assert document.read_bytes() == original
    if shared:
        model.sync(project, pull=False)
        check_catalog([first, second, kept])


def test_viewer_exclusion_and_settings_restore_update_the_open_answer(tmp_path, monkeypatch):
    project, cid, pictures, *_ = seed(tmp_path, monkeypatch)
    rid = pictures[0]["id"]
    with opened(project, f"ask/{cid}") as page:
        def click(selector):
            button = f"document.querySelector('{selector}')"
            page.wait(f"{button}?.offsetWidth && !{button}.disabled", 7)
            page.evaluate(button + ".click()")

        click(f"[data-key=answer1-rp-{rid}]")
        click("[data-key=rp-view-exclude]")
        click("#dlg[open] footer button[type=submit]")
        page.wait("document.querySelectorAll('.rp-undo').length === 2")
        page.evaluate("location.hash='#/p/settings'")
        page.wait("document.querySelector('[data-key=set-go-pictures]')")
        # Jump by the same settings navigation control, even when its group is collapsed.
        page.evaluate("document.querySelector('[data-key=set-go-pictures]').click()")
        click("[data-key=img-excluded]")
        click(f"[data-key=img-restore-{rid}]")
        click("#dlg[open] footer button[type=submit]")
        page.wait("document.querySelector('#dlg[open]')?.innerText.includes('자료에서 제외한 항목 0개')")
        click("[data-key=img-excluded-close]")
        page.evaluate(f"location.hash='#/p/ask/{cid}'")
        page.wait("document.querySelectorAll('.rp-grid .rp-thumb').length === 5")
        assert page.evaluate("!document.querySelector('.rp-undo')")
