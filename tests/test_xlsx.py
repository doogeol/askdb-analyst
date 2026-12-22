"""Excel files of a result or a conversation: what a cell may hold, the names and the limits."""
import io
import re
import zipfile
from xml.etree import ElementTree

import pytest

from askdb import xlsx

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
EVIL = ["=1+1", "+1", "-1", "@SUM(A1)", "\t=x", "\r=x", "=HYPERLINK(\"http://a.b\",\"x\")", "http://example.com/a"]


def parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        return {name: z.read(name) for name in z.namelist()}


def names(data: bytes) -> list[str]:
    root = ElementTree.fromstring(parts(data)["xl/workbook.xml"])
    return [s.get("name") for s in root.find("m:sheets", NS)]


def strings(data: bytes) -> list[str]:
    root = ElementTree.fromstring(parts(data)["xl/sharedStrings.xml"])
    unescape = lambda text: re.sub(r"_x([0-9A-F]{4})_", lambda m: chr(int(m[1], 16)), text)  # `\r` is stored as _x000D_
    return [unescape("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t"))) for si in root]


def sheet_rows(data: bytes, number: int) -> list[list[tuple[str, str]]]:
    """[(type, value)] of each row, a shared string given as its text."""
    shared = strings(data)
    root = ElementTree.fromstring(parts(data)[f"xl/worksheets/sheet{number}.xml"])
    out = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = []
        for c in row:
            value = c.find("m:v", NS)
            kind = c.get("t") or "n"
            cells.append((kind, shared[int(value.text)] if kind == "s" else value.text if value is not None else ""))
        out.append(cells)
    return out


def test_availability_follows_the_import(monkeypatch):
    assert xlsx.available() is True
    monkeypatch.setitem(__import__("sys").modules, "xlsxwriter", None)  # `import xlsxwriter` now fails
    assert xlsx.available() is False


def test_nothing_in_a_cell_is_a_formula_a_link_or_a_guessed_number():
    rows = [[v, "007", "2026-01-01"] for v in EVIL]
    data = xlsx.table_file({"columns": ["=열", "b", "c"], "rows": rows})
    for name, body in parts(data).items():
        if name.endswith(".xml") or name.endswith(".rels"):
            text = body.decode("utf-8")
            assert "<f>" not in text and "<f " not in text, name
            assert "<hyperlinks" not in text and "<hyperlink " not in text, name
            assert "relationships/hyperlink" not in text, name
    sheet = sheet_rows(data, 1)
    assert sheet[0][0] == ("s", "=열")
    for row, wanted in zip(sheet[1:], EVIL):
        assert row[0] == ("s", wanted) and row[1] == ("s", "007") and row[2] == ("s", "2026-01-01")
    assert b"quotePrefix" in parts(data)["xl/styles.xml"]  # a text like =1+1 stays one when it is edited


def test_numbers_booleans_nulls_and_what_a_float_cannot_hold():
    data = xlsx.table_file({"columns": ["n", "f", "b", "none", "big", "nan", "obj"],
                            "rows": [[1, 2.5, True, None, 10 ** 20, float("nan"), {"a": 1}]]})
    kinds = [kind for kind, _ in sheet_rows(data, 1)[1]]
    values = sheet_rows(data, 1)[1]
    assert kinds == ["n", "n", "b", "s", "s", "s"] and values[0][1] == "1" and values[1][1] == "2.5"
    assert values[3] == ("s", str(10 ** 20)) and values[4] == ("s", "nan") and "a" in values[5][1]


