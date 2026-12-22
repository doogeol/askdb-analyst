"""Measure local question latency on a disposable AskDB server in a real, headless browser.

The server, queue, persistence and rendering are real. Only the provider is a deterministic
stand-in (first answer at 240 ms, return after another 260 ms). No API key, external service
or user project is used. Run with Playwright and Chromium installed, e.g.
python scripts/chat_latency.py --samples 12 --output chat.json --check
Use --checkout PATH to run the same measurement against another AskDB source snapshot.
The first/last times are wall-clock observations in the page, including the provider stub.
The overhead columns subtract the two fixed delays, and include the browser and server.
"""
import argparse
import asyncio
import contextlib
import json
import math
import os
from pathlib import Path
import secrets
import socket
import statistics
import sys
import tempfile
import threading
import time
from unittest.mock import AsyncMock, patch

FIRST_MS = 240
FINAL_MS = 500
LIMITS_MS = {"feedback": 150, "first": 1500, "final": 2000, "first_overhead": 150, "final_overhead": 150}
TEXT = "시험 답변입니다."


@contextlib.contextmanager
def server(base):
    import uvicorn
    from askdb import agent, chats, web
    from askdb.config import Project

    project = Project(base / "projects/shop")
    project.init()
    store = chats.ChatStore(project)
    cid = store.create("chat", None, "대화 속도", mode="plain")["id"]

    async def answer(project, question, history, choice, on_query, enter, **kw):
        enter("model")
        await asyncio.sleep(FIRST_MS / 1000)
        kw["on_report"](TEXT)
        await asyncio.sleep((FINAL_MS - FIRST_MS) / 1000)
        return agent.Answer(text=TEXT), None

    with (patch.object(agent, "credentials_ready", return_value=True), patch.object(web, "answered", answer),
          patch.object(web.ctxwindow, "ask_anthropic", AsyncMock()), socket.socket() as listener):
        listener.bind(("127.0.0.1", 0))
        port, token = listener.getsockname()[1], secrets.token_hex(16)
        app = web.create_app(project.root.parent, port, token)
        service = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=service.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if service.started:
                    break
                time.sleep(.05)
            else:
                raise RuntimeError("test server did not start")
            yield f"http://127.0.0.1:{port}/?token={token}#/shop/ask/{cid}", store, cid
        finally:
            service.should_exit = True
            thread.join(10)


# Start inside the click, so browser driver scheduling is not counted. Poll on animation frames
# until the answer for THIS unique question is in the viewport.
MEASURE = """([question, text]) => new Promise((resolve, reject) => {
  const send = document.querySelector('[data-key=send]');
  if (!send || send.disabled || send.getAttribute('aria-disabled')) return reject(Error("Cannot send"));
  const result = {};
  const visible = el => {
    if (!el || !el.offsetWidth) return false;
    const bounds = el.getBoundingClientRect();
    return bounds.bottom > 0 && bounds.top < innerHeight;
  };
  const start = performance.now();
  function read() {
    const ms = Math.round(performance.now() - start);
    const row = [...document.querySelectorAll('.entry')].find(el => el.querySelector('.q-text')?.textContent === question);
    if (visible(row) || (send.matches('[aria-busy=true]') && visible(send))) result.feedback ??= ms;
    const answer = row?.querySelector('.answer .md');
    if (visible(answer) && answer.textContent.includes(text)) {
      result.first ??= ms;
      if (!row.classList.contains("pending")) {
        result.final = ms;
        result.timing = visible(row.querySelector(".fact-elapsed"));
        return resolve(result);
      }
    }
    if (ms > 10000) return reject(Error("Timed out waiting for the answer"));
    requestAnimationFrame(read);
  }
  send.click();
  requestAnimationFrame(read);
})"""


def run(samples):
    from playwright.sync_api import sync_playwright

    rows = []
    errors = []
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
        base = Path(folder)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ASKDB_", "ANTHROPIC_", "CLAUDE_"))}
        env.update(ASKDB_CONFIG_DIR=str(base / "cfg"), ASKDB_DATA_DIR=str(base / "projects"), ASKDB_BACKEND="claude_api")
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        url, store, cid = stack.enter_context(server(base))
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch()
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.wait_for_selector("#question")
        for n in range(samples):
            question = f"질문 {n + 1}"
            page.fill("#question", question)
            sample = page.evaluate(MEASURE, [question, TEXT])
            entry = store.entries(cid)[-1]
            if entry["question"] != question or entry.get("error") or entry["text"] != TEXT:
                raise RuntimeError("The answer was not saved correctly")
            sample["server"] = round(entry["timing"]["time_split"]["total"] * 1000)
            sample["first_overhead"] = sample["first"] - FIRST_MS
            sample["final_overhead"] = sample["final"] - FINAL_MS
            rows.append(sample)
        if errors:
            raise RuntimeError(errors)
        page.reload()
        page.wait_for_selector(".entry:not(.pending) .answer")
        timed = page.locator(".entry .fact-elapsed").count()
        version = browser.version
    quantiles = {}
    for key in [*LIMITS_MS, "server"]:
        values = sorted(r[key] for r in rows)
        quantiles[key] = {"p50": statistics.median(values), "p95": values[math.ceil(.95 * samples) - 1]}
    return {"samples": samples, "browser": version, "fixture_ms": {"first": FIRST_MS, "final": FINAL_MS},
            "limits_ms": LIMITS_MS, "results_ms": quantiles, "timing_after_reload": timed, "raw_ms": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--check", action="store_true", help="fail on a p95 or missing timing label")
    args = parser.parse_args()
    if not 1 <= args.samples <= 20:
        parser.error("1 to 20 samples required")
    checkout = args.checkout.resolve()
    if not (checkout / "askdb" / "web.py").is_file():
        parser.error("--checkout must name an AskDB source directory")
    sys.path.insert(0, str(checkout))
    results = run(args.samples)
    text = json.dumps(results, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    if args.check:
        failures = [key for key, limit in LIMITS_MS.items() if results["results_ms"][key]["p95"] > limit]
        if results["timing_after_reload"] != args.samples or not all(row["timing"] for row in results["raw_ms"]):
            failures.append("timing")
        if failures:
            raise SystemExit("Failed chat gates: " + ", ".join(failures))


if __name__ == "__main__":
    main()
