"""Round trip capture and spreadsheet data through the real calendar and sticky board."""
import pytest

from askdb import planner
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_sticky_clipboard_table_and_capture_survive_a_reopen(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "stickies") as page:
        def click(selector):
            node = f"document.querySelector('{selector}')"
            page.wait(node + "?.offsetWidth")
            page.evaluate(node + ".click()")

        click("[data-key=sn-add]")
        assert page.evaluate("!!document.querySelector('[data-key=sn-table-add]')")
        page.evaluate(r"""(() => {
          const dt = new DataTransfer();
          dt.setData("text/plain", '품목\t수량\t번호\r\n"두\n줄"\t2\t001\r\n가방\t=2+2\t<사진>\r\n');
          document.querySelector('#dlg [name=memo]').dispatchEvent(
            new ClipboardEvent('paste', {clipboardData:dt, bubbles:true, cancelable:true}));
          const canvas=document.createElement('canvas');
          canvas.width=90; canvas.height=80;
          canvas.getContext('2d').fillRect(0,0,60,60);
          canvas.toBlob(b=>{
            const clip=new DataTransfer();
            clip.items.add(new File([b],'화면 캡처 16:20.png',{type:'image/png'}));
            document.querySelector('#dlg [name=title]').dispatchEvent(
              new ClipboardEvent('paste',{clipboardData:clip,bubbles:true,cancelable:true}));
          });
        })()""")
        page.wait("document.querySelector('#dlg .sn-media img')?.naturalWidth === 90")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.sn-card img')?.naturalWidth === 90")
        item = planner.notes(project)["entries"][0]
        table, image = item["attachments"]
        assert table["rows"] == [["품목", "수량", "번호"], ["두\n줄", "2", "001"], ["가방", "=2+2", "<사진>"]]
        assert "data" not in image and image["name"] == "화면 캡처 16_20.png"
        click(".sn-top button:last-child")
        page.wait("document.querySelector('.sn-card [aria-pressed=true]')")
        page.size(390, 820, touch=True)
        click(".sn-body")
        page.wait("document.querySelector('#dlg .sn-media img')?.naturalWidth === 90")
        assert page.evaluate("document.querySelector('#dlg .sn-table').innerText.includes('001')")
        assert page.evaluate("document.querySelector('#dlg').scrollWidth<=document.querySelector('#dlg').clientWidth")
        click("[data-key=sn-remove-1]")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.sn-card') && !document.querySelector('.sn-card img')")
        assert planner.notes(project)["entries"][0]["attachments"] == [table]
        click(".sn-body")
        click("[data-key=sn-table-add]")
        page.evaluate("document.querySelector('[data-key=sn-cell-0-0]').value='수동 입력'")
        click("[data-key=sn-save]")
        page.wait("document.querySelector('.sn-card')?.innerText.includes('수동 입력')")
        assert planner.notes(project)["entries"][0]["attachments"][1]["rows"][0][0] == "수동 입력"


def test_sticky_table_rejects_oversize_paste_before_editing_and_locks_during_save(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "stickies") as page:
        def click(key):
            node = f"document.querySelector('[data-key={key}]')"
            page.wait(node + "?.offsetWidth")
            page.evaluate(node + ".click()")

        click("sn-add")
        click("sn-table-add")
        page.evaluate(r"""(() => {
          const field = document.querySelector('[data-key=sn-cell-0-0]');
          field.value = '그대로';
          const paste = text => {
            const dt = new DataTransfer();
            dt.setData("text/plain", text);
            field.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));
          };
          paste('x'.repeat(2001)+'\t교체');
        })()""")
        page.wait("document.querySelector('#dlg .dlg-error').innerText.includes('2,000')")
        assert page.evaluate("document.querySelector('[data-key=sn-cell-0-0]').value") == "그대로"
        page.evaluate(r"""(() => {
          const request = window.fetch;
          window.fetch = async (...args) => {
            if (String(args[0]).endsWith('/calendar') && args[1]?.method === 'POST')
              await new Promise(resolve => window.allowSave = resolve);
            return request(...args);
          };
        })()""")
        click("sn-save")
        page.wait("!!window.allowSave")
        assert page.evaluate("document.querySelector('#dlg form').inert")
        page.evaluate("window.allowSave()")
        page.wait("document.querySelector('.sn-card')?.innerText.includes('그대로')")
