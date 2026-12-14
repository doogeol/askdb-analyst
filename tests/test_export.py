"""The export of one answer (design-ask-dashboard §A5): xlsx from the server, pptx and print as before."""
import io
import zipfile

import pytest

from askdb import chats, web, xlsx
from askdb.config import Project
from test_web import client

CHATS = "/api/projects/shop/chats"
ENTRY = {"id": "e1", "question": "=지역별 매출?", "text": "서울이 가장 많습니다.", "sql": "SELECT region FROM model.shop__orders",
         "result": {"columns": ["지역"], "rows": [["=cmd"]], "truncated": False}, "queries": [], "error": None,
         "basis": {"synced_at": "2026-12-13T09:00:00",
                   "tables": [{"schema": "model", "table": "shop__orders", "source": "shop", "rows": 1200}]}}


@pytest.fixture
def stored(tmp_path):
    project = Project(tmp_path / "ws" / "shop")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None)["id"]
    store.append(cid, ENTRY)
    store.append(cid, {**ENTRY, "id": "e2", "error": "실패", "sql": None})
    return project, cid


def cells(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return "".join(book.read(name).decode("utf-8") for name in book.namelist() if name.endswith(".xml"))


def test_one_answer_as_a_workbook(stored):
    project, cid = stored
    with client(project.root.parent) as c:
        reply = c.get(f"{CHATS}/{cid}/entries/e1/answer.xlsx")
        assert reply.status_code == 200 and reply.headers["content-type"] == xlsx.XLSX_TYPE
        assert "attachment" in reply.headers["content-disposition"]
        found = cells(reply.content)
        for text in ("서울이 가장 많습니다.", "SELECT region", "자료 기준", "2026-12-13 09:00",
                     "model.shop__orders (자료 shop, 1,200행)"):
            assert text in found, text
        assert "<f>" not in found  # a text that starts with "=" is not a formula
        hidden = cells(c.get(f"{CHATS}/{cid}/entries/e1/answer.xlsx?sql=0").content)
        assert "SELECT region" not in hidden and "model.shop__orders" in hidden
        assert c.get(f"{CHATS}/{cid}/entries/e2/answer.xlsx").status_code == 404
        assert c.get(f"{CHATS}/{cid}/entries/nope/answer.xlsx").status_code == 404


def test_without_the_excel_library_it_says_so(stored, monkeypatch):
    project, cid = stored
    monkeypatch.setattr(xlsx, "available", lambda: False)
    with client(project.root.parent) as c:
        reply = c.get(f"{CHATS}/{cid}/entries/e1/answer.xlsx")
    assert (reply.status_code, reply.json()["code"]) == (501, "unavailable")


def test_an_entry_without_a_basis_adds_no_rows():
    assert xlsx._basis(None) == [] == xlsx._basis("x")


def test_an_unknown_time_of_the_data_is_not_written_as_an_empty_one():
    table = {"schema": "model", "table": "t", "source": None, "rows": 3}
    assert xlsx._basis({"synced_at": None, "tables": [table]}) == [["표", "model.t (3행)"]]


def test_one_menu_and_paper_has_the_basis():
    read = {name: (web.STATIC / name).read_text(encoding="utf-8") for name in ("ask.js", "ui.js")}
    ask = read["ask.js"]
    menu = ask[ask.index("function exportButton"):ask.index("function savePdf")]
    for label in ("엑셀 (.xlsx)", "파워포인트 (.pptx)", "PDF로 저장"):
        assert label in menu
    assert "app.hasExcel()" in menu and "sqlFree(`${entryUrl}/answer.xlsx`)" in menu
    assert "sqlFree(`${entryUrl}/deck.pptx?block=auto`)" in menu
    assert "인쇄 창에서 'PDF로 저장'을 고르세요" in ask and '"이 답 인쇄"' not in ask
    # the report file's path on this computer stays off paper
    assert "basis-file" in (web.STATIC / "basis.js").read_text(encoding="utf-8")
    assert "@media print{.basis-file{display:none!important}}" in (web.STATIC / "cite.css").read_text(encoding="utf-8")
    assert '"beforeprint"' in ask and ".how[hidden]" in ask and "box.unfold?.()" in ask and "box.unfold =" in read["ui.js"]
