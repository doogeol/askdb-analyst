"""Only a disposable local server on a dynamic port and a throwaway browser profile."""
import contextlib
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from askdb import web, webrender

sys.path.insert(0, str(Path(__file__).parent))
from cdp import Page  # noqa: E402


@contextlib.contextmanager
def opened(project, dest, *, place=None, fragment=None):
    if webrender.find() is None:
        pytest.skip("no browser")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        token = secrets.token_hex(16)
        app = web.create_app(place or project.root.parent, port, token)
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
            target = fragment if fragment is not None else f"/p/{dest}"
            page.goto(f"http://127.0.0.1:{port}/?token={token}#{target}")
            yield page
        except Exception:
            print(page.evaluate("document.body.innerText.slice(-1200)"))
            raise
        finally:
            page.close()
            server.should_exit = True
            thread.join(10)
