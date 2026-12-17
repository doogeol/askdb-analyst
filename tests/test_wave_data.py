"""Project data for ```wave: the resolver, the envelope SQL, freezing (docs/design-wave.md 6.6)."""
import math
import re
from types import SimpleNamespace

import duckdb
import pytest

from askdb import db, wave_analog as wa, wave_data, wave_svg

ROWS = 200_000


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    path = tmp_path_factory.mktemp("wave") / "warehouse.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA sensors")
    con.execute(f"CREATE TABLE sensors.adc AS SELECT i * 1e-6 AS ts, sin(i * 0.0003) + CASE WHEN i = 123456 THEN 10 ELSE 0 END AS a, "
                f"cos(i * 0.01) * 0.5 AS b FROM range({ROWS}) t(i)")
    con.execute("CREATE TABLE sensors.tiny AS SELECT i * 1.0 AS ts, i * 2.0 AS a FROM range(50) t(i)")
    con.close()
    return SimpleNamespace(warehouse=path)


def ref(name="sensors.adc", t="ts", v=("a", "b"), lo=None, hi=None):
    return wa.DataRef("table", name, t, tuple(v), lo, hi, 1, f"table {name} t={t} v={','.join(v)}")


def direct(project, sql):
    return db.run_query(project.warehouse, sql, max_rows=10)["rows"][0]


def test_a_table_is_folded_into_at_most_1040_rows(project):
    r = ref()
    got = db.run_query(project.warehouse, wa.envelope_sql(r, 5000), max_rows=5000)
    assert 1 <= len(got["rows"]) <= 1040
    assert sum(row[1] for row in got["rows"]) == ROWS


def test_envelope_series_has_exact_moments_and_peaks(project):
    series = wave_data.resolver(project)(ref(), 720)
    assert [s.name for s in series] == ["a", "b"]
    a = series[0]
    assert a.env is not None and len(a.env) == 720 and a.n == ROWS and a.approx
    mean, rms, lo, hi = direct(project, "SELECT avg(a), sqrt(avg(a * a)), min(a), max(a) FROM sensors.adc")
    assert abs(a.mean - mean) < 1e-9 and abs(a.rms - rms) < 1e-9
    assert min(c[0] for c in a.env if c) == pytest.approx(lo) and max(c[1] for c in a.env if c) == pytest.approx(hi)
    assert hi > 8  # the one-row spike is not averaged away
    assert a.t0 == 0.0 and a.t0 + a.dt * len(a.env) == pytest.approx((ROWS - 1) * 1e-6)


def test_range_limits_the_rows(project):
    got = wave_data.resolver(project)(ref(lo=0.05, hi=0.1), 100)
    assert got[0].n == pytest.approx(50_001, abs=2) and got[0].t0 == 0.05


def test_sparse_data_is_an_ordinary_trace(project):
    got = wave_data.resolver(project)(ref("sensors.tiny", v=("a",)), 1040)
    assert got[0].env is None and got[0].v[:3] == (0.0, 2.0, 4.0) and got[0].t[-1] == 49.0


@pytest.mark.parametrize("bad", [
    ref('sensors.adc"; DROP TABLE x; --'), ref(t='ts"; --'), ref(v=("a;b",)), ref("a b"), ref("", "ts"),
    ref("a.b.c"), ref(t="1ts")])
def test_bad_identifiers_are_refused_before_any_sql(project, bad, monkeypatch):
    monkeypatch.setattr(db, "run_query", lambda *a, **k: pytest.fail("SQL was run"))
    got = wave_data.resolver(project)(bad, 100)
    assert isinstance(got, str) and got


def test_missing_table_gives_a_reason(project):
    got = wave_data.resolver(project)(ref("sensors.nope"), 100)
    assert isinstance(got, str) and "찾지 못했습니다" in got
    assert "읽을 수 없는" in wave_data.resolver(None)(ref(), 10)
    assert "읽을 수 없는" in wave_data.resolver(project, tables=False)(ref(), 10)


