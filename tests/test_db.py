

def test_a_connection_with_another_configuration_open_for_a_moment_is_waited_for(tmp_path, monkeypatch):
    """0.8.10.4: the Linux build's smoke test found no file for a diff guess: a query of a hook failed with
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
    assert db.run_query(path, "SELECT 1 AS x")["rows"] == [[1]] and len(calls) == 3
