"""A single "~" is a range in Korean ("2~50열"), never strikethrough: that takes "~~", in the Python
renderer (answers as slides, wiki share files, reports) and in the page's."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from askdb import md, web

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
RANGES = ("표 5개(2~50열, 2~5000행)", "3~5명, 10~20%", "a ~b~ c", "~5 그리고 10~ 20", "(2~3)~(4~5)")


def test_python_renderers_keep_ranges():
    for text in RANGES:
        assert md.to_html(text) == f"<p>{text}</p>" and md.plain(text) == text
        assert not any(run["strike"] for run in md.inline(text))
        assert "<del>" not in md.to_html(f"| 값 |\n| --- |\n| {text} |")
    assert md.to_html("~~옛~~ 2~5") == "<p><del>옛</del> 2~5</p>"


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScriptCore on this system")
def test_the_page_renderer_keeps_ranges(tmp_path):
    script = tmp_path / "t.mjs"
    script.write_text(f"""
const {{ parse }} = await import({json.dumps(str(web.STATIC / "markdown.js"))});
print(JSON.stringify({json.dumps([*RANGES, "~~옛~~ 2~5"], ensure_ascii=False)}.map((t) => parse(t))));
""", encoding="utf-8")
    found = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    *kept, struck = [json.dumps(nodes, ensure_ascii=False) for nodes in json.loads(found)]
    for text, nodes in zip(RANGES, kept):
        assert '"del"' not in nodes and "".join(re.findall(r'"text": "([^"]*)"', nodes)) == text
    assert struck.count('"del"') == 1
