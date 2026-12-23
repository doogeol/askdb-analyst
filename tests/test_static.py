import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from askdb import web
from test_web import client

PAGES = {"index.html", "askdb.svg", "app.css", "chat.css", "explorer.css",
          "tabs.css", "board.css", "files.css", "diff.css", "evals.css", "wiki.css", "wikiedit.css", "notechat.css", "show.css", "cite.css", "spectrust.css", "models.css", "connections.css", "research.css", "perf.css", "autoorg.css",
          "shell.css", "sources.css", "views.css", "data.css", "repo.css", "github.css", "jobs.css", "layout.css", "treefold.css", "keywords.css", "layoutqa.css", "relpics.css", "agent.css", "hub.css", "stats.css", "calendar.css", "mindmap.css",
          "table.html", "tablewin.css",
          "launcher.html", "launcher.css", "treekinds.css", "dashtree.css",  # the desktop app's 연결 선택
          "dock.css", "wikiguide.css", "wikilimits.css", "look.css", "look.json", "chart.css", "dashapp.css", "fit.css", "busy.css", "schedule.css", "visualplan.css", "syncwork.css"}  # the one look of the drawings (askdb/look.py writes look.css and look.js)
SCRIPTS = {"objectsize.js", "syncwork.js", "syncworkmodel.js", "look.js", "app.js", "ui.js", "explorer.js", "ask.js", "markdown.js", "code.js", "slides.js", "chart.js",
           "sources.js", "sql.js", "settings.js",
           "tabs.js", "upload.js", "files.js", "diff.js", "evals.js", "wiki.js", "wikitree.js", "wikiedit.js", "wikitable.js", "wikiview.js",
           "wikiblocks.js", "wikivisual.js", "wikirichtext.js", "wikimenu.js", "wikimd.js", "wikifind.js", "wikizoom.js", "show.js", "gitview.js", "cite.js", "models.js", "data.js", "repo.js", "repowiki.js", "github.js",
           "wikiai.js", "aijobs.js", "wikiimage.js", "wikipaint.js", "wikitemplates.js", "wikidue.js", "wikigraph.js", "wikigraphlayout.js", "wikidiagram.js", "wavediagram.js", "boxdiagram.js", "wikicomments.js", "wikirequests.js", "wikireadtext.js",
           "wikitext.js", "wikipath.js", "mdx.js", "mdxview.js", "tablewin.js", "wikishare.js", "sharesettings.js", "accesssettings.js", "qrcode.js", "sharemode.js", "remote.js", "searchsettings.js", "wikisettings.js", "wikiconfirm.js", "basis.js",
           "pictures.js", "followups.js", "saved.js", "board.js", "reports.js", "correct.js", "wikinotes.js", "launcher.js", "netsettings.js", "livesettings.js", "set_sync.js", "set_mail.js", "jobs.js", "spectrust.js", "imgread.js", "explorerai.js",
           "account.js", "uiprefs.js",
           "writing.js", "wikiguidecheck.js", "dock.js", "dockmodel.js", "noteview.js", "connections.js", "subworksettings.js", "agent.js", "agentjobs.js", "agentsubs.js", "agentshare.js", "agenthub.js", "agentinbox.js", "hub.js", "stats.js", "calendar.js", "holidays.js", "stickies.js", "statsnav.js", "relations.js",
           "wikiguide.js", "wikilimits.js", "picker.js", "paths.js", "layout.js", "width.js", "treefold.js", "treefoldmodel.js", "keywords.js", "semanticstatus.js", "relpics.js", "relpicskeys.js", "mailpick.js", "dashtree.js", "dashnew.js", "appfit.js", "visuals.js", "dashcards.js", "dashgrid.js", "dashlayout.js", "dashpick.js", "dashobj.js", "dashapp.js", "dashappmsg.js", "wikiapps.js", "koguard.js", "research.js", "perfline.js", "autoorg.js", "orgtree.js", "extensions.js", "progressbar.js", "fit.js", "busymodel.js", "busy.js", "selection.js", "treestore.js", "quickjump.js", "performance.js", "statssettings.js", "scrollbottom.js", "notechat.js", "noteref.js", "notescope.js", "layoutqa.js", "tableqa.js",
           "schedule.js", "scheduleview.js", "scheduletimeline.js", "schedulecard.js", "wikischedule.js", "wikisend.js", "keyscroll.js", "visualplan.js",
           "mindmapmodel.js", "mindmaplayout.js", "mindmap.js", "mindmapedit.js", "mindmapjobs.js", "projname.js"}  # the native selection window and the paths written the way their computer writes them
BANNED = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
          'setAttribute("style"', ".cssText", "sessionStorage", "DOMParser", "createContextualFragment", "srcdoc",
          "allow-scripts", "allow-same-origin", "allow-top-navigation", "allow-popups")
KEYS = {"MODE_KEY": "askdb.mode", "THEME_KEY": "askdb.theme", "UI_KEY": "askdb.ui"}


def static_files() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in web.STATIC.iterdir() if path.is_file()}


def call_text(text: str, start: int) -> str:
    """The source from the `(` at `start` to its matching `)`."""
    depth = 0
    for at in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[at], 0)
        if not depth:
            return text[start:at + 1]
    return text[start:]


def test_only_the_listed_files_are_served():
    assert set(static_files()) == PAGES | SCRIPTS  # nothing else is served unchecked


def test_static_files_cannot_inject_markup():
    read = static_files()
    scripts = {name: text for name, text in read.items() if name.endswith(".js")}
    for name, text in read.items():
        for banned in BANNED:
            if banned == "allow-scripts" and name == "ask.js":  # the one running frame (test_frames_are_always_sandboxed)
                assert text.count(banned) == 1
                continue
            assert banned not in text, (name, banned)
    for name, text in scripts.items():
        assert not re.search(r"[\"']style[\"']?\s*:", text), name  # `h()` must not set a style attribute
        assert not re.search(r"\bstyle:", text), name
        for address in re.findall(r"(?:from|import\() *[\"']([^\"']+)[\"']", text):
            assert re.fullmatch(r"\./\w+\.js", address) and address[2:] in scripts, (name, address)


def test_frames_are_always_sandboxed():
    running = []
    for name, text in static_files().items():
        if not name.endswith(".js"):
            continue
        assert "allow-same-origin" not in text and "allow-top-navigation" not in text and "allow-popups" not in text, name
        calls = list(re.finditer(r"\bh(\()\s*[\"'`]iframe[\"'`]", text))
        for found in calls:
            call = call_text(text, found.start(1))
            if re.search(r"\bsandbox: \"allow-scripts allow-forms\",", call):  # the one frame that runs a page
                running.append((name, call))
                continue
            assert re.search(r"\bsandbox: \"\"[,\s}]", call), name
        assert len(re.findall(r"[\"'`]iframe[\"'`]", text)) == len(calls), name  # no other way to make one
    # Only from the run route, and without a referrer (design chat web app).
    assert len(running) == 1 and running[0][0] == "ask.js", running
    assert "${src}/run" in running[0][1] and 'referrerpolicy: "no-referrer"' in running[0][1]


def test_a_running_app_is_heard_as_words_only():
    text = static_files()["ask.js"]
    listener = text[text.index('addEventListener("message"'):text.index("function appCard(")]
    assert "routeMessage(e, appFrames)" in listener and text.count('addEventListener("message"') == 1
    fit = static_files()["appfit.js"]
    route = fit[fit.index("export function routeMessage("):fit.index("const size =")]
    assert "e.source === frame.contentWindow" in route and 'e.origin === "null"' in route
    card = text[text.index("function appCard("):text.index("// --- the files behind an answer")]
    assert "typeof data.text !== \"string\"" in card and ".slice(0, 300)" in card
    assert "innerHTML" not in card and "insertAdjacentHTML" not in card and "target: \"_blank\"" not in card
    assert "APP_LINES" in card and "중지" in card and "큰 창으로" in card and "위키에 저장" in card


