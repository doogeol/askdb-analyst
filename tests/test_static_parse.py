"""Every module of static/ parses (a SyntaxError in one would blank the whole page). Skipped without a JavaScript engine."""
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
NODE = shutil.which("node")
needs_js = pytest.mark.skipif(not Path(JSC).is_file() and not NODE, reason="no JavaScript engine here")


@needs_js
@pytest.mark.parametrize("path", sorted(STATIC.glob("*.js")), ids=lambda p: p.name)
def test_the_module_parses(path, tmp_path):
    if NODE:  # `--check` reads a .js file as a script: the module is checked under its module name
        copy = tmp_path / (path.stem + ".mjs")
        copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr
        return
    # jsc has no check-only switch: the module graph is parsed before anything runs, so a SyntaxError is reported first;
    # a ReferenceError for the page's own objects (document, window) is the run that starts after a good parse.
    done = subprocess.run([JSC, "-m", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert "SyntaxError" not in done.stdout + done.stderr, done.stdout + done.stderr
