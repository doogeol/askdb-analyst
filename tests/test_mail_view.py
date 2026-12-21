"""The mail receipt counts imported documents, including pages beyond the first one."""
import duckdb

from askdb import mail, mail_view
from askdb.config import Project


def test_mail_count_and_skips_are_independent_of_the_first_page(tmp_path):
    project = Project(tmp_path / "project")
    project.init()
    with duckdb.connect(str(project.warehouse)) as con:
        con.execute("CREATE SCHEMA docs; CREATE SCHEMA agents")
        con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, lines BIGINT)")
        con.execute("CREATE TABLE docs.chunks (source VARCHAR, path VARCHAR)")
        con.execute("CREATE TABLE agents.skipped (source VARCHAR, path VARCHAR, reason VARCHAR)")
        con.execute("""INSERT INTO docs.files
                       SELECT 'archive', 'PST/fixture-' || lpad(n::VARCHAR, 3, '0'), '.pst', 12 FROM range(508) t(n)""")
        con.execute("INSERT INTO docs.chunks SELECT source, path FROM docs.files WHERE path <> 'PST/fixture-000'")
        con.execute("INSERT INTO docs.files VALUES ('unrelated', 'report.txt', '.txt', 20)")
        con.execute("INSERT INTO agents.skipped VALUES ('inbox', 'nested/backup.pst', ?)", [mail.ARCHIVE_REASON])

    assert mail_view.overview(project) == {
        "archive": {"indexed": 508, "skipped": 0, "separate": 0},
        "inbox": {"indexed": 0, "skipped": 1, "separate": 1},
    }
    first = mail_view.inspect(project, "archive", 1)
    assert first["indexed"] == 508 and first["searchable"] == 507
    assert len(first["items"]) == 50 and first["after"] == 2
    last = mail_view.inspect(project, "archive", 11)
    assert len(last["items"]) == 8 and last["after"] is None
    assert last["items"][-1]["path"] == "PST/fixture-507"
    other = mail_view.inspect(project, "inbox", 1)
    assert other["indexed"] == 0
    assert other["skipped"] == [{"path": "nested/backup.pst", "reason": mail.ARCHIVE_REASON, "register": True}]
