"""Every script of the page parses the way the page loads it (docs/design-dock.md §7): a classic script
(<script src> without type=module) as a script, every other one as a module. A syntax error in one of them stops
the whole page."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from askdb import web

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")


def classic_scripts() -> set[str]:
    found = set()
    for page in web.STATIC.glob("*.html"):
        for tag in re.findall(r"<script\b[^>]*>", page.read_text(encoding="utf-8")):
            src = re.search(r'src="/static/([\w.]+\.js)"', tag)
            if src and 'type="module"' not in tag:
                found.add(src.group(1))
    return found


def test_the_classic_scripts_are_the_known_ones():
    assert classic_scripts() == {"layout.js", "look.js", "chart.js"}


def test_every_script_parses():
    node = shutil.which("node")
    if not JSC.is_file() and not node:
        pytest.skip("no JavaScript engine here")
    classic, bad = classic_scripts(), []
    for path in sorted(web.STATIC.glob("*.js")):
        if JSC.is_file():
            check = "checkScriptSyntax" if path.name in classic else "checkModuleSyntax"
            done = subprocess.run([str(JSC), "-e", f"{check}(read({json.dumps(str(path))}))"],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        else:
            kind = [] if path.name in classic else ["--input-type=module"]
            done = subprocess.run([node, "--check", *kind], input=path.read_text(encoding="utf-8"),
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        if done.returncode != 0:
            bad.append(f"{path.name}: {(done.stdout + done.stderr).strip()[:200]}")
    assert not bad, bad
