"""Editions and conflicts (docs/design-spec-trust.md §4.4), on a hand-made warehouse."""
import pytest

import specfix
from askdb import specversions


@pytest.fixture(scope="module")
def con():
    return specfix.spec()


def test_names_read_family_version_role():
    assert specversions.read_name("a/eDP_v1.5.pdf")["version"] == "1.5"
    assert specversions.read_name("eDP 1.4b spec.pdf")["version"] == "1.4b"
    assert specversions.read_name("eDP_errata_2022.pdf")["role"] == "errata"
    assert specversions.read_name("x/Cool_Datasheet.pdf")["role"] == "datasheet"
    assert specversions.version_key("1.4b") < specversions.version_key("1.5") < specversions.version_key("1.10")
    assert specversions.read_name("a.pdf", "Version 2.1 Mar 2022")["date"] == "Mar 2022"


def test_spec_docs_and_supersedes(con):
    rows = {p: (f, v, r, s) for p, f, v, r, s in con.execute(
        "SELECT path, family, version, role, supersedes FROM docs.spec_docs").fetchall()}
    assert rows[specfix.V15] == ("edp", "1.5", "spec", "1.4b")
    assert rows[specfix.ERR][2] == "errata"


def test_conflict_between_editions_and_side_by_side(con):
    found = specversions.conflicts_for(con, ["FOO_ERROR"])
    assert found and {c["kind"] for c in found} == {"across_versions"}
    line = specversions.side_by_side(found[0])
    assert line == "v1.4b: RO · v1.5: RW"  # older first, no pick
    assert specversions.conflicts_for(con, ["FOO_MODE"]) == []


def test_unnamed_edition_gets_the_newest_and_says_so(con):
    sel = specversions.pick(con, "FOO_ERROR 권한은?")
    assert sel.paths == [("s", specfix.V15)] and sel.label.endswith("v1.5 기준") and not sel.explicit
    asked = specversions.pick(con, "eDP v1.4b 에서 FOO_ERROR 권한은?")
    assert asked.paths == [("s", specfix.V14)] and asked.explicit


def test_errata_is_a_band_never_merged(con):
    bands = specversions.errata_bands(con, ["FOO_ERROR"])
    assert bands and bands[0]["text"].startswith("정오표가 이 표를 고침")
    assert specversions.errata_bands(con, ["NOPE_NAME"]) == []
    assert all(c["path"] != specfix.ERR for c in specversions.conflicts_for(con, ["FOO_ERROR"]))


def test_build_twice_is_the_same(con):
    before = con.execute("SELECT count(*) FROM docs.conflicts").fetchone()[0]
    specversions.build(con)
    assert con.execute("SELECT count(*) FROM docs.conflicts").fetchone()[0] == before
