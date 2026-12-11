import re

from askdb import web
from test_web import client


def test_static_files_cannot_inject_markup():
    read = {path.name: path.read_text(encoding="utf-8") for path in web.STATIC.iterdir() if path.is_file()}
    scripts = {name: text for name, text in read.items() if name.endswith(".js")}
    assert {"app.js", "chart.js", "ui.js", "ask.js", "sources.js", "review.js", "sql.js", "settings.js"} <= set(scripts)
    assert set(read) - set(scripts) == {"index.html", "app.css"}  # nothing else is served unchecked
    for name, text in scripts.items():
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                       "new Function", 'setAttribute("style"', ".cssText", "sessionStorage", "DOMParser",
                       "createContextualFragment", "srcdoc"):
            assert banned not in text, (name, banned)
        assert not re.search(r"[\"']style[\"']?\s*:", text), name  # `h()` must not set a style attribute
        assert set(re.findall(r"localStorage\.\w+\(([^,)]*)", text)) <= {"MODE_KEY", "THEME_KEY"}, name
        assert text.count("localStorage") == len(re.findall(r"localStorage\.\w+\((?:MODE|THEME)_KEY", text)), name
        assert name == "app.js" or "localStorage" not in text
        for address in re.findall(r"(?:from|import\() *[\"']([^\"']+)[\"']", text):
            assert re.fullmatch(r"\./\w+\.js", address) and address[2:] in scripts, (name, address)
    assert set(re.findall(r"localStorage\.\w+\(([^,)]*)", scripts["app.js"])) == {"MODE_KEY", "THEME_KEY"}
    assert 'const MODE_KEY = "askdb.mode";' in scripts["app.js"]
    assert 'const THEME_KEY = "askdb.theme";' in scripts["app.js"]
    page = read["index.html"]
    assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", page))
    assert not re.search(r"style=|<style|https?://", page)
    assert "@import" not in read["app.css"] and "url(" not in read["app.css"]


def test_the_screens_and_the_session_page_are_served(tmp_path):
    with client(tmp_path, signed_in=False) as c:
        page = c.get("/").text
        assert 'href="/static/app.css"' in page and 'class="solo"' in page and "<script" not in page
        for path in web.STATIC.glob("*.js"):
            reply = c.get(f"/static/{path.name}")
            assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/javascript"), path.name
