"""A small Chrome driver over the DevTools protocol for the layout tests (design-responsive §7.1).

Playwright is not needed and nothing is installed: the PC's own Chrome/Edge is found and started by
askdb.webrender (throw-away profile, headless), and this file only sends commands and waits for replies.
One browser, one page; the caller closes it."""
from __future__ import annotations

import base64
import json
import queue
import time

from askdb import webrender

FLAGS = ["--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
         "--disable-sync", "--disable-background-networking", "--disable-default-apps",
         "--disable-component-update", "--disable-gpu", "--mute-audio", "--hide-scrollbars",
         "--password-store=basic", "--use-mock-keychain", "--no-proxy-server", "--lang=ko-KR",
         "--window-size=1280,800", "--js-flags=--max-old-space-size=512"]


class CdpError(Exception):
    pass


class Page:
    def __init__(self, timeout: float = 30.0):
        browser = webrender.find()
        if browser is None:
            raise CdpError("no browser")
        self.timeout = timeout
        self.run = webrender.Run(browser, list(FLAGS), webrender._transport())
        try:
            self.ch = webrender._session_channel(self.run, time.monotonic() + timeout)
            self.replies: dict[int, dict] = {}
            target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
            self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
            for method in ("Page.enable", "Runtime.enable"):
                self.call(method, session=self.session)
        except Exception:
            self.run.close()
            raise

    # -- plumbing

    def call(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        number = self.ch.send(method, params, session)
        deadline = time.monotonic() + self.timeout
        while number not in self.replies:
            left = deadline - time.monotonic()
            if left <= 0:
                raise CdpError(f"timeout: {method}")
            try:
                message = self.ch.inbox.get(timeout=left)
            except queue.Empty:
                continue
            if isinstance(message, Exception):
                raise CdpError(f"browser gone: {message}")
            if "id" in message:
                self.replies[message["id"]] = message
        reply = self.replies.pop(number)
        if "error" in reply:
            raise CdpError(f"{method}: {reply['error']}")
        return reply.get("result") or {}

    def page(self, method: str, params: dict | None = None) -> dict:
        return self.call(method, params, self.session)

    # -- what the tests use

    def evaluate(self, js: str):
        result = self.page("Runtime.evaluate", {"expression": js, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in result:
            raise CdpError(json.dumps(result["exceptionDetails"], ensure_ascii=False)[:600])
        return result.get("result", {}).get("value")

    def size(self, width: int, height: int, touch: bool = False) -> None:
        self.page("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1,
                                                         "mobile": touch})
        self.page("Emulation.setTouchEmulationEnabled", {"enabled": touch, "maxTouchPoints": 5 if touch else 1})

    def dark(self, on: bool) -> None:
        self.page("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme",
                                                               "value": "dark" if on else "light"}]})

    def goto(self, url: str) -> None:
        self.page("Page.navigate", {"url": url})

    def wait(self, js: str, seconds: float = 15.0) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if self.evaluate(f"!!({js})"):
                    return
            except CdpError:
                pass
            time.sleep(0.1)
        raise CdpError(f"never true: {js}")

    def settle(self, frames: int = 3) -> None:
        self.evaluate("new Promise(r => { let n = %d; const f = () => --n ? requestAnimationFrame(f) : r(); "
                      "requestAnimationFrame(f); })" % frames)

    def key(self, key: str, code: str | None = None, vk: int = 0) -> None:
        for kind in ("keyDown", "keyUp"):
            self.page("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": code or key,
                                                 "windowsVirtualKeyCode": vk})

    def screenshot(self, path) -> None:
        data = self.page("Page.captureScreenshot", {"format": "png"})["data"]
        with open(path, "wb") as f:
            f.write(base64.b64decode(data))

    def close(self) -> None:
        try:
            self.ch.close()
        finally:
            self.run.close()
