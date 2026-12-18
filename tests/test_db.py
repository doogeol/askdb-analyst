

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