def test_only_the_app_opens_windows_and_stores():
    scripts = {name: text for name, text in static_files().items() if name.endswith(".js")}
    for name, text in scripts.items():
        if name == "uiprefs.js":  # the cache of ui.json: the same three items, by one name
            assert "window.open" not in text
            assert 'export const KEYS = ["askdb.mode", "askdb.theme", "askdb.ui"];' in text
            assert set(re.findall(r"localStorage\.\w+\(([^,)]*)", text)) == {"key"}
            continue
        if name == "layout.js":  # 본문 너비 before the first paint: it reads the UI prefs once and writes nothing
            assert "window.open" not in text and text.count("localStorage") == 1
            assert "localStorage.getItem(UI_KEY)" in text and f'const UI_KEY = "{KEYS["UI_KEY"]}";' in text
        elif name != "app.js":
            assert "window.open" not in text and "localStorage" not in text, name
    app = scripts["app.js"]
    used = re.findall(r"localStorage\.\w+\(([^,)]*)", app)
    assert set(used) == set(KEYS)
    assert app.count("localStorage") == len(used)  # no aliases, no property access
    for key, value in KEYS.items():
        assert f'const {key} = "{value}";' in app


def test_the_page_and_the_style_sheets_load_nothing_from_outside():
    read = static_files()
    page = read["index.html"]
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", page))
    assert not re.search(r"style=|<style|https?://", page)
    for name, text in read.items():
        if name.endswith(".css"):
            assert "@import" not in text and "url(" not in text, name


WIKI_SCRIPTS = ("wiki.js", "wikivisual.js", "wikirichtext.js", "wikitree.js", "wikiedit.js", "wikitable.js", "wikimenu.js", "wikimd.js", "wikiview.js", "wikiblocks.js", "wikifind.js",
                "wikizoom.js", "wikiimage.js", "wikipaint.js", "wikitext.js", "wikipath.js", "mdx.js", "mdxview.js", "tablewin.js", "wikishare.js", "sharesettings.js", "wikisettings.js")


@pytest.mark.parametrize("name", ["diff.js", "files.js", "gitview.js", *WIKI_SCRIPTS, "wikiai.js", "wikinotes.js", "show.js",
                                  "cite.js", "notechat.js", "noteref.js", "notescope.js", "wikitemplates.js", "wikidue.js", "wikigraph.js", "wikigraphlayout.js", "wikidiagram.js", "wavediagram.js", "boxdiagram.js", "wikicomments.js", "wikirequests.js", "wikireadtext.js", "visuals.js"])
def test_the_viewers_open_no_window_and_store_nothing(name):
    text = static_files()[name]  # they show file and diff text, which is data from outside
    assert "window.open" not in text and "localStorage" not in text


def test_the_shell_of_0_7_is_in_place():
    read = static_files()
    page, app = read["index.html"], read["app.js"]
    # table.html and tablewin.css are the table window's, launcher.* the desktop app's own page
    for name in PAGES - {"index.html", "table.html", "tablewin.css", "launcher.html", "launcher.css", "look.json"}:
        assert f'href="/static/{name}"' in page, name
    for part in ("tabstrip", "srcpanel", "v-files", "v-diff", "v-wiki", "v-evals"):
        assert f'id="{part}"' in page, part
    for name in ("tab", "diff", "clip", "tag", "book", "history", "archive", "ring", "spark"):
        assert f'id="i-{name}"' in page, name
    switches = re.search(r"const FEATURES = \{([^}]*)\}", app).group(1)
    assert re.findall(r"(\w+):", switches) == ["wiki", "evals", "attach", "panel", "auto", "backup", "show", "cite"]
    assert re.search(r'<a data-view="wiki"[^>]*hidden', page)  # shown when FEATURES.wiki is on
    # new colours are other names for old ones
    assert "--diff-add:var(--good-soft);--diff-del:var(--crit-soft)" in read["app.css"]


def test_the_screens_and_the_session_page_are_served(tmp_path):
    with client(tmp_path, signed_in=False) as c:
        page = c.get("/").text
        assert 'href="/static/app.css"' in page and 'class="solo"' in page and "<script" not in page
        for path in web.STATIC.glob("*.js"):
            reply = c.get(f"/static/{path.name}")
            assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/javascript"), path.name


def test_the_csp_allows_media_from_the_app_only_and_nothing_plays_by_itself(tmp_path):
    assert "media-src 'self';" in web.HEADERS["Content-Security-Policy"]
    for name, text in static_files().items():
        assert "autoplay" not in text.lower(), name
    with client(tmp_path, signed_in=False) as c:
        assert "media-src 'self'" in c.get("/").headers["content-security-policy"]


def test_copy_menu_and_excel_buttons_are_wired():
    read = static_files()
    ask, ui = read["ask.js"], read["ui.js"]
    for label in ("Markdown 복사", "여기까지 복사", "대화 전체 복사", "엑셀로 내보내기"):
        assert f'"{label}"' in ask, label
    assert '"엑셀"' in ui and "result.xlsx" in ask and "export.xlsx" in read["app.js"]
    assert '"aria-haspopup", "menu"' in ask  # the menu button says it opens a menu
    # No clipboard (plain http) or a refusal: the text is shown, selected, in a dialog.
    fallback = ui[ui.index("export async function copyOrShow"):ui.index("export async function downloadFrom")]
    assert "readonly: true" in fallback and "openDialog" in fallback and ".select()" in fallback
    # The buttons are shown only when the server says it can make the file.
    assert ask.count("app.hasExcel()") >= 3 and "state.status?.xlsx === true" in read["app.js"]


def test_the_wiki_draws_images_in_one_place():
    read = static_files()
    made = [(name, found.start()) for name in WIKI_SCRIPTS for found in re.finditer(r'\bh\(\s*"img"', read[name])]
    assert len(made) == 1 and made[0][0] == "wikiview.js"  # a picture is drawn here and nowhere else
    text = read["wikiview.js"]
    call = call_text(text, text.index("(", made[0][1]))
    assert "src: assetUrl(" in call  # its address comes from the one helper, which names the server's picture route
    helper = re.search(r"export const assetUrl = [^\n]*", text).group(0)
    assert "/wiki/assets/" in helper and "http" not in helper
    for name in WIKI_SCRIPTS:
        assert ("new Image" not in read[name] or name == "wikipaint.js") and 'createElement("img")' not in read[name], name
    # the picture editor loads the pixels it works on, from the same route and nowhere else
    paint = read["wikipaint.js"]
    assert paint.count("new Image") == 1 and "load(url)" in paint and "const url = assetUrl(opts.base, opts.name);" in paint


def test_the_wiki_editor_has_no_editable_markup():
    for name, text in static_files().items():  # the text is a textarea's value; nothing is edited as markup
        if name == "wikivisual.js":
            # This surface accepts only text. Its formatting is projected from the Markdown source.
            assert text.count('contenteditable: "plaintext-only"') == 1
            assert 'body.contentEditable !== "plaintext-only"' in text
            assert 'body.addEventListener("paste"' in text and 'body.addEventListener("drop"' in text
            assert "core.apply(" in text and "body.replaceChildren(map.node)" in text
            text = text.replace('contenteditable: "plaintext-only"', '').replace('body.contentEditable !== "plaintext-only"', '')
        # (ask.js and diff.js only name `[contenteditable]` in a selector, to leave typing alone)
        left = re.sub(r"\[contenteditable\]", "", text.replace("isContentEditable", ""))
        assert "contenteditable" not in left.lower(), name
        if name in WIKI_SCRIPTS:
            assert "contenteditable" not in text.replace("isContentEditable", "").lower(), name
        assert "execCommand" not in text, name
        # the clipboard's HTML is only asked whether it is a spreadsheet's table, or read as characters into markdown
        # (wikimd.js, which has no page to put anything into); it is never inserted
        looked = text.replace('isSheet(text, data.getData("text/html"))', "")
        looked = looked.replace('htmlToMarkdown(data.getData("text/html"), text)', "")
        if name == "pictures.js":
            assert "mergedGrid(html, text, { allowSimple: true })" in text
            looked = looked.replace('const html = data.getData("text/html");', "")
        if name == "wikitable.js":
            looked = looked.replace('mergedGrid(e.clipboardData.getData("text/html"), text)', "")
        if name == "wikimd.js":
            assert "document" not in text and "createElement" not in text
        assert 'getData("text/html")' not in looked and "getData('text/html')" not in looked, name


