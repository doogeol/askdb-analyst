"""The envelope reduction keeps every peak (docs/design-wave.md 6.5)."""
import math
import random
import time

import pytest

from askdb import wave_analog as wa


def brute(s, t0, t1, columns):
    """Per bucket the (first, min, max, last) values by the one definition of a bucket, no shortcuts."""
    cells = {}
    for i, v in enumerate(s.v):
        t = s.t[i] if s.t is not None else s.t0 + i * s.dt
        if not t0 <= t <= t1:
            continue
        cells.setdefault(wa.bucket_of(t, t0, t1, columns), []).append((t, v))
    return cells


def walk(n, seed, spikes=()):
    rng = random.Random(seed)
    x, out = 0.0, []
    for _ in range(n):
        x += rng.gauss(0, 1)
        out.append(x)
    for at, size in spikes:
        out[at] += size
    return tuple(out)


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("kind", ["uniform", "array"])
def test_peaks_and_buckets_equal_brute_force(seed, kind):
    n, columns = 5000, 100
    v = walk(n, seed, spikes=[(1234, 400.0), (3333, -500.0)])
    if kind == "uniform":
        s = wa.Series("a", None, v, 0.0, 0.01)
        t0, t1 = 0.0, 0.01 * (n - 1)
    else:
        rng = random.Random(seed)
        ts, t = [], 0.0
        for _ in range(n):
            t += rng.uniform(0.001, 0.02)
            ts.append(t)
        s = wa.Series("a", tuple(ts), v)
        t0, t1 = ts[0], ts[-1]
    pts = wa.reduce(s, t0, t1, columns)
    assert max(p[1] for p in pts) == max(v) and min(p[1] for p in pts) == min(v)  # global extremes
    assert [p[0] for p in pts] == sorted(p[0] for p in pts)  # increasing in time
    assert len({p[0] for p in pts}) == len(pts)
    cells = brute(s, t0, t1, columns)
    per = {}
    for t, y in pts:
        per.setdefault(wa.bucket_of(t, t0, t1, columns), []).append((t, y))
    for b, samples in cells.items():
        got = per[b]
        assert min(y for _, y in got) == min(y for _, y in samples)
        assert max(y for _, y in got) == max(y for _, y in samples)
        assert got[0] == samples[0] and got[-1] == samples[-1]  # first and last kept
        assert len(got) <= 4


def test_short_series_is_untouched():
    v = tuple(range(300))
    s = wa.Series("a", None, v, 0.0, 1.0)
    pts = wa.reduce(s, 0.0, 299.0, 100)  # 300 <= 4 * 100
    assert pts == [(float(i), float(i)) for i in range(300)]


def test_window_and_clipping_edges():
    s = wa.Series("a", None, tuple(float(i) for i in range(11)), 0.0, 1.0)
    pts = wa.reduce(s, 2.5, 6.5, 50)
    assert pts[0] == (2.5, 2.5) and pts[-1] == (6.5, 6.5)
    assert [p[0] for p in pts[1:-1]] == [3.0, 4.0, 5.0, 6.0]


def test_envelope_of_has_exact_moments():
    v = walk(20000, 9)
    s = wa.Series("a", None, v, 0.0, 1.0)
    e = wa.envelope_of(s, 0.0, 19999.0, 200)
    assert e.n == len(v) and abs(e.mean - sum(v) / len(v)) < 1e-9
    assert abs(e.rms - math.sqrt(sum(x * x for x in v) / len(v))) < 1e-9
    assert min(c[0] for c in e.env if c) == min(v) and max(c[1] for c in e.env if c) == max(v)


def test_column_bounds_match_buckets():
    v = walk(4000, 5)
    s = wa.Series("a", None, v, 0.0, 1.0)
    lo, hi = wa.column_bounds(s, 0.0, 3999.0, 80)
    assert min(lo) == min(v) and max(hi) == max(v)
    cells = brute(s, 0.0, 3999.0, 80)
    for b, samples in cells.items():
        assert lo[b] == min(y for _, y in samples) and hi[b] == max(y for _, y in samples)


def test_byte_budget_halves_columns_for_twelve_traces():
    columns, reduced = wa.plan_columns([20000] * 12, 1040)
    assert reduced and wa.COLUMNS_MIN <= columns < 1040
    assert sum(min(20000, 4 * columns) for _ in range(12)) * 12 <= wa.PATH_BUDGET or columns == wa.COLUMNS_MIN
    assert wa.plan_columns([100], 720) == (720, False)


def test_million_samples_fast_and_two_million_complete():
    n = 1_000_000
    v = tuple(math.sin(i * 0.001) + (3.0 if i == 777_777 else 0.0) for i in range(n))
    s = wa.Series("a", None, v, 0.0, 1e-6)
    begin = time.perf_counter()
    pts = wa.reduce(s, 0.0, (n - 1) * 1e-6, 1040)
    assert time.perf_counter() - begin < 3.0
    assert max(p[1] for p in pts) == max(v) and len(pts) <= 4 * 1040 + 2


def test_two_million_samples_complete_and_keep_the_peak():
    n = 2_000_000
    v = tuple((i % 1000) * 0.001 + (9.0 if i == 1_999_999 else 0.0) for i in range(n))
    s = wa.Series("a", None, v, 0.0, 1e-6)
    pts = wa.reduce(s, 0.0, (n - 1) * 1e-6, 1040)
    assert max(p[1] for p in pts) == 9.999 or max(p[1] for p in pts) == max(v)
    assert pts[-1][1] == v[-1]
