"""Pictures attached to or embedded in a mail are streamed into generated files, within caps."""
import sys
from email.message import EmailMessage
from pathlib import Path

import pytest

from askdb import isolate, mail

sys.path.insert(0, str(Path(__file__).parent))
from test_mail import msg_file, wide  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 40
JPG = b"\xff\xd8\xff\xe0" + b"jpeg-data=\r\n" * 500
# test_mail.write_ole reads back only the first 1024 bytes of a stream through olefile: the .msg pictures are small
SMALL_PNG, SMALL_JPG = PNG[:1000], JPG[:700]


def eml_with_pictures(path, attachments=(("사진.png", PNG),), pdf=True, subject="분기 회의 사진"):
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = "김철수 <kim@example.com>"
    message["To"] = "lee@example.com"
    message["Date"] = "Mon, 14 Dec 2026 09:30:00 +0900"
    message.set_content("평문 본문")
    message.add_alternative('<p>본문 <img src="cid:logo123@example"></p>', subtype="html")
    html = message.get_payload()[1]
    html.add_related(JPG, maintype="image", subtype="jpeg", cid="<logo123@example>")
    for name, data in attachments:
        message.add_attachment(data, maintype="image", subtype="png", filename=name)
    if pdf:
        message.add_attachment(b"%PDF-1.4 not a picture", maintype="application", subtype="pdf",
                               filename="보고서.pdf")
    path.write_bytes(bytes(message))
    return path


