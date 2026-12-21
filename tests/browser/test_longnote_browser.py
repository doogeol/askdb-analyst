"""Exercise the actual note sidebar, draft review and undo with a synthetic note and no real model."""
import asyncio
import re
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest
import uvicorn

from askdb import agent, web, webrender
from askdb.config import Project

sys.path.insert(0, str(Path(__file__).parent))
from cdp import Page  # noqa: E402

pytestmark = pytest.mark.browser


def test_longnote_review_and_undo(tmp_path, monkeypatch):
    if webrender.find() is None:
        pytest.skip("no browser")
    project = Project(tmp_path / "ws/p")
    project.init()
    project.wiki.mkdir()
    name = "노트/검토.md"
    (project.wiki / "노트").mkdir()
    text = "# 검토\n\n" + "가나다라 漢字 문장을 검사합니다.\n" * 400
    file = project.wiki / name
    file.write_text(text, encoding="utf8")
    seen = []

    async def fake(project, prompt, *args, **kwargs):
        chunk = re.search(r"⟦([0-9a-f]+) 원문\n([\s\S]*)\n\1⟧$", prompt)[2]
        assert "漢字" not in chunk
        seen.append(chunk)
        if len(seen) == 2:
            await asyncio.sleep(20)
        return agent.Answer(text=chunk.replace("검사합니다.", "살핍니다.")), None

    monkeypatch.setattr(web, "answered", fake)
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        token = secrets.token_hex(16)
        app = web.create_app(project.root.parent, port, token)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        page = Page()
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            page.size(1300, 840)
            page.goto(f"http://127.0.0.1:{port}/?token={token}#/p/wiki/{quote(name)}")

            def click(selector):
                page.wait(f"document.querySelector('{selector}')?.offsetWidth", 8)
                page.evaluate(f"document.querySelector('{selector}').click()")

            page.wait("document.querySelector('.wk-scroll [data-line]')")
            click("[data-key=nc-open]")
            page.wait("document.querySelector('.nc-note').textContent.includes('교정')")
            click("[data-key=nc-starter-3]")
            page.wait("document.querySelector('.nc-draft')?.textContent.includes('1/')")
            click("[data-key=nc-stop]")
            click('[data-key$="-resume"]')
            click('[data-key$="-nc-review"]')
            page.wait("document.querySelector('.nc-dlg .nc-pre')?.textContent.includes('한자')")
            page.dark(True)
            page.size(390, 800, touch=True)
            page.settle()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            click("[data-key=nc-review-apply]")
            page.size(1300, 840)
            click("[data-key=wk-ai-undo]")
            page.wait("!document.querySelector('[data-key=wk-ai-undo]')")
            assert file.read_text(encoding="utf8") == text
            assert "".join([seen[0], *seen[2:]]) == text.replace("漢字", "한자")
        except Exception:
            print(page.evaluate("document.body.innerText.slice(-1300)"))
            raise
        finally:
            page.close()
            server.should_exit = True
            thread.join(10)
