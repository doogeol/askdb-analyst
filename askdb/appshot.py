"""Pictures of web apps and PDF files of pages, drawn by the Edge or Chrome already on this PC
(design: the faithful share; the browser plumbing is `webrender`'s).

INTERFACE (stable):
  shots(pages: list[str], width: int = 760) -> dict[str, bytes | None]
      page source -> PNG (2x, page width) of the app's first screen, run exactly as a shared file runs it
      (`faithful.View` + `htmlapp.run_page`, offline, a fresh temporary profile, killed on time-out);
      None for a page that could not be drawn. {} with every page None when there is no browser.
  print_pdf(page: bytes, title: str = "") -> bytes
      the PDF of a self-contained page (vector drawings; headers/footers from the page's @page rules).
      Raises NoBrowser when there is no Edge/Chrome, RenderError when it fails (also when the browser ends at
      once or cannot be driven: the text says why, as far as the browser told).
  available() -> bool

How: one headless browser per call, started by `webrender.Run` with a throw-away profile folder (removed
afterwards; `webrender.sweep` removes the folders of a crash), every host name mapped to "not found"
(`--host-resolver-rules MAP * ~NOTFOUND`), no proxy, and every request of every frame checked over the
DevTools protocol (`Fetch`): only the page files written into that profile folder, data: and blob: load.
The page of an app is the shared file's own markup (`faithful.View.app`: the chat's sandbox, the page
policy with its nonce, the boot and fit scripts) shown alone at `width` CSS pixels; its frame grows to
the height its fit script reports, and that frame is what the picture shows (2x, capped at MAX_HEIGHT).

Tests put a fake in `RENDERER` (an object with `shots(pages, width)` and `print_pdf(page, title)`).
"""
from __future__ import annotations

import base64
import contextlib
import secrets
import time

from . import faithful, osdep, webrender

RENDERER = None  # a stand-in for tests: .shots(pages, width) -> dict, .print_pdf(page, title) -> bytes
SETTLE = 0.6  # seconds after the load before a picture is taken
PAGE_TIME = 20.0  # seconds one page may take
BATCH_TIME = 120.0  # seconds one call may take, browser starts included
MAX_HEIGHT = 2400  # CSS pixels of one app picture
MAX_PDF = 60_000_000  # bytes
A4 = (8.27, 11.69)  # inches
SCALE = 2  # device pixels per CSS pixel of a picture
PDF_FAILED = "PDF를 만들지 못했습니다"


class NoBrowser(Exception):
    """No Edge, Chrome or Chromium on this PC."""


class RenderError(Exception):
    """The browser could not draw it (the text is safe to show)."""


def available() -> bool:
    if RENDERER is not None:
        return True
    return webrender.find() is not None


# --- the page of one app --------------------------------------------------------------------------

SHOT_CSS = ("html,body{margin:0;padding:0;background:#fff}.fx-app{margin:0;border:0;border-radius:0}"
            ".fx-app-bar,.fx-code,.fx-app-data{display:none}"
            ".fx-frame{display:block;width:100%;height:360px;border:0;background:#fff}")


def shot_page(page: str) -> bytes | None:
    """The app as a shared file runs it, alone on a page; None when the share would not run it (too big)."""
    view = faithful.View(apps=True)
    figure = view.app(page)
    if not view.counts["apps_running"]:
        return None
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8">' + view.metas()
            + f"<style>{SHOT_CSS}</style></head><body>{figure}{view.script()}</body></html>").encode("utf-8", "replace")


# --- the browser ----------------------------------------------------------------------------------

PLAN = webrender.Plan(("file", "", 0), rules=["MAP * ~NOTFOUND"])


class _Session(webrender.Session):
    """`webrender.Session` with its own request check: the page files of this run, data: and blob:."""

    def __init__(self, channel, deadline: float, folder: str):
        super().__init__(channel, PLAN, deadline, "")
        self.folder = folder

    def permits(self, url: str) -> bool:
        if url.startswith(("data:", "blob:")) or url in ("about:blank", "about:srcdoc"):
            return True
        return url.startswith(self.folder) and ".." not in url and "?" not in url

    def on_Fetch_requestPaused(self, params, session) -> None:
        url = str((params.get("request") or {}).get("url") or "")
        rid = params.get("requestId")
        if self.permits(url):
            self.fire("Fetch.continueRequest", {"requestId": rid}, session)
        else:
            self.blocked.append(url[:60])
            self.fire("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"}, session)

    def on_Fetch_authRequired(self, params, session) -> None:
        self.fire("Fetch.continueWithAuth", {"requestId": params.get("requestId"),
                                             "authChallengeResponse": {"response": "CancelAuth"}}, session)

    def on_Target_attachedToTarget(self, params, session) -> None:
        """Every frame and worker of the page gets the same request check before it may run."""
        child = params.get("sessionId")
        self.fire("Fetch.enable", {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}, child)
        if (params.get("targetInfo") or {}).get("type") in ("iframe", "page"):
            self.fire("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
                      child)
        self.fire("Runtime.runIfWaitingForDebugger", {}, child)


