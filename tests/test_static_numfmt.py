"""Numbers on screen go through ui.num, which never throws.

A site entry without `max_pages` (allowed: the crawl uses 50) made `num(source.max_pages)` throw
"Cannot read properties of undefined (reading 'toLocaleString')" in the 자료 list; the list is repainted after every
category change, so creating a category such as 'git저장소' showed that text in the dialog. ui.num now formats what it
can and shows "—" for the rest, and no module may call toLocaleString on a value of its own."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")

# The only places that may call toLocaleString: the safe formatter itself, the chart module (standalone, it guards
# null and undefined and formats Number(v)) and a constant of the box diagram module (standalone).
ALLOWED = {
    "ui.js": 2,  # inside num(): a bigint and a finite number
    "chart.js": 1,
    "boxdiagram.js": 1,
}


def test_no_raw_to_locale_string_outside_the_safe_formatter():
    found = {}
    for path in sorted(STATIC.glob("*.js")):
        count = len(re.findall(r"\.toLocaleString\(", path.read_text(encoding="utf-8")))
        if count:
            found[path.name] = count
    assert found == ALLOWED, f"use num() from ui.js instead of toLocaleString: {found}"


def test_the_allowed_ones_are_guarded():
    chart = (STATIC / "chart.js").read_text(encoding="utf-8")
    assert 'v === null || v === undefined ? "-" : Number(v).toLocaleString' in chart
    box = (STATIC / "boxdiagram.js").read_text(encoding="utf-8")
    assert "LIMITS.source.toLocaleString()" in box and re.search(r"source:\s*\d", box)


def test_local_num_helpers_wrap_the_safe_one():
    for name in ("dashcards.js", "gitview.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "num as safeNum" in text and "const num = (n) => safeNum(Number(n));" in text, name


def test_the_site_card_and_the_review_counts():
    sources = (STATIC / "sources.js").read_text(encoding="utf-8")
    assert "`최대 ${num(source.max_pages)}쪽`" in sources  # num never throws; the server fills max_pages
    autoorg = (STATIC / "autoorg.js").read_text(encoding="utf-8")
    # `[].length && x` puts a bare "0" in the dialog
    assert "structure.length > 0 && h(" in autoorg and "titles.length > 0 && h(" in autoorg


def run(tmp_path, body: str):
    module = STATIC / "ui.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(f"import {{ num }} from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
                     "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


@needs_js
def test_num_formats_numbers_and_never_throws(tmp_path):
    [got] = run(tmp_path, """out([num(1234), num(0), num(-5), num(1234.5), num(2.345, 1), num("42"), num(12345678901n),
      num(undefined), num(null), num(NaN), num(Infinity), num(""), num("abc"), num({}), num([]), num(true)]);""")
    assert got == ["1,234", "0", "-5", "1,234.5", "2.3", "42", "12,345,678,901",
                   "—", "—", "—", "—", "—", "—", "—", "—", "—"]


@needs_js
def test_num_with_a_bad_digits_argument_falls_back(tmp_path):
    [got] = run(tmp_path, 'out([num(1.23456, -1), num(1.23456, 99), num(1.23456, "x"), num(3, 0)]);')
    assert got == ["1.23456", "1.23456", "1.23456", "3"]
