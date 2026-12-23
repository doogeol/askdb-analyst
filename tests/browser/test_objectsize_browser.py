"""Real pointer drags change the view, never the wiki's saved text."""
import pytest

from askdb.config import Project
from doc_workspace import opened
from test_long_diagrams_browser import example
from test_long_tables_browser import note, pipe_table, chat
from test_rich_wiki_browser import find, mode

pytestmark = pytest.mark.browser


def point(page, css):
    return page.evaluate(f"""(() => {{
      const r = {find(css)}.getBoundingClientRect();
      return [r.x + r.width / 2, r.y + r.height / 2];
    }})()""")


def size(page, css):
    return page.evaluate(f"[{find(css)}.offsetWidth, {find(css)}.offsetHeight]")


def drag(page, css, edge, dx, dy, cancel=False):
    key = f'.os-handle[data-axis="{edge}"]'
    page.evaluate(find(css) + ".scrollIntoView({block:'center',behavior:'instant'})")
    page.settle(6)
    x, y = point(page, css)
    mouse = lambda action, px, py, **kw: page.page("Input.dispatchMouseEvent", {
        "type": action, "x": px, "y": py, **kw})
    mouse("mouseMoved", x, y)
    page.wait(find(key) + "?.offsetWidth")
    page.settle(3)
    x, y = point(page, key)
    assert page.evaluate(f"document.elementFromPoint({x},{y})?.dataset.axis === '{edge}'"), (x, y)
    mouse("mousePressed", x, y, button="left", buttons=1, clickCount=1)
    mouse("mouseMoved", x + dx, y + dy, button="left", buttons=1)
    page.settle(4)
    if cancel:
        page.key("Escape", "Escape", 27)
    mouse("mouseReleased", x + dx, y + dy, button="left", clickCount=1)
    page.settle(6)


@pytest.mark.parametrize("area", ["wiki", "chat"])
def test_table_edges_and_corner_are_reversible(tmp_path, area):
    p = Project(tmp_path / "ws/p")
    p.init()
    raw = pipe_table(rows=6)
    path, _ = note(p, raw)
    before = path.read_bytes()
    context = opened(p, "wiki/drafts/memo.md") if area == "wiki" else chat(p, text=raw)
    with context as page:
        page.size(1460, 900)
        css = ".wk-read-body .tablewrap" if area == "wiki" else ".answer .tablewrap"
        page.wait(find(css) + "?.offsetWidth")
        page.settle(8)
        w, h = size(page, css)
        drag(page, css, "e", -110, 30)
        assert size(page, css) == [w - 110, h]
        drag(page, css, "s", 25, -45)
        assert size(page, css) == [w - 110, h - 45]
        drag(page, css, "se", 45, 27)
        resized = [w - 65, h - 18]
        assert size(page, css) == resized
        drag(page, css, "se", -40, -35, cancel=True)
        assert size(page, css) == resized
        if area == "wiki":
            mode(page, "block")
            page.wait("document.querySelector('.wk-stage .tablewrap')?.offsetWidth")
            assert size(page, ".wk-stage .tablewrap") == resized
            mode(page, "read")
        page.evaluate("location.reload()")
        page.wait(find(css) + "?.offsetWidth")
        page.settle(8)
        assert size(page, css) == resized
        drag(page, css, "se", 14, 23)
        page.evaluate("document.querySelector('.os-reset').click()")
        page.settle(6)
        assert size(page, css) == [w, h]
        assert path.read_bytes() == before


def test_diagram_resize_and_keyboard(tmp_path):
    p = Project(tmp_path / "ws/p")
    p.init()
    with opened(p, example(p, "chat")) as page:
        css = ".wk-diagram-view.bx-view"
        page.wait(find(css) + "?.offsetHeight > 100")
        page.wait("document.querySelector('.wv-view img')?.naturalWidth && document.querySelector('.wk-diagram-view img')?.naturalWidth")
        x, y = point(page, ".thread")
        page.page("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": -600})
        page.settle(8)
        w, h = size(page, css)
        drag(page, css, "e", -65, 0)
        assert size(page, css)[0] == w - 65
        page.evaluate(find(css) + ".focus({preventScroll:true})")
        page.page("Input.dispatchKeyEvent", {"type": "keyDown", "key": "F10", "code": "F10", "windowsVirtualKeyCode": 121, "modifiers": 1})
        assert page.evaluate("document.activeElement.dataset.axis") == "e"
        page.key("ArrowLeft", "ArrowLeft", 37)
        assert size(page, css)[0] < w - 65
        page.key("Home", "Home", 36)
        assert size(page, css)[0] == w


def test_touch_outer_corner_stays_inside_phone_screen(tmp_path):
    p = Project(tmp_path / "ws/p")
    p.init()
    note(p, pipe_table(rows=4, cols=2))
    with opened(p, "wiki/drafts/memo.md") as page:
        page.size(390, 940, touch=True)
        css = ".wk-read-body .tablewrap"
        page.wait(find(css) + "?.offsetWidth")
        page.settle(8)
        w, h = size(page, css)
        x, y = point(page, css)
        def touch(name, pos):
            page.page("Input.dispatchTouchEvent", {"type": name, "touchPoints": pos})

        touch("touchStart", [{"x": x, "y": y}])
        touch("touchEnd", [])
        grip = ".os-handle[data-axis=se]"
        page.wait(find(grip) + "?.offsetWidth")
        page.settle()
        x, y = point(page, grip)
        assert 0 < x < 390 and 0 < y < 940
        touch("touchStart", [{"x": x, "y": y}])
        touch("touchMove", [{"x": x - 52, "y": y - 26}])
        touch("touchEnd", [])
        page.settle(4)
        assert size(page, css) == pytest.approx([w - 52, h - 26], abs=2)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("kind", ["map", "image"])
def test_tall_picture_and_map_drag(tmp_path, kind):
    import io
    from PIL import Image
    from askdb import wiki_assets
    from test_long_mindmaps_browser import open_at

    p = Project(tmp_path / "ws/p")
    p.init()
    if kind == "map":
        browser = open_at(p, "wiki")
        css = ".wk-read-body .mm-flow"
    else:
        png = io.BytesIO()
        Image.new("RGB", (480, 1270), "navy").save(png, "PNG")
        name = wiki_assets.store(p, png.getvalue())["name"]
        note(p, f"![캡처](../assets/{name})\n")
        browser = opened(p, "wiki/drafts/memo.md")
        css = ".wk-read-body img.wk-img"
    with browser as page:
        page.size(1610, 940)
        page.wait(find(css) + "?.offsetHeight > 540")
        page.settle(10)
        w, h = size(page, css)
        drag(page, css, "e", -55, 0)
        assert size(page, css)[0] == w - 55
        if kind == "image":
            assert size(page, css)[1] == pytest.approx((w - 55) * h / w, abs=2)
