"""wave_analog: quantities, axes, generators, CSV, measurements (docs/design-wave.md 6)."""
import math
import re

import pytest

from askdb import wave_analog as wa
from askdb.diagram import DiagramError


@pytest.mark.parametrize("text, value", [
    ("1.5k", 1500.0), ("10ns", 1e-8), ("3.3mV", 3.3e-3), ("5µ", 5e-6), ("5u", 5e-6), ("5m", 0.005), ("5M", 5e6),
    ("2G", 2e9), ("-4p", -4e-12), ("1e3", 1000.0), ("1.5V", 1.5), ("7", 7.0), ("0.5 ms", 5e-4), ("100Hz", 100.0),
    ("2s", 2.0), ("1MHz", 1e6), ("+3", 3.0)])
def test_parse_quantity(text, value):
    assert wa.parse_quantity(text) == value


@pytest.mark.parametrize("text", ["", "abc", "1..2", "k5", "1 2", "--3"])
def test_parse_quantity_refuses(text):
    with pytest.raises(ValueError):
        wa.parse_quantity(text)


@pytest.mark.parametrize("value, unit, text", [
    (0.0000012, "s", "1.2 µs"), (0, "V", "0 V"), (0, "", "0"), (1500, "Hz", "1.5 kHz"), (1.5, "V", "1.5 V"),
    (-0.00162, "V", "−1.62 mV"), (2.5e6, "Hz", "2.5 MHz"), (999.96, "", "1 k"), (1e-9, "s", "1 ns"),
    (123456, "", "123.5 k"), (0.5, "V", "500 mV"), (3e9, "Hz", "3 GHz"), (4.7e-15, "F", "4.7 fF"), (12, "", "12"),
    (100, "ms", "100 ms"), (1e12, "Hz", "1000 GHz"), (-5, "", "−5")])
def test_si(value, unit, text):
    assert wa.si(value, unit) == text


def test_si_digits_and_nonfinite():
    assert wa.si(1 / 3, "V", 3) == "333 mV"
    assert wa.si(float("nan")) == "—"


@pytest.mark.parametrize("lo, hi, target", [(0, 1, 5), (-1.62, 1.71, 4), (0, 0.005, 5), (3, 3, 4), (0.1, 0.35, 3),
                                             (-5, 12345, 6), (1e-9, 9e-9, 4), (0, 100, 10)])
def test_nice_is_1_2_5_and_covers(lo, hi, target):
    start, step, count = wa.nice(lo, hi, target)
    mantissa = step / 10.0 ** math.floor(math.log10(step))
    assert any(abs(mantissa - m) < 1e-9 for m in (1, 2, 5))
    ticks = wa.tick_values(start, step, count)
    assert ticks[0] <= lo + 1e-12 and ticks[-1] >= hi - 1e-12
    assert count >= 2 and all(abs(b - a - step) < step * 1e-9 for a, b in zip(ticks, ticks[1:]))


def test_nice_labels_are_float_exact():
    start, step, count = wa.nice(0, 1, 10)
    unit, labels, _ = wa.axis_labels(wa.tick_values(start, step, count), "")
    assert labels[:4] == ["0", "0.1", "0.2", "0.3"] and "0.30000000000000004" not in labels
    unit, labels, e = wa.axis_labels([0, 0.001, 0.002, 0.003], "s")
    assert (unit, labels, e) == ("ms", ["0", "1", "2", "3"], -3)
    unit, labels, e = wa.axis_labels([-1, 0, 1], "V")
    assert unit == "V" and labels == ["−1", "0", "1"]


def test_sin_known_values_and_determinism():
    s = wa.generate("sin", {"freq": 1.0, "amp": 2.0, "offset": 1.0}, 0.0, 1.0, 5)
    assert [round(x, 9) for x in s.v] == [1.0, 3.0, 1.0, -1.0, 1.0]
    a = wa.generate("sin", {"noise": 0.1, "seed": 7}, 0, 1, 50).v
    b = wa.generate("sin", {"noise": 0.1, "seed": 7}, 0, 1, 50).v
    c = wa.generate("sin", {"noise": 0.1, "seed": 8}, 0, 1, 50).v
    assert a == b and a != c