class _Driver:
    """One headless browser with one tab, for the pages of one call."""

    def __init__(self, deadline: float):
        browser = webrender.find()
        if browser is None:
            raise NoBrowser(webrender.NO_BROWSER)
        transport = webrender._transport()
        if transport == "dump":  # a picture needs the protocol
            transport = "port" if osdep.WINDOWS else "pipe"
        webrender._sweep_once()
        # The scale as a flag, not as an emulation: an app frame is a frame of its own process (a sandboxed
        # frame is isolated), which an emulated scale does not reach.
        self.run = webrender.Run(browser, [*webrender.flags(PLAN), f"--force-device-scale-factor={SCALE}"], transport)
        self.channel = None
        try:
            self.folder = self.run.profile / "askdb-pages"
            self.folder.mkdir()
            self.channel = webrender._session_channel(self.run, deadline)
            self.s = _Session(self.channel, min(deadline, time.monotonic() + webrender.START_TIME),
                              self.folder.as_uri() + "/")
            self.s.call("Browser.getVersion")
            self.s.deadline = deadline
            s = self.s
            context = s.call("Target.createBrowserContext", {"disposeOnDetach": True}).get("browserContextId")
            with contextlib.suppress(webrender.RenderError):
                s.call("Browser.setDownloadBehavior", {"behavior": "deny", "browserContextId": context})
            s.call("Target.setDiscoverTargets", {"discover": True})
            s.target = s.call("Target.createTarget", {"url": "about:blank", "browserContextId": context})["targetId"]
            s.page = s.call("Target.attachToTarget", {"targetId": s.target, "flatten": True})["sessionId"]
            s.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}, s.page)
            s.call("Page.enable", {}, s.page)
            with contextlib.suppress(webrender.RenderError):
                s.call("Network.setBypassServiceWorker", {"bypass": True}, s.page)
            s.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True},
                   s.page)
        except (webrender.Gone, webrender.RenderError, TimeoutError, OSError) as exc:
            # A browser that ends at once or cannot be driven (e.g. Linux without a usable sandbox): one clear
            # error that says why as far as the browser told, read before the profile goes.
            why = self.run.why() or (str(exc) if isinstance(exc, webrender.RenderError) else "")
            self.close()
            raise RenderError(f"{browser.label} 을 제어하지 못했습니다" + (f" ({why})" if why else "")) from exc
        except BaseException:
            self.close()
            raise

    def call(self, method: str, params: dict | None = None) -> dict:
        return self.s.call(method, params, self.s.page)

    def load(self, data: bytes, settle: float = SETTLE) -> None:
        path = self.folder / f"p{secrets.token_hex(6)}.html"
        path.write_bytes(data)
        self.s.loaded = False
        went = self.call("Page.navigate", {"url": path.as_uri()})
        if went.get("errorText"):
            raise RenderError(f"페이지를 열지 못했습니다 ({str(went['errorText'])[:80]})")
        while not self.s.loaded:
            if time.monotonic() >= self.s.deadline:
                raise TimeoutError
            self.s.pump(time.monotonic() + 0.1)
        self.s.pump(time.monotonic() + settle)

    def value(self, expression: str):
        got = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "timeout": 3000})
        return (got.get("result") or {}).get("value")

    def shot(self, page: str, width: int) -> bytes | None:
        data = shot_page(page)
        if data is None:
            return None
        self.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 800, "deviceScaleFactor": 0,
                                                         "mobile": False})
        self.load(data)
        rect = "(()=>{const f=document.querySelector('.fx-frame');if(!f)return null;const r=f.getBoundingClientRect();" \
               "return [r.top+scrollY,r.height];})()"
        last, box = None, None
        for _ in range(8):  # the frame grows as its fit script reports; wait until it holds still
            box = self.value(rect)
            if not box or box == last:
                break
            last = box
            self.s.pump(time.monotonic() + 0.15)
        if not box:
            return None
        top, height = float(box[0]), min(float(box[1]), MAX_HEIGHT)
        self.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": int(top + height + 0.999),
                                                         "deviceScaleFactor": 0, "mobile": False})
        self.s.pump(time.monotonic() + 0.15)
        got = self.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False, "fromSurface": True,
                                                   "clip": {"x": 0, "y": top, "width": width, "height": height,
                                                            "scale": 1}})
        out = base64.b64decode(got.get("data") or "")
        return out if out.startswith(b"\x89PNG") else None

    def pdf(self, page: bytes) -> bytes:
        self.call("Emulation.clearDeviceMetricsOverride")
        self.load(page, 0.3)
        got = self.call("Page.printToPDF", {"printBackground": True, "preferCSSPageSize": True,
                                            "paperWidth": A4[0], "paperHeight": A4[1], "displayHeaderFooter": False,
                                            "transferMode": "ReturnAsStream"})
        out = bytearray()
        stream = got.get("stream")
        if stream:
            while True:
                piece = self.call("IO.read", {"handle": stream, "size": 1 << 20})
                chunk = piece.get("data") or ""
                out += base64.b64decode(chunk) if piece.get("base64Encoded") else chunk.encode("latin-1")
                if len(out) > MAX_PDF:
                    raise RenderError("PDF가 너무 큽니다")
                if piece.get("eof"):
                    break
            with contextlib.suppress(webrender.RenderError):
                self.call("IO.close", {"handle": stream})
        else:
            out += base64.b64decode(got.get("data") or "")
        if not out.startswith(b"%PDF"):
            raise RenderError(PDF_FAILED)
        return bytes(out)

    def close(self) -> None:
        if self.channel is not None:
            with contextlib.suppress(Exception):
                self.channel.send("Browser.close")
            self.channel.close()
        self.run.close()


