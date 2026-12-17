"""Analog / measured waveforms of the ```wave fence: the pure maths (quantities, axes, generators, CSV, the
envelope reduction, measurements, the SQL that reduces a project table) and the lane layout that draws them.

Everything above the "layout" line needs neither a Canvas nor any I/O. The one I/O seam is the *resolver* a
caller passes in (askdb/wave_data.py): `resolver(ref, columns) -> list[Series] | str` (a Korean reason).
Design: docs/design-wave.md §6.
"""
from __future__ import annotations

import bisect
import math
import random
import re
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal, localcontext

from .diagram import DiagramError

MAX_SAMPLES = 20_000          # inline / CSV samples per trace, and generator points
MAX_TRACES = 12
MAX_OVERLAY = 6
PATH_BUDGET = 180_000         # characters of path data the traces of one figure may use
COLUMNS_MIN = 180
READOUT_COLUMNS = 360
GENERATORS = ("sin", "square", "tri", "saw", "pulse", "step", "decay", "chirp", "noise", "dc")
STYLES = ("stacked", "overlay", "bars", "spectrum")
MEASURES = ("min", "max", "pp", "mean", "rms", "period", "freq", "duty")
MINUS = "−"

# --- quantities ------------------------------------------------------------------------------------------

_PREFIX = {"f": -15, "p": -12, "n": -9, "u": -6, "µ": -6, "μ": -6, "m": -3, "k": 3, "M": 6, "G": 9}
_PREFIXES = {-15: "f", -12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M", 9: "G"}
_QUANTITY = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([fpnuµμmkMG])?\s*([A-Za-zΩ°%]*)\s*$")
_IDENT = re.compile(r"[A-Za-z_가-힣][\w가-힣]*\Z")


def parse_quantity(text) -> float:
    """"1.5k" "10ns" "3.3mV" "5µ" -> a float. A prefix letter alone after a number is a prefix (`5m` = 0.005)."""
    m = _QUANTITY.match(str(text))
    if not m:
        raise ValueError(f"수량을 읽지 못했습니다: {str(text)[:30]}")
    number, prefix, unit = m.groups()
    if prefix and unit and prefix + unit in ("min", "mol"):  # not a prefix: the unit itself
        prefix, unit = None, prefix + unit
    value = float(f"{number}e{_PREFIX[prefix]}") if prefix else float(number)
    if not math.isfinite(value) or (value and not 1e-18 <= abs(value) <= 1e18):
        raise ValueError(f"수량이 너무 크거나 작습니다: {str(text)[:30]}")
    return value


def _scale(e: int) -> float:
    return float(f"1e{e}")  # exact, unlike 10.0 ** e (the JS side reads Number(`1e${e}`))


def _exp10(value: float) -> int:
    """The decimal exponent of |value| from its correctly rounded text (the same recipe in JS: toExponential)."""
    return int(f"{abs(value):.6e}".split("e")[1])


def _plain(value: float, digits: int) -> str:
    """`digits` significant digits, no exponent form, trailing zeros removed."""
    if value == 0:
        return "0"
    decimals = max(0, digits - 1 - _exp10(value))
    if decimals > 30 or abs(value) > 1e30:  # far outside what a signal holds: plain `g` text is enough
        return f"{value:.{digits}g}"
    with localcontext() as ctx:  # exact binary value, a tie goes away from zero: what JS toFixed gives
        ctx.prec = 80
        text = format(Decimal(value).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def prefix_of(top: float) -> int:
    """The SI exponent (multiple of 3 from -15 to 9) used for numbers up to |top|."""
    if not top or not math.isfinite(top):
        return 0
    return max(-15, min(9, (_exp10(top) // 3) * 3))


def si(value, unit: str = "", digits: int = 4) -> str:
    """0.0000012 -> "1.2 µ" + unit ("1.2 µs"); negative numbers use a real minus sign."""
    value = float(value)
    if not math.isfinite(value):
        return "—"
    if value == 0:
        return "0" + (f" {unit}" if unit else "")
    e = prefix_of(value)
    mantissa = _plain(value / _scale(e), digits)
    if abs(float(mantissa)) >= 1000 and e < 9:  # 999.96 rounded up to 1000: take the next prefix
        e += 3
        mantissa = _plain(value / _scale(e), digits)
    text = mantissa.replace("-", MINUS)
    tail = _PREFIXES[e] + unit
    return f"{text} {tail}" if tail else text


# --- axes ------------------------------------------------------------------------------------------------

def _round12(x: float) -> float:
    return float(f"{x:.12g}")


def nice(lo: float, hi: float, target: int) -> tuple[float, float, int]:
    """(start, step, count): `count` ticks start + i*step, step in {1,2,5}·10^k, covering [lo, hi]."""
    lo, hi = float(lo), float(hi)
    if hi < lo:
        lo, hi = hi, lo
    if hi - lo <= 0:
        pad = abs(lo) * 0.1 or 1.0
        lo, hi = lo - pad, hi + pad
    raw = (hi - lo) / max(1, target)
    k = math.floor(math.log10(raw))
    step = None
    for e in (k - 1, k, k + 1, k + 2):
        for m in (1, 2, 5):
            cand = m * 10.0 ** e
            if cand >= raw * (1 - 1e-12) and (step is None or cand < step):
                step = cand
    step = _round12(step)
    n0 = math.floor(lo / step + 1e-9)
    n1 = math.ceil(hi / step - 1e-9)
    return _round12(n0 * step), step, n1 - n0 + 1


def tick_values(start: float, step: float, count: int) -> list[float]:
    return [_round12(start + i * step) for i in range(count)]


def axis_labels(values: list[float], unit: str = "") -> tuple[str, list[str], int]:
    """(unit text with its SI prefix, mantissa labels, exponent). Without a unit no prefix is taken."""
    top = max((abs(v) for v in values), default=0.0)
    e = prefix_of(top) if unit else 0
    labels = []
    for v in values:
        m = _round12(v / _scale(e))
        text = f"{m:.6g}"
        if "e" in text:
            text = f"{m:.12f}".rstrip("0").rstrip(".")
        labels.append(("0" if text in ("-0", "") else text).replace("-", MINUS))
    return (_PREFIXES[e] + unit if unit else ""), labels, e


# --- data ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Series:
    name: str
    t: tuple | None          # None => uniform t0 + i*dt
    v: tuple
    t0: float = 0.0
    dt: float = 1.0
    env: tuple | None = None  # frozen: ((lo, hi) | None, …) over [t0, t0 + dt*len(env)]; then v is ()
    n: int = 0
    mean: float | None = None
    rms: float | None = None
    approx: bool = False


@dataclass(frozen=True)
class Gen:
    """A generator waiting for its time range (known only when the lane is built)."""
    name: str
    kind: str
    params: tuple             # sorted (key, float) pairs
    line: int = 0


@dataclass(frozen=True)
class DataRef:
    kind: str                 # "result" | "table"
    name: str                 # the table ("schema.name"), "" for the result
    t: str | None
    v: tuple[str, ...]
    lo: float | None
    hi: float | None
    line: int
    text: str = ""            # the original `from:` text, kept for the comment of a frozen copy


@dataclass(frozen=True)
class LaneSpec:
    name: str
    traces: tuple             # Series | Gen | DataRef
    style: str = "stacked"
    interp: str = "linear"
    measure: tuple = ()
    cursors: tuple = ()
    xunit: str = ""
    xlabel: str = ""
    yunit: str = ""
    ylabel: str = ""
    xrange: tuple | None = None
    yrange: tuple | None = None
    height: int = 0           # 0 = the default of the style
    width: int = 0            # 0 = the default (pure analog: 720)


def _uniform_t(s: Series, i: int) -> float:
    return s.t0 + i * s.dt


def count_of(s: Series) -> int:
    return len(s.env) if s.env is not None else len(s.v)


def extent(s: Series) -> tuple[float, float]:
    """The time span [first, last] of a series."""
    if s.env is not None:
        return s.t0, s.t0 + s.dt * len(s.env)
    if s.t is not None:
        return (s.t[0], s.t[-1]) if s.t else (0.0, 0.0)
    return s.t0, s.t0 + s.dt * max(0, len(s.v) - 1)


def _time_at(s: Series, i: int) -> float:
    return s.t[i] if s.t is not None else s.t0 + i * s.dt


def _window(s: Series, t0: float, t1: float) -> tuple[int, int]:
    """[i0, i1): the samples with t0 <= t <= t1."""
    n = len(s.v)
    if s.t is not None:
        return bisect.bisect_left(s.t, t0), bisect.bisect_right(s.t, t1)
    if n == 0 or s.dt <= 0:
        return 0, n
    i0 = min(n, max(0, math.ceil((t0 - s.t0) / s.dt) - 1))
    while i0 < n and s.t0 + i0 * s.dt < t0:
        i0 += 1
    i1 = min(n, max(0, math.floor((t1 - s.t0) / s.dt) + 2))
    while i1 > i0 and s.t0 + (i1 - 1) * s.dt > t1:
        i1 -= 1
    return i0, i1


def value_at(s: Series, t: float, interp: str = "linear") -> tuple[float, bool] | None:
    """The value at time `t`: (value, approx). None outside the data. An envelope answers with its bucket's middle."""
    if s.env is not None:
        end = s.t0 + s.dt * len(s.env)
        if t < s.t0 or t > end or s.dt <= 0:
            return None
        cell = s.env[min(len(s.env) - 1, int((t - s.t0) / s.dt))]
        return (((cell[0] + cell[1]) / 2, True) if cell else None)
    n = len(s.v)
    if n == 0:
        return None
    first, last = extent(s)
    if t < first - 1e-12 * abs(first) or t > last + 1e-12 * abs(last):
        return None
    if s.t is None:
        pos = (t - s.t0) / s.dt if s.dt > 0 else 0.0
        j = min(n - 2, max(0, math.floor(pos))) if n > 1 else 0
        ta, tb = _uniform_t(s, j), _uniform_t(s, j + 1) if n > 1 else _uniform_t(s, j)
    else:
        j = min(max(0, bisect.bisect_right(s.t, t) - 1), max(0, n - 2))
        ta, tb = s.t[j], (s.t[j + 1] if n > 1 else s.t[j])
    if n == 1 or tb == ta:
        return s.v[j], False
    if interp == "step":
        return (s.v[j + 1] if t >= tb else s.v[j]), False
    f = min(1.0, max(0.0, (t - ta) / (tb - ta)))
    return s.v[j] + (s.v[j + 1] - s.v[j]) * f, False


# --- generators ------------------------------------------------------------------------------------------

def default_range(params_list) -> tuple[float, float]:
    """5 periods of the lowest `freq` among the generators; else 0..1."""
    freqs = [dict(p).get("freq") for p in params_list]
    freqs = [f for f in freqs if f and f > 0]
    return (0.0, 5.0 / min(freqs)) if freqs else (0.0, 1.0)


def generate(kind: str, params, t0: float, t1: float, n: int, name: str = "") -> Series:
    """A deterministic series of `n` uniform points on [t0, t1] (seeded Gaussian noise)."""
    if kind not in GENERATORS:
        raise ValueError(f"알 수 없는 신호 종류: {kind}")
    p = dict(params)
    n = max(2, min(MAX_SAMPLES, int(n)))
    amp, offset = p.get("amp", 1.0), p.get("offset", 0.0)
    freq, phase = p.get("freq", 1.0), p.get("phase", 0.0) / 360.0
    noise = p.get("noise", 0.0)
    rng = random.Random(int(p.get("seed", 0)))
    dt = (t1 - t0) / (n - 1)
    two_pi = 2 * math.pi
    out = []
    for i in range(n):
        t = t0 + i * dt
        cyc = freq * t + phase
        frac = cyc - math.floor(cyc)
        if kind == "sin":
            y = amp * math.sin(two_pi * cyc)
        elif kind == "square":
            y = amp if frac < p.get("duty", 0.5) else -amp
        elif kind == "tri":
            y = amp * (4 * frac if frac < 0.25 else 2 - 4 * frac if frac < 0.75 else 4 * frac - 4)
        elif kind == "saw":
            y = amp * (2 * frac - 1)
        elif kind == "pulse":
            period = p.get("period") or (1.0 / freq if freq else 1.0)
            local = (t - p.get("delay", 0.0))
            y = amp if local >= 0 and (local % period) < p.get("width", period / 2) else 0.0
        elif kind == "step":
            y = amp if t >= p.get("at", (t0 + t1) / 2) else 0.0
        elif kind == "decay":
            tau = p.get("tau")
            if not tau or tau <= 0:
                tau = (t1 - t0) / 5 or 1.0
            y = amp * math.exp(max(-700.0, min(700.0, -t / tau)))
            if "freq" in p:
                y *= math.sin(two_pi * cyc)
        elif kind == "chirp":
            span = (t1 - t0) or 1.0
            f0, f1 = p.get("f0", 1.0), p.get("f1", 10.0)
            local = t - t0
            y = amp * math.sin(two_pi * (f0 * local + (f1 - f0) * local * local / (2 * span)) + two_pi * phase)
        elif kind == "noise":
            y = rng.gauss(0.0, amp)
        else:  # dc
            y = amp
        if noise and kind != "noise":
            y += rng.gauss(0.0, noise)
        y += offset
        out.append(y if math.isfinite(y) else 0.0)
    return Series(name or kind, None, tuple(out), t0, dt)


# --- CSV and tables --------------------------------------------------------------------------------------

def _number(cell: str) -> float | None:
    cell = cell.strip().strip('"')
    if not cell:
        return None
    try:
        x = float(cell)
    except ValueError:
        try:
            x = parse_quantity(cell)
        except ValueError:
            return None
    return x if math.isfinite(x) else None


def _column(names: list[str], key: str | None, default: int | None) -> int | None:
    if key is None or key == "":
        return default
    key = key.strip()
    for i, name in enumerate(names):
        if name == key:
            return i
    for i, name in enumerate(names):
        if name.lower() == key.lower():
            return i
    if key.isdigit() and 1 <= int(key) <= len(names):
        return int(key) - 1
    raise ValueError(f"열을 찾지 못했습니다: {key[:30]}")


def _sorted_rows(ts: list, vs: list) -> tuple[list, list, bool]:
    if all(ts[i] <= ts[i + 1] for i in range(len(ts) - 1)):
        return ts, vs, False
    order = sorted(range(len(ts)), key=ts.__getitem__)
    return [ts[i] for i in order], [vs[i] for i in order], True


def _series_of_columns(names, columns, t_index, v_indices, notes) -> list[Series]:
    """`columns`: one list of floats|None per column. Rows with no time are dropped, a missing value skips that point."""
    out = []
    for vi in v_indices:
        ts, vs = [], []
        for k, value in enumerate(columns[vi]):
            tv = k if t_index is None else columns[t_index][k]
            if tv is None or value is None:
                continue
            ts.append(tv)
            vs.append(value)
        if not ts:
            continue
        if len(ts) > MAX_SAMPLES:
            raise DiagramError(0, f"한 신호는 {MAX_SAMPLES:,}점까지입니다. 구간을 줄이거나 range: 를 쓰세요.", "too_big")
        ts, vs, resorted = _sorted_rows(ts, vs)
        if resorted and notes is not None:
            notes.append(f"{names[vi]}: 시간 순서가 아니어서 정렬했습니다")
        out.append(Series(names[vi], tuple(ts), tuple(vs)))
    return out


def read_csv(lines, t: str | None = None, v: str | None = None, notes: list | None = None) -> list[Series]:
    """A CSV block: first row the header; delimiter `,` `;` or tab; `t=` default the first column, `v=` all others."""
    rows = [ln for ln in (str(x).rstrip("\r\n") for x in lines) if ln.strip()]
    if len(rows) < 2:
        raise ValueError("CSV 에는 머리글과 값이 한 줄 이상 있어야 합니다")
    delim = max((",", ";", "\t"), key=lambda d: rows[0].count(d))
    if rows[0].count(delim) == 0:
        delim = ","
    names = [c.strip().strip('"') or f"열{i + 1}" for i, c in enumerate(rows[0].split(delim))]
    ti = _column(names, t, 0)
    wanted = [x for x in re.split(r"[,\s]+", v) if x] if v else None
    vis = [_column(names, w, None) for w in wanted] if wanted else [i for i in range(len(names)) if i != ti]
    cols: list[list] = [[] for _ in names]
    bad = 0
    for line in rows[1:]:
        cells = line.split(delim)
        for i in range(len(names)):
            x = _number(cells[i]) if i < len(cells) else None
            if x is None and cells and i < len(cells) and cells[i].strip():
                bad += 1
            cols[i].append(x)
    if notes is not None and bad:
        notes.append(f"CSV 에서 숫자가 아닌 칸 {bad}개를 건너뛰었습니다")
    series = _series_of_columns(names, cols, ti, vis, notes)
    if not series:
        raise ValueError("CSV 에서 읽을 수 있는 값이 없습니다")
    return series


def from_table(result: dict, t: str | None = None, v=None, notes: list | None = None) -> list[Series]:
    """The answer's own table ({"columns", "rows"}); `t` None = the row index; `v` None = every numeric column."""
    names = [str(c) for c in (result or {}).get("columns", [])]
    rows = (result or {}).get("rows", [])
    if not names or not rows:
        raise ValueError("조회 결과가 비어 있습니다")
    cols = [[_cell(r[i]) if i < len(r) else None for r in rows] for i in range(len(names))]
    ti = _column(names, t, None) if t else None
    if isinstance(v, str):
        v = [x for x in re.split(r"[,\s]+", v) if x]
    if v:
        vis = [_column(names, w, None) for w in v]
    else:
        vis = [i for i in range(len(names)) if i != ti and sum(x is not None for x in cols[i]) * 2 >= len(rows)]
    if not vis:
        raise ValueError("숫자 열을 찾지 못했습니다")
    series = _series_of_columns(names, cols, ti, vis, notes)
    if not series:
        raise ValueError("그릴 수 있는 숫자가 없습니다")
    return series


def _cell(x) -> float | None:
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x) if math.isfinite(x) else None
    return _number(str(x))


# --- reduction: the envelope ----------------------------------------------------------------------------

def bucket_of(t: float, t0: float, t1: float, columns: int) -> int:
    """The pixel column of time `t` (the one definition the reduction, the readout and the tests share)."""
    return min(columns - 1, max(0, int((t - t0) / (t1 - t0) * columns)))


def _bucket_extremes(s: Series, t0: float, t1: float, columns: int) -> list:
    """Per bucket: (first, min, max, last) sample indices of the samples in [t0, t1], None for an empty bucket.
    One bisect per bucket edge and C-speed min/max over a slice, so a million samples cost milliseconds."""
    i0, i1 = _window(s, t0, t1)
    if i1 <= i0 or t1 <= t0:
        return [None] * columns
    if s.t is not None:
        key = (lambda i: bucket_of(s.t[i], t0, t1, columns))
    else:
        key = (lambda i: bucket_of(s.t0 + i * s.dt, t0, t1, columns))
    edges = [i0]
    span = range(i0, i1)
    for b in range(1, columns):
        edges.append(bisect.bisect_left(span, b, key=key) + i0)
    edges.append(i1)
    v = s.v
    out = []
    for b in range(columns):
        a, z = edges[b], edges[b + 1]
        if z <= a:
            out.append(None)
            continue
        seg = v[a:z]
        out.append((a, a + seg.index(min(seg)), a + seg.index(max(seg)), z - 1))
    return out


def reduce(series: Series, t0: float, t1: float, columns: int) -> list[tuple[float, float]]:
    """Points to draw: per pixel bucket the first, min, max and last sample in time order (no repeats).
    The extremes of every bucket are kept unchanged, so no peak is lost; fewer than 4·columns samples: untouched.
    A series that starts before t0 / ends after t1 gets an interpolated point on the edge (analytic clipping)."""
    s = series
    i0, i1 = _window(s, t0, t1)
    pts: list[tuple[float, float]] = []
    if i1 - i0 <= 4 * columns:
        pts = [(_time_at(s, i), s.v[i]) for i in range(i0, i1)]
    else:
        for cell in _bucket_extremes(s, t0, t1, columns):
            if cell:
                for i in sorted(set(cell)):
                    pts.append((_time_at(s, i), s.v[i]))
    if i0 > 0 and (not pts or pts[0][0] > t0):
        got = value_at(s, t0)
        if got:
            pts.insert(0, (t0, got[0]))
    if i1 < len(s.v) and (not pts or pts[-1][0] < t1):
        got = value_at(s, t1)
        if got:
            pts.append((t1, got[0]))
    return pts


def column_bounds(s: Series, t0: float, t1: float, columns: int) -> tuple[list, list]:
    """(lo, hi) per column of [t0, t1] (None for no data) — the readout of one trace."""
    lo: list = [None] * columns
    hi: list = [None] * columns
    if s.env is not None:
        end = s.t0 + s.dt * len(s.env)
        for b in range(columns):
            ta, tb = t0 + (t1 - t0) * b / columns, t0 + (t1 - t0) * (b + 1) / columns
            if tb < s.t0 or ta > end or s.dt <= 0:
                continue
            a = max(0, int((ta - s.t0) / s.dt))
            z = min(len(s.env) - 1, max(a, int((tb - s.t0 - 1e-12 * abs(tb)) / s.dt)))
            cells = [c for c in s.env[a:z + 1] if c]
            if cells:
                lo[b], hi[b] = min(c[0] for c in cells), max(c[1] for c in cells)
        return lo, hi
    for b, cell in enumerate(_bucket_extremes(s, t0, t1, columns)):
        if cell:
            lo[b], hi[b] = s.v[cell[1]], s.v[cell[2]]
    # a column with no sample takes the line through it, so the readout never says "no value" in the middle
    for b in range(columns):
        if lo[b] is None:
            mid = t0 + (t1 - t0) * (b + 0.5) / columns
            got = value_at(s, mid)
            if got:
                lo[b] = hi[b] = got[0]
    return lo, hi


def envelope_of(s: Series, t0: float, t1: float, buckets: int) -> Series:
    """A raw series folded into an envelope series of `buckets` equal buckets (exact n, mean, rms of the samples)."""
    i0, i1 = _window(s, t0, t1)
    env = []
    for cell in _bucket_extremes(s, t0, t1, buckets):
        env.append((s.v[cell[1]], s.v[cell[2]]) if cell else None)
    seg = s.v[i0:i1]
    n = len(seg)
    mean = sum(seg) / n if n else None
    rms = math.sqrt(sum(x * x for x in seg) / n) if n else None
    return Series(s.name, None, (), t0, (t1 - t0) / buckets, tuple(env), n, mean, rms, False)


def plan_columns(counts, plot_w: int, budget: int = PATH_BUDGET) -> tuple[int, bool]:
    """(columns, reduced): the pixel columns to reduce to so the traces' path data fits `budget` characters."""
    columns = max(COLUMNS_MIN, int(plot_w))
    while columns > COLUMNS_MIN and sum(min(n, 4 * columns) for n in counts) * 12 > budget:
        columns = max(COLUMNS_MIN, columns // 2)
    return columns, any(n > 4 * columns for n in counts)


# --- measurements ---------------------------------------------------------------------------------------

def _points(s: Series, t0: float, t1: float) -> list[tuple[float, float]]:
    """The samples inside [t0, t1] plus interpolated edge points: what the measurements integrate over."""
    i0, i1 = _window(s, t0, t1)
    pts = [(_time_at(s, i), s.v[i]) for i in range(i0, i1)]
    if i0 > 0 and (not pts or pts[0][0] > t0):
        got = value_at(s, t0)
        if got:
            pts.insert(0, (t0, got[0]))
    if i1 < len(s.v) and (not pts or pts[-1][0] < t1):
        got = value_at(s, t1)
        if got:
            pts.append((t1, got[0]))
    return pts


def _env_points(s: Series, t0: float, t1: float) -> list[tuple[float, float]]:
    return [(s.t0 + (i + 0.5) * s.dt, (c[0] + c[1]) / 2) for i, c in enumerate(s.env)
            if c and t0 <= s.t0 + (i + 0.5) * s.dt <= t1]


def _above(ta: float, va: float, tb: float, vb: float, mid: float) -> float:
    """The time in [ta, tb] a line from (ta, va) to (tb, vb) spends at or above `mid`."""
    if tb <= ta:
        return 0.0
    if va >= mid and vb >= mid:
        return tb - ta
    if va < mid and vb < mid:
        return 0.0
    cross = ta + (mid - va) / (vb - va) * (tb - ta)
    return (tb - cross) if vb >= mid else (cross - ta)


def measure(s: Series, t0: float | None = None, t1: float | None = None) -> dict:
    """min max pp mean rms period freq duty (None = not measurable), `approx` for reduced data.
    Samples are weighted by time (trapezoid); a frozen envelope uses its stored n/mean/rms and its bucket mids."""
    a, b = extent(s)
    t0 = a if t0 is None else t0
    t1 = b if t1 is None else t1
    res = {k: None for k in MEASURES}
    res["approx"] = False
    if s.env is not None:
        cells = [c for c in s.env if c]
        if not cells:
            return res
        pts = _env_points(s, t0, t1)
        res["min"], res["max"] = min(c[0] for c in cells), max(c[1] for c in cells)
        res["mean"], res["rms"] = s.mean, s.rms
        res["approx"] = True
    else:
        pts = _points(s, t0, t1)
        if not pts:
            return res
        vs = [p[1] for p in pts]
        res["min"], res["max"] = min(vs), max(vs)
        span = pts[-1][0] - pts[0][0]
        if span > 0:
            area = sq = 0.0
            for (ta, va), (tb, vb) in zip(pts, pts[1:]):
                dt = tb - ta
                area += (va + vb) / 2 * dt
                sq += (va * va + va * vb + vb * vb) / 3 * dt
            res["mean"], res["rms"] = area / span, math.sqrt(max(0.0, sq / span))
        else:
            res["mean"], res["rms"] = pts[0][1], abs(pts[0][1])
        # more than four samples a pixel is drawn reduced, but these numbers use every sample
    res["pp"] = res["max"] - res["min"]
    if len(pts) < 3 or res["pp"] <= 0:
        return res
    mid, hyst = (res["max"] + res["min"]) / 2, 0.1 * res["pp"]  # design: 0.05; 0.1 keeps 10 % noise from double counting
    rising, armed = [], False
    for (ta, va), (tb, vb) in zip(pts, pts[1:]):
        if va < mid - hyst:
            armed = True
        if armed and va < mid <= vb:
            rising.append(ta + (mid - va) / (vb - va) * (tb - ta))
            armed = False
    if len(rising) >= 2:
        period = (rising[-1] - rising[0]) / (len(rising) - 1)
        if period > 0:
            res["period"], res["freq"] = period, 1.0 / period
            up = 0.0
            for (ta, va), (tb, vb) in zip(pts, pts[1:]):
                lo, hi = max(ta, rising[0]), min(tb, rising[-1])
                if hi > lo:
                    f0 = va + (vb - va) * (lo - ta) / (tb - ta) if tb > ta else va
                    f1 = va + (vb - va) * (hi - ta) / (tb - ta) if tb > ta else vb
                    up += _above(lo, f0, hi, f1, mid)
            res["duty"] = up / (rising[-1] - rising[0])
    return res


def measure_text(values: dict, which, yunit: str, xunit: str) -> str:
    """`min −1.62 V · max 1.71 V · rms 1.07 V · f 1 kHz` (`≈` for reduced data)."""
    about = "≈" if values.get("approx") else ""
    parts = []
    for key in which:
        x = values.get(key)
        if x is None:
            parts.append(f"{_MEASURE_LABEL[key]} —")
            continue
        if key == "period":
            text = si(x, xunit)
        elif key == "freq":
            text = si(x, "Hz")
        elif key == "duty":
            text = f"{x * 100:.1f}%"
        else:
            text = si(x, yunit)
        parts.append(f"{_MEASURE_LABEL[key]} {about}{text}")
    return " · ".join(parts)


_MEASURE_LABEL = {"min": "min", "max": "max", "pp": "pp", "mean": "mean", "rms": "rms", "period": "T", "freq": "f",
                  "duty": "duty"}


# --- project data: SQL, series of an envelope ------------------------------------------------------------

def _ident(part: str) -> str:
    if not _IDENT.match(part or ""):
        raise ValueError(f"이름을 쓸 수 없습니다: {str(part)[:30]}")
    return '"' + part + '"'


def _literal(x: float) -> str:
    if not math.isfinite(x):
        raise ValueError("범위가 올바르지 않습니다")
    return repr(float(x))


def envelope_sql(ref: DataRef, columns: int) -> str:
    """One SELECT that folds a project table into at most `columns` (<= 1040) rows: per pixel bucket the time
    span, the row count and, per value column, min/max/sum/sum of squares/count. Every identifier is validated
    against [A-Za-z_가-힣][\\w가-힣]* and double-quoted, every number is a literal; nothing else reaches SQL."""
    if ref.kind != "table":
        raise ValueError("표 자료가 아닙니다")
    parts = ref.name.split(".")
    if not 1 <= len(parts) <= 2:
        raise ValueError(f"표 이름을 쓸 수 없습니다: {ref.name[:40]}")
    table = ".".join(_ident(p) for p in parts)
    if not ref.t:
        raise ValueError("t= 시간 열이 필요합니다")
    tcol = _ident(ref.t)
    vcols = [_ident(c) for c in ref.v]
    if not vcols:
        raise ValueError("v= 값 열이 필요합니다")
    c = max(1, min(1040, int(columns)))
    cast = ", ".join(f"CAST({col} AS DOUBLE) AS v{i}" for i, col in enumerate(vcols))
    where = f"{tcol} IS NOT NULL"
    if ref.lo is not None and ref.hi is not None:
        where += f" AND {tcol} BETWEEN {_literal(ref.lo)} AND {_literal(ref.hi)}"
        bounds = f"SELECT {_literal(ref.lo)} AS t0, {_literal(ref.hi)} AS t1"
    else:
        bounds = "SELECT min(t) AS t0, max(t) AS t1 FROM s"
    aggs = ", ".join(f"min(v{i}) AS lo{i}, max(v{i}) AS hi{i}, sum(v{i}) AS s{i}, sum(v{i} * v{i}) AS q{i}, "
                     f"count(v{i}) AS n{i}" for i in range(len(vcols)))
    return (f"WITH s AS (SELECT CAST({tcol} AS DOUBLE) AS t, {cast} FROM {table} WHERE {where}), "
            f"r AS ({bounds}) "
            f"SELECT CAST(coalesce(least(floor((t - t0) / nullif(t1 - t0, 0) * {c}), {c - 1}), 0) AS INTEGER) AS b, "
            f"count(*) AS n, min(t) AS ta, max(t) AS tb, {aggs} FROM s, r GROUP BY b ORDER BY b")


def series_of_envelope(rows: list, ref: DataRef, columns: int = 1040) -> list[Series]:
    """The rows `envelope_sql` returned -> one Series per value column: an envelope (band), or an ordinary trace
    when every bucket holds a single row. mean/rms are exact over all rows."""
    k = len(ref.v)
    rows = [r for r in rows if r and r[0] is not None]
    if not rows:
        raise ValueError("조건에 맞는 행이 없습니다")
    t_lo = ref.lo if ref.lo is not None and ref.hi is not None else min(r[2] for r in rows)
    t_hi = ref.hi if ref.lo is not None and ref.hi is not None else max(r[3] for r in rows)
    out = []
    for i in range(k):
        base = 4 + 5 * i
        live = [r for r in rows if r[base + 4]]
        if not live:
            continue
        total = sum(r[base + 4] for r in live)
        mean = sum(r[base + 2] for r in live) / total
        rms = math.sqrt(max(0.0, sum(r[base + 3] for r in live) / total))
        if all(r[1] == 1 for r in rows):  # one row a bucket: the data itself
            ts = tuple(r[2] for r in live)
            out.append(Series(ref.v[i], ts, tuple(r[base] for r in live), n=total, mean=mean, rms=rms))
            continue
        width = (t_hi - t_lo) / columns if t_hi > t_lo else 1.0
        env = [None] * columns
        for r in live:
            if r[base + 4]:
                env[min(columns - 1, max(0, int(r[0])))] = (r[base], r[base + 1])
        out.append(Series(ref.v[i], None, (), t_lo, width, tuple(env), total, mean, rms, True))
    if not out:
        raise ValueError("값 열에 숫자가 없습니다")
    return out


# --- freezing: a `from:` line becomes its data ------------------------------------------------------------

def _sig(x: float, digits: int = 4) -> str:
    return f"{x:.{digits}g}"


def freeze_ref(ref: DataRef, resolver, source_text: str = "") -> list[str]:
    """The lines that replace one `from:` line: a comment keeping the original, then per value column either
    `trace NAME: env t=T0..T1 n= mean= rms=` + `lo/hi` pairs, or (sparse data) an exact `csv:` block.
    Raises ValueError with a Korean reason when the data cannot be had."""
    buckets = max(24, min(360, 10_000 // (14 * max(1, len(ref.v) or 3))))
    got = resolver(ref, buckets)
    if isinstance(got, str):
        raise ValueError(got)
    lines = [f"# from: {ref.text or source_text}".rstrip()]
    sparse = [s for s in got if s.env is None]
    for s in got:
        if s.env is None:
            continue
        end = s.t0 + s.dt * len(s.env)
        lines.append(f"trace {s.name}: env t={s.t0:.10g}..{end:.10g} n={s.n} mean={s.mean:.6g} rms={s.rms:.6g}")
        pairs = [("_/_" if c is None else f"{_sig(c[0])}/{_sig(c[1])}") for c in s.env]
        for k in range(0, len(pairs), 12):
            lines.append(" ".join(pairs[k:k + 12]))
    if sparse:
        size = sum(len(s.v) for s in sparse)
        if size * 2 * 10 > 9_000:  # too long for a fence: fold into an envelope
            lo = min(extent(s)[0] for s in sparse)
            hi = max(extent(s)[1] for s in sparse)
            if hi <= lo:
                hi = lo + 1
            for s in sparse:
                folded = envelope_of(s, lo, hi, buckets)
                end = folded.t0 + folded.dt * len(folded.env)
                lines.append(f"trace {s.name}: env t={folded.t0:.10g}..{end:.10g} n={folded.n} "
                             f"mean={folded.mean:.6g} rms={folded.rms:.6g}")
                pairs = [("_/_" if c is None else f"{_sig(c[0])}/{_sig(c[1])}") for c in folded.env]
                for k in range(0, len(pairs), 12):
                    lines.append(" ".join(pairs[k:k + 12]))
        else:
            for s in sparse:
                lines.append(f"csv: t=t v={s.name}")
                lines.append(f"t,{s.name}")
                ts = s.t if s.t is not None else tuple(_uniform_t(s, i) for i in range(len(s.v)))
                lines += [f"{x:.10g},{y:.6g}" for x, y in zip(ts, s.v)]
                lines.append("end")
    return lines


def freeze_lines(specs, resolver) -> list[str]:
    """Every `from:` of the lane specs frozen, in order (see freeze_ref); a reason that cannot be had is a `# ` line."""
    out: list[str] = []
    for spec in specs:
        for tr in spec.traces:
            if isinstance(tr, DataRef):
                try:
                    out += freeze_ref(tr, resolver)
                except ValueError as exc:
                    out.append(f"# from: {tr.text} ({exc})")
    return out


# --- reading the analog statements of a fence (wave_svg hands them over: (line, key, rest, block)) -------------

_KV = re.compile(r"^([A-Za-z_][\w]*)=(.*)$")
_NUMERIC = {"amp", "offset", "freq", "phase", "noise", "seed", "duty", "width", "delay", "period", "at", "tau", "f0",
            "f1"}
_UNIT_WORD = re.compile(r"^[A-Za-zµμΩ°%/²·]{1,6}$")
_PAIR = re.compile(r"^(?:_|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)/(?:_|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)$")


def _words(text: str, commas: bool = True) -> tuple[list[str], dict]:
    """(positional words, key=value pairs) of `a b k=v`; a comma separates words unless `commas` is False
    (`v=a,b` of from: and csv: keeps its commas)."""
    words, pairs = [], {}
    for token in (str(text).replace(",", " ") if commas else str(text)).split():
        m = _KV.match(token)
        if m:
            pairs[m[1].lower()] = m[2]
        else:
            words.append(token)
    return words, pairs


def _range_of(text: str) -> tuple[float, float] | None:
    text = str(text).strip()
    if not text:
        return None
    if ".." in text:
        a, b = text.split("..", 1)
    else:
        m = re.fullmatch(r"\s*(\+?[\d.]+\w*)\s*-\s*(\+?[\d.]+\w*)\s*", text)
        if not m:
            return None
        a, b = m[1], m[2]
    try:
        lo, hi = parse_quantity(a), parse_quantity(b)
    except ValueError:
        return None
    return (lo, hi) if hi > lo else None


def _axis_of(rest: str) -> tuple[str, str]:
    """`[label] unit` -> (label, unit): the last word is the unit when it looks like one."""
    words = rest.split()
    if words and _UNIT_WORD.match(words[-1]) and not words[-1].isdigit():
        return " ".join(words[:-1]), words[-1]
    return " ".join(words), ""


def _name_of(rest: str) -> tuple[str, str]:
    m = re.match(r'^\s*"((?:[^"\\]|\\.)*)"\s*:?\s*(.*)$', rest)
    if m:
        return m[1].replace('\\"', '"'), m[2]
    m = re.match(r"^\s*([^:=]+?)\s*:\s*(.*)$", rest)
    if m and "=" not in m[1]:
        return m[1].strip(), m[2]
    return "", rest.strip()


def _pairs_of(block, notes: list, line: int) -> list:
    out = []
    for text in block:
        for token in str(text).split():
            if not _PAIR.match(token):
                notes.append(f"{line}번째 줄: 구간 값을 읽지 못했습니다({token[:12]})")
                return out
            a, b = token.split("/")
            out.append(None if a == "_" or b == "_" else (min(float(a), float(b)), max(float(a), float(b))))
    return out


def _trace_of(rest: str, block, line: int, notes: list, auto: int):
    name, tail = _name_of(rest)
    words, pairs = _words(tail)
    kind = (words[0].lower() if words else "")
    if kind == "env":
        got = _range_of(pairs.get("t", ""))
        env = _pairs_of(block, notes, line)
        if not got or not env:
            notes.append(f"{line}번째 줄: 고정된 구간 자료를 읽지 못했습니다")
            return None
        try:
            n = int(float(pairs.get("n", len(env))))
            mean, rms = float(pairs["mean"]), float(pairs["rms"])
        except (KeyError, ValueError):
            n, mean, rms = len(env), None, None
        return Series(name or f"신호 {auto}", None, (), got[0], (got[1] - got[0]) / len(env), tuple(env), n, mean, rms,
                      True)
    if kind in GENERATORS:
        params = {}
        for key, value in pairs.items():
            if key not in _NUMERIC:
                notes.append(f"{line}번째 줄: 알 수 없는 옵션 {key[:12]} 를 건너뛰었습니다")
                continue
            try:
                params[key] = parse_quantity(value)
            except ValueError:
                notes.append(f"{line}번째 줄: {key} 값을 읽지 못해 건너뛰었습니다")
        return Gen(name or kind, kind, tuple(sorted(params.items())), line)
    values = []
    bad = 0
    for word in words:
        word = word.strip("[]")
        if not word:
            continue
        try:
            values.append(parse_quantity(word))
        except ValueError:
            bad += 1
    if not values:
        notes.append(f"{line}번째 줄: 신호 종류나 값을 읽지 못해 건너뛰었습니다")
        return None
    if bad:
        notes.append(f"{line}번째 줄: 값 {bad}개를 읽지 못해 건너뛰었습니다")
    if len(values) > MAX_SAMPLES:
        raise DiagramError(line, f"한 신호는 {MAX_SAMPLES:,}점까지입니다.", "too_big")
    try:
        dt = parse_quantity(pairs["dt"]) if "dt" in pairs else 1.0
        t0 = parse_quantity(pairs["t0"]) if "t0" in pairs else 0.0
    except ValueError:
        dt, t0 = 1.0, 0.0
        notes.append(f"{line}번째 줄: dt 나 t0 를 읽지 못해 1, 0 으로 그렸습니다")
    if dt <= 0:
        dt = 1.0
        notes.append(f"{line}번째 줄: dt 는 0보다 커야 해서 1로 그렸습니다")
    return Series(name or f"신호 {auto}", None, tuple(values), t0, dt)


def _ref_of(rest: str, line: int, notes: list):
    words, pairs = _words(rest, False)
    kind = words[0].lower() if words else ""
    if kind not in ("result", "table", "결과", "표"):
        notes.append(f"{line}번째 줄: from: 은 result 또는 table 이름 형식입니다")
        return None
    kind = "table" if kind in ("table", "표") else "result"
    name = ""
    if kind == "table":
        name = words[1] if len(words) > 1 else ""
        if not (name and all(_IDENT.match(p) for p in name.split(".")) and len(name.split(".")) <= 2):
            notes.append(f"{line}번째 줄: 표 이름을 쓸 수 없어 건너뛰었습니다")
            return None
    t = pairs.get("t") or None
    v = tuple(x for x in re.split(r"[,\s]+", pairs.get("v", "")) if x)
    if kind == "table" and (not t or not v or not _IDENT.match(t) or not all(_IDENT.match(c) for c in v)):
        notes.append(f"{line}번째 줄: 표 자료에는 t= 시간 열과 v= 값 열이 필요합니다(이름은 글자·숫자·_ 만)")
        return None
    got = _range_of(pairs.get("range", "")) if "range" in pairs else None
    return DataRef(kind, name, t, v, got[0] if got else None, got[1] if got else None, line, rest.strip()[:200])


def _count(traces) -> int:
    return sum(max(1, len(t.v)) if isinstance(t, DataRef) else 1 for t in traces)


def parse_lines(statements) -> tuple[tuple, list[str]]:
    """The analog statements the DSL reader recognised -> (LaneSpec..., Korean notes). Settings written before the
    first `analog:` are the figure's defaults; after one, that lane's. DiagramError for a limit."""
    notes: list[str] = []
    defaults: dict = {}
    lanes: list[dict] = []
    cur: dict | None = None
    auto = 0

    def lane(explicit: bool, name: str = "") -> dict:
        nonlocal cur
        cur = {"name": name, "traces": [], "set": {}, "explicit": explicit}
        lanes.append(cur)
        return cur

    for number, key, rest, block in statements:
        key = str(key).lower()
        rest = str(rest or "").strip()
        if key == "analog":
            lane(True, rest.strip('"')[:60])
            continue
        if key in ("trace", "csv", "from"):
            work = cur or lane(False)
            auto += 1
            if key == "trace":
                got = _trace_of(rest, block, number, notes, auto)
            elif key == "from":
                got = _ref_of(rest, number, notes)
            else:
                words, pairs = _words(rest, False)
                try:
                    got = read_csv(block, pairs.get("t"), pairs.get("v"), notes)
                except ValueError as exc:
                    notes.append(f"{number}번째 줄: csv: {exc}")
                    got = None
                except DiagramError as exc:
                    raise DiagramError(number, exc.message, exc.code) from None
            if got is None:
                continue
            work["traces"].extend(got if isinstance(got, list) else [got])
            continue
        target = cur["set"] if cur and cur["explicit"] else defaults
        if key in ("x", "y"):
            label, unit = _axis_of(rest)
            target[f"{key}label"], target[f"{key}unit"] = label[:40], unit
        elif key == "style":
            word = rest.lower()
            if word in STYLES:
                target["style"] = word
            else:
                notes.append(f"{number}번째 줄: style 은 {', '.join(STYLES)} 중 하나입니다")
        elif key == "interp":
            if rest.lower() in ("linear", "step"):
                target["interp"] = rest.lower()
            else:
                notes.append(f"{number}번째 줄: interp 는 linear 또는 step 입니다")
        elif key == "measure":
            picked = []
            for word in rest.lower().replace(",", " ").split():
                if word in ("frequency", "f"):
                    word = "freq"
                if word in MEASURES:
                    picked.append(word)
                else:
                    notes.append(f"{number}번째 줄: 측정 {word[:12]} 는 알 수 없어 뺐습니다")
            target["measure"] = tuple(dict.fromkeys(picked))
        elif key == "cursor":
            found = []
            for word in rest.replace(",", " ").split()[:2]:
                try:
                    found.append(parse_quantity(word))
                except ValueError:
                    notes.append(f"{number}번째 줄: 커서 위치 {word[:12]} 를 읽지 못했습니다")
            target["cursors"] = tuple(found)
        elif key in ("range", "yrange"):
            got = _range_of(rest)
            if got:
                target["xrange" if key == "range" else "yrange"] = got
            else:
                notes.append(f"{number}번째 줄: {key} 는 0..5u 처럼 씁니다")
        elif key in ("height", "width"):
            try:
                value = int(parse_quantity(rest))
            except ValueError:
                notes.append(f"{number}번째 줄: {key} 는 숫자입니다")
                continue
            low, high = (60, 320) if key == "height" else (320, 1040)
            if not low <= value <= high:
                notes.append(f"{number}번째 줄: {key} 는 {low}~{high} 이라 {max(low, min(high, value))} 로 그렸습니다")
            target[key] = max(low, min(high, value))
    specs = []
    for work in lanes:
        if not work["traces"]:
            if work["explicit"]:
                notes.append("신호가 없는 analog: 줄을 건너뛰었습니다")
            continue
        merged = {**defaults, **work["set"]}
        style = merged.get("style", "stacked")
        count = _count(work["traces"])
        if count > (MAX_OVERLAY if style == "overlay" else MAX_TRACES):
            raise DiagramError(0, f"아날로그 신호는 {MAX_OVERLAY if style == 'overlay' else MAX_TRACES}개까지입니다.",
                               "too_big")
        specs.append(LaneSpec(work["name"], tuple(work["traces"]), style, merged.get("interp", "linear"),
                              merged.get("measure", ()), merged.get("cursors", ()), merged.get("xunit", ""),
                              merged.get("xlabel", ""), merged.get("yunit", ""), merged.get("ylabel", ""),
                              merged.get("xrange"), merged.get("yrange"), merged.get("height", 0),
                              merged.get("width", 0)))
    if sum(_count(s.traces) for s in specs) > MAX_TRACES:
        raise DiagramError(0, f"아날로그 신호는 모두 {MAX_TRACES}개까지입니다.", "too_big")
    return tuple(specs), notes


def preferred_width(specs, default: int = 720) -> int:
    """The plot width of a figure with no digital lanes: the widest `width:` asked, else 720."""
    asked = [s.width for s in specs if getattr(s, "width", 0)]
    return max(asked) if asked else default


# --- layout: lanes, axes, traces, measurements (docs/design-wave.md 6.3) ------------------------------------------

from . import wave_base as wb  # noqa: E402  (a leaf module: no cycle)

LANE_H = {"stacked": 120, "overlay": 220, "bars": 72, "spectrum": 160}
TITLE_H, PADY, GAP = 18, 4, 10
MEAS_H, TAGS_H = 15, 16
BAR_W = 4
NEEDS = "프로젝트 자료가 필요한 파형입니다"


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _r4(v):
    return None if v is None else float(f"{v:.4g}")


def clip_y(points: list, lo: float, hi: float) -> list[list]:
    """Runs of the polyline that lie inside [lo, hi] in y (pixel rows), cut exactly on the edge: analytic clipping."""
    runs: list[list] = []
    run: list = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        inside1, inside2 = lo <= y1 <= hi, lo <= y2 <= hi
        if inside1 and inside2:
            if not run:
                run.append((x1, y1))
            run.append((x2, y2))
            continue
        # the part of the segment inside, by its two edge crossings
        lo_t, hi_t = 0.0, 1.0
        dy = y2 - y1
        if dy != 0:
            ta, tb = (lo - y1) / dy, (hi - y1) / dy
            lo_t, hi_t = max(0.0, min(ta, tb)), min(1.0, max(ta, tb))
        elif not inside1:
            lo_t, hi_t = 1.0, 0.0
        if lo_t > hi_t:
            if len(run) > 1:
                runs.append(run)
            run = []
            continue
        a = (x1 + (x2 - x1) * lo_t, y1 + dy * lo_t)
        b = (x1 + (x2 - x1) * hi_t, y1 + dy * hi_t)
        if not run or lo_t > 0:
            if len(run) > 1:
                runs.append(run)
            run = [a]
        run.append(b)
        if hi_t < 1:
            if len(run) > 1:
                runs.append(run)
            run = []
    if len(points) == 1 or (len(run) == 1 and not runs):
        return []
    if len(run) > 1:
        runs.append(run)
    return runs


def _fft(re_: list, im: list) -> None:
    """In place iterative radix-2 FFT (the length is a power of two)."""
    n = len(re_)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            re_[i], re_[j] = re_[j], re_[i]
            im[i], im[j] = im[j], im[i]
    size = 2
    while size <= n:
        angle = -2 * math.pi / size
        wr, wi = math.cos(angle), math.sin(angle)
        for start in range(0, n, size):
            cr, ci = 1.0, 0.0
            for k in range(size // 2):
                a, b = start + k, start + k + size // 2
                tr = re_[b] * cr - im[b] * ci
                ti = re_[b] * ci + im[b] * cr
                re_[b], im[b] = re_[a] - tr, im[a] - ti
                re_[a], im[a] = re_[a] + tr, im[a] + ti
                cr, ci = cr * wr - ci * wi, cr * wi + ci * wr
        size <<= 1


def spectrum_of(s: Series, t0: float, t1: float) -> Series | None:
    """The magnitude spectrum of the samples in [t0, t1] as a uniform Series over frequency: Hann window, mean
    removed, dB relative to the largest bin (floor -100). None for an envelope or fewer than 16 samples."""
    if s.env is not None:
        return None
    pts = _points(s, t0, t1)
    if len(pts) < 16:
        return None
    ta, tb = pts[0][0], pts[-1][0]
    if tb <= ta:
        return None
    n = 1
    while n * 2 <= min(len(pts), 4096):
        n *= 2
    sub = Series(s.name, tuple(p[0] for p in pts), tuple(p[1] for p in pts))
    step = (tb - ta) / (n - 1)
    samples = [value_at(sub, ta + k * step)[0] for k in range(n)]
    mean = sum(samples) / n
    re_ = [(x - mean) * (0.5 - 0.5 * math.cos(2 * math.pi * k / (n - 1))) for k, x in enumerate(samples)]
    im = [0.0] * n
    _fft(re_, im)
    mags = [math.hypot(re_[k], im[k]) for k in range(n // 2 + 1)]
    top = max(mags) or 1.0
    db = tuple(max(-100.0, 20 * math.log10(max(m / top, 1e-5))) for m in mags)
    df = 1.0 / (step * n)
    return Series(s.name, None, db, 0.0, df)


def _wrap(parts: list[str], look: str, most: float, joiner: str = " · ") -> list[str]:
    lines, line = [], ""
    for part in parts:
        trial = f"{line}{joiner}{part}" if line else part
        if line and wb.measure(trial, look) > most:
            lines.append(line)
            line = part
        else:
            line = trial
    if line:
        lines.append(line)
    return lines


class AnalogLayout:
    def __init__(self):
        self.height = 0
        self.gutter = 0      # the name-gutter width this part needs (the widest y label + 8)
        self.right = 0       # px it needs to the right of the plot (names at the right end of an overlay)
        self.readout: list[dict] = []
        self.notes: list[str] = []
        self.ops: list = []  # (Canvas method, args), replayed by draw()
        self.x_range: tuple | None = None

    def draw(self, canvas) -> None:
        for method, args in self.ops:
            getattr(canvas, method)(*args)


class _Item:
    """One trace of a lane as it will be drawn."""

    def __init__(self, series: Series, index: int):
        self.series, self.index = series, index
        self.name = series.name
        self.pts: list = []
        self.env: list | None = None
        self.values: dict = {}


def build(specs, x0: float, plot_w: int, top: float, resolver=None, tick_time: float | None = None,
          ticks: int | None = None, room_right: int | None = None) -> AnalogLayout:
    """Lay the analog lane specs out from y=`top`, the plot x from `x0` over `plot_w` px. Pure: no Canvas needed
    until `draw`. `resolver(ref, columns)` reads project data (askdb/wave_data.py) or is None.
    `room_right`: the px the picture leaves right of the plot. An overlay names its traces there too; it asks for
    `AnalogLayout.right` px and writes the names only when `room_right` covers it (the door: build once to read
    `right`, widen the picture, build again with `room_right=`); otherwise the legend alone names them."""
    out = AnalogLayout()
    maker = _Builder(out, x0, int(plot_w), resolver, tick_time, ticks, room_right)
    y = int(top)
    for spec in specs:
        if isinstance(spec, LaneSpec):
            y = maker.group(spec, y)
    out.height = int(y - top)
    out.notes = list(dict.fromkeys(out.notes))
    return out


class _Builder:
    def __init__(self, out, x0, plot_w, resolver, tick_time, ticks, room_right=None):
        self.out, self.x0, self.w, self.resolver = out, x0, plot_w, resolver
        self.room_right = room_right
        self.tick_time, self.ticks = tick_time, ticks
        self.colour = 0      # trace number over the whole figure
        self.bars_noted = False

    def op(self, method, *args):
        self.out.ops.append((method, args))

    def note(self, text):
        self.out.notes.append(text)

    # -- data --

    def resolve(self, spec):
        """(items in source order: Series | Gen, boxes): the data of a spec; `boxes` say what is not here."""
        series, boxes = [], []
        for tr in spec.traces:
            if isinstance(tr, (Series, Gen)):
                series.append(tr)
            elif isinstance(tr, DataRef):
                if self.resolver is None:
                    boxes.append((NEEDS, f"from: {tr.text}"))
                    continue
                got = self.resolver(tr, min(1040, self.w))
                if isinstance(got, str):
                    boxes.append((f"자료를 읽지 못했습니다: {got}", f"from: {tr.text}"))
                else:
                    series.extend(got)
        return series, boxes

    def x_range(self, spec, series, gens):
        if spec.xrange:
            lo, hi = spec.xrange
        elif self.tick_time and self.ticks:
            lo, hi = 0.0, self.ticks * self.tick_time
        elif series:
            lo = min(extent(s)[0] for s in series)
            hi = max(extent(s)[1] for s in series)
        elif gens:
            lo, hi = default_range([g.params for g in gens])
        else:
            lo, hi = 0.0, 1.0
        if not hi - lo > 1e-9 * max(1.0, abs(lo), abs(hi)):   # one sample, or a span lost in rounding
            hi = lo + max(1.0, abs(lo) * 1e-3)
        return lo, hi

    # -- one spec --

    def group(self, spec: LaneSpec, y: int) -> int:
        items, boxes = self.resolve(spec)
        xa, xb = self.x_range(spec, [i for i in items if isinstance(i, Series)], [i for i in items if isinstance(i, Gen)])
        spectral = spec.style == "spectrum"
        n = min(MAX_SAMPLES, 4 * self.w)
        series = [generate(i.kind, i.params, xa, xb, n, i.name) if isinstance(i, Gen) else i for i in items][:MAX_TRACES]
        if spec.style == "overlay":
            series = series[:MAX_OVERLAY]
        counts = [len(s.env) if s.env is not None else _window(s, xa, xb)[1] - _window(s, xa, xb)[0] for s in series]
        columns, reduced = plan_columns(counts, self.w)
        if reduced:
            self.note(f"점이 많아 구간별 최소·최대로 줄여 그렸습니다(원본 {max(counts):,}점)")
        for title, source in boxes:
            y = self.needs_box(title, source, y)
        if not series:
            return y
        xunit, yunit = spec.xunit, spec.yunit
        if spectral:
            converted = []
            for s in series:
                got = spectrum_of(s, xa, xb)
                if got is None:
                    self.note(f"{s.name}: 스펙트럼을 만들 수 없어 시간 파형으로 그렸습니다")
                    converted = None
                    break
                converted.append(got)
            if converted:
                series = converted
                xa, xb = 0.0, max(extent(s)[1] for s in series)
                xunit, yunit = "Hz", "dB"
            else:
                spectral = False
        style = "stacked" if spec.style == "spectrum" else spec.style
        items = []
        for s in series:
            self.colour += 1
            items.append(_Item(s, (self.colour - 1) % wb.SERIES + 1))
        lanes = [items] if style == "overlay" else [[it] for it in items]
        height = spec.height or LANE_H["spectrum" if spectral else style]
        first_y = y
        # the cursor tags (and a Δ line) above the first lane
        cursors = [c for c in spec.cursors if (0 if spectral else xa) <= c <= xb][:2] if not spectral else []
        if cursors:
            y += TAGS_H * (2 if len(cursors) == 2 else 1)
        lane_boxes = []
        for number, lane in enumerate(lanes):
            last = number == len(lanes) - 1
            y = self.lane(spec, lane, style, spectral, xa, xb, xunit, yunit, columns, height, y, last, lane_boxes)
        if cursors:
            self.cursors(spec, items, cursors, xa, xb, xunit, yunit, first_y, lane_boxes)
        return y

    def needs_box(self, title: str, source: str, y: int) -> int:
        width = int(min(self.w, 560))
        left = int(self.x0 - 0.5)
        self.op("rect", left, y, width, 52, "frame", 4)
        shown, cut = wb.shorten(title, "name", width - 24)
        self.op("text", left + 12, y + 22, shown, "name", "start", title if cut else None)
        shown, cut = wb.shorten(source, "code", width - 24)
        self.op("text", left + 12, y + 41, shown, "code", "start", source if cut else None)
        self.note("자료가 없어 일부 파형을 그리지 못했습니다")
        return y + 52 + GAP

    # -- one lane --

    def lane(self, spec, lane, style, spectral, xa, xb, xunit, yunit, columns, height, y, last, boxes):
        x0, w = self.x0, self.w
        px = lambda t: x0 + (t - xa) / (xb - xa) * w  # noqa: E731
        # title row: the name and its unit, or the legend of an overlay
        title_y = y
        plan, rows = self.legend_plan(lane) if style == "overlay" else (None, 0)
        y += 18 * rows + 2 if plan else TITLE_H
        ly0, ly1 = int(y), int(y) + int(height)
        # data -> points, y range
        lo, hi = None, None
        for it in lane:
            s = it.series
            if s.env is not None:
                cells = [c for c in s.env if c]
                it.env = s.env
                if cells:
                    a, b = min(c[0] for c in cells), max(c[1] for c in cells)
                    lo, hi = (a if lo is None else min(lo, a)), (b if hi is None else max(hi, b))
            else:
                it.pts = reduce(s, xa, xb, columns)
                vals = [p[1] for p in it.pts]
                if vals:
                    a, b = min(vals), max(vals)
                    lo, hi = (a if lo is None else min(lo, a)), (b if hi is None else max(hi, b))
            it.values = measure(s, xa if not spectral else None, xb if not spectral else None) if not spectral else {}
        if lo is None:
            lo, hi = 0.0, 1.0
        if spectral:
            ya, yb = (spec.yrange if spec.yrange else (-100.0, 0.0))
            start, step, count = nice(ya, yb, _clamp(height // 32, 2, 6))
            yticks = [v for v in tick_values(start, step, count) if ya - 1e-9 <= v <= yb + 1e-9]
        elif style == "bars":
            ya, yb, yticks = 0.0, 1.0, []
        elif spec.yrange:
            ya, yb = spec.yrange
            start, step, count = nice(ya, yb, _clamp(height // 32, 2, 6))
            yticks = [v for v in tick_values(start, step, count) if ya - 1e-9 <= v <= yb + 1e-9]
        else:
            start, step, count = nice(lo, hi, _clamp(height // 32, 2, 6))
            yticks = tick_values(start, step, count)
            ya, yb = yticks[0], yticks[-1]
        py = lambda v: ly1 - PADY - (v - ya) / ((yb - ya) or 1.0) * (height - 2 * PADY)  # noqa: E731
        yunit_text, ylabels, _ = axis_labels(yticks, yunit if yunit else "")
        said = " ".join(w for w in (spec.ylabel, f"({yunit_text})" if yunit_text else "") if w)
        if style == "overlay":
            self.legend(plan, title_y, said)
        else:
            name = lane[0].name or spec.name or "신호"
            self.op("text", x0 - 0.5, title_y + 12, name, "name", "start", None)
            if said:
                self.op("text", x0 - 0.5 + wb.measure(name, "name") + 8, title_y + 12, said, "axl", "start", None)
        # y axis, grid, zero line
        for tick, label in zip(yticks, ylabels):
            gy = wb.sx(py(tick))
            self.op("line", x0, gy, x0 + w, gy, "grid")
            self.op("text", x0 - 6, gy + 4, label, "axl", "end", None)
            self.out.gutter = max(self.out.gutter, int(wb.measure(label, "axl")) + 6)
        if style != "bars" and ya < 0 < yb:
            self.op("line", x0, wb.sx(py(0)), x0 + w, wb.sx(py(0)), "zero")
        self.op("line", x0, ly0, x0, ly1, "axis")
        # traces
        for it in lane:
            if style == "bars":
                self.bars(it, lane, xa, xb, x0, w, ly0, ly1, height)
            elif it.env is not None:
                self.band(it, px, py, xa, xb, ly0, ly1)
            else:
                self.line(it, spec.interp, px, py, ly0, ly1)
        if style == "overlay":
            self.right_names(lane, px, py, xa, xb, spec.interp)
        # x axis under the last lane
        y = ly1
        if last:
            y = self.x_axis(xa, xb, xunit, spec.xlabel, px, ly1, spectral)
        # readout
        for it in lane:
            ncols = max(2, min(READOUT_COLUMNS, w))
            lo_c, hi_c = column_bounds(it.series, xa, xb, ncols)
            self.out.readout.append({
                "name": it.name, "y0": ly0, "y1": ly1, "x0": x0, "x1": x0 + w, "t0": float(f"{xa:.6g}"), "t1": float(f"{xb:.6g}"),
                "xunit": xunit, "v0": _r4(ya), "v1": _r4(yb), "yunit": yunit,
                "lo": [_r4(v) for v in lo_c], "hi": [_r4(v) for v in hi_c], "approx": bool(it.series.approx)})
        boxes.append((ly0, ly1))
        # measurements under the lane
        lines = self.measure_lines(spec, lane, spectral, xunit, yunit)
        for text in lines:
            y += MEAS_H
            self.op("text", x0 - 0.5, y - 3, text, "meas", "start", None)
        return y + GAP

    def legend_plan(self, lane):
        """([(x, row, item)], rows): the legend entries, wrapped to the plot width."""
        x0, w = self.x0, self.w
        x, row, plan = x0 - 0.5, 0, []
        for it in lane:
            need = 18 + 6 + wb.measure(it.name, "leg") + 16
            if x + need > x0 + w + 40 and x > x0:
                x, row = x0 - 0.5, row + 1
            plan.append((x, row, it))
            x += need
        return plan, row + 1

    def legend(self, plan, y, unit_words):
        for x, row, it in plan:
            ly = y + 12 + row * 18
            self.op("pl", [(x, ly - 4), (x + 18, ly - 4)], f"tr{it.index}")
            self.op("text", x + 24, ly, it.name, "leg", "start", None)
        if unit_words:
            self.op("text", self.x0 + self.w, y + 12, unit_words, "axl", "end", None)

    def line(self, it, interp, px, py, ly0, ly1):
        pts = it.pts
        if not pts:
            return
        pix = [(px(t), py(v)) for t, v in pts]
        if interp == "step" and len(pix) > 1:
            stepped = [pix[0]]
            for (x1, y1), (x2, y2) in zip(pix, pix[1:]):
                stepped += [(x2, y1), (x2, y2)]
            pix = stepped
        for run in clip_y(pix, ly0 + 1, ly1 - 1) if len(pix) > 1 else []:
            self.op("pl", run, f"tr{it.index}")

    def band(self, it, px, py, xa, xb, ly0, ly1):
        s = it.series
        runs, run = [], []
        for i, cell in enumerate(s.env):
            tc = s.t0 + (i + 0.5) * s.dt
            if cell is None or not xa <= tc <= xb:
                if run:
                    runs.append(run)
                run = []
                continue
            run.append((tc, cell[0], cell[1], s.t0 + i * s.dt, s.t0 + (i + 1) * s.dt))
        if run:
            runs.append(run)
        for run in runs:
            if len(run) == 1:
                _, lo, hi, ta, tb = run[0]
                ta, tb = max(ta, xa), min(tb, xb)
                up = [(px(ta), py(hi)), (px(tb), py(hi))]
                dn = [(px(ta), py(lo)), (px(tb), py(lo))]
            else:
                up = [(px(t), py(hi)) for t, lo, hi, _, _ in run]
                dn = [(px(t), py(lo)) for t, lo, hi, _, _ in run]
            self.op("pg", up + dn[::-1], f"bd{it.index}")
            self.op("pl", up, f"tr{it.index}")
            self.op("pl", dn, f"tr{it.index}")

    def bars(self, it, lane, xa, xb, x0, w, ly0, ly1, height):
        nb = max(1, w // BAR_W)
        lo, hi = column_bounds(it.series, xa, xb, nb)
        stats = measure(it.series, xa, xb)
        offset = stats["mean"] if stats["mean"] is not None and stats["pp"] and abs(stats["mean"]) > 0.05 * stats["pp"] else 0.0
        peaks = [None if a is None else max(abs(a - offset), abs(b - offset)) for a, b in zip(lo, hi)]
        top = max((p for p in peaks if p is not None), default=0.0) or 1.0
        mid = (ly0 + ly1) / 2
        k = (height / 2 - 4) / top
        left = math.floor(x0)
        self.op("line", x0, wb.sx(mid), x0 + w, wb.sx(mid), "zero")
        for b, p in enumerate(peaks):
            if p is None:
                continue
            half = max(0.5, p * k)
            self.op("rect", left + b * BAR_W, round(mid - half), 3, max(1, round(2 * half)), f"fl{it.index}", 1)
        if not self.bars_noted:
            self.bars_noted = True
            self.note("막대는 구간별 최대 진폭입니다")

    def right_names(self, lane, px, py, xa, xb, interp):
        rows = []
        for it in lane:
            if it.env is not None:
                last = next((c for c in reversed(it.env) if c), None)
                yv = (last[0] + last[1]) / 2 if last else None
            else:
                yv = it.pts[-1][1] if it.pts else None
            if yv is not None:
                rows.append([py(yv) + 4, it])
        rows.sort(key=lambda r: r[0])
        for k in range(1, len(rows)):
            if rows[k][0] - rows[k - 1][0] < 12:
                rows[k][0] = rows[k - 1][0] + 12
        x = self.x0 + self.w + 4
        need = max((int(wb.measure(it.name, "leg")) + 8 for _, it in rows), default=0)
        self.out.right = max(self.out.right, need)
        if self.room_right is None or self.room_right < need:
            return
        for baseline, it in rows:
            self.op("text", x, baseline, it.name, "leg", "start", None)

    def x_axis(self, xa, xb, xunit, xlabel, px, ly1, spectral):
        x0, w = self.x0, self.w
        base = int(ly1)
        self.op("line", x0, wb.sx(base), x0 + w, wb.sx(base), "axis")
        start, step, count = nice(xa, xb, _clamp(w // 90, 2, 10))
        values = [v for v in tick_values(start, step, count) if xa - step * 1e-6 <= v <= xb + step * 1e-6]
        unit_text, labels, _ = axis_labels(values, xunit)
        for v, label in zip(values, labels):
            gx = wb.sx(px(v))
            self.op("line", gx, base, gx, base + 4, "axis")
            self.op("text", gx, base + 16, label, "axl", "middle", None)
        y = base + 22
        words = " ".join(x for x in (xlabel, f"({unit_text})" if unit_text else "") if x)
        if words:
            self.op("text", x0 + w, y + 10, words, "axl", "end", None)
            y += 16
        return y

    def measure_lines(self, spec, lane, spectral, xunit, yunit):
        out = []
        if spectral:
            for it in lane:
                s = it.series
                if s.v:
                    k = max(range(len(s.v)), key=s.v.__getitem__)
                    out.append(f"{it.name + '  ' if len(lane) > 1 else ''}peak {si(k * s.dt, 'Hz')}")
            return out
        for it in lane:
            prefix = f"{it.name}  " if len(lane) > 1 else ""
            if spec.measure:
                text = measure_text(it.values, spec.measure, yunit, xunit)
                for k, row in enumerate(_wrap([text] if wb.measure(prefix + text, "meas") <= self.w + 120
                                               else text.split(" · "), "meas", self.w + 120)):
                    out.append((prefix if k == 0 else "") + row)
            if len(spec.cursors) >= 1:
                cur = [c for c in spec.cursors if _in_range(c, it.series)][:2]
                vals = [value_at(it.series, c, spec.interp) for c in cur]
                parts = []
                for tag, got in zip("AB", vals):
                    if got:
                        parts.append(f"{tag} {'≈' if got[1] else ''}{si(got[0], yunit)}")
                if len(vals) == 2 and vals[0] and vals[1]:
                    parts.append(f"Δ {si(vals[1][0] - vals[0][0], yunit)}")
                if parts:
                    out.append(f"{prefix}{' · '.join(parts)}")
        return out

    def cursors(self, spec, items, cursors, xa, xb, xunit, yunit, first_y, lane_boxes):
        x0, w = self.x0, self.w
        px = lambda t: x0 + (t - xa) / (xb - xa) * w  # noqa: E731
        top = first_y + TAGS_H * (2 if len(cursors) == 2 else 1)
        for tag, c in zip("AB", cursors):
            gx = wb.sx(px(c))
            pieces = [(gx, max(top, a) if k == 0 else a, gx, b) for k, (a, b) in enumerate(lane_boxes)]
            self.op("segs", pieces, "cur")
            text = f"{tag} {si(c, xunit)}"
            width = wb.measure(text, "lbl")
            at = _clamp(gx, x0 - 0.5 + width / 2, x0 + w - width / 2)
            self.op("rect", int(at - width / 2 - 2), first_y + 1, int(width + 4), 14, "mask", 0)
            self.op("text", at, first_y + 12, text, "lbl", "middle", None)
        if len(cursors) == 2:
            dt = abs(cursors[1] - cursors[0])
            text = f"Δt {si(dt, xunit)}" + (f" · 1/Δt {si(1 / dt, 'Hz' if xunit == 's' else '')}" if dt else "")
            mid = (px(cursors[0]) + px(cursors[1])) / 2
            width = wb.measure(text, "lbl")
            at = _clamp(mid, x0 - 0.5 + width / 2, x0 + w - width / 2)
            self.op("rect", int(at - width / 2 - 2), first_y + TAGS_H + 1, int(width + 4), 14, "mask", 0)
            self.op("text", at, first_y + TAGS_H + 12, text, "lbl", "middle", None)


def _in_range(c: float, s: Series) -> bool:
    a, b = extent(s)
    return a <= c <= b