def test_the_wiki_has_one_text_box():
    read = static_files()
    made = [name for name in WIKI_SCRIPTS for _ in re.finditer(r'\bh\(\s*"textarea"', read[name])]
    assert made == ["wikiedit.js"]  # the block view narrows the editor's own box, it makes no second one
    for part in ("setRangeText", "narrow(", "widen("):
        assert [name for name in WIKI_SCRIPTS if part in read[name]] == ["wikiedit.js"], part
    blocks = read["wikiblocks.js"]
    assert not re.search(r'\bh\(\s*"input"', blocks) and not re.search(r"\.value\s*=(?!=)", blocks)


def test_blocks_carry_their_last_line():
    read = static_files()
    body = read["markdown.js"]
    body = body[body.index("function parseBlocks("):body.index("const asIs")]
    assert body.count("blocks.push(") == 1
    call = call_text(body, body.index("(", body.index("blocks.push(")))
    assert "line:" in call and "end:" in call
    assert 'setAttribute("data-end"' in read["wikiview.js"]


def test_the_block_view_is_the_default_editing_mode():
    wiki = static_files()["wiki.js"]
    assert '[["read", "읽기"], ["block", "편집"], ["edit", "코드편집"], ["split", "나란히편집"]]' in wiki
    assert 'let lastMode = "block";' in wiki


def test_both_sides_of_the_split_view_edit_with_one_text_box():
    read = static_files()
    wiki, view = read["wiki.js"], read["wikiview.js"]
    assert "onLine(Number(block.getAttribute(\"data-line\")), e.target)" in view
    assert "onLine: (line, target) => takeBlocks(edit, line, target)" in wiki
    for name in ("takeBlocks", "takeSource"):
        body = wiki[wiki.index(f"function {name}("):]
        body = body[:body.index("\n}\n")]
        # the side changes only after an IME composition, on the page it was clicked on, once per click
        assert "edit.ed.core.later(() => {" in body and "!current(edit)" in body and "edit.dead" in body
    # the source on the right of the page is read-only and shows the text as it will be saved
    mirror = wiki[wiki.index("function mirrorOf("):wiki.index("function mirrorLater(")]
    assert '"aria-readonly": "true"' in mirror and "edit.blocks.settled()" in mirror and "box.textContent = text;" in mirror
    assert "if (edit) edit.pair = false;" in wiki   # any mode chosen leaves the pair
    assert "modeSeg(paired(edit) ? \"split\" : view)" in wiki


def test_block_keys_wait_for_the_ime():
    text = static_files()["wikiblocks.js"]
    bodies = re.findall(r'addEventListener\("keydown", \(e\) => \{\s*([^\n]*)', text)
    assert bodies and len(bodies) == text.count('"keydown"')
    assert all(line.startswith("if (e.isComposing || e.keyCode === 229) return;") for line in bodies)
    assert "ed.core.later(" in text


JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def test_a_changed_cell_keeps_its_escapes():
    text = static_files()["wikiblocks.js"]
    # a bar is escaped only when it is bare: `\\|` (an escaped backslash, then a bar) must not open a column
    assert 'replaceAll("\\\\|", "|")' not in text and "tables.cellText(" not in text
    start = text.index("export function cellSource(")
    body = text[start:text.index("\n}\n", start) + 2].replace("export ", "")
    if not JSC.exists():
        pytest.skip("no JavaScript engine here; the source checks above still ran")
    cases = {"a | b": "a \\| b", "a\\|b": "a\\|b", "C:\\\\": "C:\\\\", "C:\\\\|x": "C:\\\\\\|x",
             " two\nlines ": "two lines", "x\\": "x\\", "`p\\|q`|": "`p\\|q`\\|"}
    script = body + "\n" + "".join(f"print(JSON.stringify(cellSource({json.dumps(k)})));\n" for k in cases)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "cell.js"
        path.write_text(script, encoding="utf-8")
        out = subprocess.run([str(JSC), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    assert [json.loads(line) for line in out.splitlines()] == list(cases.values())


def test_ctrl_s_while_composing_saves_once_the_syllable_is_whole():
    wiki = static_files()["wiki.js"]
    body = wiki[wiki.index("function onKeys(e)"):]
    body = body[:body.index("\n}\n")]
    guard = body[body.index("if (e.isComposing || e.keyCode === 229) {"):]
    guard = guard[:guard.index("\n    return;\n  }")]
    assert 'e.code === "KeyS"' in guard and "e.preventDefault();" in guard and "saveKey(edit);" in guard
    assert "new Promise((resolve) => edit.ed.core.later(async () => {" in wiki  # saveNow waits for the composition to end


def test_a_new_block_never_goes_above_the_title_line():
    text = static_files()["wikiblocks.js"]
    assert "addAt(0, true)" not in text and "addAt(offsetOfLine(v, lineOf(first)), true)" in text


def test_data_js_has_no_path_in_urls():
    text = static_files()["data.js"]
    allowed = {"/api/status", "/api/data", "/api/data?usage=1", "/api/data/check", "/api/data/recover",
               "/api/data/move", "/api/data/move/cancel", "/api/data/browse", "/api/data/previous/delete"}
    found = re.findall(r"[\"'`](/api/[^\"'`]*)[\"'`]", text)
    assert set(found) <= allowed and {"/api/data/check", "/api/data/move", "/api/data/browse"} <= set(found)
    assert not re.search(r"`/api/|\$\{[^}]*\}[^`\"']*/api/", text)  # no template string builds an address
    assert not re.search(r"[\"']/api/[^\"']*[\"']\s*\+|\+\s*[\"']/api/", text)  # nor a concatenation
    for call in re.finditer(r"\bfetch\(", text):
        assert call_text(text, call.end() - 1) == "(url, options)"  # the one request goes through `call`
    assert "location.hash" not in text and "location.search" not in text and "URLSearchParams" not in text


def test_move_screen_copy_present():
    text = static_files()["data.js"]
    for sentence in ("위치 고르기", "\"확인\"", "옮기는 중", "완료", "옮기기 시작", "옮기는 중입니다. 이 창과 askdb를 닫지 마세요.",
                     "옮기지 못했습니다. 원래 위치 그대로입니다.", "이전 사본 삭제…", "폴더 찾기…", "이 폴더 선택",
                     "다른 위치로 옮기기…", "옮기기를 취소할까요?", "새 위치에 복사하던 파일은 지웠습니다.",
                     "지우지 못한 파일이 있습니다", "옮겼습니다", "취소하고 원래대로", "이전 위치로 되돌리기",
                     "옮긴 위치를 찾을 수 없습니다.", "이전 사본을 지웠습니다.", "이전 폴더의 askdb 데이터를 지웁니다. 되돌릴 수 없습니다.",
                     "옮기지 않은 사본(저장소·웹사이트·분석 DB)도 지우기", "남긴 파일", "(옮긴 뒤 새로 생긴 파일)", "aria-current"):
        assert sentence in text, sentence
    assert 'role: "listbox"' in text and 'role: "option"' in text and 'aria-valuenow' in text


def test_first_run_copy_present():
    text = static_files()["data.js"]
    for sentence in ("데이터를 어디에 둘까요?", "프로젝트, 대화, 올린 파일, 위키, 백업이 이 폴더에 저장됩니다.",
                     "AI 연결 설정과 API 키는 여기에 들어가지 않고 이 컴퓨터에만 남습니다.", "기본 위치", "다른 폴더",
                     "이 위치 사용", "이 데이터 열기", "나중에 설정에서 바꿀 수 있습니다.", "폴더 경로", "알고 있습니다",
                     "새로 만듭니다", "빈 폴더입니다", "저장 위치를 열 수 없습니다", "다시 확인", "다른 위치 선택…",
                     "기본 위치로 시작", "이 폴더를 그대로 사용", "옮긴 위치 열기",
                     "기본 위치로 시작해도 ${setup.path} 의 데이터는 그대로 있습니다. 다시 연결한 뒤 설정에서 돌아갈 수 있습니다.",
                     "이 폴더는 ${setup.to} 로 옮겨졌습니다.", "위치를 바꿨습니다. 화면을 다시 엽니다.",
                     "먼저 끝내거나 중지해야 하는 작업이 있습니다.", "다른 위치 사용…", "기본 위치로",
                     "지금 데이터는 옮기지 않습니다. 고른 폴더의 데이터(없으면 빈 상태)로 바뀝니다.",
                     "여기에 들어가지 않는 것", "계산 중…", "계산하지 못했습니다"):
        assert sentence in text, sentence


def test_backup_folder_copy_present():
    read = static_files()
    text, app = read["settings.js"], read["app.js"]
    for sentence in ("백업 폴더", "바꾸기…", "기본으로", "지금 옮기기", "다른 폴더의 백업에서 복원", "찾기", "검사",
                     "검사했습니다: 이상 없음", "검사했습니다: 파일이 깨졌습니다", "이 폴더에 askdb 백업 파일이 없습니다.",
                     "백업 폴더를 바꿨습니다.", "연결됨", "남은 공간", "연결할 수 없음", "이 컴퓨터", "개를 남깁니다.",
                     "자동 백업은 최근 ", "지금 있는 백업 ${count}개는 옮기지 않습니다. 이전 폴더에 그대로 있습니다: ",
                     "파일이 깨지지 않았는지만 확인합니다. 누가 내용을 바꿨는지는 알 수 없고, 백업은 암호화되지 않습니다.",
                     "백업 폴더에 연결할 수 없어 이 컴퓨터에 ${waiting}개를 만들어 두었습니다. 연결되면 옮깁니다."):
        assert sentence in text, sentence
    assert "다른 폴더의 백업에서 복원" in app and "이 폴더에 askdb 백업 파일이 없습니다." in app and "/api/backups/scan" in app
    for name in ("settings.js", "app.js"):  # a folder is only ever in a request body: the addresses are fixed strings
        assert not re.search(r"`/api/backups[^`]*\$\{", read[name]) and not re.search(r"[\"']/api/backups[^\"']*[\"']\s*\+", read[name]), name
    assert 'purpose: "backup"' in text and '"/api/data/backup"' in text


def test_export_copy_present():
    read = static_files()
    text, app = read["settings.js"], read["app.js"]
    for sentence in ("다른 PC로 내보내기…", "위키", "대화 (질문, 답, 조회 결과가 암호화 없이 들어갑니다)", "올린 파일 (원본 그대로)",
                     "리포트 파일", "내보냈습니다: ${folder}${sep}${file} (", "폴더 경로 복사", "내보내기", "내보내지 못했습니다.",
                     "API 키와 AI 연결 설정은 들어가지 않습니다. 새 PC에서 다시 연결하세요.",
                     "폴더 자료는 원본이 들어가지 않습니다. 새 PC에서 폴더를 다시 연결합니다.",
                     "가져왔습니다. 폴더 자료 ${count}개를 이 PC의 폴더에 연결하세요.", "자료 폴더 연결"):
        assert sentence in text or sentence in app, sentence
    assert "가져왔습니다. 폴더 자료 ${count}개를 이 PC의 폴더에 연결하세요." in app  # the first screen says it too
    for sentence in ("다른 PC에서 쓰던 askdb를 옮기려면", "이전 PC: 설정 › 백업과 복원 › 다른 PC로 내보내기 (프로젝트마다)",
                     "만들어진 zip 파일을 이 PC로 복사", "아래에 그 폴더를 적고 [찾기] → 가져올 파일 선택",
                     "설정 › AI 연결에서 다시 연결 (API 키는 옮겨지지 않습니다)", "폴더 자료가 있으면 [자료 폴더 연결], 그다음 [지금 동기화]"):
        assert sentence in app, sentence
    assert '"/api/backups/target"' in text and "`${base}/export`" in text  # a folder is only in a request body
    assert not re.search(r"`/api/backups[^`]*\$\{", text) and 'toast("내보냈습니다' not in text


def test_repoint_copy_present():
    read = static_files()
    data, sources = read["data.js"], read["sources.js"]
    for sentence in ("자료 폴더 다시 연결", "앞부분 한꺼번에 바꾸기", "적용", "(없는 폴더에만 적용합니다. \\\\ 와 / 는 알아서 맞춥니다.)",
                     "자료", "등록된 경로", "상태", "새 경로", "폴더 없음", "있음", "(그대로)", "취소", "저장",
                     "저장한 뒤 동기화해야 새 폴더의 내용으로 바뀝니다.", "자료 폴더를 바꿨습니다. 동기화하면 반영됩니다."):
        assert sentence in data, sentence
    assert "`${base}/sources/paths`" in data and "`${url}/fill`" in data
    assert not re.search(r"[\"']/api/[^\"']*[\"']\s*\+", data) and "location.hash" not in data  # no path in an address
    assert "자료 폴더 다시 연결" in sources and "폴더가 없습니다." in sources and "repointDialog" in sources
    assert "자료 폴더 다시 연결" in read["settings.js"] or "repointDialog(project())" in data  # also from 저장 위치
    assert "storageCard(storageEl, " in read["settings.js"]


def test_repo_js_has_no_inner_html_or_inline_style():
    read = static_files()
    text, css = read["repo.js"], read["repo.css"]
    for banned in BANNED:
        assert banned not in text, banned
    assert "localStorage" not in text and "window.open" not in text
    assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty", text)  # classes and <progress>, never inline style
    assert not re.search(r"https?://|document\.createElement", text)  # no address; elements only through h()
    assert 'h("progress"' in text and "<progress" not in text
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)  # tokens only, no colours
    assert re.search(r"[\uac00-\ud7a3]", text)  # the words are Korean
    assert 'th", { scope: "col"' in text and 'role: "region"' in text and "<fieldset" not in text and '"fieldset"' in text
    assert 'aria-live="polite"' in read["index.html"]  # the toasts of a publish go through this region
    assert '{ class: "repo-line", role: "status" }' in text  # a change of state is announced
    assert "동기화하면 반영됩니다" in text and "app.state.project?.warehouse?.exists" in text
    assert text.count('start("이어서 받기")') == 2  # stopped/partial and limit
    assert "다른 저장소를 받는 중이라 끝나면 받기 시작을 누르세요" in text and "c.data.started === false" in text
    assert "다른 저장소를 받는 중이라 잠시 뒤 받습니다" in text and "watch.checked_at" in text


def test_repo_files_are_wired_into_the_page_the_sources_and_the_status_bar():
    read = static_files()
    page, sources, app, ask = read["index.html"], read["sources.js"], read["app.js"], read["ask.js"]
    assert 'href="/static/repo.css"' in page and 'id="sb-repo"' in page
    assert 'import * as repo from "./repo.js";' in sources
    assert "repo.mount(" in sources and "repo.reset()" in sources
    assert "모든 브랜치와 전체 이력을 곧 받습니다" in sources  # a new repository is analysed without a further step
    assert "repo.init(" in sources
    assert "paintRepo" in app and "repo.toast" in app and 'toast(repo.toast.text)' in app
    assert 'import * as' not in read["repo.js"]  # it takes the app from init(), as the other modules do
    # the starters appear only with the repository tables, in the fixed order
    group = ask[ask.index("const REPO_ASKS"):ask.index("// What a conversation is while it loads")]
    order = [group.index(text) for text in ("월별 커밋 수와 기여자 수 추이를 보여줘", "오래 방치된 브랜치를 찾아줘",
                                             "한 사람에게 변경이 몰린 폴더를 찾아줘")]
    assert order == sorted(order) and 'names.has("git_commits")' in group and '"저장소 분석"' in group


def test_the_cost_dialog_says_what_the_design_says():
    text = static_files()["repo.js"]
    for words in ("저장소의 전체 이력을 받습니다", "지금 캐시", "남은 디스크", "전체 크기는 받아 봐야 알 수 있습니다. 보통 수 분, 큰 저장소는 한 시간 이상 걸립니다.",
                  "받는 동안에도 질문할 수 있고, 언제든 중지했다가 이어서 받을 수 있습니다.", "를 넘으면 자동으로 멈춥니다.", "한도 바꾸기",
                  "원격 저장소는 읽기만 합니다. 아무것도 올리거나 바꾸지 않습니다.", "받기 시작", "취소", "다시 시도",
                  "이메일 주소가 웨어하우스와 AI 모델로 전송되는 답에 포함될 수 있습니다", "전체 이력 분석 켜기",
                  "최근 2,000개 커밋, 기본 브랜치만 분석합니다", "캐시를 지우고 다시 받습니다 (지금 캐시", "캐시 지우고 다시 받기"):
        assert words in text, words
    assert "disabled: true" in text and "yes.disabled = false" in text  # the button waits for the estimate


def function_of(text, name):
    start = re.search(rf"(?m)^(?:async )?function {name}\(", text).start()
    return text[start:text.index("\n}\n", start)]


def test_the_wiki_saves_by_itself():
    wiki, app = static_files()["wiki.js"], static_files()["app.js"]
    for gone in ("저장 안 함", "wk-leave-save", "먼저 저장하세요", "초안 보관됨", "변경 취소"):
        assert gone not in wiki, gone
    for part in ("keepalive", "visibilitychange", "pagehide", "SAVE_AFTER = 2000", "SAVE_MOST = 15000"):
        assert part in wiki, part
    for words in ("저장됨", "고치는 중…", "저장 중…", "동기화가 끝나면 저장합니다", "저장하지 못했습니다 · 다시 시도 중",
                  "저장 멈춤 · 다른 곳에서 바뀌었습니다", "AI 제안 확인 중 · 저장 전", "임시 보관", "이 창에만 있습니다"):
        assert words in wiki, words
    assert "keepalive" in function_of(app, "api")
    # a timer never settles the text box: it may run during a composition and with a cell open
    for name in ("autosave", "retry", "flushOut", "send_" if "function send_(" in wiki else "push", "plan"):
        assert "settle()" not in function_of(wiki, name), name
    assert "blocks.settle()" in function_of(wiki, "saveNow")
    assert "markSaved" not in wiki  # it would scroll the text box at every save


def test_the_wiki_zoom_uses_one_custom_property_and_no_style_attribute():
    read = static_files()
    zoom = read["wikizoom.js"]
    assert 'setProperty("--wk-zoom"' in zoom and "passive: false" in zoom
    for part in ('setAttribute("style"', "cssText", ".style.zoom", "innerHTML"):
        assert part not in zoom, part
    assert "zoom:var(--wk-zoom" in read["wiki.css"]
    for name in ("wikifind.js", "wikizoom.js"):
        assert not re.search(r"\bstyle\s*[:=]", read[name]) and "innerHTML" not in read[name], name
    assert "new RegExp(" not in read["wikifind.js"]   # what is typed is only compared


def test_the_keys_dialog_says_what_a_page_cannot_take():
    wiki = static_files()["wiki.js"]
    for line in ("Ctrl+N, Ctrl+T, Ctrl+W는 브라우저의 키라서 askdb가 쓸 수 없습니다. 새 노트는 Alt+Shift+N입니다.",
                 "문서가 열려 있는 동안 Ctrl + +/−/0 과 Ctrl + 휠은 문서 글만 키웁니다. 화면 전체는 브라우저 메뉴의 확대/축소로 바꿉니다.",
                 "편집에서는 본문을 직접 고칩니다. 전체 선택을 한 번 더 누르면 복사할 수 있도록 문서 전체를 선택합니다."):
        assert line in wiki, line


def test_spreadsheet_cells_paste_as_text_not_as_their_picture():
    """Excel puts a bitmap of the selection next to its text: the text decides before the files do.
    (Simulated clipboards only: real Excel is checked by hand.)"""
    paste = static_files()["wikiedit.js"].split("function onPaste(e)", 1)[1].split("\n  }\n", 1)[0]
    assert paste.index("const sheet") < paste.index("takeFiles(files")
    assert "files.length && !sheet" in paste and "tables.isSheet(text" in paste and "parseGrid(text)" in paste
    rule = static_files()["wikitable.js"]
    assert "export const isSheet" in rule and "<table[\\s>]" in rule


def test_the_ai_modules_cannot_write():
    for name in ("wiki_ai.py", "web_wiki_ai.py"):
        source = (web.STATIC.parent / name).read_text(encoding="utf-8")
        for word in ("write_file", "write_json", "write_private", ".act(", "save_page", "new_note", "draft_put",
                     "hub.edit", "model.patch", "wiki.index"):
            assert word not in source, (name, word)
        assert not re.search(r"(?<![\w.])open\(|\.open\(|write_text|write_bytes|unlink", source), name


def test_the_ai_dialog_only_proposes():
    text = static_files()["wikiai.js"]
    made = [found.start() for found in re.finditer(r'\bh\(\s*"textarea"', text)]
    assert len(made) == 1 and '"wa-ask"' in call_text(text, text.index("(", made[0]))
    for part in ("/wiki/pages", "/wiki/drafts", "/tree/", '"save"', "applyDoc(", "setRangeText", ".ed.",
                 "contenteditable", "innerHTML"):
        assert part not in text, part
    bodies = re.findall(r'addEventListener\("keydown", \(e\) => \{\s*([^\n]*)', text)
    assert bodies and all(line.startswith("if (e.isComposing || e.keyCode === 229) return;") for line in bodies)
    # the focus goes to the proposal, never to 적용, and no submit button stands for it
    assert text.count('type: "submit"') == 1 and '"data-key": "wa-go"' in text


def test_the_ai_dialog_can_refer_to_chats():
    text = static_files()["wikiai.js"]
    for part in ('"/chats"', "참고 대화", "wa-chat-pick", "지금 열려 있는 대화", "chatOffer()", "CHAT_WORD",
                 "chats: talked().map", "wa-offer-skip", "잘림", "app.state.cid"):
        assert part in text, part
    assert "attachment" not in text and "result.rows" not in text


def test_the_ai_job_runs_in_the_background():
    text = static_files()["wikiai.js"]
    ask = text[text.index("export async function openAssist("):].split("\n}\n", 1)[0]
    # closing the dialog cancels nothing, and what was typed is kept as a draft of the request
    assert "closed = true;" in ask and "drafts.set(keyOfDraft, ask)" in ask and "discard(" not in ask
    assert "프로젝트마다 한 번에 하나만" not in text and "한 문서에는 한 번에 하나만" in text
    jobs = static_files()["aijobs.js"]
    for words in ("AI 제안 도착", "AI 작성 중", "앱이 다시 시작되어", "검토하기", "진행 중"):
        assert words in jobs, words


def test_the_ai_words_are_in_place():
    text = static_files()["wikiai.js"]
    for words in ("AI는 제안만 합니다. 적용을 눌러도 저장하기 전에는 문서가 바뀌지 않습니다.",
                  "askdb가 계산한 비교입니다. 모델이 쓴 diff가 아닙니다.", "보내는 것:"):
        assert words in text, words
    for name in ("wikiai.js", "wikitree.js", "wiki.js"):
        for brand in ("Claude", "Anthropic", "GPT", "Gemini"):
            assert brand not in static_files()[name], (name, brand)


def test_a_proposal_is_written_only_after_the_persons_press():
    wiki = static_files()["wiki.js"]
    body = function_of(wiki, "push")
    assert body.index("held(edit)) return false") < body.index("app.api(")   # the one gate of every save
    assert wiki.count('action: "save"') == 2   # `push`, and `poke` with the text the file already has
    assert "text: edit.sent" in function_of(wiki, "poke")
    assert wiki.count("ai: edit.ai,") == 1 and "ai: edit.ai," in body
    assert "held(edit)) { if (!edit.draftAt) putDraft(edit, true); return; }" in function_of(wiki, "flushOut")
    for name in ("autosave", "retry", "flushOut", "poke", "flush", "guardLeave", "leave", "reset"):
        if re.search(rf"(?m)^(?:export )?(?:async )?function {name}\(", wiki):
            assert "asked = true" not in wiki[wiki.index(f"function {name}("):].split("\n}\n", 1)[0], name
    assert wiki.count("edit.asked = true") == 1 and "how.hand" in function_of(wiki, "saveNow")
    assert wiki.count("hand: true") == 1 and "hand: true" in function_of(wiki, "saveKey")


def test_a_held_page_renamed_is_not_left_and_its_title_survives_undoing_the_proposal():
    wiki = static_files()["wiki.js"]
    # renamed or moved while its proposal is held: going to its new address asks nothing ("저장하지 못한 글이 있습니다")
    guard = function_of(wiki, "guarded")
    assert "edit.path !== to" in guard and "guardLeave(list())" in guard
    # 되돌리기 undoes down to the proposal; a rename's `# title` line made since is put back as the page is named now
    undo = function_of(wiki, "undoProposal")
    assert undo.index("const titled") < undo.index("edit.ed.core.undo()") < undo.index("retitleText(edit, [first.slice(2), edit.title])")


def test_pictures_are_edited_without_new_permissions():
    """A canvas and a fetch body: no blob or data address, no style attribute, no change of the page's policy."""
    read = static_files()
    for name in ("wikiimage.js", "wikipaint.js"):
        text = read[name]
        for banned in ("createObjectURL", "blob:", "toDataURL", "data:", "new Worker"):
            assert banned not in text, (name, banned)
        assert not re.search(r"\.style\.(?!setProperty)", text), name
    assert "img-src 'self' data:; " in web.HEADERS["Content-Security-Policy"]


def test_a_picture_is_hidden_in_its_pixels():
    paint = static_files()["wikipaint.js"]
    body = paint[paint.index("export function paint("):paint.index("// --- loading")]
    # solid is opaque black on whole pixels and is drawn after every mosaic; a mosaic clears before it draws
    assert 'ctx.fillStyle = "#000000";' in body and "wholeRect(m)" in body
    assert body.index('m.kind === "mosaic"') < body.index('m.kind !== "solid"')
    assert "ctx.clearRect(x, y, w, hi);" in paint and "filter" not in body
    # what is saved is drawn anew from the canvas: no bytes of the original travel with it
    encode = paint[paint.index("export async function encode"):paint.index("// --- the dialog")]
    assert "blobOf(" in encode and "toBlob" in paint and "arrayBuffer" not in encode and "fetch" not in encode


def test_the_picture_screens_say_what_the_design_says():
    read = static_files()
    text = "".join(read[name] for name in ("wikiimage.js", "wikipaint.js", "wiki.js", "wikitree.js"))
    for words in ("이 그림은 여기서 고칠 수 없습니다. 마크다운에서 고치세요.", "대체 글이 없으면 화면 낭독기가 그림을 설명하지 못합니다.",
                  "원본 그림 지우기", "원본을 지우지 않으면 가리기 전 그림이 그대로 남습니다.",
                  "모자이크는 글자를 완전히 숨기지 못할 수 있습니다. 비밀번호나 주민등록번호는 '칠해서 가리기'를 쓰세요.",
                  "지워지지 않는 것: 이미 만든 백업과 내보내기 파일", "움직이는 그림입니다. 고치면 첫 장면만 남는 멈춘 그림이 됩니다.",
                  "고친 내용을 버릴까요?", "그림은 바꿨지만 원본을 지우도록 표시하지 못했습니다.", "지우기를 기다리는 원본 그림"):
        assert words in text, words
    handle = read["wikiimage.js"]
    for part in ('role: "slider"', '"aria-valuemin"', '"aria-valuemax"', '"aria-valuenow"', '"aria-valuetext"'):
        assert part in handle, part
    assert re.search(r'h\("canvas", \{[^}]*tabindex: "0"[^}]*"aria-label"', read["wikipaint.js"])


def test_a_held_text_is_never_saved_for_a_picture():
    wiki = static_files()["wiki.js"]
    assert "edit.hold || held(edit)" in wiki
    erase = function_of(wiki, "eraseOriginal")
    assert erase.index("eraseBlock(edit)") < erase.index("await change()") < erase.index("/retire") < erase.index("saveNow(edit")
    assert "await edit.flight" in erase[:erase.index("await change()")]


def test_an_original_is_never_erased_behind_a_text_the_server_cannot_see():
    """Review of picture editing: the original stays when this page names it in a way the drawn page hides (`\\.`), when
    another page open here holds it in a text that is not saved, and when a later change is applied without the tick."""
    read = static_files()
    image, wiki = read["wikiimage.js"], read["wiki.js"]
    assert 'stays: swapAll(before, host.rel(), found.name, "x").includes(found.name.split(".")[0]),' in image
    erase = function_of(wiki, "eraseOriginal")
    assert erase.index("(e.hold || held(e)) && pending(e) && e.ed.value().includes(stem)") < erase.index("await change();")
    assert erase.index("saveNow(e)") < erase.index("/retire`")
    assert "if (others)" not in erase   # pages typed in are saved first in either case
    assert "host.keep(found.name)" in image and "/keep`" in wiki


def test_the_html_document_card():
    read = static_files()
    view = read["wikiview.js"]
    frame = view[view.index('h("iframe"'):]
    frame = call_text(frame, frame.index("("))
    assert 'sandbox: ""' in frame and 'referrerpolicy: "no-referrer"' in frame and "allow-" not in view
    for name in ("wikiview.js", "wikitree.js", "wiki.js"):
        assert "_blank" not in read[name], name   # an uploaded file is never opened in a tab of its own
    for words in ("올린 HTML 문서 · 스크립트와 외부 자원은 차단됩니다", "문서 안의 링크는 열리지 않습니다.",
                  "HTML 문서 안을 클릭한 뒤에는 Ctrl+휠이 듣지 않습니다.", "파일 하나에 모두 들어 있는 HTML만 그대로 보입니다."):
        assert words in view, words
    assert "application/octet-stream" in read["app.js"]


def test_the_menu_rows_and_the_first_is_called_conversation():
    read = static_files()
    page, app, sources = read["index.html"], read["app.js"], read["sources.js"]
    menu = re.search(r'<nav id="tabs".*?</nav>', page, re.S).group(0)
    assert re.findall(r'<a data-view="(\w+)"', menu) == ["ask", "dash", "wiki", "calendar", "stickies", "sources", "agent", "hub", "stats", "settings"]
    assert re.findall(r'<span class="label">([^<]*)</span>', menu) == ["대화", "대시보드", "위키", "달력", "포스트잇", "자료", "에이전트", "중계 서버", "통계", "설정"]
    assert 'ask: "대화"' in app and "대화, 답변 중" in app and "질문, 답변 중" not in app
    assert "설정, 기준 확인 필요" not in app and 'go("sql"' not in sources
    assert "기준과 도구" not in read["settings.js"] and "정의 검수" not in read["evals.js"]
    assert 'name === "review"' in app and '"evals" : "settings"' in app
    assert "a[data-view=sql]" not in read["shell.css"]
    # where the word means the question itself it stays
    assert '"aria-label": "질문"' in read["ask.js"] and "다시 질문" in read["ask.js"] and "질문하러 가기" in read["sources.js"]


def test_views_without_a_menu_row_keep_their_addresses():
    app = static_files()["app.js"]
    section = re.search(r"const SECTION = \{(.*?)\};", app, re.S).group(1)
    marked = dict(re.findall(r'(\w+): "(\w+)"', section))
    assert marked == {"ask": "ask", "dash": "dash", "sources": "sources", "files": "sources", "diff": "sources", "agent": "agent", "hub": "hub", "stats": "stats", "calendar": "calendar", "stickies": "stickies", "wiki": "wiki",
                      "settings": "settings", "evals": "settings", "sql": "settings"}
    views = re.search(r"const VIEWS = \{(.*?)\};", app, re.S).group(1)
    assert set(re.findall(r"(\w+):", views)) == set(marked)
    assert 'const parts = view === "evals" ? ["review", "evals"] : view ? [view] : [];' in app


def test_the_sidebar_has_one_slot_for_each_menu_row():
    read = static_files()
    page, app = read["index.html"], read["app.js"]
    assert re.findall(r'<div class="pn" data-sec="(\w+)"', page) == ["ask", "dash", "wiki", "calendar", "stickies", "sources", "agent", "hub", "stats", "settings"]
    # Tab goes project, menu, panel, foot, main
    order = [page.index(mark) for mark in ('id="projbtn"', 'id="tabs"', 'id="panel"', 'id="statusbar"', 'id="main"')]
    assert order == sorted(order)
    for name in ("sources.js", "settings.js"):
        assert "app.pane(" in read[name], name
    assert 'slotOf("ask")' in app and ".pn[hidden]" in read["shell.css"]
    assert "(hover:none)" in read["shell.css"]


def test_the_wiki_list_stands_in_the_sidebar():
    read = static_files()
    app, wiki = read["app.js"], read["wiki.js"]
    assert "1600px" not in app and 'const LIST_VIEWS = new Set(["sql", "diff"]);' in app
    assert 'app.pane("wiki", side, grid)' in wiki and ".wk.pn-away" in read["wiki.css"]
    assert wiki.count("app.openSide()") >= 3 and "목록 열기" in wiki
    assert ":root:not([data-rail]) .only-rail" in read["shell.css"]


def test_the_file_tree_stands_in_the_sidebar():
    read = static_files()
    files = read["files.js"]
    assert 'app.pane("sources", side, grid, { view: "files" })' in files and "app.openSide()" in files
    assert ".fv.pn-away" in read["files.css"] and ".pn .fv-side" in read["files.css"]


def test_advanced_off_draws_no_sql():
    read = static_files()
    app, ask = read["app.js"], read["ask.js"]
    assert "고급 기능 표시" in read["settings.js"] and 'if (name === "advanced") return value !== false;' in app  # on by default
    for name in ("ask.js", "files.js", "evals.js"):
        assert "advanced()" in read[name], name
    # the 근거 panel: SQL only through `parts.sql`, which is the switch
    parts = ask[ask.index("function basisParts"):]
    assert "sql: app.advanced()" in parts[:parts.index("// --- charts")]
    panel = read["basis.js"][read["basis.js"].index("export function fillPanel"):]
    assert "parts.sql ? entry.queries || [] : []" in panel and "const sql = parts.sql && entry.sql;" in panel
    assert 'go("sql"' not in read["sources.js"]
    route = app[app.index("async function route"):app.index("function enter")]
    assert '!advanced() && (view === "sql" || view === "evals")' in route and "고급 기능이 꺼져 있습니다." in route
    # hidden means not drawn, not hidden by a style sheet
    for name, text in read.items():
        if name.endswith(".css"):
            assert "data-advanced" not in text, name
    for address in ("markdown${query}", "deck?block=auto", "deck.pptx?block=auto",
                    "deck?block=${index}", "deck.pptx?block=${index}"):
        assert re.search(r"sqlFree\(`[^`]*" + re.escape(address) + "`", ask), address
    assert app.count("sqlFree(`") == 2  # the two exports of a conversation


def test_the_export_link_follows_the_advanced_switch():
    # The head's 내보내기 is an <a href> built once per head key: without the switch in the key, turning it off
    # left `export.md` (with SQL) in the link until something else rebuilt the head (found in a browser).
    ask = static_files()["ask.js"]
    head = ask[ask.index("function paintHead"):ask.index("if (key === headKey) return;")]
    assert "app.advanced()" in head.split("const key =", 1)[1]
    assert 'href: app.exportUrl(cid)' in ask


def test_advanced_off_takes_the_sql_screen_out_of_the_page():
    # The SQL screen and 답변 평가 are built once; a query opened there stayed in the hidden section after the switch
    # went off (found in a browser). Off, their content is held outside the page; on, it is put back.
    app = static_files()["app.js"]
    stow = app[app.index("function stowAdvanced"):app.index("function applyAdvanced")]
    assert "createDocumentFragment()" in stow and "section.childNodes" in stow and "section.append(stowed.get(view))" in stow
    assert 'const ADVANCED_VIEWS = ["sql", "evals"];' in app
    apply = app[app.index("function applyAdvanced"):app.index("// --- requests")]
    assert apply.count("stowAdvanced();") == 1
    start = app[app.index("async function start"):]
    assert start.index("module.init(app)") < start.index("stowAdvanced();")


def test_the_wiki_proposal_is_drawn_as_text_and_written_only_on_a_press():
    read = static_files()
    notes, ask = read["wikinotes.js"], read["ask.js"]
    assert 'import * as wikinotes from "./wikinotes.js"' in ask and "wikinotes.box(entry" in ask
    for label in ('"aria-label": "위키 문서 제안"', '만들기에 넣기', '"제목"', '"폴더"', 'role: "status"'):
        assert label in notes, label
    assert notes.count('"POST"') == 1 and '() => make(root), {' in notes and notes.count("make(root)") == 2  # one way to write: the button
    assert "body" not in re.search(r"const items = picked\.map[\s\S]*?\}\);", notes)[0]


def test_a_later_turn_is_not_made_an_evaluation_case_unasked():
    read = static_files()
    assert 'check("평가 문항에 추가", "fix-eval", !(turn > 1))' in read["correct.js"]
    assert "correct.open(cid, entry, turn)" in read["ask.js"] and "꺼 두었습니다" in read["correct.js"]


def test_templates_are_offered_where_notes_are_made():
    read = static_files()
    assert "templateField(" in read["wikitree.js"] and "template: template.value()" in read["wikitree.js"]
    assert "템플릿으로 저장" in read["wiki.js"] and "템플릿 관리" in read["wikitemplates.js"]


def test_the_link_graph_draws_with_dom_calls_and_no_styles():
    read = static_files()
    for name in ("wikigraph.js", "wikigraphlayout.js"):
        assert "style=" not in read[name] and ".style" not in read[name], name
    assert "createElementNS" in read["wikigraph.js"] and "목록으로 보기" in read["wikigraph.js"]
    layout = read["wikigraphlayout.js"]
    assert "Math.random" not in layout and "document" not in layout


def test_diagrams_are_pictures_drawn_by_the_server():
    read = static_files()
    assert "diagramNode(app, code" in read["wiki.js"] and "ctx.diagram(block.text, block.lang)" in read["markdown.js"]
    assert "data:image/svg+xml;base64," in read["wikidiagram.js"] and "innerHTML" not in read["wikidiagram.js"]


def test_comments_mark_words_without_touching_the_text():
    read = static_files()
    assert "createComments(" in read["wiki.js"] and 'CSS.highlights.set("wk-comment"' in read["wikicomments.js"]
    assert "::highlight(wk-comment)" in read["wiki.css"]


def test_a_returned_file_can_become_a_change_request():
    read = static_files()
    assert "requestFromFile(app, page.path" in read["wiki.js"] and "고른 부분 반영" in read["wikirequests.js"]


def test_read_words_are_shown_as_text_only():
    read = static_files()
    assert "openReadText(app" in read["wiki.js"] and "innerHTML" not in read["wikireadtext.js"]
    assert "틀릴 수 있습니다" in read["wikireadtext.js"]


def test_a_dialog_ignores_the_close_of_the_one_it_replaced():
    # `close` comes as a later task: a confirmation opened from inside another dialog got that one's
    # event and answered "no" while it was still on screen (휴지통 비우기 never emptied anything).
    # Checked in a headless browser when fixed; this keeps the shape.
    ui = static_files()["ui.js"]
    start = ui.index("export function openDialog")
    body = ui[start:ui.index("\nexport function", start + 1)]
    assert "if (turn === opened && dialog.open) return;" in body
    assert 'dialog.addEventListener("close", closed);' in body and "once: true" not in body


def test_a_conversation_opens_at_its_last_line():
    static = static_files()
    ask = static["ask.js"]
    # opening and coming back land at the last line (scrollbottom.js; test_scrollbottom_static.py), sending sticks
    assert re.search(r"function enter\(\) \{.{0,300}?\n  land\(\);\n  toScrollTarget\(\);", ask, re.S)
    assert "stick();  // whoever asks" in ask and "cache.scroll" not in ask and "showLatest" not in ask
    # late content is followed only while the reader has not gone up, and a link to one answer stays on it
    assert "const pin = new ResizeObserver(() => tail.grew());" in ask and "for (const box of [thread, ...boxes])" in ask
    assert re.search(r"tail\.release\(\);[^\n]*\n  target\.scrollIntoView", ask)
    assert '"맨 아래로"' in ask and ".thread.stuck{overflow-anchor:none}" in static["chat.css"]


def test_background_work_is_shown_on_every_page_and_never_silent():
    read = static_files()
    text, css, page, app, sources, ask = (read[n] for n in ("jobs.js", "jobs.css", "index.html", "app.js", "sources.js", "ask.js"))
    assert not re.search(r"\.style\b|\bstyle\s*[:=]|setProperty|innerHTML|Notification", text)  # no inline style, no OS prompt
    assert "@import" not in css and "url(" not in css and not re.search(r"#[0-9a-fA-F]{3,8}\b", css)
    assert 'href="/static/jobs.css"' in page and 'id="sb-jobs"' in page and 'id="dr-jobs"' in page and 'id="jobstrip"' in page
    assert 'import * as jobs from "./jobs.js";' in app and "jobs.init(app)" in app and "jobs.titlePrefix()" in app
    assert '"/api/jobs"' in text and "visibilitychange" in text and '"online"' in text and '"pageshow"' in text
    assert "서버와 연결이 끊겼습니다" in text and "초째 진행 없음" in text and "진단 정보 복사" in text
    assert "다른 메뉴로 가거나 창을 닫아도 멈추지 않습니다" in text and "창을 닫거나 새로 고치면 멈춥니다" in text
    assert "jobs.starting(" in sources and "jobs.refused(error)" in sources and "동기화를 시작하는 중" in sources
    assert "동기화 중에는 질문할 수 없습니다" not in ask and "데이터로 답합니다" in ask and "sync_note" in ask


def test_rows_go_into_an_app_only_after_a_warning_and_a_second_yes():
    text = static_files()["ask.js"]
    card = text[text.index("function appCard("):text.index("// --- the files behind an answer")]
    warning = ("이 앱이 표의 내용을 볼 수 있습니다. 앱이 악의적이면 인터넷 이름 조회를 통해 내용이 밖으로 나갈 수 있습니다. "
               "신뢰하는 앱에만 켜세요")
    assert warning in text and "APP_DATA_WARN" in card and "confirmDialog(" in card
    assert "appDataOk.has(key)" in card and "appDataOk.add(key)" in card and "dataBox.checked = false" in card
    assert '? stop() : begin()' in card and "if (appRunning.has(key)) begin();" in card


def test_a_spec_page_link_is_only_a_path_of_askdb():
    text = static_files()["spectrust.js"]
    pattern = re.search(r"const safeHref = \(href\) => \(/(.+?)/\.test", text)[1]
    for href, ok in (("/api/x", True), ("#p3", True), ("//evil.com", False), ("/\\evil.com", False),
                     ("https://evil.com", False), ("javascript:alert(1)", False)):
        assert bool(re.match(pattern, href)) is ok, href


def test_the_conversation_tree_is_sorted_in_bulk_and_the_model_only_proposes():
    tree, ai = static_files()["explorer.js"], static_files()["explorerai.js"]
    for needle in ('role: "tree"', '"aria-multiselectable"', "FINE.matches", "/bulk", "/bulk-delete", "/restore", '"F2"',
                   "Alt+↑", "Ctrl+X", "ex-drop-before", "ex-hole", "openOrganize(app)", "되돌리기"):
        assert needle in tree, needle
    assert 'app.state.mode === "desktop" && !editing' not in tree  # dragging is not for the desktop layout only
    # The proposal is read from `/chats/organize`; only `/chats/organize/apply` (after 적용) changes anything.
    assert ai.count("/organize/apply") == 1 and "how.apply(plan)" in ai and ai.index("how.apply(plan)") > ai.index("const plan = []")
    assert "제목과 첫 질문만" in ai and "‘적용’" in ai


def test_the_wiki_tree_picks_drags_and_proposes_like_the_conversation_tree():
    tree = static_files()["wikitree.js"]
    for needle in ("FINE.matches", "/tree/move-many", "/tree/delete-many", "/organize/apply", "openOrganize(app", "is-picked",
                   "wikiOpen", "wikiSort", "Ctrl+V"):
        assert needle in tree, needle
    assert 'app.state.mode === "desktop" && !row.pinned' not in tree
    assert "wiki.js" and "tree.bar" in static_files()["wiki.js"]


def test_a_sync_says_what_it_skipped_read_and_could_not_read():
    read = static_files()
    sources, jobs = read["sources.js"], read["jobs.js"]
    assert "function readingLine(stats)" in sources and "readingLine(stats) || filesLine(stats)" in sources
    assert "`변경 없음 ${num(" in sources and "개 건너뜀`" in sources and "`새로/바뀐 ${num(" in sources
    assert "`읽지 못함 ${num(" in sources and "개(다시 시도하지 않음, 파일이 바뀌면 다시 시도)`" in sources
    assert "`다음 동기화에 다시 시도 ${num(" in sources and "`읽은 양 ${upload.bytes(" in sources
    assert "s.reading && `읽음 ${num(" in jobs


def test_the_density_radios_change_the_density():
    """설정 › 화면 › 밀도 was drawn with an empty handler: choosing 촘촘하게 did nothing (0.8.6)."""
    text = static_files()["settings.js"]
    row = text[text.index('segment("density"'):]
    row = row[:row.index("),\n")]
    assert "app.chooseDensity(value)" in row and "() => {}" not in row
    app = static_files()["app.js"]
    assert "function chooseDensity(value)" in app and 'setPref("density"' in app


def test_mail_picker_folders_period_copy_and_detail():
    """Outlook 데이터 파일: 큰 파일은 폴더와 기간을 고르고, 사본은 서버가 허락할 때만, 오류는 자세히에."""
    read = static_files()
    pick, src = read["mailpick.js"], read["sources.js"]
    for part in ('"최근 12개월"', '"전체 기간"', "found.big_note", "found.copy_allowed", "skip_trash",
                 '"읽을 폴더"', "summary(\"자세히\")"):
        assert part in pick, part
    assert "from \"./mailpick.js\"" in src and "mail-scope" in src and "detailBox(box.detail" in src
    assert "mail_scope: mailboxPick.scope()" in src and "found.detail" in src
    assert '"denied"' in src  # a permission problem is a warning on the source
    assert "회사" not in pick


def test_every_module_of_the_page_parses():
    """A syntax error in one module stops the whole page (0.8.5's accesssettings.js had a stray ')')."""
    import shutil

    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
    node = shutil.which("node")
    if not jsc.is_file() and not node:
        pytest.skip("no JavaScript engine here")
    folder = Path(web.__file__).parent / "static"
    bad = []
    for path in sorted(folder.glob("*.js")):
        if jsc.is_file():
            done = subprocess.run([str(jsc), "-e", f"checkModuleSyntax(readFile({json.dumps(str(path))}))"],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        else:
            done = subprocess.run([node, "--check", "--input-type=module"], input=path.read_text(encoding="utf-8"),
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        if done.returncode != 0:
            bad.append(f"{path.name}: {(done.stdout + done.stderr).strip()[:200]}")
    assert not bad, bad


def test_the_layout_gate_is_adopted_by_one_line_where_tables_are_built():
    read = static_files()
    for name in ("ask.js", "ui.js", "wiki.js", "dashcards.js"):
        assert 'import { checkIn } from "./tableqa.js";' in read[name], name
        assert "checkIn(" in read[name], name
    assert 'href="/static/layoutqa.css"' in read["index.html"]
    # the repairs are classes and custom properties: nothing sets a style but a --property
    for name in ("layoutqa.js", "tableqa.js", "wikidiagram.js"):
        for found in re.finditer(r"\.style\b[^\n]{0,24}", read[name]):
            assert found.group(0).startswith('.style.setProperty("--'), (name, found.group(0))
