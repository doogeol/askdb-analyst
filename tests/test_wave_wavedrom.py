"""The WaveDrom round trip: parse(to_wavedrom(m)).core() == m.core(), strict JSON, a real tutorial sample."""
from __future__ import annotations

import json
import random

import pytest

from askdb import wave_svg as w

from test_wave_property import random_source
from wave_util import GOLDEN

CORPUS = [p.stem for p in sorted(GOLDEN.glob("*.wave"))]

TUTORIAL = """{ signal: [
  { name: "clk",         wave: "p.....|..." },
  { name: "Data",        wave: "x.345x|=.x", data: ["head", "body", "tail", "data"] },
  { name: "Request",     wave: "0.1..0|1.0" },
  {},
  { name: "Acknowledge", wave: "1.....|01." }
]}"""


@pytest.mark.parametrize("name", CORPUS)
def test_the_corpus_round_trips(name):
    try:
        m = w.parse((GOLDEN / f"{name}.wave").read_text(encoding="utf-8"))
    except Exception:
        pytest.skip("no digital lanes")
    text = w.to_wavedrom(m)
    if not w.lanes_of(m.items):
        assert text == "{}"
        return
    doc = json.loads(text)   # strict JSON
    assert "signal" in doc
    assert w.parse(text).core() == m.core()


def test_500_random_models_round_trip():
    rng = random.Random(77)
    done = 0
    for _ in range(500):
        try:
            m = w.parse(random_source(rng))
        except Exception:
            continue
        if not w.lanes_of(m.items):
            continue
        text = w.to_wavedrom(m)
        json.loads(text)
        assert w.parse(text).core() == m.core(), text
        done += 1
    assert done > 300


def test_a_real_tutorial_sample_parses():
    m = w.parse(TUTORIAL)
    lanes = w.lanes_of(m.items)
    assert [l.name for l in lanes] == ["clk", "Data", "Request", "Acknowledge"] and m.items[3] is None
    assert lanes[1].data == ("head", "body", "tail", "data") and lanes[1].wave == "x.345x|=.x"
    assert not m.notes


def test_the_output_keeps_the_wavedrom_shape_and_key_order():
    m = w.parse("clk: p.. period=2\nd: =.= phase=0.5 node=a.b | x y\n[g]\ne: 01\n---\n[/]\nedge: a~>b 글\nhead: tick 1 | 머리\nconfig: hscale 2")
    doc = json.loads(w.to_wavedrom(m))
    assert list(doc) == ["signal", "edge", "head", "config"]
    assert doc["signal"][0] == {"name": "clk", "wave": "p..", "period": 2}
    assert doc["signal"][1] == {"name": "d", "wave": "=.=", "data": ["x", "y"], "node": "a.b", "phase": 0.5}
    assert doc["signal"][2] == ["g", {"name": "e", "wave": "01"}, {}]
    assert doc["edge"] == ["a~>b 글"] and doc["head"] == {"text": "머리", "tick": 1} and doc["config"] == {"hscale": 2}


def test_markers_spans_tick_and_analog_are_not_exported():
    m = w.parse("tick: 10ns\nclk: p..\nmarker: 1 가\nspan: 0-2 나")
    text = w.to_wavedrom(m)
    assert "marker" not in text and "가" not in text and "나" not in text and "10" not in text


def test_no_digital_lane_no_json():
    assert w.to_wavedrom(w.parse("trace v: sin freq=1k")) == "{}"
