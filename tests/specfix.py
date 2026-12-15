"""A hand-made warehouse for the piece-3 tests: two editions of a small spec, no PDF, no model."""
import duckdb

from askdb import specrel, specstore, specversions, speclearn
from askdb.model import sql_file


def warehouse(con=None):
    con = con or duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, start_line BIGINT, "
                "end_line BIGINT, content VARCHAR)")
    specstore.create(con)
    specrel.create(con)
    specversions.create(con)
    speclearn.create(con)
    for name in ("spec.sql", "specrel.sql", "speclearn.sql"):
        con.execute(sql_file(name))
    return con


def section(con, path, sid, number, title, a, b, page):
    con.execute("INSERT INTO docs.sections VALUES ('s', ?, ?, ?, ?, 1, NULL, ?, ?, ?, ?, ?, 'x', 'sha')",
                [path, sid, number, title, title, page, page, a, b])


def chunk(con, path, cid, sid, start, text, page):
    con.execute("INSERT INTO docs.chunks VALUES (?, 's', ?, ?, ?, ?)", [cid, path, start, start + text.count("\n"), text])
    con.execute("INSERT INTO docs.chunk_meta VALUES ('s', ?, ?, ?, ?, ?, 'text', 1, 1, '')", [path, cid, sid, page, str(page)])


V15, V14, ERR = "spec/eDP_v1.5.pdf", "spec/eDP_v1.4b.pdf", "spec/eDP_errata.pdf"


def spec(con=None):
    con = warehouse(con)
    glossary = "PSR   Panel Self Refresh\nTCON: Timing Controller\nFOO  Foo Mode"
    body = ("The Source shall write FOO_ENABLE only when FOO_CAP = 1. The panel may report FOO_ERROR.\n"
            "Panel Self Refresh (PSR) lets the panel show its own frame.")
    for path in (V15, V14):
        section(con, path, 1, "2", "Abbreviations", 1, 5, 3)
        section(con, path, 2, "3", "Registers", 6, 30, 10)
        chunk(con, path, 1 if path == V15 else 11, 1, 1, glossary, 3)
        chunk(con, path, 2 if path == V15 else 12, 2, 6, body, 10)
        con.execute("INSERT INTO docs.regs VALUES ('s', ?, 'r:00170', 368, 368, 'FOO_CONFIGURATION', 1, 'RW', NULL, 2, 10, 7, "
                    "'00170h FOO_CONFIGURATION', 'table', 'proposed', 0.9)", [path])
        con.execute("INSERT INTO docs.regs VALUES ('s', ?, 'r:02070', 8304, 8304, 'FOO_STATUS', 1, 'RO', NULL, 2, 12, 9, "
                    "'02070h FOO_STATUS', 'table', 'proposed', 0.9)", [path])
        fields = [("f:enable", 'FOO_ENABLE', 0, 0, "RW", "0b"), ("f:mode", "FOO_MODE", 3, 2, "RW", "00b")]
        for key, name, hi, lo, acc, reset in fields:
            con.execute("INSERT INTO docs.fields VALUES ('s', ?, ?, 'r:00170', ?, ?, ?, ?, ?, false, '', NULL, 2, 10, 8, ?, "
                        "'table', 'proposed', 0.9)", [path, key, hi, lo, name, acc, reset, f"{name} {acc}"])
        err_access = "RO" if path == V14 else "RW"
        con.execute("INSERT INTO docs.fields VALUES ('s', ?, 'f:err', 'r:02070', 1, 1, 'FOO_ERROR', ?, '0b', false, '', NULL, 2, 12, 10, "
                    "'FOO_ERROR', 'table', 'proposed', 0.9)", [path, err_access])
        con.execute("INSERT INTO docs.field_values VALUES ('s', ?, 'f:mode', 1, '01b', 'low power', false, 10, 9)", [path])
        con.execute("INSERT INTO docs.edges VALUES ('s', ?, 'e1', 'gated_by', 'field', 'f:enable', 'field', 'f:cap', "
                    "'FOO_CAP = 1', NULL, 2, 10, 7, 'FOO_ENABLE valid only when FOO_CAP = 1', 'table', 'proposed', 0.9)", [path])
        con.execute("INSERT INTO docs.fields VALUES ('s', ?, 'f:cap', 'r:00070', 0, 0, 'FOO_CAP', 'RO', '0b', false, '', NULL, 2, 10, 5, "
                    "'FOO_CAP', 'table', 'proposed', 0.9)", [path])
        con.execute("INSERT INTO docs.regs VALUES ('s', ?, 'r:00070', 112, 112, 'FOO_CAPABILITY', 1, 'RO', NULL, 2, 10, 5, "
                    "'00070h FOO_CAPABILITY', 'table', 'proposed', 0.9)", [path])
        con.execute("INSERT INTO docs.procs VALUES ('s', ?, 'p:foo', 'FOO Entry', 2, 11, 11, 3, 'text', 'proposed')", [path])
        steps = [(1, "read FOO_CAP", "f:cap", "FOO_CAP", None, None, None, None, None),
                 (2, "write 1 to FOO_ENABLE", "f:enable", "FOO_ENABLE", "1", 1, None, None, "FOO_CAP = 1"),
                 (3, "wait 200 us", None, None, None, None, "200 us", 200, None)]
        for no, text, fk, target, vt, v, tt, tus, cond in steps:
            con.execute("INSERT INTO docs.proc_steps VALUES ('s', ?, 'p:foo', ?, ?, NULL, 'Source', 'x', NULL, ?, ?, ?, ?, ?, ?, ?, NULL, ?, "
                        "11, 20, 'text', 'proposed', 0.9)", [path, no, str(no), fk, target, vt, v, tt, tus, cond, text])
    section(con, ERR, 1, "1", "Errata", 1, 9, 1)
    chunk(con, ERR, 21, 1, 1, "FOO_ERROR in Table 2-14 is RW.", 1)
    con.execute("INSERT INTO docs.figures VALUES ('s', ?, 1, 2, '3-5', 'timing', 14, NULL, '', '', '', '', '', NULL)", [V15])
    specversions.build(con)
    speclearn.build(con)
    return con
