"""The AI dialog and job indicator for notes without a size cap (wikiai.js), and the long-generation module's
promise that it writes nothing (wiki_longgen.py)."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from askdb import web
from test_static import BANNED, JSC, SCRIPTS, static_files


def test_wikiai_is_served_and_checked():
    assert "wikiai.js" in SCRIPTS
    text = static_files()["wikiai.js"]
    for word in BANNED:
        assert word not in text, word
    assert "회사" not in text


def test_no_old_cap_is_promised():
    text = static_files()["wikiai.js"]
    for gone in ("listed.limit", "talks.limit", "talks.each", "자까지 보내", "chat.cut", "chat_cut", "60,000"):
        assert gone not in text, gone
    for words in ("섹션", "개 사용", "sent.material", "sent.sections", "sent.continued", "잘림 없이 나눠 읽고"):
        assert words in text, words
    for words in ("자료 읽는 중", "이어 쓰는 중"):   # the indicator of every AI job (aijobs.js)
        assert words in static_files()["aijobs.js"], words


def function_text(text: str, name: str) -> str:
    start = text.index(f"function {name}(")
    return text[start:text.index("\n}\n", start) + 2]


def test_the_indicator_says_how_far_a_long_job_is():
    text = static_files()["aijobs.js"]
    if not JSC.exists():
        pytest.skip("no JavaScript engine here; the source checks above still ran")
    stages = re.search(r"const STAGES = \{.*?\};", text, re.S)[0]
    script = "\n".join([
        "const num = (n) => n.toLocaleString('en-US');",
        "const stateOf = (job) => (job.lost ? 'lost' : job.running ? 'running' : job.result ? 'ready' : 'failed');",
        "const kinds = new Map();",
        stages, function_text(text, "progressOf"), function_text(text, "wordOf").replace("export ", ""),
        *(f"print(JSON.stringify(wordOf({json.dumps(job)})));" for job in (
            {"running": True, "stage": "model", "mode": "new"},
            {"running": True, "stage": "section", "mode": "new", "progress": {"section": [3, 8]}},
            {"running": True, "stage": "rest", "mode": "new", "progress": {"section": [3, 8], "rest": [2, 8]}},
            {"running": True, "stage": "section", "mode": "edit", "progress": {"section": [1, 4]}},
            {"running": True, "stage": "sources", "mode": "new", "progress": {"sources": [5, 12]}},
            {"running": True, "stage": "outline", "mode": "new", "progress": None},
            {"running": True, "stage": "queued", "mode": "new"}))])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "word.js"
        path.write_text(script, encoding="utf-8")
        out = subprocess.run([str(JSC), str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    assert [json.loads(line) for line in out.splitlines()] == [
        "AI 작성 중", "AI 3/8 섹션", "AI 3/8 섹션 · 이어 쓰는 중 2/8", "AI 1/4 부분", "AI 자료 읽는 중 5/12",
        "AI 개요 쓰는 중", "AI 차례 대기"]


def test_wikiai_parses_as_a_module():
    if not JSC.exists():
        pytest.skip("no JavaScript engine here")
    path = web.STATIC / "wikiai.js"
    done = subprocess.run([str(JSC), "-e", f"checkModuleSyntax(readFile({json.dumps(str(path))})); print('ok')"],
                          capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.stdout.strip() == "ok", done.stderr


def test_the_long_generation_module_cannot_write():
    source = (web.STATIC.parent / "wiki_longgen.py").read_text(encoding="utf-8")
    for word in ("write_file", "write_json", "write_private", ".act(", "save_page", "new_note", "draft_put",
                 "hub.edit", "model.patch", "wiki.index"):
        assert word not in source, word
    assert not re.search(r"(?<![\w.])open\(|\.open\(|write_text|write_bytes|unlink", source)
