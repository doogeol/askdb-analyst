"""Outlook .msg / .eml reading (samples are generated here; no real Outlook file)."""
import base64
import struct
from email.message import EmailMessage

import duckdb
import pytest

from askdb import extract, ingest, mail, uploads

FREE, END, FATSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


def write_ole(path, streams):
    """A minimal compound file: 512-byte sectors; streams are padded past the mini stream cutoff."""
    entries = [["Root Entry", 5, None]]  # [name, type, data or children]
    entries[0][2] = root = {}
    for name, data in streams.items():
        data = data.ljust(4096, b"\0")
        *folders, leaf = name.split("/")
        at = root
        for folder in folders:
            at = at.setdefault(folder, {})
        at[leaf] = data
    flat, sectors = [["Root Entry", 5, FREE, FREE, END, 0]], []

    def add(tree):
        first = previous = FREE
        for name, data in sorted(tree.items(), key=lambda item: (len(item[0]), item[0].upper())):
            number = len(flat)
            if isinstance(data, dict):
                flat.append([name, 1, FREE, FREE, 0, 0])
            else:
                flat.append([name, 2, FREE, FREE, END, len(data)])
                if data:
                    flat[number][4] = len(sectors)
                    pieces = [data[i:i + 512].ljust(512, b"\0") for i in range(0, len(data), 512)]
                    sectors.extend((piece, len(sectors) + n + 1 if n + 1 < len(pieces) else END)
                                   for n, piece in enumerate(pieces))
            if previous == FREE:
                first = number
            else:
                flat[previous][2] = number  # right sibling
            previous = number
            if isinstance(data, dict):
                flat[number][3] = add(data)
        return first

    flat[0][3] = add(root)
    directory = b""
    for name, kind, right, child, start, size in flat:
        encoded = (name + "\0").encode("utf-16-le")
        directory += struct.pack("<64sHBBIII16sIQQIQ", encoded, len(encoded), kind, 1, FREE, right,
                                 child, b"", 0, 0, 0, start, size)
    directory += bytes(512 - len(directory) % 512 if len(directory) % 512 else 0)
    first_directory = len(sectors)
    count = len(directory) // 512
    sectors += [(directory[i * 512:(i + 1) * 512], first_directory + i + 1 if i + 1 < count else END)
                for i in range(count)]
    fats = 1
    while (len(sectors) + fats) > fats * 128:
        fats += 1
    assert fats <= 109
    table = [next_ for _, next_ in sectors] + [FATSECT] * fats
    table += [FREE] * (fats * 128 - len(table))
    difat = [len(sectors) + i for i in range(fats)] + [FREE] * (109 - fats)
    header = struct.pack("<8s16sHHHHH6sIIIIIIIII109I", uploads.OLE, b"", 0x3E, 3, 0xFFFE, 9, 6, b"",
                         0, fats, first_directory, 0, 4096, END, 0, END, 0, *difat)
    path.write_bytes(header + b"".join(data for data, _ in sectors) + struct.pack(f"<{len(table)}I", *table))


def wide(text):
    return text.encode("utf-16-le")


def msg_file(path, **extra):
    ticks = 134_000_000_000_000_000  # 2025-08
    write_ole(path, {
        "__properties_version1.0": bytes(32) + struct.pack("<IIQ", 0x00390040, 6, ticks),
        "__substg1.0_0037001F": wide("분기 보고"),
        "__substg1.0_0C1A001F": wide("김철수"),
        "__substg1.0_5D01001F": wide("kim@example.com"),
        "__substg1.0_0E04001F": wide("이영희"),
        "__substg1.0_1000001F": wide("본문입니다\r\n두 번째 줄"),
        "__attach_version1.0_#00000000/__substg1.0_3707001F": wide("메모.txt"),
        "__attach_version1.0_#00000000/__substg1.0_37010102": "첨부 내용".encode("cp949"),
        "__attach_version1.0_#00000001/__substg1.0_3707001F": wide("사진.zip"),
        "__attach_version1.0_#00000001/__substg1.0_37010102": b"x" * 9000,
        **extra})


