"""Clipboard geometry survives saving and reopening a Markdown or MDX wiki note."""
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sys.path.insert(0, str(Path(__file__).parent))
import note_server  # noqa: E402

from askdb.config import Project  # noqa: E402

TSV = '지역\t실적\t\t메모\r\n\t상반기\t하반기\t경로\r\n서울\t합계\t\tC:\\임시|기타\r\n'
HTML = """<html xmlns:x="urn:schemas-microsoft-com:office:excel"><body>
<table><tr><th rowspan=2>지역</th><th colspan="2">실적</th><th>메모</th></tr>
<tr><td>상반기</td><td>하반기</td><td>경로</td></tr>
<tr><td>서울</td><td colspan=2 onclick="window.injected=true">합계</td><td>경로</td></tr></table>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as play:
        try:
            client = play.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no browser: {error}")
        yield client
        client.close()


@pytest.fixture(params=["md", "mdx"])
def editor(request, tmp_path, browser):
    project = Project(tmp_path / "ws/shop")
    project.init()
    path = project.wiki / f"drafts/sheet.{request.param}"
    path.parent.mkdir(parents=True)
    path.write_text("# 매출\n\n원문입니다.\n", encoding="utf-8")
    server, url = note_server.start(project.root.parent, tmp_path / "config", tmp_path / "fake.log")
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_default_timeout(5000)
    try:
        page.goto(url.split("#")[0] + f"#/shop/wiki/drafts/{path.name}")
        page.locator(".wk-modes label:has(input[value=edit])").click()
        box = page.locator("textarea.wk-text:visible").first
        box.wait_for()
        box.focus()
        box.evaluate("el => el.setSelectionRange(el.value.length,el.value.length)")
        yield page, box, path
        assert not errors
    finally:
        page.close()
        server.terminate()
        server.wait(10)


def paste(box, text=TSV, html=HTML):
    box.evaluate("""(el, [text, markup]) => {
      const data = new DataTransfer();
      data.setData('text/plain', text);
      data.setData('text/html', markup);
      el.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, bubbles:true, cancelable:true}));
    }""", [text, html])


def read(page, box):
    box.press("Control+s")
    page.locator(".wk-modes label:has(input[value=read])").click()


def test_merged_wiki_sheet_round_trip(editor):
    page, box, path = editor
    paste(box)
    source = box.input_value()
    assert "askdb-sheet" in source and "원문입니다." in source
    assert "onclick" not in source and "injected" not in source
    read(page, box)
    sheet = page.locator(".wk-sheet table")
    expect(sheet).to_be_visible()
    assert "askdb-sheet" in path.read_text(encoding="utf-8")
    page.reload()
    page.locator(".wk-modes label:has(input[value=read])").click()
    expect(sheet).to_be_visible()
    expect(sheet.locator("tr")).to_have_count(3)
    expect(sheet.locator("th,td")).to_have_count(9)
    expect(sheet.locator('[rowspan="2"]')).to_have_text("지역")
    expect(sheet.locator('[colspan="2"]')).to_have_text(["실적", "합계"])
    expect(sheet).to_contain_text(r"C:\임시|기타")
    assert not page.evaluate("() => window.injected")


def test_covered_cell_edited_after_merge_stays_visible(editor):
    page, box, _ = editor
    paste(box)
    raw = box.input_value()
    assert "askdb-sheet" in raw
    box.fill(raw.replace("합계 |  |", "합계 | 수정한 셀 |"))
    read(page, box)
    expect(page.locator(".wk-sheet")).to_contain_text("수정한 셀")
    expect(page.locator(".wk-sheet [colspan]")).to_have_count(0)


def test_malformed_spreadsheet_retains_plain_data(editor):
    page, box, _ = editor
    paste(box, TSV.replace("합계\t\t", "합계\t독립된 값\t"), HTML.replace('colspan=2', 'colspan=999999999') + '<script>window.injected=true</script>')
    source = box.input_value()
    assert "독립된 값" in source and "askdb-sheet" not in source
    assert "onclick" not in source and "injected" not in source
    read(page, box)
    expect(page.locator(".wk-prose table").first).to_contain_text("독립된 값")


def test_one_row_merged_sheet_renders_literal_cell_text_and_undo(editor):
    page, box, _ = editor
    payload = "<img src=x onerror=window.injected=true> {`raw`} ```"
    paste(box, payload + "\t\t메모\r\n", "<table><tr><td colspan=2>A</td><td>B</td></tr></table>")
    assert "askdb-sheet" in box.input_value()
    box.press("Control+z")
    assert "askdb-sheet" not in box.input_value()
    assert payload in box.input_value()
    box.press("Control+Shift+z")
    assert "askdb-sheet" in box.input_value()
    read(page, box)
    expect(page.locator('.wk-sheet [colspan="2"]')).to_have_text(payload)
    expect(page.locator(".wk-sheet img, .wk-sheet script")).to_have_count(0)
    assert not page.evaluate("() => window.injected")


def test_broken_geometry_cannot_hide_text_or_allocate_arbitrary_cells(editor):
    page, box, _ = editor
    paste(box)
    original = box.input_value()
    assert "askdb-sheet" in original
    checked = page.evaluate("""async text => {
      const {readMergedSheet} = await import('/static/wikitable.js');
      const body = text.split('```askdb-sheet\\n')[1].split('\\n```')[0];
      const bad = ['1:1:2:2 1:2:2:1', '1:1:999999999:999999999', '-1:1:1:1', '1:1:2:4'];
      return bad.map(ranges => {
        const sheet = readMergedSheet(body.replace(/^3x4 .*/, '3x4 ' + ranges));
        return [sheet.spans.size, sheet.rows[2][1]];
      });
    }""", original)
    assert checked == [[0, "합계"]] * 4