def test_control_characters_are_dropped_and_long_cells_cut_with_a_note(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_CELL", 50)
    data = xlsx.table_file({"columns": ["x"], "rows": [["a\x00b\x1fc"], ["z" * 80]]})
    rows = sheet_rows(data, 1)
    assert rows[1] == [("s", "abc")] and rows[2] == [("s", "z" * 50)]
    assert any("50자를 넘는 칸 1개" in v for row in rows for _, v in row)


def test_the_limits_hold_and_the_cut_is_written_in_the_sheet(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_ROWS", 5)
    monkeypatch.setattr(xlsx, "MAX_COLS", 3)
    data = xlsx.table_file({"columns": list("abcde"), "rows": [[n] * 5 for n in range(9)]})
    rows = sheet_rows(data, 1)
    assert len(rows[0]) == 3 and len(rows[5]) == 3  # header + 5 rows, 3 columns
    notes = [v for row in rows[6:] for _, v in row]
    assert any("열이 5개라 처음 3개" in v for v in notes) and any("행이 9개라 처음 5행" in v for v in notes)
    assert xlsx.MAX_ROWS < 1_048_576 and xlsx.MAX_COLS < 16_384 and xlsx.MAX_CELL < 32_767


def test_a_truncated_result_says_so():
    data = xlsx.table_file({"columns": ["a"], "rows": [[1], [2]], "truncated": True})
    assert any("잘려" in v for row in sheet_rows(data, 1) for _, v in row)


def test_the_workbook_total_is_bounded(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_CELLS", 10)
    entries = [{"question": f"q{n}", "result": {"columns": ["a", "b"], "rows": [[1, 2]] * 4}} for n in range(3)]
    data = xlsx.chat_file(entries)
    counts = [len([r for r in sheet_rows(data, n) if r and not r[0][1].startswith("행이")]) for n in (2, 3, 4)]
    assert counts[0] == 5 and counts[2] <= 2  # the third table found the budget used up


@pytest.mark.parametrize("wanted", ["a/b\\c:d*e?f[g]", "'quoted'", "x" * 80, "", "   ", "History", "'", "[]", "한글 시트"])
def test_sheet_names_are_valid_and_unique(wanted):
    taken: set[str] = set()
    seen = [xlsx.sheet_name(wanted, taken) for _ in range(3)]
    assert len({n.casefold() for n in seen}) == 3
    for name in seen:
        assert 1 <= len(name) <= 31 and not re.search(r"[\[\]:*?/\\]", name)
        assert not name.startswith("'") and not name.endswith("'") and name.casefold() != "history"


def test_names_that_differ_only_in_case_are_made_different():
    taken: set[str] = set()
    assert [xlsx.sheet_name(n, taken) for n in ("Sales", "SALES")] == ["Sales", "SALES (2)"]


def test_a_conversation_has_summary_a_sheet_per_table_and_evidence():
    entries = [
        {"question": "지역별 매출 [2026]?", "text": "=서울이 많음", "at": "2026-12-11T10:00:00", "model": "corp/llm",
         "result": {"columns": ["지역", "매출"], "rows": [["서울", 3], ["=부산", 2]]}, "sql": "SELECT 1",
         "evidence": [{"n": 1, "kind": "sql"}, {"n": 2, "kind": "file", "source": "app", "path": "a.py", "lines": "1-3"}],
         "sources": [{"source": "app", "path": "b.py", "lines": "4-5"}]},
        {"question": "지역별 매출 [2026]?", "text": "", "error": "중지했습니다.", "at": "t2", "model": None},
        {"question": "또", "text": "표", "result": {"columns": ["x"], "rows": [[1]]}},
    ]
    data = xlsx.chat_file(entries)
    got = names(data)
    assert got[0] == "요약" and got[-1] == "근거" and len(got) == 4 and got[1].startswith("1. 지역별 매출")
    summary = sheet_rows(data, 1)
    assert [v for _, v in summary[0]] == ["번호", "질문", "답", "시간", "모델", "결과 시트"]
    assert summary[1][0] == ("n", "1") and summary[1][2] == ("s", "=서울이 많음") and summary[1][5] == ("s", got[1])
    assert summary[2][2] == ("s", "오류: 중지했습니다.") and len(summary[2]) == 4  # no model, no sheet
    table = sheet_rows(data, 2)
    assert table[2][0] == ("s", "=부산")
    proof = [[v for _, v in row] for row in sheet_rows(data, 4)]
    assert proof[1:] == [["1", "SQL", "SELECT 1"], ["1", "근거", "[1] 조회 결과 (SQL)"],
                         ["1", "근거", "[2] app/a.py:1-3"], ["1", "참고한 파일", "app/b.py (4-5줄)"]]


def test_properties_say_nothing_about_this_computer():
    data = xlsx.chat_file([{"question": "q", "result": {"columns": ["a"], "rows": [[1]]}}])
    core = parts(data)["docProps/core.xml"].decode()
    assert re.search(r"<dc:creator>\s*</dc:creator>", core) and "<cp:lastModifiedBy></cp:lastModifiedBy>" in core
    for name, body in parts(data).items():
        assert not re.search(rb"/Users/|[A-Za-z]:\\\\|/home/|/private/", body), name


def test_an_empty_conversation_and_a_result_without_columns_still_make_a_file():
    assert names(xlsx.chat_file([])) == ["요약", "근거"]
    assert names(xlsx.table_file({"columns": [], "rows": []})) == ["결과"]


def test_excel_merge_headers_and_groups_feed_raw_and_wiki_without_duplicating_numbers(tmp_path):
    import json
    import openpyxl
    from askdb import isolate, ingest

    book = openpyxl.Workbook()
    sheet = book.active
    for row in [["부서", "상반기", None, "비고"], [None, "1월", "2월", None],
                ["기획", 10, 20, None], [None, 11, 21, "계속"], ["기술", 0, None, "미입력"],
                ["운영", 100, 1, None], ["총괄", None, 2, None], [None, None, None, None],
                ["합계", 121, None, None]]:
        sheet.append(row)
    for ref in ["A1:A2", "B1:C1", "D1:D2", "A3:A4", "B6:B7", "B9:C9"]:
        sheet.merge_cells(ref)
    plain = book.create_sheet("일반")
    plain.append(["분류", "값"])
    plain.append(["한 줄", 0])
    file = tmp_path / "병합.xlsx"
    book.save(file)
    merged, other = isolate.xlsx_sheets(file, tmp_path)
    assert merged[1] == ["부서", "상반기 / 1월", "상반기 / 2월", "비고"]
    title, columns, rows, count, last, *_ = merged
    from pathlib import Path
    data = [list(json.loads(line).values()) for line in Path(rows).read_text(encoding="utf-8").splitlines()]
    assert data == [["기획", 10, 20, None], ["기획", 11, 21, "계속"], ["기술", 0, None, "미입력"],
                    ["운영", 100, 1, None], ["총괄", None, 2, None], ["합계", 121, None, None]]
    table = ingest.sheet_table(title, columns, Path(rows), count, "raw", last)
    assert table["locator"].endswith("A1:D9") and table["n_rows"] == 6
    assert table["rows"][1] == ["기획", "11", "21", "계속"]
    assert other[1] == ["분류", "값"] and other[3] == 1


def test_excel_merge_not_a_reason_to_fill_ordinary_blanks_or_drop_data(tmp_path):
    import json
    from pathlib import Path
    import openpyxl
    from askdb import isolate

    book = openpyxl.Workbook()
    sheet = book.active
    for row in [["항목", "금액", "금액_3", "금액"], ["항목A", 0, 1, 2], [None, None, 3, 4], [None, 5, 6, 7]]:
        sheet.append(row)
    sheet.merge_cells("A2:A3")
    sheet.merge_cells("B2:B3")
    f = tmp_path / "수치.xlsx"
    book.save(f)
    one, = isolate.xlsx_sheets(f, tmp_path)
    assert len(set(one[1])) == 4
    data = [list(json.loads(line).values()) for line in Path(one[2]).read_text(encoding="utf-8").splitlines()]
    assert data == [["항목A", 0, 1, 2], ["항목A", None, 3, 4], [None, 5, 6, 7]]