def test_generators_shapes():
    sq = wa.generate("square", {"freq": 1.0, "duty": 0.25}, 0.0, 1.0, 101).v
    assert sq[0] == 1.0 and sq[20] == 1.0 and sq[30] == -1.0
    tri = wa.generate("tri", {"freq": 1.0}, 0.0, 1.0, 5).v
    assert [round(x, 9) for x in tri] == [0.0, 1.0, 0.0, -1.0, 0.0]
    saw = wa.generate("saw", {"freq": 1.0}, 0.0, 1.0, 3).v
    assert [round(x, 9) for x in saw[:2]] == [-1.0, 0.0]
    st = wa.generate("step", {"at": 0.5}, 0.0, 1.0, 5).v
    assert st == (0.0, 0.0, 1.0, 1.0, 1.0)
    pu = wa.generate("pulse", {"width": 0.1, "period": 0.5, "amp": 2.0}, 0.0, 1.0, 101).v
    assert pu[0] == 2.0 and pu[20] == 0.0 and pu[50] == 2.0
    dec = wa.generate("decay", {"tau": 1.0}, 0.0, 1.0, 3).v
    assert abs(dec[2] - math.exp(-1)) < 1e-12
    assert wa.generate("dc", {"offset": 2.0}, 0, 1, 4).v == (3.0,) * 4
    assert len(wa.generate("chirp", {"f0": 1.0, "f1": 5.0}, 0, 1, 100).v) == 100
    assert len(wa.generate("noise", {"amp": 0.5, "seed": 1}, 0, 1, 10).v) == 10
    with pytest.raises(ValueError):
        wa.generate("nope", {}, 0, 1, 10)


def test_default_range():
    assert wa.default_range([(("freq", 1000.0),), (("freq", 2000.0),)]) == (0.0, 0.005)
    assert wa.default_range([()]) == (0.0, 1.0)


def test_csv_delimiters_header_and_bad_cells():
    notes = []
    for text in ("t,a,b\n0,1,2\n1,3,4", "t;a;b\n0;1;2\n1;3;4", "t\ta\tb\n0\t1\t2\n1\t3\t4"):
        got = wa.read_csv(text.splitlines())
        assert [s.name for s in got] == ["a", "b"] and got[0].t == (0.0, 1.0) and got[1].v == (2.0, 4.0)
    got = wa.read_csv(["time,v", "0,1", "1,oops", "2,3", "3,"], notes=notes)
    assert got[0].v == (1.0, 3.0) and got[0].t == (0.0, 2.0) and "1개" in notes[0]
    got = wa.read_csv(["x,a,b", "0,1,2", "1,3,4"], t="x", v="b")
    assert [s.name for s in got] == ["b"]
    with pytest.raises(ValueError):
        wa.read_csv(["only a header"])
    with pytest.raises(ValueError):
        wa.read_csv(["t,a", "0,1"], v="zzz")


def test_csv_sorts_unordered_time_and_caps_samples():
    got = wa.read_csv(["t,a", "2,3", "0,1", "1,2"])
    assert got[0].t == (0.0, 1.0, 2.0) and got[0].v == (1.0, 2.0, 3.0)
    with pytest.raises(DiagramError) as err:
        wa.read_csv(["t,a"] + [f"{i},1" for i in range(wa.MAX_SAMPLES + 1)])
    assert err.value.code == "too_big"


def test_from_table():
    result = {"columns": ["ts", "vout", "name"], "rows": [[0, 1.5, "x"], [1, 2.5, "y"], [2, None, "z"]]}
    got = wa.from_table(result, "ts", ["vout"])
    assert got[0].t == (0.0, 1.0) and got[0].v == (1.5, 2.5)
    assert wa.from_table(result, "ts")[0].name == "vout"  # numeric columns only
    assert wa.from_table(result, None, "vout")[0].t == (0.0, 1.0)  # row index
    with pytest.raises(ValueError):
        wa.from_table({"columns": [], "rows": []}, None, None)
    with pytest.raises(ValueError):
        wa.from_table(result, "nope", None)


def sine(freq=1000.0, amp=1.5, n=20000, cycles=5, offset=0.0):
    return wa.generate("sin", {"freq": freq, "amp": amp, "offset": offset}, 0.0, cycles / freq, n)


