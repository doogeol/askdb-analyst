"""Measure real AskDB screens with a disposable, offline project and a local copy of axe-core."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

VIEWS = ("ask", "wiki", "calendar", "stickies", "sources", "dash", "agent", "stats", "settings")
WIDTHS = (390, 1366)
THEMES = ("light", "dark")
SCAN = """async () => {
  const result = await axe.run(document, {
    runOnly:{type:'tag', values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']},
    resultTypes:['violations','incomplete']
  });
  const bad = result.violations.map(v => ({id:v.id,impact:v.impact,
      nodes:v.nodes.map(n => ({target:n.target.join(' '), reason:n.failureSummary}))}));
  return {violations:bad, passes:result.passes.length, review:result.incomplete.map(v=>v.id),
          overflow:document.documentElement.scrollWidth - innerWidth};
}"""


def audit(checkout, axe, output, pictures):
    from playwright.sync_api import sync_playwright

    os.chdir(checkout)
    sys.path[:0] = [str(checkout), str(checkout / "tests/browser")]
    from askdb.config import Project
    import note_server

    rows = []
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        os.environ["ASKDB_CONFIG_DIR"] = str(folder / "cfg")
        os.environ["PYTHONPATH"] = os.pathsep.join([str(checkout), os.environ.get("PYTHONPATH", "")])
        project = Project(folder / "workspace" / "team")
        project.init()
        note_server.make_wiki(project, 8)
        note_server.seed(project)
        proc, url = note_server.start(project.root.parent, folder / "cfg", folder / "fake.log")
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome")
                for width in WIDTHS:
                    for theme in THEMES:
                        page = browser.new_page(viewport={"width": width, "height": 850}, color_scheme=theme,
                                                has_touch=width < 600, is_mobile=width < 600, reduced_motion="reduce")
                        errors = []
                        page.on("pageerror", lambda e: errors.append(type(e).__name__))
                        page.route("**/*", lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(url).netloc
                                   else r.abort())
                        page.goto(url.split("#")[0] + "#/team/ask")
                        page.evaluate(axe.read_text(encoding="utf8"))
                        version = page.evaluate("axe.version")
                        for view in VIEWS:
                            page.evaluate("v => location.hash = '#/team/' + v", view)
                            page.wait_for_selector(f"html[data-view='{view}'] #v-{view}:visible", timeout=10000)
                            page.wait_for_timeout(450)
                            assert page.evaluate("document.documentElement.dataset.theme") == theme
                            if pictures:
                                page.screenshot(path=pictures / f"{view}-{width}-{theme}.png")
                            row = page.evaluate(SCAN)
                            row.update(view=view, theme=theme, width=width, errors=errors[:])
                            errors.clear()
                            rows.append(row)
                            print(view, theme, width, [(v["id"], len(v["nodes"])) for v in row["violations"]],
                                  row["overflow"], row["errors"], flush=True)
                        page.close()
                output.write_text(json.dumps({"browser": browser.version, "axe": version, "screens": rows},
                                             ensure_ascii=False, indent=2), encoding="utf8")
                browser.close()
        finally:
            proc.terminate()
            proc.wait(15)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--axe", type=Path, required=True, help="Path to axe-core 4.10.3 axe.min.js")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--pictures", type=Path)
    args = ap.parse_args()
    audit(args.checkout.resolve(), args.axe.resolve(), args.output.resolve(),
          args.pictures.resolve() if args.pictures else None)
