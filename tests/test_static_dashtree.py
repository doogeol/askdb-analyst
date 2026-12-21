"""The dashboard tree and creation UI (P2): static checks of the pages, plus the routing and the pin wiring."""
import re
from pathlib import Path

from askdb import web

STATIC = Path(web.STATIC)


def text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_the_tree_is_wired_into_the_sidebar_slot_and_the_route():
    app, page = text("app.js"), text("index.html")
    assert 'import * as dash from "./dashtree.js";' in app
    assert '/static/dashtree.css' in page and 'data-sec="dash"' in page
    assert 'view === "dash" && arg?.id' in app and "^b[0-9a-f]{10}$" in app  # #/<project>/dash/<id>
    tree = text("dashtree.js")
    assert 'app.pane("dash"' in tree
    for name in ("init", "reset", "enter", "leave", "paint"):
        assert re.search(rf"export (async )?function {name}\(", tree), name  # the view's module for app.js
    for name in ("mount", "paint", "select"):
        assert f"export function {name}(" in tree or f"export const {name} " in tree
    for call in ("board.open?.", "board.dirty?."):  # P3's page: open(id), close(), dirty()
        assert call in tree


def test_the_tree_uses_only_the_dash_routes_of_the_contract():
    tree, new = text("dashtree.js"), text("dashnew.js")
    used = set(re.findall(r'api\(\s*[`"]([^`"?$]*)', tree + new)) | set(re.findall(r"dash\(app, [`\"]([^`\"$]*)", new))
    allowed = {"", "/move", "/rename", "/duplicate", "/delete", "/delete-many", "/folders", "/trash", "/new", "/search", "/ai/propose", "/ai/jobs", "/ai/create"}
    for route in used:
        assert route in allowed or route.startswith(("/trash/", "/b/")), route
    assert "/board\"" not in tree + new and "/board`" not in tree + new and "/board/" not in tree + new  # the old single board is gone (410)
    assert not re.search(r"\bsql\s*:", tree + new)  # no request carries SQL


def test_the_review_dialog_shows_the_sql_but_sends_only_indexes():
    new = text("dashnew.js")
    assert "SQL 보기" in new and "codeBlock(card.sql" in new
    body = new[new.index('"/ai/create"'):]
    body = body[:body.index("})", body.index("keep"))]
    assert "keep:" in body and "proposal:" in body and ".sql" not in body
    assert "아직 아무것도 실행되지 않았습니다." in new


def test_the_five_templates_the_server_lists_are_the_ones_the_dialog_describes():
    from askdb import dash_templates
    new = text("dashnew.js")
    for key in dash_templates.BUILTINS:
        assert re.search(rf"\b{key}:", new), key


def test_pin_from_a_chat_answer_covers_every_pinnable_object():
    """P2's pin menu was superseded by a pin on each object of an answer (dashobj.js); dashnew.js keeps the dialog."""
    ask, new, objects = text("ask.js"), text("dashnew.js"), text("dashobj.js")
    assert 'import * as objects from "./dashobj.js";' in ask and "objects.scope(cid, entry)" in ask
    assert "board.pin(cid, entry)" in ask and 'from "./dashnew.js"' not in ask
    for kind in ('kind: "diagram"', 'kind: "table"', 'kind: "number"', 'kind: "code"', 'kind: "html"'):
        assert kind in ask, kind
    for op in ('op: "diagram"', 'op: "text"'):
        assert op in new
    assert "번 카드로 추가됨" in new and "pin-open" in new and 'app.pref("dashLast")' in new
    assert "새 대시보드 만들기" in new and "새 대시보드" in objects


def test_the_new_files_keep_to_the_page_rules():
    for name in ("dashtree.js", "dashnew.js", "dashtree.css"):
        body = text(name)
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setAttribute(\"style\"",
                       "cssText", "sessionStorage", "window.open", "localStorage", "url(", "@import"):
            assert banned not in body, (name, banned)
        assert name.endswith(".css") or not re.search(r"\bstyle\s*[:=]|\.style\b", body), name
    assert "target: \"_blank\"" not in text("dashtree.js")


def test_the_depth_is_an_attribute_not_an_inline_style():
    css = text("dashtree.css")
    for depth in range(1, 5):
        assert f'.dt-trow[data-depth="{depth}"]' in css
    assert "reduced-motion" in css


def test_the_keyboard_and_the_phone_have_their_ways():
    tree, css = text("dashtree.js"), text("dashtree.css")
    for key in ("ArrowDown", "ArrowRight", "ArrowLeft", "Home", "End", "F2", "Delete", "ContextMenu"):
        assert key in tree, key
    assert 'role: "tree"' in tree and "aria-level" in tree and "aria-selected" in tree
    assert "dt-back" in tree and ":root[data-mode=app] #v-dash[data-dash=open]>.dt-back" in css  # a way back on a phone
    assert "대시보드가 없습니다" in tree and "찾은 것이 없습니다." in tree
