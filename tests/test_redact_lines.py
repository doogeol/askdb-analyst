"""A replaced multi-line secret leaves its line breaks behind, so cited line numbers stay right."""
import pytest

from askdb import files
from askdb.config import Project
from askdb.ingest import redact
from askdb.model import sync
from test_askdb import folder_project

KEY = ["-----BEGIN RSA PRIVATE KEY-----", "MIIEowIBAAKCAQEA0Zx9secretsecret", "q8Jd7anothersecretline",
       "-----END RSA PRIVATE KEY-----"]
SECRETS = ("MIIEowIBAAKCAQEA0Zx9secretsecret", "q8Jd7anothersecretline", "PRIVATE KEY")


def hidden(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


@pytest.mark.parametrize("break_", ["\n", "\r\n", "\r", " ", "\f"])
@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("ending", [True, False])
def test_a_key_block_keeps_its_line_count(break_, closed, ending):
    block = KEY if closed else KEY[:-1]
    text = break_.join(["first", *block, *(["after the key"] if closed else [])]) + (break_ if ending else "")
    got, numbers = redact(text, keep_lines=True)
    assert len(got.splitlines()) == len(text.splitlines())
    assert numbers == redact(text)[1]  # only the text differs
    if "\n" in break_:  # the reported numbers count "\n" only, as before
        assert numbers == [2]
    hidden(got)
    assert got.splitlines()[:2] == ["first", "[REDACTED]"]
    if closed:
        assert got.splitlines()[len(KEY) + 1] == "after the key"


def test_other_patterns_after_a_block_still_work_and_without_the_flag_nothing_changes():
    text = "\n".join([*KEY, "password: hunter2hunter", "last"])
    got = redact(text, keep_lines=True)[0].split("\n")
    assert got[len(KEY):] == ["password: [REDACTED]", "last"]
    assert redact(text)[0] == "[REDACTED]\npassword: [REDACTED]\nlast"


@pytest.mark.parametrize("break_", ["\n", "\r\n"])
def test_a_synced_file_is_read_at_its_own_line_numbers(tmp_path, break_):
    original = [f"line {n}" for n in range(1, 101)]
    original[69:69] = KEY  # in the second chunk: its first line is 61
    original += ["# tail"]
    project: Project = folder_project(tmp_path, {})
    (tmp_path / "data" / "notes.md").write_bytes((break_.join(original) + break_).encode())
    sync(project)
    after = 69 + len(KEY) + 1  # the line that follows the key, counted from 1
    read = files.read(project, "s", "notes.md", 1, 2000)
    shown = read["text"].split("\n")
    hidden(read["text"])
    assert len(shown) == read["lines"] == len(original)
    assert shown[69] == "[REDACTED]" and shown[after - 1] == original[after - 1] == "line 70"
    assert shown[-1] == "# tail"
    assert files.read(project, "s", "notes.md", after, 1)["text"] == "line 70"
    chunks = files.rows(project, "SELECT start_line, end_line, content FROM docs.chunks "
                                 "WHERE path = 'notes.md' ORDER BY start_line", 10)
    assert len(chunks) == 2
    for first, last, content in chunks:
        hidden(content)
        assert content.split("\n")[0] == ("line 1" if first == 1 else original[first - 1])
        assert last - first + 1 == len(content.split("\n"))
