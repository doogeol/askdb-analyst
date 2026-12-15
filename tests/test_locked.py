"""Encrypted (DRM or password) files are skipped; real files are not."""
import zipfile

import duckdb
import pytest

from askdb import extract, ingest, uploads

NOISE = bytes(range(256)) * 40  # stands for ciphertext: no real DRM header is known
OLE = extract.OLE


def zipped(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a.xml", "<a/>")
    return path.read_bytes()


@pytest.mark.parametrize("name,data", [
    *((f"a{ext}", NOISE) for ext in (".docx", ".pptx", ".xlsx", ".hwpx", ".doc", ".xls", ".ppt", ".hwp",
                                     ".pdf", ".parquet", ".msg", ".eml", ".txt", ".csv", ".json", ".db")),
    ("b.docx", b"<## DRM FILE ##>" + NOISE),
    ("b.xlsx", OLE + bytes(600) + "EncryptedPackage".encode("utf-16-le") + bytes(100)),
    ("b.xls", OLE + bytes(600) + "EncryptedPackage".encode("utf-16-le"))])
def test_encrypted(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    assert extract.locked(tmp_path / name, "." + name.split(".")[1]) == extract.ENCRYPTED


def test_real_files_are_kept(tmp_path):
    package = zipped(tmp_path / "z.zip")
    cases = {
        "a.docx": package, "a.doc": package, "b.docx": OLE + bytes(2000), "b.doc": OLE + bytes(2000),
        "a.xls": "<html><table>표</table></html>".encode("cp949"), "a.rtf.doc": b"{\\rtf1 hi}",
        "a.hwp": b"HWP Document File V3.00 \x1a" + NOISE,
        "a.pdf": b"\x00junk\r\n" * 20 + b"%PDF-1.7\n" + NOISE,
        "a.txt": "\ufeff한글".encode("utf-8"), "b.txt": "한글 텍스트".encode("utf-16"),
        "c.txt": "한글".encode("cp949"), "d.txt": "가".encode("utf-8") * 30_000,
        "e.txt": b"caf\xe9 au lait, and more plain words", "a.log": b"\x1b[31mred\x1b[0m\n",
        "a.csv": b"a,b\n1,2\n", "empty.docx": b"", "a.sqlite": b"SQLite format 3\0" + bytes(100)}
    for name, data in cases.items():
        (tmp_path / name).write_bytes(data)
        assert extract.locked(tmp_path / name, "." + name.rsplit(".", 1)[1]) is None, name


def test_skipped_not_empty_table_and_refused_at_upload(tmp_path):
    (tmp_path / "locked.xlsx").write_bytes(NOISE)
    con = duckdb.connect()
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    loader = ingest.Loader(con, tmp_path)
    loader.file("s", tmp_path / "locked.xlsx", "locked.xlsx", set())
    assert loader.skipped == [{"source": "s", "path": "locked.xlsx", "reason": extract.ENCRYPTED}]
    assert not loader.tables and not con.execute("SELECT * FROM information_schema.tables").fetchall()
    with pytest.raises(uploads.Refused, match="암호화"):
        uploads._check_content("locked.xlsx", tmp_path / "locked.xlsx")