def test_measure_sine():
    m = wa.measure(sine())
    assert abs(m["rms"] - 1.5 / math.sqrt(2)) < 0.005 * 1.5 / math.sqrt(2)
    assert abs(m["freq"] - 1000.0) < 5.0 and abs(m["period"] - 1e-3) < 5e-6
    assert abs(m["max"] - 1.5) < 1e-3 and abs(m["min"] + 1.5) < 1e-3 and abs(m["pp"] - 3.0) < 2e-3
    assert abs(m["mean"]) < 0.01 and abs(m["duty"] - 0.5) < 0.02 and not m["approx"]


def test_measure_square_duty_and_frequency():
    s = wa.generate("square", {"freq": 100.0, "duty": 0.3}, 0.0, 0.1, 20001)
    m = wa.measure(s)
    assert abs(m["duty"] - 0.3) < 0.01 and abs(m["freq"] - 100.0) < 0.5
    assert abs(m["mean"] - (0.3 - 0.7)) < 0.02


def test_measure_not_enough_crossings_is_none():
    m = wa.measure(sine(cycles=1.4, n=2000))
    assert m["freq"] is None and m["period"] is None and m["duty"] is None
    assert m["min"] is not None
    flat = wa.measure(wa.Series("a", None, (1.0,) * 50, 0.0, 1.0))
    assert flat["pp"] == 0 and flat["freq"] is None and flat["mean"] == 1.0


def test_measure_inside_a_range_and_unequal_spacing():
    s = wa.Series("a", (0.0, 1.0, 3.0), (0.0, 2.0, 2.0))
    m = wa.measure(s)  # trapezoid: area = 1 + 4 = 5 over 3
    assert abs(m["mean"] - 5 / 3) < 1e-12
    m2 = wa.measure(s, 1.0, 3.0)
    assert m2["mean"] == 2.0 and m2["min"] == 2.0


def test_measure_envelope_uses_stored_moments():
    s = wa.generate("sin", {"freq": 1.0, "amp": 1.0}, 0.0, 5.0, 5000)
    e = wa.envelope_of(s, 0.0, 5.0, 300)
    m = wa.measure(e)
    assert m["approx"] and abs(m["rms"] - e.rms) < 1e-12 and abs(m["freq"] - 1.0) < 0.05


def test_measure_text():
    m = wa.measure(sine())
    text = wa.measure_text(m, ("min", "max", "rms", "freq"), "V", "s")
    assert text.startswith("min −1.5 V · max 1.5 V") and text.endswith("f 1 kHz")
    assert "—" in wa.measure_text({"min": None}, ("min",), "V", "s")


def test_value_at_linear_step_and_envelope():
    s = wa.Series("a", None, (0.0, 10.0, 0.0), 0.0, 1.0)
    assert wa.value_at(s, 0.5) == (5.0, False) and wa.value_at(s, 1.5) == (5.0, False)
    assert wa.value_at(s, 0.5, "step") == (0.0, False)
    assert wa.value_at(s, 3.0) is None
    e = wa.Series("a", None, (), 0.0, 1.0, ((0.0, 2.0), None, (4.0, 6.0)), 10, 3.0, 3.0, True)
    assert wa.value_at(e, 0.5) == (1.0, True) and wa.value_at(e, 1.5) is None and wa.value_at(e, 2.5) == (5.0, True)
    t = wa.Series("a", (0.0, 2.0), (0.0, 4.0))
    assert wa.value_at(t, 1.0) == (2.0, False)


def test_envelope_sql_validates_identifiers_before_any_sql():
    ok = wa.DataRef("table", "sensors.adc", "ts", ("a", "b"), None, None, 1)
    sql = wa.envelope_sql(ok, 360)
    assert '"sensors"."adc"' in sql and '"ts"' in sql and "GROUP BY b" in sql and "360" in sql
    for bad in ['x"; DROP TABLE y; --', "a b", "1abc", "a;b", "", "a-b", 'a"b', "a.b.c.d"]:
        with pytest.raises(ValueError):
            wa.envelope_sql(wa.DataRef("table", bad, "ts", ("a",), None, None, 1), 10)
        with pytest.raises(ValueError):
            wa.envelope_sql(wa.DataRef("table", "t", bad, ("a",), None, None, 1), 10)
        with pytest.raises(ValueError):
            wa.envelope_sql(wa.DataRef("table", "t", "ts", (bad,), None, None, 1), 10)
    with pytest.raises(ValueError):
        wa.envelope_sql(wa.DataRef("table", "t", "ts", ("a",), float("nan"), 1.0, 1), 10)
    assert "BETWEEN" in wa.envelope_sql(wa.DataRef("table", "t", "ts", ("a",), 0.0, 5.0, 1), 10)
    assert "1039" in wa.envelope_sql(wa.DataRef("table", "t", "ts", ("a",), None, None, 1), 99999)  # <= 1040 rows
    assert '"전압"' in wa.envelope_sql(wa.DataRef("table", "측정", "시간", ("전압",), None, None, 1), 10)


