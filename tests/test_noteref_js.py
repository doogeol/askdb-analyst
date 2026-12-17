"""static/noteref.js (note chat citations and the insert of an answer into a note), run in a bare JavaScript engine."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = [JSC, "-m"] if Path(JSC).is_file() else ([shutil.which("node")] if shutil.which("node") else None)
needs_js = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine here")


def js(tmp_path, body: str, **given):
    module = STATIC / "noteref.js"
    probe = tmp_path / "probe.mjs"
    probe.write_text(
        f"import * as R from {json.dumps(module.as_uri() if 'node' in ENGINE[0] else str(module))};\n"
        + "".join(f"const {name} = {json.dumps(value, ensure_ascii=False)};\n" for name, value in given.items())
        + "const out = (v) => (globalThis.print || console.log)(JSON.stringify(v));\n" + body, encoding="utf-8")
    done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


@needs_js
def test_ref_matches_the_server_pattern(tmp_path):
    [found] = js(tmp_path, "out([...T.matchAll(R.REF)].map((m) => m[1]));", T="가 [§1] 나 [§23] 다 [§1234] [§] [§x] [1]")
    assert found == ["1", "23"]  # three digits at most, as note_chat.REF


@needs_js
def test_strip_refs_takes_out_both_kinds_of_marker_outside_code(tmp_path):
    text = "설치는 먼저 합니다 [§2]. 그 뒤 점검 [1], 또 [2, 3] 합니다.\n```\na[1] = b [§9]\n```\n`x[1]` 는 그대로 [§4]\nlink [a](b)[1](c)"
    [out] = js(tmp_path, "out(R.stripRefs(T));", T=text)
    assert out == ("설치는 먼저 합니다. 그 뒤 점검, 또 합니다.\n```\na[1] = b [§9]\n```\n`x[1]` 는 그대로\nlink [a](b)[1](c)")


@needs_js
def test_compose_insert_at_the_end_in_the_middle_and_with_blank_lines_normalised(tmp_path):
    base = "# 제목\n\n앞 문단\n\n뒤 문단\n"
    q = "설치는 어떻게 하나요?"
    a = "먼저 내려받습니다 [§2].\n\n그다음 설치합니다 [1]."
    end, mid, blank = js(tmp_path, """
const day = "2026-12-17";
out(R.composeInsert(B, B.length, Q, A, day));
out(R.composeInsert(B, B.indexOf("\\n\\n뒤"), Q, A, day));
out(R.composeInsert("# 제목\\n\\n\\n\\n\\n앞\\n\\n\\n\\n\\n\\n뒤\\n", "# 제목\\n\\n\\n\\n\\n앞".length, Q, A, day));
""", B=base, Q=q, A=a)
    block = "## 설치는 어떻게 하나요?\n\n먼저 내려받습니다.\n\n그다음 설치합니다.\n\n> 대화에서 AI가 쓴 답입니다 (2026-12-17). 확인한 뒤 쓰세요."
    assert end["base"] == base and mid["base"] == base  # base comes back as it was
    assert end["text"] == f"# 제목\n\n앞 문단\n\n뒤 문단\n\n{block}\n"
    assert mid["text"] == f"# 제목\n\n앞 문단\n\n{block}\n\n뒤 문단\n"
    assert blank["text"] == f"# 제목\n\n\n\n\n앞\n\n{block}\n\n뒤\n"  # one blank line on both sides of the insert
    assert "[§" not in end["text"] and "[1]" not in end["text"]


@needs_js
def test_the_question_is_one_line_of_sixty(tmp_path):
    long = "가나다라 " * 40 + "\n둘째 줄"
    [done] = js(tmp_path, 'out(R.composeInsert("", 0, Q, "답", "2026-01-02").text);', Q=long)
    title = done.split("\n")[0]
    assert title.startswith("## ") and "\n" not in title and len(title) - 3 <= 60 and title.endswith("…")
    [empty] = js(tmp_path, 'out(R.composeInsert("", 0, "  ", "답", "2026-01-02").text.split("\\n")[0]);')
    assert empty == "## 질문"


@needs_js
def test_section_at_finds_a_ref_by_its_number(tmp_path):
    refs = [{"k": 1, "title": "a"}, {"k": 3, "title": "c"}]
    found, nothing = js(tmp_path, "out(R.sectionAt(REFS, 3)); out(R.sectionAt(REFS, 99));", REFS=refs)
    assert found == refs[1] and nothing is None


@needs_js
def test_read_line_map_follows_the_read_view_numbering(tmp_path):
    # the 읽기 view drops leading blank lines, `askdb:auto` lines and a leading `# <title>` (wikitext.readable/dropTitle)
    body = "\n# 설치 안내\n\n소개\n<!-- askdb:auto x -->\n## 절 1\n\n본문\n"
    plain, other = js(tmp_path, """
const m = R.readLineMap(B, "설치 안내");
out({ toRead: [4, 6, 8].map(m.toRead), toBody: [2, 3, 5].map(m.toBody) });
const n = R.readLineMap("# 다른 제목\\n\\n본문", "설치 안내");
out({ toRead: [1, 3].map(n.toRead), toBody: [1, 3].map(n.toBody) });
""", B=body)
    # body line 4 "소개" is read line 2; 6 "## 절 1" is 3 (the auto line is gone); 8 "본문" is 5
    assert plain == {"toRead": [2, 3, 5], "toBody": [4, 6, 8]}
    assert other == {"toRead": [1, 3], "toBody": [1, 3]}  # another title stays: lines are the body's
