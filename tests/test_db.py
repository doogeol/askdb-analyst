

def test_a_connection_with_another_configuration_open_for_a_moment_is_waited_for(tmp_path, monkeypatch):
    """0.8.10.5: the Linux build's smoke test found no file for a diff guess: a query of a hook failed with
    'Can't open a connection to same database file with a different configuration' while another connection
    of the process was open."""
    import duckdb
    from askdb import db
    path = tmp_path / "w.duckdb"
    duckdb.connect(str(path)).close()
    real, calls = duckdb.connect, []

    def connect(*args, **kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise duckdb.ConnectionException("Connection Error: Can't open a connection to same database file with "
                                             "a different configuration than existing connections")
        return real(*args, **kwargs)

    monkeypatch.setattr(db.duckdb, "connect", connect)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    monkeypatch.setattr(db, "_STUCK", [0.0])
    assert db.run_query(path, "SELECT 1 AS x")["rows"] == [[1]] and len(calls) == 3


def test_a_lasting_conflict_is_not_waited_for_again_at_once(tmp_path, monkeypatch):
    import duckdb
    import pytest
    from askdb import db
    path = tmp_path / "w.duckdb"
    duckdb.connect(str(path)).close()
    slept = []

    def connect(*args, **kwargs):
        raise duckdb.ConnectionException("Connection Error: Can't open a connection to same database file with "
                                         "a different configuration than existing connections")

    monkeypatch.setattr(db.duckdb, "connect", connect)
    monkeypatch.setattr(db.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(db, "_STUCK", [0.0])
    with pytest.raises(db.QueryError):
        db.run_query(path, "SELECT 1")
    first = sum(slept)
    with pytest.raises(db.QueryError):
        db.run_query(path, "SELECT 1")
    assert first > 2 and sum(slept) == first  # the second query did not wait


def test_preserve_exact_numbers_across_json_and_excel(tmp_path):
    import io
    import json

    import duckdb
    import openpyxl

    from askdb import db, xlsx

    path = tmp_path / "a.duckdb"
    duckdb.connect(str(path)).close()
    sql = ("SELECT * FROM (VALUES (123456789012345678, 1234567890123456.78::DECIMAL(19,2)),"
           "(123456789012345679, 1234567890123456.79::DECIMAL(19,2))) AS amounts(id, price) ORDER BY id")
    result = json.loads(json.dumps(db.run_query(path, sql)))
    expected = [["123456789012345678", "1234567890123456.78"], ["123456789012345679", "1234567890123456.79"]]
    assert result["rows"] == expected
    assert result["exact_numbers"] == {"0": "BIGINT", "1": "DECIMAL(19,2)"}
    sheet = openpyxl.load_workbook(io.BytesIO(xlsx.table_file(result))).active
    assert [list(values) for values in sheet.values][1:3] == expected
    ordinary = db.run_query(path, "SELECT 1, 12.34::DECIMAL(10,2), true")
    assert ordinary["rows"] == [[1, 12.34, True]] and "exact_numbers" not in ordinary
    nested = db.run_query(path, "SELECT [-9007199254740992::BIGINT,9007199254740991::BIGINT], 0.00000000000000000123")
    assert nested["rows"][0][0] == ["-9007199254740992", 9007199254740991]
    assert nested["rows"][0][1] == "0.00000000000000000123"