# --- reading the statements -------------------------------------------------------------------------------------

def read(text, blocks=None):
    """Statements the way wave_svg hands them over: (line, key, rest, block)."""
    out = []
    for n, line in enumerate(text.strip().splitlines(), 1):
        if line.startswith("trace "):
            key, rest = "trace", line[6:]
        else:
            key, rest = line.split(":", 1)
        out.append((n, key.strip().lower(), rest.strip(), (blocks or {}).get(n, ())))
    return wa.parse_lines(out)


def test_parse_lines_defaults_lanes_and_units():
    specs, notes = read("x: 시간 s\ny: V\nstyle: overlay\ntrace a: sin freq=1k\ntrace b: 0 1 2 dt=1u\nmeasure: rms freq\n"
                        "cursor: 1m 2m\nrange: 0..5m\nyrange: -2..2\nheight: 200\ninterp: step")
    assert not notes and len(specs) == 1
    s = specs[0]
    assert (s.style, s.interp, s.measure, s.xunit, s.xlabel, s.yunit, s.height) == ("overlay", "step", ("rms", "freq"), "s", "시간", "V", 200)
    assert s.cursors == (1e-3, 2e-3) and s.xrange == (0.0, 5e-3) and s.yrange == (-2.0, 2.0)
    gen, inline = s.traces
    assert isinstance(gen, wa.Gen) and dict(gen.params) == {"freq": 1000.0} and gen.name == "a"
    assert inline.v == (0.0, 1.0, 2.0) and inline.dt == pytest.approx(1e-6)


def test_parse_lines_explicit_lanes_keep_their_own_settings():
    specs, _ = read("style: overlay\nanalog: 첫째\ntrace a: sin\nstyle: bars\nanalog: 둘째\ntrace b: sin")
    assert [(s.name, s.style) for s in specs] == [("첫째", "bars"), ("둘째", "overlay")]


def test_parse_lines_notes_and_limits():
    specs, notes = read("style: wobbly\nmeasure: min wibble\nheight: 9999\ntrace a: sin bogus=3\ntrace b: sin amp=zz\nrange: 5..1")
    assert len(notes) == 6 and specs[0].height == 320 and specs[0].measure == ("min",)
    with pytest.raises(DiagramError) as err:
        read("\n".join(f"trace t{i}: sin" for i in range(13)))
    assert err.value.code == "too_big"
    with pytest.raises(DiagramError):
        read("style: overlay\n" + "\n".join(f"trace t{i}: sin" for i in range(7)))


def test_parse_lines_csv_from_and_frozen_envelope():
    specs, notes = read("csv: t=time v=a,b\nfrom: result t=ts v=x,y\nfrom: table s.t t=ts v=a range=0..5",
                        {1: ("time,a,b", "0,1,2", "1,3,4")})
    traces = specs[0].traces
    assert [type(t).__name__ for t in traces] == ["Series", "Series", "DataRef", "DataRef"] and not notes
    result, table = traces[2], traces[3]
    assert (result.kind, result.t, result.v) == ("result", "ts", ("x", "y"))
    assert (table.kind, table.name, table.lo, table.hi) == ("table", "s.t", 0.0, 5.0)
    specs, notes = read("trace e: env t=0..10 n=500 mean=1 rms=2", {1: ("0/1 _/_ 2/3",)})
    env = specs[0].traces[0]
    assert env.env == ((0.0, 1.0), None, (2.0, 3.0)) and env.n == 500 and env.dt == pytest.approx(10 / 3)
    for bad in ("from: table 1bad t=ts v=x", "from: table s.t v=x", 'from: table s.t t=ts v=x"; DROP', "from: blob"):
        specs, notes = read(bad + "\ntrace z: sin")
        assert len(notes) == 1 and len(specs[0].traces) == 1, bad  # refused at the reader, never reaches SQL