def test_result_resolver_and_messages():
    result = {"columns": ["ts", "v"], "rows": [[0, 1.0], [1, 3.0]]}
    r = wa.DataRef("result", "", "ts", ("v",), None, None, 1, "result t=ts v=v")
    got = wave_data.resolver(None, result)(r, 100)
    assert got[0].v == (1.0, 3.0)
    assert "조회 결과가 없어" in wave_data.resolver(None, None)(r, 100)
    assert isinstance(wave_data.resolver(None, result)(wa.DataRef("result", "", "zzz", ("v",), None, None, 1), 1), str)


SRC = "제목: 센서\nx: 시간 s\ny: V\nfrom: table sensors.adc t=ts v=a,b\nmeasure: min max rms\n"


def test_live_draw_and_freeze_give_the_same_picture(project):
    data = wave_data.resolver(project)
    live = wave_svg.scene(SRC, data)
    live_svg = live.svg("light")[0]
    frozen, count = wave_svg.freeze(SRC, data)
    assert count == 1 and "# from: table sensors.adc" in frozen and "trace a: env" in frozen and "from: table" not in frozen.replace("# from:", "")
    assert len(frozen) <= 10_000
    again = wave_svg.scene(frozen)  # no data access at all
    assert not again.layout.notes and not live.layout.notes
    ours = again.svg("light")[0]
    assert ours.count("<path") == pytest.approx(live_svg.count("<path"), abs=2)
    ro, rl = again.readout()["analog"], live.readout()["analog"]
    assert [a["name"] for a in ro] == [a["name"] for a in rl] == ["a", "b"]
    assert ro[0]["v0"] == rl[0]["v0"] and ro[0]["v1"] == rl[0]["v1"]
    # the measurements of the frozen copy are the exact stored ones
    assert "rms" in ours and "≈" in ours


def test_freeze_stays_short_for_several_traces(project):
    many = "from: table sensors.adc t=ts v=a,b,a,b,a,b\n"
    frozen, count = wave_svg.freeze(many, wave_data.resolver(project))
    assert count == 1 and len(frozen) <= 10_000


def test_frozen_text_round_trips_through_the_reader():
    env = tuple((-1.0 + 0.01 * i, 1.0 + 0.01 * i) if i != 3 else None for i in range(30))
    s = wa.Series("a", None, (), 0.0, 0.5, env, 9000, 0.25, 0.7, True)
    lines = wa.freeze_ref(wa.DataRef("table", "t.t", "ts", ("a",), None, None, 1, "table t.t t=ts v=a"),
                          lambda r, c: [s])
    assert lines[0].startswith("# from: table t.t")
    assert all(len(row) < 200 for row in lines)
    statements = [(1, "trace", lines[1].removeprefix("trace "), tuple(lines[2:]))]
    specs, notes = wa.parse_lines(statements)
    back = specs[0].traces[0]
    assert not notes and back.env[3] is None and back.n == 9000 and back.mean == pytest.approx(0.25, rel=1e-4)
    assert back.env[0] == pytest.approx(env[0], rel=1e-3) and back.t0 == 0.0 and back.dt == pytest.approx(0.5)


def test_a_from_line_without_a_resolver_draws_the_needs_data_box():
    drawn = wave_svg.scene("from: table sensors.adc t=ts v=a\n")
    out = drawn.svg("light")[0]
    assert "프로젝트 자료가 필요한 파형입니다" in out and "sensors.adc" in out
    assert wave_svg.freeze("from: table sensors.adc t=ts v=a\n", None)[1] == 0


def test_result_rows_are_frozen_exactly_when_small_and_folded_when_large():
    small = {"columns": ["t", "v"], "rows": [[i, i * 0.5] for i in range(20)]}
    text, count = wave_svg.freeze("from: result t=t v=v\n", wave_data.resolver(None, small))
    assert count == 1 and "csv:" in text and "from: result" not in text.replace("# from:", "")
    assert not wave_svg.scene(text).layout.notes
    big = {"columns": ["t", "v"], "rows": [[i * 0.001, math.sin(i * 0.01)] for i in range(5000)]}
    text, count = wave_svg.freeze("from: result t=t v=v\n", wave_data.resolver(None, big))
    assert count == 1 and "trace v: env" in text and len(text) <= 10_000
    assert not wave_svg.scene(text).layout.notes
    assert re.search(r"n=5000 ", text)
