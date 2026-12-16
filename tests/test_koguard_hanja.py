"""askdb/koguard_hanja.txt: Hanja -> Hangul reading table (format and spot checks)."""
from __future__ import annotations

import pathlib

import pytest

DATA = pathlib.Path(__file__).resolve().parent.parent / "askdb" / "koguard_hanja.txt"


def _ideograph(c: str) -> bool:
    o = ord(c)
    return 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF


def _hangul(s: str) -> bool:
    return len(s) == 1 and 0xAC00 <= ord(s) <= 0xD7A3


@pytest.fixture(scope="module")
def lines():
    return DATA.read_text(encoding="utf-8").splitlines()


@pytest.fixture(scope="module")
def table(lines):
    out: dict[str, list[str]] = {}
    for line in lines:
        if not line or line.startswith("#"):
            continue
        key, readings = line.split("\t")
        assert key not in out, f"duplicate key {key}"
        out[key] = readings.split(",")
    return out


def test_header(lines):
    assert lines[0].startswith("#")
    assert "exe/koguard_hanja.py" in lines[0]


def test_size_and_format(table):
    assert len(table) >= 1500
    for key, readings in table.items():
        assert len(key) == 1 and _ideograph(key), key
        assert readings and all(_hangul(r) for r in readings), (key, readings)
        assert len(set(readings)) == len(readings), (key, readings)


def test_sorted_by_code_point(table):
    keys = list(table)
    assert keys == sorted(keys, key=ord)


def test_file_is_small():
    assert DATA.stat().st_size < 200_000


@pytest.mark.parametrize("char,reading", [
    ("分", "분"), ("析", "석"), ("數", "수"), ("据", "거"), ("結", "결"),
    ("果", "과"), ("確", "확"), ("認", "인"), ("理", "리"), ("年", "년"),
    ("會", "회"), ("社", "사"), ("報", "보"), ("告", "고"), ("問", "문"),
    ("題", "제"), ("学", "학"), ("実", "실"), ("気", "기"), ("数", "수"),
])
def test_primary_reading(table, char, reading):
    assert table[char][0] == reading


def test_multi_reading_order(table):
    assert table["樂"][:3] == ["락", "악", "요"]
    assert table["說"][:3] == ["설", "세", "열"]
    assert table["金"][:2] == ["금", "김"]