# --- the layout -------------------------------------------------------------------------------------------------

def lay(text, plot=720, resolver=None, room_right=None, **kw):
    from askdb import wave_base
    specs, notes = read(text)
    layout = wa.build(specs, 100.5, plot, 12, resolver, room_right=room_right, **kw)
    canvas = wave_base.Canvas()
    layout.draw(canvas)
    return layout, canvas, specs


def test_build_stacks_one_lane_per_trace_and_reports_its_readout():
    layout, canvas, _ = lay("x: 시간 s\ny: V\nrange: 0..5m\ntrace a: sin freq=1k\ntrace b: square freq=1k\nmeasure: rms freq")
    assert [r["name"] for r in layout.readout] == ["a", "b"]
    a, b = layout.readout
    assert a["y1"] - a["y0"] == 120 and b["y0"] > a["y1"] and a["x0"] == 100.5 and a["x1"] == 820.5
    assert (a["t0"], a["t1"], a["xunit"], a["yunit"]) == (0.0, 0.005, "s", "V") and len(a["lo"]) == 360 == len(a["hi"])
    assert a["v0"] == -1.0 and a["v1"] == 1.0 and layout.height > 2 * 120 and layout.gutter >= 8
    text = " ".join(item[3] for item in canvas.items if item[0] == "text")
    assert "rms 707.1 mV" in text and "f 1 kHz" in text and "시간" in text


def test_every_stroke_is_a_path_with_the_traces_class_and_nothing_leaves_the_lane():
    layout, canvas, _ = lay("range: 0..5m\nyrange: -0.5..0.5\ntrace a: sin freq=1k amp=2")  # the sine is clipped by yrange
    lane = layout.readout[0]
    paths = [it for it in canvas.items if it[0] == "pl" and it[2] == "tr1"]
    assert len(paths) > 1  # cut where it leaves the lane
    for _, pts, _ in paths:
        assert all(lane["y0"] <= y <= lane["y1"] + 1e-9 and 100.5 - 1e-9 <= x <= 820.5 + 1e-9 for x, y in pts)


def test_clip_y_is_analytic():
    runs = wa.clip_y([(0, 0), (10, 20)], 5, 15)
    assert runs == [[(2.5, 5.0), (7.5, 15.0)]]
    assert wa.clip_y([(0, 0), (10, 1)], 5, 15) == [] and wa.clip_y([(0, 6), (10, 8)], 5, 15) == [[(0, 6), (10, 8)]]
    assert len(wa.clip_y([(0, 10), (1, 20), (2, 10)], 5, 15)) == 2


def test_step_and_linear_differ_and_overlay_has_a_legend_and_right_names():
    step, c1, _ = lay("trace a: 0 1 0 1 dt=1\ninterp: step")
    lin, c2, _ = lay("trace a: 0 1 0 1 dt=1")
    lines = lambda c: [it for it in c.items if it[0] == "pl" and it[2] == "tr1"]  # noqa: E731
    assert len(lines(c1)[0][1]) == 7 and len(lines(c2)[0][1]) == 4
    text = "style: overlay\ntrace aaaa: sin\ntrace bbb: tri\ntrace cc: saw"
    layout, canvas, _ = lay(text)
    texts = [it[3] for it in canvas.items if it[0] == "text"]
    assert texts.count("aaaa") == 1 and layout.right >= 20 and len(layout.readout) == 3   # legend only: no room asked
    assert {r["y0"] for r in layout.readout} == {layout.readout[0]["y0"]}
    layout, canvas, _ = lay(text, room_right=layout.right)   # the door made room: the names stand at the right end too
    texts = [it[3] for it in canvas.items if it[0] == "text"]
    assert texts.count("aaaa") == 2 and texts.count("bbb") == 2 and texts.count("cc") == 2
    ys = sorted(it[2] for it in canvas.items if it[0] == "text" and it[1] > 800 and it[3] in ("aaaa", "bbb", "cc"))
    assert all(b - a >= 12 for a, b in zip(ys, ys[1:]))   # bumped apart
    dashed = [it[2] for it in canvas.items if it[0] == "pl" and it[2].startswith("tr")]
    assert set(dashed) == {"tr1", "tr2", "tr3"}


