"""Run by test_desktop_gui.py in a process of its own (a window needs the main thread): the rows of
the design's section 7 table in a real WKWebView window. Prints one JSON object of what it saw.

Nothing of the person's is touched: the caller gives a temporary HOME and config folder."""
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

OUT = Path(sys.argv[1])
seen = {}


def main() -> None:
    import AppKit
    from PyObjCTools import AppHelper
    from webview.platforms import cocoa

    from askdb import shell, winlayer

    opened, browsed = [], []
    app = shell.Shell(browser=browsed.append)
    real = winlayer.open

    def recording(*args, **kwargs):
        opened.append(real(*args, **kwargs))
        return opened[-1]
    winlayer.open = recording

    class Panel:  # the save panel is modal and needs a person
        def setDirectoryURL_(self, url):
            seen["download_folder"] = str(url.path())

        def setNameFieldStringValue_(self, name):
            self.name = str(name)

        def runModal(self):
            return 1

        def filename(self):
            return str(OUT / self.name)

    class Panels:
        savePanel = staticmethod(Panel)

    def js(win, expression):
        view = cocoa.BrowserView.instances[win.window.uid].webview
        done, found = threading.Event(), []

        def handler(result, error):
            found.append(result)
            done.set()
        AppHelper.callAfter(lambda: view.evaluateJavaScript_completionHandler_(expression, handler))
        done.wait(10)
        return found[0] if found else None

    def until(condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            time.sleep(0.2)
        return condition()

    def snapshot(win, name):
        view = cocoa.BrowserView.instances[win.window.uid].webview
        done = threading.Event()

        def handler(image, error):
            if image is not None:
                bitmap = AppKit.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
                bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}) \
                    .writeToFile_atomically_(str(OUT / name), True)
            done.set()
        AppHelper.callAfter(lambda: view.takeSnapshotWithConfiguration_completionHandler_(None, handler))
        done.wait(10)

    def launcher() -> None:
        """The first start: 연결 선택, through its own dialogs, then 이 PC."""
        until(lambda: opened and js(opened[0], "!!document.querySelector('[data-key=open-picked]')"))
        page = opened[0]
        snapshot(page, "launcher.png")
        seen["launcher"] = js(page, "document.getElementById('launcher').innerText")
        js(page, "document.querySelector('[data-key=add]').click(); "
                 "document.getElementById('c-label').value = '분석서버'; "
                 "document.getElementById('c-host').value = '-bad'; "
                 "document.querySelector('[data-key=c-save]').click(); 1")
        seen["refused"] = until(lambda: js(page, "document.querySelector('.dlg-error').innerText"), 5)
        js(page, "document.getElementById('c-host').value = 'analysis01.invalid'; "
                 "document.querySelector('[data-key=c-save]').click(); 1")
        until(lambda: not js(page, "document.getElementById('dlg').open"), 5)
        seen["added"] = js(page, "document.getElementById('launcher').innerText")
        js(page, "document.querySelector('[data-key=settings]').click(); 1")
        time.sleep(0.5)
        snapshot(page, "settings.png")
        js(page, "document.getElementById('dlg').close(); 1")
        js(page, "document.querySelector('[data-key=open-picked]').click(); 1")
        until(lambda: page.closed)
        del opened[0]

    def rows() -> None:
        launcher()
        until(lambda: opened and js(opened[0], "!!window.__askdb && !!document.querySelector('#project')"))
        first = opened[0]
        seen["page"] = json.loads(js(first, "JSON.stringify({url: location.href, width: innerWidth, "
                                            "height: innerHeight, select: getComputedStyle(document.body)"
                                            ".webkitUserSelect})"))
        js(first, "fetch('/api/projects', {method: 'POST', headers: {'Content-Type': 'application/json'},"
                  " body: JSON.stringify({name: 'shop'})}).then(() => { location.hash = '#/shop/sources';"
                  " location.reload(); }); 1")
        until(lambda: js(first, "document.documentElement.dataset.view") == "sources")
        seen["title"] = str(first.window.title)
        js(first, "window.open(location.pathname + '#/shop/ask/new', '_blank', 'popup,width=900,height=700'); 1")
        until(lambda: len(opened) == 2 and js(opened[1], "!!document.querySelector('#v-ask:not([hidden])')"))
        second = opened[1]
        seen["popup"] = json.loads(js(second, "JSON.stringify({url: location.href, width: innerWidth, "
                                              "height: innerHeight, ended: document.body.textContent"
                                              ".includes('세션이 끝')})"))
        js(first, "window.__got = null; new BroadcastChannel('qa').onmessage = (e) => window.__got = e.data; 1")
        js(second, "new BroadcastChannel('qa').postMessage('hi'); 1")
        seen["broadcast"] = until(lambda: js(first, "window.__got") == "hi", 5)
        seen["clean"] = second.dirty()
        js(second, "window.__u = (e) => e.preventDefault(); addEventListener('beforeunload', window.__u); 1")
        seen["unsaved"] = second.dirty()
        asked = []
        real_confirm, second.window.create_confirmation_dialog = second.window.create_confirmation_dialog, \
            lambda title, message: asked.append(message) or False
        AppHelper.callAfter(lambda: cocoa.BrowserView.instances[second.window.uid].window.performClose_(None))
        until(lambda: asked, 5)
        time.sleep(0.5)
        seen["close_refused"] = {"asked": asked, "open": not second.closed}
        js(second, "removeEventListener('beforeunload', window.__u); 1")
        AppHelper.callAfter(lambda: cocoa.BrowserView.instances[second.window.uid].window.performClose_(None))
        seen["closed_when_clean"] = until(lambda: second.closed, 8)
        second.window.create_confirmation_dialog = real_confirm
        js(first, "const w = window.open('', '_blank'); w.opener = null; w.document.title = 'askdb';"
                  " w.document.body.textContent = '...'; w.location.replace('/?table#shop'); 1")
        until(lambda: len(opened) == 3 and js(opened[2], "location.search") == "?table", 10)
        seen["open_later"] = js(opened[2], "location.search")
        js(first, "const a = document.createElement('a'); a.href = '/#/shop/sources'; a.target = '_blank';"
                  " document.body.append(a); a.click(); 1")
        seen["link"] = until(lambda: len(opened) == 4, 10)
        js(first, "window.open('https://example.com/a', '_blank', 'noopener,noreferrer'); "
                  "window.open('file:///etc/passwd'); 1")
        until(lambda: browsed, 5)
        seen["browsed"] = list(browsed)
        cocoa.BrowserView.instances  # noqa: B018
        AppKit.NSSavePanel = Panels
        js(first, "const b = document.createElement('a'); b.href = URL.createObjectURL(new Blob(['a,b'], "
                  "{type: 'text/csv'})); b.download = 'blob.csv'; document.body.append(b); b.click(); 1")
        until(lambda: (OUT / "blob.csv").exists(), 8)
        js(first, "import(new URL('/static/ui.js', location.href).href).then((m) => "
                  "m.downloadFrom('/static/app.css', 'fetched.css')); 1")
        until(lambda: "저장했습니다: fetched.css" in (js(first, "document.getElementById('toasts').textContent") or ""), 8)
        seen["downloads"] = sorted(p.name for p in OUT.iterdir() if p.suffix in (".csv", ".css"))
        seen["toast"] = js(first, "document.getElementById('toasts').textContent")
        first.tell("banner", "서버와 연결이 끊겼습니다.")
        first.tell("server", "analysis01")
        js(first, "[...document.querySelectorAll('button')].find((b) => b.textContent.includes('자료 추가'))?.click(); 1")
        time.sleep(1)
        js(first, "document.querySelector('#dlg .dlg-body button')?.click(); 1")  # 폴더
        time.sleep(1)
        seen["banner"] = js(first, "document.getElementById('banner').textContent")
        seen["server_note"] = js(first, "document.querySelector('[data-remote]')?.textContent")
        snapshot(first, "window.png")
        first.tell("banner", None)
        time.sleep(0.5)
        seen["banner_gone"] = js(first, "document.getElementById('banner').textContent")
        seen["zoom"] = [first.zoom(1), first.zoom(-1)]
        seen["geometry"] = first.geometry()
        found = []

        def menus() -> None:
            main = AppKit.NSApplication.sharedApplication().mainMenu()
            for index in range(main.numberOfItems()):
                for item in main.itemAtIndex_(index).submenu().itemArray():
                    found.append([str(item.title()), str(item.keyEquivalent()), str(item.action() or "")])
        AppHelper.callAfter(menus)
        until(lambda: found, 5)
        seen["menu"] = found

    def check() -> None:
        try:
            rows()
        except Exception:
            seen["error"] = traceback.format_exc()
        finally:
            for window in list(opened):
                window.close()

    threading.Thread(target=check, daemon=True).start()
    app.run()
    seen["returned"] = True


if __name__ == "__main__":
    main()
    print(json.dumps(seen, ensure_ascii=False), flush=True)
