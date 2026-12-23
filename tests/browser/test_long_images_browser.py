"""Tall captures in actual conversations and wiki pages, with their separate overview controls."""
import hashlib
import io

import pytest
from PIL import Image

from askdb import chat_images, chats, model, relpics, sources, wiki, wiki_assets, wiki_ocr
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


@pytest.fixture
def capture(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    png = io.BytesIO()
    Image.new("RGB", (300, 1800), "navy").save(png, "PNG")
    return project, png.getvalue()


def dimensions(page, selector):
    image = f"document.querySelector('{selector}')"
    page.wait(f"{image}?.getClientRects().length")
    page.evaluate(f"{image}.dispatchEvent(new WheelEvent('wheel', {{bubbles: true, deltaY: -1}}))")
    page.evaluate(f"{image}.scrollIntoView({{block: 'center', behavior: 'instant'}})")
    page.wait(f"{image}?.naturalWidth")
    page.settle()
    return page.evaluate(f"(({{width, height}}) => [width, height])({image})")


def check_inline(page, selector):
    width, height = dimensions(page, selector)
    assert height > 600 and abs(height - width * 6) <= 4, (selector, width, height)
    assert page.evaluate(f"""(() => {{
      const img = document.querySelector('{selector}');
      const frame = img.parentElement;
      return img.width <= frame.clientWidth + 1 && img.height <= frame.clientHeight + 1;
    }})()""")


def click(page, selector):
    page.wait(f"document.querySelector('{selector}')?.getClientRects().length")
    page.evaluate(f"document.querySelector('{selector}').click()")
    page.settle()


def check_fit(page, image):
    assert dimensions(page, image)[1] < page.evaluate("innerHeight")
    assert page.evaluate(f"""(() => {{
      const box = document.querySelector('{image}').parentElement;
      return box.scrollHeight <= box.clientHeight + 1 && box.scrollWidth <= box.clientWidth + 1;
    }})()""")


def check_zoom(page, opener, image, key, *, fitted=True):
    click(page, opener)
    toggle = f"[data-key={key}]"
    if fitted:
        check_fit(page, image)
        click(page, toggle)
    assert dimensions(page, image) == [300, 1800]
    assert page.evaluate(f"""(() => {{
      const img = document.querySelector('{image}'), box = img.parentElement;
      box.scrollTop = box.scrollLeft = 0;
      const start = img.getBoundingClientRect(), rect = box.getBoundingClientRect();
      box.scrollTop = box.scrollHeight;
      box.scrollLeft = box.scrollWidth;
      const end = img.getBoundingClientRect(), button = document.querySelector('{toggle}').getBoundingClientRect();
      return start.top >= rect.top - 1 && start.left >= rect.left - 1 && box.scrollTop > 0
        && end.bottom <= rect.bottom + 1 && end.right <= rect.right + 1
        && button.top >= 0 && button.left >= 0 && button.right <= innerWidth && button.bottom <= innerHeight;
    }})()""")
    page.evaluate(f"document.querySelector('{toggle}').focus()")
    page.key(" ", "Space", 32)
    page.settle()
    check_fit(page, image)
    page.key("Escape", "Escape", 27)
    page.wait("!document.querySelector('dialog[open]')")


def test_synced_picture_inline_evidence_and_question_attachment(capture, tmp_path, monkeypatch):
    monkeypatch.setattr(wiki_ocr, "pick", lambda: (None, "엔진 없음"))
    monkeypatch.setenv("ASKDB_EMBED_MODEL", "off")
    project, data = capture
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "tall.png").write_bytes(data)
    sources.add(project, str(docs), "docs")
    model.sync(project, pull=False, quick=True)
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "긴 그림")["id"]
    images = chat_images.save(store, cid, [chat_images.Picture("png", data, 300, 1800)])
    sha = hashlib.sha256(data).hexdigest()
    rid, name = relpics.short(sha), sha + ".png"
    (relpics.related_folder(store, cid, make=True) / name).write_bytes(data)
    doc = {"source": "docs", "path": "tall.png"}
    related = {"id": rid, "kind": "image", "sha": sha, "w": 300, "h": 1800, "thumb": name,
               "doc": doc, "caption": "긴 그림", "inline": True, "has_thumb": True}
    store.append(cid, {"id": "answer1", "question": "세로로 긴 캡처", "images": images,
                       "text": "그림입니다.\n\n{{img:" + rid + "}}", "related": [related], "related_mode": "strip",
                       "shows": [{"guessed": True, "items": [{"kind": "image", **doc, "bytes": len(data)}]}]})
    with opened(project, "ask/" + cid) as page:
        for width in (1300, 320):
            page.size(width, 760, touch=width <= 360)
            check_inline(page, ".show-img")
            check_inline(page, ".relpic-inline .rp-img")
            assert dimensions(page, ".rp-grid .rp-img")[1] < 400
            assert 0 < page.evaluate("document.querySelector('.q-pics .pic-open').clientHeight") < 120
            check_zoom(page, ".show-cap .btn", ".show-zoom-img", "show-zoom-size")
            check_zoom(page, ".q-pics .pic-open", ".pic-viewer .pic-full", "pic-size")


def test_wiki_tall_capture_keeps_authored_width_and_can_open_original(capture):
    project, data = capture
    name = wiki_assets.store(project, data)["name"]
    note = project.wiki / "drafts/memo.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    original = wiki.dump_front({"title": "그림"}) + f"# 그림\n\n![캡처](../assets/{name})\n\n![축소|160](../assets/{name})\n"
    note.write_text(original, encoding="utf-8")
    with opened(project, "wiki/drafts/memo.md") as page:
        page.size(1660, 960)
        for mode, pane in (("read", ".wk-scroll"), ("block", ".wk-stage"), ("split", ".wk-preview")):
            if mode != "read":
                click(page, f".wk-modes label:has(input[value={mode}])")
            check_inline(page, pane + " img.wk-img")
            resized = pane + ' img.wk-img[width="160"]'
            assert dimensions(page, resized) == [160, 960]
            if mode == "read":
                check_zoom(page, resized, ".wk-fullpic", "wk-img-fit", fitted=False)
    assert note.read_text(encoding="utf-8") == original
