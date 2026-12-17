"""Random waves: nothing but DiagramError(too_big) ever escapes, the width formula holds, notes are strings, repair is
idempotent and changes no picture; and the speed of hundreds of lanes and thousands of ticks."""
from __future__ import annotations

import random
import time

import pytest

from askdb import svg, wave_svg as w
from askdb.diagram import DiagramError
from askdb.wave_base import PADR

from wave_util import allowed, draw

ALPHABET = "pnPNhlHL01zudx=23456789.|" * 2 + "_‾^XZ?*│q가 "
NAMES = ["clk", "d", "ready", "A b", "신호", "x1", "a:b", ""]


def random_source(rng: random.Random) -> str:
    lines = []
    if rng.random() < .5:
        lines.append(f"제목: t{rng.randint(0, 99)}")
    if rng.random() < .4:
        lines.append(f"config: hscale {rng.randint(1, 3)}, pitch {rng.choice([16, 24, 32, 40])}")
    if rng.random() < .3:
        lines.append(rng.choice(["head: tick 0", "head: tock 1 every 2", "foot: tick 3", "head: 글"]))
    letters = iter("abcdefghijklmnop")
    nodes = []
    for _ in range(rng.randint(1, 6)):
        if rng.random() < .12:
            lines.append(rng.choice(["---", "[g]", "[/]"]))
            continue
        n = rng.randint(1, 30)
        wave = "".join(rng.choice(ALPHABET) for _ in range(n))
        name = rng.choice(NAMES)
        line = f'"{name}": {wave}' if ":" in name or not name else f"{name}: {wave}"
        if rng.random() < .3:
            line += f" period={rng.choice([0.5, 1, 2, 3, 0, 'x'])}"
        if rng.random() < .3:
            line += f" phase={rng.choice([0.5, -0.5, 1, 'q'])}"
        if rng.random() < .3:
            k = rng.randint(1, min(n, 6))
            node = ["."] * n
            for i in rng.sample(range(n), k):
                letter = next(letters, None)
                if letter:
                    node[i] = letter
                    nodes.append(letter)
            line += " node=" + "".join(node)
        if rng.random() < .5:
            line += " | " + " ".join(rng.choice(["a", "0x1F", "아주긴라벨입니다", "b"]) for _ in range(rng.randint(0, 8)))
        lines.append(line)
    for _ in range(rng.randint(0, 3)):
        if len(nodes) >= 2 and rng.random() < .8:
            a, b = rng.sample(nodes, 2)
            lines.append(f"edge: {a}{rng.choice(['->', '~>', '-|>', '<->', '+', '-', '~-', '--'])}{b} 라벨")
        else:
            lines.append("edge: z~>y")
    if rng.random() < .3:
        lines.append(f"marker: {rng.uniform(-2, 40):.1f} 표시")
    if rng.random() < .3:
        lines.append(f"span: {rng.randint(0, 6)}-{rng.randint(0, 12)} 폭")
    if rng.random() < .2:
        lines.append("tick: 5ns")
    return "\n".join(lines)


def test_500_random_figures():
    rng = random.Random(20261217)
    drawn = 0
    for _ in range(500):
        source = random_source(rng)
        try:
            s = w.scene(source)
            out, width, height = s.svg("light")
        except DiagramError as exc:
            assert exc.code in ("too_big", "empty"), (exc.code, source)
            continue
        drawn += 1
        L = s.layout
        assert L.degraded is None, source
        assert svg.safe(out) and allowed(out) == []
        assert width == max(L.width, 0) and height == L.height
        if L.ticks and not s.model.title:
            assert width == max(240, L.gutter + L.cols * L.pitch + PADR), source
        assert all(isinstance(n, str) for n in s.model.notes) and all(isinstance(n, str) for n in L.notes)
        for b in L.labels:
            assert b.x1 <= L.width + 0.01 and b.y1 <= L.height + 0.01
    assert drawn > 300


def test_repair_is_idempotent_and_changes_no_picture():
    rng = random.Random(20261217)
    for _ in range(200):
        source = random_source(rng)
        fixed, found = w.repair(source)
        assert w.repair(fixed)[0] == fixed
        try:
            a = w.scene(source).svg("light")[0]
        except DiagramError:
            with pytest.raises(DiagramError):
                w.scene(fixed).svg("light")
            continue
        assert w.scene(fixed).svg("light")[0] == a, source


def mixed(lanes: int, ticks: int) -> str:
    rng = random.Random(5)
    out = []
    for i in range(lanes):
        kind = i % 10
        if kind == 0:
            out.append(f"clk{i}: p{{{ticks}}}")
        elif kind in (1, 2):
            out.append(f"d{i}: " + "".join(rng.choice("0.1..") for _ in range(ticks)).replace(".", "", 0))
        elif kind == 3:
            out.append(f"b{i}: " + "".join(rng.choice("=...x.") for _ in range(ticks)).lstrip(".") + " | a b c")
        else:
            out.append(f"l{i}: " + "".join(rng.choice("01...") for _ in range(ticks)))
    return "\n".join(l.replace(": .", ": 0") for l in out)


def test_200_lanes_of_64_ticks_are_fast():
    source = mixed(200, 64)
    t = time.perf_counter()
    s = w.scene(source)
    out, width, height = s.svg("light")
    took = time.perf_counter() - t
    assert took < 1.5, took
    assert svg.safe(out) and len(w.lanes_of(s.model.items)) == 200 and len(out) < svg.MAX
    print("200x64:", round(took, 3), "s,", len(out), "chars")


def test_8_lanes_of_2000_ticks_wrapped_are_fast():
    rng = random.Random(9)
    lines = []
    for i in range(8):   # slow signals: a level or a bus value changes every 4 to 20 ticks
        wave = ""
        while len(wave) < 2000:
            wave += rng.choice("01=x") + "." * rng.randint(3, 19)
        lines.append(f"s{i}: " + wave[:2000] + " | " + " ".join(f"v{k}" for k in range(60)))
    t = time.perf_counter()
    s = w.scene("\n".join(lines))
    out = s.svg("light")[0]
    took = time.perf_counter() - t
    assert took < 1.5, took
    assert svg.safe(out) and s.layout.cols == 32 and len(s.layout.rows) == 63
    print("8x2000:", round(took, 3), "s,", len(out), "chars")


def test_a_dense_clock_wall_is_refused_honestly_when_too_big():
    with pytest.raises(DiagramError) as e:
        draw("\n".join(f"c{i}: p{{500}}" for i in range(60)))
    assert e.value.code == "too_big"
