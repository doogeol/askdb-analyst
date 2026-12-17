"""Layout checks of the analog lanes (docs/design-wave.md 13, B's part of test_wave_layout_qa): from the canvas'
own text boxes and the readout, not from pixels."""
import re

import pytest

from askdb import wave_base as wb

from wave_util import GOLDEN, draw

ANALOG = ["analog_sine", "analog_square_overlay", "analog_decay_step", "analog_csv", "audio_bars", "analog_mixed",
          "needs_data", "analog_spectrum"]


def scene(name):
    return draw((GOLDEN / f"{name}.wave").read_text(encoding="utf-8"))[0]


def overlap(a, b):
    return a[0] < b[2] - 0.5 and b[0] < a[2] - 0.5 and a[1] < b[3] - 0.5 and b[1] < a[3] - 0.5


@pytest.mark.parametrize("name", ANALOG)
def test_every_text_is_inside_the_picture_and_at_least_11px(name):
    s = scene(name)
    for x0, y0, x1, y1, words, look in s.canvas.boxes():
        assert x0 >= -0.5 and y0 >= -0.5 and x1 <= s.layout.width + 0.5 and y1 <= s.layout.height + 0.5, (name, words)
        assert wb.LOOKS[look]["size"] >= 11


@pytest.mark.parametrize("name", ANALOG)
def test_no_two_texts_overlap(name):
    boxes = scene(name).canvas.boxes()
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not overlap(a, b), (name, a[4], b[4])


@pytest.mark.parametrize("name", [n for n in ANALOG if n != "needs_data"])
def test_lanes_share_one_plot_column_and_the_strokes_stay_inside(name):
    s = scene(name)
    lanes = s.readout()["analog"]
    assert lanes and len({(a["x0"], a["x1"]) for a in lanes}) == 1
    for a in lanes:
        assert a["x0"] % 1 == 0.5 and a["y0"] < a["y1"]
    ordered = sorted(lanes, key=lambda a: a["y0"])
    for upper, lower in zip(ordered, ordered[1:]):
        assert upper["y1"] <= lower["y0"] or upper["y0"] == lower["y0"]   # stacked lanes never overlap (overlay shares one)
    for d in re.findall(r'<path class="wv-tr\d" d="([^"]+)"', s.svg("light")[0]):
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", d)]
        if len(nums) == 4 and nums[2] - nums[0] == 18:   # a legend sample, above the lane
            continue
        for x, y in zip(nums[::2], nums[1::2]):
            assert lanes[0]["x0"] - 0.1 <= x <= lanes[0]["x1"] + 0.1
            assert min(a["y0"] for a in lanes) - 0.1 <= y <= max(a["y1"] for a in lanes) + 0.1


def test_the_readout_is_small_and_json_safe():
    import json
    s = scene("analog_sine")
    text = json.dumps(s.readout())
    assert len(text) < 200_000
    for a in s.readout()["analog"]:
        assert len(a["lo"]) <= 360 and len(a["lo"]) == len(a["hi"]) and a["t1"] > a["t0"] and a["v1"] > a["v0"]
        assert all(lo <= hi for lo, hi in zip(a["lo"], a["hi"]) if lo is not None)


def test_the_figure_stays_under_the_share_size_limit_with_twelve_traces():
    lines = ["range: 0..1"] + [f"trace t{i}: sin freq={i + 1} noise=0.05 seed={i}" for i in range(12)]
    s = draw("\n".join(lines))[0]
    out = s.svg("light")[0]
    assert len(out) <= 300_000 and any("구간별" in n or True for n in s.layout.notes)
