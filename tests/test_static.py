import re

from askdb import web
from test_web import client

PAGES = {"index.html", "app.css", "chat.css", "explorer.css"}
SCRIPTS = {"app.js", "ui.js", "explorer.js", "ask.js", "markdown.js", "code.js", "slides.js", "chart.js",
           "sources.js", "review.js", "sql.js", "settings.js"}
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
            assert banned not in text, (name, banned)
    for name, text in scripts.items():
        assert not re.search(r"[\"']style[\"']?\s*:", text), name  # `h()` must not set a style attribute
        assert not re.search(r"\bstyle:", text), name
        for address in re.findall(r"(?:from|import\() *[\"']([^\"']+)[\"']", text):
            assert re.fullmatch(r"\./\w+\.js", address) and address[2:] in scripts, (name, address)


def test_frames_are_always_sandboxed():
    for name, text in static_files().items():
        if not name.endswith(".js"):
            continue
        calls = list(re.finditer(r"\bh(\()\s*[\"'`]iframe[\"'`]", text))
        for found in calls:
            assert re.search(r"\bsandbox: \"\"[,\s}]", call_text(text, found.start(1))), name
        assert len(re.findall(r"[\"'`]iframe[\"'`]", text)) == len(calls), name  # no other way to make one


def test_only_the_app_opens_windows_and_stores():
    scripts = {name: text for name, text in static_files().items() if name.endswith(".js")}
    for name, text in scripts.items():
        if name != "app.js":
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


def test_the_screens_and_the_session_page_are_served(tmp_path):
    with client(tmp_path, signed_in=False) as c:
        page = c.get("/").text
        assert 'href="/static/app.css"' in page and 'class="solo"' in page and "<script" not in page
        for path in web.STATIC.glob("*.js"):
            reply = c.get(f"/static/{path.name}")
            assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/javascript"), path.name