def eml_file(path, attachment=b"a,b\n1,2\n", html=False):
    message = EmailMessage()
    message["Subject"] = "회의록 공유"
    message["From"] = "김철수 <kim@example.com>"
    message["To"] = "lee@example.com"
    message["Date"] = "Mon, 14 Dec 2026 09:30:00 +0900"
    if html:
        message.set_content("<p>안녕하세요 <b>HTML</b></p><script>x()</script>", subtype="html",
                            charset="euc-kr")
    else:
        message.set_content("평문 본문 password = hunter2secret")
    message.add_attachment(attachment, maintype="application", subtype="octet-stream", filename="표.csv")
    path.write_bytes(bytes(message))


def test_msg(tmp_path):
    pytest.importorskip("olefile")
    msg_file(tmp_path / "a.msg")
    row, text, notes = mail.read(tmp_path / "a.msg")
    assert row["subject"] == "분기 보고" and row["sender"] == "김철수 <kim@example.com>"
    assert row["recipients"] == "이영희" and row["date"].startswith("2025-")
    assert row["attachments"] == "메모.txt, 사진.zip"
    assert "두 번째 줄" in text and "첨부 내용" not in text and not notes


def test_eml_plain_and_html(tmp_path):
    eml_file(tmp_path / "a.eml", attachment=b"secretcontent" * 100_000)
    row, text, notes = mail.read(tmp_path / "a.eml")
    assert row["subject"] == "회의록 공유" and row["sender"] == "김철수 <kim@example.com>"
    assert row["date"] and "평문 본문" in text and not notes
    assert row["attachments"] == "표.csv" and "secretcontent" not in text
    eml_file(tmp_path / "h.eml", html=True)
    text = mail.read(tmp_path / "h.eml")[1]
    assert "안녕하세요 HTML" in text and "x()" not in text and "<p>" not in text


def test_cp949_headers_and_split_words(tmp_path):
    subject = "한글 제목".encode("cp949")
    words = " ".join(f"=?ks_c_5601-1987?B?{base64.b64encode(p).decode()}?=" for p in (subject[:3], subject[3:]))
    (tmp_path / "k.eml").write_bytes(f"Subject: {words}\nFrom: ".encode() + "박영수".encode("cp949")
                                     + b"\nContent-Type: text/plain; charset=euc-kr\n\n"
                                     + "본문".encode("cp949"))
    row, text, _ = mail.read(tmp_path / "k.eml")
    assert (row["subject"], row["sender"]) == ("한글 제목", "박영수") and text.endswith("본문")


@pytest.mark.parametrize("data", [
    b"", b"\0" * 5000, b"Subject: x\nContent-Type: multipart/mixed; boundary=a\n\n--a\n--a\n--a--",
    b"Subject: x\n" + b"".join(b"Content-Type: multipart/mixed; boundary=b%d\n\n--b%d\n" % (i, i)
                               for i in range(2000)),
    b"Subject: =?x-none?B?%%%?=\nContent-Type: text/plain; charset=nope\n"
    b"Content-Transfer-Encoding: base64\n\nabcde",
    b"Subject: x\nContent-Type: text/plain" + b"; a=\"" * 100_000 + b"\n\n" + b"y" * 300_000,
    b"Subject: x\nContent-Disposition: attachment; filename=a.docx\n\nPK broken"])
def test_hostile_eml(tmp_path, data):
    (tmp_path / "x.eml").write_bytes(data)
    try:
        row, text, _ = mail.read(tmp_path / "x.eml")
        assert len(text) <= mail.MAX_CHARS + 50
    except extract.Unreadable:
        pass