def test_eml_pictures_inline_and_attached(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    path = eml_with_pictures(tmp_path / "a.eml")
    row, body, notes, pictures = mail.read_with_pictures(path, folder)
    assert (row, body, notes) == mail.read(path)  # the document is the same as without pictures
    assert len(pictures) == 2
    inline, attached = pictures
    assert inline["inline"] is True and inline["name"] == ""
    assert inline["caption"] == "분기 회의 사진"
    assert attached == {"file": attached["file"], "name": "사진.png", "caption": "분기 회의 사진 — 사진.png",
                        "inline": False}
    assert Path(inline["file"]).read_bytes() == JPG
    assert Path(attached["file"]).read_bytes() == PNG
    for p in pictures:
        assert Path(p["file"]).is_absolute() and Path(p["file"]).parent == folder.resolve()
    assert sorted(f.name for f in folder.iterdir()) == sorted(Path(p["file"]).name for p in pictures)
    assert "보고서.pdf" in row["attachments"]  # listed by name, never as a picture


def test_quoted_printable_and_8bit_pictures(tmp_path):
    raw = (b"Subject: s\r\nFrom: a@b.c\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=XX\r\n\r\n"
           b"--XX\r\nContent-Type: text/plain\r\n\r\nhi\r\n"
           b"--XX\r\nContent-Type: image/svg+xml; name=a.svg\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n"
           b"<svg a=3D\"1\">=\r\n</svg>\r\n"
           b"--XX\r\nContent-Type: application/octet-stream; name=b.gif\r\n\r\nGIF89a\r\nline2\r\n"
           b"--XX--\r\n")
    (tmp_path / "m.eml").write_bytes(raw)
    _, _, _, pictures = mail.read_with_pictures(tmp_path / "m.eml", tmp_path)
    assert [Path(p["file"]).read_bytes() for p in pictures] == [b'<svg a="1"></svg>', b"GIF89a\r\nline2"]
    assert [p["name"] for p in pictures] == ["a.svg", "b.gif"]


def test_per_picture_cap_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(mail, "MAX_PICTURE_BYTES", 8000)  # the JPEG fits, the PNG does not
    folder = tmp_path / "out"
    folder.mkdir()
    _, _, notes, pictures = mail.read_with_pictures(eml_with_pictures(tmp_path / "a.eml"), folder)
    assert [p["name"] for p in pictures] == [""]
    assert mail.NOTE_PICTURE_SIZE in notes
    assert [f.name for f in folder.iterdir()] == [Path(pictures[0]["file"]).name]


def test_total_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(mail, "MAX_PICTURE_TOTAL", 15000)
    folder = tmp_path / "out"
    folder.mkdir()
    path = eml_with_pictures(tmp_path / "a.eml", attachments=[("a.png", PNG), ("b.png", PNG)])
    _, _, notes, pictures = mail.read_with_pictures(path, folder)
    assert len(pictures) == 1 and mail.NOTE_PICTURE_SIZE in notes
    assert len(list(folder.iterdir())) == 1


def test_count_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(mail, "MAX_PICTURES", 3)
    folder = tmp_path / "out"
    folder.mkdir()
    path = eml_with_pictures(tmp_path / "a.eml", attachments=[(f"{n}.png", PNG) for n in range(6)])
    _, _, notes, pictures = mail.read_with_pictures(path, folder)
    assert len(pictures) == 3 and len(list(folder.iterdir())) == 3
    assert mail.NOTE_PICTURE_COUNT in notes


def test_attachment_name_is_never_a_path(tmp_path):
    folder = tmp_path / "deep" / "out"
    folder.mkdir(parents=True)
    path = eml_with_pictures(tmp_path / "a.eml", attachments=[("../../evil.png", PNG)], pdf=False)
    _, _, _, pictures = mail.read_with_pictures(path, folder)
    assert not (tmp_path / "evil.png").exists() and not (tmp_path / "deep" / "evil.png").exists()
    assert all(Path(p["file"]).parent == folder.resolve() for p in pictures)
    assert all(Path(p["file"]).name.startswith("m") for p in pictures)
    assert pictures[-1]["name"] == "../../evil.png"  # a label only


def test_cut_mail_keeps_no_half_picture(tmp_path):
    raw = (b"Subject: s\r\nFrom: a@b.c\r\nContent-Type: multipart/mixed; boundary=XX\r\n\r\n"
           b"--XX\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\niVBORw0KGgo=\r\n"
           b"--XX\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\niVBORw0K")  # no end
    (tmp_path / "m.eml").write_bytes(raw)
    _, _, _, pictures = mail.read_with_pictures(tmp_path / "m.eml", tmp_path)
    assert [Path(p["file"]).read_bytes() for p in pictures] == [b"\x89PNG\r\n\x1a\n", b"\x89PNG\r\n"]


def test_isolate_parse_shapes(tmp_path):
    folder = tmp_path / "tmp"
    folder.mkdir()
    path = eml_with_pictures(tmp_path / "a.eml")
    six = isolate.parse("mail", path, folder)
    assert len(six) == 6
    row, body, notes, pictures, size, sha = six
    assert size == path.stat().st_size and len(sha) == 64 and len(pictures) == 2
    assert all(set(p) == {"file", "name", "caption", "inline"} for p in pictures)
    five = isolate.parse("mail", path, None)
    assert len(five) == 5 and five[:3] == (row, body, notes) and five[3:] == (size, sha)


def test_msg_pictures(tmp_path):
    pytest.importorskip("olefile")
    att = "__attach_version1.0_#0000000{}/__substg1.0_"
    msg_file(tmp_path / "a.msg", **{
        att.format(2) + "3707001F": wide("../그림.png"),
        att.format(2) + "37010102": SMALL_PNG,
        att.format(3) + "3707001F": wide("logo"),
        att.format(3) + "370E001F": wide("image/jpeg"),
        att.format(3) + "3712001F": wide("img1@x"),
        att.format(3) + "37010102": SMALL_JPG,
        "__substg1.0_10130102": b'<img src="cid:img1@x">',
    })
    folder = tmp_path / "out"
    folder.mkdir()
    row, body, notes, pictures = mail.read_with_pictures(tmp_path / "a.msg", folder)
    assert (row, body, notes) == mail.read(tmp_path / "a.msg")
    assert [(p["name"], p["caption"], p["inline"]) for p in pictures] == [
        ("../그림.png", "분기 보고 — ../그림.png", False), ("logo", "분기 보고 — logo", True)]
    # write_ole pads streams to 4096 bytes with zeros; the start is the attachment's data
    assert Path(pictures[0]["file"]).read_bytes().startswith(SMALL_PNG)
    assert Path(pictures[1]["file"]).read_bytes().startswith(SMALL_JPG)
    assert all(Path(p["file"]).parent == folder.resolve() for p in pictures)
    assert len(list(folder.iterdir())) == 2  # 메모.txt and 사진.zip are not pictures


def test_msg_picture_over_cap(tmp_path, monkeypatch):
    pytest.importorskip("olefile")
    monkeypatch.setattr(mail, "MAX_PICTURE_BYTES", 500)
    msg_file(tmp_path / "a.msg", **{
        "__attach_version1.0_#00000002/__substg1.0_3707001F": wide("big.png"),
        "__attach_version1.0_#00000002/__substg1.0_37010102": SMALL_PNG})
    folder = tmp_path / "out"
    folder.mkdir()
    _, _, notes, pictures = mail.read_with_pictures(tmp_path / "a.msg", folder)
    assert pictures == [] and mail.NOTE_PICTURE_SIZE in notes and not list(folder.iterdir())
