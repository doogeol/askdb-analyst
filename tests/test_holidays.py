"""Offline Korean calendar labels, including the revised 2026 and 2027 observances."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_public_holidays(tmp_path):
    mod = tmp_path / "holidays.mjs"
    shutil.copyfile(Path(__file__).parents[1] / "askdb/static/holidays.js", mod)
    expected = {
        "2025-05-05": "어린이날 · 부처님오신날", "2025-05-06": "대체공휴일(어린이날 · 부처님오신날)",
        "2025-05-07": "", "2025-07-17": "", "2025-06-03": "대통령선거",
        "2026-02-16": "설날 연휴", "2026-02-17": "설날", "2026-02-18": "설날 연휴",
        "2026-03-02": "대체공휴일(삼일절)", "2026-05-01": "노동절", "2026-05-25": "대체공휴일(부처님오신날)",
        "2026-06-03": "전국동시지방선거", "2026-06-08": "", "2026-07-17": "제헌절",
        "2026-09-25": "추석", "2026-09-28": "", "2026-12-25": "성탄절", "2026-12-26": "",
        "2027-01-01": "신정", "2027-02-09": "대체공휴일(설날)", "2027-05-03": "대체공휴일(노동절)",
        "2027-05-13": "부처님오신날", "2027-07-19": "대체공휴일(제헌절)", "2027-09-15": "추석",
        "2027-10-04": "대체공휴일(개천절)", "2027-12-27": "대체공휴일(성탄절)", "2027-02-29": "",
    }
    code = """import { holidayName } from './holidays.mjs';
    const days = JSON.parse(process.argv[1]);
    console.log(JSON.stringify(days.map(holidayName)));"""
    run = subprocess.run(["node", "--input-type=module", "-e", code, json.dumps(list(expected))],
                         cwd=tmp_path, capture_output=True, encoding="utf-8", check=True)
    assert json.loads(run.stdout) == list(expected.values())


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_weekends_work_outside_the_holiday_table_and_keep_public_names(tmp_path):
    mod = tmp_path / "holidays.mjs"
    shutil.copyfile(Path(__file__).parents[1] / "askdb/static/holidays.js", mod)
    code = """import { dayOff } from './holidays.mjs';
    const dates = ['1999-12-25', '2051-01-08', '2051-01-09', '2026-06-06', '2027-02-07'];
    console.log(JSON.stringify(dates.map(dayOff)));"""
    run = subprocess.run(["node", "--input-type=module", "-e", code], cwd=tmp_path,
                         capture_output=True, encoding="utf-8", check=True)
    assert json.loads(run.stdout) == [
        {"holiday": "", "label": "주말 휴일"}, {"holiday": "", "label": "주말 휴일"},
        {"holiday": "", "label": ""}, {"holiday": "현충일", "label": "현충일"},
        {"holiday": "설날", "label": "설날"},
    ]