def test_broken_msg_and_caps(tmp_path, monkeypatch):
    pytest.importorskip("olefile")
    (tmp_path / "x.msg").write_bytes(uploads.OLE + b"\xff" * 2000)
    with pytest.raises(Exception):
        mail.read(tmp_path / "x.msg")
    msg_file(tmp_path / "a.msg")
    monkeypatch.setattr(mail, "MAX_BODY", 5)
    _, text, notes = mail.read(tmp_path / "a.msg")
    assert mail.CUT in notes and "(본문이 잘렸습니다)" in text
    monkeypatch.setattr(mail, "MAX_BYTES", 100)
    with pytest.raises(extract.Unreadable, match="크기 초과"):
        mail.read(tmp_path / "a.msg")


def test_loader(tmp_path):
    eml_file(tmp_path / "a.eml")
    (tmp_path / "old.pst").write_bytes(b"!BDN")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, "
                "lines BIGINT, sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, "
                "start_line BIGINT, end_line BIGINT, content VARCHAR)")
    loader = ingest.Loader(con, tmp_path)
    for name in ("a.eml", "old.pst"):
        loader.file("s", tmp_path / name, name, set())
    body = con.execute("SELECT string_agg(content, '') FROM docs.chunks").fetchone()[0]
    assert "평문 본문" in body and "hunter2secret" not in body
    assert loader.mails[0][1]["subject"] == "회의록 공유"
    assert [s["reason"] for s in loader.skipped if s["path"] == "old.pst"] == [mail.ARCHIVE_REASON]


def test_upload_names():
    assert uploads.clean_path("a.msg") and uploads.clean_path("a.eml")
    with pytest.raises(uploads.Refused, match="pst"):
        uploads.clean_path("box.pst")


def test_a_charset_that_decodes_in_square_time_is_not_used(tmp_path):
    """punycode takes minutes on a few MB: a hostile mail must not stall the sync."""
    import time

    body = b"a" * 1_000_000 + b"-" + b"9" * 1_000_000
    path = tmp_path / "slow.eml"
    path.write_bytes(b"From: a@b.c\r\nSubject: x\r\nContent-Type: text/plain; charset=punycode\r\n\r\n" + body)
    began = time.monotonic()
    row, text, _ = mail.read(path)
    assert time.monotonic() - began < 10
    assert row["subject"] == "x" and text.startswith("제목: x")


@pytest.mark.parametrize("name, make", [("a.eml", eml_file), ("b.msg", msg_file)])
def test_a_folder_of_saved_mails_becomes_searchable_documents(tmp_path, name, make):
    """The new-Outlook route: mails saved as .eml/.msg into a folder are read as documents (subject, sender,
    date and body in the text, one row in the mail list)."""
    if name.endswith(".msg"):
        pytest.importorskip("olefile")
    folder = tmp_path / "mails"
    folder.mkdir()
    make(folder / name)
    con = duckdb.connect()
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA docs")
    con.execute("CREATE TABLE docs.files (source VARCHAR, path VARCHAR, ext VARCHAR, bytes BIGINT, "
                "lines BIGINT, sha256 VARCHAR, has_private_key BOOLEAN)")
    con.execute("CREATE TABLE docs.chunks (chunk_id BIGINT, source VARCHAR, path VARCHAR, "
                "start_line BIGINT, end_line BIGINT, content VARCHAR)")
    loader = ingest.Loader(con, tmp_path)
    loader.file("s", folder / name, name, set())
    body = con.execute("SELECT string_agg(content, '') FROM docs.chunks WHERE path = ?", [name]).fetchone()[0]
    assert body, "the mail produced no searchable text"
    subject = "분기 보고" if name.endswith(".msg") else "회의록 공유"
    text = "본문입니다" if name.endswith(".msg") else "평문 본문"
    assert subject in body and text in body and "kim@example.com" in body
    row = loader.mails[0][1]
    assert row["subject"] == subject and "kim@example.com" in row["sender"] and row["date"]
    assert not [s for s in loader.skipped if s["path"] == name]  # a redacted line (path:8) is not a skipped file