def _gate(seconds: float):
    if not webrender._GATE.acquire(timeout=seconds):
        raise RenderError("다른 페이지를 그리는 중이라 기다리다 시간이 지났습니다")


def shots(pages: list[str], width: int = 760) -> dict[str, bytes | None]:
    wanted = list(dict.fromkeys(p for p in pages if isinstance(p, str)))
    if RENDERER is not None:
        return {**dict.fromkeys(wanted), **RENDERER.shots(wanted, width)}
    out: dict[str, bytes | None] = dict.fromkeys(wanted)
    if not wanted or webrender.find() is None:
        return out
    width = min(max(int(width), 320), 1600)
    end = time.monotonic() + min(BATCH_TIME, 20 + PAGE_TIME * len(wanted))
    try:
        _gate(end - time.monotonic())
    except RenderError:
        return out
    try:
        pending = list(wanted)
        while pending and time.monotonic() < end - 3:
            try:
                driver = _Driver(end)
            except (NoBrowser, RenderError, webrender.RenderError, webrender.Gone, TimeoutError, OSError):
                return out
            try:
                while pending:
                    page = pending.pop(0)
                    driver.s.deadline = min(end, time.monotonic() + PAGE_TIME)
                    try:
                        out[page] = driver.shot(page, width)
                    except (RenderError, webrender.RenderError, ValueError, TypeError):
                        out[page] = None  # this page only; the browser is still fine
                    except (TimeoutError, webrender.Gone):
                        out[page] = None  # a page that never ends: the browser goes, the rest get a new one
                        break
            finally:
                driver.close()
    finally:
        webrender._GATE.release()
    return out


def print_pdf(page: bytes, title: str = "") -> bytes:
    if RENDERER is not None:
        return RENDERER.print_pdf(page, title)
    if webrender.find() is None:
        raise NoBrowser("이 PC에서 Microsoft Edge·Google Chrome 을 찾지 못했습니다.")
    end = time.monotonic() + 60.0
    _gate(30.0)
    try:
        try:
            driver = _Driver(end)
        except RenderError as exc:
            raise RenderError(f"{PDF_FAILED}: {exc}") from exc
        except (webrender.RenderError, webrender.Gone, TimeoutError, OSError) as exc:
            raise RenderError(f"{PDF_FAILED}: 브라우저를 시작하지 못했습니다") from exc
        try:
            return driver.pdf(page)
        except TimeoutError:
            raise RenderError(f"{PDF_FAILED}: 시간 초과") from None
        except webrender.Gone:
            raise RenderError(f"{PDF_FAILED}: 브라우저가 도중에 끝났습니다") from None
        except webrender.RenderError as exc:
            raise RenderError(str(exc)) from None
        finally:
            driver.close()
    finally:
        webrender._GATE.release()
