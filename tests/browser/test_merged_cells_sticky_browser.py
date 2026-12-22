"""Excel provides both untrusted rich clipboard data and plain tab-delimited values."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
expect = pytest.importorskip("playwright.sync_api").expect
sys.path.insert(0, str(Path(__file__).parent))
from test_chat_graph import browser  # noqa: E402,F401
from test_workspace_browser import workspace  # noqa: E402,F401

from askdb import planner  # noqa: E402
from askdb.config import Project  # noqa: E402

DATA = '품목\t월별\t\t합계\r\n\t1월\t2월\t\r\n001\t=2+2\t<메모>\t3\r\n'
HTML = """<html><body><!--StartFragment--><table class=xl92>
<tr><TH ROWSPAN="2">원본</TH><td colspan='2' style="color:red">월</td><td rowspan=2>값</td></tr>
<tr><td>1</td><td>2</td></tr>
<tr><td>01</td><td><a href="https://unused.invalid/">링크</a></td>
<td><img src="https://unused.invalid/image.png"></td><td>3</td></tr>
</table><!--EndFragment--></body></html>"""


def paste(field, text=DATA, html=HTML):
    assert field.evaluate("""(node, [text, html]) => {
        const data = new DataTransfer();
        data.setData('text/plain', text);
        data.setData('text/html', html);
        return !node.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles:true, cancelable:true}));
    }""", [text, html])


def open_note(workspace, width=1366):
    page = workspace(width=width, height=844)
    page.goto(page.url.split("#")[0] + "#/shop/stickies")
    page.locator("[data-key=sn-add]").click()
    return page


def test_sticky_merged_excel_preview_edit_and_restore(workspace, tmp_path):
    page = open_note(workspace, 390)
    requests = []
    page.on("request", lambda req: requests.append(req.url) if "unused.invalid" in req.url else None)
    paste(page.locator('#dlg [name=memo]'))
    table = page.locator("#dlg .sn-table")
    expect(table.locator("td[rowspan='2']")).to_have_count(2, timeout=1500)
    expect(table.locator("td[colspan='2']")).to_have_text("월별")
    expect(table.locator("img, a")).to_have_count(0)
    expect(table).to_contain_text("<메모>")
    page.locator("[data-key=sn-save]").click()
    expect(page.locator(".sn-card td[colspan='2']")).to_have_text("월별")
    value = planner.notes(Project(tmp_path / "work" / "shop"))["entries"][0]["attachments"][0]
    assert value["rows"][2] == ["001", "=2+2", "<메모>", "3"]
    assert len(value["merges"]) == 3
    page.reload()
    page.locator(".sn-body").click()
    page.get_by_role("button", name="표 편집", exact=True).click()
    expect(page.locator("[data-key=sn-cell-1-0]")).to_have_count(0)
    page.locator("[data-key=sn-cell-0-1]").fill("월별 합산")
    page.locator("[data-key=sn-save]").click()
    expect(page.locator(".sn-card td[colspan='2']")).to_have_text("월별 합산")
    assert not requests


def test_sticky_merged_excel_paste_into_cell_and_overwrite_part(workspace):
    page = open_note(workspace)
    page.locator("[data-key=sn-table-add]").click()
    page.locator("[data-key=sn-cell-0-0]").fill("유지")
    paste(page.locator("[data-key=sn-cell-1-1]"))
    table = page.locator("#dlg .sn-table")
    expect(table.locator("td[rowspan='2']")).to_have_count(2, timeout=1500)
    expect(page.locator("[data-key=sn-cell-1-2]")).to_have_value("월별")
    paste(page.locator("[data-key=sn-cell-1-2]"), "수정\t재입력", "")
    expect(table.locator("td[colspan='2']")).to_have_count(0)
    expect(table.locator("td[rowspan='2']")).to_have_count(2)
    expect(page.locator("[data-key=sn-cell-0-0]")).to_have_value("유지")
    page.locator("[data-key=sn-save]").click()
    expect(page.locator(".sn-card")).to_contain_text("재입력")


def test_sticky_merged_excel_rejects_mismatched_or_unbounded_markup(workspace):
    page = open_note(workspace)
    for attr in ["colspan=2", "colspan=9999999999", "rowspan=0", 'title="colspan=2"']:
        paste(page.locator('#dlg [name=memo]'), "첫째\t보존", f"<table><tr><td {attr}>첫째</td></tr></table>")
    expect(page.locator("#dlg .sn-table td")).to_have_count(8)
    expect(page.locator("#dlg .sn-table td[rowspan], #dlg .sn-table td[colspan]")).to_have_count(0)
    expect(page.locator("#dlg .sn-table td").last).to_have_text("보존")


def test_sticky_merged_excel_both_axes_resize_and_unmerge(workspace, tmp_path):
    page = open_note(workspace)
    html = """<table><tr><td rowspan=3 colspan=3>값</td></tr><tr></tr><tr></tr>
    <![if supportMisalignedColumns]><tr height=0><td></td><td></td><td></td></tr><![endif]></table>"""
    paste(page.locator('#dlg [name=memo]'), "값\t\t\r\n\t\t\r\n\t\t\r\n", html)
    table = page.locator("#dlg .sn-table")
    expect(table.locator('td[colspan="3"][rowspan="3"]')).to_have_text("값", timeout=1500)
    page.get_by_role("button", name="표 편집", exact=True).click()
    page.get_by_role("button", name="끝 행 빼기").click()
    page.get_by_role("button", name="끝 열 빼기").click()
    expect(table.locator('td[colspan="2"][rowspan="2"] textarea')).to_have_value("값")
    page.get_by_role("button", name="병합 모두 해제").click()
    expect(table.locator("textarea")).to_have_count(4)
    page.locator("[data-key=sn-cell-1-1]").fill("새 값")
    page.locator("[data-key=sn-save]").click()
    expect(page.locator(".sn-card")).to_contain_text("새 값")
    value = planner.notes(Project(tmp_path / "work" / "shop"))["entries"][0]["attachments"][0]
    assert value == {"type": "table", "rows": [["값", ""], ["", "새 값"]]}
