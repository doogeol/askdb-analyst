"""static/wavediagram.js: nothing it may not do, the hooks that reach it, and (with a JavaScript engine) its numbers."""
import json
import re
import shutil
import subprocess

import pytest

from askdb import wave_analog as wa
from test_chat_diagram import ENGINE, STATIC
from test_static import BANNED, static_files

SOURCE = (STATIC / "wavediagram.js").read_text(encoding="utf-8")


def test_the_module_cannot_inject_markup_or_store_anything():
    for banned in BANNED:
        assert banned not in SOURCE, banned
    for word in ("window.open", "localStorage", "sessionStorage", "fetch(", "XMLHttpRequest", "<script", "http://", "https://"):
        assert word not in SOURCE, word
    assert "textContent" in SOURCE and "style.setProperty" in SOURCE and "--wv-x" in SOURCE
    assert "stage.style.setProperty" in SOURCE and "element.style.setProperty" in SOURCE


def test_the_hooks_reach_it():
    files = static_files()
    assert 'import { waveNode } from "./wavediagram.js";' in files["wikidiagram.js"]
    assert 'if (lang === "wave") return waveNode(app, source, live, { failed });' in files["wikidiagram.js"]
    assert 'block.lang === "wave") && ctx.diagram' in files["markdown.js"]
    assert 'lang === "wave" ? "파형을 그리지 못했습니다 (형식 오류)"' in files["ask.js"]
    assert 'card?.lang === "wave"' in files["dashcards.js"] and 'what.lang === "wave"' in files["dashnew.js"]
    assert 'lang: "wave"' in SOURCE and "/wiki/diagram" in SOURCE
    assert "figure.waveSource" in SOURCE and "figure.source" not in SOURCE.replace("figure.waveSource", "")  # not repainted as mermaid


def test_the_stylesheet_holds_the_wave_rules_with_the_apps_own_tokens():
    css = static_files()["wiki.css"]
    block = css[css.index("/* Waveforms"):]
    for rule in (".wv-view{", ".wv-stage{position:relative;width:var(--wv-w);height:var(--wv-h)}", ".wv-layer{", ".wv-cur{",
                 ".wv-cur.wv-hover{", ".wv-cur.wv-b{", ".wv-more{", ".wv-read{", "@media print{.wv-layer"):
        assert rule in block, rule
    assert "left:var(--wv-x)" in block and "--wv-y0" in block and "--wv-y1" in block
    assert "transition" not in block and "animation" not in block and "url(" not in block and "@import" not in block


def test_the_buttons_and_the_keys_of_the_design_are_there():
    for word in ("코드 보기", "WaveDrom JSON 복사", "자료 고정본 복사", '"Escape"', '"Enter"', '" "', "ArrowLeft", "ArrowRight",
                 '"Home"', '"End"', "shiftKey", "wv-more", 'aria-live', "pointermove", "pointerleave", "role: \"group\""):
        assert word in SOURCE, word


# --- the pure helpers, run in an engine ---------------------------------------------------------------------------

def pure() -> str:
    """The numbers-and-readout half of the module (no DOM)."""
    return SOURCE[SOURCE.index("// --- numbers"):SOURCE.index("// --- drawing it")]


JXA = shutil.which("osascript")   # on a Mac, JavaScriptCore through `osascript -l JavaScript`: an engine when jsc/node are absent
needs_js = pytest.mark.skipif(ENGINE is None and JXA is None, reason="no JavaScript engine here")


