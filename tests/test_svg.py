"""A ```svg block drawn in the chat: which blocks may be drawn, the route, the hook."""
import pytest

import test_web
from askdb import agent, svg, web
from test_web import CHATS, gate, new_chat, question, synced  # noqa: F401  (fixtures)

WAVE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" width="200" height="100">'
        '<rect width="200" height="100" fill="#fff"/>'
        '<path d="M0 50 C25 0 25 0 50 50 S75 100 100 50 L125 50 L125 20 L150 20 L150 80 L200 80" '
        'fill="none" stroke="#06c" stroke-width="2"/><text x="4" y="12">sin / square</text></svg>')
PROLOG = '<?xml version="1.0" encoding="UTF-8"?>\n' + WAVE + "\n"
GRADIENT = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 10 10">'
            '<defs><linearGradient id="grad"><stop offset="0" stop-color="#f00"/><stop offset="1" stop-color="#00f"/>'
            '</linearGradient><circle id="dot" r="2"/></defs><rect width="10" height="10" fill="url(#grad)"/>'
            '<use href="#dot" x="5" y="5"/><use xlink:href="#dot" x="2" y="2"/>'
            '<rect width="3" height="3" fill="url( \'#grad\' )"/></svg>')


def wrap(inner):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">{inner}</svg>'


@pytest.mark.parametrize("text", [WAVE, PROLOG, GRADIENT, "  " + WAVE.upper().replace("#06C", "#06c") + "\n"])
def test_safe_drawings_are_accepted(text):
    assert svg.safe(text)


REJECTED = {
    "script": wrap("<script>alert(1)</script>"),
    "onload": WAVE.replace("<svg ", "<svg onload=alert(1) ", 1),
    "onclick with spaces": wrap('<rect width="1" height="1" onclick = "x()"/>'),
    "foreignObject": wrap("<foreignObject><p>x</p></foreignObject>"),
    "external href": wrap('<use href="http://evil.test/a.svg#x"/>'),
    "relative href": wrap('<use href="a.svg#x"/>'),
    "xlink href": wrap('<use xlink:href="http://evil.test/x"/>'),
    "image href": wrap('<image href="http://evil.test/x.png"/>'),
    "url http": wrap('<rect fill="url(http://evil.test/x)"/>'),
    "url data": wrap("<rect fill=\"url('data:image/svg+xml,<svg/>')\"/>"),
    "style url": wrap('<style>rect{fill:url("http://evil.test/x")}</style>'),
    "import": wrap("<style>@import 'http://evil.test/a.css';</style>"),
    "doctype": '<!DOCTYPE svg SYSTEM "x.dtd">' + WAVE,
    "entity": '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x "y">]>' + WAVE,
    "javascript": wrap('<rect onfocus="x" href="javascript:alert(1)"/>'),
    "javascript url": wrap('<a href="javascript:alert(1)"><rect/></a>'),
    "link": wrap('<a href="#x"><rect/></a>'),
    "set": wrap('<set attributeName="href" to="http://evil.test"/>'),
    "animate href": wrap('<animate attributeName="xlink:href" values="#a;http://evil.test"/>'),
    "iframe": wrap("<iframe src='#'></iframe>"),
    "object": wrap("<object data='#'></object>"),
    "embed": wrap("<embed src='#'>"),
    "numeric entity": wrap('<rect fill="u&#114;l(http://evil.test)"/>'),
    "css escape": wrap('<style>rect{fill:\\75rl(http://evil.test)}</style>'),
    "not svg first": "<p>x</p>" + WAVE,
    "svgx": "<svgx></svgx>",
    "leading text": "here: " + WAVE,
    "trailing junk": WAVE + "<p>x</p>",
    "second svg": WAVE[:-6] + WAVE + "</svg>",
    "html page": "<html><body>" + WAVE + "</body></html>",
    "too large": wrap("<rect/>" * (svg.MAX // 7 + 1)),
    "empty": "",
}


@pytest.mark.parametrize("name", list(REJECTED))
def test_unsafe_drawings_are_rejected(name):
    assert not svg.safe(REJECTED[name]), name


def test_the_page_wraps_the_drawing():
    page = svg.page(PROLOG).decode()
    assert page.startswith('<!doctype html><meta charset="utf-8"><style>html,body{margin:0;background:#fff}'
                           "svg{display:block;max-width:100%;height:auto;margin:auto}</style><svg ")
    assert "<?xml" not in page and page.endswith("</svg>" + web.NO_CLICKS)


def test_the_hook_lists_the_drawable_fences():
    answer = agent.Answer(text="a\n```svg\n" + WAVE + "\n```\n```svg\n" + wrap("<script/>") + "\n```\n"
                          "```html\n<p>x</p>\n```\n```SVG\n" + GRADIENT + "\n```\n> ```svg\n> " + WAVE + "\n> ```\n")
    assert svg.hook(None, None, None, answer) == {"svgs": [0, 2]}
    assert svg.hook(None, None, None, agent.Answer(text="```svg\n" + wrap("<script/>") + "\n```")) == {}
    assert svg.hook(None, None, None, agent.Answer(text="plain")) == {}


def test_the_svg_route(synced, gate, monkeypatch):  # noqa: F811
    gate.opened = True
    answer = ("## 그림\n```svg\n" + WAVE + "\n```\n```svg\n" + wrap("<script>1</script>") + "\n```\n"
              "```html\n<p>x</p>\n```\n")
    monkeypatch.setattr(test_web, "ANSWER", answer)
    cid = new_chat(synced)
    entry = question(synced, "그려줘", cid)
    assert entry["svgs"] == [0]
    base = f"{CHATS}/{cid}/entries/{entry['id']}/svg"
    page = synced.get(f"{base}/0")
    assert page.status_code == 200 and page.headers["content-type"] == "text/html; charset=utf-8"
    assert page.content == svg.page(WAVE)
    expected = {
        "content-security-policy": web.PREVIEW_HEADERS["Content-Security-Policy"],
        "x-frame-options": "SAMEORIGIN", "cache-control": "no-store", "x-content-type-options": "nosniff"}
    assert {name: page.headers[name] for name in expected} == expected
    assert "sandbox" in page.headers["content-security-policy"]
    unsafe = synced.get(f"{base}/1")
    assert unsafe.status_code == 404 and unsafe.headers["x-frame-options"] == "DENY"
    assert "SVG 블록을 그릴 수 없습니다." in unsafe.text
    assert synced.get(f"{base}/2").status_code == 404 and synced.get(f"{base}/x").status_code == 404
    monkeypatch.setattr(web, "MAX_HTML", len(WAVE) - 1)
    assert synced.get(f"{base}/0").status_code == 413


def test_an_answer_without_a_drawing_has_no_svgs(synced, gate):  # noqa: F811
    gate.opened = True
    entry = question(synced, "그림 없음")
    assert "svgs" not in entry
    assert gate.histories  # the question was asked; the prompt text carries nothing about drawings
    assert "svg" not in "".join(gate.started).lower()
