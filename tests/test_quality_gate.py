"""No score without evidence, and no hiding a broken task among easy checks."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

spec = spec_from_file_location("quality_gate", Path(__file__).resolve().parents[1] / "scripts/quality_gate.py")
gate = module_from_spec(spec)
spec.loader.exec_module(gate)


def test_gate_weights_modules_and_counts_skips():
    rows = [("one", "ok", "passed", "")] * 99 + [("two", "unknown", "skipped", "unavailable")]
    assert gate.score("area", rows)["score"] == 50
    rows = [("one", "ok", "passed", "")] * 99
    for state in ("failed", "skipped"):
        result = gate.score("area", rows + [("one", "oops", state, "")])
        assert result["score"] == 89 and result["raw"] == 99


def test_gate_requires_all_reports(tmp_path):
    inventory = tmp_path / "cases.txt"
    inventory.write_text("tests/test_static.py::test_ok\n")
    with pytest.raises(ValueError, match="Missing"):
        gate.read_cases(tmp_path, inventory)
    xml = '<testsuite><testcase file="tests/test_static.py" name="test_ok"/></testsuite>'
    (tmp_path / "one.xml").write_text(xml)
    assert len(gate.read_cases(tmp_path, inventory)) == 1
    (tmp_path / "two.xml").write_text(xml)
    with pytest.raises(ValueError, match="Duplicate"):
        gate.read_cases(tmp_path, inventory)


def test_empty_measurements_and_unknown_suites_do_not_pass():
    with pytest.raises(ValueError):
        gate.classify("test_unclassified.py", "new_test")
    with pytest.raises(ValueError):
        gate.measurement("empty", {})
    with pytest.raises(ValueError):
        gate.screens({"screens": []})
    with pytest.raises(ValueError):
        gate.speed({"raw_ms": []}, {})