def run(tmp_path, expr: str, **given):
    """The value of the JavaScript expression `expr` (JSON text it makes), with `given` as constants and the pure half
    of the module in scope."""
    head = "".join(f"const {k} = {json.dumps(v, ensure_ascii=False)};\n" for k, v in given.items()) + pure().replace("export ", "")
    probe = tmp_path / ("probe.js" if ENGINE is None else "probe.mjs")
    if ENGINE is None:
        probe.write_text("function run() { return eval(%s); }\n" % json.dumps(head + "\n" + expr), encoding="utf-8")
        done = subprocess.run([JXA, "-l", "JavaScript", str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    else:
        probe.write_text(head + "\n(globalThis.print || console.log)(" + expr + ");\n", encoding="utf-8")
        done = subprocess.run([*ENGINE, str(probe)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


VALUES = [0.0000012, 0, 1500, 1.5, -0.00162, 2.5e6, 999.96, 1e-9, 123456, 0.5, 3e9, 4.7e-15, 12, 100, 1e12, -5, 2.5, 0.25,
          0.99995, 999999.5, 1 / 3, 7.77e-7, -1234.5678, 5e-4, 1e-3, 65.5, 0.045, 1.005, 2.675, 99.995]


@needs_js
def test_si_is_the_same_text_as_python(tmp_path):
    got = run(tmp_path, "JSON.stringify(values.map((v) => [si(v, 'V'), si(v), si(v, 'Hz', 3)]))", values=VALUES)
    for value, said in zip(VALUES, got):
        assert said == [wa.si(value, "V"), wa.si(value), wa.si(value, "Hz", 3)], value


READOUT = {"v": 1, "w": 700, "h": 260, "tick": {"time": 1e-8, "unit": "s"},
           "rows": [{"x0": 100.5, "x1": 612.5, "y0": 40, "y1": 120, "t0": 0, "t1": 16}],
           "lanes": [{"name": "clk", "row": 0, "y0": 50, "y1": 82, "cells": [[0, 16, "p", ""]], "period": 1, "phase": 0},
                     {"name": "data", "row": 0, "y0": 90, "y1": 122, "cells": [[0, 2, "x", ""], [2, 5, "=", "0xA5"], [5, 16, "0", ""]]}],
           "analog": [{"name": "vout", "y0": 140, "y1": 240, "x0": 100.5, "x1": 612.5, "t0": 0, "t1": 0.005, "xunit": "s",
                       "v0": -2, "v1": 2, "yunit": "V", "lo": [0, 1, 1.5, 0.5], "hi": [0, 1, 1.9, 0.5], "approx": False}],
           "cursors": []}


@needs_js
def test_the_readout_reads_ticks_states_and_values(tmp_path):
    got = run(tmp_path, """(() => {
const at = (x, y) => ({ x, y });
return JSON.stringify([
  timeAt(ro, { kind: "row", index: 0 }, 100.5 + 32 * 3.5),
  timeAt(ro, { kind: "row", index: 0 }, 0),
  readText(ro, at(100.5 + 32 * 3.5, 60), null, null),
  readText(ro, null, at(100.5 + 32, 60), at(100.5 + 32 * 5, 60)),
  readText(ro, at(100.5 + 256, 200), null, null),
  moveFor(ro, at(100.5, 60), "ArrowRight", false),
  moveFor(ro, at(100.5, 60), "ArrowRight", true),
  moveFor(ro, at(100.5, 60), "ArrowLeft", false),
  moveFor(ro, at(300, 60), "End", false),
  moveFor(ro, at(300, 60), "q", false),
  pinNext({ a: null, b: null }, "x"), pinNext({ a: "a", b: null }, "b"), pinNext({ a: "a", b: "b" }, "c"),
  contextAt(ro, 45), contextAt(ro, 200), contextAt(ro, 130),
]); })()""", ro=READOUT)
    t35, t0, hover, pinned, analog, right, fast, left, end, none, p1, p2, p3, row, lane, between = got
    assert t35 == 3.5 and t0 == 0
    assert hover == "t = 3.5틱 (35 ns) · clk 0 · data 0xA5 · vout 0 V"
    assert "Δt 4틱 (40 ns, 25 MHz)" in pinned and ". " in pinned
    assert analog.startswith("t = 2.5 ms") and "vout 1.5~1.9 V" in analog
    assert right == {"x": 132.5, "y": 60} and fast["x"] == pytest.approx(100.5 + 320) and left == {"x": 100.5, "y": 60}
    assert end["x"] == 612.5 and none is None
    assert p1 == {"a": "x", "b": None} and p2 == {"a": "a", "b": "b"} and p3 == {"a": "c", "b": None}
    assert row == {"kind": "row", "index": 0} and lane == {"kind": "analog", "index": 0} and between["kind"] in ("row", "analog")