def test_cursors_make_lines_tags_and_a_delta_box():
    layout, canvas, _ = lay("x: s\ny: V\nrange: 0..5m\ntrace a: sin freq=1k\ncursor: 1m 2m")
    segs = [it for it in canvas.items if it[0] == "segs" and it[2] == "cur"]
    assert len(segs) == 2
    texts = [it[3] for it in canvas.items if it[0] == "text"]
    assert "A 1 ms" in texts and "B 2 ms" in texts and any(t.startswith("Δt 1 ms · 1/Δt 1 kHz") for t in texts)
    assert any(t.startswith("A ") and "Δ" in t for t in texts if t != "A 1 ms")  # values at the cursors


def test_bars_are_four_pixel_buckets_with_a_note():
    layout, canvas, _ = lay("style: bars\nrange: 0..1\ntrace a: sin freq=3")
    rects = [it for it in canvas.items if it[0] == "rect" and it[-1] == "fl1"]
    assert len(rects) == 180 and all(it[3] == 3 for it in rects) and "막대는 구간별 최대 진폭입니다" in layout.notes
    assert max(it[4] for it in rects) <= 72 - 8 + 1 and layout.readout[0]["y1"] - layout.readout[0]["y0"] == 72


def test_spectrum_of_a_sine_peaks_in_the_right_bin():
    s = wa.generate("sin", {"freq": 1000.0, "amp": 1.0}, 0.0, 0.016, 4096)
    spec = wa.spectrum_of(s, 0.0, 0.016)
    k = max(range(len(spec.v)), key=spec.v.__getitem__)
    assert abs(k * spec.dt - 1000.0) < 2 * spec.dt and spec.v[k] == 0.0 and min(spec.v) >= -100.0
    assert wa.spectrum_of(wa.Series("a", None, (1.0,) * 8, 0, 1), 0, 7) is None
    layout, canvas, _ = lay("style: spectrum\nrange: 0..16m\ntrace a: sin freq=1k")
    assert layout.readout[0]["xunit"] == "Hz" and layout.readout[0]["yunit"] == "dB"
    assert re.search(r"peak (999\.\d|1 k)", " ".join(it[3] for it in canvas.items if it[0] == "text"))


def test_an_envelope_is_drawn_as_a_band_and_the_big_series_notes_its_reduction():
    env = tuple((-1.0, 1.0) if i != 5 else None for i in range(100))
    s = wa.Series("a", None, (), 0.0, 1.0, env, 1000, 0.0, 0.7, True)
    specs = (wa.LaneSpec("", (s,), measure=("min", "max", "rms")),)
    layout = wa.build(specs, 100.5, 720, 12)
    from askdb import wave_base
    canvas = wave_base.Canvas()
    layout.draw(canvas)
    assert sum(1 for it in canvas.items if it[0] == "pg" and it[2] == "bd1") == 2  # the gap splits the band
    assert "≈" in " ".join(it[3] for it in canvas.items if it[0] == "text") and layout.readout[0]["approx"] is True
    big = wa.Series("a", None, tuple(float(i % 50) for i in range(20000)), 0.0, 1.0)
    layout = wa.build((wa.LaneSpec("", (big,) * 6),), 100.5, 720, 12)
    assert any("구간별 최소·최대" in n for n in layout.notes)


def test_missing_data_draws_a_box_and_a_resolver_reason():
    layout, canvas, _ = lay("from: table s.t t=ts v=a")
    texts = [it[3] for it in canvas.items if it[0] == "text"]
    assert wa.NEEDS in texts and any("from: table s.t" in t for t in texts) and layout.readout == []
    layout, canvas, _ = lay("from: table s.t t=ts v=a", resolver=lambda ref, columns: "표를 찾지 못했습니다: s.t")
    assert any("표를 찾지 못했습니다" in it[3] for it in canvas.items if it[0] == "text")
    series = lambda ref, columns: [wa.Series("a", None, (0.0, 1.0, 0.0), 0.0, 1.0)]  # noqa: E731
    layout, canvas, _ = lay("from: table s.t t=ts v=a", resolver=series)
    assert layout.readout[0]["name"] == "a"


def test_the_time_axis_follows_tick_time_for_a_mixed_figure():
    layout, canvas, _ = lay("trace a: sin freq=1k", tick_time=1e-3, ticks=8)
    assert layout.readout[0]["t0"] == 0.0 and layout.readout[0]["t1"] == 0.008
